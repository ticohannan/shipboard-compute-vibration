# Adafruit Ultimate GPS on a Teensy 4.1: NMEA and PPS bring-up

Goal: show that the Teensy 4.1 reads position messages from the GPS and times its one-pulse-per-second (PPS) output, and measure how far the Teensy's clock is off.

Sources for the numbers below:

- **[AF]**: Adafruit Ultimate GPS guide, https://learn.adafruit.com/adafruit-ultimate-gps (retrieved 2026-12-18); a PDF copy of the guide (retrieved 2026-12-21) and the GPS module datasheet are in `datasheets/pa1616s/`
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*.

## 1. Parts and wiring

Parts: Teensy 4.1, Adafruit Ultimate GPS breakout (product 746), and an active 3 V antenna with a uFL adapter [AF] for indoor benches. Power the Teensy from USB.

| GPS pin | Teensy 4.1 pin | Notes |
| --- | --- | --- |
| VIN | 3.3V | Accepts 3.0 to 5.5 V [AF] |
| GND | GND | |
| TX | 0 (RX1) | 3.3 V logic, 9600 baud by default [AF] |
| RX | 1 (TX1) | |
| PPS | 3 | 3.3 V pulse, high for 50 to 100 ms once per second [AF] |

PPS starts only after a 3D fix [AF], so the antenna needs a view of the sky.

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/gps_bringup/gps_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/gps_bringup`.

The sketches need no libraries, so `firmware/teensy/libraries.txt` needs no entry.

## 3. Expected output

```
gps_bringup start
ms,fix,sats,rmc,utc,pps_count,pps_us,ppm,jitter_us
```

Then one line per second. Check:

- `utc` changes every second. This shows that the serial wiring works, with or without a fix.
- `fix` becomes 1 or 2 and `sats` is 4 or more. The guide gives 34 s from a cold start [AF]; near a window it can take several minutes (*assumed*). The red LED blinks about once per second while searching and once every 15 s with a fix [AF].
- `pps_count` then goes up by exactly 1 per second.
- `pps_us` is close to 1,000,000, and `ppm` is steady. `ppm` is the Teensy's clock error against GPS.
- `jitter_us` is the spread of the last 10 pulses. It cannot resolve less than about 0.06 µs (*calculated*: single-precision rounding at 1,000,000 µs).

`# no PPS yet` is normal until there is a fix.

### If no messages arrive

Run `firmware/teensy/gps_raw_check/` with the same wiring. It listens at 9600, 38400, 57600 and 115200 baud for 2 s each, reports how many bytes arrive, then prints the raw messages. No bytes at any rate means a power or TX wiring fault.

## 4. Measurements

None yet on the Teensy: no fix, PPS or clock error has been recorded.

The same GPS board was *measured* on a Raspberry Pi 5 serial port on 2026-12-20. It sent NMEA messages but got no fix indoors without an external antenna.

Results are kept in the project's private records, not in this guide. Note the date, antenna and its position, time to first fix, `sats`, and `ppm` and `jitter_us` after 10 minutes with a fix.

Prepared with assistance from AI.
