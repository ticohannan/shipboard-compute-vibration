// IIS3DWB bring-up on Teensy 4.1 over SPI.
//
// Checks WHO_AM_I, then reads every accelerometer sample (26.7 kHz output
// data rate) and prints the block average over USB serial, by default
// 100 lines per second:
//
//   t_ms,n,ax_g,ay_g,az_g,temp_C
//
// n is the number of samples averaged in the block; about 267 per 10 ms
// block means no samples were missed. Averaging every sample also acts as a
// simple anti-alias filter for the 100 Hz output.
//
// Wiring (STEVAL-MKIGIBV2 DIL24 adapter pin -> Teensy 4.1 pin):
//   1 VDD, 2 VDDIO -> 3.3V     13 GND -> GND
//   19 CS          -> 10       20 SCL (SPI clock) -> 13 (SCK)
//   21 SDA (SDI)   -> 11 (MOSI) 22 SDO-SA0 (SDO)  -> 12 (MISO)
//   14 INT1, 15 INT2 -> not connected
//
// Register values: IIS3DWB datasheet (STMicroelectronics).
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.

#include <SPI.h>

// ---- Settings ---------------------------------------------------------------
const uint8_t PIN_CS = 10;
const uint32_t SPI_CLOCK_HZ = 8000000;  // IIS3DWB maximum is 10 MHz
const uint32_t OUTPUT_PERIOD_US = 10000; // 100 lines per second

// Full scale: 0 = +-2 g, 1 = +-16 g, 2 = +-4 g, 3 = +-8 g (FS_XL bit codes)
const uint8_t FS_CODE = 0;
// Typical sensitivity in mg/LSB for each FS code, same order as above
const float SENS_MG_PER_LSB[4] = {0.061f, 0.488f, 0.122f, 0.244f};

// ---- IIS3DWB registers --------------------------------------------------------
const uint8_t REG_WHO_AM_I = 0x0F;  // reads 0x7B
const uint8_t REG_CTRL1_XL = 0x10;  // XL_EN[2:0] bits 7:5, FS[1:0] bits 3:2
const uint8_t REG_CTRL3_C = 0x12;   // BDU bit 6, IF_INC bit 2, SW_RESET bit 0
const uint8_t REG_STATUS = 0x1E;    // XLDA bit 0, TDA bit 2
const uint8_t REG_OUT_TEMP_L = 0x20;
const uint8_t REG_OUTX_L_A = 0x28;  // X, Y, Z: 6 bytes, little endian

const uint8_t WHO_AM_I_VALUE = 0x7B;
const uint8_t XL_EN_ON = 0xA0;       // XL_EN = 101
const uint8_t CTRL3_BDU_IFINC = 0x44;

SPISettings spiSettings(SPI_CLOCK_HZ, MSBFIRST, SPI_MODE3);

uint8_t readReg(uint8_t reg) {
  SPI.beginTransaction(spiSettings);
  digitalWriteFast(PIN_CS, LOW);
  SPI.transfer(reg | 0x80);
  uint8_t v = SPI.transfer(0x00);
  digitalWriteFast(PIN_CS, HIGH);
  SPI.endTransaction();
  return v;
}

void readRegs(uint8_t reg, uint8_t *buf, uint8_t len) {
  SPI.beginTransaction(spiSettings);
  digitalWriteFast(PIN_CS, LOW);
  SPI.transfer(reg | 0x80);
  for (uint8_t i = 0; i < len; i++) buf[i] = SPI.transfer(0x00);
  digitalWriteFast(PIN_CS, HIGH);
  SPI.endTransaction();
}

void writeReg(uint8_t reg, uint8_t value) {
  SPI.beginTransaction(spiSettings);
  digitalWriteFast(PIN_CS, LOW);
  SPI.transfer(reg & 0x7F);
  SPI.transfer(value);
  digitalWriteFast(PIN_CS, HIGH);
  SPI.endTransaction();
}

float sensG;  // g per LSB
int64_t sumX, sumY, sumZ;
uint32_t nSamples;
uint32_t blockStartUs;

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 3000) {}

  pinMode(PIN_CS, OUTPUT);
  digitalWriteFast(PIN_CS, HIGH);
  SPI.begin();
  delay(50);

  uint8_t who = readReg(REG_WHO_AM_I);
  Serial.printf("# WHO_AM_I = 0x%02X (expected 0x%02X)\n", who, WHO_AM_I_VALUE);
  while (who != WHO_AM_I_VALUE) {
    Serial.println("# No IIS3DWB found: check 3.3V, GND, CS, SCK, MOSI, MISO wiring.");
    delay(1000);
    who = readReg(REG_WHO_AM_I);
    Serial.printf("# WHO_AM_I = 0x%02X\n", who);
  }

  // Software reset, then wait for SW_RESET to clear
  writeReg(REG_CTRL3_C, 0x01);
  uint32_t t0 = millis();
  while ((readReg(REG_CTRL3_C) & 0x01) && millis() - t0 < 100) {}

  writeReg(REG_CTRL3_C, CTRL3_BDU_IFINC);
  writeReg(REG_CTRL1_XL, XL_EN_ON | (uint8_t)(FS_CODE << 2));
  sensG = SENS_MG_PER_LSB[FS_CODE] * 0.001f;

  Serial.printf("# CTRL1_XL = 0x%02X, CTRL3_C = 0x%02X\n",
                readReg(REG_CTRL1_XL), readReg(REG_CTRL3_C));
  Serial.println("t_ms,n,ax_g,ay_g,az_g,temp_C");

  blockStartUs = micros();
}

void loop() {
  if (readReg(REG_STATUS) & 0x01) {
    uint8_t b[6];
    readRegs(REG_OUTX_L_A, b, 6);
    sumX += (int16_t)(b[0] | (b[1] << 8));
    sumY += (int16_t)(b[2] | (b[3] << 8));
    sumZ += (int16_t)(b[4] | (b[5] << 8));
    nSamples++;
  }

  uint32_t now = micros();
  if (now - blockStartUs >= OUTPUT_PERIOD_US) {
    uint8_t t[2];
    readRegs(REG_OUT_TEMP_L, t, 2);
    float tempC = 25.0f + (int16_t)(t[0] | (t[1] << 8)) / 256.0f;
    if (nSamples > 0) {
      Serial.printf("%lu,%lu,%.5f,%.5f,%.5f,%.2f\n", millis(), nSamples,
                    sumX * sensG / nSamples, sumY * sensG / nSamples,
                    sumZ * sensG / nSamples, tempC);
    }
    sumX = sumY = sumZ = 0;
    nSamples = 0;
    blockStartUs = now;
  }
}
