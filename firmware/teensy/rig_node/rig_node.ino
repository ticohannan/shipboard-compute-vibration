// Logger node for the RS485 control bus, version 1. One sketch for every Teensy 4.1 node: which
// sensors it reads comes from the node's part of the experiment configuration, sent over the bus
// and kept on the microSD card (node.json). Messages, run files and capture files are specified in
// docs/design/orchestration.md; the message handling itself is rk_node.cpp, which also runs on a
// PC under host/tests/test_firmware.py.
//
// Board: Teensy 4.1 with a microSD card in the built-in slot.
// Libraries (all ship with Teensyduino): SPI, Wire, SdFat, Audio, EEPROM.
//
// Wiring:
//   RS485 transceiver with automatic direction: Teensy 1 (TX1) -> TXD, Teensy 0 (RX1) <- RXD
//   Sensors: as in the experiment configuration. Supported in this version:
//     iis3dwb     SPI (11 MOSI, 12 MISO, 13 SCK) with one chip-select pin each; FIFO, 26.7 kHz
//     lsm6dsv16x  I2C on Wire (18/19), Wire1 (17/16) or Wire2 (25/24); polled at 200 Hz
//     ics43434    I2S through the audio library (21 BCLK, 20 LRCLK, 8 DATA); 44.1 kHz, 16 bit
//     cr4110      analog input through the divider in the configuration; 20 Hz
//   The audio library drives pins 20, 21 and 23 on every node, also one without microphones.
//
// First use, over USB serial (115200): type  id 2 teensy_a  (address and name; kept in EEPROM).
// Other USB commands: status, ls.
//
// Not yet run on hardware. What the bench must show before a field run: time marks arrive while
// logging, no FLAG_LOST blocks over a two-hour run on the final card, I2C reads from the sampling
// interrupt are reliable.
//
// The code is in rig_board.cpp. This file stays empty on purpose: Arduino rewrites .ino files (it adds
// function prototypes at the top), which breaks functions that take types defined further down.
//
// Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
