#!/usr/bin/env python3
# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Raspberry Pi service for the rig: RS485 bus master, time marks, TCP door for the laptop,
DS18B20 and GPS logging.

    python3 rig_pi.py --config /etc/rig/pi.json        run the service (systemd does this)

    python3 rig_pi.py status                            one screen: role, conflicts, stations, what to do
    python3 rig_pi.py watch                             the same, redrawn every second (for an SSH session)
    python3 rig_pi.py role slave | role master          switch the RS485 role of the running service
    python3 rig_pi.py time                              GPS, PPS and chrony checks
    python3 rig_pi.py pin | pin new                     show the PIN that a role change needs, or make a new one

The same view is a web page on the test LAN: http://<pi address>:5480

All settings have defaults; the JSON file overrides them. See README.md in this folder.
Everything it does is in host/rigkit (bridge.py, pinode.py); this file only wires it up.
"""
import argparse
import json
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rigkit.bridge import BusService, serial_gps_reader  # noqa: E402
from rigkit.pinode import LinuxNode  # noqa: E402
from rigkit.transport import SerialTransport  # noqa: E402

DEFAULTS = {
    "name": "pi",
    "address": 1,
    "rs485_port": "/dev/ttyAMA0",     # UART0 on the Pi 5 header (assumed: RS485 HAT on GPIO 14/15)
    "rs485_baud": 115200,
    "tcp_port": 5485,
    "sync_period_s": 1.0,
    "data_dir": "/var/lib/rig",
    "gps_port": None,                 # for example /dev/ttyAMA4; None when gpsd owns the receiver
    "gps_baud": 9600,
    "pps_path": "/sys/class/pps/pps0/assert",
    "status_addresses": [2, 3],
    "status_period_s": 10.0,
    "heartbeat_addresses": [16],      # stations pinged as a heartbeat: the orchestration laptop's adapter (assumed address)
    "heartbeat_period_s": 2.0,
    "portal_port": 5480,              # web page and JSON interface on the test LAN (assumed port); None turns it off
    "portal_token": None,             # PIN for role changes. None: the one in <data_dir>/portal_pin, made up at first
                                      # start. A string: that one. False: no PIN
    "role": None,                     # "master" or "slave" forces the role at start; None keeps the last one (first start: master)
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", help="JSON file with settings that differ from the defaults; "
                        "/etc/rig/pi.json is read when it exists")
    parser.add_argument("command", nargs="*", help="status, watch, role master, role slave, time, pin, pin new; "
                        "none runs the service")
    args = parser.parse_args()
    settings = dict(DEFAULTS)
    config = args.config or ("/etc/rig/pi.json" if Path("/etc/rig/pi.json").exists() else None)
    if config:
        settings.update(json.loads(Path(config).read_text(encoding="utf-8")))
    if args.command:
        from rigkit import portal

        extra = ["--url", f"http://127.0.0.1:{settings['portal_port']}"]
        if settings["portal_token"]:
            extra += ["--token", settings["portal_token"]]
        elif settings["portal_token"] is None:
            extra += ["--token-file", str(Path(settings["data_dir"]) / "portal_pin")]
        raise SystemExit(portal.main(args.command + extra))

    gps = serial_gps_reader(settings["gps_port"], settings["gps_baud"]) if settings["gps_port"] else None
    node = LinuxNode(settings["address"], settings["name"], settings["data_dir"], pps_path=settings["pps_path"],
                     gps_reader=gps)
    transport = SerialTransport(settings["rs485_port"], settings["rs485_baud"])
    service = BusService(transport, node=node, address=settings["address"], baud=settings["rs485_baud"],
                         sync_period_s=settings["sync_period_s"], port=settings["tcp_port"])
    service.status_log = Path(settings["data_dir"]) / "status.jsonl"
    service.status_addresses = settings["status_addresses"]
    service.status_period_s = settings["status_period_s"]
    service.heartbeat_addresses = settings["heartbeat_addresses"]
    service.heartbeat_period_s = settings["heartbeat_period_s"]
    service.role_file = Path(settings["data_dir"]) / "bus_role.json"
    service.start()
    if settings["role"]:
        service.set_role(settings["role"])
    if settings["portal_port"]:
        from rigkit.portal import Portal, ensure_pin

        pin_file = None
        if settings["portal_token"] is None:
            pin_file = Path(settings["data_dir"]) / "portal_pin"
            ensure_pin(pin_file)
        Portal(service, settings["name"], settings["portal_token"] or None, pin_file).serve("0.0.0.0", settings["portal_port"])
    print(f"rig_pi: RS485 {service.role} on {settings['rs485_port']} at {settings['rs485_baud']} baud, door on TCP port "
          f"{service.port}, page on port {settings['portal_port']}, data in {settings['data_dir']}; "
          + ("role changes need no PIN" if settings["portal_token"] is False else "role changes need the PIN (rig_pi.py pin)"),
          flush=True)

    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    done.wait()
    service.stop()


if __name__ == "__main__":
    main()
