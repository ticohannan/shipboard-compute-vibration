# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Keeping track of calibration: did a sensor read the same before and after, and how its stored
calibration has moved from session to session.

    before = caltrack.rest_vector(ds, "acc_0", start=0, seconds=10)        # the rig at rest, before the run
    after = caltrack.rest_vector(ds, "acc_0", start=ds.duration_s - 10, seconds=10)
    caltrack.compare_rest(before, after)                                   # change per axis, in mg and degrees
    caltrack.rest_checks(ds, rest_s=10)                                    # the same for every motion sensor

    history = caltrack.history(SESSIONS)                                   # every stored calibration value over time
    caltrack.drift(history)                                                # change since the first session, per value

A rest check needs the rig still and in the same attitude both times (on the bench, or alongside in
calm water): what it then shows is the sensor's offset drift, mostly with temperature. It does not
replace a six-position calibration (``rigkit.signals.six_position_calibration``), which separates
offset from sensitivity. The limits here are assumed starting values.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

REST_LIMIT_MG = 10.0        # assumed: a change of the resting reading above this is worth a look
STILL_LIMIT_MG = 5.0        # assumed: above this spread the rig was not at rest


def rest_vector(ds, device: str, start=None, seconds: float = 10.0, calibrate: bool = True) -> dict:
    """Mean reading of a motion sensor's first three channels over a stretch at rest, in g, with how
    still it was (the standard deviation of one-second means) and the tilt it implies."""
    from .motion import imu_units
    from .signals import tilt_deg

    part = ds.read(device, start=start, seconds=seconds, calibrate=calibrate)
    if len(part) < 8:
        raise ValueError(f"no samples of {device} in that stretch")
    acc = part.data[:, :3] if part.unit == "g" else imu_units(ds.cfg, device, part.data)[0]
    per_s = max(int(part.rate_hz), 1)
    whole = (len(acc) // per_s) * per_s
    spread = acc[:whole].reshape(-1, per_s, 3).mean(axis=1).std(axis=0) if whole >= 2 * per_s else acc.std(axis=0)
    mean = acc.mean(axis=0)
    roll, pitch = tilt_deg(*mean)
    return {"device": device, "t_s": float(part.seconds[0]), "seconds": len(part) / part.rate_hz, "mean_g": mean.tolist(),
            "magnitude_g": float(np.linalg.norm(mean)), "spread_mg": (1000 * spread).tolist(),
            "still": bool((1000 * spread).max() <= STILL_LIMIT_MG), "roll_deg": float(roll), "pitch_deg": float(pitch)}


def compare_rest(before: dict, after: dict, limit_mg: float = REST_LIMIT_MG) -> dict:
    """Change of a sensor's resting reading between two stretches: per axis and in magnitude (mg), and
    the change in implied tilt. ``ok`` is False when an axis moved by more than ``limit_mg``; ``trust``
    is False when the rig was not still in one of the stretches (the comparison then means little)."""
    change = 1000 * (np.array(after["mean_g"]) - np.array(before["mean_g"]))
    return {"device": before["device"], "change_mg": change.tolist(),
            "magnitude_change_mg": 1000 * (after["magnitude_g"] - before["magnitude_g"]),
            "roll_change_deg": after["roll_deg"] - before["roll_deg"], "pitch_change_deg": after["pitch_deg"] - before["pitch_deg"],
            "ok": bool(np.abs(change).max() <= limit_mg), "trust": bool(before["still"] and after["still"]),
            "limit_mg": limit_mg}


def rest_checks(ds, rest_s: float = 10.0, devices=None, limit_mg: float = REST_LIMIT_MG):
    """The first and the last ``rest_s`` of the record compared for every motion sensor. One row each."""
    import pandas as pd

    if devices is None:
        devices = [d for d, s in ds.streams.items() if s.info.get("unit") in ("g", "raw") and len(s.info["channels"]) >= 3
                   and float(s.info["rate_hz"]) >= 50]
    rows = []
    for d in devices:
        s = ds.streams[d]
        first, last = float(s.utc[0]), ds._end(s)
        result = compare_rest(rest_vector(ds, d, first, rest_s), rest_vector(ds, d, last - rest_s, rest_s), limit_mg)
        rows.append({"device": d, "dx_mg": result["change_mg"][0], "dy_mg": result["change_mg"][1], "dz_mg": result["change_mg"][2],
                     "magnitude_change_mg": result["magnitude_change_mg"], "roll_change_deg": result["roll_change_deg"],
                     "pitch_change_deg": result["pitch_change_deg"], "at_rest": result["trust"], "ok": result["ok"]})
    return pd.DataFrame(rows)


def _flat(prefix: str, value, out: dict) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flat(f"{prefix}.{k}" if prefix else k, v, out)
    elif isinstance(value, (list, tuple)):
        for k, v in enumerate(value):
            _flat(f"{prefix}[{k}]", v, out)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        out[prefix] = float(value)


def history(root):
    """Every number stored under a device's ``calibration`` in every session's configuration, as a long
    table: session, device, value name (``offset_g[0]``, ``sensitivity[2]``, ``gain_a_per_v`` ...), value,
    and the calibration's stated basis. Sessions in name order, which is time order."""
    import pandas as pd

    rows = []
    for folder in sorted(p for p in Path(root).iterdir() if p.is_dir() and (p / "config.json").exists()):
        cfg = json.loads((folder / "config.json").read_text(encoding="utf-8"))
        for device, dev in cfg.get("devices", {}).items():
            cal = dev.get("calibration") if isinstance(dev, dict) else None
            if not isinstance(cal, dict):
                continue
            values: dict = {}
            _flat("", {k: v for k, v in cal.items() if k != "basis"}, values)
            rows += [{"session": folder.name, "device": device, "value": name, "number": number, "basis": cal.get("basis", "")}
                     for name, number in values.items()]
    return pd.DataFrame(rows, columns=["session", "device", "value", "number", "basis"])


def drift(table, relative_limit: float = 0.02, absolute_limit: float = 0.01):
    """Per device and value: first and latest number, the change between them, how many sessions hold it and
    in how many it changed. ``look`` is True when the change exceeds both limits (assumed: 2 % of the
    first value and 0.01 in the value's own unit)."""
    import pandas as pd

    rows = []
    for (device, value), g in table.groupby(["device", "value"], sort=True):
        first, last = float(g.number.iloc[0]), float(g.number.iloc[-1])
        change = last - first
        rows.append({"device": device, "value": value, "first": first, "latest": last, "change": change,
                     "sessions": len(g), "times_changed": int((g.number.diff().abs() > 0).sum()),
                     "look": bool(abs(change) > absolute_limit and abs(change) > relative_limit * abs(first))})
    return pd.DataFrame(rows, columns=["device", "value", "first", "latest", "change", "sessions", "times_changed", "look"])
