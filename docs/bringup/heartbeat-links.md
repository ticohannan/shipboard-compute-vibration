# Heartbeats and link status: test plan

Goal: show that the three background heartbeats, the time check built on them and the link-status board of `docs/design/orchestration.md`, section 7.5 and 10.4, report the true state of each link, notice a fault within the stated time, recover by themselves, and leave a usable record in the logs.

| Link on the board | What it shows |
| --- | --- |
| `rs485: pi heard by laptop` | The laptop's RS485 adapter, as a listening station, hears the Pi's time marks |
| `rs485: laptop heard by pi` | The Pi gets answers to the heartbeat it sends to the laptop's adapter (read from the Pi over the LAN) |
| `LAN: test PC agent` | The test PC agent answers its heartbeat call |
| `bus roles` | Which of laptop and Pi is RS485 master, and signs of two masters or none (`docs/bringup/bus-roles.md`) |
| `time: <node>` | A logger is receiving time marks, and the UTC it holds against the laptop's clock |
| `time: bus master against this computer` | The Pi's clock, as its heartbeat report carries it, against the laptop's |
| `time: test PC agent against bus master` | The test PC's clock against the Pi's, both as their heartbeats carry them |

State of the software: written and tested without hardware (stage 1 below). Nothing in it has run on an RS485 adapter, on the Pi, or under Windows. Periods, limits and times in this plan are *assumed* settings or *calculated* from them; none is *measured*. Results from the real rig do not go in this repository (see the README): record them with the trial.

Stages 1 and 2 need no rig. Stage 3 needs two USB serial adapters. Stages 4 to 6 need the bench.

## 1. Without hardware, on any computer

1. `python -m pytest host/tests/test_heartbeat.py -q`: 12 tests pass. On Windows the pseudo-terminal test is skipped (11 pass, 1 skipped).
2. Open `host/laptop/orchestration.ipynb` with `SIMULATE = True` and run sections 1 to 4. Section 4.1 shows the rows `bus roles`, the two `rs485` rows and one `time:` row per node, marked *(simulated)*; all turn `OK` within about 6 s (the `time:` rows at their second poll).
3. Run section 10 up to the heartbeat cell: a third row `LAN: test PC agent` appears with the run name and "no burst running". Two `time:` rows appear with it, both `OK` and near 0 ms (one computer, one clock). Start the burst (section 10.2) and the agent's row changes to "burst running" with counts.
4. Run section 11.4: the go / no-go table has one `status:` line per row of the board, all passing.
5. Run section 12: the board is shown again, and the last cell lists every change of link state from the session log.
6. Look in the session folder: `heartbeat_rs485_listener.jsonl`, `heartbeat_rs485_master_view.jsonl` and `heartbeat_testpc.jsonl` exist and grow.

## 2. Orchestration laptop alone (Windows 10 or 11, WinPython 3.12)

The points that the tests on Linux cannot show.

1. Repeat stage 1 on the laptop.
2. **Board keeps updating while a cell runs.** With the board of section 4.1 on screen, run `time.sleep(20)` in a new cell. The "updated" time under the table must keep advancing. If it stands still until the cell ends, the notebook version does not pass widget updates from a background thread: note the Jupyter and ipywidgets versions from section 1; `board.table()` in a cell still gives the current state.
3. **Agent heartbeat on Windows.** In a WinPython prompt, from `host`: `python testpc\rig_testpc_agent.py --root %TEMP%\rig_runs --host 127.0.0.1`. In a second prompt: `python -m rigkit.heartbeat testpc http://127.0.0.1:5486`. Expected: one line per second starting `ok`, with "system up ... h" (this value comes from a Windows call that has not yet run on Windows; check it against Task Manager's up time).
4. Stop the agent with Ctrl-C. Expected: `lost` after two failed polls, within about 6 s (*calculated*: two polls 2 s apart, each waiting up to 2 s). Start it again: `ok`, and "restarted 1x" in the line.
5. `%TEMP%\rig_runs\unnamed\heartbeat.jsonl` has one line every 5 s.

## 3. Two USB serial adapters, no Pi

This runs the listening station and the bus master's heartbeat over real serial ports. Use two USB-to-RS485 adapters joined A to A and B to B, or two USB-to-UART adapters joined TX to RX, RX to TX and GND to GND. Both can be on one computer.

1. Prompt 1, from `host`: `python -m rigkit.heartbeat master COM6 --peer 16` (stands in for the Pi service: time marks every second, heartbeat every 2 s).
2. Prompt 2: `python -m rigkit.heartbeat listen COM5 --log listen.jsonl`.
3. Expected in prompt 2: `ok`, "time marks N (0 missed)" with N rising by one a second, "requests answered" rising by one every 2 s, "damaged frames 0", "stations heard 1". Expected in prompt 1: address 16 with `"answering": true`, `replies` equal to `polls`, and `rtt_ms`.
4. Note `rtt_ms` and "arriving ... ms after their time". With an adapter that holds received bytes for 16 ms (see `docs/design/fault-checks.md`, USB serial adapter) both are near that value, and near 1 to 2 ms after the latency timer is lowered.
5. Pull one data wire. Expected: prompt 2 shows `stale` after 3.5 s and `silent` after 10 s; prompt 1 shows `"answering": false` after three unanswered heartbeats, about 6 s. Put the wire back: both recover within one period.
6. Pull the listening adapter's USB plug. Expected: `port error` with the driver's message. Plug it in again: back to `ok` within a few seconds, provided Windows gives it the same COM number. If the number changes, note it: the listener keeps trying the old one.
7. `listen.jsonl` has a line for every change (`"event": "ok -> stale"` and so on) and one every 5 s between.

## 4. Bench: Pi as bus master, laptop through the Pi's door

Setup: Pi service running (`host/pi/README.md`) with `heartbeat_addresses` containing the laptop's address; laptop on the LAN and on the RS485 cable; in the notebook `SIMULATE = False` and `BUS_URL = "socket://<pi address>:5485"`.

Do not open the laptop's RS485 port as bus master (`BUS_URL = None`) while the Pi service is running: two masters on one line collide.

1. Run sections 1 to 4. Expected in section 4.1: both `rs485` rows `OK`, without *(simulated)*. "stations heard" lists the Pi and, once the notebook has talked to them, both Teensys.
2. `rig.selftest("pi", "bus_peers")`: address 16 with `"hb": true, "answering": true`.
3. Run the link tests of section 5 and a 30 s capture (section 7). Expected: the rows stay `OK`; during the capture the row `laptop heard by pi` shows a growing "last heard" and catches up afterwards (its poll waits for the bus). Heartbeats answered stay equal to heartbeats sent, apart from those that fell into the capture.

Fault injection, one at a time, with the board on screen:

| Action | Expected on the board | Expected in the logs |
| --- | --- | --- |
| Pull the RS485 wires at the laptop's adapter | `pi heard by laptop`: `STALE` after 3.5 s, `SILENT` after 10 s. `laptop heard by pi`: `LOST` after about 6 to 10 s, detail "no answer from address 16 on the serial line". Test PC row unchanged | Pi `status.jsonl`: `heartbeat lost`. Session log: `link state` entries for both rows |
| Reconnect | Both `OK` within a few seconds | `heartbeat answering`; `link state` back to `ok` |
| Unplug the adapter's USB plug, plug it in again | `pi heard by laptop`: `PORT ERROR`, then `OK` | Listener log: `-> port error`, `-> ok` |
| Stop the Pi service (`sudo systemctl stop rig-pi`) | `pi heard by laptop`: `STALE`, `SILENT`. `laptop heard by pi`: `LOST` with a connection error | As above |
| Start it again | Both `OK`. Cells that use the bus need section 4 run again (new connection to the door) | |
| Unplug the LAN cable at the laptop | `pi heard by laptop` stays `OK`: the serial line is up. `laptop heard by pi` and the test PC row: `LOST` | `link state` entries; the Pi's `status.jsonl` shows no heartbeat loss |
| Reconnect the LAN | Test PC row `OK` by itself; the Pi row after section 4 is run again if the connection to the door was dropped | |

The LAN row is the case this feature is for: with the serial heartbeat still `OK`, the fault is on the LAN side and the loggers are still being timed by the Pi.

## 5. Test PC

Setup: agent started as in `host/testpc/README.md`; notebook section 10 run.

1. The row `LAN: test PC agent` is `OK`. "its clock ... ms against this one" should agree with the NTP offsets of section 6 to within the round trip.
2. Start a burst: the row shows "burst running" and counts that rise.
3. Stop the agent (Ctrl-C). Expected: `LOST` within about 6 s. Start it: `OK`, "restarted 1x". The run must be set again (`session` call in section 10) because a new agent has no run.
4. **Time check.** Both `time:` rows are `OK`; note their values and uncertainties as the starting point. On the test PC, in an administrator prompt, stop the time service (`net stop w32time`) and set the clock one second off (`powershell Set-Date (Get-Date).AddSeconds(1)`). Expected: `time: test PC agent against bus master` shows `TIME OFF` with about +1000 ms within one poll, and a `link state` entry in the session log; the agent's own row stays `OK`. Start the service again (`net start w32time`, `w32tm /resync`): back to `OK`. How long Windows takes to pull the clock back is worth noting.
5. Restart the test PC. Expected: `LOST`; after the agent is started again, `OK` with "system up 0.0 h". In the run's folder on the test PC, the last line of `heartbeat.jsonl` before the gap gives the time until which the PC was alive, to within 5 s.
6. Pull the LAN cable at the test PC for a minute. Expected: `LOST`, then `OK` with no restart counted; in the agent's `heartbeat.jsonl`, `since_request_s` rises to about 60 during the gap and the lines continue.

## 6. During a run

1. Before arming, the go / no-go table (section 11.4) shows a `status:` line for every row of the board, all passing.
2. Run for two hours with the board on screen (section 12).
3. Afterwards, from the logs:

| Quantity | Where | Pass (*assumed* limits, to be set from the first runs) |
| --- | --- | --- |
| Time marks missed | Last line of `heartbeat_rs485_listener.jsonl`: `marks_missed` against `marks` | 0 |
| Damaged frames at the laptop | Same line: `frame_errors` | 0; any other value points at termination, bias or baud rate |
| Heartbeats unanswered | `rig.selftest("pi", "bus_peers")`: `polls` minus `replies` | 0 outside captures and file downloads |
| Changes of link state | Session log, `link state` entries | None during the run |
| Clock differences | `link state` entries for the `time:` rows; `clock_offset_ms` in `heartbeat_testpc.jsonl` and `heartbeat_rs485_master_view.jsonl` | No `time off`; both offsets stay within their uncertainty of the starting values |
| Arrival of time marks | `mark_lag_ms` in `heartbeat_rs485_listener.jsonl` | Stays at its starting value; a slow change is the laptop clock moving against the Pi's |
| Test PC polls failed | `heartbeat_testpc.jsonl`: lines with `"ok": false` | 0 |
| Agent's own file | `heartbeat.jsonl` from the test PC | No gap longer than 10 s |

## 7. Best practices

From general practice with shared serial lines, USB adapters and Windows computers, and from how this software works; *assumed* until the bench confirms each one. Faults behind several of them are in `docs/design/fault-checks.md`.

**One master.**
- Exactly one station starts exchanges. Before starting the Pi service, close the notebook's bench connection (`BUS_URL = None`) or restart the kernel; before going back to the bench connection, stop the Pi service.
- Changing the laptop from master to listening station changes nothing on the cable: same adapter, same address, same termination.
- A listening station never needs the bus for itself. If the board must be trusted, do not run other programs on its COM port (serial monitors hold the port and show as `port error`).

**The laptop's adapter.**
- Set the adapter's latency timer to 1 or 2 ms. With a default of 16 ms a heartbeat answer still arrives inside the Pi's wait of 0.15 s, but round trips and the arrival time of time marks are then dominated by the adapter and say little about the line.
- Fix the COM number in Device Manager and always use the same USB socket, so the port keeps its name after it is plugged in again.
- Tie the USB cable down at both ends. On a moving platform a loose plug is the likely fault, and the board shows it as `port error`.
- Turn off USB selective suspend and sleep on the laptop for the length of a run; keep it on mains power.

**Settings.**
- Keep the heartbeat period at a second or more. It is there to find a dead link within seconds, not to measure the line; the echo test of notebook section 5 does that.
- Count a station as lost only after two or three misses in a row. Single misses happen during captures and downloads and are in the tallies anyway.
- List in the Pi's `heartbeat_addresses` only stations that are on the line, because every absent one costs bus time.
- Change a period or limit in one place per run and note it in the session log; the logs do not record the settings.

**Before a run.**
- All rows `OK` and the go / no-go table passing, with the board left running for a minute first so that the tallies mean something.
- Note the starting values: round trips, the two clock differences with their uncertainties, and the arrival time of time marks. Later values are judged against these, not against zero.
- Pull the laptop's RS485 plug once and put it back. A check that has been seen to fail and recover is one that can be believed for the rest of the day.

**During a run.**
- Keep the board on screen (notebook section 12). Do not act on one missed heartbeat; act on a change of state.
- Read the rows together:

| Serial rows | LAN rows | Likely place of the fault |
| --- | --- | --- |
| `OK` | Lost | LAN: cable, switch, firewall. The loggers are still timed by the Pi; the run can go on |
| Lost | `OK` | RS485 at the laptop: adapter, plug, cable end. The Pi can still reach the loggers if its `bus_peers` report shows them answering |
| `pi heard by laptop` `OK`, `laptop heard by pi` lost | `OK` | The laptop hears but is not heard: its adapter's transmit side, or direction switching |
| All lost | Lost | The Pi or its service, or power |
| `OK` | Test PC row lost only | The test PC or its agent: look at the PC before anything else, it may be the event under study |
| `OK` | `time:` row `TIME OFF` | That computer's time service has left the Pi; its timestamps from then on need the logged offset |

- Note in the operations log (notebook section 12.1) what was done about any change of state, with the time.

**After a run.**
- Fetch the agent's `heartbeat.jsonl` with the run's other files and copy the Pi's `status.jsonl`; together with the laptop's three `heartbeat_*.jsonl` files and the session log they give every link from both ends.
- After a crash of the test PC, read the last line of its `heartbeat.jsonl` first: it bounds the time of the crash before any Windows event does.
- Keep the heartbeat files with the session folder. They are small: a few MB for a two-hour run (*calculated* from 2 s polls of about 500 bytes on two links and a 5 s line on the third).

**Time.**
- The heartbeat time check is a watchman, not a measurement. Use it to know that nothing has left its time source during the run, and the chrony, `w32tm` and NTP figures of notebook section 6 to know how good the time is.
- Its limit should sit well above the uncertainty shown in the row and well below the time alignment the analysis needs.
- A clock difference that steps at the same moment as a LAN fault is the measurement failing, not the clock.

## 8. Limits of this version

- The Pi does not itself poll the test PC; that link is watched from the laptop only.
- The Teensy nodes get no dedicated heartbeat: their state comes from the Pi's status poll every 10 s, which the `bus_peers` report includes.
- A heartbeat to a station that is absent costs 0.15 s of bus time every 2 s (*calculated* 7.5 %): remove the laptop's address from the Pi's `heartbeat_addresses` when its adapter is not on the line.
- The time checks are limited by the round trip of each poll: about a millisecond on the LAN (*assumed*), about 10 ms for a logger reached over the serial line (*calculated*, orchestration.md section 8). They show that timing is alive and not grossly off, not how good it is.
- The board shows link state, not sensor data.

Prepared with assistance from AI.
