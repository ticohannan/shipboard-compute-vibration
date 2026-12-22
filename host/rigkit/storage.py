# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Data rates, storage needed for a run, and how long a download would take."""

from __future__ import annotations

from . import config as cfgmod
from .library import Library
from .protocol import wire_bytes
from .rig import stream_of


def stream_table(cfg: dict, lib: Library):
    """One row per device: sample rate, bytes per sample, bytes per second and per hour."""
    import pandas as pd

    rows = []
    for d in cfg["devices"]:
        s = stream_of(cfg, lib, d)
        if not s.get("enabled", True):
            continue
        rate = s["rate_hz"] * s["bytes_per_sample"]
        rows.append({"node": cfgmod.device_node(cfg, d), "device": d, "part": cfg["devices"][d]["part"],
                     "rate_hz": s["rate_hz"], "bytes_per_sample": s["bytes_per_sample"],
                     "bytes_per_s": rate, "MB_per_hour": rate * 3600 / 1e6})
    return pd.DataFrame(rows).sort_values(["node", "device"]).reset_index(drop=True)


def storage_check(cfg: dict, lib: Library, free_bytes: dict, duration_s: float | None = None,
                  overhead: float = 1.05, margin: float = 1.25):
    """Compare what each node will write with its free space.

    ``overhead`` covers block headers and time marks in the log files (assumed 5 %).
    ``margin`` is the safety factor required on top (assumed 25 %).
    ``free_bytes`` maps node -> free bytes, or None when unknown.
    """
    import pandas as pd

    duration_s = duration_s or cfg["experiment"]["planned_duration_s"]
    per_node = stream_table(cfg, lib).groupby("node")["bytes_per_s"].sum()
    rows = []
    for node, rate in per_node.items():
        need = rate * duration_s * overhead
        free = free_bytes.get(node)
        if free is None:
            verdict = "UNKNOWN: free space not reported"
        elif free >= need * margin:
            verdict = "OK"
        elif free >= need:
            verdict = "TIGHT: fits, but below the margin"
        else:
            verdict = "FAIL: not enough space"
        write_limit = cfg["nodes"][node].get("storage", {}).get("write_bytes_per_s")
        rows.append({"node": node, "bytes_per_s": rate, "needed_GB": need / 1e9,
                     "free_GB": None if free is None else free / 1e9,
                     "runs_that_fit": None if free is None else int(free // (need * margin)) if need else None,
                     "write_speed_margin": None if not write_limit else round(write_limit / rate, 1),
                     "verdict": verdict})
    return pd.DataFrame(rows)


def download_estimate(size_bytes: float, baud: int, chunk: int = 1000, turnaround_s: float = 0.002) -> dict:
    """Time to pull a file over the control bus with FILE_READ, one chunk per request.

    Each chunk costs a request frame, a reply frame (10 bits per byte on the line) and a
    turnaround gap (assumed 2 ms; USB serial adapters with a latency timer can add more).
    """
    chunks = max(size_bytes / chunk, 1)
    per_chunk = (wire_bytes(6 + 24) + wire_bytes(1 + chunk)) * 10 / baud + turnaround_s
    seconds = chunks * per_chunk
    return {"size_MB": size_bytes / 1e6, "baud": baud, "seconds": seconds, "hours": seconds / 3600,
            "payload_bytes_per_s": size_bytes / seconds if seconds else 0.0}


def download_plan(cfg: dict, lib: Library, duration_s: float | None = None, bauds=(115200, 1000000, 2000000),
                  limit_s: float = 900):
    """For each node: size of one run and download time at several baud rates.

    ``limit_s`` is the longest download worth waiting for between runs (assumed 15 min).
    """
    import pandas as pd

    duration_s = duration_s or cfg["experiment"]["planned_duration_s"]
    rows = []
    for node, rate in stream_table(cfg, lib).groupby("node")["bytes_per_s"].sum().items():
        if lib.board(cfg["nodes"][node]["board"]).get("open_ports"):
            continue  # a PC stores its own data; nothing to pull over the bus
        size = rate * duration_s
        row = {"node": node, "run_size_MB": size / 1e6}
        for baud in bauds:
            est = download_estimate(size, baud)
            row[f"minutes_at_{baud}"] = est["seconds"] / 60
        best = download_estimate(size, max(bauds))["seconds"]
        row["over_the_bus"] = "practical" if best <= limit_s else "too slow: use USB, Ethernet or the card"
        rows.append(row)
    return pd.DataFrame(rows)
