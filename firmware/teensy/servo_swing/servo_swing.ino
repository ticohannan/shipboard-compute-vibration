// Swing arm on a hobby servo, Teensy 4.1: swings an arm to and fro as a sine of chosen amplitude and
// frequency, so that a motion sensor on the arm gets a signal whose size follows from geometry.
// Guide: docs/bringup/servo-swing-arm.md.  Board: Teensy 4.1.  Library: Servo (comes with the Teensy core).
//
// Wiring (docs/bringup/iis3dwb-teensy41.md, section 4, has the table and the reasons):
//   Servo signal (orange, yellow or white) -> Teensy pin 9, through a 74AHCT125 buffer powered from 5 V
//                                             where one is on hand
//   Servo power (red) -> its own 5 V supply through a fuse. Never from the Teensy: the DS3235 stalls at
//                        1.9 A at 5 V, and its motor noise belongs off the sensors' supply.
//   Servo ground (brown or black) -> the supply's ground AND a Teensy GND (the signal needs a common ground)
//
// Use over USB serial (115200), one command per line:
//   swing <amplitude_deg> <frequency_hz> <seconds>    for example: swing 30 1.0 60
//   to <deg>                                          hold an angle from the centre, for example: to 20
//   center                                            back to the centre
//   stop                                              end a swing now (the arm returns to the centre)
// While it swings it prints, 50 times a second: t_us,commanded_deg,pulse_us
//
// The printed angle is the COMMAND. A servo lags it, falls short of it at speed and has play in its
// gears; what the arm really did is measured by the sensor's gyroscope or by a camera (rigkit.swingarm).
// TRAVEL_DEG is the servo's travel over 500 to 2500 us: 180 for the DS3235-180, 270 for the DS3235-270
// (DSSERVO datasheet, copy in datasheets/ds3235/). Check it: hold "to 30" and "to -30" and measure the
// angle between the two positions.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.

#include <Servo.h>

const int   SERVO_PIN = 9;
const float CENTER_US = 1500.0f;    // neutral position (documented: DS3235 datasheet)
const float TRAVEL_DEG = 180.0f;    // travel over 500 to 2500 us: 180 or 270 by model (documented: same sheet)
const float US_PER_DEG = 2000.0f / TRAVEL_DEG;   // 11.1 us per degree on the 180 degree model (calculated)
const float MAX_DEG = 60.0f;        // commands beyond this are refused (assumed limit for the arm)
const float MAX_PEAK_DPS = 300.0f;  // swings faster than this at their fastest are refused: two thirds of the
                                    // no-load 460 deg/s at 5 V (calculated from 0.13 s per 60 degrees, same sheet)
const uint32_t STEP_US = 20000;     // one command per 20 ms: 50 per second, the low end of the servo's 50 to 330 Hz

Servo servo;
bool swinging = false;
float amplitudeDeg = 0, frequencyHz = 0, durationS = 0, holdDeg = 0;
uint64_t startUs = 0, nextUs = 0;
char line[64];
size_t lineLen = 0;

uint64_t micros64() {
  static uint32_t last = 0, high = 0;
  uint32_t now = micros();
  if (now < last) high++;
  last = now;
  return ((uint64_t)high << 32) | now;
}

void command(float deg) {
  servo.writeMicroseconds((int)(CENTER_US + US_PER_DEG * deg + 0.5f));
}

void handle(char *text) {
  float a = 0, f = 0, s = 0;
  if (sscanf(text, "swing %f %f %f", &a, &f, &s) == 3) {
    if (a <= 0 || a > MAX_DEG || f <= 0 || s <= 0) { Serial.println("# refused: amplitude 0 to 60 deg, frequency and seconds above 0"); return; }
    if (2.0f * 3.14159265f * f * a > MAX_PEAK_DPS) { Serial.println("# refused: too fast for the servo at its fastest point"); return; }
    amplitudeDeg = a; frequencyHz = f; durationS = s;
    startUs = nextUs = micros64();
    swinging = true;
    Serial.printf("# swing %.2f deg at %.3f Hz for %.1f s\n", a, f, s);
    Serial.println("t_us,commanded_deg,pulse_us");
  } else if (sscanf(text, "to %f", &a) == 1) {
    if (a < -MAX_DEG || a > MAX_DEG) { Serial.println("# refused: -60 to 60 deg"); return; }
    swinging = false; holdDeg = a; command(a);
    Serial.printf("# holding %.2f deg\n", a);
  } else if (strncmp(text, "center", 6) == 0 || strncmp(text, "stop", 4) == 0) {
    swinging = false; holdDeg = 0; command(0);
    Serial.println("# at the centre");
  } else if (text[0]) {
    Serial.println("# commands: swing <deg> <hz> <seconds> | to <deg> | center | stop");
  }
}

void setup() {
  Serial.begin(115200);
  servo.attach(SERVO_PIN);
  command(0);
}

void loop() {
  while (Serial.available()) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') { line[lineLen] = 0; handle(line); lineLen = 0; }
    else if (lineLen + 1 < sizeof(line)) line[lineLen++] = c;
  }
  if (!swinging) return;
  uint64_t now = micros64();
  if (now < nextUs) return;
  nextUs += STEP_US;
  float t = (float)(now - startUs) * 1e-6f;
  if (t >= durationS) { swinging = false; command(0); Serial.println("# done"); return; }
  // The amplitude grows over the first cycle and shrinks over the last, so the arm is not jerked.
  float ramp = min(min(t * frequencyHz, (durationS - t) * frequencyHz), 1.0f);
  float deg = ramp * amplitudeDeg * sinf(2.0f * 3.14159265f * frequencyHz * t);
  command(deg);
  Serial.printf("%llu,%.3f,%d\n", (unsigned long long)(now - startUs), deg, (int)(CENTER_US + US_PER_DEG * deg + 0.5f));
}
