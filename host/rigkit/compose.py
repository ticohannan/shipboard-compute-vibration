# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A video of a recorded session: the camera's picture with the sensors' traces running under it, in step.

    compose.video(sess.folder, "clip.avi", start=120, seconds=30, traces=[("acc_0", "z"), ("imu_0", "x")])

Every output frame shows the camera frame nearest to its time and, for each trace, the last
``window_s`` seconds of that sensor channel up to the same instant, with the session's marks as lines
and the UTC time. Without a camera recording in the session the traces fill the picture. A session of
simulated data is stamped SIMULATED on every frame.

The file is Motion JPEG in an AVI container, which OpenCV writes on every platform without extra
codecs and editing programs open; it is large, and meant to be cut and re-encoded by whoever uses it.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from .dataset import Dataset, as_utc_seconds

BG, PANEL, INK, INK2, GRIDC = (11, 11, 11), (25, 25, 25), (239, 239, 239), (156, 156, 156), (48, 48, 48)      # BGR
SERIES = [(237, 140, 51), (36, 102, 231), (136, 168, 0), (5, 142, 210), (139, 77, 226), (35, 172, 10)]      # BGR of the dark palette
MARKC = {"note": (156, 156, 156), "warning": (21, 179, 251), "error": (61, 60, 220)}


def _envelope(part, channel: str, t_first: float, t_last: float, columns_per_s: float):
    """Lowest and highest value of one channel in each picture column of the whole clip."""
    n = int(np.ceil((t_last - t_first) * columns_per_s)) + 1
    lo, hi = np.full(n, np.nan), np.full(n, np.nan)
    if not len(part):
        return lo, hi
    x = part.channel(channel)
    col = np.clip(((part.t - t_first) * columns_per_s).astype(int), 0, n - 1)
    order = np.argsort(col, kind="stable")
    col, x = col[order], x[order]
    edges = np.nonzero(np.diff(col))[0] + 1
    starts = np.concatenate([[0], edges])
    lo[col[starts]] = np.minimum.reduceat(x, starts)
    hi[col[starts]] = np.maximum.reduceat(x, starts)
    return lo, hi


def video(folder, out, start=None, seconds: float = 30.0, traces=None, camera: str | None = None, window_s: float = 10.0,
          fps: float = 30.0, size=(1280, 720), title: str | None = None, progress=None) -> dict:
    """Write the composited video (see the module text). ``traces``: (sensor, channel) pairs, up to four;
    default: the first channel-z of the first two vibration sensors. Returns what was written."""
    from .camera import _cv2

    cv2 = _cv2()
    ds = folder if isinstance(folder, Dataset) else Dataset(folder)
    width, height = size
    t_first = as_utc_seconds(start, ds.t0)
    t_last = min(t_first + seconds, ds.t1)
    if t_last <= t_first:
        raise ValueError("nothing recorded in that stretch")
    if traces is None:
        fast = [d for d, s in ds.streams.items() if float(s.info["rate_hz"]) >= 200]
        traces = [(d, ds.streams[d].info["channels"][min(2, len(ds.streams[d].info["channels"]) - 1)]) for d in fast[:2]]
    traces = list(traces)[:4]
    videos = ds.videos()
    cam = camera or next(iter(videos), None)
    cap = times = None
    if cam:
        import pandas as pd

        cap = cv2.VideoCapture(str(videos[cam][0]))
        times = pd.read_csv(videos[cam][1])["utc_ns"].to_numpy(dtype="float64") / 1e9
    pic_h = int(height * 0.62) if cap is not None else 0
    strip_top, strip_h = pic_h + 34, (height - pic_h - 34 - 8) // max(len(traces), 1)
    plot_w = width - 150
    columns_per_s = plot_w / window_s
    envelopes = []
    for device, channel in traces:
        part = ds.read(device, start=t_first - window_s, end=t_last)
        lo, hi = _envelope(part, channel, t_first - window_s, t_last, columns_per_s)
        finite = np.isfinite(lo)
        span = (float(np.nanmin(lo)), float(np.nanmax(hi))) if finite.any() else (0.0, 1.0)
        pad = 0.08 * (span[1] - span[0]) or 1.0
        envelopes.append((lo, hi, span[0] - pad, span[1] + pad, part.unit))
    marks = [m for m in ds.marks().itertuples() if t_first - window_s <= m.t_s + ds.t0 <= t_last]
    # ---- the parts that do not change, drawn once -----------------------------------------------------------
    base = np.full((height, width, 3), BG, np.uint8)
    font = cv2.FONT_HERSHEY_SIMPLEX
    for k, (device, channel) in enumerate(traces):
        top = strip_top + k * strip_h
        cv2.rectangle(base, (140, top), (140 + plot_w, top + strip_h - 8), PANEL, -1)
        for frac in (0.25, 0.5, 0.75):
            y = top + int(frac * (strip_h - 8))
            cv2.line(base, (140, y), (140 + plot_w, y), GRIDC, 1)
        cv2.rectangle(base, (10, top + 9), (20, top + 17), SERIES[k], -1)
        cv2.putText(base, f"{device} {channel}", (27, top + 18), font, 0.48, INK, 1, cv2.LINE_AA)
        cv2.putText(base, f"top {envelopes[k][3]:.3g} {envelopes[k][4]}", (10, top + 38), font, 0.4, INK2, 1, cv2.LINE_AA)
        cv2.putText(base, f"bottom {envelopes[k][2]:.3g}", (10, top + min(56, strip_h - 12)), font, 0.4, INK2, 1, cv2.LINE_AA)
    name = title or (ds.cfg or {}).get("experiment", {}).get("display_title") or (ds.cfg or {}).get("experiment", {}).get("name", "")
    cv2.putText(base, str(name), (10, pic_h + 22), font, 0.6, INK, 1, cv2.LINE_AA)
    writer = cv2.VideoWriter(str(out), cv2.VideoWriter_fourcc(*"MJPG"), fps, (width, height))
    if not writer.isOpened():
        raise OSError(f"cannot write video to {out}")
    count, at, last_frame, shown = int(round((t_last - t_first) * fps)), -1, None, None
    try:
        for i in range(count):
            t = t_first + i / fps
            frame = base.copy()
            if cap is not None:
                want = int(np.clip(np.searchsorted(times, t, side="right") - 1, 0, len(times) - 1))
                if want < at:                              # the clip starts before the reader's place: start over
                    cap.set(cv2.CAP_PROP_POS_FRAMES, want)
                    at = want - 1
                while at < want:
                    ok, got = cap.read()
                    at += 1
                    if ok:
                        last_frame = got
                if last_frame is not None:
                    if shown is None or shown[0] != at:
                        h, w = last_frame.shape[:2]
                        scale = min(width / w, pic_h / h)
                        fitted = cv2.resize(last_frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
                        shown = (at, fitted)
                    fitted = shown[1]
                    x0 = (width - fitted.shape[1]) // 2
                    frame[0:fitted.shape[0], x0:x0 + fitted.shape[1]] = fitted if fitted.ndim == 3 else cv2.cvtColor(fitted, cv2.COLOR_GRAY2BGR)
            c1 = int((t - (t_first - window_s)) * columns_per_s)        # the column of "now" in the clip's envelope
            c0 = c1 - plot_w
            for k, (lo, hi, y_lo, y_hi, _unit) in enumerate(envelopes):
                top, h = strip_top + k * strip_h, strip_h - 8
                cols = np.arange(max(c0, 0), min(c1, len(lo)))
                good = cols[np.isfinite(lo[cols])] if len(cols) else cols
                if len(good) > 1:
                    xs = 140 + (good - c0)
                    y_top = top + h - ((hi[good] - y_lo) / (y_hi - y_lo) * h)
                    y_bot = top + h - ((lo[good] - y_lo) / (y_hi - y_lo) * h)
                    outline = np.concatenate([np.stack([xs, y_top], axis=1), np.stack([xs[::-1], y_bot[::-1]], axis=1)]).astype(np.int32)
                    cv2.fillPoly(frame, [outline], SERIES[k], cv2.LINE_AA)
                    cv2.polylines(frame, [outline], True, SERIES[k], 1, cv2.LINE_AA)
                for m in marks:
                    x = 140 + int((m.t_s + ds.t0 - (t_first - window_s)) * columns_per_s) - c0
                    if 140 <= x <= 140 + plot_w and m.t_s + ds.t0 <= t:
                        cv2.line(frame, (x, top), (x, top + h), MARKC.get(m.level, MARKC["note"]), 1)
            stamp = np.datetime64(int(t * 1000), "ms").astype(str).replace("T", " ")[:-1] + " UTC"
            cv2.putText(frame, stamp, (width - 330, pic_h + 22), font, 0.6, INK, 1, cv2.LINE_AA)
            if ds.simulated:
                cv2.putText(frame, "SIMULATED DATA", (width // 2 - 110, pic_h + 22), font, 0.6, (21, 179, 251), 2, cv2.LINE_AA)
            writer.write(frame)
            if progress and i % 30 == 0:
                progress(i, count)
    finally:
        writer.release()
        if cap is not None:
            cap.release()
    return {"file": str(out), "frames": count, "fps": fps, "seconds": count / fps, "camera": cam, "traces": traces,
            "size": Path(out).stat().st_size, "simulated": ds.simulated}
