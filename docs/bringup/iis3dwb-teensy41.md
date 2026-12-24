# IIS3DWB on a Teensy 4.1: breadboard bring-up and servo test plan

Goal: show that the Teensy 4.1 reads the IIS3DWB (STEVAL-MKI208V1K kit) over SPI on a breadboard, then plan a servo-driven arm that swings the sensor at 0.1 to 1 Hz to check calibration and low-frequency performance.

Sources for the numbers below:

- **[IIS]**: ST IIS3DWB datasheet DS12569 Rev 8, copy in `datasheets/iis3dwb/` (retrieved 2026-12-21)
- **[KIT]**: ST STEVAL-MKI208V1K data brief DB4012 Rev 4, copy in `datasheets/iis3dwb/` (retrieved 2026-12-21)
- **[PJRC]**: PJRC Teensy 4.1 page and pinout card, copies in `datasheets/teensy41/` (retrieved 2026-12-18)
- **[TD]**: PJRC Teensyduino download page, https://www.pjrc.com/teensy/td_download.html (retrieved 2026-12-18)
- **[DS]**: DSSERVO DS3235 / DS3235-180 / DS3235-270 datasheet, copy in `datasheets/ds3235/` (retrieved 2026-12-21)

Numbers not from these are marked *assumed* or *calculated*.

## 1. Wiring

Power the Teensy from USB only for this test. Do not connect the 5 V servo supply to Teensy VIN while USB is plugged in [PJRC].

The kit's sensor board connects by its cable to the STEVAL-MKIGIBV2 adapter, which has standard DIL24 pins: 1 to 12 down one side, 13 to 24 back up the other, pin 1 opposite pin 24 [KIT]. Wire the adapter pins:

| Adapter pin | Signal [KIT] | Teensy 4.1 pin | Notes |
| --- | --- | --- | --- |
| 1 | VDD | 3.3V | IIS3DWB VDD range 2.1 to 3.6 V [IIS] |
| 2 | VDDIO | 3.3V | 1.62 V to VDD + 0.1 V [IIS] |
| 13 | GND | GND | |
| 19 | CS | 10 | SPI chip select [PJRC] |
| 20 | SCL (SPI clock) | 13 (SCK) | Teensy's LED is also on pin 13, so it flickers while running [PJRC] |
| 21 | SDA (SPI data in) | 11 (MOSI) | |
| 22 | SDO-SA0 (SPI data out) | 12 (MISO) | |
| 14, 15 | INT1, INT2 | not connected | INT1 must be low or unconnected at power-up [IIS] |
| 3 to 12, 16 to 18, 23, 24 | OCS, CSX, SDX, OSDO, unused | not connected | Auxiliary-interface pins not used by the IIS3DWB |

The sensor board already has 33 Ω series resistors on CS, SCL, SDA and SDO [KIT], which helps with jumper wiring. If WHO_AM_I reads back correctly (section 3), the SPI wiring is right.

Plug the adapter across the breadboard's centre gap. Use short jumpers (under about 15 cm, *assumed* safe at 8 MHz) and keep the ground jumper next to the SPI jumpers.

## 2. Arduino IDE setup on Windows 10

Arduino IDE 2.0.4 or later works; 2.3.10 or later is recommended. Do not use the Microsoft Store version of Arduino [TD].

1. File > Preferences > "Additional boards manager URLs": add `https://www.pjrc.com/teensy/package_teensy_index.json` [TD].
2. Boards Manager (left-side board icon): search "teensy" and install it [TD]. Version 1.62 was current on 2026-12-18 [TD]; the sketch was compile-tested with teensy:avr 1.62.0.
3. Tools > Board > Teensy > Teensy 4.1.
4. Tools > USB Type > Serial.
5. Plug in the Teensy, then pick its port under Tools > Port.
6. Windows 10 needs no extra driver for Teensy serial [TD].

## 3. Run the bring-up sketch

1. Open `firmware/teensy/iis3dwb_bringup/iis3dwb_bringup.ino` and click Upload. Upload works only if the Teensy is already running a sketch; on a new board, or if it fails, press the pushbutton on the Teensy when the IDE asks [TD].
2. Open the Serial Monitor (baud setting does not matter for Teensy USB serial).
3. Expected start-up lines:

   ```
   # WHO_AM_I = 0x7B (expected 0x7B)
   # CTRL1_XL = 0xA0, CTRL3_C = 0x44
   t_ms,n,ax_g,ay_g,az_g,temp_C
   ```

   0x7B is the IIS3DWB's fixed WHO_AM_I value [IIS]. 0xA0 turns the accelerometer on at ±2 g; 0x44 sets block data update and address auto-increment [IIS].

4. Then 100 lines per second, each the average of all samples in a 10 ms block. Check:
   - `n` is about 267 every line (*calculated*: 26.667 kHz output data rate × 10 ms [IIS]); the rate is accurate to ±1 % typical [IIS], so 264 to 270 is normal. A clearly lower number means the loop missed samples.
   - With the board lying flat, the axis pointing up reads about +1.0 g and the other two about 0 g. Factory zero-g offset is ±60 mg typical, ±180 mg maximum [IIS], so expect readings to differ from exactly 0 and 1 g until the six-position test (section 5) removes the offset.
   - `temp_C` is near room temperature. It is uncalibrated: 256 LSB/°C, offset up to ±15 °C [IIS].
5. Turn the board so each axis points up, then down. Each should read about +1 g and −1 g. This is the first six-position check (section 5).

The sketch prints at ±2 g (0.061 mg/LSB [IIS]). Change `FS_CODE` to 1 for ±16 g (0.488 mg/LSB [IIS]) when testing shocks.

Command-line build (optional): `arduino-cli compile --fqbn teensy:avr:teensy41 firmware/teensy/iis3dwb_bringup`.

### If WHO_AM_I is wrong

| Reading | Likely cause |
| --- | --- |
| 0x00 | MISO (SDO) not connected, or no power to the adapter |
| 0xFF | CS stuck high, or MISO floating high |
| Other values | SCK or MOSI swapped, or a loose jumper; try `SPI_CLOCK_HZ = 1000000` |

## 4. Servo arm: hardware plan

### Servo: DS3235 series

The datasheet covers DS3235, DS3235-180 and DS3235-270 [DS]; no separate "DS3235MG" sheet was found, so confirm that the label matches one of these. Values [DS]:

| Item | Value |
| --- | --- |
| Operating voltage | 5 to 7.4 V |
| Stall current | 1.9 A at 5 V, 2.1 A at 6 V, 2.3 A at 7.4 V |
| No-load speed | 0.13 s/60° at 5 V |
| Stall torque | 29 kg·cm at 5 V |
| Pulse width | 500 to 2500 µs, neutral 1500 µs |
| Travel | 180° or 270° over 500 to 2500 µs (by model) |
| Dead band | 2 µs |
| Pulse rate | 50 to 330 Hz |
| Idle current | 5 mA |

### Wiring

| Servo wire | Connects to | Notes |
| --- | --- | --- |
| Power (red) | 5 V supply + through an inline fuse | 5 V is inside the 5 to 7.4 V range [DS]. Fuse about 5 A (*assumed*: above the 1.9 A stall current, well below the supply's 20 A) |
| Ground (brown or black) | 5 V supply − **and** Teensy GND | A common ground is required for the signal |
| Signal (orange, yellow or white) | Teensy pin 9 through a 74AHCT125 buffer powered from 5 V | The DS3235 sheet gives no signal-level spec [DS]. Teensy outputs 3.3 V [PJRC], which some servos treat as the minimum high level, so a 5 V buffer (through-hole DIP-14 part, e.g. SN74AHCT125N) avoids marginal operation. Try it direct first if no buffer is on hand |

Add a 1000 µF, 10 V or higher electrolytic capacitor across the servo power and ground at the breadboard (*assumed* value) to absorb current spikes. The Teensy stays on USB power. The 20 A supply can deliver far more than the breadboard and jumpers can carry, so the fuse protects the wiring.

### Arm

- Arm length to the sensor centre L = 0.10 m (*assumed*; measure the real one, because amplitude scales with it).
- Stiff, light arm (aluminium bar or 3D-printed beam) on a metal servo horn, sensor board bonded flat at the end (cyanoacrylate on Kapton tape).
- The STEVAL kit cable stays connected to the adapter on the breadboard; the data brief does not state the cable length [KIT]. Tie the cable to the arm near the axis so it bends in one place and does not pull on the sensor.
- Clamp the servo to a heavy base or the bench so the base does not rock.

## 5. Calibration and performance tests

Run in this order. Each builds on the previous one.

1. **Static six-position test (no servo).** Hold the sensor still with each axis up, then down, about 30 s each. Offset per axis = (up + down) / 2; sensitivity per axis = (up − down) / 2 g. Gravity is the reference.
2. **Noise floor.** Sensor still on a foam pad, 10 minutes. Compare the spectrum with the documented 75 µg/√Hz (X, Y) and 110 µg/√Hz (Z) [IIS]. Needs raw-rate logging (next firmware step).
3. **Horizontal swing (servo axis vertical).** Gravity is constant, so the sensor sees only arm motion. Command θ(t) = θ₀ sin(2πft) with θ₀ = 30° (*assumed*) and L = 0.10 m:

   | f (Hz) | Tangential peak (mg) | Centripetal peak (mg), at 2f | Peak arm rate (°/s) |
   | --- | --- | --- | --- |
   | 0.1 | 2.1 | 1.1 | 19 |
   | 0.2 | 8.4 | 4.4 | 38 |
   | 0.5 | 52.7 | 27.6 | 94 |
   | 1.0 | 210.8 | 110.4 | 188 |

   All *calculated*: tangential = L·θ₀·(2πf)², centripetal = L·(θ₀·2πf)². The fastest case, 188 °/s, is well under the servo's no-load 460 °/s (*calculated* from 0.13 s/60° [DS]).
4. **Vertical swing (servo axis horizontal).** The arm tilts through gravity, so the sensor sees up to sin(30°) = 0.5 g of gravity change (*calculated*), much larger than the arm's own acceleration below 0.5 Hz. This checks tilt response, which matters for roll and pitch.

### What limits the servo test

- **Step motion at low frequency.** The servo moves in steps no finer than its 2 µs dead band, about 0.18° on a 180° model (*calculated* from [DS]). At 0.1 Hz the arm creeps through these steps, and each step adds a small acceleration spike. Use the 1 s block average, and judge 0.1 to 0.2 Hz mainly with the vertical (gravity) test.
- **Tracking error.** The servo's internal controller lags and may overshoot the command, so the commanded angle is not the true angle. Log the commanded pulse width with the data, and later add the LSM6DSV16X gyro on the arm as an independent angle reference.
- **Servo vibration.** The motor's own PWM and gear noise appear at high frequencies. This is useful as a second test signal but should be filtered out for the low-frequency checks.
- **Sensor radius.** Amplitude scales with L, so measure the distance from the servo axis to the sensor chip, not to the board edge.

### Next firmware steps

1. Raw logging: read every 26.7 kHz sample (FIFO plus data-ready interrupt) and stream binary over USB or write to the SD card.
2. Servo drive: `firmware/teensy/servo_swing` commands θ(t) = θ₀ sin(2πft) on pin 9, 50 times a second, and prints the commanded angle and pulse width over USB. It does not yet log them in the same file as the acceleration; the sensor's own gyroscope or a camera gives what the arm really did ([servo-swing-arm.md](servo-swing-arm.md)).

Prepared with assistance from AI.
