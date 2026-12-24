// ICS-43434 bring-up on Teensy 4.1: 2x Adafruit ICS-43434 I2S MEMS microphones (part 6049) on ONE I2S input.
// Board: Teensy 4.1.  Library: Audio (ships with Teensyduino). Tools > USB Type: "Serial" is fine.
//
// Both mics share the clock lines and the data line; the SEL pin picks the channel:
//   Teensy 21 (BCLK)  -> BCLK on both mics
//   Teensy 20 (LRCLK) -> WS / LRCL on both mics
//   Teensy 8  (RX)    <- DOUT on both mics
//   3.3V -> 3V on both, GND -> GND on both
//   Mic L: SEL -> GND      Mic R: SEL -> 3.3V
//
// Runs at 44.1 kHz (Teensy Audio library rate).
//
// What it checks, 4x per second, per mic:
//   rms_dBFS  -> quiet room roughly -70..-60 dBFS; talking at 30 cm roughly -40..-30 dBFS
//   ~SPL_dB   -> rough sound level using the ICS-43434 nominal sensitivity (see SENS_RMS_DB_AT_94)
//   peak      -> 0..1 of full scale (1.0 = clipping)
//   f_peak_Hz -> loudest frequency between ~86 Hz and ~10 kHz (FFT bins are 43 Hz wide)
// Pass: both channels respond; scratching mic L moves only L, mic R only R.
// Then hold each mic near a running PC fan: f_peak_Hz should sit on a steady tone
// (blade-pass frequency = fan RPM / 60 x number of blades).
// If one channel is always ~-inf / 0, check that mic's SEL wire. If both are, check DOUT -> pin 8.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

#include <Audio.h>

AudioInputI2S        i2sIn;
AudioAnalyzeRMS      rmsL, rmsR;
AudioAnalyzePeak     peakL, peakR;
AudioAnalyzeFFT1024  fftL, fftR;
AudioConnection c1(i2sIn, 0, rmsL, 0);
AudioConnection c2(i2sIn, 1, rmsR, 0);
AudioConnection c3(i2sIn, 0, peakL, 0);
AudioConnection c4(i2sIn, 1, peakR, 0);
AudioConnection c5(i2sIn, 0, fftL, 0);
AudioConnection c6(i2sIn, 1, fftR, 0);

// PLOT = true  -> output for Tools > Serial Plotter: two lines, L_dBFS and R_dBFS
// PLOT = false -> full CSV for Serial Monitor / logging
const bool PLOT = true;

// ICS-43434 nominal sensitivity is -26 dB FS at 94 dB SPL, where 0 dB FS is a full-scale SINE (peak = 1.0).
// The RMS block reads such a sine as 0.707, 3 dB lower, so a 94 dB SPL tone reads -29 dB here.
const float SENS_RMS_DB_AT_94 = -29.0f;
const float BIN_HZ = AUDIO_SAMPLE_RATE_EXACT / 1024.0f;

float lastRmsL = 0, lastRmsR = 0, lastPkL = 0, lastPkR = 0, fL = 0, fR = 0;

float peakFreq(AudioAnalyzeFFT1024 &f) {
  int best = 2;
  float bestMag = 0;
  for (int b = 2; b < 233; b++) {      // ~86 Hz .. ~10 kHz
    float m = f.read(b);
    if (m > bestMag) { bestMag = m; best = b; }
  }
  return best * BIN_HZ;
}

float dbfs(float r) { return r > 0 ? 20.0f * log10f(r) : -120.0f; }

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("ics43434_bringup start");
  AudioMemory(30);
  fftL.windowFunction(AudioWindowHanning1024);
  fftR.windowFunction(AudioWindowHanning1024);
  if (!PLOT) Serial.println("t_ms,L_rms_dBFS,L_SPL_dB,L_peak,L_fpeak_Hz,R_rms_dBFS,R_SPL_dB,R_peak,R_fpeak_Hz,audio_mem_max");
}

uint32_t lastPrint = 0;

void loop() {
  if (rmsL.available())  lastRmsL = rmsL.read();
  if (rmsR.available())  lastRmsR = rmsR.read();
  if (peakL.available()) lastPkL  = peakL.read();
  if (peakR.available()) lastPkR  = peakR.read();
  if (fftL.available())  fL = peakFreq(fftL);
  if (fftR.available())  fR = peakFreq(fftR);

  if (millis() - lastPrint >= 250) {
    lastPrint = millis();
    float dL = dbfs(lastRmsL), dR = dbfs(lastRmsR);
    if (PLOT) {
      Serial.printf("L_dBFS:%.1f,R_dBFS:%.1f\n", dL, dR);
      return;
    }
    Serial.printf("%lu,%.1f,%.1f,%.3f,%.0f,%.1f,%.1f,%.3f,%.0f,%d\n",
                  (unsigned long)lastPrint,
                  dL, dL - SENS_RMS_DB_AT_94 + 94.0f, lastPkL, fL,
                  dR, dR - SENS_RMS_DB_AT_94 + 94.0f, lastPkR, fR,
                  AudioMemoryUsageMax());
  }
}
