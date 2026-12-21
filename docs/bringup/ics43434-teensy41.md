# ICS-43434 microphones on a Teensy 4.1: bring-up of a left and right pair

Goal: show that the Teensy 4.1 records two ICS-43434 microphones as separate left and right channels on one I2S input.

Sources for the numbers below:

- **[TDK]**: TDK InvenSense ICS-43434 datasheet DS-000069 Rev 1.2, copy in `datasheets/ics43434/` (retrieved 2026-12-21)
- **[SCH]**: Adafruit 6049 schematic and fab print, copies in `datasheets/ics43434/` (retrieved 2026-12-21)
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*. Board details are in [docs/hardware/ics43434-mic.md](../hardware/ics43434-mic.md).

## 1. Parts and wiring

Parts: Teensy 4.1, two Adafruit 6049 breakouts with headers soldered on, breadboard and jumpers. Power the Teensy from USB.

| Microphone pin [SCH] | Left microphone | Right microphone |
| --- | --- | --- |
| VDD | 3.3V | 3.3V |
| GND | GND | GND |
| BCLK | 21 (BCLK1) | 21 (BCLK1) |
| WS | 20 (LRCLK1) | 20 (LRCLK1) |
| DATA | 8 (IN1) | 8 (IN1) |
| SELECT | GND | 3.3V |

Both microphones share the clock and data wires; SELECT low is left, high is right [TDK].

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/ics43434_bringup/ics43434_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/ics43434_bringup`.

The sketch uses the Audio library that ships with the Teensy core, so `firmware/teensy/libraries.txt` needs no entry.

## 3. Expected output

As supplied, `PLOT = true`: open Tools > Serial Plotter to see two traces, `L_dBFS` and `R_dBFS`, four times per second. Tap or scratch each microphone: only its own trace should jump.

Set `PLOT = false` for the full columns in the Serial Monitor:

```
t_ms,L_rms_dBFS,L_SPL_dB,L_peak,L_fpeak_Hz,R_rms_dBFS,R_SPL_dB,R_peak,R_fpeak_Hz,audio_mem_max
```

Check:

- A quiet room reads about −70 to −60 dBFS and speech at 30 cm about −40 to −30 dBFS (both *assumed*).
- `peak` stays below 1.0, which is clipping.
- Next to a running fan, `fpeak_Hz` settles on a steady tone. Blade-pass frequency is RPM / 60 × number of blades. FFT bins are 43 Hz wide (*calculated*: 44.1 kHz / 1024).

`SPL_dB` is approximate. The microphone gives −26 dB FS ±1 dB at 94 dB SPL, counted against a full-scale sine wave [TDK]. The sketch measures RMS against digital full scale, where the same tone reads 3 dB lower (*calculated*), so it uses −29 dB as the reference.

### If a channel reads nothing

- One channel flat: check that microphone's SELECT wire.
- Both flat: run `firmware/teensy/ics43434_pin_check/`. It drives the clocks by hand, watches pin 8, and prints a verdict: shorted to GND, shorted to 3.3V, never driven, or sending data.

## 4. Measurements

*Measured* on 2026-12-20 with two microphones on one Teensy 4.1:

| Item | Result |
| --- | --- |
| Channel separation | Left and right respond separately |
| Clipping | None seen |

No sound levels were recorded, and nothing has been compared with a sound level meter. The `SPL_dB` reference changed from −26 to −29 dB after this test.

Prepared with assistance from AI.
