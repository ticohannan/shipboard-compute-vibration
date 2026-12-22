# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""DS18B20 probes through the Linux 1-Wire driver (Raspberry Pi, ``dtoverlay=w1-gpio``)."""

from __future__ import annotations

from pathlib import Path

W1_ROOT = Path("/sys/bus/w1/devices")


def parse_w1_slave(text: str) -> dict:
    """Parse the two-line ``w1_slave`` file: CRC verdict on line 1, ``t=`` millidegrees on line 2."""
    lines = text.strip().splitlines()
    crc_ok = len(lines) >= 1 and lines[0].strip().endswith("YES")
    temp = None
    if len(lines) >= 2 and "t=" in lines[1]:
        temp = int(lines[1].rsplit("t=", 1)[1]) / 1000.0
    note = ""
    if temp == 85.0:
        note = "85.000 is the power-on value: the probe lost power or did not convert"
    return {"crc_ok": crc_ok, "temp_c": temp if crc_ok else None, "note": note}


def scan(root: Path = W1_ROOT) -> list[str]:
    return sorted(p.name for p in root.glob("28-*"))


def read_all(root: Path = W1_ROOT) -> list[dict]:
    out = []
    for name in scan(root):
        try:
            result = parse_w1_slave((root / name / "w1_slave").read_text())
        except OSError as exc:
            result = {"crc_ok": False, "temp_c": None, "note": str(exc)}
        out.append({"device": name, **result})
    return out
