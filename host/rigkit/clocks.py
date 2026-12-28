# Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.
"""Clocks that move in fine steps on every system rigkit runs on.

On Windows before Python 3.13, ``time.monotonic()`` moves in steps of about 16 ms and ``time.time()`` in steps
of 1 to 16 ms; Python 3.13 moved both to the fine clocks (its release notes, "What's New", module time).
Use these functions where a time is recorded, or compared with a time mark. Waiting loops and time limits
can keep ``time.monotonic()``; never subtract a time of one of the two from a time of the other.
"""

from __future__ import annotations

import sys
import time

monotonic = time.perf_counter      # never set back; the same clock as time.monotonic() on Linux
time_ns = time.time_ns

if sys.platform == "win32" and sys.version_info < (3, 13):
    import ctypes

    _precise = ctypes.WinDLL("kernel32").GetSystemTimePreciseAsFileTime      # Windows 8 and later
    _precise.argtypes, _precise.restype = [ctypes.POINTER(ctypes.c_ulonglong)], None
    _UNIX_EPOCH = 116_444_736_000_000_000      # 1970-01-01 in the FILETIME count: 100 ns steps since 1601-01-01

    def time_ns() -> int:
        """UTC in nanoseconds since 1970, in steps of 100 ns."""
        ticks = ctypes.c_ulonglong()
        _precise(ctypes.byref(ticks))
        return (ticks.value - _UNIX_EPOCH) * 100


def time_s() -> float:
    """UTC in seconds since 1970."""
    return time_ns() / 1e9
