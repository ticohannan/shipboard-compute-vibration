# Raspberry Pi service

`rig_pi.py` makes the Pi the RS485 bus master of the rig:

- sends a time mark (TIME_SYNC and TIME_FOLLOWUP) every second from the system clock, which chrony holds on GPS time;
- opens TCP port 5485, through which the orchestration laptop uses the bus (`BUS_URL = "socket://<pi address>:5485"` in the notebook);
- answers the control-bus messages itself as node `pi` (address 1): DS18B20 probes, GPS, files, runs, self-tests `onewire_scan`, `pps`, `gps`, `chrony`, `sd_speed`;
- reads all DS18B20 probes once a second in the background, with one conversion command for the whole bus where the kernel's 1-Wire driver has `therm_bulk_read`, so no request waits for a conversion; `onewire_scan` reports the method in use (`bulk` or `one by one`) and the time of the last pass;
- appends every node's status to `status.jsonl` every 10 s;
- sends a heartbeat PING every 2 s to the stations in `heartbeat_addresses` (default: 16, the orchestration laptop's adapter, which stays on the line as a listening station), writes `heartbeat answering` and `heartbeat lost` lines to `status.jsonl`, and reports the tally as self-test `bus_peers`. A station that is not on the line costs 0.15 s of bus time per heartbeat: set `"heartbeat_addresses": []` in `/etc/rig/pi.json` when the laptop's adapter is not connected.

## Looking at it and switching its RS485 role, without a screen on the Pi

The service is either RS485 **master** (runs: it sends the time marks and everything goes through it) or **slave** (bench: the laptop is master, the Pi only answers). The role is kept across restarts in `bus_role.json` in the data folder; the first start is as master.

From a browser on the orchestration laptop: `http://<pi address>:5480`. The page reloads every 2 s and shows the role, any sign of a second master, the stations the Pi asks with their answers, what to do in words, the steps to switch, and a button.

From an SSH session (`ssh <user>@<pi address>`, then in the repository's `host/pi` folder):

| Command | Does |
| --- | --- |
| `python3 rig_pi.py status` | One screen: role, conflict, stations, what to do, steps to switch |
| `python3 rig_pi.py watch` | The same, redrawn every second; Ctrl-C ends it |
| `python3 rig_pi.py role slave` | Stops time marks, heartbeats and polls at once; the Pi answers as a station |
| `python3 rig_pi.py role master` | Starts them again. Refused while another master is still heard on the line |
| `python3 rig_pi.py time` | GPS, PPS and chrony checks |
| `python3 rig_pi.py pin` | Shows the PIN that a role change needs on the page and in the notebook |
| `python3 rig_pi.py pin new` | Makes up a new PIN; it holds at once, without a restart |
| `journalctl -u rig-pi -f` | The service's own messages |
| `tail -f /var/lib/rig/status.jsonl` | Status polls, heartbeat loss and return, role changes, a second master heard |

The usual way to switch is the button in notebook section 4.2, which does both computers in the right order. By hand the order is: the old master stops first, the new master starts second. Steps, troubleshooting and tests: `docs/bringup/bus-roles.md`.

**PIN.** Looking needs nothing; changing the role needs the PIN. The service makes up six digits at its first start and keeps them in `/var/lib/rig/portal_pin`, readable by its own user only. Type it into the page's PIN field, into the box beside the role buttons in the notebook, or set `PI_TOKEN` there. The `rig_pi.py` commands read the file themselves: run them as the user the service runs as, or with `sudo`. Five wrong PINs in a row lock role changes for 30 s. The PIN is sent unencrypted: it guards against accidents and uninvited role changes on the closed LAN, nothing more.

**At the same time.** The page can be open in several browsers while one or more SSH sessions run `watch` and the notebook is connected. All of them show the same state within 2 s, and the role line says who changed it last (`page at <address>`, `terminal`, `notebook`).

Settings in `/etc/rig/pi.json`: `portal_port` (5480; `null` turns the page off), `portal_token` (unset: the PIN file; a string: that word as a fixed PIN; `false`: no PIN), `role` (forces the role at every start; leave unset to keep the last one). Allow TCP 5480 from the test LAN only.

The logic is in `host/rigkit/bridge.py` and `host/rigkit/pinode.py` and is tested in `host/tests/test_pi_service.py` against simulated nodes. It has not yet run on a Pi: the steps below are the plan, with *assumed* pin choices from `host/laptop/configs/bench_example.json`.

## Setup on the Pi (Raspberry Pi OS)

1. Packages, while the Pi still has internet: `sudo apt install python3-numpy python3-pandas python3-serial gpsd chrony pps-tools`.
2. `/boot/firmware/config.txt` (*assumed* pins; check `dtoverlay -h <name>` on the Pi, and whether a Pi 5 specific PPS overlay is offered):

   ```
   enable_uart=1
   dtoverlay=uart4-pi5            # GPS on GPIO 12 (TX) and 13 (RX)
   dtoverlay=pps-gpio,gpiopin=18  # GPS PPS
   dtoverlay=w1-gpio,gpiopin=4    # DS18B20 data, 4.7 kΩ pull-up to 3.3 V
   ```

   Remove `console=serial0,115200` from `/boot/firmware/cmdline.txt` so the login console does not sit on the RS485 UART.
3. gpsd: in `/etc/default/gpsd` set `DEVICES="/dev/ttyAMA4 /dev/pps0"` and `GPSD_OPTIONS="-n"`.
4. chrony: put the output of `rigkit.timesync.chrony_conf("<LAN>/24")` (notebook section 6) into `/etc/chrony/conf.d/rig.conf`, restart chrony, and check `chronyc sources` after a few minutes: the PPS line must be selected (`*`).
5. Static address on the test LAN for `eth0`.
6. Copy the repository to the Pi, create `/etc/rig/pi.json` with any settings that differ from the defaults at the top of `rig_pi.py`, install `rig-pi.service`.

## Checks from the notebook

Section 5 and 6 of `host/laptop/orchestration.ipynb`: ping through the door, `rig.selftest("pi", "pps")` (pulses counted in 2 s), `rig.selftest("pi", "gps")` (fix and satellites), `rig.selftest("pi", "chrony")` (reference, stratum, offset), `rig.selftest("pi", "onewire_scan")`, and the NTP offset between laptop and Pi. Section 4.1 shows the serial heartbeat in both directions; `rig.selftest("pi", "bus_peers")` gives the Pi's tally directly. Test plan: `docs/bringup/heartbeat-links.md`.

Prepared with assistance from AI.
