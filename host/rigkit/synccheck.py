# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""How well do the loggers' and cameras' clocks agree? Measured from events they all recorded.

A tap: knock on the structure a few times, a second or more apart, while a run records. Every
accelerometer and IMU feels each knock, and the times at which they say it arrived should agree.

    taps = synccheck.tap_alignment(ds, start=10, seconds=20)
    taps.attrs["by_node"]            # each logger's mean offset from the others, in ms
    taps.attrs["worst_ms"]

A flash: switch a lamp on and off in view of all cameras. ``flash_alignment`` does the same for the
times the cameras say the light came on.

A logger's sync LED: each logger flashes an LED in view of the cameras and writes the instant into its
run file (every ``flash_period_s`` by itself, and on ``Rig.output(device, flash_ms=...)``).
``led_alignment`` finds each LED in each camera's picture and gives the camera's time for every flash
against the logger's: the camera's delay on the logger's clock, and, through one camera, how far two
loggers' clocks are apart.

What the result includes besides clock error: the knock's travel through the structure (of the order
of 0.2 ms per metre in metal; assumed, not measured), each sensor's own filter delay, and the time
resolution of the slowest sensor (one sample: about 1 ms at 960 Hz). Camera times are the computer's
time when a frame arrived, which is later than when it was exposed by the camera's own delay.
"""

from __future__ import annotations

import numpy as np

from .dataset import Dataset


def onsets(t, x, rate_hz: float, threshold: float = 8.0, f_min: float = 50.0, apart_s: float = 0.5) -> np.ndarray:
    """Times at which a knock begins in ``x`` (n, channels): where the magnitude above ``f_min`` first rises
    past ``threshold`` times its usual size (robust), at least ``apart_s`` after the knock before."""
    from scipy.signal import butter, sosfilt

    x = np.asarray(x, dtype=float)
    x = x[:, None] if x.ndim == 1 else x
    if len(x) < 32:
        return np.zeros(0)
    f_min = min(f_min, 0.2 * rate_hz)
    high = sosfilt(butter(2, f_min, btype="high", fs=rate_hz, output="sos"), x - x.mean(axis=0), axis=0)
    mag = np.sqrt((high**2).sum(axis=1))
    settle = int(3 * rate_hz / f_min)                     # the filter's own start-up is not a knock
    usual = np.median(mag[settle:]) / 0.6745 if len(mag) > settle + 8 else np.median(mag)
    over = np.nonzero(mag[settle:] > threshold * max(usual, 1e-12))[0] + settle
    found, last = [], -np.inf
    for i in over:
        if t[i] - last >= apart_s:
            found.append(t[i])
        last = t[i]
    return np.array(found)


def tap_alignment(ds: Dataset, devices=None, start=None, seconds: float | None = None, threshold: float = 8.0,
                  window_s: float = 0.1, channels: int = 3):
    """Knocks as each motion sensor timed them. One row per knock and sensor: ``offset_ms`` is the sensor's
    time minus the median of all sensors for that knock. A knock counts when at least two sensors on
    different loggers saw it within ``window_s``.

    ``attrs``: ``by_device`` and ``by_node`` (mean and spread of the offsets, ms), ``knocks``, ``worst_ms``
    (largest mean offset between two loggers) and ``resolution_ms`` (one sample of the slowest sensor used).
    """
    import pandas as pd

    if devices is None:
        devices = [d for d, s in ds.streams.items() if s.info.get("unit") in ("g", "raw") and float(s.info["rate_hz"]) >= 200]
    seen, slowest = [], 0.0
    for d in devices:
        part = ds.read(d, start=start, seconds=seconds)
        slowest = max(slowest, 1000.0 / part.rate_hz)
        for t in onsets(part.t, part.data[:, :channels], part.rate_hz, threshold):
            seen.append((t, d, ds.streams[d].node))
    seen.sort()
    rows, k, knock = [], 0, 0
    while k < len(seen):
        group = [seen[k]]
        while k + len(group) < len(seen) and seen[k + len(group)][0] - group[0][0] <= window_s:
            group.append(seen[k + len(group)])
        k += len(group)
        first = {}
        for t, d, node in group:                           # one time per sensor: its first
            first.setdefault(d, (t, node))
        if len({node for _, node in first.values()}) < 2 and len(ds.clocks) > 1 and len({ds.streams[d].node for d in devices}) > 1:
            continue
        if len(first) < 2:
            continue
        middle = float(np.median([t for t, _ in first.values()]))
        rows += [{"knock": knock, "t_s": middle - ds.t0, "device": d, "node": node, "offset_ms": (t - middle) * 1000.0}
                 for d, (t, node) in first.items()]
        knock += 1
    table = pd.DataFrame(rows, columns=["knock", "t_s", "device", "node", "offset_ms"])
    by_device = table.groupby("device").offset_ms.agg(["mean", "std", "count"]) if len(table) else pd.DataFrame()
    by_node = table.groupby("node").offset_ms.agg(["mean", "std", "count"]) if len(table) else pd.DataFrame()
    table.attrs.update({"knocks": knock, "by_device": by_device, "by_node": by_node, "resolution_ms": slowest,
                        "worst_ms": float(by_node["mean"].max() - by_node["mean"].min()) if len(by_node) > 1 else 0.0})
    return table


def flash_times(video, frames_csv, threshold: float = 6.0, apart_s: float = 0.5) -> np.ndarray:
    """UTC seconds of the frames in which the picture's brightness jumps up (a lamp coming on)."""
    import pandas as pd

    from .camera import _cv2

    cv2 = _cv2()
    times = pd.read_csv(frames_csv)["utc_ns"].to_numpy(dtype="float64") / 1e9
    cap = cv2.VideoCapture(str(video))
    level = []
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            level.append(float(frame[::4, ::4].mean()))
    finally:
        cap.release()
    level = np.array(level[: len(times)])
    if len(level) < 4:
        return np.zeros(0)
    step = np.diff(level)
    usual = max(np.median(np.abs(step)) / 0.6745, 0.25)       # at least a quarter of a grey level
    found, last = [], -np.inf
    for i in np.nonzero(step > threshold * usual)[0]:
        t = times[i + 1]
        if t - last >= apart_s:
            found.append(t)
        last = t
    return np.array(found)


def flash_alignment(ds: Dataset, cameras=None, window_s: float = 0.3, threshold: float = 6.0):
    """Lamp flashes as each camera timed them: one row per flash and camera, with ``offset_ms`` from the
    median of the cameras. ``attrs["frame_ms"]`` is one frame of the slowest camera, the best this can resolve."""
    import pandas as pd

    seen, frame_ms = [], 0.0
    for name, (video, frames_csv) in ds.videos().items():
        if cameras and name not in cameras:
            continue
        t = pd.read_csv(frames_csv)["utc_ns"].to_numpy(dtype="float64") / 1e9
        if len(t) > 1:
            frame_ms = max(frame_ms, 1000.0 * float(np.median(np.diff(t))))
        seen += [(ft, name) for ft in flash_times(video, frames_csv, threshold)]
    seen.sort()
    rows, k, flash = [], 0, 0
    while k < len(seen):
        group = [seen[k]]
        while k + len(group) < len(seen) and seen[k + len(group)][0] - group[0][0] <= window_s:
            group.append(seen[k + len(group)])
        k += len(group)
        first = {}
        for t, name in group:
            first.setdefault(name, t)
        middle = float(np.median(list(first.values())))
        rows += [{"flash": flash, "t_s": middle - ds.t0, "camera": name, "offset_ms": (t - middle) * 1000.0} for name, t in first.items()]
        flash += 1
    table = pd.DataFrame(rows, columns=["flash", "t_s", "camera", "offset_ms"])
    table.attrs.update({"flashes": flash, "frame_ms": frame_ms,
                        "by_camera": table.groupby("camera").offset_ms.agg(["mean", "std", "count"]) if len(table) else pd.DataFrame()})
    return table


def led_alignment(ds: Dataset, cameras=None, grid=(48, 27), before_s: float = 0.3, after_s: float = 0.8, min_step: float = 8.0):
    """The loggers' sync LED flashes as the cameras saw them.

    One row per flash and camera: ``offset_ms`` is the time of the first frame that shows the LED lit minus
    the instant the logger wrote down; ``seen`` is False where no brightening of at least ``min_step`` grey
    levels was found. The LED is looked for in ``grid`` cells of the picture, in a window around every
    flash, each cell against the picture as a whole (so a change of the room's light is not a flash); the
    cell that brightens most, and only briefly, over all of an LED's flashes is taken as its place.

    ``attrs["by_led"]``: per camera and LED the share of flashes seen, the mean and spread of the offset,
    ``delay_ms`` (mean offset less half a frame: a flash falls anywhere within a frame, so the first lit
    frame comes half a frame late on average) and the LED's place in the picture. ``attrs["between_loggers"]``:
    per camera, each LED's delay less that of the first LED; the camera's own delay drops out, so what is
    left is the difference between the two loggers' clocks. A camera resolves single flashes to one frame only;
    the means sharpen with the number of flashes because the loggers spread their flash times on purpose.
    """
    import pandas as pd

    from .camera import _cv2

    cv2 = _cv2()
    flashes = ds.flashes()
    rows, by_led = [], []
    for name, (video, frames_csv) in ds.videos().items():
        if cameras and name not in cameras:
            continue
        times = pd.read_csv(frames_csv)["utc_ns"].to_numpy(dtype="float64") / 1e9 - ds.t0
        if len(times) < 4 or not len(flashes):
            continue
        frame_s = float(np.median(np.diff(times)))
        cap = cv2.VideoCapture(str(video))
        width, height = cap.get(cv2.CAP_PROP_FRAME_WIDTH), cap.get(cv2.CAP_PROP_FRAME_HEIGHT)
        windows, at = {}, -1
        try:
            for f in flashes.sort_values("t_s").itertuples():
                i0, i1 = int(np.searchsorted(times, f.t_s - before_s)), int(np.searchsorted(times, f.t_s + after_s))
                if i1 - i0 < 4:
                    continue
                if at != i0:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, i0)
                cells = []
                for _ in range(i0, i1):
                    ok, frame = cap.read()
                    if not ok:
                        break
                    grey = frame if frame.ndim == 2 else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    cells.append(cv2.resize(grey, grid, interpolation=cv2.INTER_AREA).astype(np.float32))
                at = i0 + len(cells)
                if len(cells) >= 4:
                    # against the picture as a whole, so that the room getting brighter or darker is not a flash
                    stack = np.array(cells)
                    windows[f.Index] = (times[i0:i0 + len(cells)], stack - np.median(stack, axis=(1, 2), keepdims=True))
        finally:
            cap.release()
        for device, group in flashes.groupby("device"):
            have = [i for i in group.index if i in windows]
            if not have:
                continue
            # An LED cell is bright for about the flash's length and at rest otherwise; a cell that something
            # moves through changes for longer, and does not count.
            rise = np.zeros(grid[::-1])
            for i in have:
                cells = windows[i][1]
                base, peak = np.median(cells, axis=0), cells.max(axis=0)
                lit = cells > base + 0.5 * (peak - base)
                pulse = (lit.sum(axis=0) <= float(flashes.flash_ms[i]) / 1000.0 / frame_s + 2) & ~lit[0] & ~lit[-1] \
                    & ((lit[1:] & ~lit[:-1]).sum(axis=0) == 1)          # dark, lit once for about the flash's length, dark again
                rise += np.where(pulse, peak - base, 0.0) / len(have)
            cy, cx = np.unravel_index(int(np.argmax(rise)), rise.shape)
            offsets = []
            for i in have:
                t, cells = windows[i]
                series = cells[:, cy, cx]
                base, peak = float(np.median(series)), float(series.max())
                seen = peak - base >= min_step
                first = int(np.argmax(series > base + 0.5 * (peak - base))) if seen else None
                offset = (t[first] - flashes.t_s[i]) * 1000.0 if seen else np.nan
                offsets.append(offset)
                rows.append({"camera": name, "device": device, "node": flashes.node[i], "n": flashes.n[i], "t_s": flashes.t_s[i],
                             "seen": bool(seen), "offset_ms": offset, "step": peak - base})
            good = np.array([o for o in offsets if np.isfinite(o)])
            by_led.append({"camera": name, "device": device, "node": group.node.iloc[0], "flashes": len(have), "seen": len(good),
                           "offset_ms": float(good.mean()) if len(good) else np.nan,
                           "spread_ms": float(good.std(ddof=1)) if len(good) > 1 else np.nan,
                           "delay_ms": float(good.mean()) - 500.0 * frame_s if len(good) else np.nan,
                           "frame_ms": 1000.0 * frame_s, "x_px": (cx + 0.5) * width / grid[0], "y_px": (cy + 0.5) * height / grid[1]})
    table = pd.DataFrame(rows, columns=["camera", "device", "node", "n", "t_s", "seen", "offset_ms", "step"])
    summary = pd.DataFrame(by_led, columns=["camera", "device", "node", "flashes", "seen", "offset_ms", "spread_ms", "delay_ms",
                                            "frame_ms", "x_px", "y_px"])
    between = []
    for name, group in summary[summary.seen > 0].groupby("camera"):
        first = group.iloc[0]
        between += [{"camera": name, "node": r.node, "against": first.node, "clock_difference_ms": r.delay_ms - first.delay_ms,
                     "flashes": int(min(r.seen, first.seen))} for r in group.iloc[1:].itertuples()]
    table.attrs.update({"by_led": summary, "between_loggers": pd.DataFrame(between, columns=["camera", "node", "against",
                                                                                           "clock_difference_ms", "flashes"])})
    return table
