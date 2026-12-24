// GPS raw check on Teensy 4.1: is the GPS sending anything at all? Board: Teensy 4.1. No libraries.
// Wiring as gps_bringup: GPS VIN -> 3.3V, GND -> GND, GPS TX -> pin 0, GPS RX -> pin 1, PPS -> pin 3.
//
// 1. Listens on pin 0 at four baud rates (2 s each) and reports how many bytes and '$' arrive.
// 2. Then echoes whatever the GPS sends, raw, at the baud rate that worked (or 9600).
// Pass: one baud rate shows many bytes and '$' characters, then lines like $GPRMC,... scroll by.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

const uint32_t BAUDS[4] = {9600, 38400, 57600, 115200};

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("gps_raw_check start");
  pinMode(3, INPUT);

  uint32_t best = 9600; uint32_t bestDollars = 0;
  for (int i = 0; i < 4; i++) {
    Serial1.begin(BAUDS[i]);
    delay(50);
    while (Serial1.available()) Serial1.read();
    uint32_t bytes = 0, dollars = 0, ppsHigh = 0, t0 = millis();
    char snip[41]; int sn = 0;
    while (millis() - t0 < 2000) {
      while (Serial1.available()) {
        char c = Serial1.read();
        bytes++;
        if (c == '$') dollars++;
        if (sn < 40 && c >= 32 && c < 127) snip[sn++] = c;
      }
      if (digitalReadFast(3)) ppsHigh++;
    }
    snip[sn] = 0;
    Serial.printf("baud %6lu: %5lu bytes, %3lu '$'  first chars: %s\n",
                  (unsigned long)BAUDS[i], (unsigned long)bytes, (unsigned long)dollars, snip);
    if (dollars > bestDollars) { bestDollars = dollars; best = BAUDS[i]; }
    Serial1.end();
  }

  Serial.print("VERDICT: ");
  if (bestDollars == 0) {
    Serial.println("NOTHING from the GPS on pin 0 at any speed -> check: power on GPS VIN (not its 3.3V pin), GND, GPS TX -> Teensy pin 0, red FIX light blinking?");
  } else {
    Serial.printf("GPS talks at %lu baud. Raw output follows:\n", (unsigned long)best);
  }
  Serial1.begin(best);
}

void loop() {
  while (Serial1.available()) Serial.write(Serial1.read());
}
