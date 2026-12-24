# Starting the rig on board: checklist

For the day the whole chain is set up on a vessel: power, grounds, bus, time, sensors, cameras, the computer under test, a short trial run, then the first real run. Each step says what to do and what to see; stop at the first step that fails. The stages on the bench, which come before this, are in [orchestration-first-runs.md](orchestration-first-runs.md). Section numbers refer to the notebook `host/laptop/orchestration.ipynb`.

Nothing here has been run on hardware. Times are *assumed*: about two hours for sections A to H with two people.

Bring a printed copy and tick each line. Write the time beside each section; the notes go into the trial's records.

## A. Before leaving for the vessel

1. The configuration for the trial validates (section 2) and `power.report_text` shows no problems and no ground loops ([power-grounding-rs485.md](power-grounding-rs485.md)).
2. All of [orchestration-first-runs.md](orchestration-first-runs.md) section 6 has passed on the bench with the same hardware and cables.
3. Firmware on both loggers, the Pi service and the test PC agent are from the same commit as the laptop's copy of the repository; note the commit.
4. Cards in the loggers and the Pi are empty or offloaded and certified (section 13); the laptop's disk and the external drive have room for the planned runs (section 5).
5. The Pi's packages and time setup are done while it still has internet (`host/pi/README.md`).
6. Packed: spare cards, spare fuses, spare bus cable and network cables, RS485 modules, a meter, a USB power meter, tape and cable ties, insulating mounts, the printed [wiring-faults-and-symptoms.md](wiring-faults-and-symptoms.md), the printed page `rig.html` for the trial's configuration (section 3.6: bus, power, grounds, pin maps, wiring list), this checklist.
7. Windows updates on the test PC and the laptop are done and paused; sleep and hibernation are off on both.

## B. Placing and fastening

1. Fasten the test PC, the loggers' boxes, the Pi, the switch and the power strip so that nothing can slide or tip. Nothing hangs from its cable.
2. Measure and write down where the test PC and each sensor away from it sit, and which way the case faces (section 2, frames; the trial's mounting record).
3. GPS antenna where it sees the sky; its cable tied down.
4. Every connector has strain relief; every cable is labelled at both ends.

## C. Power, before anything is switched on

1. Ask the crew which outlet to use, its rating and what else is on that circuit. Note the answer.
2. One power strip for the whole rig. The test PC behind its UPS, the instruments behind theirs.
3. With a meter, power off: no continuity between a logger's ground and the test PC's chassis, with every sensor and camera mounted. No continuity between the distant logger's ground and the vessel's structure.
4. No USB cable between a computer and a logger. No monitor on the Pi.
5. Fuses fitted in every branch.

## D. Switching on, in this order

1. Instrument UPS, then the 5 V supply: measure 5 V at each logger's supply terminals, the distant one included (at least 4.7 V, *assumed* limit).
2. Loggers: their status LEDs show the firmware running.
3. Pi, switch, laptop. Test PC last, on its own UPS.
4. Pull the instrument UPS's plug for ten seconds: nothing restarts. Put it back.

## E. Links

1. RS485, all stations powered and silent: A minus B at the terminal strip reads as it did on the bench (above +0.3 V, *assumed*).
2. Section 4: connect. Section 4.1: the serial heartbeat runs in both directions between the Pi and the laptop.
3. Section 5: every station answers a ping; the link-status board has no lost row; frame error counters stay at zero for five minutes.
4. Bus roles as planned for the run, shown the same on the notebook and on the Pi's page ([bus-roles.md](bus-roles.md)).
5. The test PC's heartbeat arrives ([heartbeat-links.md](heartbeat-links.md), stage 5).
6. If the internet is used: the laptop reaches it over its second interface only; the Pi and the test PC do not (`ping` to an outside address fails on both). The test PC's wireless adapter is off.

## F. Time

1. Section 6: the Pi's `gps` self-test shows a fix, `pps` counts pulses, `chrony` shows the PPS source selected. Allow several minutes after power-on.
2. The laptop's and the test PC's clocks are within the limits of section 6 of the Pi's.
3. Each logger's `time:` row on the board is present and not `time off`.
4. Each logger's `pps:` row counts edges, and the time marks' offset it shows is within the range found on the bench ([pps-on-the-loggers.md](pps-on-the-loggers.md)).

## G. Sensors, cameras, test PC

1. Section 7: every sensor passes its check. Tap the case once: every vibration sensor in it shows the tap.
2. Compare each sensor's noise floor at rest (engines and generators as they are; note which run) with its bench value. A sensor much noisier than on the bench, or showing strong lines at the supply frequency, goes back to section C.
3. Temperatures read plausible values; the current sensor reads the test PC's idle draw.
4. Section 9: both cameras see every tag with the case closed and the lights on; sync LEDs are in view.
5. Section 10: the test PC agent answers, the diagnostics read, and a one-minute load runs without errors.

## H. Trial run

1. Section 11: the go / no-go table passes. Note every row that was overridden and why.
2. A ten-minute run with the load, the live page open. During it: one typed note, one tap on the case, one light switched if lights are used.
3. Stop. Offload (section 13), quality check and report: no flagged blocks, the tap and the note at the right times, both loggers' clocks fitted, flashes found by the cameras.
4. Certify the copies on two disks before anything is erased.

## I. First real run

1. Name the person watching the power for this run and write it in the conditions. Write the conditions: sea state, heading relative to the waves, speed, engines and generators running, who is on watch at the rig.
2. Start (section 12). Check the live page after one minute, five minutes, then every fifteen: link rows, storage left, alarms.
3. Type a note for every change on board that could matter: course or speed changes, machinery started or stopped, anchoring, someone working near the rig.
4. Whoever watches the power presses the page's power buttons, or types a note with the word power, UPS, generator or breaker, for every dip, flicker, transfer to battery and generator change, as it happens. Agree before the run who that is and where they can see the UPS and the vessel's panel.

## J. If something is wrong

Symptom by symptom, with the reasons, and the rules for changing wiring on board: [wiring-faults-and-symptoms.md](wiring-faults-and-symptoms.md). Bring it printed. The first checks:

| What is seen | First thing to check |
| --- | --- |
| A logger does not answer | Its supply voltage; the bus terminals; then [bus-roles.md](bus-roles.md) section 4 |
| Frame errors on the bus | Reference wire; termination as on the bench; a second master ([bus-roles.md](bus-roles.md)) |
| `time off` on a logger | The Pi's `chrony` and `pps` self-tests; who is master |
| A `pps:` row lost or `noisy` | The GPS's fix; the PPS wire and its ground at that logger; the run goes on from the time marks |
| No GPS fix | Antenna's view of the sky; its connector |
| New noise on a sensor | A USB cable or monitor left plugged in; a mount touching metal; section C.3 again |
| The test PC restarts or freezes | Note the time; its UPS; do not restart the loggers. Section 12.2 covers carrying on |
| Errors that follow the test PC's load, not the motion | Sensor leads near its power cables (faults guide 2.10) |
| A logger restarts (`restarts` counts up) | Voltage at its supply terminals while it records (faults guide 2.6) |
| Stray bytes and frame errors at an even rate | Bus idle voltage against termination (faults guide 2.4) |
| Power cut | The loggers resume by themselves; check the session after power returns (section 12.2) |

## K. Shutting down

1. Stop the run; offload, check and certify.
2. Shut down the test PC, the Pi (from its page or a terminal) and the laptop before switching off the supplies.
3. Note what was left on board and how it was left.

Prepared with assistance from AI.
