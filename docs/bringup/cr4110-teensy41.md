# CR4110 current sensor on a Teensy 4.1: bring-up through a voltage divider

Goal: show that the Teensy 4.1 reads AC line current from a CR Magnetics CR4110 transducer, whose 0 to 5 V output must be divided down to the Teensy's 3.3 V range.

Sources for the numbers below:

- **[CR]**: CR Magnetics CR4100 Series datasheet, undated, https://CRMagnetics.com/Assets/ProductPDFs/CR4100%20Series%20.pdf (retrieved 2026-12-21)
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*.

## 1. Parts and wiring

**Mains safety:** do not cut into or strip a mains cord. Pass the hot conductor through the sensor window with a plug-in AC line splitter. Power the sensor from an enclosed 24 V bench supply; a supply with open 120 VAC terminals has to be wired and enclosed by a qualified technician.

Parts: Teensy 4.1, CR4110-10 (10 A range), 24 VDC bench supply, AC line splitter, 10 kΩ and 18 kΩ resistors, 0.1 µF capacitor, a known resistive load.

| From | To | Notes |
| --- | --- | --- |
| 24 V supply + | CR4110 SUPPLY + | 24 VDC ±10 %, 25 mA maximum [CR] |
| 24 V supply − | CR4110 SUPPLY − | |
| CR4110 OUTPUT + | 10 kΩ resistor | 0 to 5 VDC [CR]. **Never directly to a Teensy pin** |
| Other end of the 10 kΩ | 14 (A0) | |
| 14 (A0) | 18 kΩ to GND | |
| 14 (A0) | 0.1 µF to GND | Close to the Teensy |
| CR4110 OUTPUT − | GND | |

Match SUPPLY and OUTPUT to the labels printed on the sensor. Teensy pins accept 0 to 3.3 V only [PJRC].

*Calculated* for this divider:

| Item | Value |
| --- | --- |
| Ratio | 18 / (10 + 18) = 0.643 |
| Pin voltage at 5.0 V output | 3.21 V |
| Sensor output that would reach 3.3 V at the pin | 5.13 V |
| Load on the sensor | 28 kΩ, above the 2 kΩ minimum [CR] |
| Low-pass corner with 0.1 µF | about 250 Hz |

The datasheet gives no upper limit for the output voltage above full scale, so keep the current inside the range. Before connecting pin 14, power the sensor and check the divider with a meter: it must stay below 3.3 V.

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/cr4110_bringup/cr4110_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/cr4110_bringup`.

The sketch needs no libraries, so `firmware/teensy/libraries.txt` needs no entry.

Before uploading, set these constants to match the bench:

| Constant | Set to |
| --- | --- |
| `R_TOP`, `R_BOT` | The two resistor values read with a meter |
| `RANGE_AMPS` | The number after the dash on the sensor label |
| `TURNS` | How many times the hot wire passes through the window |

A CR4110-20 with the hot wire passed through twice also gives a 10 A full scale (*calculated*: 20 A / 2): set `RANGE_AMPS = 20` and `TURNS = 2`.

## 3. Expected output

Start with no current through the sensor: the sketch zeroes itself for 2 s.

```
cr4110_bringup start
full scale = 10.0 A (check this against the CR4110 label)
Zeroing: no current through the sensor for 2 s...
zero offset = ... A (subtracted from readings)
t_ms,pin_V,sensor_V,amps,min_A,max_A,approx_VA_at_120V,clip
```

Then 10 lines per second. Check:

- `amps` is about 0 with no load.
- A known resistive load reads its power divided by the line voltage: a 300 W load at 120 V is 2.5 A (*calculated*).
- Use a load of at least 1 A. Linearity is specified from 10 % to 100 % of full scale [CR], which is 1 to 10 A here. Basic accuracy is 0.5 % [CR].
- `CLIP` never appears. It marks a sensor output above 4.9 V.

The sensor takes up to 250 ms to reach 90 % of a step [CR], so it shows average draw and not fast load changes. If the reading is about 0 with a load running, the whole cord is passing through the window and the hot and neutral currents cancel.

## 4. Measurements

None yet. The sensor had not been wired as of 2026-12-21. Results are kept in the project's private records, not in this guide. Note the date, sensor label, measured resistor values, zero offset, and the reading for each known load next to a reference meter.

Prepared with assistance from AI.
