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

A wide lens bends the arc. In the made-up swing a lens of about 120° made the swing read 8 % too large from raw pixels and within 1 % once the camera had a lens calibration (*simulated*): calibrate the camera first ([camera-lens-and-tags.md](camera-lens-and-tags.md)). `seen["straightened"]` says whether the lens was taken out.

```
swingarm.tag_turn_swing(ds.tags(), frequency_hz=1.0)
```

reads the same swing from how far the tag itself turns in the picture. It needs no pivot, so it is the one to use for a short arc, and it should agree with `tag_swing` where both work.

**The arm frame by frame.** The same tag gives the arm's angle in every frame, for looking into what the servo and the arm really do:

```
arm = swingarm.tag_track(ds.tags(), radius_m=0.10)      # angle about the pivot, the tag's own turning, their twist, distance off the arc
swingarm.against_command(arm, "controller.log")         # how much of the command the arm reaches, and how far it strays from its shape
swingarm.moves(arm)                                     # overshoot and settling after every move between two rests
```

These hand the session's tags to `servoshaker.track`; what each column shows is in that project's `docs/guide.md`, section 4. `against_command` takes the controller's serial log as text or as a file.

**A camera on the arm alone, for looking into the servo.** A tag on the arm filmed along the shaft shows what the arm really does, with no logger and no session. Record with `camera.CameraFeed(index, record_to="arm", settings=...)`, then:

```
table = camera.video_tags("arm.avi", "arm_frames.csv", lens=lens, tag_size_mm=20)
track = camera.one_tag(table)        # t_s, x_px, y_px, turn_deg, and with a lens x_mm, y_mm, z_mm
```

`x_px`, `y_px` (straightened where the lens is known) and `turn_deg` are the columns that `servoshaker.checks` takes: `tag_swing(track.t_s, track.x_px, track.y_px, f)`, `angle_swing(track.t_s, -track.turn_deg, f)`, and `camera_response` for the gain and lag against the command, which also wants the sync LED's brightness in every frame: `camera.video_brightness("arm.avi", "arm_frames.csv", box=(x0, y0, x1, y1))`. `turn_deg` counts clockwise as the picture is seen, the other way round from `tag_swing`'s angle, hence the minus sign. With a lens and the tag's printed size, `z_mm` is the tag's distance from the camera: an arm that wobbles out of its plane shows there.

**Camera against logger, in time.**

```
swingarm.camera_offset_ms(ds, "imu_0", 1.0, radius_m=0.10)
```

Both see the same sine; the difference of the two fitted phases, turned into time, is how much later the camera's clock puts the swing than the logger's. It cannot tell an offset from the same offset plus half a period, so it is for clocks already known to agree roughly, which the sync LED of [leds-sync-and-light.md](leds-sync-and-light.md) settles. The logger's side includes the delay of the inertial sensor's low-pass filters, about 5 ms (*calculated*; [lsm6dsv16x-micro.md](../hardware/lsm6dsv16x-micro.md)). Note the result beside the LED's.

## 3. In practice mode

`rigkit.practice.make_swing(folder, cfg)` writes a made-up swing session (an inertial sensor, an accelerometer, a camera and a tag) in which the arm reaches 90 % of the command, lags it, and the camera's clock is 60 ms late. The checks above are tested against it, and the notebook's section 8.5 runs them on it.

Prepared with assistance from AI.
