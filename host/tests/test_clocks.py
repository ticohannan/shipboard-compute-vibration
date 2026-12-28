# Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.
"""The clocks rigkit records times with move in fine steps and tell the right time, on every system."""
import time

import pytest

from rigkit import clocks


@pytest.mark.parametrize("clock", [clocks.monotonic, clocks.time_s])
def test_clocks_move_in_fine_steps(clock):
    end, seen = time.perf_counter() + 0.1, set()
    while time.perf_counter() < end:
        seen.add(clock())
    assert len(seen) > 500          # steps of 1 ms would give about 100 values, steps of 16 ms about 6


def test_utc_agrees_with_the_system_clock():
    assert abs(clocks.time_ns() - time.time_ns()) < 100_000_000
    assert abs(clocks.time_s() - time.time()) < 0.1


def test_the_running_clock_measures_a_wait():
    t0 = clocks.monotonic()
    time.sleep(0.1)
    assert 0.08 < clocks.monotonic() - t0 < 1.0
