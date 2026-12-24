# Swing arm on a servo: a known motion for the sensors and the cameras

Goal: without a shaker, give the motion sensors and the cameras a motion whose size follows from geometry, and use it to check scale, sign, axes and timing. An arm on a servo swings to and fro as a sine; an inertial sensor at a measured distance from the shaft reads accelerations that follow from that distance and the swing, and an AprilTag on the arm lets a camera measure the same swing.

The arm is a tool of its own: [open-servo-shaker](https://github.com/ticohannan/open-servo-shaker). That project has the firmware (an Arduino Mega 2560 or a Teensy 4.1 drives the servo), the wiring, the printed parts, the formulas, the servo's limits and the checks themselves, which work on plain arrays (package `servoshaker`). This guide covers only what is particular to this rig: how its recordings reach those checks. Nothing here has run on hardware.

## 1. Setting up

- The package is optional. Install it on the laptop while it is still online: the pinned line is in `host/requirements.txt`. Everything except `rigkit.swingarm` and notebook section 8.5 runs without it.
- Drive the servo from its own controller, so that both loggers keep logging. A logger Teensy can drive it instead (pins 5, 15 and 22 are free on both loggers in `host/laptop/configs/bench_example.json`), but a Teensy that runs the servo sketch is not logging.
- Follow that project's `docs/first-run.md` up to its section 5 before the checks below.

## 2. The checks on a session

`rigkit.swingarm` reads a session's sensors and tags and hands them to `servoshaker.checks`; the results come back as tables. Record a run with the arm swinging (the loggers and, for the camera check, `record_video=True`), get the data off, then:

**An inertial sensor on the arm checks itself.** Its gyroscope measures the real swing; the accelerometer's readings are then set beside what that swing and r give.

```
table = swingarm.check_imu(ds, "imu_0", radius_m=0.10, frequency_hz=1.0, plane="horizontal",
                           radial="x", tangential="y", axial="z")
```

`radial`, `tangential` and `axial` name the sensor's axis that points outward along the arm, in the direction of increasing angle, and along the shaft; `"-x"` for an axis pointing the other way. Pass: the ratios of measured to expected are within a few percent of 1. How to read a table that does not pass: that project's `docs/guide.md`, section 5.

**An accelerometer without a gyroscope** is checked against a swing known from elsewhere, the inertial sensor on the same arm or the camera:

```
swingarm.check_accelerometer(ds, "acc_0", radius_m=0.10, swing_deg=table.attrs["swing_deg"], frequency_hz=1.0, plane="horizontal")
```

**The camera.** Put an AprilTag on the arm and point the camera along the shaft, so that the tag moves on an arc in the picture. From the recorded video:

```
seen = swingarm.tag_swing(ds.tags(), frequency_hz=1.0, radius_m=0.10)
```

Pass: `seen["swing_deg"]` agrees with the inertial sensor's `swing_deg`; `seen["px_per_m"]` agrees with a ruler in the picture; `seen["residual_deg"]` is small against the swing. For swings under about ±15° the arc is too short to find its own pivot: see `servoshaker.checks.tag_swing`.

**Camera against logger, in time.**

```
swingarm.camera_offset_ms(ds, "imu_0", 1.0, radius_m=0.10)
```

Both see the same sine; the difference of the two fitted phases, turned into time, is how much later the camera's clock puts the swing than the logger's. It cannot tell an offset from the same offset plus half a period, so it is for clocks already known to agree roughly, which the sync LED of [leds-sync-and-light.md](leds-sync-and-light.md) settles. Note the result beside the LED's.

## 3. In practice mode

`rigkit.practice.make_swing(folder, cfg)` writes a made-up swing session (an inertial sensor, an accelerometer, a camera and a tag) in which the arm reaches 90 % of the command, lags it, and the camera's clock is 60 ms late. The checks above are tested against it, and the notebook's section 8.5 runs them on it.

Prepared with assistance from AI.
