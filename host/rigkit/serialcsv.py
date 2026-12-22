# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Read the comma-separated text that bring-up sketches print over USB serial.

Works with any sketch that prints a header line of column names followed by rows of
numbers. Lines starting with ``#`` and other text lines are kept as notes.
"""

from __future__ import annotations

import time


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def parse_lines(lines):
    """Return (DataFrame, notes). The header is the last non-numeric comma line before the data."""
    import pandas as pd

    header, rows, notes = None, [], []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        fields = [f.strip() for f in line.split(",")]
        numeric = [_is_number(f) for f in fields]
        if line.startswith("#") or len(fields) < 2:
            notes.append(line)
        elif header is not None and len(fields) == len(header) and sum(numeric) >= len(fields) - 2:
            rows.append([float(f) if ok else f for f, ok in zip(fields, numeric)])
        elif not any(numeric):
            if rows:
                notes.append(line)
            else:
                header = fields
        else:
            notes.append(line)
    return pd.DataFrame(rows, columns=header), notes


def list_ports() -> list[tuple[str, str]]:
    from serial.tools import list_ports as lp

    return [(p.device, p.description) for p in lp.comports()]


def capture(port: str, seconds: float = 5.0, baud: int = 115200, send: str | None = None):
    """Read a serial port for ``seconds`` and parse what arrived. ``send`` is written first (a sketch command)."""
    import serial

    lines = []
    with serial.Serial(port, baud, timeout=0.2) as ser:
        if send:
            ser.write(send.encode("ascii") + b"\n")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            raw = ser.readline()
            if raw:
                lines.append(raw.decode("ascii", "replace"))
    return parse_lines(lines)
