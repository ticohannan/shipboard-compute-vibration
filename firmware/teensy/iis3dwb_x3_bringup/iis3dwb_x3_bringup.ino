// Three IIS3DWB vibration sensors (STEVAL-MKI208V1K kits) on one Teensy 4.1 SPI bus, read through the FIFO.
// iis3dwb_bringup reads one sensor without the FIFO; run that first on a new board.
// Board: Teensy 4.1.  Libraries: SPI (ships with Teensyduino). Registers checked against ST's iis3dwb_reg.h.
//
// Wiring (all three share SCK/MOSI/MISO; each gets its own CS):
//   Teensy 13 (SCK)  -> SPC/SCL   on every sensor
//   Teensy 11 (MOSI) -> SDI/SDA   on every sensor
//   Teensy 12 (MISO) <- SDO       on every sensor
//   Teensy 10 -> CS sensor 0,  Teensy 9 -> CS sensor 1,  Teensy 6 -> CS sensor 2
//   3.3V -> VDD and VDDIO, GND -> GND
// DIL24 adapter pins: 1 VDD, 2 VDDIO, 13 GND, 19 CS, 20 SCL, 21 SDA, 22 SDO.
//
// The IIS3DWB runs at a fixed 26.667 kHz. This sketch uses the chip's FIFO so no samples are lost.
//
// What it checks, once per second, per sensor:
//   samples/s  -> should be ~26,667 (a few % off is the chip's internal clock; note the exact number)
//   mean x/y/z -> the axis pointing up reads ~ +1 g, the others ~ 0 g
//   rms x/y/z  -> vibration level with gravity removed, in mg (quiet bench: a few mg)
//   tagErr     -> must be 0 (FIFO read framing is correct). If it is not 0, set BURST_WORDS = 1 below
//                 (reads one 7-byte word per transaction) and re-test.
//   ovr        -> must stay 0 (the Teensy keeps up)
//
// Serial commands (type in Serial Monitor, then Enter):
//   c0 / c1 / c2 -> capture 1 s (26,667 samples) from that sensor and dump CSV for an FFT.
//                   Copy the dump from the Serial Monitor into a .csv file.
//                   Tap the jig or hold a phone on vibrate against the sensor while capturing.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.

#include <SPI.h>

const uint8_t REG_WHO_AM_I   = 0x0F;  // expect 0x7B
const uint8_t REG_FIFO_CTRL3 = 0x09;  // BDR_XL [3:0]
const uint8_t REG_FIFO_CTRL4 = 0x0A;  // FIFO_MODE [2:0]
const uint8_t REG_CTRL1_XL   = 0x10;  // XL_EN [7:5], FS [3:2]
const uint8_t REG_CTRL3_C    = 0x12;  // BDU bit6, IF_INC bit2, SW_RESET bit0
const uint8_t REG_CTRL4_C    = 0x13;  // I2C_DISABLE bit2
const uint8_t REG_FIFO_STAT1 = 0x3A;  // DIFF_FIFO [7:0]
const uint8_t REG_FIFO_TAG   = 0x78;  // tag, then X_L..Z_H (7 bytes per FIFO word)

// Full scale: 0=+-2g (0.061 mg/LSB), 2=+-4g (0.122), 3=+-8g (0.244), 1=+-16g (0.488)
const uint8_t FS_CODE = 2;
const float   MG_PER_LSB = 0.122f;

const int NS = 3;
const int CS_PIN[NS] = {10, 9, 6};
SPISettings spiSet(10000000, MSBFIRST, SPI_MODE3);

struct Stats {
  bool ok;
  uint32_t n, tagErr, ovr;
  double sx, sy, sz, sxx, syy, szz;
};
Stats st[NS];

void wr(int s, uint8_t reg, uint8_t val) {
  SPI.beginTransaction(spiSet);
  digitalWriteFast(CS_PIN[s], LOW);
  SPI.transfer(reg & 0x7F);
  SPI.transfer(val);
  digitalWriteFast(CS_PIN[s], HIGH);
  SPI.endTransaction();
}

void rd(int s, uint8_t reg, uint8_t *buf, size_t n) {
  SPI.beginTransaction(spiSet);
  digitalWriteFast(CS_PIN[s], LOW);
  SPI.transfer(reg | 0x80);
  memset(buf, 0, n);
  SPI.transfer(buf, n);
  digitalWriteFast(CS_PIN[s], HIGH);
  SPI.endTransaction();
}

bool initSensor(int s) {
  uint8_t id = 0;
  for (int tries = 0; tries < 3 && id != 0x7B; tries++) { rd(s, REG_WHO_AM_I, &id, 1); delay(2); }
  Serial.printf("sensor %d (CS pin %d): WHO_AM_I=0x%02X %s\n", s, CS_PIN[s], id, id == 0x7B ? "OK" : "FAIL");
  if (id != 0x7B) return false;
  wr(s, REG_CTRL3_C, 0x01);           // software reset
  delay(20);
  wr(s, REG_CTRL3_C, 0x44);           // BDU + auto-increment
  wr(s, REG_CTRL4_C, 0x04);           // disable I2C so SPI is never misread
  wr(s, REG_FIFO_CTRL3, 0x0A);        // batch accel at 26.7 kHz
  wr(s, REG_FIFO_CTRL4, 0x06);        // continuous (stream) mode
  wr(s, REG_CTRL1_XL, (0x05 << 5) | (FS_CODE << 2));  // accel on, 26.7 kHz
  return true;
}

void resetStats(int s) {
  bool ok = st[s].ok;
  memset(&st[s], 0, sizeof(Stats));
  st[s].ok = ok;
}

// Read whatever is in the FIFO. If cap != nullptr, store raw samples there (up to capMax).
const int BURST_WORDS = 64;
uint8_t fbuf[BURST_WORDS * 7];

int drain(int s, int16_t *cap = nullptr, int capCount = 0, int capMax = 0) {
  uint8_t fs[2];
  rd(s, REG_FIFO_STAT1, fs, 2);
  int n = ((fs[1] & 0x03) << 8) | fs[0];
  if (fs[1] & 0x40) st[s].ovr++;
  int got = 0;
  while (n > 0) {
    int k = n > BURST_WORDS ? BURST_WORDS : n;
    rd(s, REG_FIFO_TAG, fbuf, k * 7);  // address rolls back to the tag after each 7-byte word
    for (int w = 0; w < k; w++) {
      uint8_t *p = &fbuf[w * 7];
      if ((p[0] >> 3) != 0x02) { st[s].tagErr++; continue; }  // 0x02 = accelerometer tag
      int16_t x = (int16_t)(p[2] << 8 | p[1]);
      int16_t y = (int16_t)(p[4] << 8 | p[3]);
      int16_t z = (int16_t)(p[6] << 8 | p[5]);
      if (cap && capCount + got < capMax) {
        int i = (capCount + got) * 3;
        cap[i] = x; cap[i + 1] = y; cap[i + 2] = z;
      }
      st[s].n++;
      st[s].sx += x; st[s].sy += y; st[s].sz += z;
      st[s].sxx += (double)x * x; st[s].syy += (double)y * y; st[s].szz += (double)z * z;
      got++;
    }
    n -= k;
  }
  return got;
}

const int CAP_N = 26667;
DMAMEM int16_t capBuf[CAP_N * 3];

void capture(int s) {
  if (s < 0 || s >= NS || !st[s].ok) { Serial.println("bad sensor index"); return; }
  Serial.printf("# capturing 1 s from sensor %d ...\n", s);
  resetStats(s);
  int have = 0;
  uint32_t t0 = micros();
  while (have < CAP_N && micros() - t0 < 3000000) have += drain(s, capBuf, have, CAP_N);
  uint32_t dt = micros() - t0;
  float fs = have / (dt * 1e-6f);
  Serial.printf("# sensor=%d samples=%d fs_measured=%.1f mg_per_lsb=%.3f\n", s, have, fs, MG_PER_LSB);
  Serial.println("i,x_mg,y_mg,z_mg");
  if (have > CAP_N) have = CAP_N;
  for (int i = 0; i < have; i++) {
    Serial.printf("%d,%.2f,%.2f,%.2f\n", i, capBuf[i * 3] * MG_PER_LSB,
                  capBuf[i * 3 + 1] * MG_PER_LSB, capBuf[i * 3 + 2] * MG_PER_LSB);
  }
  Serial.println("# end capture");
  for (int k = 0; k < NS; k++) { if (st[k].ok) { drain(k); resetStats(k); } }
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("iis3dwb_x3_bringup start");
  for (int s = 0; s < NS; s++) { pinMode(CS_PIN[s], OUTPUT); digitalWriteFast(CS_PIN[s], HIGH); }
  SPI.begin();
  // Dummy transfer with every CS high: on the Teensy 4 the clock line only switches to the
  // mode-3 idle level (high) on the first transfer. Without this, the first real read sees
  // an extra clock edge and WHO_AM_I comes back 0x00 (seen with iis3dwb_spi_probe).
  SPI.beginTransaction(spiSet);
  SPI.transfer(0x00);
  SPI.endTransaction();
  delay(10);
  int good = 0;
  for (int s = 0; s < NS; s++) { st[s].ok = initSensor(s); good += st[s].ok; }
  if (!good) Serial.println("No sensors: check CS pins, MISO/MOSI not swapped, 3.3V on VDD and VDDIO.");
  delay(50);
  for (int s = 0; s < NS; s++) if (st[s].ok) { drain(s); resetStats(s); }
  Serial.println("sensor,samples_per_s,mean_x_g,mean_y_g,mean_z_g,rms_x_mg,rms_y_mg,rms_z_mg,tagErr,ovr");
}

uint32_t lastPrint = 0;
String cmd;

void loop() {
  for (int s = 0; s < NS; s++) if (st[s].ok) drain(s);

  while (Serial.available()) {
    char ch = Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (cmd.length() == 2 && cmd[0] == 'c') capture(cmd[1] - '0');
      cmd = "";
    } else cmd += ch;
  }

  uint32_t now = millis();
  if (now - lastPrint >= 1000) {
    float span = (now - lastPrint) / 1000.0f;
    lastPrint = now;
    for (int s = 0; s < NS; s++) {
      if (!st[s].ok) continue;
      Stats &a = st[s];
      if (a.n == 0) { Serial.printf("%d,0,,,,,,,%lu,%lu\n", s, a.tagErr, a.ovr); continue; }
      double mx = a.sx / a.n, my = a.sy / a.n, mz = a.sz / a.n;
      double vx = a.sxx / a.n - mx * mx, vy = a.syy / a.n - my * my, vz = a.szz / a.n - mz * mz;
      Serial.printf("%d,%.0f,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f,%lu,%lu\n", s, a.n / span,
                    mx * MG_PER_LSB / 1000.0, my * MG_PER_LSB / 1000.0, mz * MG_PER_LSB / 1000.0,
                    sqrt(vx > 0 ? vx : 0) * MG_PER_LSB, sqrt(vy > 0 ? vy : 0) * MG_PER_LSB,
                    sqrt(vz > 0 ? vz : 0) * MG_PER_LSB, (unsigned long)a.tagErr, (unsigned long)a.ovr);
      resetStats(s);
    }
  }
}
