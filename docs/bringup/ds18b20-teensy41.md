# DS18B20 on a Teensy 4.1: bring-up of three probes on one 1-Wire bus

Goal: show that the Teensy 4.1 finds every DS18B20 temperature probe on one data pin, and record each probe's ROM ID before the probes are mounted.

Sources for the numbers below:

- **[ADI]**: Analog Devices (Maxim) DS18B20 datasheet, revision 6, latest history entry 7/19, https://www.analog.com/media/en/knowledge-bundles/ds18b20.md (retrieved 2026-12-21)
- **[SF]**: SparkFun product page SEN-11050, https://www.sparkfun.com/temperature-sensor-waterproof-ds18b20.html (copy dated 2026-10-26)
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*.

## 1. Parts and wiring

Parts: Teensy 4.1, three SparkFun SEN-11050 waterproof probes (DS18B20, 6 ft cable [SF]), one 4.7 kΩ resistor, breadboard and jumpers. Power the Teensy from USB.

| Probe wire [SF] | Teensy 4.1 pin | Notes |
| --- | --- | --- |
| Red | 3.3V | Supply range 3.0 to 5.5 V [ADI]; use 3.3 V, the Teensy pins are not 5 V tolerant [PJRC] |
| Black | GND | |
| White (yellow on some probes, *assumed*) | 2 | Data, shared by all probes |

All three probes connect in parallel to the same three points. One 4.7 kΩ resistor goes from pin 2 to 3.3V at the Teensy end. It is required: the bus needs an external pull-up of about 5 kΩ [ADI].

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/ds18b20_bringup/ds18b20_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/ds18b20_bringup`.

The sketch uses the OneWire library that ships with the Teensy core, so `firmware/teensy/libraries.txt` needs no entry.

## 3. Expected output

The ROM IDs and temperatures here only show the format:

```
ds18b20_bringup start
Probes found: 3
  probe 0  ROM 28XXXXXXXXXXXXXX
  ...
t_ms,probe0_C,probe1_C,probe2_C,...
```

Then one line per second. A 12-bit conversion takes up to 750 ms [ADI], so 1 Hz is close to the fastest rate.

Check:

- Three probes are found and every ROM ID starts with 28, the DS18B20 family code [ADI].
- No `CRC_ERR` appears.
- All probes read within 1 °C of each other at room temperature (*calculated*: each is accurate to ±0.5 °C from −10 to +85 °C [ADI], so two can differ by 1 °C).
- Holding one probe in the hand raises only that probe's column. Label it with its ROM ID.

| Symptom | Likely cause |
| --- | --- |
| `Probes found: 0` | Missing pull-up, no 3.3V or GND, or data not on pin 2 |
| `CRC_ERR` or ROM CRC errors | Loose wire or weak pull-up |
| A reading of exactly 85.00 | Power-on value of the temperature register [ADI]: the probe lost power or did not convert |
| All probes read exactly 0.00 | Data line shorted to GND: all-zero data passes the CRC check |

## 4. Measurements

None yet. The probes had not been wired to the Teensy as of 2026-12-21. Results are kept in the project's private records, not in this guide. Note the date, ROM ID and position of each probe, and the spread at room temperature.

Prepared with assistance from AI.
