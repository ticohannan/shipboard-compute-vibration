# GPS PPS on the loggers: recording every edge

Goal: show that each Teensy logger stamps the GPS's pulse per second (PPS) on its own clock, that the edges arrive in the run file, and that the clock built from them places the samples better than the time marks alone. Along the way this measures what the design could only assume: how late the RS485 time marks are, and how much they scatter.

Nothing here has run on hardware. The software side is tested with a pretend GPS on the firmware's node code and on the Python node, and with a made-up session whose clock errors are known (`host/tests/test_pps.py`, `host/tests/test_firmware.py`).

Sources for the numbers below:

- **[AF]**: Adafruit Ultimate GPS guide, as cited in [gps-teensy41.md](gps-teensy41.md) (retrieved 2026-12-18)
- **[PJRC]**: `docs/hardware/teensy41.md` (PJRC Teensy 4.1 page, retrieved 2026-12-18)

Numbers not from these are marked *assumed*, *calculated* or *simulated*. Results do not go in this file.

## 1. What it does

A logger's clock is not set, stepped or steered, with or without PPS. Until now a logger learned the time from time marks on the bus alone: each mark gives a pair (node clock, UTC), and one straight line through the pairs converts node time to UTC. A mark is late by the sender's delay (*assumed* 0.1 to 1 ms) and by up to 200 µs of stamping on the Teensy (*calculated* from its 200 µs receive timer), and a straight line cannot follow an oscillator that drifts with temperature.

A PPS edge falls on a whole UTC second and reaches every board at once, but it carries no number. So the two are combined when a recording is read:

1. The logger stamps every rising edge with its microsecond clock in an interrupt and writes it into the run file (block type 5). Nothing else happens on the logger.
2. The reader gives each edge its second from the nearest time mark. For that the marks only have to be right within half a second.
3. The clock is the line from each edge to the next. Between two edges one second apart the oscillator cannot stray far, so the clock follows it.
4. Every time mark is then compared with that clock. The median difference is the marks' offset, its standard deviation their jitter.

A recording without edges is read as before, and the report says which of the two a logger's clock rests on.

## 2. Wiring

| From | To | Notes |
| --- | --- | --- |
| GPS PPS | Bus master's PPS input (example: Pi GPIO 18) | 3.3 V pulse, high for 50 to 100 ms once a second [AF]; starts only after a 3D fix [AF] |
| GPS PPS | PPS input pin of each logger (example: pin 3 on both, as in [gps-teensy41.md](gps-teensy41.md)) | Any free digital pin; every pin of a Teensy 4.1 can raise an interrupt [PJRC]. The firmware switches on the pin's pull-down, so an unconnected wire reads low |
| GPS GND | The ground all those boards share | The edge is measured against it: see [power-grounding-rs485.md](power-grounding-rs485.md), section 5 |

For a logger at the far end of the bus cable: a spare pair of that cable, one wire for the pulse and one grounded, with about 100 Ω in series at the GPS end (*assumed*, against ringing on the long wire). The cable's delay is about 5 ns per metre (*calculated* for a signal at two thirds of the speed of light), far below the 1 µs the logger's clock resolves.

Whether one PPS output drives three inputs and a long wire cleanly is not documented in [AF]: check 2 below looks at the edge.

A 3.3 V pulse must not reach a pin of a board that is switched off through a wire that also carries its supply's return; power the boards from the plan of the power guide.

## 3. Configuration

A device of part `pps_input` on each logger that gets the wire:

```
"pps_a": {"part": "pps_input", "node": "teensy_a", "pins": {"in": "3"}, "source": "gps"}
```

`source` is optional and names the GPS device whose pulse it is. `config.validate` refuses two PPS inputs on one node, a source that is not a device with a PPS output, a pin that something else uses, and, where the configuration has a `power` section, a logger that shares no ground with the node the GPS is on.

Push the configuration to the node (notebook section 11.3). The input is set up when the configuration is stored and again at every start.

## 4. What to look at

| Where | What |
| --- | --- |
| STATUS | `pps_pin`, `pps_edges` (counted since the input was set up), `pps_age_ms` (since the last edge; `null` before the first), `pps_rejected` (edges that came sooner than 150 ms after the one before; *assumed* guard, longer than the pulse [AF], so that ringing on its falling edge is left out) |
| TIME_REPORT | `pps`: the node clock at the latest edges (up to four), beside the latest time marks |
| Link-status board, row `pps: <node>` | Edges counted and the age of the last one; the time marks' offset from the PPS seconds, from the latest marks and edges. `lost` with the reason when no edge came for 2.5 s (*assumed*), `noisy` when edges were rejected since the last poll, `marks off` beyond 2 ms (*assumed*: twice the largest send delay assumed) |
| `pps_<node>.jsonl` in the session folder | The same every 5 s (*assumed* period) |
| Run file | One block of type 5 per edge during a run: its node time is the edge; the payload holds the edge's number and the microseconds since the edge before |
| `Run.clock_fit()`, `Dataset.clocks`, the quality check and the session report | `source` (`pps` or `marks`), edges used and rejected, seconds without an edge, the edges' scatter, how far the clock strayed from a straight line (`wander_rms_us`), and the time marks' offset and jitter against the edges (`mark_offset_us`, `mark_jitter_us`) |

In the notebook, `rig.status_all()` lists the STATUS fields of every node.

How the reader treats edges (`timesync.fit_clock_pps`): an edge more than 200 µs (*assumed*) off the trend of its neighbours is left out, as is the worse of two edges that claim the same second; with fewer than three usable edges the time marks alone are used. Seconds without an edge are bridged by a straight line between the edges on either side. Before the first and after the last edge the clock continues at the rate the time marks give.

In the made-up session (*simulated*: marks 350 µs late plus up to 200 µs of stamping, a clock that wanders 150 µs off a constant rate over 90 s, 1 µs of capture jitter) the clock from the edges is right within 3 µs rms, where the line through the marks is off by 450 µs on average and by more than 500 µs at the wander's peaks; the marks' offset comes out at −450 µs within 30 µs and their jitter at 58 µs within 8 µs. These figures say that the arithmetic is right, not what the hardware will do.

## 5. Bench checks

Record each result in the project's private records, with the date, who measured and the commit used.

1. **Edges arrive.** One logger, the GPS with a fix, the laptop as bus master. The row `pps: <node>` turns `ok`; `pps_edges` rises by one a second and `pps_age_ms` stays under 1000. Without a fix there is no pulse [AF]: the row says so.
2. **The edge at the pin.** With an oscilloscope at each logger's pin, the far one through the full cable: one clean rise to 3.3 V, no second crossing of the threshold on the rising or the falling edge. Then ten minutes with everything connected: `pps_rejected` stays 0. If it does not, change the series resistor or the routing before trusting anything below.
3. **Capture jitter under load.** A ten-minute run with every sensor at its full rate and the card writing, and one with the sensors unplugged from the configuration. The edges' scatter (`residual_rms_us`) should be a few microseconds in both (*assumed*; the PPS interrupt has priority over the sampling and bus timers, and what remains is the time interrupts are held off). A clear difference between the two runs means something in the sampling path holds interrupts off for that long.
4. **The time marks measured.** The same run gives `mark_offset_us` and `mark_jitter_us` per logger. With the laptop as master they describe the laptop: its clock against GPS time plus its send delay. Repeat with the Pi as master and chrony locked to the PPS: expect −0.1 to −1.2 ms (*calculated* from the *assumed* send delay of 0.1 to 1 ms and the stamping delay of up to 0.2 ms) and a jitter of 60 µs or more (*calculated*: a 200 µs step spread evenly is 58 µs). This is the figure section 8 of the design document asks for.
5. **Two loggers on one edge.** Both loggers on the bus, both with the PPS wire. In a ten-minute run each has an edge for every second and none rejected. Knock on the structure: `synccheck.tap_alignment` between the two loggers should come out within one sample of the slowest sensor, and the sync LEDs' `between_loggers` likewise. Compare both with a run read with the edges ignored (`Run.clock_fit(use_pps=False)`).
6. **A long run.** One hour, the case warming up. `wander_max_us` is how far one straight line would have been off; note it with the temperature change. `seconds_missing` stays 0.
7. **The pulse stops.** Cover the antenna or pull the PPS wire at one logger for a minute during a run. The row goes `lost` and comes back; the run carries on; the quality check reports the seconds without an edge for that logger alone, and its sample times across the hole stay continuous.
8. **A restart during a run.** Cut a logger's power for some seconds (the power-loss check of the first-runs plan). The stretch after the restart numbers its edges from 1 and gets its own clock from its own edges.
9. **A master whose clock is far off.** With the laptop as master, set its clock 2 s wrong. The loggers then give every edge the wrong second, consistently: the `time:` rows show `time off`, and `mark_offset_us` stays small because marks and edges agree on the wrong second. PPS does not protect against this; the `time:` rows and the Pi's `chrony` self-test do.

## 6. What PPS on the loggers does not cover

- The Pi's own sensors, the cameras and the test PC are timed by their computers' clocks. The loggers' `mark_offset_us` with the Pi as master is the measure of how far the Pi's time stamps are from the loggers' PPS-based ones; the quality check warns beyond 2 ms (*assumed*).
- A logger without the wire, or a run in which fewer than three edges arrived, is read from the time marks as before. The quality check says so when the configuration has a PPS input for that logger.
- Whole seconds come from the time marks (check 9).

Prepared with assistance from AI.
