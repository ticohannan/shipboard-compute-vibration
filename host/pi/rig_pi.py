#!/usr/bin/env python3
# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Raspberry Pi service for the rig: RS485 bus master, time marks, TCP door for the laptop,
DS18B20 and GPS logging.

    python3 rig_pi.py --config /etc/rig/pi.json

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
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", help="JSON file with settings that differ from the defaults")
    args = parser.parse_args()
    settings = dict(DEFAULTS)
    if args.config:
        settings.update(json.loads(Path(args.config).read_text(encoding="utf-8")))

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
    service.start()
    print(f"rig_pi: bus {settings['rs485_port']} at {settings['rs485_baud']} baud, TCP port {service.port}, "
          f"data in {settings['data_dir']}", flush=True)

    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    done.wait()
    service.stop()


if __name__ == "__main__":
    main()
