# Orchestration software: first runs on hardware

Goal: take every part of `docs/design/orchestration.md` that has only run against simulated nodes, pretend devices or written files, and show it on the real thing, in an order where each stage needs only what the stages before it have shown. Each line is one check with what to run and what counts as a pass.

State of the software: all of it is tested without hardware (stage 0). The limits and times below are *assumed* settings or *calculated* from them unless marked otherwise; none is *measured*. Results do not go in this file: record them, with the date, who measured and the commit used, in the project's private repository.

Other plans this one leans on: the sensor guides in this folder for each part, `heartbeat-links.md` for the heartbeats and the link-status board, and `bus-roles.md` for who is bus master and how that changes.

| Stage | Needs |
| --- | --- |
| 0 | Any computer, then the orchestration laptop |
| 1 | One Teensy 4.1 with its sensors and card, one USB RS485 adapter |
| 2 | The second Teensy |
| 3 | The Pi with GPS, RS485 and the temperature probes |
| 4 | The test PC on the LAN |
| 5 | The cameras |
| 6 | Everything together |

## 0. Without hardware

1. `python -m pytest host/tests -q` passes on a development computer (the firmware tests need `g++`).
2. On the orchestration laptop (Windows 10 or 11, WinPython 3.12, no internet): the same command passes; tests that need `g++` or a pseudo-terminal are skipped.
3. The notebook runs from top to bottom with `SIMULATE = True` and no cell shows an error.
4. Section 12.0: the page opens in the laptop's browser, every panel fills, and the mark "simulated data" shows. Change a poll rate on the page and in the notebook menu: each follows the other within a second.
5. Arm the practice run, tick `signal` on one vibration sensor: a waveform and a spectrum appear on its card. Untick it: the waveform stops growing.
6. Before arming, tick "Preview before a run": every logger shows "preview: NOT recording" and `signal` works without a run.
7. Type a note into the events panel: it appears in the list and as a line on every time plot.
8. Section 13.2: the replay page plays the practice session; speed, pause and restart work.
9. `?view=show` on a second screen: no menus, readable from across a room.
10. Section 12.3: the stuck sensor and the silent logger appear as alarms at the top of the page, with sound, and go when the faults are cleared. Tap a one-tap button: it shows in the events list and in the conditions log of section 12.1.
11. Section 13: the offload table shows every copy as good; sections 13.5 to 13.13 run on the made-up session, the transmissibility cell finds the resonance that `truth` names, and `report.html` opens in the browser with no network.

## 1. One logger, laptop as bus master

Follow the part guides first, so each sensor is known to work with its bring-up sketch.

1. Flash `firmware/teensy/rig_node`; over USB serial give it its address and name (`id 2 teensy_a`); `status` lists the card and no streams yet.
2. Notebook sections 1 to 4 with `SIMULATE = False`: the node answers PING and IDENT.
3. Section 5.2 at 115,200 baud: no lost frames, retries or CRC errors at any payload size. Repeat at each higher rate both ends support and note the highest that stays clean on the real cable.
4. Section 5.3: `spi_whoami` (or `i2c_scan`) finds every configured sensor; `bus_speed` reports each stream within 1 % of its nominal rate (the IIS3DWB's own tolerance, *documented* in its datasheet).
5. Section 5.4: card write speed well above the node's data rate (the design assumes 20 MB/s against 0.48 MB/s).
6. Section 7.1: a 2 s capture of every sensor looks as the part guide says it should (1 g on the axis that points up, a tap shows).
7. Section 11.3: the configuration is stored and the node reports the same hash, also after a power cycle.
8. Section 6: ten time marks give a clock rate error within the crystal's tolerance and residuals of a few hundred microseconds or less (*calculated* from the 200 µs receive timer).
9. A two-minute run: STATUS shows `running`, `dropped_samples` stays 0, the run file reads without problems, and `summary()` shows no flagged blocks and no sequence gaps.
10. The same with the live dashboard open at its default rates: still 0 dropped. This is the first real test of PEEK and STATUS during a run.
11. The same with `signal` ticked for every vibration sensor at 100 Hz: still 0 dropped, the waveform moves when the board is tapped, and the bus share on the page stays under its limit. If blocks are flagged here and not in check 10, the reduced signal costs too much processor time at this rate: repeat at 50 Hz and note both.
12. With no run going, tick "Preview before a run": the node shows "preview: NOT recording", the statistics move when the board is tapped, `signal` gives a waveform, and no run file appears on the card. Arm a run without unticking it: the node records, and after the stop it returns to preview. Stop the dashboard: the node is idle.
13. Leave a live sensor unread (pause the collector for 10 s, then resume): the waveform continues without the node having been restarted.
14. Two hours on the final card with the dashboard open: no flagged blocks, time marks in the file to the end, and the storage "room for" figure on the page falls by two hours.
15. Pull the card during a run: the node goes to `fault`, the page shows an error mark, and the file up to that point still reads.

## 2. The second logger

1. Stage 1, checks 1 to 9, for this node.
2. Run for 30 minutes with all its sensors: the node must still answer at the end. This is the check for the I2C read inside the sampling interrupt next to the audio library (`docs/design/fault-checks.md`).
3. Both loggers on one cable with the laptop as master, termination as configured: section 5.2 again, clean for both.
4. A ten-minute run on both, started with one ARM time: the two run files start within the time-mark accuracy of each other.

## 3. The Pi

1. Set up as `host/pi/README.md` describes. Self-tests `pps`, `gps` and `chrony` pass: edges counted, a fix, chrony locked to PPS.
2. `onewire_scan` finds every probe and reports the read method `bulk` with a pass time near one conversion (0.75 s at 12 bits, *documented* in the DS18B20 datasheet). If it reports `one by one`, readings come every 2 to 3 s with three probes: note the kernel version.
3. Warm one probe by hand: its card on the page follows within 3 s, and the other probes do not move.
4. Laptop through the Pi (`BUS_URL = "socket://<pi>:5485"`): sections 4 to 6 give the same results as with the laptop as master.
5. Time marks from the Pi: clock fits as in stage 1, check 8. With the PPS wired to the loggers as well: the checks of [pps-on-the-loggers.md](pps-on-the-loggers.md), which give the time marks' offset and jitter against the PPS edges.
6. The heartbeat stages of `heartbeat-links.md`.
7. With the dashboard open through the Pi for ten minutes: note the bus share at the default rates and compare with the quarter of the bus the design calculates.

## 4. The test PC

1. Start the agent (`host/testpc/README.md`); section 10 connects, and the Windows time service follows the Pi.
2. `diag_snapshot` writes the inventory; `diag_start` leaves `gpu_log.csv` and `perf_log.csv` growing once a second.
3. The agent's `live` call returns a `gpu` row and a `perf` row with `cpu_percent` and `memory_available_mb`; the test PC tiles on the page fill and move when a load starts. Counter names differ between Windows languages: if a tile stays empty, note the names in `perf_log.csv`.
4. Reference pass of every load at rest: every kind that should run does, GPU kinds included.
5. A ten-minute burst: counts rise on the page; stop the agent's process: an error mark appears within a few seconds and the bus polls carry on; start it again: a note mark.
6. `diag_events` lists what Windows recorded; nothing unexpected at rest.

## 5. The cameras

1. Section 9: each camera passes for brightness, glare and sharpness with the case closed and its lighting on, and finds every tag it should.
2. Dashboard with `cameras=True`: both pictures are live with the tags outlined, and moving a tagged part by hand moves its `tag` plot.
3. `record_video=True` for five minutes: each `.avi` plays, and its frame list has one line per frame at the configured rate with no gaps longer than two frame periods.
4. Flash a light seen by the camera and tap an accelerometer at the same instant: the offset between the frame time and the sensor time is the camera's delay; note it.
5. Exposure held fixed, the lens of each camera calibrated from the printed board, tag sizes and reference tags entered: the checks of [camera-lens-and-tags.md](camera-lens-and-tags.md), among them a tag moved by a known 10 mm in the middle and in a corner of the picture.

## 6. Everything together

1. Notebook sections 2 to 11 in order; the go / no-go table passes.
2. A one-hour run with the load, the dashboard, the link-status board and one or two sensors on `signal`: no flagged blocks on either logger, no error marks that were not caused on purpose.
3. During the run, type in what is done (a door closed, the case tapped): each note sits at the right place on the plots.
4. During the run, halve and double the poll rates from the page: the bus share follows, and nothing else changes.
5. After the run, copy the loggers' run files into the session folder and replay: the full-rate waveform shows the taps at the times of the notes. Give the test PC's time offset (`testpc_utc_offset_s`) and check that its GPU plot lines up with the load's start.
6. Replay the same session before copying the run files: the page still shows statistics, the reduced signal and all marks from `live.jsonl`.
7. Section 13.3 on the copied run files: note how long the first opening takes (it builds the index) and that the second is immediate. Find the strongest line of a vibration sensor, notch it, and check that the next peaks appear.
8. Section 12.0, live spectrum, "as recorded" on one vibration sensor during a short run: the snapshot spectrum shows the same strongest line as check 7, and the run still has no flagged blocks. If it has, the full-rate snapshots cost too much during a run on this logger: note it.
9. Section 13.4: a CSV export at 1 kHz opens in a spreadsheet, and a `.mat` export loads in MATLAB. With video recorded, put a ruler beside one tag, move the tag a known distance, and compare with `dx_mm` in `tags.csv`.
10. Change one value and start the next session (section 14): the session log lists exactly that change.

## 7. Trust, failures and analysis

Each check names what to note; none of these has run on hardware.

**Power loss (one logger on the bench, a card that can be spared).**

1. Start a run, wait a minute, pull the logger's power, wait ten seconds, power it again. Without anything being sent, its status shows `running`, `resumes` 1 and `part` 1, and the page has one error mark for the restart.
2. Stop the run and get the files off (section 13). The first part is reported as cut short and sound up to the cut; note how many seconds before the cut it ends (expected: at most the 5 s between syncs) and how large the file is (a preallocated part keeps its allocated size).
3. The quality check places the second part after the first with a hole of about the off time. Note the hole against a stopwatch.
4. Repeat with the card nearly full, and once with power pulled twice in quick succession.
5. A two-hour run with the 5 s sync on: no flagged blocks. If there are, the sync disturbs sampling on this card: note the count, lengthen `syncPeriodUs` and repeat.

**Laptop loss.**

6. During a run, restart the notebook's kernel. Sections 1, 2, 4, then 12.2: it names the run and its loggers. Section 12.0 again: the page shows the earlier events and carries on.
7. During a run, unplug the laptop from the bus for a minute (with the Pi as bus master): the loggers keep their time marks from the Pi and the run has no hole.

**Offload.**

8. A card with a two-hour run through `offload.from_card`: note the time for copy, read-back and block check, and that `offload.verify` passes afterwards. Give a second place and check both copies.
9. `offload.erase_verified` without `confirm`: it lists what it would delete and deletes nothing. With one copy renamed away it lists nothing for that file.

**Quality check.**

10. On the first real session: every finding is either explained or a real fault. Note each limit that is wrong for this rig (`quality.LIMITS`) and set it: the rate tolerance against the sensors' real rates, the spike limit, the clock scatter with GPS time marks.
11. Unplug one sensor's cable for ten seconds during a run: the page raises the stuck alarm, and the quality check reports the flat stretch or the gap.

**Alarms.**

12. Set each default limit for the rig: temperature limits per probe, the card-space time, the GPU temperature. Warm one probe by hand past a lowered limit: the alarm comes after its hold time, with sound on the laptop's browser, and clears after the probe cools.
13. Tap an accelerometer hard enough to reach the end of its range: the range alarm comes and goes.

**Sync.**

14. Knock on the case five times, two seconds apart, during a run. `synccheck.tap_alignment`: note each logger's mean offset and spread. This is the measured alignment between the two Teensys; compare it with the clock fits' scatter.
15. Switch a lamp on and off in view of both cameras: note the offset between them.

**LEDs and lights** (`leds-sync-and-light.md` has the wiring and its own checks).

14a. Flash each sync LED from the notebook (section 9.1): it lights, and each camera sees it.
14b. A five-minute run with video: `synccheck.led_alignment` has seen every flash of both LEDs in both cameras. Note each camera's `delay_ms`, and `between_loggers` beside the tap result of check 14.
14c. Lights on, case closed: every tag is found in every frame of a ten-second recording; note the brightness the camera section reports.
14d. Switch a light during a run: the run file has the event, and no flagged blocks follow it. If there are, the light's supply disturbs a sensor: move its wiring.

**Swing arm** (`servo-swing-arm.md`).

14e. `to 30`, `to -30` on the servo sketch: the measured angle between them is 60°; if not, correct it with `slope` (open-servo-shaker, `docs/first-run.md`, section 4).
14f. An inertial sensor on the arm, 30° at 1 Hz for a minute: `swingarm.check_imu` gives ratios within a few percent of 1. Note them, the real swing against the command, and `third_order`.
14g. A tag on the arm, camera along the shaft: `tag_swing` agrees with the sensor's swing; note `camera_offset_ms` beside the LED's `delay_ms`.

**Copies.**

14h. Offload to the laptop, `copy_to` the external drive, `certify` with a name: accepted. With the drive unplugged: refused, naming the files.

**Motion and analysis.**

16. With the rig at rest: `motion.motion_table` gives roll and pitch near the measured tilt and heave near zero; note the heave it reports at rest (its noise floor).
17. Tilt the case by a measured angle and hold: the roll or pitch mean follows; note the error.
18. `analysis.transmissibility` between two accelerometers on the same stiff part: gain near 1 and coherence near 1 up to the first resonance. Note the frequency above which coherence falls.
19. A reference pass of the load at rest gives the error rate at rest for `failure_rate_by_level`; note it with its interval.

**Series and report.**

20. A series of three two-minute steps with one changed setting: three sessions, each with its parent and its change in the log, each with its own run on the loggers.
21. `report.session_report` on a two-hour session: note the time it takes and the file's size, and open it on a computer without this software.
22. `compose.video` for 30 s around a tap: the trace shows the tap in the frame in which the hand is seen to strike, to within the cameras' delay. Note the delay.

Prepared with assistance from AI.
