// DS18B20 bring-up on Teensy 4.1: 3x DS18B20 waterproof probes (SparkFun 11050) on one 1-Wire bus.
// Board: Teensy 4.1.  Library: OneWire (ships with Teensyduino).
//
// Wiring (all three probes in parallel):
//   red    -> 3.3V
//   black  -> GND
//   yellow/white (data) -> pin 2, AND a 4.7k resistor from pin 2 to 3.3V (required, not on the board)
//
// What it checks:
//   1. How many probes it finds, and each probe's 64-bit ROM ID (label the probes with these).
//   2. CRC on every read (bad CRC = wiring/pull-up problem).
//   3. Temperature from each probe once per second.
// Pass: 3 probes found, CRC OK, all read room temp within ~1 C of each other.
// Then hold one probe in your hand and check that only that ID rises.
//
// Note: at 12-bit resolution one conversion takes up to 750 ms, so ~1 Hz is the realistic rate.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

#include <OneWire.h>

const int ONEWIRE_PIN = 2;
const int MAX_PROBES = 8;

OneWire ow(ONEWIRE_PIN);
uint8_t rom[MAX_PROBES][8];
int nProbes = 0;

void printRom(const uint8_t *r) {
  for (int i = 0; i < 8; i++) {
    if (r[i] < 16) Serial.print('0');
    Serial.print(r[i], HEX);
  }
}

void findProbes() {
  nProbes = 0;
  ow.reset_search();
  uint8_t r[8];
  while (nProbes < MAX_PROBES && ow.search(r)) {
    if (OneWire::crc8(r, 7) != r[7]) {
      Serial.println("ROM CRC error during search (check pull-up / wiring)");
      continue;
    }
    if (r[0] != 0x28) {  // 0x28 = DS18B20 family code
      Serial.print("Non-DS18B20 device found, family 0x");
      Serial.println(r[0], HEX);
      continue;
    }
    memcpy(rom[nProbes], r, 8);
    nProbes++;
  }
  Serial.print("Probes found: ");
  Serial.println(nProbes);
  for (int i = 0; i < nProbes; i++) {
    Serial.print("  probe ");
    Serial.print(i);
    Serial.print("  ROM ");
    printRom(rom[i]);
    Serial.println();
  }
}

bool readTemp(int i, float &tC) {
  uint8_t d[9];
  ow.reset();
  ow.select(rom[i]);
  ow.write(0xBE);  // read scratchpad
  for (int k = 0; k < 9; k++) d[k] = ow.read();
  if (OneWire::crc8(d, 8) != d[8]) return false;
  int16_t raw = (int16_t)((d[1] << 8) | d[0]);
  tC = raw / 16.0f;
  return true;
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("ds18b20_bringup start");
  findProbes();
  if (nProbes == 0) Serial.println("No probes: check 3.3V, GND, data on pin 2, 4.7k pull-up.");
  Serial.println("t_ms,probe0_C,probe1_C,probe2_C,...");
}

void loop() {
  if (nProbes == 0) {
    delay(2000);
    findProbes();
    return;
  }
  // Start a conversion on every probe at once (skip ROM), wait, then read each.
  ow.reset();
  ow.skip();
  ow.write(0x44);
  uint32_t t0 = millis();
  while (!ow.read_bit()) {          // probe holds the line low until conversion is done
    if (millis() - t0 > 1000) break;
  }
  Serial.print(millis());
  for (int i = 0; i < nProbes; i++) {
    float t;
    Serial.print(',');
    if (readTemp(i, t)) Serial.print(t, 2);
    else Serial.print("CRC_ERR");
  }
  Serial.println();
  uint32_t el = millis() - t0;
  if (el < 1000) delay(1000 - el);
}
