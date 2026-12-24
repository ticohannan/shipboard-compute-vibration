// Control-bus building blocks with no hardware dependence: CRC-16, CRC-32, SHA-256, COBS framing
// and a small JSON reader. Used by the Teensy sketch and by the host test program.
// The frame format and message numbers are specified in docs/design/orchestration.md and must
// match host/rigkit/protocol.py.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

namespace rk {

const int MAX_PAYLOAD = 1024;
const int MAX_BODY = 4 + MAX_PAYLOAD + 2;            // dst src seq type payload crc
const int MAX_WIRE = MAX_BODY + MAX_BODY / 254 + 2;  // after COBS, with the trailing zero

enum Msg : uint8_t {
  M_PING = 0x01, M_IDENT = 0x02, M_STATUS = 0x03, M_TIME_SYNC = 0x04, M_TIME_FOLLOWUP = 0x05, M_TIME_REPORT = 0x06,
  M_CONFIG_PUT = 0x10, M_CONFIG_COMMIT = 0x11, M_CONFIG_HASH = 0x12, M_ARM = 0x20, M_STOP = 0x21, M_PREVIEW = 0x22,
  M_OUTPUT = 0x23,
  M_SELFTEST = 0x30, M_CAPTURE = 0x31, M_PEEK = 0x32, M_LIVE = 0x33,
  M_FILE_LIST = 0x40, M_FILE_INFO = 0x41, M_FILE_READ = 0x42, M_FILE_DELETE = 0x43, M_REPLY = 0x80
};
enum Status : uint8_t { ST_OK = 0, ST_UNKNOWN_COMMAND = 1, ST_BAD_ARGUMENT = 2, ST_BUSY = 3, ST_NOT_FOUND = 4, ST_IO_ERROR = 5 };

// ---- checksums -------------------------------------------------------------------------------

inline uint16_t crc16(const uint8_t *d, size_t n, uint16_t crc = 0xFFFF) {  // CRC-16/CCITT-FALSE
  for (size_t i = 0; i < n; i++) {
    crc ^= (uint16_t)d[i] << 8;
    for (int b = 0; b < 8; b++) crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
  }
  return crc;
}

inline uint32_t crc32(const uint8_t *d, size_t n, uint32_t crc = 0) {  // same as zlib.crc32; chain by passing the result back in
  static uint32_t table[16];
  static bool ready = false;
  if (!ready) {
    for (uint32_t i = 0; i < 16; i++) {
      uint32_t c = i;
      for (int k = 0; k < 4; k++) c = (c & 1) ? (c >> 1) ^ 0xEDB88320u : (c >> 1);
      table[i] = c;
    }
    ready = true;
  }
  crc = ~crc;
  for (size_t i = 0; i < n; i++) {
    crc ^= d[i];
    crc = table[crc & 0x0F] ^ (crc >> 4);
    crc = table[crc & 0x0F] ^ (crc >> 4);
  }
  return ~crc;
}

class Sha256 {
 public:
  Sha256() { reset(); }
  void reset() {
    static const uint32_t init[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                     0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(h_, init, sizeof(h_));
    len_ = 0;
    fill_ = 0;
  }
  void update(const uint8_t *d, size_t n) {
    len_ += n;
    while (n) {
      size_t k = 64 - fill_;
      if (k > n) k = n;
      memcpy(buf_ + fill_, d, k);
      fill_ += k; d += k; n -= k;
      if (fill_ == 64) { block(buf_); fill_ = 0; }
    }
  }
  void finish(uint8_t out[32]) {
    uint64_t bits = len_ * 8;
    uint8_t pad = 0x80;
    update(&pad, 1);
    uint8_t zero = 0;
    while (fill_ != 56) update(&zero, 1);
    uint8_t lenb[8];
    for (int i = 0; i < 8; i++) lenb[i] = (uint8_t)(bits >> (56 - 8 * i));
    update(lenb, 8);
    for (int i = 0; i < 8; i++)
      for (int j = 0; j < 4; j++) out[i * 4 + j] = (uint8_t)(h_[i] >> (24 - 8 * j));
  }

 private:
  static uint32_t rotr(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
  void block(const uint8_t *p) {
    static const uint32_t K[64] = {
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
    uint32_t w[64];
    for (int i = 0; i < 16; i++)
      w[i] = (uint32_t)p[i * 4] << 24 | (uint32_t)p[i * 4 + 1] << 16 | (uint32_t)p[i * 4 + 2] << 8 | p[i * 4 + 3];
    for (int i = 16; i < 64; i++) {
      uint32_t s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >> 3);
      uint32_t s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >> 10);
      w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    uint32_t a = h_[0], b = h_[1], c = h_[2], d = h_[3], e = h_[4], f = h_[5], g = h_[6], h = h_[7];
    for (int i = 0; i < 64; i++) {
      uint32_t t1 = h + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K[i] + w[i];
      uint32_t t2 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
      h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    h_[0] += a; h_[1] += b; h_[2] += c; h_[3] += d; h_[4] += e; h_[5] += f; h_[6] += g; h_[7] += h;
  }
  uint32_t h_[8];
  uint64_t len_;
  uint8_t buf_[64];
  size_t fill_;
};

// ---- COBS ----------------------------------------------------------------------------------------

// Encodes n bytes; out needs n + n/254 + 1 bytes. Returns the encoded length (no trailing zero).
inline size_t cobsEncode(const uint8_t *in, size_t n, uint8_t *out) {
  size_t o = 1, codeAt = 0;
  uint8_t code = 1;
  for (size_t i = 0; i < n; i++) {
    if (in[i] == 0) {
      out[codeAt] = code; codeAt = o++; code = 1;
    } else {
      out[o++] = in[i];
      if (++code == 0xFF) { out[codeAt] = code; codeAt = o++; code = 1; }
    }
  }
  out[codeAt] = code;
  return o;
}

// Decodes n bytes (no zero inside). Returns the decoded length, or -1 when the input is malformed.
inline int cobsDecode(const uint8_t *in, size_t n, uint8_t *out, size_t cap) {
  size_t i = 0, o = 0;
  while (i < n) {
    uint8_t code = in[i];
    if (code == 0 || i + code > n) return -1;
    if (o + code - 1 > cap) return -1;
    for (uint8_t k = 1; k < code; k++) out[o++] = in[i + k];
    i += code;
    if (code < 0xFF && i < n) {
      if (o >= cap) return -1;
      out[o++] = 0;
    }
  }
  return (int)o;
}

// Builds a complete frame (with trailing zero) into out (MAX_WIRE bytes). Returns its length.
inline size_t frameEncode(uint8_t dst, uint8_t src, uint8_t seq, uint8_t type, const uint8_t *payload, size_t n,
                          uint8_t *out) {
  static uint8_t body[MAX_BODY];
  body[0] = dst; body[1] = src; body[2] = seq; body[3] = type;
  if (n) memcpy(body + 4, payload, n);
  uint16_t c = crc16(body, 4 + n);
  body[4 + n] = (uint8_t)(c & 0xFF);
  body[5 + n] = (uint8_t)(c >> 8);
  size_t len = cobsEncode(body, 6 + n, out);
  out[len++] = 0;
  return len;
}

// ---- JSON reader -------------------------------------------------------------------------------------
// Works on text produced by a JSON serializer (no comments, no trailing commas). All functions take
// the value's first character and the end of the buffer.

inline const char *jsonSkipWs(const char *p, const char *end) {
  while (p < end && (*p == ' ' || *p == '\n' || *p == '\r' || *p == '\t')) p++;
  return p;
}

inline const char *jsonSkipString(const char *p, const char *end) {  // p at the opening quote
  p++;
  while (p < end && *p != '"') p += (*p == '\\') ? 2 : 1;
  return p < end ? p + 1 : end;
}

inline const char *jsonSkipValue(const char *p, const char *end) {
  p = jsonSkipWs(p, end);
  if (p >= end) return end;
  if (*p == '"') return jsonSkipString(p, end);
  if (*p == '{' || *p == '[') {
    int depth = 0;
    while (p < end) {
      if (*p == '"') { p = jsonSkipString(p, end); continue; }
      if (*p == '{' || *p == '[') depth++;
      if (*p == '}' || *p == ']') { depth--; if (depth == 0) return p + 1; }
      p++;
    }
    return end;
  }
  while (p < end && *p != ',' && *p != '}' && *p != ']') p++;
  return p;
}

// Steps through an object's members. Start with pos = the '{'. Returns false at the end.
// key/keyLen point at the member name (without quotes); value points at its value.
inline bool jsonNext(const char *&pos, const char *end, const char *&key, int &keyLen, const char *&value) {
  const char *p = jsonSkipWs(pos, end);
  if (p >= end) return false;
  if (*p == '{' || *p == ',') p = jsonSkipWs(p + 1, end);
  if (p >= end || *p != '"') return false;
  const char *k = p + 1;
  p = jsonSkipString(p, end);
  key = k;
  keyLen = (int)(p - 1 - k);
  p = jsonSkipWs(p, end);
  if (p >= end || *p != ':') return false;
  value = jsonSkipWs(p + 1, end);
  pos = jsonSkipValue(value, end);
  return true;
}

inline const char *jsonFind(const char *obj, const char *end, const char *name) {  // value of obj[name], or nullptr
  if (!obj) return nullptr;
  obj = jsonSkipWs(obj, end);
  if (obj >= end || *obj != '{') return nullptr;
  const char *pos = obj, *key, *value;
  int keyLen;
  size_t want = strlen(name);
  while (jsonNext(pos, end, key, keyLen, value))
    if ((size_t)keyLen == want && memcmp(key, name, want) == 0) return value;
  return nullptr;
}

inline bool jsonStr(const char *value, const char *end, char *out, size_t cap) {  // copies a string value
  if (!value || value >= end || *value != '"' || cap == 0) return false;
  const char *p = value + 1;
  size_t o = 0;
  while (p < end && *p != '"' && o + 1 < cap) {
    if (*p == '\\' && p + 1 < end) p++;
    out[o++] = *p++;
  }
  out[o] = 0;
  return true;
}

inline bool jsonNum(const char *value, const char *end, double &out) {  // number, or a string holding one ("0x6B", "10")
  if (!value || value >= end) return false;
  char tmp[32];
  size_t n = 0;
  const char *p = (*value == '"') ? value + 1 : value;
  while (p < end && n + 1 < sizeof(tmp) && *p != '"' && *p != ',' && *p != '}' && *p != ']') tmp[n++] = *p++;
  tmp[n] = 0;
  if (n == 0) return false;
  char *stop = nullptr;
  if (n > 2 && tmp[0] == '0' && (tmp[1] == 'x' || tmp[1] == 'X')) out = (double)strtoul(tmp, &stop, 16);
  else out = strtod(tmp, &stop);
  return stop != tmp;
}

inline bool jsonGetStr(const char *obj, const char *end, const char *name, char *out, size_t cap) {
  return jsonStr(jsonFind(obj, end, name), end, out, cap);
}
inline double jsonGetNum(const char *obj, const char *end, const char *name, double fallback) {
  double v;
  return jsonNum(jsonFind(obj, end, name), end, v) ? v : fallback;
}

}  // namespace rk
