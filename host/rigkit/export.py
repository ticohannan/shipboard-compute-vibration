# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Copies of a recorded session for people who do not use this software: CSV that opens in a
spreadsheet, or MATLAB ``.mat`` files, with a plain description beside them.

    ds = Dataset(session_folder)
    export(ds, out_folder, fmt="csv", devices=["acc_0", "imu_0"], start=600, seconds=120, rate_hz=1000)
    export(ds, out_folder, fmt="mat")                      # everything, at the recorded rates
    export_batch(ds, out_folder, around_marks(ds, before_s=5, after_s=10, level="error"), fmt="mat")

What goes in: the chosen sensors over the chosen time, in physical units on the UTC clock; the marks;
the test PC's logs; and, of the cameras, by default only where the tags were in each frame (``video=
"tags"``), which is a few megabytes where the pictures are many gigabytes. ``video="copy"`` copies the
recordings too, ``video="none"`` leaves the cameras out.

``dry_run=True`` writes nothing and returns the list of files with estimated sizes.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .dataset import Dataset, as_utc_seconds

EXCEL_ROWS = 1_000_000          # a worksheet holds 1,048,576 rows; stay under it with the header


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def reduce_rate(t, x, rate_hz: float, target_hz: float | None):
    """Samples brought down to about ``target_hz`` by a whole-number factor, low-pass filtered first
    (``scipy.signal.resample_poly``). Returns (t, x, new rate); unchanged when no reduction is asked."""
    if not target_hz or target_hz >= rate_hz or len(x) < 32:
        return t, x, rate_hz
    from scipy.signal import resample_poly

    q = max(int(round(rate_hz / target_hz)), 1)
    if q == 1:
        return t, x, rate_hz
    mean = x.mean(axis=0)
    y = resample_poly(x - mean, 1, q, axis=0) + mean
    return t[::q][:len(y)], y[:len(t[::q])], rate_hz / q


def _sensor_chunks(ds: Dataset, device: str, t_start: float, t_end: float, chunk_s: float, rate_hz, axes: str, notches):
    """Consecutive pieces of one sensor, each read with a margin so filters do not show at the joins."""
    from .spectral import apply_notches

    t = t_start
    while t < t_end:
        stop = min(t + chunk_s, t_end)
        nominal = float(ds.streams[device].info["rate_hz"])
        margin = max(0.25, 40.0 / (rate_hz or nominal)) if (rate_hz or notches) else 0.0
        part = ds.read(device, start=t - margin, end=stop + margin, axes=axes)
        if len(part):
            x = apply_notches(part.data, part.rate_hz, notches) if notches else part.data
            tt, x, rate = reduce_rate(part.t, x, part.rate_hz, rate_hz)
            keep = (tt >= t) & (tt < stop)
            if keep.any():
                yield tt[keep], x[keep], rate, part
        t = stop


def _write_csv(path: Path, t, x, columns, t0: float, utc_column: bool) -> None:
    import pandas as pd

    table = pd.DataFrame(x, columns=columns)
    table.insert(0, "t_s", np.round(t - t0, 6))
    if utc_column:   # a form spreadsheets read as a date and time; the fraction of a second is kept
        table.insert(1, "utc", pd.to_datetime((t * 1e9).astype("int64"), unit="ns").strftime("%Y-%m-%d %H:%M:%S.%f"))
    table.to_csv(path, index=False, encoding="utf-8-sig", lineterminator="\r\n", float_format="%.8g")


def _write_mat(path: Path, t, x, part, rate: float, t0: float, node: str, notches) -> None:
    from scipy.io import savemat

    savemat(path, {"device": part.device, "node": node, "t_s": t - t0, "data": x,
                   "channels": np.array(part.channels, dtype=object), "unit": part.unit, "rate_hz": float(rate),
                   "axes": part.axes, "utc_start": _iso(t[0]), "utc_of_t_s_zero": _iso(t0),
                   "notches_hz": np.array(notches or [], dtype=float).reshape(-1, 2)},
            do_compression=True, oned_as="column")


README = """This folder is a copy of part of a recorded session, made for use without the recording software.

Time. Every file uses the same clock. t_s is seconds counted from {zero} (UTC), which is the first
sample of the whole session. A column or field named utc gives the same instant as a date and time.

Sensor files. One file per sensor and piece: <sensor>_<piece>.{ext}. Values are in the unit named in
manifest.csv (and, in CSV files, in each column's heading). Axes are "{axes}": "sensor" means each
sensor's own axes; "case" or "platform" means the readings were turned into that frame's axes.
{rate_note}{notch_note}{format_note}
manifest.csv lists every file with its sensor, unit, sample rate, rows, and first and last time.

Other files, when present:
  marks.csv        events during the session: time, level (note, warning, error), source, sentence
  testpc_gpu.csv   the test PC's graphics-card log, about once a second
  testpc_perf.csv  the test PC's processor and memory counters, about once a second
  tags.csv         where each AprilTag was in each camera frame, and how far it had moved (see below)
  config.json      the configuration the session ran with: wiring, sensor positions, calibration
  video/           the camera recordings, only when they were asked for

tags.csv. One row per tag and frame. dx_px, dy_px: movement of the tag's centre from its usual (median)
place, in pixels, to the right and downward in the picture. dx_mm, dy_mm: the same in millimetres, from
the tag's printed size. d<x|y|z>_<frame>_mm: that movement along the axes of the frame the camera is
mounted in. A camera sees movement across its view only. toward_camera_percent is how much larger the
tag looked than usual: movement toward the camera as a share of the distance to the tag.
"""


def export(ds: Dataset, out_folder, fmt: str = "csv", devices=None, start=None, seconds: float | None = None, end=None,
           rate_hz: float | None = None, axes: str = "sensor", notches=None, chunk_s: float | None = None,
           video: str = "tags", tables: bool = True, utc_column: bool = True, testpc_utc_offset_s: float = 0.0,
           dry_run: bool = False):
    """Write the chosen part of a dataset to ``out_folder``. Returns the manifest as a DataFrame.

    ``fmt``: ``"csv"`` (UTF-8 with a byte-order mark, so spreadsheets open it directly; at most a million
    rows per file) or ``"mat"`` (MATLAB 5 files, compressed).
    ``rate_hz``: bring faster sensors down to about this rate (filtered); slower ones stay as they are.
    At the recorded rate a vibration sensor fills a spreadsheet's rows in under a minute.
    ``notches``: frequency bands to remove first, as ``spectral.parse_notches`` reads them.
    ``chunk_s``: length of one file in seconds (default: as long as the format allows).
    """
    import pandas as pd

    from .spectral import parse_notches

    if fmt not in ("csv", "mat"):
        raise ValueError("fmt must be 'csv' or 'mat'")
    if video not in ("tags", "copy", "none"):
        raise ValueError("video must be 'tags', 'copy' or 'none'")
    out = Path(out_folder)
    notches = parse_notches(notches)
    devices = list(devices) if devices else sorted(ds.streams)
    unknown = [d for d in devices if d not in ds.streams]
    if unknown:
        raise KeyError(f"not in this dataset: {unknown}; there are: {sorted(ds.streams)}")
    t_start = as_utc_seconds(start, ds.t0)
    t_end = as_utc_seconds(end, ds.t0) if end is not None else (t_start + seconds if seconds is not None else ds.t1)
    t_end = min(t_end, ds.t1)
    if not dry_run:
        out.mkdir(parents=True, exist_ok=True)
    rows = []
    for device in devices:
        info = ds.streams[device].info
        nominal = float(info["rate_hz"])
        out_rate = nominal / max(int(round(nominal / rate_hz)), 1) if rate_hz and rate_hz < nominal else nominal
        limit = EXCEL_ROWS / out_rate if fmt == "csv" else 50e6 / (out_rate * len(info["channels"]))   # mat: 400 MB of doubles
        piece_s = min(chunk_s or limit, limit)
        unit = info.get("unit", "")
        if dry_run:
            span = max(min(t_end, ds._end(ds.streams[device])) - t_start, 0.0)
            n = int(span * out_rate)
            per_row = (26 if utc_column else 0) + 12 + 12 * len(info["channels"]) if fmt == "csv" else 8 * (1 + len(info["channels"])) * 0.6
            rows.append({"file": f"{device}_*.{fmt}", "device": device, "unit": unit, "rate_hz": out_rate, "rows": n,
                         "files": int(np.ceil(span / piece_s)) if span else 0, "estimated_MB": round(n * per_row / 1e6, 1)})
            continue
        for k, (t, x, rate, part) in enumerate(_sensor_chunks(ds, device, t_start, t_end, piece_s, rate_hz, axes, notches)):
            name = f"{device}_{k:03d}.{fmt}"
            if fmt == "csv":
                _write_csv(out / name, t, x, [f"{c} [{unit}]" if unit else c for c in part.channels], ds.t0, utc_column)
            else:
                _write_mat(out / name, t, x, part, rate, ds.t0, ds.streams[device].node, notches)
            rows.append({"file": name, "device": device, "node": ds.streams[device].node, "unit": unit,
                         "channels": " ".join(part.channels), "axes": part.axes, "rate_hz": round(rate, 4), "rows": len(t),
                         "start_utc": _iso(t[0]), "end_utc": _iso(t[-1]), "start_t_s": round(t[0] - ds.t0, 6),
                         "MB": round((out / name).stat().st_size / 1e6, 3)})
    extra = []
    if tables:
        marks = ds.marks()
        marks = marks[(marks.t_s >= t_start - ds.t0) & (marks.t_s <= t_end - ds.t0)] if len(marks) else marks
        pc = ds.testpc(testpc_utc_offset_s)
        named = [("marks.csv", marks), ("testpc_gpu.csv", pc["gpu"]), ("testpc_perf.csv", pc["perf"])]
        if video == "tags" and ds.videos() and not dry_run:
            named.append(("tags.csv", ds.tags()))
        for name, table in named:
            if len(table) and "t_s" in table and name != "marks.csv":
                table = table[(table.t_s >= t_start - ds.t0) & (table.t_s <= t_end - ds.t0)]
            if not len(table):
                continue
            if dry_run:
                extra.append({"file": name, "rows": len(table)})
                continue
            table = table.copy()
            if "utc" in table:
                table["utc"] = pd.to_datetime(table["utc"]).dt.strftime("%Y-%m-%d %H:%M:%S.%f")
            table.to_csv(out / name, index=False, encoding="utf-8-sig", lineterminator="\r\n")
            extra.append({"file": name, "rows": len(table), "MB": round((out / name).stat().st_size / 1e6, 3)})
    if video == "tags" and ds.videos() and dry_run:
        extra.append({"file": "tags.csv", "rows": None})
    if video == "copy":
        for name, (avi, frames_csv) in ds.videos().items():
            if dry_run:
                extra.append({"file": f"video/{avi.name}", "estimated_MB": round(avi.stat().st_size / 1e6, 1)})
                continue
            (out / "video").mkdir(exist_ok=True)
            for src in (avi, frames_csv):
                shutil.copy2(src, out / "video" / src.name)
            extra.append({"file": f"video/{avi.name}", "MB": round(avi.stat().st_size / 1e6, 1)})
    manifest = pd.DataFrame(rows + extra)
    if dry_run:
        return manifest
    if ds.cfg is not None:
        (out / "config.json").write_text(json.dumps(ds.cfg, indent=1), encoding="utf-8")
    manifest.to_csv(out / "manifest.csv", index=False, encoding="utf-8-sig", lineterminator="\r\n")
    rate_note = (f"Sample rate. Sensors faster than {rate_hz:g} Hz were brought down to about that rate, low-pass filtered\n"
                 f"first; manifest.csv gives each file's exact rate.\n") if rate_hz else ""
    notch_note = ("Removed bands. These frequency bands were filtered out before writing: "
                  + ", ".join(f"{lo:g} to {hi:g} Hz" for lo, hi in notches) + ".\n") if notches else ""
    format_note = ("CSV files are UTF-8 with commas; each holds at most a million rows so that a spreadsheet can open it.\n"
                   if fmt == "csv" else
                   "MAT files hold: t_s (column), data (rows are samples, columns are channels), channels (names),\n"
                   "unit, rate_hz, axes, device, node, utc_start, utc_of_t_s_zero. Load with load('name.mat').\n")
    text = README.format(zero=_iso(ds.t0), ext=fmt, axes=axes, rate_note=rate_note, notch_note=notch_note, format_note=format_note)
    if ds.simulated:
        text = "SIMULATED DATA: this session was recorded in practice mode, from simulated sensors.\n\n" + text
    (out / "README.txt").write_text(text, encoding="utf-8")
    return manifest


def around_marks(ds: Dataset, before_s: float = 5.0, after_s: float = 10.0, level: str | None = None, source: str | None = None,
                 contains: str | None = None) -> list[tuple[float, float, str]]:
    """Time windows around the session's marks, for ``export_batch``: (start in s, length in s, name).
    Windows that overlap are joined. ``level``, ``source`` and ``contains`` choose which marks count."""
    marks = ds.marks()
    if level:
        marks = marks[marks.level == level]
    if source:
        marks = marks[marks.source == source]
    if contains:
        marks = marks[marks.text.str.contains(contains, case=False, regex=False)]
    spans = []
    for t in sorted(marks.t_s):
        lo, hi = max(t - before_s, 0.0), min(t + after_s, ds.duration_s)
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], hi)
        elif hi > lo:
            spans.append([lo, hi])
    return [(lo, hi - lo, f"window_{k + 1:02d}_at_{int(lo)}s") for k, (lo, hi) in enumerate(spans)]


def export_batch(ds: Dataset, out_folder, windows, **options):
    """Several stretches of one dataset, each into its own subfolder. ``windows``: (start, seconds) or
    (start, seconds, name) for each. Returns one manifest with a ``window`` column."""
    import pandas as pd

    out, tables = Path(out_folder), []
    for k, window in enumerate(windows):
        start, seconds = window[0], window[1]
        name = window[2] if len(window) > 2 else f"window_{k + 1:02d}"
        manifest = export(ds, out / name, start=start, seconds=seconds, **options)
        manifest.insert(0, "window", name)
        tables.append(manifest)
    return pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()
