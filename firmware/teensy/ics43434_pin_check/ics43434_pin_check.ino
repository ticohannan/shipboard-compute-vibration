// ICS-43434 pin check on Teensy 4.1: finds out why ics43434_bringup reads all zeros, without a multimeter.
// Board: Teensy 4.1. No libraries. Same wiring as ics43434_bringup: BCLK->21, WS->20, DOUT->8, SEL->GND, 3V, GND.
//
// It drives the mic's clocks by hand (no Audio library) and watches the data pin:
//   Test A: pin 8 with nothing clocked, pull-up then pull-down -> is the wire floating, shorted, or driven?
//   Test B: clocks running (~2 MHz) -> does the mic ever send 1s AND 0s?
//
// Open Serial Monitor at 115200. It repeats every 3 s. Read the VERDICT line.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

const int BCLK = 21, WS = 20, DOUT = 8;
const int FRAMES = 2000;          // frames sampled in test B (64 bits each)

void clk(int n, bool ws) {        // n clock pulses with WS held, no sampling
  digitalWriteFast(WS, ws);
  for (int i = 0; i < n; i++) {
    digitalWriteFast(BCLK, LOW);  delayNanoseconds(200);
    digitalWriteFast(BCLK, HIGH); delayNanoseconds(200);
  }
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("ics43434_pin_check start");
}

void loop() {
  // ---- Test A: pin 8 at rest (clocks stopped) ----
  pinMode(BCLK, OUTPUT); pinMode(WS, OUTPUT);
  digitalWriteFast(BCLK, LOW); digitalWriteFast(WS, LOW);
  delay(50);
  pinMode(DOUT, INPUT_PULLUP);   delayMicroseconds(200);
  int withUp = digitalReadFast(DOUT);
  pinMode(DOUT, INPUT_PULLDOWN); delayMicroseconds(200);
  int withDown = digitalReadFast(DOUT);
  Serial.printf("Test A (no clock): pin8 with pull-up=%d, with pull-down=%d\n", withUp, withDown);

  // ---- Test B: run clocks, let the mic start up, then sample ----
  pinMode(DOUT, INPUT_PULLUP);    // a disconnected or silent (tri-stated) line then reads 1
  for (int f = 0; f < 6000; f++) { clk(32, LOW); clk(32, HIGH); }   // ~150 ms of clocks: mic start-up

  uint32_t ones = 0, zeros = 0, changes = 0;
  uint32_t onesL = 0, bitsL = 0;
  int last = -1;
  uint64_t sampleFrame = 0;
  for (int f = 0; f < FRAMES; f++) {
    uint64_t frame = 0;
    for (int half = 0; half < 2; half++) {
      digitalWriteFast(WS, half);       // 0 = left slot (SEL to GND), 1 = right slot
      for (int b = 0; b < 32; b++) {
        digitalWriteFast(BCLK, LOW);  delayNanoseconds(200);
        digitalWriteFast(BCLK, HIGH);
        int v = digitalReadFast(DOUT);  // sample on the rising edge
        delayNanoseconds(170);
        frame = (frame << 1) | (uint64_t)v;
        if (v) ones++; else zeros++;
        if (last >= 0 && v != last) changes++;
        last = v;
        if (half == 0 && b >= 1 && b <= 24) { bitsL++; onesL += v; }  // left-slot data bits
      }
    }
    if (f == FRAMES / 2) sampleFrame = frame;
  }
  digitalWriteFast(BCLK, LOW);

  Serial.printf("Test B (clocked): ones=%lu zeros=%lu changes=%lu  left-slot ones=%lu of %lu\n",
                (unsigned long)ones, (unsigned long)zeros, (unsigned long)changes,
                (unsigned long)onesL, (unsigned long)bitsL);
  Serial.print("  one frame (L slot | R slot): ");
  for (int i = 63; i >= 0; i--) { Serial.print((int)((sampleFrame >> i) & 1)); if (i == 32) Serial.print(" | "); }
  Serial.println();

  Serial.print("VERDICT: ");
  if (withUp == 0 && withDown == 0 && changes == 0)
    Serial.println("pin 8 is held LOW all the time -> shorted to GND, or wired to the wrong pin/ground.");
  else if (withUp == 1 && withDown == 1 && changes == 0)
    Serial.println("pin 8 is held HIGH all the time -> shorted to 3.3V, or wired to the wrong pin.");
  else if (changes == 0 && ones > 0)
    Serial.println("mic never drives pin 8 -> DOUT not connected to pin 8, mic not powered, clocks (21/20) not reaching it, or dead mic.");
  else if (changes > 0 && onesL > 0 && onesL < bitsL)
    Serial.println("mic IS sending data on pin 8 -> wiring is OK. Re-run ics43434_bringup; if still zero, recheck its wiring and the SEL wire.");
  else
    Serial.println("odd pattern -> loose wire or noise: reseat every jumper, shorten wires, run again.");
  Serial.println();
  delay(3000);
}
