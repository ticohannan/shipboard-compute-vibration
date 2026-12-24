# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A recorded session as one object: any sensor, any stretch of time, in physical units on the UTC clock.

    ds = Dataset(r"D:\\trials\\...\\sessions\\<session>")     # run files copied into it, at any depth
    ds.devices()                                             # what is there, from when to when
    part = ds.read("acc_0", start=120.0, seconds=2.0)        # 120 s after the session's first sample
    part.t, part.data, part.channels, part.unit, part.rate_hz
    part.frame()                                             # the same as a DataFrame with a UTC column

Times are given as seconds from the dataset's first sample, as an ISO text or a datetime (UTC), or
as UTC seconds. Reading uses an index of the run files' blocks (``runfile.index_run``), so a short
stretch out of a file of gigabytes comes at once, and a run split into several part files reads
as one. The node clock is turned into UTC by the fit through the run's time marks.

Also here: the test PC's logs as tables, the session's marks, and AprilTag positions per frame
from recorded video (``tags``), each on the same clock.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .runfile import FLAG_LOST, PPS, SAMPLES, TIME_PAIR, index_run


class Part:
    """One stretch of one sensor: ``t`` in UTC seconds, ``data`` shaped (n, channels) in ``unit``."""

    def __init__(self, device, t, data, channels, unit, rate_hz, t0, axes="sensor", gaps=0):
        self.device, self.t, self.data, self.channels, self.unit = device, t, data, list(channels), unit
        self.rate_hz, self.t0, self.axes, self.gaps = rate_hz, t0, axes, gaps

    def __len__(self) -> int:
        return len(self.t)

    @property
    def seconds(self) -> np.ndarray:
        """Time in seconds from the dataset's first sample."""
        return self.t - self.t0

    def channel(self, name: str) -> np.ndarray:
        return self.data[:, self.channels.index(name)]

    def frame(self):
        import pandas as pd

        out = pd.DataFrame(self.data, columns=self.channels)
        out.insert(0, "t_s", self.seconds)
        out.insert(1, "utc", pd.to_datetime((self.t * 1e9).astype("int64"), unit="ns", utc=True))
        return out


class _Stream:
    def __init__(self, info: dict, node: str):
        self.info, self.node = info, node
        # (file, block rows: t_us, offset, length, flags, seq, clock of that file's stretch of the run)
        self.pieces: list[tuple[Path, np.ndarray, object]] = []
        self._blocks = self._utc = None

    def _build(self) -> None:
        rows = [np.column_stack([b, np.full(len(b), k)]) for k, (_, b, _c) in enumerate(self.pieces) if len(b)]
        utc = [np.atleast_1d(c(b[:, 0])) for _, b, c in self.pieces if len(b)]
        all_rows = np.concatenate(rows) if rows else np.zeros((0, 6), dtype=np.int64)
        all_utc = np.concatenate(utc) if utc else np.zeros(0)
        order = np.argsort(all_utc, kind="stable")
        self._blocks, self._utc = all_rows[order], all_utc[order]

    @property
    def blocks(self) -> np.ndarray:
        if self._blocks is None:
            self._build()
        return self._blocks

    @property
    def utc(self) -> np.ndarray:
        """UTC seconds of each block's first sample."""
        if self._utc is None:
            self._build()
        return self._utc

    @property
    def sample_bytes(self) -> int:
        return np.dtype(self.info["dtype"]).itemsize * len(self.info["channels"])


def as_utc_seconds(value, t0: float) -> float:
    """Seconds from ``t0`` (numbers below a billion), UTC seconds, ISO text or a datetime -> UTC seconds."""
    if value is None:
        return t0
    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value) + (t0 if float(value) < 1e9 else 0.0)
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


class Dataset:
    def __init__(self, folder, cfg: dict | None = None, cache: bool = True):
        """``cfg`` defaults to the session's frozen ``config.json`` (needed for calibration and axes)."""
        from .timesync import best_clock

        self.folder = Path(folder)
        self.cfg = cfg
        if cfg is None and (self.folder / "config.json").exists():
            self.cfg = json.loads((self.folder / "config.json").read_text(encoding="utf-8"))
        self.streams: dict[str, _Stream] = {}
        self.problems: list[str] = []
        self.simulated = False
        runs: dict[tuple, list] = {}
        for path in sorted(self.folder.rglob("*.rkr")):
            try:
                header, index = index_run(path, cache=cache)
            except (OSError, ValueError) as exc:
                self.problems.append(f"{path.name}: {exc}")
                continue
            # A node that restarted during a run counts its clock from zero again: each such stretch
            # ("resumed" in the header) gets its own fit through its own time marks.
            runs.setdefault((header.get("node"), header.get("run_id"), header.get("resumed", 0)), []).append((path, header, index))
        ends: dict[tuple, float] = {}
        self.resumed: dict[str, int] = {}
        self.clocks: list[dict] = []          # per node, run and restart: how well its clock was tied to UTC
        self._files: list[tuple] = []         # (run file, node, its clock)
        for (node, run_id, resumed), parts in sorted(runs.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]), kv[0][2])):
            if resumed:
                self.resumed[node] = max(self.resumed.get(node, 0), resumed)
            pairs, edges = [], []
            for path, _header, index in parts:
                edges += [int(t) for t in index["t_us"][index["type"] == PPS]]
                rows = np.nonzero(index["type"] == TIME_PAIR)[0]
                if len(rows):
                    with open(path, "rb") as f:
                        for r in rows:
                            f.seek(int(index["offset"][r]))
                            pairs.append((int(index["t_us"][r]), int.from_bytes(f.read(8), "little")))
            header0 = parts[0][1]
            # With GPS PPS edges in the record the clock is built on them (the time marks only say which second
            # each edge is, and are measured against them); without, it is the straight line through the marks.
            fit = best_clock(sorted(set(pairs)), edges)
            self.clocks.append({"node": node, "run_id": run_id, "resumed": resumed, "files": len(parts),
                                "time_marks": len(set(pairs)), "pps_edges": len(set(edges)),
                                **({k: fit[k] for k in ("source", "rate_error_ppm", "residual_rms_us", "residual_max_us", "span_s",
                                                        "edges_used", "edges_rejected", "seconds_missing", "wander_rms_us",
                                                        "wander_max_us", "marks_compared", "mark_offset_us", "mark_jitter_us",
                                                        "mark_offset_min_us", "mark_offset_max_us") if k in fit}
                                   if fit else {})})
            if fit:
                to_ns = fit["to_utc_ns"]
                clock = lambda t_us, to_ns=to_ns: np.asarray(to_ns(t_us), dtype=np.float64) / 1e9   # noqa: E731
            else:
                first = min((int(ix["t_us"][ix["type"] == SAMPLES].min()) for _, _, ix in parts
                             if (ix["type"] == SAMPLES).any()), default=0)
                start_s = (header0.get("start_utc_ns") or 0) / 1e9
                if resumed and not start_s:
                    # No time marks reached this stretch: its place in time is not known. It is put one second
                    # after the stretch before it, which is the earliest it can have been.
                    start_s = ends.get((node, run_id), 0.0) + 1.0
                    self.problems.append(f"{node}: the stretch recorded after restart {resumed} holds fewer than two time "
                                         f"marks; its times are a guess (placed right after the stretch before it)")
                else:
                    self.problems.append(f"{node}: fewer than two time marks; times count from the run's start time")
                clock = lambda t_us, a=start_s, b=first: a + (np.asarray(t_us, dtype=np.float64) - b) / 1e6   # noqa: E731
            for path, header, index in parts:
                self.simulated |= bool(header.get("simulated"))
                self._files.append((path, node, clock))
                for si, info in enumerate(header["streams"]):
                    rows = (index["type"] == SAMPLES) & (index["stream"] == si)
                    stream = self.streams.setdefault(info["device"], _Stream(info, node))
                    block_rows = np.column_stack([index[k][rows] for k in ("t_us", "offset", "length", "flags", "seq")])
                    stream.pieces.append((path, block_rows, clock))
                    if len(block_rows):
                        last = block_rows[np.argmax(block_rows[:, 0])]
                        end = float(clock(last[0])) + last[2] / stream.sample_bytes / float(info["rate_hz"])
                        ends[(node, run_id)] = max(ends.get((node, run_id), 0.0), end)
        starts = [float(s.utc[0]) for s in self.streams.values() if len(s.blocks)]
        ends = [self._end(s) for s in self.streams.values() if len(s.blocks)]
        self.t0 = min(starts) if starts else 0.0
        self.t1 = max(ends) if ends else 0.0

    @staticmethod
    def _end(s: _Stream) -> float:
        return float(s.utc[-1]) + s.blocks[-1][2] / s.sample_bytes / float(s.info["rate_hz"])

    @property
    def duration_s(self) -> float:
        return self.t1 - self.t0

    def devices(self):
        """One row per sensor: node, rate, channels, unit, samples, first and last time, flagged blocks."""
        import pandas as pd

        rows = []
        for d, s in self.streams.items():
            b = s.blocks
            rows.append({"device": d, "node": s.node, "rate_hz": s.info["rate_hz"], "channels": s.info["channels"],
                         "unit": s.info.get("unit", ""), "samples": int(b[:, 2].sum() // s.sample_bytes),
                         "start_s": float(s.utc[0]) - self.t0 if len(b) else None,
                         "end_s": self._end(s) - self.t0 if len(b) else None,
                         "blocks_flagged_lost": int((b[:, 3] & FLAG_LOST > 0).sum()), "files": len(s.pieces)})
        return pd.DataFrame(rows)

    # ---- reading -------------------------------------------------------------------------------------
    def read(self, device: str, start=None, seconds: float | None = None, end=None, axes: str = "sensor",
             calibrate: bool = True) -> Part:
        """Samples of ``device`` from ``start`` for ``seconds`` (or up to ``end``; default: all of it).

        ``axes``: ``"sensor"`` leaves the channels as recorded; ``"case"`` or ``"platform"`` turns the
        first three channels (and a second three, for an IMU's rotation rates) into that frame's axes,
        using the device's mount in the configuration. ``calibrate`` applies the device's stored
        accelerometer calibration when it has one.
        """
        if device not in self.streams:
            raise KeyError(f"no sensor '{device}' in this dataset; there are: {sorted(self.streams)}")
        s = self.streams[device]
        info, b = s.info, s.blocks
        channels, rate = list(info["channels"]), float(info["rate_hz"])
        t_start = as_utc_seconds(start, self.t0)
        t_end = as_utc_seconds(end, self.t0) if end is not None else (t_start + seconds if seconds is not None else self.t1 + 1)
        if not len(b):
            return Part(device, np.zeros(0), np.zeros((0, len(channels))), channels, info.get("unit", ""), rate, self.t0)
        t_blocks = s.utc
        first = max(int(np.searchsorted(t_blocks, t_start, side="right")) - 1, 0)
        last = int(np.searchsorted(t_blocks, t_end, side="left"))
        if last <= first:
            return Part(device, np.zeros(0), np.zeros((0, len(channels))), channels, info.get("unit", ""), rate, self.t0)
        dtype = np.dtype(info["dtype"]).newbyteorder("<")
        data, times, gaps, handles = [], [], 0, {}
        try:
            for k in range(first, last):
                t_us, offset, length, flags, seq, piece = (int(v) for v in b[k])
                f = handles.get(piece) or handles.setdefault(piece, open(s.pieces[piece][0], "rb"))
                f.seek(offset)
                raw = np.frombuffer(f.read(length), dtype=dtype).reshape(-1, len(channels))
                n = len(raw)
                step = 1.0 / rate
                if k + 1 < len(b) and n:            # spread up to the next block's start: follows the sensor's real rate
                    nxt = (t_blocks[k + 1] - t_blocks[k]) / n
                    if b[k + 1, 4] == seq + 1 and not (b[k + 1, 3] & FLAG_LOST) and 0.5 * step < nxt < 2 * step:
                        step = nxt
                    else:
                        gaps += 1
                data.append(raw)
                times.append(t_blocks[k] + step * np.arange(n))
        finally:
            for f in handles.values():
                f.close()
        t = np.concatenate(times)
        x = np.concatenate(data).astype(np.float64) * info.get("scale", 1.0)
        keep = (t >= t_start) & (t < t_end)
        t, x = t[keep], x[keep]
        unit = info.get("unit", "")
        dev_cfg = (self.cfg or {}).get("devices", {}).get(device, {})
        if calibrate and dev_cfg.get("calibration", {}).get("sensitivity") and x.shape[1] >= 3:
            from .signals import apply_calibration

            x[:, :3] = apply_calibration(x[:, :3], dev_cfg["calibration"])
        if axes != "sensor":
            from . import frames

            if self.cfg is None:
                raise ValueError("axes other than 'sensor' need the session's configuration (config.json)")
            for c0 in range(0, x.shape[1] - 2, 3):
                x[:, c0:c0 + 3] = frames.to_frame(self.cfg, device, x[:, c0:c0 + 3], axes)
            channels = [f"{c}_{axes}" for c in channels]
        measured = (len(t) - 1) / (t[-1] - t[0]) if len(t) > 1 and t[-1] > t[0] else rate
        return Part(device, t, x, channels, unit, measured, self.t0, axes, gaps)

    def windows(self, device: str, seconds: float, start=None, end=None, **options):
        """Consecutive parts of ``seconds`` each, for working through a long record piece by piece."""
        t = as_utc_seconds(start, self.t0)
        stop = as_utc_seconds(end, self.t0) if end is not None else self.t1
        while t < stop:
            part = self.read(device, start=t, end=min(t + seconds, stop), **options)
            if len(part):
                yield part
            t += seconds

    def events(self):
        """The text events the loggers wrote into their run files (restarts, faults, GPS sentences), as a table."""
        import pandas as pd

        from .runfile import EVENT, scan_run

        rows = []
        for path, node, clock in self._files:
            blocks = scan_run(path, payload_types=(EVENT,))
            next(blocks)
            for btype, _stream, t_us, _seq, _flags, payload in blocks:
                if btype == EVENT and payload is not None:
                    t = float(clock(t_us))
                    rows.append({"t_s": t - self.t0, "utc": pd.to_datetime(t, unit="s", utc=True), "node": node,
                                 "text": payload.decode("utf-8", "replace")})
        return pd.DataFrame(rows, columns=["t_s", "utc", "node", "text"]).sort_values("t_s").reset_index(drop=True)

    def clock_table(self):
        """Per logger, run and restart: where its clock comes from (``pps`` or ``marks``), the time marks and
        PPS edges it holds, the scatter of those about the clock, and with PPS edges the time marks' offset
        and jitter against them (microseconds; a negative offset means late marks)."""
        import pandas as pd

        keep = ["node", "resumed", "source", "time_marks", "pps_edges", "span_s", "rate_error_ppm", "residual_rms_us",
                "seconds_missing", "edges_rejected", "wander_rms_us", "mark_offset_us", "mark_jitter_us"]
        table = pd.DataFrame(self.clocks)
        return table[[c for c in keep if c in table.columns]]

    def flashes(self):
        """The sync LED flashes the loggers wrote down: when (on the logger's clock, turned into UTC), which
        logger and LED, and the flash's number in the run."""
        import pandas as pd

        rows = []
        for e in self.events().itertuples():
            if not e.text.startswith('{"output"'):
                continue
            try:
                event = json.loads(e.text)
            except ValueError:
                continue
            if "flash_ms" in event:
                rows.append({"t_s": e.t_s, "utc": e.utc, "node": e.node, "device": event["output"],
                             "flash_ms": event["flash_ms"], "n": event.get("n")})
        return pd.DataFrame(rows, columns=["t_s", "utc", "node", "device", "flash_ms", "n"])

    def gps(self):
        """The GPS fixes among the events: time, position, speed and course over ground (the direction of
        travel, which is not the heading when the vessel drifts or crabs)."""
        import pandas as pd

        from .pinode import parse_rmc

        rows = []
        for e in self.events().itertuples():
            fix = parse_rmc(e.text) if "RMC" in e.text[:8] else None
            if fix and fix["valid"]:
                rows.append({"t_s": e.t_s, "utc": e.utc, "gps_utc": fix["utc"], "lat_deg": fix["lat_deg"],
                             "lon_deg": fix["lon_deg"], "speed_kn": fix["speed_kn"], "course_deg": fix["course_deg"]})
        return pd.DataFrame(rows, columns=["t_s", "utc", "gps_utc", "lat_deg", "lon_deg", "speed_kn", "course_deg"])

    # ---- what else the session folder holds -------------------------------------------------------------
    def marks(self):
        """Marks of the session as a table: live record, load jobs that did not end as ok, Windows events."""
        import pandas as pd

        from . import live, replay

        src = replay.find_sources(self.folder)
        rows = [m for p in src["jobs"] for m in replay.job_marks(p)] + [m for p in src["windows"] for m in replay.windows_marks(p)]
        for p in src["live"]:
            rows += [e for e in live.read_log(p) if e.get("kind") == "mark" and not (src["jobs"] and e.get("source") == "burst")]
        out = pd.DataFrame([{"t_s": m["t"] - self.t0, "utc": pd.to_datetime(m["t"], unit="s", utc=True), "level": m.get("level"),
                             "source": m.get("key"), "text": m.get("text")} for m in rows],
                           columns=["t_s", "utc", "level", "source", "text"])
        return out.sort_values("t_s").reset_index(drop=True)

    def testpc(self, utc_offset_s: float = 0.0) -> dict:
        """The test PC's once-a-second logs as tables: ``{"gpu": DataFrame, "perf": DataFrame}`` with ``t_s`` and ``utc``.
        ``utc_offset_s`` is the test PC's local time minus UTC (its logs carry local time)."""
        import pandas as pd

        from . import replay

        out = {}
        for key, name, fmt in (("gpu", "gpu_log.csv", "%Y/%m/%d %H:%M:%S.%f"), ("perf", "perf_log.csv", "%m/%d/%Y %H:%M:%S.%f")):
            rows = []
            for path in sorted(self.folder.rglob(name)):
                for e in replay._csv_events(path, key, replay._parse_time(fmt, utc_offset_s)):
                    rows.append({"t_s": e["t"] - self.t0, "utc": pd.to_datetime(e["t"], unit="s", utc=True), **e[key]})
            out[key] = pd.DataFrame(rows)
        return out

    def videos(self) -> dict:
        """Camera name -> (video file, frame-time file) for every recording in the folder."""
        return {p.stem: (p, p.with_name(p.stem + "_frames.csv")) for p in sorted(self.folder.rglob("*.avi"))
                if p.with_name(p.stem + "_frames.csv").exists()}

    def tags(self, cameras=None, refresh: bool = False):
        """AprilTag positions for every frame of the recorded video, as one table.

        Columns: camera, frame, ``t_s``, ``utc``, tag, label, centre, side and corners in pixels, movement
        from the tag's median position in pixels (image right and down) and, where the tag's printed size
        is known, in millimetres; with the camera's mount in the configuration also along the case's axes.
        With a lens calibration for the camera the millimetres come from each tag's place in front of the
        camera (three directions); tags named as references have the camera's own movement taken out of
        the others. See ``camera.tag_table`` for how that is worked out and what it cannot see. The
        detection result is kept beside each video as ``<camera>_tags.csv``, so the video is read only once.
        """
        import pandas as pd

        from . import camera

        tables = []
        for name, (video, frames_csv) in self.videos().items():
            if cameras and name not in cameras:
                continue
            side = video.with_name(name + "_tags.csv")
            raw = pd.read_csv(side) if side.exists() and not refresh else None
            if raw is None or "x0_px" not in raw.columns:       # a list kept before the corners were kept is made again
                raw = camera.detect_video(video, frames_csv, family=self._cam(name).get("settings", {}).get("tag_family", "tag36h11"))
                try:
                    raw.to_csv(side, index=False)
                except OSError:
                    pass
            table = camera.tag_table(raw, self.cfg, name, frame_size=camera.video_size(video))
            table.insert(0, "camera", name)
            table.insert(2, "t_s", table.pop("utc_ns") / 1e9 - self.t0)
            table.insert(3, "utc", pd.to_datetime(((table["t_s"] + self.t0) * 1e9).astype("int64"), unit="ns", utc=True))
            tables.append(table)
        return pd.concat(tables, ignore_index=True) if tables else pd.DataFrame()

    def _cam(self, name: str) -> dict:
        return (self.cfg or {}).get("devices", {}).get(name, {})
