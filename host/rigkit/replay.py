# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Replay recorded data into a ``LiveStore``, so the dashboard shows a finished run as it happened.

Sources found in a session folder (and its ``testpc`` subfolder):

* run files (``*.rkr``): every stream at its full recorded rate. For each window the replay gives
  the same statistics as the live view, plus a waveform reduced to ``wave_rate_hz`` and a spectrum.
* ``gpu_log.csv`` and ``perf_log.csv`` from the test PC,
* ``burst.jsonl`` and ``events.json`` from the test PC: every load job that did not end as ok and
  every event Windows recorded, as marks,
* ``live.jsonl``: the node status, link rows, marks and test PC events the collector recorded, and its
  sensor statistics and reduced live signal for any sensor whose run file is not in the folder (still
  on a logger's card).

Run files are read block by block, so their size does not matter. The speed can be changed and
the replay paused or restarted while it plays.
"""

from __future__ import annotations

import heapq
import threading
import time
from pathlib import Path

import numpy as np

from . import live as livemod
from .runfile import SAMPLES, TIME_PAIR, scan_run


def reduce_wave(x: np.ndarray, rate_hz: float, wave_rate_hz: float) -> tuple[np.ndarray, float]:
    """Mean of each group of samples, to about ``wave_rate_hz``: a plain low-pass for display."""
    step = max(int(round(rate_hz / wave_rate_hz)), 1)
    n = (len(x) // step) * step
    if n == 0:
        return x[:0], rate_hz / step
    return x[:n].reshape(n // step, step, x.shape[1]).mean(axis=1), rate_hz / step


def spectrum_bins(x: np.ndarray, rate_hz: float, bins: int = 160, f_min: float | None = None):
    """Amplitude spectrum (RMS per FFT line, Hann window, mean removed) reduced to log-spaced bins.

    Each bin holds the largest line inside it, so a narrow peak keeps its height. Returns
    (bin centre frequencies in Hz, array of shape (bins, channels)).
    """
    n = len(x)
    if n < 16:
        return np.zeros(0), np.zeros((0, x.shape[1]))
    window = np.hanning(n)[:, None]
    amp = np.abs(np.fft.rfft((x - x.mean(axis=0)) * window, axis=0)) * (np.sqrt(2) / window.sum())
    freq = np.fft.rfftfreq(n, 1.0 / rate_hz)
    lo = f_min or freq[1]
    edges = np.geomspace(lo, freq[-1], bins + 1)
    idx = np.searchsorted(freq, edges)
    centres, out = [], []
    for k in range(bins):
        a, b = idx[k], max(idx[k + 1], idx[k] + 1)
        if a >= len(freq):
            break
        if idx[k + 1] > idx[k] or not centres:
            centres.append(float(np.sqrt(edges[k] * edges[k + 1])))
            out.append(amp[a:b].max(axis=0))
    return np.array(centres), np.array(out)


def run_clock(path) -> tuple[dict, callable]:
    """A run file's header and a function from node microseconds to UTC seconds.

    Uses the file's time marks; with fewer than two, the header's start time and the first block.
    """
    from .timesync import fit_clock

    blocks = scan_run(path, payload_types=(TIME_PAIR,))
    header = next(blocks)
    pairs, first = [], None
    for btype, _stream, t_us, _seq, _flags, payload in blocks:
        if first is None and btype == SAMPLES:
            first = t_us
        if btype == TIME_PAIR and payload:
            pairs.append((t_us, int.from_bytes(payload[:8], "little")))
    if len(pairs) >= 2:
        to_ns = fit_clock(pairs)["to_utc_ns"]
        return header, lambda t_us: float(to_ns(t_us)) / 1e9
    start_s = (header.get("start_utc_ns") or 0) / 1e9
    first = first or 0
    return header, lambda t_us: start_s + (t_us - first) / 1e6


def run_events(path, reorder_s: float = 5.0, **options):
    """Events of one run file in time order: ``stats`` and ``wave`` per window, ``spectrum`` per period.

    A logger writes its streams in pieces, one stream after another, so neighbouring blocks in the
    file can be up to a buffer's length apart in time. Events are held for ``reorder_s`` and sorted.
    """
    held, newest, count = [], float("-inf"), 0
    for event in _run_events(path, **options):
        count += 1
        heapq.heappush(held, (event["t"], count, event))
        newest = max(newest, event["t"])
        while held and held[0][0] < newest - reorder_s:
            yield heapq.heappop(held)[2]
    while held:
        yield heapq.heappop(held)[2]


def _run_events(path, window_s: float = 0.5, wave_rate_hz: float = 200.0, spectrum_period_s: float = 1.0,
                spectrum_samples: int = 8192):
    header, to_utc = run_clock(path)
    streams = header["streams"]
    pending = [[] for _ in streams]            # blocks waiting for a full window
    have = [0] * len(streams)
    t_window = [None] * len(streams)
    history = [None] * len(streams)            # newest samples for the spectrum
    t_spec = [None] * len(streams)
    blocks = scan_run(path)
    next(blocks)
    for btype, si, t_us, _seq, flags, payload in blocks:
        if btype != SAMPLES or si >= len(streams) or not payload:
            continue
        s = streams[si]
        channels, rate = len(s["channels"]), float(s["rate_hz"])
        data = np.frombuffer(payload, dtype=np.dtype(s["dtype"]).newbyteorder("<")).reshape(-1, channels)
        if t_window[si] is None:
            t_window[si] = t_us
        pending[si].append(data)
        have[si] += len(data)
        need = max(int(rate * window_s), 1)
        while have[si] >= need:
            x_all = np.concatenate(pending[si])
            x = x_all[:need].astype(np.float64) * s.get("scale", 1.0)
            rest = x_all[need:]
            pending[si], have[si] = ([rest] if len(rest) else []), len(rest)
            t = to_utc(t_window[si])
            t_window[si] = t_window[si] + int(need / rate * 1e6)
            key = s["device"]
            yield {"t": t, "kind": "stats", "key": key, "n": need, "unit": s.get("unit", ""), "channels": s["channels"],
                   "mean": x.mean(axis=0), "rms": x.std(axis=0), "min": x.min(axis=0), "max": x.max(axis=0),
                   "lost": bool(flags & 1)}
            if rate > 2:
                wave, wave_rate = reduce_wave(x, rate, wave_rate_hz)
                if len(wave):
                    yield {"t": t, "kind": "wave", "key": key, "rate_hz": wave_rate, "unit": s.get("unit", ""),
                           "channels": s["channels"], "samples": np.round(wave, 5).T}
                h = x if history[si] is None else np.concatenate([history[si], x])[-spectrum_samples:]
                history[si] = h
                if t_spec[si] is None or t - t_spec[si] >= spectrum_period_s:
                    t_spec[si] = t
                    freq, amp = spectrum_bins(h, rate)
                    if len(freq):
                        yield {"t": t, "kind": "spectrum", "key": key, "unit": s.get("unit", ""),
                               "channels": s["channels"], "freq_hz": np.round(freq, 3), "amp": amp.T}


def _csv_events(path, kind_key: str, time_parser):
    """Rows of a test PC log as ``testpc`` events."""
    import csv
    import re

    from .windiag import short_perf

    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        rows = csv.reader(f, skipinitialspace=True)
        names = [re.sub(r"^\\\\[^\\]+", "", re.sub(r"\s*\[.*\]$", "", h.strip())) for h in next(rows, [])]
        for row in rows:
            if len(row) != len(names):
                continue
            t = time_parser(row[0])
            if t is None:
                continue
            values = {}
            for name, value in zip(names[1:], row[1:]):
                try:
                    values[name] = float(value)
                except ValueError:
                    values[name] = value.strip()
            yield {"t": t, "kind": "testpc", "key": "", kind_key: short_perf(values) if kind_key == "perf" else values}


def _parse_time(fmt: str, utc_offset_s: float):
    from datetime import datetime, timezone

    def parse(text: str):
        try:
            return datetime.strptime(text.strip(), fmt).replace(tzinfo=timezone.utc).timestamp() - utc_offset_s
        except ValueError:
            return None
    return parse


def find_sources(folder) -> dict:
    folder = Path(folder)
    return {"runs": sorted(folder.rglob("*.rkr")), "gpu": sorted(folder.rglob("gpu_log.csv")),
            "perf": sorted(folder.rglob("perf_log.csv")), "live": sorted(folder.rglob("live.jsonl")),
            "jobs": sorted(folder.rglob("burst.jsonl")), "windows": sorted(folder.rglob("events.json"))}


BAD_WINDOWS_EVENTS = {"hardware_fatal", "gpu_driver_error", "gpu_driver_reset", "unexpected_restart", "system_crash",
                      "storage_error"}


def job_marks(path):
    """One mark per load job that did not end as ok, at the job's own end time."""
    import json

    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("header") or row.get("outcome") in (None, "ok") or not row.get("end_utc_ns"):
            continue
        out.append({"t": row["end_utc_ns"] / 1e9, "kind": "mark", "key": "testpc", "level": "error", "source": "burst",
                    "text": f"test PC: load job {row.get('kernel', '')} ended as {row['outcome'].replace('_', ' ')}"})
    return sorted(out, key=lambda e: e["t"])


def windows_marks(path):
    """One mark per event Windows recorded (``events.json`` from the test PC agent)."""
    import json
    from datetime import datetime, timezone

    out = []
    for e in json.loads(Path(path).read_text(encoding="utf-8")):
        try:
            when = datetime.fromisoformat(str(e.get("utc")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        kind = e.get("class", "other")
        out.append({"t": when.timestamp(), "kind": "mark", "key": "testpc",
                    "level": "error" if kind in BAD_WINDOWS_EVENTS else "warning",
                    "text": f"Windows: {kind.replace('_', ' ')} ({e.get('provider')} {e.get('id')})"})
    return sorted(out, key=lambda e: e["t"])


class Replay:
    """Plays a session folder into a store.

    ``testpc_utc_offset_s`` is the test PC's local time minus UTC (its logs carry local time);
    for example -6 * 3600 for US Central standard time.
    """

    def __init__(self, store: livemod.LiveStore, folder, speed: float = 1.0, loop: bool = False,
                 testpc_utc_offset_s: float = 0.0, **run_options):
        self.store, self.folder, self.loop = store, Path(folder), loop
        self.sources = find_sources(folder)
        self.run_options, self.testpc_utc_offset_s = run_options, testpc_utc_offset_s
        self.settings = {"replay_speed": float(speed), "paused": False}
        self.position_s = 0.0
        self._restart = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        devices, nodes = {}, []
        for path in self.sources["runs"]:
            header = next(scan_run(path, payload_types=()))
            nodes.append(header.get("node"))
            for s in header["streams"]:
                devices[s["device"]] = {"node": header.get("node"), "kind": s.get("kind", ""), "channels": s["channels"],
                                        "rate_hz": s["rate_hz"], "label": s["device"]}
            if header.get("simulated"):
                store.set_meta(simulated=True)
        self.covered = set(devices)
        store.set_meta(devices=devices, nodes=sorted({n for n in nodes if n}), mode="replay",
                       experiment=self.folder.name, speeds=[0.25, 0.5, 1, 2, 5, 10, 30, 60])

    def events(self):
        """All events of the folder, merged in time order."""
        streams = [run_events(p, **self.run_options) for p in self.sources["runs"]]
        streams += [_csv_events(p, "gpu", _parse_time("%Y/%m/%d %H:%M:%S.%f", self.testpc_utc_offset_s))
                    for p in self.sources["gpu"]]
        streams += [_csv_events(p, "perf", _parse_time("%m/%d/%Y %H:%M:%S.%f", self.testpc_utc_offset_s))
                    for p in self.sources["perf"]]
        streams += [iter(job_marks(p)) for p in self.sources["jobs"]]
        streams += [iter(windows_marks(p)) for p in self.sources["windows"]]
        for p in self.sources["live"]:
            # Sensor statistics recorded live are used only for sensors no run file here covers, and marks
            # counted from the load jobs only when the job file itself is not here.
            recorded = [e for e in livemod.read_log(p) if e.get("kind") in ("status", "testpc", "bus", "note", "links")
                        or (e.get("kind") == "mark" and not (self.sources["jobs"] and e.get("source") == "burst"))
                        or (e.get("kind") in ("stats", "wave", "spectrum") and e.get("key") not in self.covered)]
            streams.append(iter(recorded))
        return heapq.merge(*streams, key=lambda e: e["t"])

    def set(self, **changes) -> dict:
        for key, value in changes.items():
            if key == "replay_speed":
                self.settings[key] = min(max(float(value), 0.01), 1000.0)
            elif key == "paused":
                self.settings[key] = bool(value)
            elif key == "restart":
                self._restart.set()
            else:
                raise ValueError(f"unknown setting '{key}'")
        return dict(self.settings)

    def start(self) -> "Replay":
        if not (self._thread and self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="rigkit-replay", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._restart.set()
        if self._thread:
            self._thread.join(timeout=5)

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._restart.clear()
            self.store.clear()
            self.store.push("replay", state="playing", log=False, t=0)
            t_first = t_prev = None
            for event in self.events():
                if self._stop.is_set() or self._restart.is_set():
                    break
                t = event["t"]
                if t_first is None:
                    t_first = t_prev = t
                wait = (t - t_prev) / self.settings["replay_speed"]
                while (wait > 0 or self.settings["paused"]) and not (self._stop.is_set() or self._restart.is_set()):
                    step = min(wait, 0.05) if not self.settings["paused"] else 0.05
                    time.sleep(step)
                    if not self.settings["paused"]:
                        wait -= step
                t_prev = t
                self.position_s = t - t_first
                data = {k: v for k, v in event.items() if k not in ("id", "t", "kind", "key")}
                self.store.push(event["kind"], event.get("key", ""), t=t, log=False, **data)
            else:
                self.store.push("replay", state="finished", log=False, t=t_prev or 0)
                if not self.loop:
                    self._restart.wait()      # stay at the end until asked to restart or stopped
                    if self._stop.is_set():
                        return
