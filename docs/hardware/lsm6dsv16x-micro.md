# LSM6DSV16X on the SparkFun Micro 6DoF breakout: specifications used in this project

Role: wave-motion and tilt sensor (class A) at each node. It measures roll, pitch and heave at low frequency, and its on-chip sensor fusion gives a game rotation vector (orientation quaternion).

Sources, retrieved 2026-12-21, copies in [datasheets/lsm6dsv16x/](../../datasheets/lsm6dsv16x/):

- **[ST]**: ST LSM6DSV16X datasheet DS13510 Rev 4 (May 2023)
- **[SCH]**: SparkFun Micro 6DoF LSM6DSV16X schematic, rev. v10
- **[AN]**: ST application note AN5763 Rev 2 (February 2023), https://cdn.sparkfun.com/assets/0/a/c/c/9/an5763-lsm6dsv16x-6axis-imu-with-embedded-sensor-fusion-ai-qvar-for-highend-applications-stmicroelectronics.pdf, retrieved 2026-12-28, no copy here
- **[SF]**: SparkFun product page SEN-21336, https://www.sparkfun.com/sparkfun-micro-6dof-imu-breakout-lsm6dsv16x-qwiic.html

## Board

| Item | Value |
| --- | --- |
| Part | SparkFun Micro 6DoF IMU Breakout, LSM6DSV16X (Qwiic), SEN-21336 [SF] |
| Price | $25.50 [SF] |
| Size | 0.75 × 0.30 in (19.05 × 7.62 mm) [SF] |
| Interface | **I2C only**: CS is tied to 3.3 V on the board and SparkFun marks SPI as not supported [SCH] |
| I2C address | 0x6B default; 0x6A if the ADDR solder jumper is changed [SCH] |
| Connectors | One Qwiic connector (GND, 3.3V, SDA, SCL); two through-hole pads, INT1 and GND, for wire up to 22 AWG [SCH] |
| I2C pull-ups | 2.2 kΩ on SDA and SCL, removable by cutting the I2C_PU jumper [SCH] |
| Power LED | On by default; cut the LED jumper to turn it off [SCH] |
| Supply | 3.3 V from the Qwiic connector [SCH] |

## Connection to the Teensy 4.1

No soldering needed for I2C. Use a Qwiic-to-female-socket cable onto the Teensy header pins:

| Qwiic wire | Teensy 4.1 pin |
| --- | --- |
| Black (GND) | GND |
| Red (3.3V) | 3.3V |
| Blue (SDA) | 18 (SDA, `Wire`) |
| Yellow (SCL) | 19 (SCL, `Wire`) |

Teensy I2C pins are from the PJRC pinout card in [datasheets/teensy41/](../../datasheets/teensy41/) (retrieved 2026-12-18). The Teensy has two more I2C ports (17/16 as `Wire1`, 25/24 as `Wire2`). Keep the ADXL375 on a separate port if it is also used. INT1, for data-ready interrupts, needs a wire soldered into the through-hole pad; polling over I2C works without it.

## Sensor

| Item | Value [ST] |
| --- | --- |
| Accelerometer range | ±2, ±4, ±8, ±16 g |
| Accelerometer sensitivity | 0.061 mg/LSB at ±2 g, 0.488 mg/LSB at ±16 g |
| Accelerometer noise density, high-performance mode | 60 µg/√Hz (±2 to ±16 g) |
| Accelerometer noise density, normal mode | 100 µg/√Hz |
| Accelerometer zero-g offset | ±12 mg typical |
| Accelerometer offset change with temperature | ±0.07 mg/°C typical |
| Gyroscope range | ±125 to ±4000 dps |
| Gyroscope rate noise density, high-performance mode | 2.8 mdps/√Hz |
| Gyroscope zero-rate level | ±1 dps typical |
| Gyroscope zero-rate change with temperature | ±0.006 dps/°C typical |
| Output data rate | up to 7.68 kHz (high-performance); normal mode up to 1.92 kHz |
| FIFO | up to 4.5 KB, with compression |
| Sensor fusion (SFLP) | Game rotation vector, gravity vector and gyroscope bias; output rate 15, 30, 60, 120 (default), 240 or 480 Hz |
| Supply | VDD 1.71 to 3.6 V; VDD_IO 1.08 to 3.6 V |

## Low-pass filters in `rig_node`

`rig_node` runs the chip at 960 Hz and reads its output registers 200 times a second. Vibration above 100 Hz, half the reading rate, then shows up at a frequency it does not have: 190 Hz appears at 10 Hz, 200 Hz as a steady offset (*calculated*). The chip's own filters come before the reading, so they are the place to reduce it. The sketch `lsm6dsv16x_bringup` does not set them.

| Sensor | Filter | Bandwidth | Registers | Without it |
| --- | --- | --- | --- | --- |
| Accelerometer | LPF2 at ODR/20 | 48 Hz (*calculated* from 960 Hz / 20 [ST, table 69]) | CTRL9 (0x18) = 0x08, CTRL8 (0x17) = 0x41, which keeps ±4 g [ST, tables 67 to 71] | 480 Hz, ODR/2 [ST, table 69] |
| Gyroscope | LPF1, setting 101 | 57.9 Hz [ST, table 64] | CTRL7 (0x16) = 0x01, CTRL6 (0x15) = 0x52, which keeps ±500 dps [ST, tables 62 to 66] | 342 Hz [ST, table 21] |

The choice of bandwidth is *assumed* to suit tilt and wave motion. The accelerometer's next wider setting, ODR/10, is 96 Hz, too close to the 100 Hz limit to remove much. None of this has run on hardware.

**What gets through.** The filters roll off gradually. They reduce false low frequencies and do not remove them: a strong vibration near 200 Hz or a multiple of it can still look like slow motion. ST does not publish the filters' order, so the share left is *calculated* for a first-order and a second-order filter; the gyroscope's phase in [AN, table 20] fits second order.

| Vibration at | Appears at | Accelerometer, share left (first / second order) | Gyroscope, share left (second order) |
| --- | --- | --- | --- |
| 5 Hz | 5 Hz | 99.5 % / 100 % | 100 % |
| 20 Hz | 20 Hz | 92 % / 99 % | 99 % |
| 100 Hz | 100 Hz | 43 % / 22 % | 32 % |
| 150 Hz | 50 Hz | 30 % / 10 % | 15 % |
| 190 Hz | 10 Hz | 24 % / 6 % | 9 % |
| 400 Hz | 0 Hz | 12 % / 1 % | 2 % |

Readings between about 20 and 100 Hz are also smaller than the real motion. Take vibration levels from the IIS3DWB, not from this sensor.

**Delay.** Slow signals come out later: the accelerometer by 3.3 ms (first order) to 4.7 ms (second order), *calculated*; the gyroscope by 5.5 ms at 20 Hz against 1.5 ms without LPF1, *calculated* from the phases of 39.6° and 10.9° in [AN, table 20]. `rig_node` does not correct the time stamps for this. What it does to the checks:

- **Taps** (`synccheck.tap_alignment`): a knock is mostly above 48 Hz (*assumed*), so the inertial sensor shows it smaller and later. With made-up knocks ringing at 30 to 400 Hz, those of 0.5 g were timed 0.3 to 1.8 ms later than without the filter, and of those of 0.02 g at 120 Hz and above more were missed than without it, at 250 Hz nearly all (*simulated*). Knock firmly, and compare the loggers' clocks through the IIS3DWB or the sync LED where possible.
- **Swing arm** (`swingarm.check_imu`): at 1 Hz the filters take off at most 0.02 % of the size, and the delay is about 2° of phase (*calculated*). The accelerometer and the gyroscope are delayed almost alike, so the ratios hardly change. `swingarm.camera_offset_ms` includes the delay: the logger's swing comes out about 5 ms late.

**Start-up.** The gyroscope needs 30 ms to turn on [ST] and LPF1 up to 18.3 ms to settle [AN, table 25], together 48.3 ms (*calculated*); LPF2 needs up to 21 samples, 22 ms at 960 Hz [AN, table 17]. `rig_node` waits 50 ms after switching the sensors on.

Recordings made before and after this change differ above about 20 Hz, and a run file does not say which filter was set: note the firmware's commit with each recording.

## Notes for class A

- 120 Hz SFLP output meets the class A target of 100 Hz or more.
- The gyroscope zero-rate level of ±1 dps typical drifts heading over time; roll and pitch from the game rotation vector stay referenced to gravity. Log the raw accelerometer and gyroscope as well as the quaternion so the fusion can be redone offline.
- Because the board is I2C only, it cannot serve as the SPI backup for class B vibration. Use the IIS3DWB (or an SPI-capable board) for class B.

Prepared with assistance from AI.
