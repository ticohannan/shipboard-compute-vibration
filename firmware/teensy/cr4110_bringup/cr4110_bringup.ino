// CR4110 bring-up on Teensy 4.1: CR Magnetics CR4110-10 AC current transducer (0-10 A AC in, 0-5 VDC out).
// For another CR4110 (such as the 5 A CR4110-5), change RANGE_AMPS below. All of them output 0-5 VDC.
// Board: Teensy 4.1.  No extra libraries.
//
// !! The Teensy 4.1 analog pins are NOT 5 V tolerant. Never connect the 0-5 V output straight to a pin. !!
//
// Wiring:
//   CR4110 supply: 24 VDC +-10 %, from its own supply. Never from the Teensy.
//   CR4110 output (+) -> 10k resistor -> Teensy pin 14 (A0) -> 18k resistor -> GND
//   0.1 uF capacitor from pin 14 to GND, close to the Teensy
//   CR4110 output (-) / common -> Teensy GND
//   Divider ratio = 18 / (10 + 18) = 0.643, so 5.0 V out -> 3.21 V at the pin (under 3.3 V).
//   Measure your two resistors with a meter and put the real values below.
//
// Measuring: pass ONE conductor (the hot wire) through the sensor window, not the whole power cord.
// A whole cord reads ~0 A because hot and neutral currents cancel. Use a line splitter / test cord.
//
// The CR4110 response time is ~250 ms: its output is a smoothed average, updated a few times a second.
// It will show the PC's average draw changing, not fast load steps. Sampling faster than ~20 Hz adds nothing.
//
// What it checks (10 Hz):
//   pin_V, sensor_V, amps (mean over the 100 ms window), min/max amps in the window, ~VA at 120 V.
// Pass: ~0 A with no load (note the offset), and a known resistive load reads I = W / 120:
// 300 W load ~2.5 A. Use a load of at least 10 % of FS_AMPS: linearity is only specified from there up.
// Stay under FS_AMPS (10 A = 1200 W at 120 V): above it the output clips.
// A PC drawing 810 W DC at 90 % supply efficiency takes about 7.5 A at 120 V, so a 5 A unit clips on it.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

const int   PIN = A0;               // Teensy pin 14
const float R_TOP = 10000.0f;       // ohms, measured
const float R_BOT = 18000.0f;       // ohms, measured
const float VREF = 3.3f;
const float RANGE_AMPS = 10.0f;     // number after the dash on the CR4110 label: -5, -10, -20
const float TURNS = 1.0f;           // times the hot wire passes through the window (2 passes doubles the reading)
const float FS_AMPS = RANGE_AMPS / TURNS;  // line current that gives full-scale output
const float FS_VOLTS = 5.0f;        // transducer full-scale output
const float LINE_V = 120.0f;        // only for the rough VA column

float zeroAmps = 0.0f;

float readSensorVolts() {
  int raw = analogRead(PIN);
  float pinV = raw * VREF / 4095.0f;
  return pinV * (R_TOP + R_BOT) / R_BOT;
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  analogReadResolution(12);
  analogReadAveraging(16);
  Serial.println("cr4110_bringup start");
  Serial.printf("full scale = %.1f A (check this against the CR4110 label)\n", FS_AMPS);
  Serial.println("Zeroing: no current through the sensor for 2 s...");
  float s = 0; int n = 0;
  uint32_t t0 = millis();
  while (millis() - t0 < 2000) { s += readSensorVolts() * FS_AMPS / FS_VOLTS; n++; delay(1); }
  zeroAmps = s / n;
  Serial.printf("zero offset = %.3f A (subtracted from readings)\n", zeroAmps);
  Serial.println("t_ms,pin_V,sensor_V,amps,min_A,max_A,approx_VA_at_120V,clip");
}

uint32_t lastPrint = 0;
double sumA = 0; float minA = 1e9, maxA = -1e9, lastV = 0; int nA = 0;

void loop() {
  float v = readSensorVolts();
  lastV = v;
  float a = v * FS_AMPS / FS_VOLTS - zeroAmps;
  sumA += a; nA++;
  if (a < minA) minA = a;
  if (a > maxA) maxA = a;
  delayMicroseconds(1000);           // ~1 kHz, then averaged to 10 Hz

  if (millis() - lastPrint >= 100) {
    lastPrint = millis();
    float meanA = sumA / nA;
    float pinV = lastV * R_BOT / (R_TOP + R_BOT);
    bool clip = lastV > 0.98f * FS_VOLTS;
    Serial.printf("%lu,%.3f,%.3f,%.3f,%.3f,%.3f,%.0f,%s\n", (unsigned long)lastPrint, pinV, lastV,
                  meanA, minA, maxA, meanA * LINE_V, clip ? "CLIP" : "");
    sumA = 0; nA = 0; minA = 1e9; maxA = -1e9;
  }
}
