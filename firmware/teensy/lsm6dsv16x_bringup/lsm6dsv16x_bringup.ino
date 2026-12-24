// LSM6DSV16X bring-up on Teensy 4.1: 3x SparkFun Micro 6DoF IMU (LSM6DSV16X, part 21336), Qwiic / I2C.
// Board: Teensy 4.1.  No extra libraries (raw registers, checked against ST's lsm6dsv16x_reg.h).
//
// The LSM6DSV16X has only two I2C addresses (0x6A / 0x6B), so three boards cannot share one bus.
// Teensy 4.1 has three I2C buses; this sketch scans all three at both addresses:
//   Wire  : SDA 18, SCL 19
//   Wire1 : SDA 17, SCL 16
//   Wire2 : SDA 25, SCL 24
// Simplest wiring: one IMU per bus (Qwiic-to-pin cable: red 3.3V, black GND, blue SDA, yellow SCL).
// If two share a bus, change the address jumper on one of them so they differ.
//
// What it checks, per IMU:
//   1. WHO_AM_I = 0x70 (right chip, bus works)
//   2. Actual read rate the bus achieves
//   3. Accel (g), gyro (deg/s), chip temperature
//   4. Tilt two ways: accel-only, and accel+gyro (complementary filter)
// Pass: flat on the bench -> |a| ~ 1.00 g, gyro ~ 0 after bias cal, both tilt estimates agree.
// Then shake it sideways WITHOUT tilting it: accel-only tilt jumps, fused tilt should stay much steadier.
// That difference is why the deck/simulator tilt needs the gyro.
//
// Serial output (10 Hz): one line per IMU.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

#include <Wire.h>

// ---- registers (LSM6DSV16X) ----
const uint8_t REG_WHO_AM_I = 0x0F;  // expect 0x70
const uint8_t REG_CTRL1    = 0x10;  // accel ODR [3:0], mode [6:4]
const uint8_t REG_CTRL2    = 0x11;  // gyro ODR [3:0], mode [6:4]
const uint8_t REG_CTRL3    = 0x12;  // BDU bit6, IF_INC bit2, SW_RESET bit0
const uint8_t REG_CTRL6    = 0x15;  // gyro full scale [3:0]
const uint8_t REG_CTRL8    = 0x17;  // accel full scale [1:0]
const uint8_t REG_OUT_TEMP = 0x20;  // 0x20..0x21 temp, 0x22..0x27 gyro, 0x28..0x2D accel

const uint8_t ODR_960HZ = 0x09;
const uint8_t FS_XL_4G  = 0x01;     // 0.122 mg/LSB
const uint8_t FS_G_500  = 0x02;     // 17.5 mdps/LSB
const float   XL_G_PER_LSB  = 0.122e-3f;
const float   G_DPS_PER_LSB = 17.5e-3f;

const float TAU_S = 1.0f;           // complementary filter time constant: gyro above ~0.16 Hz, accel below

struct Imu {
  TwoWire *bus;
  const char *busName;
  uint8_t addr;
  float ax, ay, az, gx, gy, gz, tC;
  float gbx, gby, gbz;              // gyro bias (deg/s)
  float rollF, pitchF;              // fused tilt (deg)
  uint32_t lastUs;
  uint32_t reads, errors;
};

const int MAX_IMU = 6;
Imu imu[MAX_IMU];
int nImu = 0;

bool wr(Imu &m, uint8_t reg, uint8_t val) {
  m.bus->beginTransmission(m.addr);
  m.bus->write(reg);
  m.bus->write(val);
  return m.bus->endTransmission() == 0;
}

bool rd(Imu &m, uint8_t reg, uint8_t *buf, uint8_t n) {
  m.bus->beginTransmission(m.addr);
  m.bus->write(reg);
  if (m.bus->endTransmission(false) != 0) return false;
  if (m.bus->requestFrom(m.addr, n) != n) return false;
  for (uint8_t i = 0; i < n; i++) buf[i] = m.bus->read();
  return true;
}

bool configure(Imu &m) {
  if (!wr(m, REG_CTRL3, 0x01)) return false;          // software reset
  delay(20);
  bool ok = true;
  ok &= wr(m, REG_CTRL3, 0x44);                       // BDU + auto-increment
  ok &= wr(m, REG_CTRL8, FS_XL_4G);
  ok &= wr(m, REG_CTRL6, FS_G_500);
  ok &= wr(m, REG_CTRL1, ODR_960HZ);                  // high-performance mode (mode bits = 0)
  ok &= wr(m, REG_CTRL2, ODR_960HZ);
  delay(50);
  return ok;
}

bool sample(Imu &m) {
  uint8_t b[14];
  if (!rd(m, REG_OUT_TEMP, b, 14)) { m.errors++; return false; }
  int16_t t  = (int16_t)(b[1]  << 8 | b[0]);
  int16_t gx = (int16_t)(b[3]  << 8 | b[2]);
  int16_t gy = (int16_t)(b[5]  << 8 | b[4]);
  int16_t gz = (int16_t)(b[7]  << 8 | b[6]);
  int16_t ax = (int16_t)(b[9]  << 8 | b[8]);
  int16_t ay = (int16_t)(b[11] << 8 | b[10]);
  int16_t az = (int16_t)(b[13] << 8 | b[12]);
  m.tC = t / 256.0f + 25.0f;
  m.gx = gx * G_DPS_PER_LSB - m.gbx;
  m.gy = gy * G_DPS_PER_LSB - m.gby;
  m.gz = gz * G_DPS_PER_LSB - m.gbz;
  m.ax = ax * XL_G_PER_LSB;
  m.ay = ay * XL_G_PER_LSB;
  m.az = az * XL_G_PER_LSB;
  m.reads++;
  return true;
}

void accelTilt(const Imu &m, float &roll, float &pitch) {
  roll  = atan2f(m.ay, m.az) * RAD_TO_DEG;
  pitch = atan2f(-m.ax, sqrtf(m.ay * m.ay + m.az * m.az)) * RAD_TO_DEG;
}

void scanBus(TwoWire *bus, const char *name) {
  bus->begin();
  bus->setClock(400000);
  const uint8_t addrs[2] = {0x6A, 0x6B};
  for (int k = 0; k < 2 && nImu < MAX_IMU; k++) {
    Imu &m = imu[nImu];
    memset(&m, 0, sizeof(Imu));
    m.bus = bus; m.busName = name; m.addr = addrs[k];
    uint8_t id = 0;
    if (!rd(m, REG_WHO_AM_I, &id, 1)) continue;
    Serial.print(name); Serial.print(" 0x"); Serial.print(m.addr, HEX);
    Serial.print("  WHO_AM_I=0x"); Serial.print(id, HEX);
    if (id != 0x70) { Serial.println("  (not an LSM6DSV16X, skipped)"); continue; }
    if (!configure(m)) { Serial.println("  config FAILED"); continue; }
    Serial.println("  OK");
    nImu++;
  }
}

void calibrateGyro() {
  Serial.println("Gyro bias cal: keep all IMUs still for 2 s...");
  const int N = 400;
  for (int i = 0; i < nImu; i++) { imu[i].gbx = imu[i].gby = imu[i].gbz = 0; }
  float sx[MAX_IMU] = {0}, sy[MAX_IMU] = {0}, sz[MAX_IMU] = {0};
  for (int n = 0; n < N; n++) {
    for (int i = 0; i < nImu; i++) {
      sample(imu[i]);
      sx[i] += imu[i].gx; sy[i] += imu[i].gy; sz[i] += imu[i].gz;
    }
    delay(5);
  }
  for (int i = 0; i < nImu; i++) {
    imu[i].gbx = sx[i] / N; imu[i].gby = sy[i] / N; imu[i].gbz = sz[i] / N;
    sample(imu[i]);
    accelTilt(imu[i], imu[i].rollF, imu[i].pitchF);
    imu[i].lastUs = micros();
    imu[i].reads = 0; imu[i].errors = 0;
  }
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("lsm6dsv16x_bringup start");
  scanBus(&Wire,  "Wire(18/19)");
  scanBus(&Wire1, "Wire1(17/16)");
  scanBus(&Wire2, "Wire2(25/24)");
  Serial.print("IMUs found: "); Serial.println(nImu);
  if (nImu == 0) {
    Serial.println("None found: check 3.3V/GND, SDA/SCL not swapped, Qwiic cable seated.");
    return;
  }
  calibrateGyro();
  Serial.println("imu,bus,addr,ax_g,ay_g,az_g,|a|_g,gx_dps,gy_dps,gz_dps,roll_acc,pitch_acc,roll_fused,pitch_fused,temp_C,reads_per_s,errors");
}

uint32_t lastPrint = 0;

void loop() {
  if (nImu == 0) return;
  for (int i = 0; i < nImu; i++) {
    Imu &m = imu[i];
    if (!sample(m)) continue;
    uint32_t now = micros();
    float dt = (now - m.lastUs) * 1e-6f;
    m.lastUs = now;
    float ra, pa;
    accelTilt(m, ra, pa);
    float alpha = TAU_S / (TAU_S + dt);   // same time constant at any loop rate
    m.rollF  = alpha * (m.rollF  + m.gx * dt) + (1 - alpha) * ra;
    m.pitchF = alpha * (m.pitchF + m.gy * dt) + (1 - alpha) * pa;
  }
  delayMicroseconds(1000);   // plus ~0.4 ms of I2C per IMU: about 460 reads/s with three IMUs

  if (millis() - lastPrint >= 100) {
    float span = (millis() - lastPrint) / 1000.0f;
    lastPrint = millis();
    for (int i = 0; i < nImu; i++) {
      Imu &m = imu[i];
      float ra, pa;
      accelTilt(m, ra, pa);
      float amag = sqrtf(m.ax * m.ax + m.ay * m.ay + m.az * m.az);
      Serial.printf("%d,%s,0x%02X,%.4f,%.4f,%.4f,%.4f,%.2f,%.2f,%.2f,%.2f,%.2f,%.2f,%.2f,%.1f,%.0f,%lu\n",
                    i, m.busName, m.addr, m.ax, m.ay, m.az, amag, m.gx, m.gy, m.gz,
                    ra, pa, m.rollF, m.pitchF, m.tC, m.reads / span, (unsigned long)m.errors);
      m.reads = 0;
    }
  }
}
