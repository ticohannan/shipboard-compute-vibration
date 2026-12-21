# microSD on a Teensy 4.1: write speed and worst-case delay

Goal: show that a microSD card in the Teensy 4.1's built-in socket is fast enough to log the sensors, and measure the longest single write, which sets the RAM buffer needed to lose no data.

Sources for the numbers below:

- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*.

## 1. Parts and wiring

Parts: Teensy 4.1 and a microSD card formatted FAT32 or exFAT. There is no wiring: the socket is on the board and uses its own 4-bit SDIO port [PJRC]. Power the Teensy from USB.

The sketch creates a 256 MB file named `sd_speed.bin` and deletes it at the end. An existing file with that name is overwritten. Use a card with at least 256 MB free.

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/microsd_bringup/microsd_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/microsd_bringup`.

The sketch uses the SdFat library that ships with the Teensy core, so `firmware/teensy/libraries.txt` needs no entry.

## 3. Expected output

The sketch prints a line for every 32 MB written, then a result. The dots are values that depend on the card:

```
---------------- RESULT ----------------
Average speed      : ... MB/s  (8192 writes of 32 KB, avg ... ms)
Slowest write      : ... ms
Writes > 10/50/100 ms: ... / ... / ...
Teensy A needs     : 0.48 MB/s, buffer ... KB
Teensy B needs     : 0.21 MB/s, buffer ... KB
PASS: fast enough for a full backup copy on the card
```

The test takes about 13 s at 21 MB/s (*calculated*: 268 MB / 21 MB/s). It runs once; press Upload again to repeat it.

The two data rates are *calculated*:

| Logger | Sensors | Rate |
| --- | --- | --- |
| Teensy A | 3 IIS3DWB × 26,667 Hz × 6 bytes | 0.48 MB/s |
| Teensy B | 2 microphones × 44,100 Hz × 2 bytes, 3 IMUs × 960 Hz × 12 bytes, 2,000 bytes/s for slow channels (*assumed*) | 0.21 MB/s |

Buffer = rate × slowest write × 2, where the factor 2 is an *assumed* margin. PASS means the card is more than 3 times faster than Teensy A needs and Teensy A's buffer is under 256 KB.

## 4. Measurements

*Measured* on 2026-12-21, one run on each of two Teensy 4.1 boards. The card make and size were not recorded.

| Item | Board 1 | Board 2 |
| --- | --- | --- |
| Average write speed | 21.0 MB/s | about 20.9 MB/s, estimated from timestamps |
| Slowest 32 KB write | 46.8 ms | not recorded |
| Buffer for Teensy A (*calculated*) | 44 KB | |
| Buffer for Teensy B (*calculated*) | 19 KB | |

Board 1 writes about 44 times faster than Teensy A needs (*calculated*). One run does not show the worst case: cards can stall for longer as they fill, so repeat the test with the final card, nearly full, before fixing the buffer size.

Prepared with assistance from AI.
