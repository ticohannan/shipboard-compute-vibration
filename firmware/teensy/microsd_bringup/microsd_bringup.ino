// microSD bring-up on Teensy 4.1: speed and worst-case write delay of the built-in slot.
// Writes a 256 MB test file in 32 KB chunks, prints MB/s and the slowest
// single write, then the RAM buffer each Teensy would need to never lose data
// while the card stalls. Deletes the test file at the end.
//
// Card format: FAT32 or exFAT (cards over 32 GB come as exFAT; both work).
// Serial Monitor at any baud. Takes about 13 s at 20 MB/s.
//
// Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.

#include <SdFat.h>

SdFs sd;
FsFile f;

const uint32_t CHUNK = 32768;                    // bytes per write
const uint64_t TOTAL = 256ULL * 1024 * 1024;     // 256 MB
static uint8_t buf[CHUNK];

// Expected data rates (bytes/s) if each Teensy also kept a copy on its card
const float RATE_A = 3 * 26667.0f * 6;           // 3 x IIS3DWB, xyz int16  = 0.48 MB/s
const float RATE_B = 2 * 44100.0f * 2 + 3 * 960.0f * 12 + 2000;  // mics 16-bit (Audio library) + IMUs + slow = 0.21 MB/s

void setup() {
  Serial.begin(115200);
  while (!Serial && millis() < 4000) {}
  Serial.println("\nmicrosd_bringup: speed test (built-in slot)");

  if (!sd.begin(SdioConfig(FIFO_SDIO))) {
    Serial.println("FAIL: card not found or not readable. Reseat it; format FAT32/exFAT.");
    return;
  }
  uint32_t cardMB = sd.card()->sectorCount() / 2048;
  int ft = sd.fatType();
  Serial.printf("Card size: %lu MB   format: %s\n", cardMB,
                ft == FAT_TYPE_EXFAT ? "exFAT" : ft == 32 ? "FAT32" : ft == 16 ? "FAT16" : "unknown");

  sd.remove("sd_speed.bin");
  if (!f.open("sd_speed.bin", O_RDWR | O_CREAT | O_TRUNC)) {
    Serial.println("FAIL: could not create test file (card full or write-protected?)");
    return;
  }
  if (!f.preAllocate(TOTAL)) {
    Serial.println("FAIL: could not reserve 256 MB (card full?)");
    f.close();
    return;
  }
  for (uint32_t i = 0; i < CHUNK; i++) buf[i] = (uint8_t)i;

  uint32_t maxUs = 0, slow10 = 0, slow50 = 0, slow100 = 0, n = 0;
  uint32_t t0 = micros();
  for (uint64_t done = 0; done < TOTAL; done += CHUNK) {
    uint32_t t = micros();
    if (f.write(buf, CHUNK) != CHUNK) {
      Serial.println("FAIL: write error");
      f.close();
      return;
    }
    uint32_t dt = micros() - t;
    n++;
    if (dt > maxUs) maxUs = dt;
    if (dt > 10000) slow10++;
    if (dt > 50000) slow50++;
    if (dt > 100000) slow100++;
    if ((n % 1024) == 0) Serial.printf("  %llu MB written\n", (done + CHUNK) >> 20);
  }
  f.sync();
  float secs = (micros() - t0) / 1e6f;
  f.close();
  sd.remove("sd_speed.bin");

  float mbps = TOTAL / 1e6f / secs;
  float avgMs = secs * 1000.0f / n;
  float maxMs = maxUs / 1000.0f;
  // Buffer must hold everything that arrives during the slowest write, x2 margin
  float needA_KB = RATE_A * (maxMs / 1000.0f) * 2 / 1024;
  float needB_KB = RATE_B * (maxMs / 1000.0f) * 2 / 1024;

  Serial.println("\n---------------- RESULT ----------------");
  Serial.printf("Average speed      : %.1f MB/s  (%u writes of 32 KB, avg %.2f ms)\n", mbps, n, avgMs);
  Serial.printf("Slowest write      : %.1f ms\n", maxMs);
  Serial.printf("Writes > 10/50/100 ms: %u / %u / %u\n", slow10, slow50, slow100);
  Serial.printf("Teensy A needs     : %.2f MB/s, buffer %.0f KB\n", RATE_A / 1e6f, needA_KB);
  Serial.printf("Teensy B needs     : %.2f MB/s, buffer %.0f KB\n", RATE_B / 1e6f, needB_KB);
  bool ok = mbps > 3 * (RATE_A / 1e6f) && needA_KB < 256;
  Serial.println(ok ? "PASS: fast enough for a full backup copy on the card"
                    : "MARGINAL: card too slow or stalls too long for a full backup copy");
}

void loop() {}
