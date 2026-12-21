# ICS-43434 I2S microphone (Adafruit 6049): specifications used in this project

Role: records sound at a node (engine, generator, fans, GPU coil whine) next to the vibration data, so acoustic and structural sources can be told apart. Two microphones can share one I2S bus as left and right channels.

Sources, retrieved 2026-12-21, copies in [datasheets/ics43434/](../../datasheets/ics43434/):

- **[TDK]**: TDK InvenSense ICS-43434 datasheet DS-000069 Rev 1.2
- **[AF]**: Adafruit product page 6049 and the PCB README
- **[SCH]**: Adafruit schematic and fab print (ICS-43434 version, 2024-09-26)

## Board

| Item | Value |
| --- | --- |
| Part | Adafruit I2S MEMS Microphone Breakout, ICS-43434, product 6049 [AF] |
| Price | $8.95 (1 to 9), $8.06 (10 to 99) [AF] |
| Size | 0.65 × 0.50 in, two mounting holes [SCH] |
| Header | 6 pins at 0.1 in, through-hole: 1 VDD, 2 GND, 3 BCLK, 4 DATA, 5 WS, 6 SELECT [SCH] |
| Logic and supply | 1.6 to 3.6 V; not for 5 V logic [AF] |
| Port | Bottom ported: face the hole on the bottom of the board toward the sound [AF] |
| Chip status | The ICS-43434 is discontinued; Adafruit names the SPH0645LM4H as a drop-in replacement [AF] |

## Microphone

| Item | Value [TDK] |
| --- | --- |
| Output | I2S, 24-bit two's complement, MSB first; 64 SCK cycles per WS frame |
| Supply | 1.65 to 3.63 V |
| Sensitivity | −26 dB FS ±1 dB (1 kHz, 94 dB SPL) |
| SNR | 65 dBA high-performance mode, 64 dBA low-power mode |
| Equivalent input noise | 29 dBA SPL |
| Acoustic overload point | 120 dB SPL (10 % THD) |
| Sample rate | 23 to 51.6 kHz high-performance mode; 6.25 to 18.75 kHz low-power mode |
| High-pass filter | −3 dB at 24 Hz, fixed |
| Directionality | Omnidirectional |
| Supply current | 490 µA typical, high-performance mode |
| Channel select | LR (board SELECT) low = left, high = right; internal 100 kΩ pull-down |

Adafruit gives the usable range as about 50 Hz to 15 kHz [AF]. Because of the 24 Hz high-pass [TDK], the microphone does not see wave motion or hull modes below about 20 Hz; those come from the accelerometers.

## Connection to the Teensy 4.1

| Microphone pin | Teensy 4.1 pin (I2S1) |
| --- | --- |
| VDD | 3.3V |
| GND | GND |
| BCLK | 21 (BCLK1) |
| WS | 20 (LRCLK1) |
| DATA | 8 (IN1) |
| SELECT | GND for left channel, 3.3V for right |

Teensy pins are from the PJRC pinout card in [datasheets/teensy41/](../../datasheets/teensy41/) (retrieved 2026-12-18). For two microphones, connect BCLK, WS and DATA in parallel and tie one SELECT to GND, the other to 3.3V. The pins need a straight header soldered into the board's through-holes; no surface-mount soldering.

The Teensy I2S1 port also serves the Teensy Audio library's I2S input, which runs at 44.1 kHz by default (*assumed*, not checked against the library source here), inside the high-performance range above.

Prepared with assistance from AI.
