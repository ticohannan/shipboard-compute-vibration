# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Time: NTP query, clock fits from sync pairs, and setup text for the time server and its clients."""

from __future__ import annotations

import socket
import struct
import time

import numpy as np

NTP_EPOCH_OFFSET = 2208988800  # seconds from 1900-01-01 to 1970-01-01


def _ntp_to_unix(seconds: int, fraction: int) -> float:
    return seconds - NTP_EPOCH_OFFSET + fraction / 2**32


def parse_sntp(reply: bytes, t1: float, t4: float) -> dict:
    """Offset and delay from a 48-byte NTP reply; t1 and t4 are this computer's send and receive times."""
    if len(reply) < 48:
        raise ValueError("NTP reply too short")
    first, stratum = reply[0], reply[1]
    t2 = _ntp_to_unix(*struct.unpack("!II", reply[32:40]))
    t3 = _ntp_to_unix(*struct.unpack("!II", reply[40:48]))
    return {"offset_s": ((t2 - t1) + (t3 - t4)) / 2, "delay_s": (t4 - t1) - (t3 - t2),
            "stratum": stratum, "leap": first >> 6, "server_time_unix": t3,
            "reference_id": reply[12:16].decode("ascii", "replace").strip("\x00")}


def sntp_query(host: str, port: int = 123, timeout: float = 2.0) -> dict:
    """Ask an NTP server for the time. ``offset_s`` is server clock minus this computer's clock."""
    request = b"\x23" + 47 * b"\x00"  # LI 0, version 4, mode 3 (client)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        t1 = time.time()
        s.sendto(request, (host, port))
        reply, _ = s.recvfrom(512)
        t4 = time.time()
    return parse_sntp(reply, t1, t4)


def fit_clock(pairs) -> dict:
    """Fit UTC against a node's local clock from (local_us, utc_ns) pairs.

    Returns the node clock's rate error in ppm, the residual scatter, and a function
    that converts local microseconds to UTC nanoseconds.
    """
    local = np.array([p[0] for p in pairs], dtype=np.float64)
    utc = np.array([p[1] for p in pairs], dtype=np.float64)
    if len(local) < 2:
        raise ValueError("need at least two sync pairs")
    l0, u0 = local[0], utc[0]
    slope, intercept = np.polyfit(local - l0, utc - u0, 1)  # ns per local us
    residual_us = ((utc - u0) - (slope * (local - l0) + intercept)) / 1000
    return {"pairs": len(local), "rate_error_ppm": (1000 / slope - 1) * 1e6,
            "residual_rms_us": float(np.sqrt(np.mean(residual_us**2))),
            "residual_max_us": float(np.max(np.abs(residual_us))),
            "span_s": float((local[-1] - l0) / 1e6),
            "to_utc_ns": lambda local_us: u0 + intercept + slope * (np.asarray(local_us, dtype=np.float64) - l0)}


def chrony_conf(lan_cidr: str = "192.168.50.0/24", pps_device: str = "/dev/pps0") -> str:
    """chrony settings for a Pi that takes time from GPS (gpsd + PPS) and serves the LAN.

    Not yet run on the Pi: treat as a starting point and check ``chronyc sources`` there.
    """
    return "\n".join([
        "# GPS time of day from gpsd (coarse), locked to the PPS edge (fine)",
        "refclock SHM 0 refid NMEA offset 0.0 delay 0.2 noselect",
        f"refclock PPS {pps_device} refid PPS lock NMEA prefer",
        "# Serve the test LAN; keep serving from the local clock when GPS is lost",
        f"allow {lan_cidr}",
        "local stratum 10",
        "makestep 1.0 3",
        "rtcsync",
        ""])


def windows_ntp_client_commands(server_ip: str, poll_s: int = 64) -> list[str]:
    """Commands for an elevated PowerShell on a Windows 10 or 11 client of the LAN time server.

    0x9 = use the special poll interval (0x1) in client mode (0x8). Not yet run on the test PC.
    """
    key = r"HKLM\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpClient"
    return [
        "sc.exe config w32time start= auto",
        f'reg add "{key}" /v SpecialPollInterval /t REG_DWORD /d {poll_s} /f',
        f'w32tm /config /manualpeerlist:"{server_ip},0x9" /syncfromflags:manual /reliable:no /update',
        "Restart-Service w32time",
        "w32tm /resync /force",
        "w32tm /query /status",
        f"w32tm /stripchart /computer:{server_ip} /samples:5 /dataonly",
    ]
