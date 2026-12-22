# Raspberry Pi service

`rig_pi.py` makes the Pi the RS485 bus master of the rig:

- sends a time mark (TIME_SYNC and TIME_FOLLOWUP) every second from the system clock, which chrony holds on GPS time;
- opens TCP port 5485, through which the orchestration laptop uses the bus (`BUS_URL = "socket://<pi address>:5485"` in the notebook);
- answers the control-bus messages itself as node `pi` (address 1): DS18B20 probes, GPS, files, runs, self-tests `onewire_scan`, `pps`, `gps`, `chrony`, `sd_speed`;
- appends every node's status to `status.jsonl` every 10 s.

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

Section 5 and 6 of `host/laptop/orchestration.ipynb`: ping through the door, `rig.selftest("pi", "pps")` (pulses counted in 2 s), `rig.selftest("pi", "gps")` (fix and satellites), `rig.selftest("pi", "chrony")` (reference, stratum, offset), `rig.selftest("pi", "onewire_scan")`, and the NTP offset between laptop and Pi.

Prepared with assistance from AI.
