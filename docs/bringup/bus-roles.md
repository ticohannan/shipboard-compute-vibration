# RS485 master and slave: switching, troubleshooting, test plan

Exactly one station may start exchanges on the RS485 line. In this rig two computers can take that role: the Raspberry Pi (for runs, because it holds GPS time) and the orchestration laptop (for bench work). This document gives the steps to switch, the places where the current state is shown, what to do when something is wrong, and how to test all of it. Design: `docs/design/orchestration.md`, section 7.6; timing: section 8.

State of the software: written and tested without hardware. Nothing here has run on an RS485 adapter, on the Pi, or under Windows. Times and limits are *assumed* settings unless marked otherwise. Results from the real rig do not go in this repository.

## 1. The two states

| | Pi is master | Laptop is master |
| --- | --- | --- |
| Use for | Runs, and anything that needs GPS time | Bench work without the Pi, or with the Pi as one more station |
| Time marks come from | The Pi, every second | The laptop's clock, every second |
| Laptop reaches the loggers | Through the Pi's door (LAN, TCP 5485) | Directly through its RS485 adapter |
| Laptop's adapter | Listening station: answers the Pi's heartbeat | Carries the requests |
| Pi service role | `master` | `slave`: answers at its address, sends nothing of its own |
| Notebook, `bus roles` row | `laptop SLAVE, pi MASTER` | `laptop MASTER, pi SLAVE` |

The other two combinations are faults: both master (frames collide), both slave (nobody sends time marks, so recordings are not timed).

## 2. Where the state is shown

| Where | How to open it | Shows |
| --- | --- | --- |
| Notebook, section 4.1 | Run sections 1 to 4 | Row `bus roles`: `OK`, `CONFLICT`, `NO MASTER`, `UNKNOWN` (Pi does not answer on the LAN) or `SWITCHING`, with both roles in words |
| Notebook, section 4.2 | Same | Role line, one button per role, *Diagnose*, the steps of the latest switch with their results |
| Pi page | Browser on the laptop: `http://<pi address>:5480` | Role in large letters (green, or red on a conflict), who set it, stations the Pi asks, findings in words, steps to switch, a PIN field and two buttons. The upper part refreshes every 2 s |
| Pi terminal | `ssh <user>@<pi address>`, then `cd <repository>/host/pi` and `python3 rig_pi.py watch` | The same as text, redrawn every second |
| Logs | Pi: `/var/lib/rig/status.jsonl`. Laptop: `log.jsonl` in the session folder | Every role change, every step of a switch, a second master heard |

The page, several SSH sessions and the notebook can all be open at once; they show the same state within 2 s.

### 2.1 The PIN

Looking needs nothing. Changing the Pi's role needs its PIN.

1. Get it once, on the Pi: `ssh <user>@<pi address>`, `cd <repository>/host/pi`, `python3 rig_pi.py pin`. If it says the file cannot be read, run it as the user the service runs as, or with `sudo`.
2. Use it: in the page's PIN field before pressing a button; in the notebook, in the PIN box beside the role buttons of section 4.2, or as `PI_TOKEN` in the cell of section 4.1. Commands typed in a terminal on the Pi need nothing: they read the PIN file themselves.
3. Change it when it has been shared too widely: `python3 rig_pi.py pin new`. The new one holds at once; update `PI_TOKEN`.

Five wrong PINs in a row lock role changes for 30 s. The PIN is sent unencrypted; it is there to stop accidental and uninvited role changes on the closed LAN. Keep it out of the repository and out of screenshots: put it in the private trial notes.

## 3. Switching

### 3.1 The usual way: one button in the notebook

1. Open the notebook and run sections 1 to 4. The laptop and the Pi must both be on the LAN.
2. In section 4.2 type the Pi's PIN in the box (once per notebook start; not needed when `PI_TOKEN` is set), then press **Pi is master (runs)** or **Laptop is master (bench)**.
3. Read the table that appears. Every step must show `ok = True`. The switch takes about 2 s to the laptop and up to 10 s to the Pi (it waits for the heartbeat in both directions).
4. Check section 4.1: `bus roles` is `OK` and names the roles wanted; the `time:` rows are `OK` again within 10 s.

Nothing else needs to be run again. If a step fails, the previous roles are put back and the last row says why; press **Diagnose**. Pressing the button for the role the laptop already has is harmless: it tells the Pi to take the matching role, which is also how a conflict is settled.

### 3.2 By hand: make the Pi the master

Order: the laptop stops first, the Pi starts second.

1. **Laptop.** Stop whatever uses its RS485 port as master: in the notebook, restart the kernel (Kernel > Restart), or close the program. Check in Device Manager or with `python -m serial.tools.list_ports` that the port is free.
2. **Pi.** Open its page or `python3 rig_pi.py status`. If it reads SLAVE, check the line "masters heard": it must be `none`, or the latest entry must be more than 10 s old.
3. **Pi.** On the page type the PIN and press *Switch this station to MASTER*, or run `python3 rig_pi.py role master`. From the terminal this is refused while another master is still heard.
4. **Pi.** Check: role MASTER, `Conflict: none`, the Teensy addresses answering (they are asked every 10 s).
5. **Laptop.** In the notebook set `BUS_URL = "socket://<pi address>:5485"` and run sections 1 to 4. Check in section 4.1 that both `rs485` rows are `OK`.

### 3.3 By hand: make the laptop the master

Order: the Pi stops first, the laptop starts second.

1. **Pi.** On the page type the PIN and press *Switch this station to SLAVE*, or run `python3 rig_pi.py role slave`. Check that the role reads SLAVE. Time marks stop at once.
2. **Laptop.** In the notebook set `BUS_URL = None`, restart the kernel and run sections 1 to 4. The laptop opens its adapter as master and starts sending time marks.
3. **Laptop.** Check section 4.1: `bus roles` reads `laptop MASTER, pi SLAVE`; every `time:` row is `OK`.
4. **Pi.** Its page now shows "masters heard: address 16" with a recent time, and no conflict.

### 3.4 Without the Pi (switched off or not on the LAN)

In the notebook tick **force** and press **Laptop is master (bench)**. The step that tells the Pi is skipped. The laptop still listens for 1.5 s first and refuses to start if any station is sending requests. The row `bus roles` then reads `pi UNKNOWN`; that is expected.

When the Pi is switched on later it starts in its last role. If that was master, there are two masters until one gives way: before powering the Pi, make it slave, or make the laptop the listening station.

### 3.5 After a power cut or restart

The Pi keeps its role in `/var/lib/rig/bus_role.json` and starts in it. The notebook starts in the role that `BUS_URL` says. After any restart, look at `bus roles` before doing anything else.

## 4. Troubleshooting

Start with **Diagnose** in notebook section 4.2 and the "what to do" lines on the Pi's page: they name the case from what both sides see. The table below is the same knowledge for when one of the two is not reachable.

| What is seen | Likely cause | Check | Fix |
| --- | --- | --- | --- |
| `bus roles`: `CONFLICT`, "both laptop and pi are set to master" | The Pi service was started, or switched to master, while the laptop was still master; or the other way round | Pi page: "requests from address 16 heard". Notebook Diagnose: "laptop hears a second master: address 1" | Press the button for the role wanted in section 4.2. It stops one before starting the other |
| Pi page: TWO MASTERS, but the notebook shows the laptop as slave | Another program on the laptop holds the adapter and sends: a second notebook, `python -m rigkit.heartbeat master`, a serial terminal | Notebook: row `rs485: pi heard by laptop` is `PORT ERROR` (the port is taken) | Close that program. The listener reopens the port within 2 s |
| Pi page: TWO MASTERS from an address that is neither laptop nor Pi | A third station sends requests: a logger with wrong firmware, a test adapter left on the line | The address on the page | Remove or fix that station |
| `bus roles`: `NO MASTER` | Both were switched to slave, or the Pi was restarted as slave while the notebook expects it as master | Pi page reads SLAVE with "masters heard: none" | Press the button for the role wanted |
| Notebook requests fail with "no reply", Pi page reads SLAVE and says frames from the door were not put on the line | The notebook is set to go through the Pi's door, but the Pi is a slave | That text on the Pi page | Button **Pi is master**, or switch the Pi to master by hand |
| Many timeouts and damaged frames, some requests still answered | Two masters colliding, or wiring. Collisions come with a `CONFLICT`; wiring does not | Diagnose: damaged frames, second master rows | With a conflict: as the first row. Without: termination at the two cable ends only, bias, ground, lower baud rate (`docs/design/fault-checks.md`) |
| `time: <node>` rows lost with "no time mark for N s" while the node answers | Nobody is sending time marks: no master, or the master's marks do not reach that node | `bus roles`; on the Pi page "time marks sent" must rise by one a second | Restore one master. If only one node is affected while the others are timed, restart that node |
| `time: <node>`: `TIME OFF` | The master's clock and the laptop's differ: the Pi has no GPS time yet, or the laptop does not follow the Pi's NTP | Row `time: bus master against this computer`; `python3 rig_pi.py time` on the Pi; notebook section 6 | Wait for the GPS fix and chrony; point the laptop at the Pi (section 6 prints the commands) |
| `bus roles`: `UNKNOWN` | The Pi's page does not answer on the LAN | `ping <pi address>`; `ssh` to the Pi and `systemctl status rig-pi` | LAN cable, firewall for TCP 5480, start the service |
| Button **Laptop is master** stops at "the line is quiet": "still sending: address 1" | The Pi did not become slave: it could not be told, and force was used; or a second Pi service is running | Pi page role | Switch the Pi to slave on its page, then press the button again |
| Button **Pi is master** ends with "pi gets answers from laptop" not ok | The Pi does not hear the laptop's adapter: its transmit side, A and B swapped, or the laptop's address missing from `heartbeat_addresses` in `/etc/rig/pi.json` | Pi page, stations table: address 16 | Wiring, adapter, or the setting. The Pi is master and runs can go on; only the serial heartbeat is missing |
| A switch stops at "pi is told to be ...": "pi wants its PIN" | No PIN given, or a wrong or old one | `python3 rig_pi.py pin` on the Pi | Type it in the PIN box of section 4.2 and press the button again |
| Page: "Not switched: wrong PIN", or "too many wrong PINs: role changes are locked for another N s" | Wrong PIN; after five in a row the lock | The PIN on the Pi | Wait out the 30 s, then use the right one. The terminal commands on the Pi are not affected by a wrong PIN typed elsewhere once the lock has passed |
| Nobody knows the PIN | | | On the Pi: `python3 rig_pi.py pin`, or `pin new` |
| The role changed and nobody here did it | Someone else has the page or a terminal open | The role line: "set by page at <address>" or "terminal"; the same in `status.jsonl` | Agree who switches; change the PIN if it was not meant to be known |
| `rig_pi.py status` prints "No answer from the portal" | The service is not running, or `portal_port` is off or different | `systemctl status rig-pi`; `journalctl -u rig-pi -n 30` | Start the service; check `/etc/rig/pi.json` |
| After a role change by hand on the Pi, the notebook's cells fail | The notebook still holds its old connection | `bus roles` row | Press the button for the role wanted; it sets both computers and reconnects the notebook |

Rules that prevent most of these:

- Switch with the notebook button whenever both computers are on the LAN.
- Never start the Pi service as master while a notebook is bench master: make the notebook the listening station first.
- One program per serial port. Close serial monitors before starting the notebook.
- After any restart, read `bus roles` first.
- Do not switch roles during a run: the loggers would be timed from a different clock from that moment, and the run file does not record which one. Stop, switch, start a new run.

## 5. Test plan

### 5.1 Without hardware

1. `python -m pytest host/tests/test_busrole.py -q`: 10 tests pass. They include the PIN with its lock, and page, terminal view and interface clients using the portal at the same time while two of them switch the role.
2. Notebook with `SIMULATE = True`, sections 1 to 4. In section 4.2 the role line reads `laptop SLAVE, pi MASTER (simulated)`.
3. Press **Laptop is master (bench)**: five steps, all `True`. The two `rs485` rows leave the board; `bus roles` reads `laptop MASTER, pi SLAVE`.
4. Press **Pi is master (runs)**: seven steps, all `True`; the `rs485` rows return and turn `OK`.
5. Press **Diagnose**: every row `ok`.
6. The practice Pi has a real page: `control.portal.url` in a new cell gives its address on this computer. Open it in a browser. Press its button while the notebook's laptop is master: within a few seconds the page shows TWO MASTERS in red and the notebook's `bus roles` row `CONFLICT`. Press **Laptop is master (bench)** again: the laptop is already master, so the button only tells the Pi to be slave, and the row returns to `OK` within about 10 s.

### 5.2 Windows laptop alone

1. Repeat 5.1 on the laptop. The buttons and the output table depend on the notebook's widget support (see `heartbeat-links.md`, stage 2).
2. Terminal view: with the practice notebook running, in a WinPython prompt from `host`: `python -m rigkit.portal status --url <address from control.portal.url>`.

### 5.3 Two USB serial adapters on one computer, no Pi

Join the adapters as in `heartbeat-links.md`, stage 3.

1. Prompt 1: `python -m rigkit.heartbeat master COM6 --peer 16`. This sender has no role switch; it stands for "a master that will not stop".
2. In a notebook with `SIMULATE = False`, `BUS_URL = None` and the laptop's port set to COM5, section 4 opens COM5 as master beside it. Expected: `bus roles` shows `CONFLICT`, "laptop is master and hears requests from address 1", within a few seconds.
3. Stop prompt 1. Expected: the conflict clears after 10 s.

### 5.4 Bench with the Pi

1. Pi service running as master, notebook through the door. Open the Pi page from the laptop, and `python3 rig_pi.py watch` in an SSH session. Both show MASTER, no conflict, the laptop's address answering.
2. Press **Laptop is master (bench)**. Expected: five steps `True`; Pi page and terminal read SLAVE within 2 s and show "masters heard: address 16"; `time:` rows `OK` (now timed from the laptop).
3. Run notebook section 5 (link tests) as bench master: every node answers, including the Pi as a slave.
4. Press **Pi is master (runs)**. Expected: seven steps `True`; Pi page MASTER; both `rs485` rows `OK`.
5. Conflict on purpose: with the laptop as master, press the button on the Pi's page. Expected: red TWO MASTERS on the page, `CONFLICT` in the notebook, timeouts and damaged frames in Diagnose. Press **Laptop is master (bench)** in the notebook: it tells the Pi to be slave. Expected: both clear within 10 s. Note how many requests failed during the conflict.
6. Restart the Pi (`sudo reboot`) while it is slave. Expected: it comes back as slave.
7. Pull the LAN cable at the laptop and press **Pi is master (runs)**. Expected: step 2 fails ("portal does not answer"), the laptop is put back as master after its quiet-line check, `bus roles` reads `pi UNKNOWN`.
8. PIN: with no PIN in the notebook, press a role button. Expected: the switch stops at step 2 with "pi wants its PIN" and the roles are put back. Type the PIN from `python3 rig_pi.py pin` into the box: the switch goes through. On the page, a wrong PIN gives "Not switched: wrong PIN"; five of them give the 30 s lock; `python3 rig_pi.py role slave` in the SSH session works without typing a PIN.
9. `python3 rig_pi.py pin new`: the old PIN is refused at once on the page and in the notebook, the new one works, with no restart of the service.
10. At the same time: the page open in two browser windows on the laptop, `python3 rig_pi.py watch` in two SSH sessions, the notebook connected. Switch from the page: within 2 s both windows and both terminals show the new role with "set by page at <laptop address>", and the notebook's `bus roles` row follows. Switch from one terminal: "set by terminal at 127.0.0.1" everywhere. While typing the PIN on the page, wait several seconds: the typed digits must stay while the part above refreshes. Open `GPS, PPS and chrony checks` in one window: the others keep updating while it works.

### 5.5 Time through a role change

1. With the Pi as master, note each `time:` row: offset, uncertainty, rate, residual.
2. Switch to the laptop as master and back, with no run active. Expected: rows are lost for at most one poll and return; offsets after the round trip agree with those before to within the uncertainty.
3. In the session folder, `time_<node>.jsonl` shows the gap and the two sources; `log.jsonl` has the `bus role step` entries with their times.

Prepared with assistance from AI.
