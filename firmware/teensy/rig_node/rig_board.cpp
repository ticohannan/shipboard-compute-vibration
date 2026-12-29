// Teensy 4.1 board layer of the logger node: RS485 bytes, microSD files, sensor drivers, the sampling
// interrupt, identity in EEPROM and the USB console. Wiring, use and status: see rig_node.ino.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.

#include <Arduino.h>

#include <Audio.h>
#include <EEPROM.h>
#include <SPI.h>
#include <SdFat.h>
#include <Wire.h>

#include "rk_parts.h"

using namespace rk;

const uint32_t BUS_BAUD = 115200;      // links.rs485.baud in the configuration
const uint32_t REPLY_DELAY_US = 300;   // lets the master's transceiver release the line (assumed value)
const uint32_t RX_TICK_US = 200;       // bus bytes are collected and time-stamped this often
const uint32_t SAMPLE_TICK_US = 5000;  // sensors are read this often, into RAM
const uint32_t WRITE_CHUNK = 32768;    // bytes per card write, the size microsd_bringup tests

// ---- clock: micros() extended to 64 bits (it wraps every 71.6 minutes) -----------------------------

uint64_t micros64() {
  static uint32_t last = 0, high = 0;
  noInterrupts();
  uint32_t now = micros();
  if (now < last) high++;
  last = now;
  uint64_t t = ((uint64_t)high << 32) | now;
  interrupts();
  return t;
}

// ---- sensors ---------------------------------------------------------------------------------------------

struct Dev {
  StreamInfo s;
  PartKind kind;
  volatile bool on;
  // hardware
  SPIClass *spi; uint8_t cs; uint8_t fsCode;        // iis3dwb
  TwoWire *wire; uint8_t addr;                      // lsm6dsv16x
  uint8_t pin; float ampsPerVolt, offsetAmps, divider;  // cr4110
  AudioRecordQueue *queue;                          // ics43434
  // samples wait here between the sampling interrupt and the main loop
  uint8_t *ring; uint32_t cap;                      // capacity in samples
  volatile uint32_t head, tail;                     // written by the interrupt / by the main loop
  volatile uint64_t written, anchorUs;              // samples written so far; time of the newest one
  uint64_t taken;
  volatile uint16_t flags;
};

const int MAX_DEVS = 12;
Dev devs[MAX_DEVS];
int nDevs = 0;

DMAMEM uint8_t arena[256 * 1024];  // ring storage, handed out when the configuration is applied
size_t arenaUsed = 0;

AudioInputI2S i2sIn;
AudioRecordQueue queueLeft, queueRight;
AudioConnection patchLeft(i2sIn, 0, queueLeft, 0);
AudioConnection patchRight(i2sIn, 1, queueRight, 0);

SPISettings iisSpi(10000000, MSBFIRST, SPI_MODE3);
// IIS3DWB registers, as in iis3dwb_x3_bringup.
const uint8_t IIS_WHO_AM_I = 0x0F, IIS_FIFO_CTRL3 = 0x09, IIS_FIFO_CTRL4 = 0x0A, IIS_CTRL1_XL = 0x10,
              IIS_CTRL3_C = 0x12, IIS_CTRL4_C = 0x13, IIS_FIFO_STAT1 = 0x3A, IIS_FIFO_TAG = 0x78;
// LSM6DSV16X registers, as in lsm6dsv16x_bringup.
const uint8_t LSM_WHO_AM_I = 0x0F, LSM_CTRL1 = 0x10, LSM_CTRL2 = 0x11, LSM_CTRL3 = 0x12, LSM_CTRL6 = 0x15,
              LSM_CTRL8 = 0x17, LSM_OUT_G = 0x22;

void iisWrite(Dev &d, uint8_t reg, uint8_t val) {
  d.spi->beginTransaction(iisSpi);
  digitalWriteFast(d.cs, LOW);
  d.spi->transfer(reg & 0x7F);
  d.spi->transfer(val);
  digitalWriteFast(d.cs, HIGH);
  d.spi->endTransaction();
}

void iisRead(Dev &d, uint8_t reg, uint8_t *buf, size_t n) {
  d.spi->beginTransaction(iisSpi);
  digitalWriteFast(d.cs, LOW);
  d.spi->transfer(reg | 0x80);
  memset(buf, 0, n);
  d.spi->transfer(buf, n);
  digitalWriteFast(d.cs, HIGH);
  d.spi->endTransaction();
}

bool iisStart(Dev &d) {
  uint8_t id = 0;
  for (int tries = 0; tries < 3 && id != 0x7B; tries++) { iisRead(d, IIS_WHO_AM_I, &id, 1); delay(2); }
  if (id != 0x7B) return false;
  iisWrite(d, IIS_CTRL3_C, 0x01);   // software reset
  delay(20);
  iisWrite(d, IIS_CTRL3_C, 0x44);   // BDU + auto-increment
  iisWrite(d, IIS_CTRL4_C, 0x04);   // I2C off
  iisWrite(d, IIS_FIFO_CTRL3, 0x0A);  // batch accelerometer at 26.7 kHz
  iisWrite(d, IIS_FIFO_CTRL4, 0x06);  // continuous mode
  iisWrite(d, IIS_CTRL1_XL, (0x05 << 5) | (d.fsCode << 2));
  delay(20);
  return true;
}

bool lsmWrite(Dev &d, uint8_t reg, uint8_t val) {
  d.wire->beginTransmission(d.addr);
  d.wire->write(reg);
  d.wire->write(val);
  return d.wire->endTransmission() == 0;
}

bool lsmRead(Dev &d, uint8_t reg, uint8_t *buf, uint8_t n) {
  d.wire->beginTransmission(d.addr);
  d.wire->write(reg);
  if (d.wire->endTransmission(false) != 0) return false;
  if (d.wire->requestFrom(d.addr, n) != n) return false;
  for (uint8_t i = 0; i < n; i++) buf[i] = d.wire->read();
  return true;
}

bool lsmStart(Dev &d) {
  uint8_t id = 0;
  if (!lsmRead(d, LSM_WHO_AM_I, &id, 1) || id != 0x70) return false;
  if (!lsmWrite(d, LSM_CTRL3, 0x01)) return false;  // software reset
  delay(20);
  bool ok = lsmWrite(d, LSM_CTRL3, 0x44);           // BDU + auto-increment
  ok &= lsmWrite(d, LSM_CTRL8, 0x01);               // +-4 g, 0.122 mg/LSB
  ok &= lsmWrite(d, LSM_CTRL6, 0x02);               // +-500 dps, 17.5 mdps/LSB
  ok &= lsmWrite(d, LSM_CTRL1, 0x09);               // accelerometer 960 Hz
  ok &= lsmWrite(d, LSM_CTRL2, 0x09);               // gyroscope 960 Hz
  delay(50);
  return ok;
}

// ---- freeing a held I2C bus -------------------------------------------------------------------------------
// A Teensy that restarts in the middle of an I2C read leaves the sensor waiting for clock pulses with the data
// line held low, and the bus stays blocked until the clock is pulsed or the sensor loses power. The Wire
// library pulses the clock only when it has seen the bus become busy itself, which a fresh start has not.

struct I2cPort { TwoWire *wire; const char *name; uint8_t sda, scl; bool held, freed; };
I2cPort i2cPorts[3] = {{&Wire, "Wire", 18, 19, false, false}, {&Wire1, "Wire1", 17, 16, false, false},
                       {&Wire2, "Wire2", 25, 24, false, false}};

// Open-drain by hand: a line is pulled low or let go, never driven high.
void i2cLine(uint8_t pin, bool high) {
  if (high) {
    pinMode(pin, INPUT_PULLUP);
  } else {
    digitalWrite(pin, LOW);
    pinMode(pin, OUTPUT);
  }
  delayMicroseconds(5);
}

bool i2cIdle(const I2cPort &p) { return digitalRead(p.sda) && digitalRead(p.scl); }

// Nine clock pulses with the data line let go: whatever bit the sensor had reached, one of them is the
// acknowledge it does not get, and it lets go. A stop condition ends the transfer. The pins are left as plain
// inputs, so Wire's begin() has to follow. Returns true when both lines are high at the end.
bool i2cFree(const I2cPort &p) {
  i2cLine(p.sda, true);
  i2cLine(p.scl, true);
  if (!digitalRead(p.scl)) return false;  // the clock line itself is held: pulses cannot help
  for (int i = 0; i < 9; i++) { i2cLine(p.scl, false); i2cLine(p.scl, true); }
  i2cLine(p.scl, false);
  i2cLine(p.sda, false);
  i2cLine(p.scl, true);
  i2cLine(p.sda, true);
  return i2cIdle(p);
}

// Start a port for the sensors on it, freeing it first if a line is held low. A bus that is idle gets no pulses.
void i2cBegin(I2cPort &p) {
  i2cLine(p.sda, true);
  i2cLine(p.scl, true);
  if (!i2cIdle(p)) {
    p.held = true;
    p.freed = i2cFree(p);
  }
  p.wire->begin();
  p.wire->setClock(400000);
}

I2cPort &i2cPortOf(const TwoWire *wire) {
  for (int p = 0; p < 2; p++) if (i2cPorts[p].wire == wire) return i2cPorts[p];
  return i2cPorts[2];
}

// For the self-test: start reading WHO_AM_I by hand and stop with the clock high while the sensor sends the
// first bit, a 0 (the value is 0x70). That is the state a restart in the middle of a read leaves behind.
// Returns true when the sensor then holds the data line low.
bool i2cByteOut(const I2cPort &p, uint8_t value) {  // returns true when the sensor acknowledges
  for (int bit = 7; bit >= 0; bit--) {
    i2cLine(p.sda, (value >> bit) & 1);
    i2cLine(p.scl, true);
    i2cLine(p.scl, false);
  }
  i2cLine(p.sda, true);
  i2cLine(p.scl, true);
  bool ack = !digitalRead(p.sda);
  i2cLine(p.scl, false);
  return ack;
}

bool i2cHold(const I2cPort &p, uint8_t addr) {
  i2cLine(p.sda, true);
  i2cLine(p.scl, true);
  i2cLine(p.sda, false);  // start
  i2cLine(p.scl, false);
  bool ack = i2cByteOut(p, (uint8_t)(addr << 1)) && i2cByteOut(p, LSM_WHO_AM_I);
  i2cLine(p.sda, true);   // repeated start
  i2cLine(p.scl, true);
  i2cLine(p.sda, false);
  i2cLine(p.scl, false);
  ack = ack && i2cByteOut(p, (uint8_t)(addr << 1 | 1));
  i2cLine(p.sda, true);
  i2cLine(p.scl, true);
  return ack && !digitalRead(p.sda);
}

// Called from the sampling interrupt: one sample into a device's ring.
inline void ringPut(Dev &d, const void *sample) {
  uint32_t next = d.head + 1 == d.cap ? 0 : d.head + 1;
  if (next == d.tail) { d.flags |= FLAG_LOST; return; }  // main loop fell behind: sample dropped, flagged
  memcpy(d.ring + (size_t)d.head * d.s.sampleBytes, sample, d.s.sampleBytes);
  d.head = next;
  d.written++;
}

uint8_t fifoBuf[64 * 7];
volatile uint32_t tickCount = 0;

void sampleTick() {
  tickCount++;
  for (int i = 0; i < nDevs; i++) {
    Dev &d = devs[i];
    if (!d.on) continue;
    if (d.kind == PART_IIS3DWB) {
      uint8_t st[2];
      iisRead(d, IIS_FIFO_STAT1, st, 2);
      int n = ((st[1] & 0x03) << 8) | st[0];
      if (st[1] & 0x40) d.flags |= FLAG_LOST;  // the chip's FIFO overran
      while (n > 0) {
        int k = n > 64 ? 64 : n;
        iisRead(d, IIS_FIFO_TAG, fifoBuf, (size_t)k * 7);
        for (int w = 0; w < k; w++) {
          uint8_t *p = &fifoBuf[w * 7];
          if ((p[0] >> 3) != 0x02) { d.flags |= FLAG_READ_ERROR; continue; }  // not an accelerometer word
          ringPut(d, p + 1);  // x, y, z low byte first: already the file's sample layout
        }
        n -= k;
      }
      d.anchorUs = micros64();
    } else if (d.kind == PART_LSM6DSV16X) {
      uint8_t b[12];
      int16_t v[6];
      if (lsmRead(d, LSM_OUT_G, b, 12)) {  // gyro x, y, z then accelerometer x, y, z
        for (int c = 0; c < 3; c++) {
          v[c] = (int16_t)(b[7 + 2 * c] << 8 | b[6 + 2 * c]);      // accelerometer first in the file
          v[3 + c] = (int16_t)(b[1 + 2 * c] << 8 | b[2 * c]);
        }
        ringPut(d, v);
      } else {
        d.flags |= FLAG_READ_ERROR;
      }
      d.anchorUs = micros64();
    } else if (d.kind == PART_CR4110 && tickCount % 10 == 0) {
      float pinVolts = analogRead(d.pin) * 3.3f / 4095.0f;
      float amps = pinVolts / d.divider * d.ampsPerVolt + d.offsetAmps;
      ringPut(d, &amps);
      d.anchorUs = micros64();
    }
  }
}

IntervalTimer rxTimer, sampleTimer;

// ---- GPS PPS: every rising edge is stamped with the node clock in its own interrupt ---------------------

volatile uint64_t ppsStamp[8];
volatile uint8_t ppsWrite = 0, ppsRead = 0;
int ppsPin = -1;

void ppsEdge() {
  uint64_t t = micros64();
  uint8_t next = (uint8_t)((ppsWrite + 1) & 7);
  if (next != ppsRead) {
    ppsStamp[ppsWrite] = t;
    ppsWrite = next;
  }
}

// ---- board services for the node core -------------------------------------------------------------------

SdFs sd;

class TeensyHal : public Hal {
 public:
  bool cardOk = false;
  uint64_t freeBytes = 0;
  FsFile wr;
  bool wrOpen = false, wrPreallocated = false;
  uint32_t fill = 0;

  uint64_t micros64() override { return ::micros64(); }
  uint64_t storageFree() override { return freeBytes; }
  const char *board() override { return "teensy41"; }
  void send(const uint8_t *data, size_t n) override {
    delayMicroseconds(REPLY_DELAY_US);
    Serial1.write(data, n);
  }
  void idle() override { yield(); }

  void measureFree() {  // slow on a large card, so only at boot and after a run
    if (cardOk) freeBytes = (uint64_t)sd.freeClusterCount() * sd.bytesPerCluster();
  }

  bool fileSize(const char *name, uint32_t *size) override {
    FsFile f;
    if (!cardOk || !f.open(name, O_RDONLY)) return false;
    bool isFile = f.isFile();
    *size = (uint32_t)f.fileSize();
    f.close();
    return isFile;
  }
  int fileRead(const char *name, uint32_t offset, uint8_t *buf, int n) override {
    FsFile f;
    if (!cardOk || !f.open(name, O_RDONLY)) return -1;
    int got = f.seekSet(offset) ? f.read(buf, (size_t)n) : -1;
    f.close();
    return got;
  }
  bool fileCreate(const char *name) override {
    if (!cardOk || wrOpen) return false;
    if (!wr.open(name, O_WRONLY | O_CREAT | O_TRUNC)) return false;
    wrOpen = true;
    fill = 0;
    // Run files get their space up front, which keeps card writes short; the unused part is cut off on close.
    wrPreallocated = strncmp(name, "run_", 4) == 0 && freeBytes > (2ull << 30) && wr.preAllocate(1ull << 30);
    return true;
  }
  bool fileAppend(const uint8_t *data, uint32_t n) override {
    if (!wrOpen) return false;
    while (n) {
      uint32_t k = WRITE_CHUNK - fill < n ? WRITE_CHUNK - fill : n;
      memcpy(chunk + fill, data, k);
      fill += k; data += k; n -= k;
      if (fill == WRITE_CHUNK && !flush()) return false;
    }
    return true;
  }
  bool flush() {
    bool ok = wr.write(chunk, fill) == fill;
    if (freeBytes >= fill) freeBytes -= fill;
    fill = 0;
    return ok;
  }
  // Writes the buffered bytes and the file's length to the card, so that a power loss costs only what
  // came after. Without it a preallocated file shows no valid data until it is closed.
  bool fileSync() override {
    if (!wrOpen) return true;
    return (fill == 0 || flush()) && wr.sync();
  }
  bool fileClose() override {
    if (!wrOpen) return false;
    bool ok = fill == 0 || flush();
    if (wrPreallocated) ok = wr.truncate() && ok;
    ok = wr.close() && ok;
    wrOpen = false;
    return ok;
  }
  bool fileDelete(const char *name) override { return cardOk && sd.remove(name); }
  bool fileAt(int index, char *name, size_t cap, uint32_t *size) override {
    FsFile root, entry;
    if (!cardOk || !root.open("/")) return false;
    bool found = false;
    for (int i = 0; entry.openNext(&root, O_RDONLY); ) {
      if (entry.isFile() && !entry.isHidden()) {
        if (i++ == index) {
          entry.getName(name, cap);
          *size = (uint32_t)entry.fileSize();
          found = true;
        }
      }
      entry.close();
      if (found) break;
    }
    root.close();
    return found;
  }

  // -- configuration -> device table --
  void applyConfig(const char *json, size_t n) override {
    sampleTimer.end();
    for (int i = 0; i < nDevs; i++) devs[i].on = false;
    nDevs = 0;
    arenaUsed = 0;
    const char *end = json + n, *devices = jsonFind(json, end, "devices"), *buses = jsonFind(json, end, "buses");
    if (!devices) return;
    const char *pos = devices, *key, *dev;
    int keyLen;
    while (nDevs < MAX_DEVS && jsonNext(pos, end, key, keyLen, dev)) {
      Dev &d = devs[nDevs];
      memset(&d, 0, sizeof(d));
      d.kind = streamFromConfig(key, keyLen, dev, end, d.s);
      if (d.kind == PART_UNKNOWN) continue;
      char busId[32] = "", port[16] = "", text[16] = "";
      jsonGetStr(dev, end, "bus", busId, sizeof(busId));
      jsonGetStr(jsonFind(buses, end, busId), end, "port", port, sizeof(port));
      const char *pins = jsonFind(dev, end, "pins"), *settings = jsonFind(dev, end, "settings");
      uint32_t ringSamples = 64;
      if (d.kind == PART_IIS3DWB) {
        d.spi = strcmp(port, "SPI1") == 0 ? &SPI1 : &SPI;
        d.cs = (uint8_t)jsonGetNum(pins, end, "cs", 10);
        int fs = (int)jsonGetNum(settings, end, "full_scale_g", 4);
        d.fsCode = fs == 2 ? 0 : fs == 16 ? 1 : fs == 8 ? 3 : 2;
        pinMode(d.cs, OUTPUT);
        digitalWriteFast(d.cs, HIGH);
        ringSamples = 8192;  // 0.31 s at 26.7 kHz; card writes can stall for tens of ms
      } else if (d.kind == PART_LSM6DSV16X) {
        d.wire = strcmp(port, "Wire1") == 0 ? &Wire1 : strcmp(port, "Wire2") == 0 ? &Wire2 : &Wire;
        d.addr = (uint8_t)jsonGetNum(dev, end, "address", 0x6B);
        i2cBegin(i2cPortOf(d.wire));
        ringSamples = 256;
      } else if (d.kind == PART_ICS43434) {
        jsonGetStr(jsonFind(dev, end, "straps"), end, "select", text, sizeof(text));
        d.queue = strcmp(text, "right") == 0 ? &queueRight : &queueLeft;
      } else if (d.kind == PART_CR4110) {
        d.pin = (uint8_t)jsonGetNum(pins, end, "out", 14);
        double top = 0, bottom = 0;
        const char *c = jsonFind(dev, end, "components");
        if (c && *c == '[') {  // walk the component list for the two divider resistors
          c = jsonSkipWs(c + 1, end);
          while (c < end && *c == '{') {
            char role[24] = "";
            jsonGetStr(c, end, "role", role, sizeof(role));
            if (strcmp(role, "divider top") == 0) top = jsonGetNum(c, end, "value_ohm", 0);
            if (strcmp(role, "divider bottom") == 0) bottom = jsonGetNum(c, end, "value_ohm", 0);
            c = jsonSkipWs(jsonSkipValue(c, end), end);
            if (c < end && *c == ',') c = jsonSkipWs(c + 1, end);
          }
        }
        d.divider = (top > 0 && bottom > 0) ? (float)(bottom / (top + bottom)) : 1.0f;
        const char *cal = jsonFind(dev, end, "calibration");
        double nominal = jsonGetNum(settings, end, "range_a", 10) / jsonGetNum(settings, end, "turns", 1) / 5.0;
        d.ampsPerVolt = (float)jsonGetNum(cal, end, "gain_a_per_v", nominal);
        d.offsetAmps = (float)jsonGetNum(cal, end, "offset_a", 0);
      }
      if (d.kind != PART_ICS43434) {
        size_t bytes = (size_t)ringSamples * d.s.sampleBytes;
        if (arenaUsed + bytes > sizeof(arena)) continue;  // no room: the device is left out of the table
        d.ring = arena + arenaUsed;
        d.cap = ringSamples;
        arenaUsed += bytes;
      }
      nDevs++;
    }
    sampleTimer.begin(sampleTick, SAMPLE_TICK_US);
    sampleTimer.priority(96);
  }

  int streamCount() override { return nDevs; }
  const StreamInfo &stream(int i) override { return devs[i].s; }

  bool streamStart(int i) override {
    Dev &d = devs[i];
    d.on = false;
    bool ok = true;
    // Start-up talks to the sensor from the main loop, so the sampling interrupt must not use the bus.
    sampleTimer.end();
    if (d.kind == PART_IIS3DWB) ok = iisStart(d);
    if (d.kind == PART_LSM6DSV16X) ok = lsmStart(d);
    if (d.kind == PART_ICS43434) { d.queue->clear(); d.queue->begin(); }
    d.head = d.tail = 0;
    d.written = d.taken = 0;
    d.flags = 0;
    d.anchorUs = ::micros64();
    d.on = ok;
    sampleTimer.begin(sampleTick, SAMPLE_TICK_US);
    sampleTimer.priority(96);
    return ok;
  }

  void streamStop(int i) override {
    Dev &d = devs[i];
    d.on = false;
    if (d.kind == PART_ICS43434) { d.queue->end(); d.queue->clear(); }
  }

  int streamRead(int i, uint8_t *buf, int maxSamples, uint64_t *tFirstUs, uint16_t *flags) override {
    Dev &d = devs[i];
    *flags = 0;
    if (!d.on) return 0;
    if (d.kind == PART_ICS43434) {  // audio blocks of 128 samples, queued by the audio library
      int blocks = d.queue->available(), n = 0;
      uint64_t now = ::micros64();
      *tFirstUs = now - (uint64_t)((double)blocks * 128.0 / d.s.rateHz * 1e6);
      while (blocks-- > 0 && n + 128 <= maxSamples) {
        memcpy(buf + (size_t)n * 2, d.queue->readBuffer(), 256);
        d.queue->freeBuffer();
        n += 128;
      }
      if (AudioMemoryUsageMax() >= 118) { *flags |= FLAG_LOST; AudioMemoryUsageMaxReset(); }  // audio blocks ran out
      return n;
    }
    noInterrupts();
    uint32_t head = d.head;
    uint64_t written = d.written, anchor = d.anchorUs;
    uint16_t f = d.flags;
    d.flags = 0;
    interrupts();
    int n = 0;
    while (d.tail != head && n < maxSamples) {
      memcpy(buf + (size_t)n * d.s.sampleBytes, d.ring + (size_t)d.tail * d.s.sampleBytes, d.s.sampleBytes);
      d.tail = d.tail + 1 == d.cap ? 0 : d.tail + 1;
      n++;
    }
    if (n == 0) { noInterrupts(); d.flags |= f; interrupts(); return 0; }
    // The newest sample was taken at `anchor`; count back at the nominal rate to the first one returned.
    *tFirstUs = anchor - (uint64_t)((double)(written - 1 - d.taken) / d.s.rateHz * 1e6);
    d.taken += (uint64_t)n;
    *flags = f;
    return n;
  }

  // -- GPS PPS input --
  void ppsBegin(int pin) override {
    if (ppsPin >= 0) detachInterrupt(digitalPinToInterrupt(ppsPin));
    ppsPin = pin;
    ppsRead = ppsWrite;
    if (pin < 0) return;
    pinMode(pin, INPUT_PULLDOWN);  // an unconnected PPS wire reads 0 instead of counting noise as pulses
    attachInterrupt(digitalPinToInterrupt(pin), ppsEdge, RISING);
    // Pin interrupts run ahead of the sampling timer (priority 96) and the bus timer (128), so that a
    // sensor read in progress does not delay the stamp. No other pin interrupt is in use.
    NVIC_SET_PRIORITY(IRQ_GPIO6789, 32);
  }
  int ppsTake(uint64_t *times, int max) override {
    int n = 0;
    noInterrupts();
    while (ppsRead != ppsWrite && n < max) {
      times[n++] = ppsStamp[ppsRead];
      ppsRead = (uint8_t)((ppsRead + 1) & 7);
    }
    interrupts();
    return n;
  }

  // -- outputs --
  void outputMode(int pin) override { pinMode(pin, OUTPUT); }
  void outputWrite(int pin, int level) override {
    if (level <= 0) digitalWrite(pin, LOW);
    else if (level >= 255) digitalWrite(pin, HIGH);
    else analogWrite(pin, level);  // dimming: on pins with PWM only
  }

  // -- self-tests --
  bool selftest(const char *name, const char *args, const char *argsEnd, char *out, size_t cap) override {
    for (int i = 0; i < nDevs; i++)
      if (devs[i].on) { snprintf(out, cap, "{\"test\":\"%s\",\"error\":\"a stream is active\"}", name); return true; }
    if (strcmp(name, "spi_whoami") == 0) {
      sampleTimer.end();
      int o = snprintf(out, cap, "{\"test\":\"spi_whoami\",\"found\":{");
      bool first = true;
      for (int i = 0; i < nDevs; i++) {
        if (devs[i].kind != PART_IIS3DWB) continue;
        uint8_t id = 0;
        iisRead(devs[i], IIS_WHO_AM_I, &id, 1);
        o += snprintf(out + o, cap - (size_t)o, "%s\"%s\":\"0x%02X\"", first ? "" : ",", devs[i].s.device, id);
        first = false;
      }
      snprintf(out + o, cap - (size_t)o, "}}");
      sampleTimer.begin(sampleTick, SAMPLE_TICK_US);
      return true;
    }
    if (strcmp(name, "i2c_scan") == 0) {  // only the ports that carry a configured I2C device
      TwoWire *ports[3] = {&Wire, &Wire1, &Wire2};
      const char *names[3] = {"Wire", "Wire1", "Wire2"};
      int o = snprintf(out, cap, "{\"test\":\"i2c_scan\",\"found\":{");
      bool firstPort = true;
      for (int p = 0; p < 3; p++) {
        bool used = false;
        for (int i = 0; i < nDevs; i++) used |= devs[i].kind == PART_LSM6DSV16X && devs[i].wire == ports[p];
        if (!used) continue;
        o += snprintf(out + o, cap - (size_t)o, "%s\"%s\":[", firstPort ? "" : ",", names[p]);
        firstPort = false;
        bool firstAddr = true;
        for (uint8_t a = 0x08; a < 0x78; a++) {
          ports[p]->beginTransmission(a);
          if (ports[p]->endTransmission() == 0) {
            o += snprintf(out + o, cap - (size_t)o, "%s\"0x%02X\"", firstAddr ? "" : ",", a);
            firstAddr = false;
          }
        }
        o += snprintf(out + o, cap - (size_t)o, "]");
      }
      snprintf(out + o, cap - (size_t)o, "}}");
      return true;
    }
    if (strcmp(name, "i2c_free") == 0) return i2cFreeTest(args, argsEnd, out, cap);
    if (strcmp(name, "sd_speed") == 0) {
      uint32_t mb = (uint32_t)jsonGetNum(args, argsEnd, "size_mb", 16);
      if (mb < 1) mb = 1;
      if (mb > 64) mb = 64;
      FsFile f;
      if (!cardOk || wrOpen || !f.open("sd_speed.bin", O_RDWR | O_CREAT | O_TRUNC)) {
        snprintf(out, cap, "{\"test\":\"sd_speed\",\"error\":\"no card or file busy\"}");
        return true;
      }
      for (uint32_t i = 0; i < WRITE_CHUNK; i++) chunk[i] = (uint8_t)i;
      uint32_t chunks = mb * 1024 * 1024 / WRITE_CHUNK, slowest = 0;
      bool ok = true;
      uint32_t t0 = micros();
      for (uint32_t k = 0; k < chunks && ok; k++) {
        uint32_t t = micros();
        ok = f.write(chunk, WRITE_CHUNK) == WRITE_CHUNK;
        uint32_t dt = micros() - t;
        if (dt > slowest) slowest = dt;
      }
      f.sync();
      float writeS = (micros() - t0) / 1e6f;
      f.seekSet(0);
      t0 = micros();
      for (uint32_t k = 0; k < chunks && ok; k++) ok = f.read(chunk, WRITE_CHUNK) == (int)WRITE_CHUNK;
      float readS = (micros() - t0) / 1e6f;
      f.close();
      sd.remove("sd_speed.bin");
      snprintf(out, cap, "{\"test\":\"sd_speed\",\"ok\":%s,\"size_mb\":%lu,\"write_mb_per_s\":%.2f,"
               "\"read_mb_per_s\":%.2f,\"slowest_write_ms\":%.2f}",
               ok ? "true" : "false", (unsigned long)mb, mb / writeS, mb / readS, slowest / 1000.0f);
      return true;
    }
    return false;
  }

  // Self-test "i2c_free": make the first sensor on each I2C port hold its data line, then see whether the Wire
  // library alone gets it back and whether i2cBegin does. With "leave":1 the lines stay held, for a restart
  // without a power cut: the start-up has to free them.
  bool i2cFreeTest(const char *args, const char *argsEnd, char *out, size_t cap) {
    bool leave = args && jsonGetNum(args, argsEnd, "leave", 0) != 0;
    sampleTimer.end();
    int o = snprintf(out, cap, "{\"test\":\"i2c_free\",\"ports\":{");
    bool first = true;
    for (I2cPort &p : i2cPorts) {
      Dev *d = nullptr;
      for (int i = nDevs - 1; i >= 0; i--) if (devs[i].kind == PART_LSM6DSV16X && devs[i].wire == p.wire) d = &devs[i];
      if (!d) continue;
      bool held = i2cHold(p, d->addr);
      o += snprintf(out + o, cap - (size_t)o, "%s\"%s\":{\"held\":%s", first ? "" : ",", p.name, held ? "true" : "false");
      first = false;
      if (!leave) {
        uint8_t id = 0;
        p.wire->begin();
        p.wire->setClock(400000);
        bool alone = lsmRead(*d, LSM_WHO_AM_I, &id, 1) && id == 0x70;
        if (alone) i2cHold(p, d->addr);  // the library got it back: hold it again for i2cBegin
        I2cPort before = p;               // the status line on USB is about real start-ups, not this test
        p.held = false;
        i2cBegin(p);
        bool used = p.held;               // false: the line was not held any more, so nothing was shown
        p.held = before.held;
        p.freed = before.freed;
        id = 0;
        bool freed = lsmRead(*d, LSM_WHO_AM_I, &id, 1) && id == 0x70;
        o += snprintf(out + o, cap - (size_t)o, ",\"wire_alone\":%s,\"free_used\":%s,\"after_free\":%s",
                      alone ? "true" : "false", used ? "true" : "false", freed ? "true" : "false");
      }
      o += snprintf(out + o, cap - (size_t)o, "}");
    }
    snprintf(out + o, cap - (size_t)o, "}}");
    if (!leave) sampleTimer.begin(sampleTick, SAMPLE_TICK_US);
    return true;
  }

 private:
  uint8_t chunk[WRITE_CHUNK];
};

TeensyHal hal;
Node *node = nullptr;

void rxTick() {
  while (Serial1.available()) node->feed((uint8_t)Serial1.read(), micros64());
}

// ---- identity in EEPROM, USB console ------------------------------------------------------------------------

struct Identity { char magic[2]; uint8_t address; char name[24]; };

Identity loadIdentity() {
  Identity id;
  EEPROM.get(0, id);
  if (id.magic[0] != 'R' || id.magic[1] != 'K' || id.address == 0) {
    id = Identity{{'R', 'K'}, 2, "teensy_a"};
  }
  id.name[sizeof(id.name) - 1] = 0;
  return id;
}

void usbConsole() {
  static char line[64];
  static size_t len = 0;
  while (Serial.available()) {
    char ch = (char)Serial.read();
    if (ch != '\n' && ch != '\r') { if (len < sizeof(line) - 1) line[len++] = ch; continue; }
    line[len] = 0;
    len = 0;
    int address;
    char name[24];
    if (sscanf(line, "id %d %23s", &address, name) == 2 && address > 0 && address < 255) {
      Identity id{{'R', 'K'}, (uint8_t)address, ""};
      snprintf(id.name, sizeof(id.name), "%s", name);
      EEPROM.put(0, id);
      Serial.printf("stored: address %d, name %s. Restarting.\n", address, name);
      delay(100);
      SCB_AIRCR = 0x05FA0004;  // restart
    } else if (strcmp(line, "status") == 0) {
      Serial.printf("address %d  name %s  state %s  card %s  free %llu MB  streams %d\n", node->address, node->name,
                    node->state(), hal.cardOk ? "ok" : "MISSING", hal.freeBytes >> 20, nDevs);
      for (int i = 0; i < nDevs; i++) Serial.printf("  %s  %.0f Hz  %s\n", devs[i].s.device, devs[i].s.rateHz, devs[i].s.dtype);
      for (const I2cPort &p : i2cPorts)
        if (p.held) Serial.printf("  %s was held low when it was started: %s\n", p.name, p.freed ? "freed" : "NOT freed");
    } else if (strcmp(line, "ls") == 0) {
      char fname[80];
      uint32_t size;
      for (int i = 0; hal.fileAt(i, fname, sizeof(fname), &size); i++) Serial.printf("  %10lu  %s\n", (unsigned long)size, fname);
    } else if (line[0]) {
      Serial.println("commands: id <address> <name> | status | ls");
    }
  }
}

DMAMEM uint8_t serialRx[2048], serialTx[2048];
DMAMEM char bootConfig[16384];

void setup() {
  Serial.begin(115200);
  AudioMemory(120);
  analogReadResolution(12);
  analogReadAveraging(16);
  SPI.begin();
  SPI.beginTransaction(iisSpi);  // first transfer sets the mode-3 clock idle level (see iis3dwb_x3_bringup)
  SPI.transfer(0x00);
  SPI.endTransaction();

  Identity id = loadIdentity();
  static Node theNode(hal, id.address, id.name);
  node = &theNode;

  hal.cardOk = sd.begin(SdioConfig(FIFO_SDIO));
  hal.measureFree();
  uint32_t size;
  if (hal.fileSize("node.json", &size) && size <= sizeof(bootConfig) &&
      hal.fileRead("node.json", 0, (uint8_t *)bootConfig, (int)size) == (int)size) {
    node->loadConfig(bootConfig, size);
    node->resumeRun();
  }

  Serial1.addMemoryForRead(serialRx, sizeof(serialRx));
  Serial1.addMemoryForWrite(serialTx, sizeof(serialTx));
  Serial1.begin(BUS_BAUD);
  rxTimer.begin(rxTick, RX_TICK_US);
  rxTimer.priority(64);
}

void loop() {
  static bool wasRunning = false;
  node->service();
  bool running = strcmp(node->state(), "running") == 0;
  if (wasRunning && !running) hal.measureFree();
  wasRunning = running;
  usbConsole();
}
