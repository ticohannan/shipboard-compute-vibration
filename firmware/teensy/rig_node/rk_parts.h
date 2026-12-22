// Part table: what data stream each supported sensor part produces, read from a device entry of
// the node configuration. Shared by the Teensy sketch and the host test program.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
#pragma once
#include <stdio.h>

#include "rk_node.h"

namespace rk {

const float IMU_POLL_HZ = 200.0f;  // one register read per sampling tick
const float ADC_HZ = 20.0f;        // every tenth sampling tick

enum PartKind { PART_UNKNOWN = 0, PART_IIS3DWB, PART_LSM6DSV16X, PART_ICS43434, PART_CR4110 };

inline PartKind partKind(const char *part) {
  if (strcmp(part, "iis3dwb") == 0) return PART_IIS3DWB;
  if (strcmp(part, "lsm6dsv16x") == 0) return PART_LSM6DSV16X;
  if (strcmp(part, "ics43434") == 0) return PART_ICS43434;
  if (strcmp(part, "cr4110") == 0) return PART_CR4110;
  return PART_UNKNOWN;
}

// Fills `out` from one entry of the configuration's "devices" object. Returns the part kind,
// PART_UNKNOWN for parts this firmware does not log.
inline PartKind streamFromConfig(const char *id, int idLen, const char *dev, const char *end, StreamInfo &out) {
  char part[24] = "";
  jsonGetStr(dev, end, "part", part, sizeof(part));
  PartKind kind = partKind(part);
  if (kind == PART_UNKNOWN) return kind;
  memset(&out, 0, sizeof(out));
  if (idLen > (int)sizeof(out.device) - 1) idLen = (int)sizeof(out.device) - 1;
  memcpy(out.device, id, (size_t)idLen);
  const char *settings = jsonFind(dev, end, "settings");
  switch (kind) {
    case PART_IIS3DWB: {  // 16-bit x, y, z from the FIFO at the chip's fixed 26,667 Hz
      double fs = jsonGetNum(settings, end, "full_scale_g", 4);
      strcpy(out.dtype, "int16"); strcpy(out.channels, "[\"x\",\"y\",\"z\"]"); strcpy(out.unit, "g");
      out.nChannels = 3; out.sampleBytes = 6; out.rateHz = 26667.0f;
      out.scale = fs * 0.0000305;  // 0.061 mg/LSB at +-2 g, doubling with each range
      break;
    }
    case PART_LSM6DSV16X: {  // raw accelerometer and gyroscope counts
      // Version 1 polls the output registers at 200 Hz (IMU_POLL_HZ); the chip itself runs at 960 Hz.
      strcpy(out.dtype, "int16"); strcpy(out.unit, "raw");
      strcpy(out.channels, "[\"ax\",\"ay\",\"az\",\"gx\",\"gy\",\"gz\"]");
      out.nChannels = 6; out.sampleBytes = 12; out.rateHz = IMU_POLL_HZ;
      out.scale = 1.0;
      break;
    }
    case PART_ICS43434: {  // 16-bit samples from the Teensy audio library, full scale = 1.0
      strcpy(out.dtype, "int16"); strcpy(out.channels, "[\"pressure\"]"); strcpy(out.unit, "FS");
      out.nChannels = 1; out.sampleBytes = 2; out.scale = 1.0 / 32768.0;
      out.rateHz = 44117.647f;  // the Teensy audio library's exact rate (AUDIO_SAMPLE_RATE_EXACT)
      break;
    }
    case PART_CR4110: {  // amps as float, after divider, range and calibration
      strcpy(out.dtype, "float32"); strcpy(out.channels, "[\"amps\"]"); strcpy(out.unit, "A");
      out.nChannels = 1; out.sampleBytes = 4; out.rateHz = ADC_HZ; out.scale = 1.0;
      break;
    }
    default: break;
  }
  return kind;
}

}  // namespace rk
