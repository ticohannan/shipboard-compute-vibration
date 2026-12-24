// Host test program: the node core of rig_node with a pretend board. Frames come in on stdin and
// replies leave on stdout, files live in a folder, sensors produce synthetic samples at their
// configured rates. host/tests/test_firmware.py builds this and runs the bus tests against it,
// so the same C++ that goes onto the Teensy is exercised message by message.
//
// Build: g++ -std=c++17 -O1 -Wall -Wextra -I.. emulator.cpp ../rk_node.cpp -o rig_node_emulator
// Run:   rig_node_emulator --address 2 --name teensy_a --dir /tmp/node [--part-bytes N] [--clock-ppm P]
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
#include <dirent.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <string>
#include <vector>

#include "../rk_parts.h"

using namespace rk;

class HostHal : public Hal {
 public:
  std::string dir;
  double clockPpm = 0;
  struct Src { StreamInfo s; PartKind kind; bool on; uint64_t startUs; uint64_t given; };
  std::vector<Src> srcs;
  FILE *wr = nullptr;
  std::chrono::steady_clock::time_point t0 = std::chrono::steady_clock::now();

  uint64_t micros64() override {
    double us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t0).count();
    return (uint64_t)(us * (1.0 + clockPpm * 1e-6)) + 5000000;  // pretend the board booted 5 s ago
  }
  // A pretend GPS: with --pps 1, one edge at every whole second of this computer's clock, each appearing
  // --pps-late-us after it; with --pps-bounce-us, a second edge that long after each one (noise).
  bool ppsOn = false;
  double ppsLateUs = 0, ppsBounceUs = 0;
  int ppsPin = -1;
  long long ppsSecond = 0;
  void ppsBegin(int pin) override {
    ppsPin = pin;
    ppsSecond = (long long)std::chrono::duration_cast<std::chrono::seconds>(std::chrono::system_clock::now().time_since_epoch()).count();
  }
  int ppsTake(uint64_t *times, int max) override {
    if (!ppsOn || ppsPin < 0) return 0;
    double nowS = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
    uint64_t nowUs = micros64();
    int n = 0;
    while ((double)(ppsSecond + 1) + ppsLateUs * 1e-6 <= nowS && n + 1 < max) {
      ppsSecond++;
      double agoUs = (nowS - (double)ppsSecond - ppsLateUs * 1e-6) * 1e6 * (1.0 + clockPpm * 1e-6);
      uint64_t edge = nowUs - (uint64_t)agoUs;
      times[n++] = edge;
      if (ppsBounceUs > 0) times[n++] = edge + (uint64_t)ppsBounceUs;
    }
    return n;
  }
  uint64_t storageFree() override { return 32000000000ull; }
  const char *board() override { return "host emulator"; }
  void send(const uint8_t *d, size_t n) override { fwrite(d, 1, n, stdout); fflush(stdout); }
  void idle() override { usleep(200); }

  std::string path(const char *name) { return dir + "/" + name; }
  bool fileSize(const char *name, uint32_t *size) override {
    struct stat st;
    if (strchr(name, '/') || stat(path(name).c_str(), &st) != 0 || !S_ISREG(st.st_mode)) return false;
    *size = (uint32_t)st.st_size;
    return true;
  }
  int fileRead(const char *name, uint32_t offset, uint8_t *buf, int n) override {
    FILE *f = fopen(path(name).c_str(), "rb");
    if (!f) return -1;
    fseek(f, (long)offset, SEEK_SET);
    int got = (int)fread(buf, 1, (size_t)n, f);
    fclose(f);
    return got;
  }
  bool fileCreate(const char *name) override {
    if (wr || strchr(name, '/')) return false;
    wr = fopen(path(name).c_str(), "wb");
    return wr != nullptr;
  }
  bool fileAppend(const uint8_t *d, uint32_t n) override { return wr && fwrite(d, 1, n, wr) == n; }
  bool fileSync() override { return !wr || fflush(wr) == 0; }
  bool fileClose() override {
    if (!wr) return false;
    bool ok = fclose(wr) == 0;
    wr = nullptr;
    return ok;
  }
  bool fileDelete(const char *name) override { return !strchr(name, '/') && unlink(path(name).c_str()) == 0; }
  bool fileAt(int index, char *name, size_t cap, uint32_t *size) override {
    std::vector<std::string> names;
    if (DIR *d = opendir(dir.c_str())) {
      while (dirent *e = readdir(d))
        if (e->d_name[0] != '.') names.push_back(e->d_name);
      closedir(d);
    }
    std::sort(names.begin(), names.end());
    if (index < 0 || index >= (int)names.size()) return false;
    snprintf(name, cap, "%s", names[(size_t)index].c_str());
    return fileSize(name, size);
  }

  void applyConfig(const char *json, size_t n) override {
    srcs.clear();
    const char *end = json + n, *devices = jsonFind(json, end, "devices");
    if (!devices) return;
    const char *pos = devices, *key, *value;
    int keyLen;
    while (jsonNext(pos, end, key, keyLen, value)) {
      Src src{};
      src.kind = streamFromConfig(key, keyLen, value, end, src.s);
      if (src.kind != PART_UNKNOWN) srcs.push_back(src);
    }
  }
  int streamCount() override { return (int)srcs.size(); }
  const StreamInfo &stream(int i) override { return srcs[(size_t)i].s; }
  bool streamStart(int i) override {
    Src &s = srcs[(size_t)i];
    s.on = true; s.startUs = micros64(); s.given = 0;
    return true;
  }
  void streamStop(int i) override { srcs[(size_t)i].on = false; }

  int streamRead(int i, uint8_t *buf, int maxSamples, uint64_t *tFirstUs, uint16_t *flags) override {
    Src &s = srcs[(size_t)i];
    *flags = 0;
    if (!s.on) return 0;
    uint64_t due = (uint64_t)((double)(micros64() - s.startUs) * 1e-6 * s.s.rateHz);
    int n = (int)std::min<uint64_t>(due - s.given, (uint64_t)maxSamples);
    if (n <= 0) return 0;
    *tFirstUs = s.startUs + (uint64_t)((double)s.given / s.s.rateHz * 1e6);
    for (int k = 0; k < n; k++) {
      double t = (double)(s.given + (uint64_t)k) / s.s.rateHz;
      uint8_t *p = buf + (size_t)k * s.s.sampleBytes;
      if (s.kind == PART_CR4110) {
        float amps = 3.0f + 0.01f * (float)sin(2 * M_PI * 0.5 * t);
        memcpy(p, &amps, 4);
        continue;
      }
      int16_t v[6] = {0, 0, 0, 0, 0, 0};
      if (s.kind == PART_IIS3DWB) {  // 1 g on z and a 120 Hz line of 20 mg on x
        v[0] = (int16_t)lround(0.020 / s.s.scale * sin(2 * M_PI * 120 * t));
        v[2] = (int16_t)lround(1.0 / s.s.scale);
      } else if (s.kind == PART_LSM6DSV16X) {
        v[2] = 8197;  // 1 g at 0.122 mg/LSB
      } else {        // microphone: 240 Hz tone at -30 dBFS
        v[0] = (int16_t)lround(32768 * 0.0447 * sin(2 * M_PI * 240 * t));
      }
      memcpy(p, v, s.s.sampleBytes);
    }
    s.given += (uint64_t)n;
    return n;
  }

  bool selftest(const char *name, const char *, const char *, char *out, size_t cap) override {
    if (strcmp(name, "sd_speed") == 0) {
      snprintf(out, cap, "{\"test\":\"sd_speed\",\"write_mb_per_s\":100.0,\"read_mb_per_s\":100.0,\"slowest_write_ms\":1.0,\"emulated\":true}");
      return true;
    }
    if (strcmp(name, "spi_whoami") == 0) {
      int o = snprintf(out, cap, "{\"test\":\"spi_whoami\",\"emulated\":true,\"found\":{");
      bool first = true;
      for (auto &s : srcs)
        if (s.kind == PART_IIS3DWB) {
          o += snprintf(out + o, cap - (size_t)o, "%s\"%s\":\"0x7B\"", first ? "" : ",", s.s.device);
          first = false;
        }
      snprintf(out + o, cap - (size_t)o, "}}");
      return true;
    }
    return false;
  }
};

int main(int argc, char **argv) {
  HostHal hal;
  int address = 2;
  std::string name = "node";
  uint32_t partBytes = 0;
  uint64_t syncUs = 0;
  hal.dir = ".";
  for (int i = 1; i + 1 < argc; i += 2) {
    std::string a = argv[i];
    if (a == "--address") address = atoi(argv[i + 1]);
    else if (a == "--name") name = argv[i + 1];
    else if (a == "--dir") hal.dir = argv[i + 1];
    else if (a == "--part-bytes") partBytes = (uint32_t)strtoul(argv[i + 1], nullptr, 10);
    else if (a == "--sync-us") syncUs = strtoull(argv[i + 1], nullptr, 10);
    else if (a == "--pps") hal.ppsOn = atoi(argv[i + 1]) != 0;
    else if (a == "--pps-late-us") hal.ppsLateUs = atof(argv[i + 1]);
    else if (a == "--pps-bounce-us") hal.ppsBounceUs = atof(argv[i + 1]);
    else if (a == "--clock-ppm") hal.clockPpm = atof(argv[i + 1]);
  }
  static Node node(hal, (uint8_t)address, name.c_str());
  if (partBytes) node.partBytes = partBytes;
  if (syncUs) node.syncPeriodUs = syncUs;

  uint32_t size;
  if (hal.fileSize("node.json", &size) && size < 16384) {  // a stored configuration is loaded at boot
    std::vector<uint8_t> text(size);
    if (hal.fileRead("node.json", 0, text.data(), (int)size) == (int)size) node.loadConfig((const char *)text.data(), size);
    node.resumeRun();
  }

  pollfd pfd{0, POLLIN, 0};
  uint8_t buf[4096];
  for (;;) {
    int r = poll(&pfd, 1, 1);
    if (r > 0) {
      if (pfd.revents & POLLIN) {
        ssize_t n = read(0, buf, sizeof(buf));
        if (n <= 0) break;
        uint64_t now = hal.micros64();
        for (ssize_t k = 0; k < n; k++) {
          node.feed(buf[k], now);
          if (buf[k] == 0) node.service();  // a frame queue of 4 is enough on the board; here handle each at once
        }
      } else if (pfd.revents & (POLLHUP | POLLERR)) {
        break;
      }
    }
    node.service();
  }
  return 0;
}
