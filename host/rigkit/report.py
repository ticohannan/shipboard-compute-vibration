# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""One self-contained page about a recorded session, for the record and for people who were not there.

    path = report.session_report(sess.folder)          # writes <session>/report.html

The page is a single HTML file with its pictures inside it (no outside resources), so it can be mailed
or archived on its own. It holds: the verdict of the quality check and its findings, what was recorded
and when, level against time for every sensor with the session's marks, averaged spectra of the
vibration sensors, the slow motion of the platform, the test PC's load jobs and their errors against
vibration level, the operator's log, and the tables behind all of it. Every picture has its numbers in
a table next to it. A session of simulated data says so across the top.
"""

from __future__ import annotations

import base64
import html
import io
import json
from pathlib import Path

import numpy as np

SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]      # fixed order, light surface
INK, INK2, GRID = "#191919", "#666666", "#e7e7e7"
STATUS = {"fail": ("#dc3c3d", "\u2716", "fail"), "warning": ("#b07800", "\u25b2", "warning"), "info": ("#666666", "\u25c6", "note"),
          "ok": ("#008a17", "\u25cf", "ok"), "pass": ("#008a17", "\u25cf", "pass"),
          "pass with warnings": ("#b07800", "\u25b2", "pass with warnings")}
MARK = {"note": "#9c9c9c", "warning": "#b07800", "error": "#dc3c3d"}

CSS = """
body{margin:0;background:#f9f9f9;color:#191919;font:14px/1.45 system-ui,"Segoe UI",sans-serif}
main{max-width:1100px;margin:0 auto;padding:20px 24px 60px}
h1{font-size:22px;margin:0 0 4px} h2{font-size:16px;margin:32px 0 8px;padding-top:12px;border-top:1px solid #e7e7e7}
p{margin:6px 0} .sub{color:#666} .sim{background:#fff4d6;border:1px solid #f2a600;border-radius:8px;padding:8px 12px;margin:12px 0;font-weight:600}
.card{background:#fff;border:1px solid rgba(11,11,11,.1);border-radius:10px;padding:12px 14px;margin:10px 0;overflow-x:auto}
table{border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums} th,td{padding:3px 10px;text-align:right;border-bottom:1px solid #efefef;white-space:nowrap}
th{color:#666;font-weight:600} td.l,th.l{text-align:left;white-space:normal} img{max-width:100%;height:auto;display:block}
.verdict{font-size:20px;font-weight:600;display:flex;gap:10px;align-items:center} .tiles{display:flex;flex-wrap:wrap;gap:10px}
.tile{background:#fff;border:1px solid rgba(11,11,11,.1);border-radius:10px;padding:10px 14px;min-width:150px}
.tile b{display:block;font-size:22px;font-weight:600} .tile span{color:#666;font-size:12px}
details{margin:8px 0} summary{cursor:pointer;color:#666}
"""


def esc(value) -> str:
    return html.escape("" if value is None else str(value))


def status(level: str) -> str:
    colour, icon, label = STATUS.get(level, STATUS["info"])
    return f'<span style="white-space:nowrap"><span style="color:{colour}">{icon}</span> {esc(label)}</span>'


def _cell(value, fmt=None) -> str:
    if value is None or (isinstance(value, float) and not np.isfinite(value)):
        return "\u2013"
    if fmt:
        return fmt(value) if callable(fmt) else format(value, fmt)
    if isinstance(value, (bool, np.bool_)):
        return "yes" if value else "no"
    if isinstance(value, (float, np.floating)):
        return f"{value:.4g}"
    if isinstance(value, (list, tuple, np.ndarray)):
        return ", ".join(_cell(v) for v in value)
    return esc(value)


def table_html(frame, columns: dict | None = None, formats: dict | None = None, max_rows: int = 300, raw=()) -> str:
    """A DataFrame as an HTML table. ``columns`` maps column -> heading (and picks and orders them);
    ``formats`` maps column -> format text or function; columns named in ``raw`` hold ready HTML."""
    if frame is None or not len(frame):
        return '<p class="sub">Nothing to list.</p>'
    columns = columns or {c: c for c in frame.columns}
    formats = formats or {}
    from pandas.api.types import is_bool_dtype, is_numeric_dtype

    text = {c for c in columns if not is_numeric_dtype(frame[c]) or is_bool_dtype(frame[c])}
    head = "".join(f'<th class="{"l" if c in text else ""}">{esc(h)}</th>' for c, h in columns.items())
    rows = []
    for _, row in frame.head(max_rows).iterrows():
        rows.append("<tr>" + "".join(
            f'<td class="{"l" if c in text else ""}">{row[c] if c in raw else _cell(row[c], formats.get(c))}</td>' for c in columns) + "</tr>")
    more = f'<p class="sub">{len(frame) - max_rows} more rows not shown.</p>' if len(frame) > max_rows else ""
    return f"<table><tr>{head}</tr>{''.join(rows)}</table>{more}"


def new_figure(rows: int = 1, height: float = 2.6, width: float = 10.5, **kw):
    """A matplotlib figure drawn off screen, styled for the report: (figure, list of axes)."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    fig = Figure(figsize=(width, height * rows), dpi=110, facecolor="white")
    FigureCanvasAgg(fig)
    axes = np.atleast_1d(fig.subplots(rows, 1, **kw)).tolist()
    for ax in axes:
        ax.grid(color=GRID, lw=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color("#c2c2c2")
        ax.tick_params(colors=INK2, labelsize=9)
    return fig, axes


def figure_html(fig, alt: str) -> str:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor="white")
    return f'<img alt="{esc(alt)}" src="data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}">'


def page(title: str, sections: list, simulated: bool = False, subtitle: str = "") -> str:
    """``sections`` is a list of (heading, html) pairs; a heading of "" continues without one."""
    body = [f"<h1>{esc(title)}</h1>", f'<p class="sub">{esc(subtitle)}</p>' if subtitle else ""]
    if simulated:
        body.append('<div class="sim">\u26a0 SIMULATED DATA: made by the practice mode, not measured.</div>')
    for heading, content in sections:
        body.append((f"<h2>{esc(heading)}</h2>" if heading else "") + content)
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)}</title><style>{CSS}</style></head><body><main>{''.join(body)}</main></body></html>")


# ---- the quality check as page sections -----------------------------------------------------------------------
def quality_sections(q) -> list:
    import pandas as pd

    colour, icon, label = STATUS[q.verdict]
    fails, warns = sum(f["level"] == "fail" for f in q.findings), sum(f["level"] == "warning" for f in q.findings)
    scope = "every sample" if q.thorough else "block structure and clocks in full; samples in stretches spread over the record"
    head = (f'<div class="card"><div class="verdict"><span style="color:{colour}">{icon}</span> Recording quality: {esc(label)}</div>'
            f'<p class="sub">{fails} failed check{"" if fails == 1 else "s"}, {warns} warning{"" if warns == 1 else "s"}. Checked: {scope}. The limits are assumed starting values.</p></div>')
    found = pd.DataFrame(q.findings, columns=["level", "subject", "text"])
    found["level"] = [status(lv) for lv in found["level"]]
    sections = [("Recording quality", head + '<div class="card">' + table_html(
        found, {"level": "", "subject": "What", "text": "Finding"}, raw=("level",)) + "</div>")]
    if len(q.sensors):
        s = q.sensors.copy()
        s["state"] = [status(v) for v in s["state"]]
        pct = lambda v: f"{100 * v:.2f} %"                                  # noqa: E731
        sections.append(("Sensors", '<div class="card">' + table_html(s, {
            "state": "", "device": "Sensor", "node": "Logger", "samples": "Samples", "coverage": "Covers", "gaps": "Gaps",
            "lost_s": "Lost (s)", "measured_rate_hz": "Rate (Hz)", "rate_error": "Rate error", "clipped_share": "At range end",
            "longest_flat_s": "Longest flat (s)", "rms": "RMS per channel", "unit": "Unit"},
            {"samples": ",d", "coverage": pct, "rate_error": lambda v: f"{100 * v:+.3f} %", "clipped_share": pct,
             "lost_s": ".3f", "measured_rate_hz": ".2f", "longest_flat_s": ".2f"}, raw=("state",)) + "</div>"))
    if len(q.clocks):
        have = lambda names: {c: h for c, h in names.items() if c in q.clocks.columns and q.clocks[c].notna().any()}  # noqa: E731
        html = table_html(q.clocks, have({
            "node": "Logger", "resumed": "Restart", "files": "Files", "source": "Clock from", "time_marks": "Time marks",
            "pps_edges": "PPS edges", "span_s": "Over (s)", "rate_error_ppm": "Clock rate error (ppm)",
            "residual_rms_us": "Scatter rms (\u00b5s)", "residual_max_us": "Scatter max (\u00b5s)"}),
            {"span_s": ".1f", "rate_error_ppm": "+.2f", "residual_rms_us": ".1f", "residual_max_us": ".1f", "pps_edges": ",d"})
        html += ('<p class="sub">Clock from "pps": built on the GPS pulse-per-second edges the logger recorded; the time marks only '
                 'say which second each edge is. Clock from "marks": one straight line through the time marks. Scatter: of the edges, '
                 'or of the marks, about that clock.</p>')
        if "source" in q.clocks.columns and (q.clocks.source == "pps").any():
            html += table_html(q.clocks[q.clocks.source == "pps"], have({
                "node": "Logger", "resumed": "Restart", "edges_used": "Edges used", "edges_rejected": "Edges rejected",
                "seconds_missing": "Seconds without an edge", "wander_rms_us": "Off a straight line, rms (\u00b5s)",
                "mark_offset_us": "Time marks against PPS (\u00b5s)", "mark_jitter_us": "Their jitter (\u00b5s)"}),
                {"wander_rms_us": ".1f", "mark_offset_us": "+.1f", "mark_jitter_us": ".1f", "seconds_missing": ".0f",
                 "edges_used": ".0f", "edges_rejected": ".0f"})
            html += ('<p class="sub">Off a straight line: the error one line through the whole record would have made. Time marks '
                     'against PPS: negative when the marks are late.</p>')
        sections.append(("Clocks", '<div class="card">' + html + "</div>"))
    if len(q.files):
        sections.append(("Files", '<div class="card">' + table_html(q.files, {
            "file": "File", "node": "Logger", "size": "Bytes", "sound": "Blocks sound", "complete": "End block",
            "offload_entry": "In offload record", "copies_ok": "Copies verified", "problems": "Problems"}, {"size": ",d"}) + "</div>"))
    if len(q.cameras):
        sections.append(("Cameras", '<div class="card">' + table_html(q.cameras, {
            "camera": "Camera", "frames": "Frames", "seconds": "Seconds", "fps": "Frames per s", "longest_gap_s": "Longest gap (s)",
            "size": "Bytes"}, {"frames": ",d", "seconds": ".1f", "fps": ".2f", "longest_gap_s": ".3f", "size": ",d"}) + "</div>"))
    return sections


# ---- the session report ---------------------------------------------------------------------------------------
def _mark_lines(ax, marks, t_max: float) -> None:
    for m in marks.itertuples():
        if 0 <= m.t_s <= t_max and m.level in ("warning", "error"):
            ax.axvline(m.t_s, color=MARK[m.level], lw=0.8, alpha=0.7, zorder=1)


def _levels(ds, device: str, points: int, sample_s: float, reading: bool = False):
    """(times, value per time): RMS about the mean of short samples spread over the record; with ``reading``
    (temperatures, currents) the mean of each sample instead."""
    s = ds.streams[device]
    rate = float(s.info["rate_hz"])
    if rate < 5:
        part = ds.read(device)
        return part.seconds, part.data.mean(axis=1), "mean"
    if reading:
        part = ds.read(device)
        n = max(len(part) // points, 1)
        m = (len(part) // n) * n
        return part.seconds[:m:n], part.data[:m, 0].reshape(-1, n).mean(axis=1), "mean"
    first, last = float(s.utc[0]), ds._end(s)
    times = np.linspace(first, max(last - sample_s, first), min(points, max(int((last - first) / sample_s), 1)))
    out = []
    for t in times:
        x = ds.read(device, start=t, seconds=sample_s).data[:, :3]
        out.append(np.sqrt((x.std(axis=0) ** 2).sum()) if len(x) > 4 else np.nan)
    return times - ds.t0, np.array(out), "rms"


def session_report(folder, path=None, thorough: bool = False, title: str | None = None, points: int = 240,
                   sample_s: float = 0.5, quality_result=None) -> Path:
    """Write the session's report (see the module text). Returns the path of the HTML file."""
    import pandas as pd

    from . import analysis, burst, quality, replay, spectral
    from .dataset import Dataset

    folder = Path(folder)
    ds = Dataset(folder)
    q = quality_result or quality.check(ds, thorough=thorough)
    marks = ds.marks()
    cfg = ds.cfg or {}
    kinds = {}
    try:
        from .library import Library

        lib = Library()
        kinds = {d: lib.part(v["part"])["kind"] for d, v in cfg.get("devices", {}).items() if isinstance(v, dict) and v.get("part")}
    except (KeyError, ValueError, OSError):
        pass
    start = pd.to_datetime(ds.t0, unit="s", utc=True)
    hours = ds.duration_s / 3600
    tiles = [(f"{hours:.2f} h" if hours >= 1 else f"{ds.duration_s / 60:.1f} min", "recorded"),
             (str(len(ds.streams)), "sensors"), (str(len(ds.clocks)), "logger records"),
             (str(q.marks.get("error", 0)), "error marks"), (str(sum(v for k, v in q.testpc.items())) if q.testpc else "\u2013", "load jobs"),
             (str(sum(v for k, v in q.testpc.items() if k != "ok")) if q.testpc else "\u2013", "jobs not ok")]
    sections = [("", '<div class="tiles">' + "".join(f'<div class="tile"><b>{esc(v)}</b><span>{esc(k)}</span></div>' for v, k in tiles) + "</div>")]
    sections += quality_sections(q)[:1]

    # ---- level against time, one panel per kind of sensor (each has its own unit) -----------------------------
    groups: dict[str, list[str]] = {}
    for d in sorted(ds.streams):
        groups.setdefault(kinds.get(d, "other"), []).append(d)
    order = [k for k in ("accelerometer", "imu", "microphone", "current", "temperature", "other") if k in groups]
    if order:
        fig, axes = new_figure(len(order), height=2.1, sharex=True)
        rows = []
        for ax, kind in zip(axes, order):
            for k, d in enumerate(groups[kind][:6]):
                t, v, what = _levels(ds, d, points, sample_s, reading=kind in ("temperature", "current"))
                unit = ds.streams[d].info.get("unit", "")
                ax.plot(t, v, color=SERIES[k], lw=1.6, label=d)
                rows.append({"sensor": d, "kind": kind, "shown": f"{what} ({unit})", "lowest": float(np.nanmin(v)) if len(v) else np.nan,
                             "median": float(np.nanmedian(v)) if len(v) else np.nan, "highest": float(np.nanmax(v)) if len(v) else np.nan})
            _mark_lines(ax, marks, ds.duration_s)
            if what == "rms":
                ax.set_yscale("log")                 # levels span decades; a fault must not flatten the rest
            ax.set_ylabel(f"{kind}\n{what} ({unit})", color=INK2, fontsize=9)
            ax.legend(loc="upper left", ncols=6, fontsize=8, frameon=False)
        axes[-1].set_xlabel("seconds from the first sample", color=INK2, fontsize=9)
        axes[-1].set_xlim(0, max(ds.duration_s, 1e-3))
        note = ('<p class="sub">RMS about the mean of the first three channels together, from short samples spread over the record; '
                "temperatures and currents show their reading. Level axes are logarithmic. Vertical lines: warning and error marks.</p>")
        sections.append(("Level against time", '<div class="card">' + figure_html(fig, "Level of every sensor against time") + note
                         + "<details><summary>The numbers</summary>" + table_html(pd.DataFrame(rows)) + "</details></div>"))

    # ---- averaged spectra of the vibration sensors ----------------------------------------------------------------
    vib = groups.get("accelerometer", [])[:6]
    if vib:
        fig, axes = new_figure(len(vib), height=2.2, sharex=True)
        rows = []
        for ax, d in zip(axes, vib):
            s = ds.streams[d]
            span = min(ds._end(s) - float(s.utc[0]), 20.0)
            part = ds.read(d, start=float(s.utc[0]) + max((ds._end(s) - float(s.utc[0]) - span) / 2, 0), seconds=span)
            if len(part) < 256:
                continue
            f, p = spectral.spectrum(part.data[:, :3], part.rate_hz, 2.0, "mean", "psd")
            for k, name in enumerate(part.channels[:3]):
                ax.loglog(f[1:], p[1:, k], color=SERIES[k], lw=1.2, label=name)
                top = spectral.peaks(f[1:], p[1:, k], 3, min_separation_hz=10.0)
                rows += [{"sensor": d, "channel": name, "frequency_hz": float(fp), "psd": float(vp)} for fp, vp in top]
            ax.set_ylabel(f"{d}\n{part.unit}\u00b2/Hz", color=INK2, fontsize=9)
            ax.legend(loc="lower left", ncols=3, fontsize=8, frameon=False)
        axes[-1].set_xlabel("frequency (Hz)", color=INK2, fontsize=9)
        sections.append(("Vibration spectra", '<div class="card">' + figure_html(fig, "Spectral density of each vibration sensor")
                         + '<p class="sub">Power spectral density of up to 20 s from the middle of the record, 2 Hz per line.</p>'
                         + "<details><summary>Strongest lines</summary>" + table_html(pd.DataFrame(rows), formats={"frequency_hz": ".1f", "psd": ".3g"})
                         + "</details></div>"))

    # ---- slow motion ----------------------------------------------------------------------------------------------
    imus = groups.get("imu", [])
    if imus and ds.duration_s >= 30:
        from . import motion

        try:
            table = motion.motion_table(ds, imus[0], window_s=min(60.0, ds.duration_s / 3))
            if len(table):
                sections.append((f"Motion at {imus[0]}", '<div class="card">' + table_html(table, {
                    "t_s": "From (s)", "roll_rms_deg": "Roll rms (\u00b0)", "roll_max_deg": "Roll max (\u00b0)", "roll_period_s": "Roll period (s)",
                    "pitch_rms_deg": "Pitch rms (\u00b0)", "pitch_max_deg": "Pitch max (\u00b0)", "pitch_period_s": "Pitch period (s)",
                    "heave_significant_m": "Heave, significant (m)", "heave_period_s": "Heave period (s)"},
                    {c: ".2f" for c in table.columns if c not in ("t_s", "utc")} | {"t_s": ".0f"})
                    + '<p class="sub">About the sensor\'s own axes unless its mount is in the configuration; the first and last '
                    "window lack settling time. Heave leaves out motion slower than 20 s.</p></div>"))
        except (ValueError, KeyError):
            pass

    # ---- load jobs against vibration level ---------------------------------------------------------------------------
    jobs_files = replay.find_sources(folder)["jobs"]
    if jobs_files and vib:
        jobs = pd.concat([burst.read_results(p)[1] for p in jobs_files], ignore_index=True)
        if len(jobs):
            window = float(np.clip(ds.duration_s / 30, 2.0, 60.0))
            levels = analysis.join_jobs(analysis.level_table(ds, vib[0], window_s=window, sample_s=min(window, 2.0)), jobs)
            by = analysis.failure_rate_by_level(levels, "rms", bins=min(4, max(len(levels) // 3, 1)))
            unit = by.attrs.get("unit", "")
            from . import figures

            fig = figures.failure_rate(by)
            cmp = analysis.compare_extremes(by)
            ratio = (f"{cmp['ratio']:.3g} times the share of failed jobs" if np.isfinite(cmp["ratio"])
                     else "failures in the highest class and none in the lowest")
            words = (f"Highest class against lowest: {ratio}; exact binomial p = {cmp['p_value']:.3g}. "
                     if np.isfinite(cmp["p_value"]) else "Too few failures to compare the classes. ")
            sections.append(("Load jobs against vibration level", '<div class="card">' + figure_html(fig, "Share of failed jobs by vibration level")
                             + f'<p class="sub">{words}Bars: 95 % Wilson intervals, treating jobs as independent. A difference between classes is an '
                             "association: load, temperature and time change along with the vibration.</p>"
                             + table_html(by, {"level_from": f"From ({unit})", "level_to": f"To ({unit})", "windows": "Windows", "exposure_s": "Seconds",
                                               "jobs": "Jobs", "failed": "Not ok", "failed_share": "Share", "share_low": "Low", "share_high": "High",
                                               "failures_per_hour": "Per hour"},
                                          {"failed_share": ".4f", "share_low": ".4f", "share_high": ".4f", "exposure_s": ".0f", "failures_per_hour": ".1f"})
                             + "</div>"))

    # ---- the log ------------------------------------------------------------------------------------------------------
    if len(marks):
        m = marks.copy()
        m["level"] = [status({"error": "fail", "warning": "warning"}.get(lv, "info")).replace("fail", "error") for lv in m["level"]]
        m["utc"] = m["utc"].dt.strftime("%H:%M:%S")
        sections.append(("Marks", '<div class="card">' + table_html(m, {"t_s": "At (s)", "utc": "UTC", "level": "", "source": "From", "text": "What"},
                                                                    {"t_s": ".1f"}, raw=("level",)) + "</div>"))
    cond_path = next(iter(sorted(folder.rglob("conditions.jsonl"))), None)
    if cond_path:
        from .conditions import ConditionLog

        cond = ConditionLog(cond_path)
        ops, held = cond.operations(), cond.conditions()
        if len(ops):
            sections.append(("Operations", '<div class="card">' + table_html(ops) + "</div>"))
        if len(held):
            sections.append(("Conditions", '<div class="card">' + table_html(held) + "</div>"))
    sections += quality_sections(q)[1:]
    devices = pd.DataFrame([{"sensor": d, "part": v.get("part"), "kind": kinds.get(d, ""), "label": v.get("label") or v.get("location") or ""}
                            for d, v in cfg.get("devices", {}).items() if isinstance(v, dict) and d in ds.streams])
    sections.append(("Configuration", f'<div class="card"><p>Experiment: {esc(cfg.get("experiment", {}).get("name", ""))}. '
                     f'{esc(cfg.get("experiment", {}).get("description", ""))}</p>' + table_html(devices) + "</div>"))
    try:   # the rig as the session's frozen configuration describes it; the same drawings are in rig.html
        from . import views
        from .library import Library as _Library

        drawn = views.overview_svg(cfg, _Library()) + "".join(
            views.line_svg(cfg, k) for k, v in cfg.get("links", {}).items() if v.get("type") == "rs485")
        if cfg.get("power"):
            drawn += views.power_svg(cfg) + views.ground_svg(cfg)
        views.save_views(cfg, folder / "rig.html")
        sections.append(("The rig as configured", '<div class="card" style="overflow-x:auto"><p class="sub">Drawn from this session\'s '
                         'configuration: what was planned, not what was measured. Pin maps, wiring list and placement are in '
                         '<code>rig.html</code> in the session folder.</p>' + views.inline(drawn) + "</div>"))
    except Exception:   # a configuration that cannot be drawn must not cost the report
        pass
    name = title or f"Session {folder.name}"
    subtitle = f"{start.strftime('%Y-%m-%d %H:%M:%S')} UTC, {ds.duration_s:.0f} s. Report written {pd.Timestamp.now(tz='UTC').strftime('%Y-%m-%d %H:%M')} UTC."
    out = Path(path) if path else folder / "report.html"
    out.write_text(page(name, sections, ds.simulated, subtitle), encoding="utf-8")
    (folder / "report.json").write_text(json.dumps({"written": str(out.name), **q.summary()}, indent=1, default=str), encoding="utf-8")
    return out
