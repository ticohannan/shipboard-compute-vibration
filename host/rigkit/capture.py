# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Short capture files: a few seconds of one sensor, for checks and calibration.

Layout (little-endian)::

    4 bytes   magic "RKC1"
    2 bytes   header length N
    N bytes   JSON header: device, rate_hz, channels, dtype, scale, unit, t0_local_us
    rest      samples, interleaved by channel, in the header's dtype

``value = raw * scale`` gives the header's unit.
"""

from __future__ import annotations

import json
import struct

import numpy as np

MAGIC = b"RKC1"


def write_capture(header: dict, samples: np.ndarray) -> bytes:
    """``samples`` has shape (n, channels) and the dtype named in the header."""
    head = json.dumps(header, separators=(",", ":")).encode("utf-8")
    data = np.ascontiguousarray(samples, dtype=np.dtype(header["dtype"]).newbyteorder("<"))
    return MAGIC + struct.pack("<H", len(head)) + head + data.tobytes()


def read_capture(blob: bytes):
    """Return (header, pandas.DataFrame in physical units with a time column ``t_s``)."""
    import pandas as pd

    if blob[:4] != MAGIC:
        raise ValueError("not a capture file (magic bytes differ)")
    (n,) = struct.unpack("<H", blob[4:6])
    header = json.loads(blob[6:6 + n].decode("utf-8"))
    channels = header["channels"]
    raw = np.frombuffer(blob[6 + n:], dtype=np.dtype(header["dtype"]).newbyteorder("<"))
    raw = raw[: len(raw) // len(channels) * len(channels)].reshape(-1, len(channels))
    frame = pd.DataFrame(raw * header.get("scale", 1.0), columns=channels)
    frame.insert(0, "t_s", np.arange(len(frame)) / header["rate_hz"])
    return header, frame
