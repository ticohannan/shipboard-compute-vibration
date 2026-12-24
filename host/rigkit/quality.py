# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Is this recording usable? A check of a session folder that gives a verdict and the reasons for it.

    q = quality.check(sess.folder)            # or a Dataset
    q.verdict                                 # "pass", "pass with warnings" or "fail"
    q.findings                                # what was found, worst first
    q.sensors, q.clocks, q.files, q.cameras   # the tables behind it
    q.save(sess.folder)                       # quality.json and quality.html in the session folder

What is looked at, per sensor: how much of the session it covers, gaps (block numbering, the loggers'
own lost-sample flags, time jumps), the sample rate the sensor really ran at, samples at the end of
its range, stretches where the reading does not change, isolated spikes, the level it sat at, and for
accelerometers whether the mean comes to 1 g. Per logger: whether its files are whole and how well
its clock was tied to UTC. Also the test PC's load jobs, the cameras' frame timing and the session's
error marks.

Without ``thorough=True`` the sample checks look at up to ``max_chunks`` stretches of ``chunk_s``
spread evenly over each sensor's record, which takes seconds on a record of hours; the block and
clock checks always cover everything. The limits are assumed starting values (``LIMITS``), not
requirements taken from a standard: set them for the measurement at hand, per call or as
``experiment.quality_limits`` in the configuration.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .dataset import Dataset
from .runfile import FLAG_LOST, FLAG_READ_ERROR

LIMITS = {                          # all assumed
    "coverage_warn": 0.98,          # share of the session a sensor should cover
    "coverage_fail": 0.80,
    "lost_s_warn": 0.0,             # any lost time is worth a line
    "lost_share_fail": 0.01,        # more than this share of the record lost
    "rate_error_warn": 0.03,        # sensor's own rate against the nominal one (its oscillator's tolerance)
    "clip_warn": 0.0,               # share of samples at the end of the range
    "clip_fail": 1e-3,
    "flat_s_fail": 1.0,             # a reading that does not change for this long (sensors of 50 Hz and more)
    "spike_sigma": 25.0,            # a single sample this many robust standard deviations out
    "spike_share_warn": 1e-5,
    "gravity_g": (0.9, 1.1),        # an accelerometer's mean magnitude, in g
    "clock_residual_us_warn": 200.0,   # scatter of what the clock is built from (time marks, or PPS edges) about it
    "clock_residual_us_fail": 2000.0,
    "mark_offset_us_warn": 2000.0,     # time marks against the PPS seconds: twice the largest send delay assumed
    "pps_missing_share_warn": 0.05,    # share of the seconds in a record without a usable PPS edge
    "pps_rejected_share_warn": 0.01,   # share of the captured edges that were not PPS edges
    "frame_gap_s_warn": 0.5,        # a camera that delivered nothing for this long
}
_ORDER = {"fail": 0, "warning": 1, "info": 2}


def _longest_run(same: np.ndarray) -> int:
    """Longest run of True along axis 0, the largest over the columns."""
    best = 0
    for col in same.T:
        if not col.any():
            continue
        edges = np.diff(np.concatenate([[0], col.view(np.int8), [0]]))
        best = max(best, int((np.nonzero(edges == -1)[0] - np.nonzero(edges == 1)[0]).max()))
    return best


def sensor_quality(ds: Dataset, device: str, thorough: bool = False, chunk_s: float = 5.0, max_chunks: int = 24,
                   limits: dict | None = None) -> dict:
    lim = {**LIMITS, **(limits or {})}
    s = ds.streams[device]
    info, b, utc = s.info, s.blocks, s.utc
    rate, sample_bytes = float(info["rate_hz"]), s.sample_bytes
    row = {"device": device, "node": s.node, "unit": info.get("unit", ""), "nominal_rate_hz": rate, "files": len(s.pieces)}
    if not len(b):
        return {**row, "samples": 0, "findings": [("fail", "no samples recorded")]}
    n = b[:, 2] // sample_bytes
    findings = []
    # ---- blocks: coverage, gaps, rate -----------------------------------------------------------------
    dt, step = np.diff(utc), np.diff(utc) / np.maximum(n[:-1], 1)
    same_piece = b[1:, 5] == b[:-1, 5]
    gap = (step > 2.0 / rate) | (same_piece & ((b[1:, 4] != b[:-1, 4] + 1) | (b[1:, 3] & FLAG_LOST > 0) | (step < 0.5 / rate)))
    lost_s = float(np.maximum(dt[gap] - n[:-1][gap] / rate, 0).sum())
    good = step[~gap]
    measured = 1.0 / float(np.median(good)) if len(good) else rate
    recorded_s = float(n.sum()) / measured
    span = ds.duration_s or recorded_s
    row.update({"samples": int(n.sum()), "start_s": float(utc[0] - ds.t0), "end_s": float(ds._end(s) - ds.t0),
                "coverage": min(recorded_s / span, 1.0) if span else 1.0, "gaps": int(gap.sum()), "lost_s": lost_s,
                "longest_gap_s": float(np.maximum(dt[gap] - n[:-1][gap] / rate, 0).max()) if gap.any() else 0.0,
                "blocks_flagged_lost": int((b[:, 3] & FLAG_LOST > 0).sum()),
                "blocks_read_error": int((b[:, 3] & FLAG_READ_ERROR > 0).sum()),
                "measured_rate_hz": measured, "rate_error": measured / rate - 1.0})
    if row["coverage"] < lim["coverage_fail"]:
        findings.append(("fail", f"covers {100 * row['coverage']:.1f} % of the session"))
    elif row["coverage"] < lim["coverage_warn"]:
        findings.append(("warning", f"covers {100 * row['coverage']:.1f} % of the session"))
    if lost_s > lim["lost_share_fail"] * max(recorded_s, 1e-9):
        findings.append(("fail", f"{row['gaps']} gap{'' if row['gaps'] == 1 else 's'}, {lost_s:.3f} s lost ({100 * lost_s / recorded_s:.2f} % of its record)"))
    elif row["gaps"] and lost_s >= lim["lost_s_warn"]:
        findings.append(("warning", f"{row['gaps']} gap{'' if row['gaps'] == 1 else 's'}, {lost_s:.3f} s lost, the longest {row['longest_gap_s']:.3f} s"))
    if row["blocks_read_error"]:
        findings.append(("warning", f"{row['blocks_read_error']} blocks flagged with a sensor read error"))
    if abs(row["rate_error"]) > lim["rate_error_warn"]:
        findings.append(("warning", f"ran at {measured:.2f} Hz, {100 * row['rate_error']:+.1f} % off the nominal {rate:g} Hz"))
    # ---- samples ----------------------------------------------------------------------------------------
    t_first, t_last = float(utc[0]), float(ds._end(s))
    chunk = min(chunk_s, max(t_last - t_first, 1e-3))
    count = max(int(np.ceil((t_last - t_first) / chunk)), 1)
    starts = t_first + chunk * (np.arange(count) if thorough or count <= max_chunks
                                else np.unique(np.linspace(0, count - 1, max_chunks).round()))
    dtype = np.dtype(info["dtype"])
    full_scale = float(np.iinfo(dtype).max) * float(info.get("scale", 1.0)) if dtype.kind in "iu" else None
    total = clipped = spikes = flat = 0
    lo = hi = ssum = ssq = None
    for t in starts:
        x = ds.read(device, start=t, seconds=chunk, calibrate=False).data
        if not len(x):
            continue
        total += len(x)
        lo = x.min(axis=0) if lo is None else np.minimum(lo, x.min(axis=0))
        hi = x.max(axis=0) if hi is None else np.maximum(hi, x.max(axis=0))
        ssum = x.sum(axis=0) if ssum is None else ssum + x.sum(axis=0)
        ssq = (x * x).sum(axis=0) if ssq is None else ssq + (x * x).sum(axis=0)
        if full_scale:
            clipped += int((np.abs(x) >= 0.999 * full_scale).any(axis=1).sum())
        if rate >= 50 and len(x) > 2:
            flat = max(flat, _longest_run(np.diff(x, axis=0) == 0) + 1)
        med = np.median(x, axis=0)
        mad = 1.4826 * np.median(np.abs(x - med), axis=0)
        if (mad > 0).any() and len(x) > 2:
            # A spike is one sample far out between two that sit at the usual level: a real shock, even a
            # short one, takes its neighbours along.
            dev = np.abs(x - med)[:, mad > 0]
            out, near = dev > lim["spike_sigma"] * mad[mad > 0], dev < lim["spike_sigma"] / 5 * mad[mad > 0]
            spikes += int((out[1:-1] & near[:-2] & near[2:]).any(axis=1).sum())
    if not total:
        return {**row, "findings": findings + [("fail", "no samples could be read")]}
    mean = ssum / total
    rms = np.sqrt(np.maximum(ssq / total - mean**2, 0))
    row.update({"checked_share": min(total / max(int(n.sum()), 1), 1.0), "mean": [float(v) for v in mean],
                "rms": [float(v) for v in rms], "min": [float(v) for v in lo], "max": [float(v) for v in hi],
                "full_scale": full_scale, "clipped_share": clipped / total, "longest_flat_s": flat / rate if flat > 1 else 0.0,
                "spike_share": spikes / total})
    if row["clipped_share"] > lim["clip_fail"]:
        findings.append(("fail", f"{100 * row['clipped_share']:.3f} % of samples at the end of the range (\u00b1{full_scale:g} {row['unit']})"))
    elif row["clipped_share"] > lim["clip_warn"]:
        findings.append(("warning", f"{clipped} samples at the end of the range (\u00b1{full_scale:g} {row['unit']})"))
    if (rms == 0).all():
        findings.append(("fail", "the reading never changes (dead, stuck or disconnected)"))
    elif row["longest_flat_s"] >= lim["flat_s_fail"]:
        findings.append(("fail", f"a channel does not change for {row['longest_flat_s']:.2f} s"))
    elif (rms == 0).any():
        dead = [c for c, v in zip(info["channels"], rms) if v == 0]
        findings.append(("fail", f"channel {', '.join(dead)} never changes"))
    if row["spike_share"] > lim["spike_share_warn"]:
        findings.append(("warning", f"{spikes} isolated spikes beyond {lim['spike_sigma']:g} robust standard deviations"))
    if row["unit"] == "g" and len(mean) >= 3:
        g = float(np.linalg.norm(mean[:3]))
        row["mean_magnitude_g"] = g
        if not lim["gravity_g"][0] <= g <= lim["gravity_g"][1]:
            findings.append(("warning", f"mean acceleration is {g:.3f} g, not about 1 g (scale, range setting or a fault)"))
    row["findings"] = findings
    return row


class Quality:
    def __init__(self, ds: Dataset, sensors, clocks, files, cameras, testpc: dict, marks: dict, findings: list, thorough: bool):
        self.ds, self.sensors, self.clocks, self.files, self.cameras = ds, sensors, clocks, files, cameras
        self.testpc, self.marks, self.thorough = testpc, marks, thorough
        self.findings = sorted(findings, key=lambda f: _ORDER[f["level"]])

    @property
    def verdict(self) -> str:
        levels = {f["level"] for f in self.findings}
        return "fail" if "fail" in levels else "pass with warnings" if "warning" in levels else "pass"

    def summary(self) -> dict:
        return {"verdict": self.verdict, "simulated": self.ds.simulated, "duration_s": self.ds.duration_s,
                "sensors": len(self.sensors), "thorough": self.thorough,
                "fail": sum(f["level"] == "fail" for f in self.findings),
                "warning": sum(f["level"] == "warning" for f in self.findings), "findings": self.findings,
                "testpc": self.testpc, "marks": self.marks}

    def table(self):
        """The findings as a table, worst first."""
        import pandas as pd

        return pd.DataFrame(self.findings, columns=["level", "subject", "text"])

    def save(self, folder=None) -> Path:
        """Write ``quality.json`` (the summary and every table) and ``quality.html`` into the session folder."""
        from . import report

        folder = Path(folder or self.ds.folder)
        tables = {name: json.loads(getattr(self, name).to_json(orient="records"))
                  for name in ("sensors", "clocks", "files", "cameras")}
        (folder / "quality.json").write_text(json.dumps({**self.summary(), **tables}, indent=1, default=str), encoding="utf-8")
        path = folder / "quality.html"
        path.write_text(report.page("Recording quality: " + folder.name, report.quality_sections(self),
                                    simulated=self.ds.simulated), encoding="utf-8")
        return path


def check(source, thorough: bool = False, limits: dict | None = None, chunk_s: float = 5.0, max_chunks: int = 24) -> Quality:
    """Check a session folder (or a Dataset). See the module text for what is looked at."""
    import pandas as pd

    from . import offload

    ds = source if isinstance(source, Dataset) else Dataset(source)
    # the experiment's own limits (experiment.quality_limits in the configuration) over the defaults, the call's over both
    lim = {**LIMITS, **((ds.cfg or {}).get("experiment", {}).get("quality_limits") or {}), **(limits or {})}
    findings = [{"level": "fail", "subject": "files", "text": p} for p in ds.problems if "time marks" not in p]
    if not ds.streams:
        findings.append({"level": "fail", "subject": "files", "text": "no run files found in the folder"})
    # ---- sensors ------------------------------------------------------------------------------------------
    rows = []
    for device in sorted(ds.streams):
        row = sensor_quality(ds, device, thorough, chunk_s, max_chunks, lim)
        findings += [{"level": lv, "subject": device, "text": text} for lv, text in row.pop("findings")]
        row["state"] = min((f["level"] for f in findings if f["subject"] == device), key=_ORDER.get, default="ok")
        rows.append(row)
    sensors = pd.DataFrame(rows)
    expected = {d for d, v in (ds.cfg or {}).get("devices", {}).items() if isinstance(v, dict) and v.get("part")}
    if ds.cfg and ds.streams:
        try:
            from .library import Library
            from .live import SENSOR_KINDS

            lib = Library()
            expected = {d for d in expected if lib.part(ds.cfg["devices"][d]["part"])["kind"] in SENSOR_KINDS}
            for d in sorted(expected - set(ds.streams)):
                findings.append({"level": "fail", "subject": d, "text": "in the configuration, but no data from it in the folder"})
        except (KeyError, ValueError, OSError):
            pass
    # ---- clocks ---------------------------------------------------------------------------------------------
    clocks = pd.DataFrame(ds.clocks)
    with_pps = {dev.get("node") for dev in ((ds.cfg or {}).get("devices") or {}).values() if dev.get("part") == "pps_input"}
    for c in ds.clocks:
        who = c["node"] + (f" (after restart {c['resumed']})" if c["resumed"] else "")
        if c.get("source") == "pps":
            seconds = max(c["edges_used"] + c["seconds_missing"], 1)
            if c["seconds_missing"] / seconds > lim["pps_missing_share_warn"]:
                findings.append({"level": "warning", "subject": c["node"], "text": f"{who}: no usable PPS edge in {c['seconds_missing']} "
                                 f"of {seconds} seconds; the clock bridges those in a straight line"})
            if c["edges_rejected"] / max(c["pps_edges"], 1) > lim["pps_rejected_share_warn"]:
                findings.append({"level": "warning", "subject": c["node"], "text": f"{who}: {c['edges_rejected']} of {c['pps_edges']} "
                                 f"edges on the PPS input were not PPS edges (noise on the wire?)"})
            if c.get("mark_offset_us") is not None and abs(c["mark_offset_us"]) > lim["mark_offset_us_warn"]:
                findings.append({"level": "warning", "subject": c["node"], "text": f"{who}: the time marks are {c['mark_offset_us']:+.0f} "
                                 f"\u00b5s from the PPS seconds, more than a send delay explains; what the sender of the marks "
                                 f"timed itself (its sensors, the cameras) is off against this logger by that much"})
        elif c["node"] in with_pps:
            findings.append({"level": "warning", "subject": c["node"], "text": f"{who}: a PPS input is configured but "
                             f"{c.get('pps_edges', 0)} edges were recorded; its clock rests on the time marks alone"})
        if c["time_marks"] < 2:
            findings.append({"level": "fail", "subject": c["node"], "text": f"{who}: {c['time_marks']} time marks, so its "
                             f"clock could not be tied to UTC; its times are a guess"})
        elif c["residual_rms_us"] > lim["clock_residual_us_fail"] or c["residual_rms_us"] > lim["clock_residual_us_warn"]:
            what = "PPS edges scatter" if c.get("source") == "pps" else "time marks scatter"
            level = "fail" if c["residual_rms_us"] > lim["clock_residual_us_fail"] else "warning"
            findings.append({"level": level, "subject": c["node"], "text": f"{who}: {what} {c['residual_rms_us']:.0f} \u00b5s rms about the fit"})
        if c["resumed"]:
            findings.append({"level": "warning", "subject": c["node"], "text": f"{c['node']} restarted during the run (restart {c['resumed']}); "
                             f"the record has a hole there"})
    # ---- files ----------------------------------------------------------------------------------------------
    listed = {Path(p).name: f for f in offload._load(ds.folder)["files"] for p in f["copies"][:1]}
    rows = []
    for path in sorted(ds.folder.rglob("*.rkr")):
        entry = listed.get(path.name)
        result = (entry or {}).get("run_file") or offload.check_run_file(path)
        rows.append({"file": path.name, "node": result.get("node"), "size": path.stat().st_size, "sound": result["sound"],
                     "complete": result["complete"], "offload_entry": entry is not None,
                     "copies_ok": bool(entry and all(entry["copies_ok"])), "problems": "; ".join(result["problems"])})
        if not result["sound"]:
            findings.append({"level": "fail", "subject": path.name, "text": "; ".join(result["problems"])})
        elif not result["complete"]:
            findings.append({"level": "warning", "subject": path.name, "text": "no end block: the recording was cut short"})
        if entry and not all(entry["copies_ok"]):
            findings.append({"level": "fail", "subject": path.name, "text": "a copy differed from its source when it was offloaded"})
    files = pd.DataFrame(rows, columns=["file", "node", "size", "sound", "complete", "offload_entry", "copies_ok", "problems"])
    if len(files) and not files.offload_entry.all():
        findings.append({"level": "info", "subject": "files", "text": f"{int((~files.offload_entry).sum())} run files are not "
                         f"entered in offload.json (copied by hand): no SHA-256 on record for them"})
    # ---- cameras --------------------------------------------------------------------------------------------
    rows = []
    for name, (video, frames_csv) in ds.videos().items():
        t = pd.read_csv(frames_csv)["utc_ns"].to_numpy(dtype="float64") / 1e9
        gaps = np.diff(t) if len(t) > 1 else np.zeros(0)
        row = {"camera": name, "frames": len(t), "start_s": float(t[0] - ds.t0) if len(t) else None,
               "seconds": float(t[-1] - t[0]) if len(t) > 1 else 0.0,
               "fps": float((len(t) - 1) / (t[-1] - t[0])) if len(t) > 1 and t[-1] > t[0] else 0.0,
               "longest_gap_s": float(gaps.max()) if len(gaps) else 0.0, "size": video.stat().st_size}
        rows.append(row)
        if not len(t):
            findings.append({"level": "fail", "subject": name, "text": "video file without frames"})
        elif row["longest_gap_s"] > lim["frame_gap_s_warn"]:
            findings.append({"level": "warning", "subject": name, "text": f"no frame for {row['longest_gap_s']:.2f} s at one point"})
    cameras = pd.DataFrame(rows, columns=["camera", "frames", "start_s", "seconds", "fps", "longest_gap_s", "size"])
    # ---- test PC and marks ----------------------------------------------------------------------------------
    from . import burst, replay

    testpc = {}
    for path in replay.find_sources(ds.folder)["jobs"]:
        _header, jobs = burst.read_results(path)
        if len(jobs):
            counts = jobs.outcome.value_counts().to_dict()
            for k, v in counts.items():
                testpc[k] = testpc.get(k, 0) + int(v)
    bad = {k: v for k, v in testpc.items() if k != "ok"}
    if bad:
        findings.append({"level": "info", "subject": "test PC", "text": "load jobs that did not end as ok: "
                         + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in sorted(bad.items()))})
    marks = ds.marks()
    counts = {lv: int((marks.level == lv).sum()) for lv in ("error", "warning", "note")} if len(marks) else {}
    if counts.get("error"):
        findings.append({"level": "info", "subject": "marks", "text": f"{counts['error']} error marks on the session's record"})
    return Quality(ds, sensors, clocks, files, cameras, testpc, counts, findings, thorough)
