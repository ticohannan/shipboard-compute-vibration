// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
#include "rk_node.h"

#include <math.h>
#include <stdarg.h>
#include <stdio.h>

namespace rk {

static const char FIRMWARE[] = "rig_node 1.0";

static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static void put64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
static uint32_t get32(const uint8_t *p) { return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24; }
static uint64_t get64(const uint8_t *p) { return (uint64_t)get32(p) | (uint64_t)get32(p + 4) << 32; }

Node::Node(Hal &hal, uint8_t addr, const char *nodeName) : address(addr), hal_(hal) {
  strncpy(name, nodeName, sizeof(name) - 1);
  name[sizeof(name) - 1] = 0;
  memset(peek_, 0, sizeof(peek_));
  liveReset();
}

void Node::liveReset() {
  memset(live_, 0, sizeof(live_));
  for (int i = 0; i < LIVE_SLOTS; i++) live_[i].stream = -1;
}

Node::Live *Node::liveSlot(int si) {
  for (int i = 0; i < LIVE_SLOTS; i++)
    if (live_[i].stream == si) return &live_[i];
  return nullptr;
}

const char *Node::state() const {
  switch (run_) {
    case R_ARMED: return "armed";
    case R_RUNNING: return "running";
    case R_FAULT: return "fault";
    case R_PREVIEW: return "preview";
    default: return "idle";
  }
}

// ---- receive ------------------------------------------------------------------------------------

void Node::feed(uint8_t byte, uint64_t tUs) {
  Rx &slot = rx_[rxHead_];
  if (byte != 0) {
    if (rxFill_ < MAX_WIRE) slot.raw[rxFill_++] = byte;
    else rxOverflow_ = true;
    return;
  }
  bool good = rxFill_ > 0 && !rxOverflow_;
  uint16_t n = rxFill_;
  rxFill_ = 0;
  rxOverflow_ = false;
  if (!good) return;
  uint8_t next = (uint8_t)((rxHead_ + 1) % RX_SLOTS);
  if (next == rxTail_) { frameErrors_++; return; }  // queue full: the frame is dropped and the master retries
  slot.n = n;
  slot.tUs = tUs;
  rxHead_ = next;
}

void Node::service() {
  while (rxTail_ != rxHead_) {
    Rx &slot = rx_[rxTail_];
    int n = cobsDecode(slot.raw, slot.n, body_, sizeof(body_));
    if (n >= 6 && get16(body_ + n - 2) == crc16(body_, (size_t)n - 2)) handle(body_, n - 2, slot.tUs);
    else frameErrors_++;
    rxTail_ = (uint8_t)((rxTail_ + 1) % RX_SLOTS);
  }
  uint64_t now = hal_.micros64();
  if (run_ == R_ARMED && now >= startLocalUs_) beginRun();
  collectPps();
  if (run_ == R_RUNNING) {
    logStreams();
    if (stopLocalUs_ && now >= stopLocalUs_) endRun();
  }
  if (run_ == R_PREVIEW) {
    previewStreams();
    if (now - previewTouchUs_ > PREVIEW_STALE_US) endPreview();
  }
  serviceOutputs(now);
}

// ---- GPS PPS input ---------------------------------------------------------------------------------

void Node::loadPps() {
  int pin = -1;
  const char *end = config_ + configLen_, *devices = jsonFind(config_, end, "devices");
  const char *pos = devices, *key, *dev;
  int keyLen;
  while (devices && pin < 0 && jsonNext(pos, end, key, keyLen, dev)) {
    char part[24] = "";
    jsonGetStr(dev, end, "part", part, sizeof(part));
    if (strcmp(part, "pps_input") == 0) pin = (int)jsonGetNum(jsonFind(dev, end, "pins"), end, "in", -1);
  }
  if (pin == ppsPin_) return;
  ppsPin_ = pin;
  ppsEdges_ = ppsRejected_ = 0;
  ppsHeld_ = ppsNext_ = 0;
  hal_.ppsBegin(pin);
}

void Node::collectPps() {
  if (ppsPin_ < 0) return;
  uint64_t t[PPS_KEEP];
  int n = hal_.ppsTake(t, PPS_KEEP);
  for (int i = 0; i < n; i++) {
    uint64_t gap = ppsEdges_ ? t[i] - ppsLastUs_ : 0;
    if (ppsEdges_ && gap < PPS_MIN_GAP_US) {
      ppsRejected_++;
      continue;
    }
    ppsEdges_++;
    ppsLastUs_ = t[i];
    ppsRecent_[ppsNext_] = t[i];
    ppsNext_ = (ppsNext_ + 1) % PPS_KEEP;
    if (ppsHeld_ < PPS_KEEP) ppsHeld_++;
    if (run_ == R_RUNNING) {  // payload: the edge's number since the input was set up, and the time since the edge before
      uint8_t pl[8];
      put32(pl, ppsEdges_);
      put32(pl + 4, gap > 0xFFFFFFFFull ? 0xFFFFFFFFu : (uint32_t)gap);
      writeBlock(5, 0, t[i], 0, 0, pl, 8);
    }
  }
}

// ---- outputs: sync flash and lights ---------------------------------------------------------------

void Node::loadOutputs() {
  for (int i = 0; i < nOuts_; i++) hal_.outputWrite(outs_[i].pin, outs_[i].activeLow ? 255 : 0);
  nOuts_ = 0;
  const char *end = config_ + configLen_, *devices = jsonFind(config_, end, "devices");
  if (!devices) return;
  const char *pos = devices, *key, *dev;
  int keyLen;
  while (nOuts_ < MAX_OUTPUTS && jsonNext(pos, end, key, keyLen, dev)) {
    char part[24] = "", role[16] = "";
    jsonGetStr(dev, end, "part", part, sizeof(part));
    if (strcmp(part, "led") != 0) continue;
    const char *pins = jsonFind(dev, end, "pins"), *settings = jsonFind(dev, end, "settings");
    double pin = jsonGetNum(pins, end, "out", -1);
    if (pin < 0 || keyLen >= (int)sizeof(outs_[0].device)) continue;
    Output &o = outs_[nOuts_++];
    memset(&o, 0, sizeof(o));
    memcpy(o.device, key, (size_t)keyLen);
    o.pin = (int)pin;
    jsonGetStr(settings, end, "role", role, sizeof(role));
    o.sync = strcmp(role, "light") != 0;
    o.activeLow = jsonGetNum(settings, end, "active_low", 0) != 0;
    o.flashMs = (uint32_t)jsonGetNum(settings, end, "flash_ms", 100);
    o.periodUs = o.sync ? (uint64_t)(jsonGetNum(settings, end, "flash_period_s", 10) * 1e6) : 0;
    hal_.outputMode(o.pin);
    hal_.outputWrite(o.pin, o.activeLow ? 255 : 0);
  }
}

void Node::outputDrive(Output &o, int level) {
  hal_.outputWrite(o.pin, o.activeLow ? 255 - level : level);
}

// Switches the LED on now for ms and, during a run, writes the instant into the run file. The time is
// read immediately before the pin is switched; when the LED goes off again depends on the main loop
// and is not used for anything.
void Node::outputFlash(Output &o, uint32_t ms) {
  uint64_t now = hal_.micros64();
  outputDrive(o, 255);
  o.offUs = now + (uint64_t)ms * 1000;
  o.count++;
  if (run_ == R_RUNNING) {
    char text[120];
    int n = snprintf(text, sizeof(text), "{\"output\":\"%s\",\"flash_ms\":%lu,\"n\":%lu}", o.device, (unsigned long)ms,
                     (unsigned long)o.count);
    writeBlock(3, 0, now, 0, 0, (const uint8_t *)text, (uint32_t)n);
  }
}

void Node::serviceOutputs(uint64_t now) {
  for (int i = 0; i < nOuts_; i++) {
    Output &o = outs_[i];
    if (o.offUs && now >= o.offUs) {
      o.offUs = 0;
      outputDrive(o, o.level);
    }
    if (run_ == R_RUNNING && o.periodUs && o.nextUs && now >= o.nextUs) {
      outputFlash(o, o.flashMs);
      // Up to 100 ms of spread on every period, so that the flashes do not keep step with a camera's frames.
      outSeed_ = outSeed_ * 1664525u + 1013904223u;
      o.nextUs += o.periodUs + (outSeed_ >> 8) % 100000u;
    }
  }
}

// ---- preview: sample without recording ------------------------------------------------------------

void Node::beginPreview() {
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) hal_.streamStart(i);
  memset(peek_, 0, sizeof(peek_));
  previewTouchUs_ = hal_.micros64();
  run_ = R_PREVIEW;
}

void Node::endPreview() {
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) hal_.streamStop(i);
  run_ = R_IDLE;
}

void Node::previewStreams() {
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) {
    const StreamInfo &s = hal_.stream(i);
    for (int pass = 0; pass < 4; pass++) {
      uint64_t t0 = 0;
      uint16_t flags = 0;
      int n = hal_.streamRead(i, block_, BLOCK_BYTES / s.sampleBytes, &t0, &flags);
      if (n <= 0) break;
      stats(i, block_, n, t0, true);
    }
  }
  liveExpire();
}

void Node::liveExpire() {
  uint64_t now = hal_.micros64();
  for (int i = 0; i < LIVE_SLOTS; i++)  // nobody reads it any more: stop spending time on it
    if (live_[i].stream >= 0 && now - live_[i].lastReadUs > LIVE_STALE_US) live_[i].stream = -1;
}

void Node::handle(const uint8_t *body, int n, uint64_t tUs) {
  uint8_t dst = body[0], src = body[1], seq = body[2], type = body[3];
  if (dst != address && dst != 0) return;
  uint8_t status = ST_OK;
  int len = dispatch(type, body + 4, n - 4, tUs, &status);
  if (dst == 0 || len < 0) return;  // broadcasts are never answered
  out_[0] = status;
  size_t w = frameEncode(src, address, seq, (uint8_t)(type | M_REPLY), out_, (size_t)len + 1, wire_);
  hal_.send(wire_, w);
}

int Node::json(const char *fmt, ...) {
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf((char *)out_ + 1, MAX_PAYLOAD, fmt, ap);
  va_end(ap);
  return n < 0 ? 0 : (n >= MAX_PAYLOAD ? MAX_PAYLOAD - 1 : n);
}

static int fail(uint8_t *status, uint8_t code, uint8_t *out, const char *text) {
  *status = code;
  size_t n = strlen(text);
  memcpy(out + 1, text, n);
  return (int)n;
}

int Node::findStream(const char *device) {
  for (int i = 0; i < hal_.streamCount(); i++)
    if (strcmp(hal_.stream(i).device, device) == 0) return i;
  return -1;
}

// ---- messages ------------------------------------------------------------------------------------

int Node::dispatch(uint8_t type, const uint8_t *p, int n, uint64_t tUs, uint8_t *status) {
  const char *js = (const char *)p, *jsEnd = js + n;
  char text[96];
  // Anything that needs the sensors or the card for itself ends a preview first.
  if (run_ == R_PREVIEW && (type == M_ARM || type == M_STOP || type == M_SELFTEST || type == M_CAPTURE ||
                            type == M_CONFIG_PUT || type == M_CONFIG_COMMIT || type == M_FILE_DELETE))
    endPreview();
  if (run_ == R_PREVIEW && (type == M_PEEK || type == M_LIVE || type == M_PREVIEW)) previewTouchUs_ = hal_.micros64();
  switch (type) {
    case M_PING:
      memcpy(out_ + 1, p, (size_t)n);
      return n;

    case M_IDENT:
      if (configSha_[0])
        return json("{\"name\":\"%s\",\"firmware\":\"%s\",\"board\":\"%s\",\"config_sha256\":\"%s\"}", name, FIRMWARE,
                    hal_.board(), configSha_);
      return json("{\"name\":\"%s\",\"firmware\":\"%s\",\"board\":\"%s\",\"config_sha256\":null}", name, FIRMWARE,
                  hal_.board());

    case M_STATUS: {
      uint64_t now = hal_.micros64();
      char age[24] = "null";  // no PPS input configured, or no edge yet
      if (ppsEdges_) snprintf(age, sizeof(age), "%llu", (unsigned long long)((now - ppsLastUs_) / 1000));
      return json("{\"state\":\"%s\",\"run_id\":%s%s%s,\"local_us\":%llu,\"storage_free\":%llu,"
                  "\"dropped_samples\":%lu,\"time_pairs\":%d,\"frame_errors\":%lu,\"io_errors\":%lu,"
                  "\"start_unsynced\":%s,\"streams\":%d,\"resumes\":%lu,\"part\":%lu,"
                  "\"pps_pin\":%d,\"pps_edges\":%lu,\"pps_age_ms\":%s,\"pps_rejected\":%lu}",
                  state(), runId_[0] ? "\"" : "", runId_[0] ? runId_ : "null", runId_[0] ? "\"" : "",
                  (unsigned long long)now, (unsigned long long)hal_.storageFree(),
                  (unsigned long)dropped_, pairCount_, (unsigned long)frameErrors_, (unsigned long)ioErrors_,
                  startUnsynced_ ? "true" : "false", hal_.streamCount(), (unsigned long)resumes_,
                  (unsigned long)partIndex_, ppsPin_, (unsigned long)ppsEdges_, age, (unsigned long)ppsRejected_);
    }

    case M_TIME_SYNC:
      if (n >= 2) { latchId_ = get16(p); latchUs_ = tUs; latched_ = true; }
      return -1;

    case M_TIME_FOLLOWUP:
      if (n >= 10 && latched_ && get16(p) == latchId_) {
        pairs_[pairNext_] = {latchUs_, get64(p + 2), latchId_};
        pairNext_ = (pairNext_ + 1) % PAIRS;
        if (pairCount_ < PAIRS) pairCount_++;
        if (pairsUnwritten_ < PAIRS) pairsUnwritten_++;
        latched_ = false;
      }
      return -1;

    case M_TIME_REPORT: {
      int o = snprintf((char *)out_ + 1, MAX_PAYLOAD, "{\"pairs\":[");
      int count = pairCount_ < 8 ? pairCount_ : 8;
      for (int k = count; k > 0; k--) {
        const Pair &pr = pairs_[(pairNext_ - k + PAIRS) % PAIRS];
        o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "%s[%llu,%llu]", k == count ? "" : ",",
                      (unsigned long long)pr.localUs, (unsigned long long)pr.utcNs);
      }
      o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "],\"pps\":[");
      int edges = ppsHeld_ < 4 ? ppsHeld_ : 4;  // the latest PPS edges on the node clock, oldest first
      for (int k = edges; k > 0; k--)
        o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "%s%llu", k == edges ? "" : ",",
                      (unsigned long long)ppsRecent_[(ppsNext_ - k + PPS_KEEP) % PPS_KEEP]);
      o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "]}");
      return o;
    }

    case M_CONFIG_PUT: {
      if (n < 4) return fail(status, ST_BAD_ARGUMENT, out_, "short");
      uint32_t offset = get32(p);
      if (offset == 0) configLen_ = 0;
      if (offset != configLen_) return fail(status, ST_BAD_ARGUMENT, out_, "offset");
      if (configLen_ + (size_t)(n - 4) > CONFIG_CAP) return fail(status, ST_BAD_ARGUMENT, out_, "too large");
      memcpy(config_ + configLen_, p + 4, (size_t)(n - 4));
      configLen_ += (size_t)(n - 4);
      return 0;
    }

    case M_CONFIG_COMMIT: {
      if (run_ != R_IDLE) return fail(status, ST_BUSY, out_, "running");
      uint8_t digest[32];
      Sha256 sha;
      sha.update((const uint8_t *)config_, configLen_);
      sha.finish(digest);
      if (n != 32 || memcmp(digest, p, 32) != 0) return fail(status, ST_BAD_ARGUMENT, out_, "hash differs");
      hal_.fileDelete("node.json");
      bool ok = hal_.fileCreate("node.json") && hal_.fileAppend((const uint8_t *)config_, (uint32_t)configLen_);
      ok = hal_.fileClose() && ok;
      if (!ok) { ioErrors_++; return fail(status, ST_IO_ERROR, out_, "could not store node.json"); }
      loadConfig(config_, configLen_);
      return 0;
    }

    case M_CONFIG_HASH:
      return configSha_[0] ? json("{\"sha256\":\"%s\"}", configSha_) : json("{\"sha256\":null}");

    case M_ARM: {
      if (run_ != R_IDLE) return fail(status, ST_BUSY, out_, "already armed or running");
      if (!jsonGetStr(js, jsEnd, "run_id", runId_, sizeof(runId_))) return fail(status, ST_BAD_ARGUMENT, out_, "run_id");
      startUtcNs_ = (uint64_t)jsonGetNum(js, jsEnd, "start_utc_ns", 0);
      startUnsynced_ = !(startUtcNs_ && utcToLocal(startUtcNs_, &startLocalUs_));
      if (startUnsynced_) startLocalUs_ = hal_.micros64();  // no time marks yet: start now and say so in M_STATUS
      stopLocalUs_ = 0;
      resumes_ = 0;
      resumeWanted_ = jsonGetNum(js, jsEnd, "resume", 1) != 0;
      run_ = R_ARMED;
      return 0;
    }

    case M_OUTPUT: {  // {"device":"..."} with "on":0|1, "level":0..255 or "flash_ms":N; in any state
      if (!jsonGetStr(js, jsEnd, "device", text, sizeof(text))) return fail(status, ST_BAD_ARGUMENT, out_, "device");
      Output *o = nullptr;
      for (int i = 0; i < nOuts_; i++)
        if (strcmp(outs_[i].device, text) == 0) o = &outs_[i];
      if (!o) return fail(status, ST_NOT_FOUND, out_, text);
      uint64_t now = hal_.micros64();
      double flashMs = jsonGetNum(js, jsEnd, "flash_ms", 0);
      if (flashMs > 0) {
        if (flashMs > 5000) return fail(status, ST_BAD_ARGUMENT, out_, "flash_ms above 5000");
        outputFlash(*o, (uint32_t)flashMs);
      } else if (jsonFind(js, jsEnd, "level") || jsonFind(js, jsEnd, "on")) {
        double level = jsonFind(js, jsEnd, "level") ? jsonGetNum(js, jsEnd, "level", 0) : jsonGetNum(js, jsEnd, "on", 0) != 0 ? 255 : 0;
        if (level < 0 || level > 255) return fail(status, ST_BAD_ARGUMENT, out_, "level 0 to 255");
        o->level = (int)level;
        if (!o->offUs) outputDrive(*o, o->level);
        if (run_ == R_RUNNING) {  // a light changing during a run changes what the cameras see: on the record
          char ev[100];
          int en = snprintf(ev, sizeof(ev), "{\"output\":\"%s\",\"level\":%d}", o->device, o->level);
          writeBlock(3, 0, now, 0, 0, (const uint8_t *)ev, (uint32_t)en);
        }
      }
      return json("{\"device\":\"%s\",\"role\":\"%s\",\"level\":%d,\"flashes\":%lu,\"t_local_us\":%llu}", o->device,
                  o->sync ? "sync" : "light", o->level, (unsigned long)o->count, (unsigned long long)now);
    }

    case M_PREVIEW: {  // {"on":1}: sample without recording; {"on":0}: back to idle
      bool on = jsonGetNum(js, jsEnd, "on", 0) != 0;
      if (!on) {
        if (run_ == R_PREVIEW) endPreview();
        return 0;
      }
      if (run_ == R_PREVIEW) return 0;
      if (run_ != R_IDLE) return fail(status, ST_BUSY, out_, "armed or running");
      beginPreview();
      return 0;
    }

    case M_STOP: {
      uint64_t stopUtc = (uint64_t)jsonGetNum(js, jsEnd, "stop_utc_ns", 0), local = 0;
      if (run_ == R_RUNNING && stopUtc && utcToLocal(stopUtc, &local) && local > hal_.micros64()) {
        stopLocalUs_ = local;
        return 0;
      }
      if (run_ == R_RUNNING) endRun();
      run_ = R_IDLE;
      hal_.fileDelete("run.state");  // stopped on purpose: nothing to take up again after a restart
      return 0;
    }

    case M_SELFTEST: {
      if (run_ == R_RUNNING) return fail(status, ST_BUSY, out_, "running");
      if (!jsonGetStr(js, jsEnd, "test", text, sizeof(text))) return fail(status, ST_BAD_ARGUMENT, out_, "test");
      if (strcmp(text, "bus_speed") == 0) return busSpeed();
      if (!hal_.selftest(text, js, jsEnd, (char *)out_ + 1, MAX_PAYLOAD)) return fail(status, ST_BAD_ARGUMENT, out_, "unknown test");
      return (int)strlen((char *)out_ + 1);
    }

    case M_CAPTURE: {
      if (run_ != R_IDLE) return fail(status, ST_BUSY, out_, "running");
      if (!jsonGetStr(js, jsEnd, "device", text, sizeof(text))) return fail(status, ST_BAD_ARGUMENT, out_, "device");
      if (findStream(text) < 0) return fail(status, ST_NOT_FOUND, out_, text);
      int r = capture(text, (uint32_t)jsonGetNum(js, jsEnd, "duration_ms", 1000));
      if (r < 0) { ioErrors_++; return fail(status, ST_IO_ERROR, out_, "capture file"); }
      return r;
    }

    case M_PEEK: {
      if (!jsonGetStr(js, jsEnd, "device", text, sizeof(text))) return fail(status, ST_BAD_ARGUMENT, out_, "device");
      if (findStream(text) < 0) return fail(status, ST_NOT_FOUND, out_, text);
      return peek(text);
    }

    case M_LIVE: {
      if (!jsonGetStr(js, jsEnd, "device", text, sizeof(text))) return fail(status, ST_BAD_ARGUMENT, out_, "device");
      int si = findStream(text);
      if (si < 0) return fail(status, ST_NOT_FOUND, out_, text);
      return live(si, jsonGetNum(js, jsEnd, "rate_hz", 0), status);
    }

    case M_FILE_LIST: {
      int start = (int)jsonGetNum(js, jsEnd, "start", 0);
      int o = snprintf((char *)out_ + 1, MAX_PAYLOAD, "{\"files\":[");
      char fname[80];
      uint32_t size;
      int k = 0;
      for (; k < 8 && hal_.fileAt(start + k, fname, sizeof(fname), &size); k++)
        o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "%s{\"name\":\"%s\",\"size\":%lu}", k ? "," : "",
                      fname, (unsigned long)size);
      bool more = k == 8 && hal_.fileAt(start + 8, fname, sizeof(fname), &size);
      o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "],\"more\":%s}", more ? "true" : "false");
      return o;
    }

    case M_FILE_INFO: {
      size_t len = (size_t)n < sizeof(text) - 1 ? (size_t)n : sizeof(text) - 1;
      memcpy(text, p, len);
      text[len] = 0;
      uint32_t size;
      if (!hal_.fileSize(text, &size)) return fail(status, ST_NOT_FOUND, out_, text);
      if (size > 8u * 1024 * 1024) return json("{\"size\":%lu,\"crc32\":null}", (unsigned long)size);  // too slow to sum here
      uint32_t crc = 0;
      for (uint32_t off = 0; off < size;) {
        int got = hal_.fileRead(text, off, block_, BLOCK_BYTES);
        if (got <= 0) { ioErrors_++; return fail(status, ST_IO_ERROR, out_, "read"); }
        crc = crc32(block_, (size_t)got, crc);
        off += (uint32_t)got;
      }
      return json("{\"size\":%lu,\"crc32\":%lu}", (unsigned long)size, (unsigned long)crc);
    }

    case M_FILE_READ: {
      if (n < 7) return fail(status, ST_BAD_ARGUMENT, out_, "short");
      uint32_t offset = get32(p);
      int want = get16(p + 4);
      if (want > 1000) want = 1000;
      size_t len = (size_t)(n - 6) < sizeof(text) - 1 ? (size_t)(n - 6) : sizeof(text) - 1;
      memcpy(text, p + 6, len);
      text[len] = 0;
      uint32_t size;
      if (!hal_.fileSize(text, &size)) return fail(status, ST_NOT_FOUND, out_, text);
      int got = offset >= size ? 0 : hal_.fileRead(text, offset, out_ + 1, want);
      if (got < 0) { ioErrors_++; return fail(status, ST_IO_ERROR, out_, "read"); }
      return got;
    }

    case M_FILE_DELETE: {
      if (run_ != R_IDLE) return fail(status, ST_BUSY, out_, "running");
      size_t len = (size_t)n < sizeof(text) - 1 ? (size_t)n : sizeof(text) - 1;
      memcpy(text, p, len);
      text[len] = 0;
      if (!hal_.fileDelete(text)) return fail(status, ST_NOT_FOUND, out_, text);
      return 0;
    }
  }
  *status = ST_UNKNOWN_COMMAND;
  return 0;
}

// ---- configuration ---------------------------------------------------------------------------------

void Node::loadConfig(const char *text, size_t n) {
  if (text != config_) {
    if (n > CONFIG_CAP) return;
    memcpy(config_, text, n);
    configLen_ = n;
  }
  uint8_t digest[32];
  Sha256 sha;
  sha.update((const uint8_t *)config_, configLen_);
  sha.finish(digest);
  for (int i = 0; i < 32; i++) snprintf(configSha_ + 2 * i, 3, "%02x", digest[i]);
  hal_.applyConfig(config_, configLen_);
  loadOutputs();
  loadPps();
  memset(peek_, 0, sizeof(peek_));
  liveReset();  // the stream table changed
}

// ---- time ----------------------------------------------------------------------------------------------

// Node-clock time of a UTC instant, from the newest time mark and, when there are two or more, the rate
// between the oldest and newest kept marks.
bool Node::utcToLocal(uint64_t utcNs, uint64_t *localUs) {
  if (pairCount_ == 0) return false;
  const Pair &last = pairs_[(pairNext_ - 1 + PAIRS) % PAIRS];
  double usPerNs = 1e-3;
  if (pairCount_ >= 2) {
    const Pair &first = pairs_[(pairNext_ - pairCount_ + PAIRS) % PAIRS];
    double dUtc = (double)(int64_t)(last.utcNs - first.utcNs), dLocal = (double)(int64_t)(last.localUs - first.localUs);
    if (dUtc > 1e9 && dLocal > 0) usPerNs = dLocal / dUtc;  // need a second or more between them
  }
  double delta = (double)(int64_t)(utcNs - last.utcNs) * usPerNs;
  double t = (double)last.localUs + delta;
  if (t < 0) return false;
  *localUs = (uint64_t)t;
  return true;
}

// ---- run files (format: host/rigkit/runfile.py) ----------------------------------------------------------

bool Node::writeBlock(uint8_t type, uint8_t stream, uint64_t tUs, uint32_t seq, uint16_t flags, const uint8_t *payload,
                      uint32_t n) {
  uint8_t head[24], tail[4];
  head[0] = 'B'; head[1] = 'K'; head[2] = type; head[3] = stream;
  put32(head + 4, n);
  put64(head + 8, tUs);
  put32(head + 16, seq);
  put16(head + 20, flags);
  put16(head + 22, crc16(head, 22));
  put32(tail, crc32(payload, n));
  bool ok = hal_.fileAppend(head, 24) && (n == 0 || hal_.fileAppend(payload, n)) && hal_.fileAppend(tail, 4);
  if (!ok) { ioErrors_++; return false; }
  partWritten_ += 28 + n;
  blocks_++;
  return true;
}

bool Node::openPart() {
  char fname[96];
  snprintf(fname, sizeof(fname), "run_%s_p%03lu.rkr", runId_, (unsigned long)partIndex_);
  hal_.fileDelete(fname);
  if (!hal_.fileCreate(fname)) return false;
  static char head[2048];
  int o = snprintf(head, sizeof(head),
                   "{\"node\":\"%s\",\"run_id\":\"%s\",\"config_sha256\":%s%s%s,\"start_utc_ns\":%llu,"
                   "\"start_local_us\":%llu,\"start_unsynced\":%s,\"part\":%lu,\"resumed\":%lu,\"clock\":\"local_us\","
                   "\"firmware\":\"%s\",\"streams\":[",
                   name, runId_, configSha_[0] ? "\"" : "", configSha_[0] ? configSha_ : "null",
                   configSha_[0] ? "\"" : "", (unsigned long long)startUtcNs_, (unsigned long long)startLocalUs_,
                   startUnsynced_ ? "true" : "false", (unsigned long)partIndex_, (unsigned long)resumes_, FIRMWARE);
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) {
    const StreamInfo &s = hal_.stream(i);
    o += snprintf(head + o, sizeof(head) - (size_t)o,
                  "%s{\"device\":\"%s\",\"dtype\":\"%s\",\"channels\":%s,\"rate_hz\":%.4f,\"scale\":%.9g,\"unit\":\"%s\"}",
                  i ? "," : "", s.device, s.dtype, s.channels, (double)s.rateHz, s.scale, s.unit);
    if (o >= (int)sizeof(head) - 8) return false;
  }
  o += snprintf(head + o, sizeof(head) - (size_t)o, "]}");
  uint8_t pre[8] = {'R', 'K', 'R', '1', 1, 0, 0, 0};
  put16(pre + 6, (uint16_t)o);
  partWritten_ = 8 + (uint32_t)o;
  return hal_.fileAppend(pre, 8) && hal_.fileAppend((const uint8_t *)head, (uint32_t)o);
}

void Node::closePart(bool last) {
  char end[256];
  int o = snprintf(end, sizeof(end), "{\"blocks\":%lu,\"dropped_samples\":%lu,\"last_part\":%s,\"samples\":[",
                   (unsigned long)blocks_, (unsigned long)dropped_, last ? "true" : "false");
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++)
    o += snprintf(end + o, sizeof(end) - (size_t)o, "%s%llu", i ? "," : "", (unsigned long long)samples_[i]);
  o += snprintf(end + o, sizeof(end) - (size_t)o, "]}");
  writeBlock(4, 0, hal_.micros64(), 0, 0, (const uint8_t *)end, (uint32_t)o);
  if (!hal_.fileClose()) ioErrors_++;
}

void Node::writeRunMarker() {
  char text[128];
  int o = snprintf(text, sizeof(text), "{\"run_id\":\"%s\",\"resumes\":%lu}", runId_, (unsigned long)resumes_);
  hal_.fileDelete("run.state");
  if (!(hal_.fileCreate("run.state") && hal_.fileAppend((const uint8_t *)text, (uint32_t)o))) ioErrors_++;
  hal_.fileClose();
}

void Node::resumeRun() {
  uint32_t size = 0;
  char text[160];
  if (run_ != R_IDLE || !hal_.fileSize("run.state", &size) || size == 0 || size >= sizeof(text)) return;
  if (hal_.fileRead("run.state", 0, (uint8_t *)text, (int)size) != (int)size) return;
  text[size] = 0;
  uint32_t resumes = (uint32_t)jsonGetNum(text, text + size, "resumes", 0) + 1;
  if (!jsonGetStr(text, text + size, "run_id", runId_, sizeof(runId_)) || !runId_[0] || resumes > MAX_RESUMES ||
      hal_.streamCount() == 0) {
    hal_.fileDelete("run.state");
    runId_[0] = 0;
    return;
  }
  char fname[96];
  for (partIndex_ = 0; partIndex_ < 1000; partIndex_++) {  // the first part number not on the card yet
    snprintf(fname, sizeof(fname), "run_%s_p%03lu.rkr", runId_, (unsigned long)partIndex_);
    if (!hal_.fileSize(fname, &size)) break;
  }
  if (partIndex_ >= 1000) { hal_.fileDelete("run.state"); runId_[0] = 0; return; }
  resumes_ = resumes;
  resumeWanted_ = true;
  startUtcNs_ = 0;
  startUnsynced_ = true;  // the clock began again at zero: this part's times rest on marks still to come
  startLocalUs_ = hal_.micros64();
  stopLocalUs_ = 0;
  writeRunMarker();
  blocks_ = 0;
  dropped_ = 0;
  memset(seq_, 0, sizeof(seq_));
  memset(samples_, 0, sizeof(samples_));
  if (!openPart()) { ioErrors_++; hal_.fileClose(); run_ = R_FAULT; return; }
  int o = snprintf(text, sizeof(text), "{\"event\":\"resumed after restart\",\"resumes\":%lu}", (unsigned long)resumes_);
  writeBlock(3, 0, hal_.micros64(), 0, 0, (const uint8_t *)text, (uint32_t)o);
  pairsUnwritten_ = 0;
  startStreams();
}

void Node::beginRun() {
  partIndex_ = 0;
  blocks_ = 0;
  dropped_ = 0;
  memset(seq_, 0, sizeof(seq_));
  memset(samples_, 0, sizeof(samples_));
  if (resumeWanted_) writeRunMarker();
  if (!openPart()) { ioErrors_++; hal_.fileClose(); run_ = R_FAULT; return; }
  // Start with every time mark held, so a short run still has pairs for the clock fit.
  pairsUnwritten_ = pairCount_;
  startStreams();
}

void Node::startStreams() {
  lastSyncUs_ = hal_.micros64();
  for (int i = 0; i < nOuts_; i++) {  // first flash part of a period in, at a place that differs between nodes
    outs_[i].count = 0;
    outs_[i].nextUs = outs_[i].periodUs ? lastSyncUs_ + outs_[i].periodUs * (uint64_t)(1 + (address + i) % 4) / 4 : 0;
  }
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++)
    if (!hal_.streamStart(i)) {
      char msg[80];
      int o = snprintf(msg, sizeof(msg), "{\"error\":\"stream did not start\",\"device\":\"%s\"}", hal_.stream(i).device);
      writeBlock(3, 0, hal_.micros64(), 0, 0, (const uint8_t *)msg, (uint32_t)o);
    }
  run_ = R_RUNNING;
}

void Node::endRun() {
  logStreams();
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) hal_.streamStop(i);
  closePart(true);
  run_ = R_IDLE;
  stopLocalUs_ = 0;
  hal_.fileDelete("run.state");
}

void Node::logStreams() {
  while (pairsUnwritten_ > 0) {
    const Pair &pr = pairs_[(pairNext_ - pairsUnwritten_ + PAIRS) % PAIRS];
    uint8_t pl[10];
    put64(pl, pr.utcNs);
    put16(pl + 8, pr.id);
    writeBlock(2, 0, pr.localUs, 0, 0, pl, 10);
    pairsUnwritten_--;
  }
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) {
    const StreamInfo &s = hal_.stream(i);
    for (int pass = 0; pass < 4; pass++) {  // bounded, so one busy stream cannot starve the bus
      uint64_t t0 = 0;
      uint16_t flags = 0;
      int n = hal_.streamRead(i, block_, BLOCK_BYTES / s.sampleBytes, &t0, &flags);
      if (n <= 0) break;
      if (flags & FLAG_LOST) dropped_++;
      stats(i, block_, n, t0, true);
      if (!writeBlock(1, (uint8_t)i, t0, seq_[i]++, flags, block_, (uint32_t)n * s.sampleBytes)) { faultRun(); return; }
      samples_[i] += (uint32_t)n;
    }
  }
  liveExpire();
  if (syncPeriodUs && hal_.micros64() - lastSyncUs_ > syncPeriodUs) {
    lastSyncUs_ = hal_.micros64();
    if (!hal_.fileSync()) { ioErrors_++; faultRun(); return; }
  }
  if (partWritten_ >= partBytes) {
    closePart(false);
    partIndex_++;
    if (!openPart()) { ioErrors_++; faultRun(); }
  }
}

// A write failed (card full, card removed): stop sampling and keep what is on the card.
void Node::faultRun() {
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) hal_.streamStop(i);
  hal_.fileClose();
  run_ = R_FAULT;
}

// ---- captures and statistics ----------------------------------------------------------------------------

static double sampleValue(const StreamInfo &s, const uint8_t *p) {
  if (s.dtype[0] == 'f') { float v; memcpy(&v, p, 4); return v; }
  if (strcmp(s.dtype, "int32") == 0) { int32_t v; memcpy(&v, p, 4); return v; }
  int16_t v;
  memcpy(&v, p, 2);
  return v;
}

void Node::stats(int si, const uint8_t *data, int nSamples, uint64_t t0Us, bool feedLive) {
  const StreamInfo &s = hal_.stream(si);
  Peek &pk = peek_[si];
  Live *lv = feedLive ? liveSlot(si) : nullptr;
  int ch = s.nChannels > 8 ? 8 : s.nChannels, width = s.sampleBytes / s.nChannels;
  double sum[8] = {0}, sq[8] = {0};
  for (int c = 0; c < ch; c++) { pk.mn[c] = 1e300; pk.mx[c] = -1e300; }
  for (int k = 0; k < nSamples; k++)
    for (int c = 0; c < ch; c++) {
      double raw = sampleValue(s, data + (size_t)k * s.sampleBytes + (size_t)c * width), v = raw * s.scale;
      sum[c] += v; sq[c] += v * v;
      if (v < pk.mn[c]) pk.mn[c] = v;
      if (v > pk.mx[c]) pk.mx[c] = v;
      if (lv) {
        if (c == 0 && lv->have == 0) lv->accStartUs = t0Us + (uint64_t)((double)k * 1e6 / s.rateHz);
        if (lv->cic) {
          lv->integ[0][c] += (uint64_t)(int64_t)raw;
          lv->integ[1][c] += lv->integ[0][c];
          lv->integ[2][c] += lv->integ[1][c];
        } else {
          lv->acc[c] += v;
        }
        if (c == ch - 1 && ++lv->have >= lv->every) {  // one reduced sample is complete
          float out[8];
          double periodUs = (double)lv->every * 1e6 / s.rateHz, gain = (double)lv->every * lv->every * lv->every;
          for (int q = 0; q < ch; q++) {
            if (lv->cic) {
              uint64_t d = lv->integ[2][q];
              for (int st = 0; st < 3; st++) { uint64_t prev = lv->comb[st][q]; lv->comb[st][q] = d; d -= prev; }
              out[q] = (float)((double)(int64_t)d / gain * s.scale);
            } else {
              out[q] = (float)(lv->acc[q] / lv->every);
              lv->acc[q] = 0;
            }
          }
          lv->have = 0;
          if (lv->settle > 0) { lv->settle--; continue; }
          int at = (lv->head + lv->count) % LIVE_RING;
          if (lv->count == LIVE_RING) { lv->head = (uint16_t)((lv->head + 1) % LIVE_RING); lv->lost = true; }
          else lv->count++;
          memcpy(lv->ring[at], out, sizeof(out));
          // time of the middle of what this sample averages: half a period after the group's start
          // for a mean, half a period before it for the three-stage filter
          lv->newestUs = lv->cic ? lv->accStartUs - (uint64_t)(periodUs / 2) : lv->accStartUs + (uint64_t)(periodUs / 2);
        }
      }
    }
  for (int c = 0; c < ch; c++) {
    pk.mean[c] = sum[c] / nSamples;
    double var = sq[c] / nSamples - pk.mean[c] * pk.mean[c];
    pk.rms[c] = var > 0 ? sqrt(var) : 0;
  }
  pk.n = (uint32_t)nSamples;
  pk.valid = true;
}

// LIVE: sets the reduced rate for one stream (0 switches it off) and returns what has gathered since
// the last call. Reply: u64 node time of the first sample, f32 reduced rate, f32 scale, u16 sample
// count, u8 channels, u8 format (0: int16, value = raw * scale; 1: float32 in physical units),
// u16 flags (1: older samples were lost, 2: not recording, 4: preview), u16 samples reduced into one;
// then the samples.
int Node::live(int si, double rateHz, uint8_t *status) {
  const StreamInfo &s = hal_.stream(si);
  Live *lv = liveSlot(si);
  uint8_t *h = out_ + 1;
  memset(h, 0, LIVE_HEAD);
  int ch = s.nChannels > 8 ? 8 : s.nChannels;
  bool asInt = strcmp(s.dtype, "int16") == 0;
  float scale = asInt ? (float)s.scale : 1.0f;
  memcpy(h + 12, &scale, 4);
  h[18] = (uint8_t)ch;
  h[19] = asInt ? 0 : 1;
  uint16_t state = (uint16_t)(run_ == R_RUNNING ? 0 : run_ == R_PREVIEW ? 2 | 4 : 2);
  put16(h + 20, state);
  if (rateHz <= 0) {
    if (lv) lv->stream = -1;
    return LIVE_HEAD;
  }
  double want = s.rateHz / rateHz;
  uint16_t every = want < 1 ? 1 : want > 30000 ? 30000 : (uint16_t)(want + 0.5);  // 16 + 3 * 15 bits fit 64
  if (!lv) {
    lv = liveSlot(-1);
    if (!lv) return fail(status, ST_BUSY, out_, "no free live slot");
    memset(lv, 0, sizeof(*lv));
    lv->stream = si;
  }
  if (lv->every != every) {  // new rate: start clean
    lv->every = every;
    lv->have = lv->head = lv->count = 0;
    lv->lost = false;
    lv->cic = asInt && every > 1;
    lv->settle = lv->cic ? 3 : 0;
    memset(lv->acc, 0, sizeof(lv->acc));
    memset(lv->integ, 0, sizeof(lv->integ));
    memset(lv->comb, 0, sizeof(lv->comb));
  }
  lv->lastReadUs = hal_.micros64();
  int width = asInt ? 2 : 4, room = (LIVE_REPLY - LIVE_HEAD) / (ch * width);
  int n = lv->count < room ? lv->count : room;
  double periodUs = (double)every * 1e6 / s.rateHz;
  float rate = (float)(s.rateHz / every);
  if (lv->count > 0) put64(h, lv->newestUs - (uint64_t)((double)(lv->count - 1) * periodUs));
  memcpy(h + 8, &rate, 4);
  put16(h + 16, (uint16_t)n);
  put16(h + 20, (uint16_t)((lv->lost ? 1 : 0) | state));
  put16(h + 22, every);
  lv->lost = false;
  uint8_t *p = h + LIVE_HEAD;
  for (int i = 0; i < n; i++)
    for (int c = 0; c < ch; c++) {
      float v = lv->ring[(lv->head + i) % LIVE_RING][c];
      if (asInt) {
        double raw = v / s.scale;
        int16_t r = raw > 32767 ? 32767 : raw < -32768 ? -32768 : (int16_t)(raw < 0 ? raw - 0.5 : raw + 0.5);
        memcpy(p, &r, 2);
      } else {
        memcpy(p, &v, 4);
      }
      p += width;
    }
  lv->head = (uint16_t)((lv->head + n) % LIVE_RING);
  lv->count = (uint16_t)(lv->count - n);
  return LIVE_HEAD + n * ch * width;
}

int Node::peek(const char *device) {
  int si = findStream(device);
  const StreamInfo &s = hal_.stream(si);
  if (run_ != R_RUNNING && run_ != R_PREVIEW) {  // idle: sample for a quarter second
    if (!hal_.streamStart(si)) return json("{\"error\":\"stream did not start\"}");
    int have = 0, maxS = BLOCK_BYTES / s.sampleBytes, want = (int)(s.rateHz * 0.25f);
    if (want < 1) want = 1;
    if (want > maxS) want = maxS;
    uint64_t t0, until = hal_.micros64() + 1500000;
    uint16_t flags;
    while (have < want && hal_.micros64() < until) {
      int n = hal_.streamRead(si, block_ + (size_t)have * s.sampleBytes, want - have, &t0, &flags);
      if (n > 0) have += n; else hal_.idle();
    }
    hal_.streamStop(si);
    if (have > 0) stats(si, block_, have); else peek_[si].valid = false;
  }
  const Peek &pk = peek_[si];
  int ch = s.nChannels > 8 ? 8 : s.nChannels;
  int o = snprintf((char *)out_ + 1, MAX_PAYLOAD, "{\"rate_hz\":%.4f,\"n\":%lu,\"unit\":\"%s\",\"channels\":%s",
                   (double)s.rateHz, (unsigned long)(pk.valid ? pk.n : 0), s.unit, s.channels);
  const char *names[4] = {"mean", "rms", "min", "max"};
  const double *vals[4] = {pk.mean, pk.rms, pk.mn, pk.mx};
  for (int q = 0; q < 4; q++) {
    o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), ",\"%s\":[", names[q]);
    for (int c = 0; c < ch; c++)
      o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "%s%.6g", c ? "," : "", pk.valid ? vals[q][c] : 0.0);
    o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "]");
  }
  o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "}");
  return o;
}

// Self-test "bus_speed": run every stream alone for half a second and report the samples per second
// that arrive, and how many reads were flagged as lost or failed. Samples come in bursts (one per sampling
// tick or audio block), and a sensor's FIFO already holds some when the stream starts. So the first 50 ms are
// thrown away, and the rate is taken from one burst to a later one, not over a window cut at any instant.
int Node::busSpeed() {
  int o = snprintf((char *)out_ + 1, MAX_PAYLOAD, "{\"test\":\"bus_speed\",\"reads_per_s\":{");
  uint32_t errors = 0;
  for (int i = 0; i < hal_.streamCount() && i < MAX_STREAMS; i++) {
    const StreamInfo &s = hal_.stream(i);
    uint32_t perSecond = 0;
    if (hal_.streamStart(i)) {
      const uint64_t settleUs = 50000, windowUs = 500000;
      uint64_t t0 = hal_.micros64(), now = t0, firstUs = 0, lastUs = 0, tFirst;
      uint32_t count = 0, upToLast = 0, bursts = 0;  // upToLast: samples between the first burst and the latest
      uint16_t flags;
      bool newBurst = true;
      while ((now = hal_.micros64()) - t0 < settleUs + windowUs) {
        int n = hal_.streamRead(i, block_, BLOCK_BYTES / s.sampleBytes, &tFirst, &flags);
        if (n <= 0) { newBurst = true; hal_.idle(); continue; }
        if (now - t0 < settleUs) { newBurst = false; continue; }
        if (flags) errors++;
        if (newBurst) {
          if (bursts++ == 0) firstUs = now;
          upToLast = count;
          lastUs = now;
          newBurst = false;
        }
        if (bursts) count += (uint32_t)n;
      }
      hal_.streamStop(i);
      // A burst's samples were taken before it arrived, so the ones up to the latest burst's start span the time.
      if (bursts > 1) perSecond = (uint32_t)((double)upToLast * 1e6 / (double)(lastUs - firstUs) + 0.5);
    } else {
      errors++;
    }
    o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "%s\"%s\":%lu", i ? "," : "", s.device,
                  (unsigned long)perSecond);
  }
  o += snprintf((char *)out_ + 1 + o, (size_t)(MAX_PAYLOAD - o), "},\"errors\":%lu}", (unsigned long)errors);
  return o;
}

// Capture file format: host/rigkit/capture.py.
int Node::capture(const char *device, uint32_t durationMs) {
  int si = findStream(device);
  const StreamInfo &s = hal_.stream(si);
  if (durationMs > 30000) durationMs = 30000;
  char fname[64];
  snprintf(fname, sizeof(fname), "cap_%s.rkc", device);
  hal_.fileDelete(fname);
  if (!hal_.fileCreate(fname)) return -1;
  if (!hal_.streamStart(si)) { hal_.fileClose(); return -1; }
  char head[384];
  int o = snprintf(head, sizeof(head),
                   "{\"device\":\"%s\",\"rate_hz\":%.4f,\"channels\":%s,\"dtype\":\"%s\",\"scale\":%.9g,"
                   "\"unit\":\"%s\",\"t0_local_us\":%llu,\"node\":\"%s\"}",
                   s.device, (double)s.rateHz, s.channels, s.dtype, s.scale, s.unit,
                   (unsigned long long)hal_.micros64(), name);
  uint8_t pre[6] = {'R', 'K', 'C', '1', 0, 0};
  put16(pre + 4, (uint16_t)o);
  bool ok = hal_.fileAppend(pre, 6) && hal_.fileAppend((const uint8_t *)head, (uint32_t)o);
  uint32_t want = (uint32_t)((double)s.rateHz * durationMs / 1000.0 + 0.5), have = 0, size = 6 + (uint32_t)o;
  if (want < 1) want = 1;
  uint64_t until = hal_.micros64() + (uint64_t)durationMs * 1000 + 2000000;
  while (ok && have < want && hal_.micros64() < until) {
    uint64_t t0;
    uint16_t flags;
    uint32_t room = want - have, maxS = BLOCK_BYTES / s.sampleBytes;
    int n = hal_.streamRead(si, block_, (int)(room < maxS ? room : maxS), &t0, &flags);
    if (n > 0) {
      ok = hal_.fileAppend(block_, (uint32_t)n * s.sampleBytes);
      have += (uint32_t)n;
      size += (uint32_t)n * s.sampleBytes;
    } else {
      hal_.idle();
    }
  }
  hal_.streamStop(si);
  ok = hal_.fileClose() && ok;
  if (!ok) return -1;
  return json("{\"file\":\"%s\",\"size\":%lu,\"samples\":%lu}", fname, (unsigned long)size, (unsigned long)have);
}

}  // namespace rk
