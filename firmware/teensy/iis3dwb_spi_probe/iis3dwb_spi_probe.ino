// IIS3DWB SPI probe on Teensy 4.1: finds out why the IIS3DWB WHO_AM_I reads 0x00 / 0xFF.
// Board: Teensy 4.1. Libraries: SPI. Same wiring as sensor 0 in iis3dwb_x3_bringup (adapter pin -> Teensy):
//   1 VDD -> 3.3V, 2 VDDIO -> 3.3V, 13 GND -> GND,
//   19 CS -> 10, 20 SCL -> 13, 21 SDA -> 11, 22 SDO -> 12
//
// It reads WHO_AM_I (expect 0x7B) at slow and fast clock speeds and in both SPI modes,
// and checks whether the MISO line (pin 12) is stuck. Repeats every 3 s.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.

#include <SPI.h>

const int CS = 10, MISO_PIN = 12;

uint8_t whoami(uint32_t hz, uint8_t mode) {
  SPI.beginTransaction(SPISettings(hz, MSBFIRST, mode));
  digitalWriteFast(CS, LOW);
  delayMicroseconds(1);
  SPI.transfer(0x0F | 0x80);          // read WHO_AM_I
  uint8_t v = SPI.transfer(0x00);
  digitalWriteFast(CS, HIGH);
  SPI.endTransaction();
  delayMicroseconds(10);
  return v;
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("iis3dwb_spi_probe start");
}

void loop() {
  // Test A: is MISO stuck? (sensor deselected, SPI not running)
  SPI.end();
  pinMode(CS, OUTPUT); digitalWriteFast(CS, HIGH);
  pinMode(MISO_PIN, INPUT_PULLUP);   delayMicroseconds(200);
  int up = digitalReadFast(MISO_PIN);
  pinMode(MISO_PIN, INPUT_PULLDOWN); delayMicroseconds(200);
  int down = digitalReadFast(MISO_PIN);
  Serial.printf("Test A: pin12 with pull-up=%d, pull-down=%d  %s\n", up, down,
                (up == 0 && down == 0) ? "<- STUCK LOW (short to GND?)" :
                (up == 1 && down == 1) ? "<- STUCK HIGH (short to 3.3V?)" : "(ok, not shorted)");

  // Test B: WHO_AM_I at several speeds and both SPI modes
  SPI.begin();
  delay(20);
  const uint32_t speeds[3] = {500000, 2000000, 10000000};
  const uint8_t modes[2] = {SPI_MODE3, SPI_MODE0};
  const char *mname[2] = {"mode3", "mode0"};
  int good = 0, zeros = 0, ffs = 0, other = 0;
  Serial.print("Test B: ");
  for (int m = 0; m < 2; m++) {
    for (int s = 0; s < 3; s++) {
      uint8_t v = whoami(speeds[s], modes[m]);
      Serial.printf("%s@%lukHz=0x%02X  ", mname[m], (unsigned long)(speeds[s] / 1000), v);
      if (v == 0x7B) good++; else if (v == 0x00) zeros++; else if (v == 0xFF) ffs++; else other++;
    }
  }
  Serial.println();

  Serial.print("VERDICT: ");
  if (good == 6)
    Serial.println("sensor answers at every setting -> wiring OK. Re-run iis3dwb_x3_bringup.");
  else if (good > 0)
    Serial.println("answers only at some speeds/modes -> signal problem: shorten wires, add a GND wire alongside, use the speed that works in iis3dwb_x3_bringup.");
  else if (zeros == 6)
    Serial.println("always 0x00 -> sensor never drives SDO: check SDO (22) -> pin 12, CS (19) -> pin 10, SCL (20) -> pin 13, 3.3V on adapter pins 1 AND 2, GND on 13, pin-1 orientation, ribbon cable seated.");
  else if (ffs == 6)
    Serial.println("always 0xFF -> MISO held high: SDO touching 3.3V, or wired to the wrong adapter pin.");
  else
    Serial.println("random values -> loose wire or noise: reseat every jumper, shorten wires.");
  Serial.println();
  delay(3000);
}
