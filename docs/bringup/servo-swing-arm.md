# Swing arm on a servo: a known motion for the sensors and the cameras

Goal: without a shaker, give the motion sensors and the cameras a motion whose size follows from geometry, and use it to check scale, sign, axes and timing. An arm on a servo swings to and fro as a sine; an inertial sensor at a measured distance from the shaft reads accelerations that follow from that distance and the swing, and an AprilTag on the arm lets a camera measure the same swing.

Hardware, wiring and the first plan are in [iis3dwb-teensy41.md](iis3dwb-teensy41.md), sections 4 and 5. This guide adds the sketch that drives the servo and the checks in `rigkit.swingarm`. Nothing here has run on hardware.

Sources: **[DS]** DSSERVO DS3235 datasheet, copy in `datasheets/ds3235/` (retrieved 2026-12-21). Numbers not from it are marked *assumed* or *calculated*.

## 1. What the sensors should read

With the sensor at distance r from the shaft and the angle θ(t) = A sin(2πft):

| Quantity | Formula | At r = 0.10 m, A = 30°, f = 1 Hz (*calculated*) |
| --- | --- | --- |
| Rotation rate about the shaft (gyroscope) | A·2πf | 188 °/s peak |
| Along the direction of swing, at f, shaft vertical | r·A·(2πf)² | 0.211 g peak |
| Along the arm, at 2f, shaft vertical | r·(A·2πf)²/2 | 0.055 g about a mean of −0.055 g |
| Along the direction of swing, at f, shaft horizontal | swing term and gravity term opposed: g·sin θ − r·A·(2πf)² | 0.295 g peak |

`rigkit.swingarm.expected` gives these as waveforms for any r, A, f and either plane. With the shaft horizontal the swing term and the gravity term along the direction of swing oppose each other and cancel at the arm's own pendulum frequency, √(g/r)/2π: 1.58 Hz at 0.10 m (*calculated*). Swing well below it (gravity leads: a tilt test) or well above it, or turn the shaft vertical.

The servo's speed without load is 0.13 s per 60° at 5 V [DS], 460 °/s (*calculated*). `swingarm.servo_limits(30, 1.0)` compares a swing's fastest rate with 70 % of that (*assumed* margin, since the arm is a load): 30° at 1 Hz peaks at 188 °/s and is within it; 30° stays within it up to 1.7 Hz (*calculated*).

## 2. The sketch

`firmware/teensy/servo_swing/servo_swing.ino`, on a Teensy 4.1 that is not logging (a spare one, or a logger between runs). Servo signal on pin 9. Over USB serial at 115200:

| Command | Does |
| --- | --- |
| `swing 30 1.0 60` | Swings ±30° at 1.0 Hz for 60 s, growing over the first cycle and shrinking over the last |
| `to 20` | Holds 20° from the centre |
| `center`, `stop` | Back to the centre |

While it swings it prints `t_us,commanded_deg,pulse_us` 50 times a second; `rigkit.serialcsv.capture(port, seconds, send="swing 30 1.0 60\n")` reads that into a table.

Before the first swing:

1. Set `TRAVEL_DEG` to the servo's model: 180 or 270 over 500 to 2500 µs [DS].
2. `to 30`, then `to -30`: measure the angle between the two positions with a protractor or from a photo. If it is not 60°, correct `TRAVEL_DEG`.
3. Measure r from the shaft's axis to the sensor chip, not to the board's edge.

The printed angle is the command. The servo lags it, falls short of it at speed and has play in its gears, and it moves in steps of its 2 µs dead band [DS], 0.18° on the 180° model (*calculated*). What the arm really did comes from the sensor or the camera, below.

## 3. The checks

Record a run with the arm swinging (the loggers and, for the camera check, `record_video=True`), get the data off, then:

**An inertial sensor on the arm checks itself.** Its gyroscope measures the real swing; the accelerometer's readings are then set beside what that swing and r give.

```
table = swingarm.check_imu(ds, "imu_0", radius_m=0.10, frequency_hz=1.0, plane="horizontal",
                           radial="x", tangential="y", axial="z")
```

`radial`, `tangential` and `axial` name the sensor's axis that points outward along the arm, in the direction of increasing angle, and along the shaft; `"-x"` for an axis pointing the other way. Pass: the ratios of measured to expected are within a few percent of 1.

| What the table shows | Likely reason |
| --- | --- |
| Both rows off by the same factor | r is wrong, or one of the two scales (accelerometer or gyroscope) |
| One row off, or a ratio near −1 | An axis named wrongly, or pointing the other way |
| `third_order` in the table's attributes above a few percent | The servo is at its speed limit: the swing is turning into a triangle. Lower f or A |
| `swing_deg` well under the commanded angle | Normal at speed: the servo falls short. The check uses the real swing |

**An accelerometer without a gyroscope** is checked against a swing known from elsewhere, the inertial sensor on the same arm or the camera:

```
swingarm.check_accelerometer(ds, "acc_0", radius_m=0.10, swing_deg=table.attrs["swing_deg"], frequency_hz=1.0, plane="horizontal")
```

**The camera.** Put an AprilTag on the arm and point the camera along the shaft, so that the tag moves on an arc in the picture. From the recorded video:

```
seen = swingarm.tag_swing(ds.tags(), frequency_hz=1.0, radius_m=0.10)
```

Pass: `seen["swing_deg"]` agrees with the inertial sensor's `swing_deg`; `seen["px_per_m"]` agrees with a ruler in the picture; `seen["residual_deg"]` is small against the swing. A camera that looks at the arc from the side sees it foreshortened and reports too small a swing.

**Camera against logger, in time.**

```
swingarm.camera_offset_ms(ds, "imu_0", 1.0, radius_m=0.10)
```

Both see the same sine; the difference of the two fitted phases, turned into time, is how much later the camera's clock puts the swing than the logger's. Over many cycles this resolves a small share of a frame. It cannot tell an offset from the same offset plus half a period, so it is for clocks already known to agree roughly, which the sync LED of [leds-sync-and-light.md](leds-sync-and-light.md) settles. Note the result beside the LED's.

## 4. What this does not show

- Anything above a few hertz. This is a check of scale, sign, axes and timing at low frequency and a fraction of a g, not a calibration at the frequencies of machinery vibration.
- The accelerometer's scale on its own. It is tested against the gyroscope's scale and the measured r; gravity (the six-position test of section 5 in the other guide) is the reference that separates them.
- The servo's own vibration is in the record at high frequencies. It is a second test signal, and it is not part of the model.

## 5. In practice mode

`rigkit.practice.make_swing(folder, cfg)` writes a made-up swing session (an inertial sensor, an accelerometer, a camera and a tag) in which the arm reaches 90 % of the command, lags it, and the camera's clock is 60 ms late. The checks above are tested against it, and the notebook's section 8.5 runs them on it.

Prepared with assistance from AI.
