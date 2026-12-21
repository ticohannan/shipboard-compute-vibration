# LSM6DSV16X on the SparkFun Micro 6DoF breakout: specifications used in this project

Role: wave-motion and tilt sensor (class A) at each node. It measures roll, pitch and heave at low frequency, and its on-chip sensor fusion gives a game rotation vector (orientation quaternion).

Sources, retrieved 2026-12-21, copies in [datasheets/lsm6dsv16x/](../../datasheets/lsm6dsv16x/):

- **[ST]**: ST LSM6DSV16X datasheet DS13510 Rev 4 (May 2023)
- **[SCH]**: SparkFun Micro 6DoF LSM6DSV16X schematic, rev. v10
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

## Notes for class A

- 120 Hz SFLP output meets the class A target of 100 Hz or more.
- The gyroscope zero-rate level of ±1 dps typical drifts heading over time; roll and pitch from the game rotation vector stay referenced to gravity. Log the raw accelerometer and gyroscope as well as the quaternion so the fusion can be redone offline.
- Because the board is I2C only, it cannot serve as the SPI backup for class B vibration. Use the IIS3DWB (or an SPI-capable board) for class B.

Prepared with assistance from AI.
