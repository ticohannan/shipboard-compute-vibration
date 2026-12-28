# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Burst load: a stream of short-lived compute processes, each with a checkable answer.

Every job is its own process (``python -m rigkit.burstjob``), so a job that crashes, hangs or
computes a wrong answer is one recorded line and the stream carries on. The record per job is:
start and end time (UTC), duration, how it ended (ok, wrong_result, self_check_failed, crash,
timeout, bad_output), exit code and the tail of its error text.

A specification::

    {"limits": {"cpu": 8, "ram": 2, "gpu": 1},       # simultaneous jobs per resource class
     "timeout_s": 60, "seed": 1,
     "mix": [{"kernel": "cpu_int_matmul", "weight": 3, "n": 384, "rounds": 4},
             {"kernel": "ram_pattern", "weight": 1, "size_mb": 2048, "hold_s": 1.0},
             {"kernel": "gpu_int_matmul", "weight": 2, "n": 1024, "rounds": 8}]}

The limits choose what is saturated: CPU cores, system memory, the GPU, or a combination.
Before the stream starts, each mix entry runs once to give the reference answer.
"""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import clocks
from .burstjob import KERNEL_CLASS

# Windows exit codes of a process the system stopped (NTSTATUS), as unsigned 32-bit.
NTSTATUS = {0xC0000005: "ACCESS_VIOLATION", 0xC000001D: "ILLEGAL_INSTRUCTION", 0xC0000006: "IN_PAGE_ERROR",
            0xC0000017: "NO_MEMORY", 0xC0000094: "INTEGER_DIVIDE_BY_ZERO", 0xC00000FD: "STACK_OVERFLOW",
            0xC0000374: "HEAP_CORRUPTION", 0xC0000409: "STACK_BUFFER_OVERRUN", 0xC000013A: "CONTROL_C_EXIT",
            0xC0000142: "DLL_INIT_FAILED", 0xC0000135: "DLL_NOT_FOUND"}


def describe_exit(code: int | None) -> str:
    if code is None:
        return "still running"
    if code == 0:
        return "exit 0"
    if code < 0:
        import signal

        try:
            return f"signal {signal.Signals(-code).name}"
        except ValueError:
            return f"signal {-code}"
    name = NTSTATUS.get(code & 0xFFFFFFFF)
    return f"0x{code & 0xFFFFFFFF:08X} {name}" if name else f"exit {code}"


def _job_env() -> dict:
    env = dict(os.environ)
    host = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = host + os.pathsep + env.get("PYTHONPATH", "")
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        env.setdefault(var, "1")      # one core per job: the limits decide how many cores are busy
    env["NO_COLOR"] = "1"             # plain error text in the records
    return env


class BurstRunner:
    def __init__(self, spec: dict, out_path, python: str = sys.executable, clock=clocks.time_ns):
        self.spec, self.out_path, self.python, self.clock = spec, Path(out_path), python, clock
        self.mix = spec["mix"]
        self.limits = {"cpu": 1, **spec.get("limits", {})}
        self.timeout_s = float(spec.get("timeout_s", 60))
        self.golden: dict[int, str | None] = {}
        self.counts: dict[str, int] = {}
        self._rng = random.Random(spec.get("seed", 1))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._job = 0
        self._lock = threading.Lock()

    # ---- one job ---------------------------------------------------------------------------
    def _launch(self, entry: int):
        params = {k: v for k, v in self.mix[entry].items() if k != "weight"}
        self._job += 1
        proc = subprocess.Popen([self.python, "-m", "rigkit.burstjob", json.dumps(params)], env=_job_env(),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return {"proc": proc, "entry": entry, "job": self._job, "start_utc_ns": self.clock(), "t0": clocks.monotonic()}

    def _finish(self, job: dict, timed_out: bool = False) -> dict:
        proc = job["proc"]
        if timed_out:
            proc.kill()
        out, err = proc.communicate()
        record = {"job": job["job"], "kernel": self.mix[job["entry"]]["kernel"], "entry": job["entry"],
                  "start_utc_ns": job["start_utc_ns"], "end_utc_ns": self.clock(),
                  "wall_s": round(clocks.monotonic() - job["t0"], 4), "compute_s": None, "returncode": proc.returncode,
                  "exit": describe_exit(proc.returncode), "detail": None, "stderr_tail": err[-400:] if err else ""}
        if timed_out:
            record["outcome"] = "timeout"
        elif proc.returncode != 0:
            record["outcome"] = "crash"
        else:
            try:
                result = json.loads(out.strip().splitlines()[-1])
                record["compute_s"] = round(result["seconds"], 4)
                record["detail"] = result.get("metrics")
                golden = self.golden.get(job["entry"], "unset")
                if not result["ok"]:
                    record["outcome"] = "self_check_failed"
                elif golden != "unset" and result.get("digest") != golden:
                    record["outcome"] = "wrong_result"
                    record["detail"] = {"digest": result.get("digest"), "expected": golden, **(result.get("metrics") or {})}
                else:
                    record["outcome"] = "ok"
                record["_digest"] = result.get("digest")
            except (ValueError, IndexError, KeyError, TypeError):
                record["outcome"] = "bad_output"
                record["detail"] = {"stdout_tail": out[-200:]}
        return record

    def _write(self, record: dict) -> None:
        record = {k: v for k, v in record.items() if not k.startswith("_")}
        with self._lock:
            self.counts[record["outcome"]] = self.counts.get(record["outcome"], 0) + 1
            with self.out_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")

    # ---- reference answers ---------------------------------------------------------------------
    def reference(self) -> list[dict]:
        """Run every mix entry once, alone, and keep its answer. Do this while the rig is at rest."""
        rows = []
        for entry in range(len(self.mix)):
            job = self._launch(entry)
            try:
                job["proc"].wait(timeout=self.timeout_s)
                record = self._finish(job)
            except subprocess.TimeoutExpired:
                record = self._finish(job, timed_out=True)
            if record["outcome"] == "ok":
                self.golden[entry] = record["_digest"]
            rows.append({"entry": entry, "kernel": record["kernel"], "outcome": record["outcome"],
                         "wall_s": record["wall_s"], "compute_s": record["compute_s"], "exit": record["exit"],
                         "stderr_tail": record["stderr_tail"][-200:]})
        with self.out_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"header": True, "spec": self.spec, "reference": rows, "utc_ns": self.clock(),
                                "python": sys.version.split()[0]}) + "\n")
        return rows

    # ---- the stream ---------------------------------------------------------------------------------
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.timeout_s + 10)

    def _loop(self) -> None:
        active: list[dict] = []
        # A mix entry takes part when its reference run succeeded (or it is a deliberate fault for testing).
        by_class = {c: [i for i, m in enumerate(self.mix)
                        if KERNEL_CLASS.get(m["kernel"], "cpu") == c and (i in self.golden or m["kernel"] == "fault")]
                    for c in self.limits}
        weights = {c: [self.mix[i].get("weight", 1) for i in entries] for c, entries in by_class.items()}
        deadline = time.monotonic() + self.spec["duration_s"] if self.spec.get("duration_s") else None
        while True:
            for job in list(active):
                timed_out = clocks.monotonic() - job["t0"] > self.timeout_s
                if job["proc"].poll() is not None or timed_out:
                    active.remove(job)
                    self._write(self._finish(job, timed_out=timed_out))
            stopping = self._stop.is_set() or (deadline is not None and time.monotonic() >= deadline)
            if stopping and not active:
                return
            if not stopping:
                for cls, limit in self.limits.items():
                    busy = sum(1 for j in active if KERNEL_CLASS.get(self.mix[j["entry"]]["kernel"], "cpu") == cls)
                    while by_class[cls] and busy < limit:
                        active.append(self._launch(self._rng.choices(by_class[cls], weights[cls])[0]))
                        busy += 1
            time.sleep(0.005)


def read_results(path):
    """Burst results as (header dict, DataFrame with one row per job)."""
    import pandas as pd

    header, rows = None, []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        if entry.get("header"):
            header = entry
        else:
            rows.append(entry)
    frame = pd.DataFrame(rows)
    if len(frame):
        frame["start_utc"] = pd.to_datetime(frame.start_utc_ns, unit="ns", utc=True)
        frame["end_utc"] = pd.to_datetime(frame.end_utc_ns, unit="ns", utc=True)
    return header, frame


def summarize(frame, window_s: float = 10.0):
    """Per time window and kernel: jobs finished, failures by kind, and the slowdown against the run's own median.

    ``slowdown`` = median job time in the window / median job time of that kernel over the whole run;
    1.0 means no change. Join these windows with the vibration data on UTC.
    """
    import pandas as pd

    if not len(frame):
        return pd.DataFrame()
    frame = frame.copy()
    frame["window"] = frame.end_utc.dt.floor(f"{int(window_s * 1000)}ms")
    baseline = frame[frame.outcome == "ok"].groupby("kernel").wall_s.median()
    rows = []
    for (window, kernel), g in frame.groupby(["window", "kernel"]):
        ok = g[g.outcome == "ok"]
        row = {"window_utc": window, "kernel": kernel, "jobs": len(g), "ok": len(ok),
               "jobs_per_s": len(g) / window_s,
               "median_wall_s": ok.wall_s.median() if len(ok) else None,
               "slowdown": ok.wall_s.median() / baseline[kernel] if len(ok) and kernel in baseline else None}
        for kind in ("wrong_result", "self_check_failed", "crash", "timeout", "bad_output"):
            row[kind] = int((g.outcome == kind).sum())
        rows.append(row)
    return pd.DataFrame(rows)
