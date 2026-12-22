# LSM6DSV16X on a Teensy 4.1: bring-up of three tilt sensors on three I2C buses

Goal: show that the Teensy 4.1 reads three LSM6DSV16X boards at once, and that roll and pitch fused from the accelerometer and gyroscope hold steady when a board is moved without tilting.

Sources for the numbers below:

- **[ST]**: ST LSM6DSV16X datasheet DS13510 Rev 4, copy in `datasheets/lsm6dsv16x/` (retrieved 2026-12-21)
- **[SCH]**: SparkFun Micro 6DoF LSM6DSV16X schematic, copy in `datasheets/lsm6dsv16x/` (retrieved 2026-12-21)
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *measured*. Board details are in [docs/hardware/lsm6dsv16x-micro.md](../hardware/lsm6dsv16x-micro.md).

## 1. Parts and wiring

Parts: Teensy 4.1, three SparkFun Micro 6DoF breakouts (SEN-21336), three Qwiic-to-pin cables. Power the Teensy from USB.

The sensor has only two I2C addresses, 0x6B by default and 0x6A with the ADDR jumper changed [SCH], so three boards cannot share one bus. Each board gets its own Teensy bus [PJRC]:

| Qwiic wire [SCH] | IMU on `Wire` | IMU on `Wire1` | IMU on `Wire2` |
| --- | --- | --- | --- |
| Black (GND) | GND | GND | GND |
| Red (3.3V) | 3.3V | 3.3V | 3.3V |
| Blue (SDA) | 18 | 17 | 25 |
| Yellow (SCL) | 19 | 16 | 24 |

No external pull-ups are needed: each board has 2.2 kΩ on SDA and SCL [SCH]. If a Qwiic cable was cut to make a lead, check each wire with a meter before applying power.

## 2. Build and upload

Arduino IDE and Teensy core setup are in [iis3dwb-teensy41.md, section 2](iis3dwb-teensy41.md#2-arduino-ide-setup-on-windows-10).

1. Open `firmware/teensy/lsm6dsv16x_bringup/lsm6dsv16x_bringup.ino`.
2. Tools > Board > Teensy > Teensy 4.1, and Tools > USB Type > Serial.
3. Click Upload, then open the Serial Monitor.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/lsm6dsv16x_bringup`.

The sketch uses only the Wire library that ships with the Teensy core, so `firmware/teensy/libraries.txt` needs no entry.

## 3. Expected output

```
lsm6dsv16x_bringup start
Wire(18/19) 0x6B  WHO_AM_I=0x70  OK
Wire1(17/16) 0x6B  WHO_AM_I=0x70  OK
Wire2(25/24) 0x6B  WHO_AM_I=0x70  OK
IMUs found: 3
Gyro bias cal: keep all IMUs still for 2 s...
imu,bus,addr,ax_g,ay_g,az_g,|a|_g,gx_dps,gy_dps,gz_dps,roll_acc,pitch_acc,roll_fused,pitch_fused,temp_C,reads_per_s,errors
```

Then 10 lines per second for each IMU. The sensors run at 960 Hz, ±4 g (0.122 mg/LSB) and ±500 dps (17.5 mdps/LSB) [ST].

Check with the boards flat and still:

- WHO_AM_I is 0x70 on all three [ST].
- `|a|_g` is about 1.00. Zero-g offset is ±12 mg typical per axis [ST].
- Gyro columns are about 0 after the bias calibration. Before it, the zero-rate level is ±1 dps typical [ST].
- `errors` stays 0.
- `reads_per_s` is about 460 with three IMUs and 720 with one (*calculated*: 1 ms loop delay plus about 0.39 ms per 14-byte read at 400 kHz). That is below the 960 Hz sensor rate, so this sketch skips samples; reading all of them needs the sensor's FIFO.

Then tilt each board by hand: roll and pitch follow. Then slide a board sideways without tilting it: `roll_acc` and `pitch_acc` jump, and `roll_fused` and `pitch_fused` should move much less.

The fusion is a complementary filter with a 1 s time constant (*assumed*), so it follows the gyro above about 0.16 Hz (*calculated*: 1/(2π × 1 s)) and the accelerometer below. Slower side-to-side motion still leaks into the fused tilt.

| Symptom | Likely cause |
| --- | --- |
| A bus is missing from the list | SDA and SCL swapped, connector not seated, or no 3.3V |
| `errors` counts up | Loose wire, or leads too long for 400 kHz |

## 4. Measurements

All *measured* on one Teensy 4.1 with the three boards on a breadboard, wired as in section 1, the two ICS-43434 microphones on the same board.

**Bring-up sketch, 2026-12-21.** WHO_AM_I 0x70 on all three buses, address 0x6B on each. Boards resting at an angle on their cables, not flat:

| IMU | Bus | `\|a\|_g` (range over 3 lines) | Gyro, deg/s | `errors` |
| --- | --- | --- | --- | --- |
| 0 | `Wire` | 1.013 to 1.015 | within ±1.3 | 0 |
| 1 | `Wire1` | 1.002 to 1.007 | within ±2.1 | 0 |
| 2 | `Wire2` | 0.994 to 0.997 | within ±1.1 | 0 |

`roll_acc` and `roll_fused` agreed within 0.3° on every line.

`reads_per_s` per IMU against the I2C clock, with the sketch reading one 14-byte block at a time:

| IMUs on the board | I2C clock | `reads_per_s` per IMU | `errors` |
| --- | --- | --- | --- |
| 1 | 400 kHz | 710 to 720 | 0 |
| 3 | 400 kHz | 455 | 0 |
| 3 | 1 MHz | 670 | 0 |

The first two rows match the *calculated* 720 and 460 of section 3. At 1 MHz the per-IMU rate is still 70 % of the 960 Hz sensor rate, so reading every sample needs the FIFO either way. 1 MHz ran without errors on short bench leads only; it has not been tried on the final cable lengths.

**`rig_node`, 2026-12-22**, through the notebook (section 5.3, self-test `bus_speed`): `imu_0`, `imu_1` and `imu_2` each 198 reads/s, 0 errors, with the microphones running.

Once, after the board had been reset several times, `i2c_scan` found nothing on `Wire` and `bus_speed` gave `imu_0` 0 reads/s while `Wire1` and `Wire2` worked. Re-seating the wires did not help; removing power from the Teensy for 5 s did. This fits an IMU left holding SDA low by a reset in the middle of a read (*assumed*: not confirmed with a meter or scope). A node that resets on the vessel would lose that IMU until someone removes power, so the firmware should free the bus at start-up (clock SCL until SDA is released, then a stop condition) before `Wire.begin()`.

Prepared with assistance from AI.
