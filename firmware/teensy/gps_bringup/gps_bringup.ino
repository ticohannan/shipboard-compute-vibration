// GPS bring-up on Teensy 4.1: the Adafruit Ultimate GPS breakout (part 746, MTK3339) and its 1 PPS pulse.
// Board: Teensy 4.1.  No extra libraries.
//
// Wiring:
//   GPS VIN -> 3.3V, GND -> GND
//   GPS TX  -> Teensy pin 0 (RX1)
//   GPS RX  <- Teensy pin 1 (TX1)
//   GPS PPS -> Teensy pin 3
//
// The GPS needs sky view. Indoors it may never get a fix, and the PPS pulse only starts after a fix.
// First fix from cold can take several minutes. Put it at a window, or use an external antenna (uFL).
//
// What it checks (once per second):
//   fix      -> GGA fix quality (0 = none, 1 = GPS, 2 = DGPS) and satellites used
//   utc      -> time from RMC
//   pps_us   -> time between PPS edges measured by the Teensy's 600 MHz cycle counter
//   ppm      -> how fast/slow this Teensy's clock is vs GPS (this is the drift the DAQ must correct)
//   jitter   -> spread of pps_us over the last 10 pulses
// Pass: fix >= 1 with 4+ satellites, pps arrives every second, ppm steady within a few ppm.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.

volatile uint32_t ppsCycles = 0;
volatile uint32_t ppsCount = 0;
volatile uint32_t ppsDelta = 0;

void ppsISR() {
  uint32_t c = ARM_DWT_CYCCNT;
  if (ppsCount) ppsDelta = c - ppsCycles;
  ppsCycles = c;
  ppsCount++;
}

char line[128];
int li = 0;
int fixQ = -1, sats = -1;
char utc[16] = "--";
char rmcStatus = '-';

// Return field k (0 = sentence id) of a comma-separated NMEA line into out.
bool field(const char *s, int k, char *out, int n) {
  int f = 0;
  while (*s && f < k) { if (*s == ',') f++; s++; }
  if (f != k) return false;
  int i = 0;
  while (*s && *s != ',' && *s != '*' && i < n - 1) out[i++] = *s++;
  out[i] = 0;
  return true;
}

void parse(const char *s) {
  char buf[16];
  if (strncmp(s + 3, "GGA", 3) == 0) {
    if (field(s, 6, buf, sizeof buf)) fixQ = atoi(buf);
    if (field(s, 7, buf, sizeof buf)) sats = atoi(buf);
  } else if (strncmp(s + 3, "RMC", 3) == 0) {
    if (field(s, 1, buf, sizeof buf)) snprintf(utc, sizeof utc, "%s", buf);
    if (field(s, 2, buf, sizeof buf)) rmcStatus = buf[0];
  }
}

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("gps_bringup start");
  ARM_DEMCR |= ARM_DEMCR_TRCENA;          // make sure the cycle counter runs
  ARM_DWT_CTRL |= ARM_DWT_CTRL_CYCCNTENA;
  Serial1.begin(9600);                     // MTK3339 default baud
  // Only output RMC + GGA sentences (standard PMTK314 command).
  Serial1.print("$PMTK314,0,1,0,1,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0*28\r\n");
  pinMode(3, INPUT_PULLDOWN);   // an unconnected PPS wire reads 0 instead of counting noise as pulses
  attachInterrupt(digitalPinToInterrupt(3), ppsISR, RISING);
  Serial.println("ms,fix,sats,rmc,utc,pps_count,pps_us,ppm,jitter_us");
}

uint32_t lastPrint = 0, lastSeenPps = 0;
float hist[10];
int hn = 0;

void loop() {
  while (Serial1.available()) {
    char c = Serial1.read();
    if (c == '$') li = 0;
    if (li < (int)sizeof(line) - 1) line[li++] = c;
    if (c == '\n') { line[li] = 0; if (li > 6) parse(line); li = 0; }
  }

  if (millis() - lastPrint >= 1000) {
    lastPrint = millis();
    noInterrupts();
    uint32_t cnt = ppsCount, d = ppsDelta;
    interrupts();
    float us = d * 1e6f / F_CPU_ACTUAL;
    float ppm = d ? ((double)d - F_CPU_ACTUAL) / F_CPU_ACTUAL * 1e6 : 0;
    if (cnt != lastSeenPps && d) {
      hist[hn % 10] = us; hn++;
      lastSeenPps = cnt;
    }
    float lo = 1e12, hi = -1e12;
    int m = hn < 10 ? hn : 10;
    for (int i = 0; i < m; i++) { if (hist[i] < lo) lo = hist[i]; if (hist[i] > hi) hi = hist[i]; }
    Serial.printf("%lu,%d,%d,%c,%s,%lu,%.2f,%.2f,%.2f\n", (unsigned long)lastPrint, fixQ, sats, rmcStatus, utc,
                  (unsigned long)cnt, d ? us : 0.0f, ppm, m > 1 ? hi - lo : 0.0f);
    if (cnt == 0 && lastPrint > 5000 && (lastPrint / 1000) % 15 == 0)
      Serial.println("# no PPS yet: normal until the GPS has a fix (fix column >= 1)");
  }
}
