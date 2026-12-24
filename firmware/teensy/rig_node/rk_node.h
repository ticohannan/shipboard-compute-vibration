// The control-bus node: frame assembly, every message of the protocol, time marks, stored
// configuration, short captures, run logging to run files. No hardware calls: everything the node
// needs from the board comes through RkHal, so the same code runs on the Teensy and in the host
// test program (host_test/), where the Python test suite talks to it.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
#pragma once
#include "rk_core.h"

namespace rk {

struct StreamInfo {
  char device[32];     // device id from the configuration
  char dtype[8];       // "int16", "int32" or "float32"
  char channels[64];   // JSON array text, for example ["x","y","z"]
  char unit[8];
  uint8_t nChannels;
  uint8_t sampleBytes; // bytes per sample over all channels
  float rateHz;        // nominal
  double scale;        // physical value = raw * scale
};

const uint16_t FLAG_LOST = 1, FLAG_READ_ERROR = 2;

class Hal {
 public:
  virtual ~Hal() {}
  virtual uint64_t micros64() = 0;
  virtual uint64_t storageFree() = 0;
  virtual const char *board() = 0;
  virtual void send(const uint8_t *data, size_t n) = 0;  // bytes onto the bus
  virtual void idle() {}                                 // called inside waits

  // Files. One file is open for writing at a time.
  virtual bool fileSize(const char *name, uint32_t *size) = 0;
  virtual int fileRead(const char *name, uint32_t offset, uint8_t *buf, int n) = 0;
  virtual bool fileCreate(const char *name) = 0;
  virtual bool fileAppend(const uint8_t *data, uint32_t n) = 0;
  virtual bool fileClose() = 0;
  virtual bool fileSync() { return true; }  // make what was appended so far safe against a power loss
  virtual bool fileDelete(const char *name) = 0;
  virtual bool fileAt(int index, char *name, size_t cap, uint32_t *size) = 0;

  // Sensors.
  virtual void applyConfig(const char *json, size_t n) = 0;  // rebuild the stream table
  virtual int streamCount() = 0;
  virtual const StreamInfo &stream(int i) = 0;
  virtual bool streamStart(int i) = 0;
  virtual void streamStop(int i) = 0;
  // Copies up to maxSamples waiting samples; never blocks. tFirstUs = node clock of the first one.
  virtual int streamRead(int i, uint8_t *buf, int maxSamples, uint64_t *tFirstUs, uint16_t *flags) = 0;
  // GPS PPS input. The board stamps each rising edge with the node clock in an interrupt and keeps the
  // stamps until the node takes them. ppsBegin(-1) stops it.
  virtual void ppsBegin(int pin) { (void)pin; }
  virtual int ppsTake(uint64_t *times, int max) { (void)times; (void)max; return 0; }
  // Output pins (LEDs). level: 0 = off, 255 = fully on, between: dimmed where the pin can do it.
  virtual void outputMode(int pin) { (void)pin; }
  virtual void outputWrite(int pin, int level) { (void)pin; (void)level; }
  // Writes a JSON object into out; false when the test name is unknown.
  virtual bool selftest(const char *name, const char *args, const char *argsEnd, char *out, size_t cap) = 0;
};

class Node {
 public:
  Node(Hal &hal, uint8_t address, const char *name);

  // Bus bytes in. Safe to call from an interrupt: it only fills buffers. tUs = arrival time.
  void feed(uint8_t byte, uint64_t tUs);
  // Call often from the main loop: handles received frames and writes run data.
  void service();
  // Loads a stored configuration at boot (the contents of node.json).
  void loadConfig(const char *json, size_t n);
  // Call at boot, after loadConfig. If the node lost power while recording (the marker file run.state
  // is on the card), it goes on recording the same run in a new part file, at once and without the
  // bus. The new part says in its header that it is a resumption, because the node clock started
  // again from zero: times in it need the time marks that arrive after the restart.
  void resumeRun();

  const char *state() const;
  uint32_t partBytes = 1u << 30;  // a run file part is closed and a new one started at this size
  uint64_t syncPeriodUs = 5000000;  // the open run file is made safe on the card this often: a power loss costs at most this much
  uint8_t address;
  char name[24];

 private:
  struct Rx { uint8_t raw[MAX_WIRE]; uint16_t n; uint64_t tUs; };
  static const int RX_SLOTS = 4;
  Rx rx_[RX_SLOTS];
  volatile uint8_t rxHead_ = 0, rxTail_ = 0;
  uint16_t rxFill_ = 0;
  bool rxOverflow_ = false;

  Hal &hal_;
  uint8_t body_[MAX_BODY];
  uint8_t out_[1 + MAX_PAYLOAD];
  uint8_t wire_[MAX_WIRE];
  uint32_t frameErrors_ = 0, ioErrors_ = 0, dropped_ = 0;

  // time marks
  struct Pair { uint64_t localUs; uint64_t utcNs; uint16_t id; };
  static const int PAIRS = 64;
  Pair pairs_[PAIRS];
  int pairCount_ = 0, pairNext_ = 0, pairsUnwritten_ = 0;
  uint16_t latchId_ = 0;
  uint64_t latchUs_ = 0;
  bool latched_ = false;
  bool utcToLocal(uint64_t utcNs, uint64_t *localUs);

  // configuration
  static const size_t CONFIG_CAP = 16384;
  char config_[CONFIG_CAP];
  size_t configLen_ = 0;
  char configSha_[65] = "";

  // run
  // R_PREVIEW: the sensors are sampled and feed PEEK and LIVE, and nothing is written to the card.
  enum RunState { R_IDLE, R_ARMED, R_RUNNING, R_FAULT, R_PREVIEW } run_ = R_IDLE;
  static const uint64_t PREVIEW_STALE_US = 60000000;  // nobody looked for this long: stop sampling
  uint64_t previewTouchUs_ = 0;
  void beginPreview();
  void endPreview();
  void previewStreams();
  void liveExpire();
  char runId_[64] = "";
  uint32_t resumes_ = 0;       // how often this run was taken up again after a restart
  bool resumeWanted_ = true;   // ARM {"resume":0} switches the marker off for a run
  uint64_t lastSyncUs_ = 0;
  static const uint32_t MAX_RESUMES = 50;        // a node that restarts over and over stops trying
  void writeRunMarker();
  void startStreams();
  uint64_t startUtcNs_ = 0, startLocalUs_ = 0, stopLocalUs_ = 0;
  bool startUnsynced_ = false;
  uint32_t partIndex_ = 0, partWritten_ = 0, blocks_ = 0;
  static const int MAX_STREAMS = 12;
  uint32_t seq_[MAX_STREAMS];
  uint64_t samples_[MAX_STREAMS];
  struct Peek { bool valid; uint32_t n; double mean[8], rms[8], mn[8], mx[8]; } peek_[MAX_STREAMS];
  static const int BLOCK_BYTES = 8192;
  uint8_t block_[BLOCK_BYTES];

  void handle(const uint8_t *body, int n, uint64_t tUs);
  int dispatch(uint8_t type, const uint8_t *p, int n, uint64_t tUs, uint8_t *status);
  int json(const char *fmt, ...);
  bool openPart();
  void closePart(bool last);
  bool writeBlock(uint8_t type, uint8_t stream, uint64_t tUs, uint32_t seq, uint16_t flags, const uint8_t *payload,
                  uint32_t n);
  void logStreams();
  void beginRun();
  void endRun();
  void faultRun();
  int capture(const char *device, uint32_t durationMs);
  int peek(const char *device);

  // Reduced live signal. A few streams at a time: while a run records, every `every` samples give
  // one reduced sample into a small ring, and the LIVE message hands the ring's contents out. It
  // costs a few additions per sample in the main loop, never touches the sampling interrupt or the
  // card, and a stream nobody has read for LIVE_STALE_US is switched off again.
  // int16 streams are reduced by a three-stage integrator-comb filter (three running means in a row,
  // in wrapping 64-bit integers), which keeps strong lines above the reduced band from folding into
  // it at nearly full height, as a single mean would let them. Other streams use a single mean.
  static const int LIVE_SLOTS = 6, LIVE_RING = 192, LIVE_HEAD = 24, LIVE_REPLY = 1000;
  static const uint64_t LIVE_STALE_US = 5000000;
  struct Live {
    int stream;                 // -1: slot free
    uint16_t every, have, head, count;
    bool lost;                  // ring overflowed since the last read
    uint64_t accStartUs, newestUs, lastReadUs;
    bool cic;                   // three-stage filter (int16 streams); otherwise a plain mean in acc
    uint8_t settle;             // filter outputs still to discard after a start
    double acc[8];
    uint64_t integ[3][8], comb[3][8];
    float ring[LIVE_RING][8];   // physical units
  } live_[LIVE_SLOTS];
  Live *liveSlot(int si);
  void liveReset();
  int live(int si, double rateHz, uint8_t *status);
  // Outputs: LEDs on pins, from the configuration's devices of part "led". Role "sync": a short flash at
  // an instant the node writes into its run file, for cameras to see (on command, and by itself every
  // flash_period_s during a run). Role "light": switched on, off or dimmed on command.
  static const int MAX_OUTPUTS = 4;
  struct Output {
    char device[32];
    int pin;
    bool sync, activeLow;
    int level;                 // as asked for: 0 to 255
    uint32_t flashMs, count;   // count: flashes since the run began
    uint64_t periodUs, nextUs, offUs;   // offUs: when a flash in progress ends (0: none)
  } outs_[MAX_OUTPUTS];
  int nOuts_ = 0;
  uint32_t outSeed_ = 12345;
  // GPS PPS input: a device of part "pps_input" names the pin. Every edge is counted, kept for
  // TIME_REPORT and, during a run, written into the run file as a block of type 5 whose node time is the
  // edge. The clock is not touched: like the time marks, edges are recorded and used when the file is read.
  static const int PPS_KEEP = 8;
  // An edge sooner than this after the last one is not recorded (assumed: longer than the GPS's pulse, so
  // that ringing on its falling edge is left out; what else gets through is sorted out by the reader).
  static const uint64_t PPS_MIN_GAP_US = 150000;
  int ppsPin_ = -1;
  uint32_t ppsEdges_ = 0, ppsRejected_ = 0;
  uint64_t ppsLastUs_ = 0, ppsRecent_[PPS_KEEP];
  int ppsNext_ = 0, ppsHeld_ = 0;
  void loadPps();
  void collectPps();
  void loadOutputs();
  void outputDrive(Output &o, int level);
  void outputFlash(Output &o, uint32_t ms);
  void serviceOutputs(uint64_t now);
  int busSpeed();
  void stats(int si, const uint8_t *data, int nSamples, uint64_t t0Us = 0, bool feedLive = false);
  int findStream(const char *device);
};

}  // namespace rk
