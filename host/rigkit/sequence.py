# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A series of runs carried out by itself: each with its own settings, length and load, with a check
beforehand that the cards and the time allow it.

    plan = sequence.Plan(cfg, lib, [
        {"name": "at rest",   "duration_s": 300, "load": None},
        {"name": "full load", "duration_s": 900, "load": "burst"},
        {"name": "quiet mic", "duration_s": 300, "set": {"devices.mic_left.settings.digital_gain_db": 6}},
    ], gap_s=30)
    plan.table(rig.storage_free())             # what each step writes, and whether the cards hold all of it
    runner = sequence.Runner(rig, SESSIONS, plan, testpc=testpc, live=livesess).start()
    runner.status()                            # runner.skip() ends the step in hand, runner.abort() the series

Each step becomes a session of its own (``rigkit.session.new_session``, with the step before as its
parent, so the changes between steps are on record), is sent to the loggers, armed, left to record
for its length and stopped. A step with ``load`` starts the test PC's load jobs for its length.
A logger that faults or stops answering ends the step early (``stop_on_fault``); the series goes on
with the next step unless ``abort_on_fault`` is set.
"""

from __future__ import annotations

import threading
import time

from . import config as cfgmod
from .storage import stream_table


class Plan:
    def __init__(self, cfg: dict, lib, steps: list[dict], gap_s: float = 30.0, overhead: float = 1.05, margin: float = 1.25):
        """``steps``: dicts with ``name``, ``duration_s`` and optionally ``set`` ({dotted config path: value},
        applied on top of the step before), ``load`` (None, "burst" for the configured load jobs, or a
        burst specification) and ``note``. ``overhead`` and ``margin`` as in ``storage.storage_check`` (assumed)."""
        self.cfg, self.lib, self.gap_s, self.overhead, self.margin = cfg, lib, float(gap_s), overhead, margin
        self.steps = []
        current = cfg
        for k, step in enumerate(steps):
            if float(step.get("duration_s", 0)) <= 0:
                raise ValueError(f"step {k} ({step.get('name')}): duration_s must be above 0")
            for path, value in (step.get("set") or {}).items():
                current = cfgmod.set_value(current, path, value)
            problems = cfgmod.validate(current, lib)
            if problems:
                raise ValueError(f"step {k} ({step.get('name')}): the configuration is not valid after its changes: {problems[:3]}")
            self.steps.append({"name": step.get("name") or f"step {k + 1}", "duration_s": float(step["duration_s"]),
                               "set": dict(step.get("set") or {}), "load": step.get("load"), "note": step.get("note", ""),
                               "cfg": current})

    @property
    def total_s(self) -> float:
        return sum(s["duration_s"] for s in self.steps) + self.gap_s * max(len(self.steps) - 1, 0)

    def table(self, free_bytes: dict | None = None):
        """One row per step: when it starts, how long it runs, what each logger writes in it, and what is
        then left on each card (with ``free_bytes`` = node -> free bytes, as ``rig.storage_free()`` gives)."""
        import pandas as pd

        left = {n: v for n, v in (free_bytes or {}).items()}
        rows, at = [], 0.0
        for k, step in enumerate(self.steps):
            rates = stream_table(step["cfg"], self.lib).groupby("node")["bytes_per_s"].sum()
            row = {"step": k + 1, "name": step["name"], "starts_at_s": at, "duration_s": step["duration_s"],
                   "load": "none" if not step["load"] else step["load"] if isinstance(step["load"], str) else "custom",
                   "changes": len(step["set"])}
            fits = True
            for node, rate in rates.items():
                need = rate * step["duration_s"] * self.overhead
                row[f"{node}_MB"] = need / 1e6
                if left.get(node) is not None:
                    left[node] -= need
                    row[f"{node}_left_MB"] = left[node] / 1e6
                    fits &= left[node] >= need * (self.margin - 1)
            row["fits"] = fits if free_bytes else None
            rows.append(row)
            at += step["duration_s"] + self.gap_s
        return pd.DataFrame(rows)

    def check(self, free_bytes: dict | None = None, available_s: float | None = None) -> list[str]:
        """What stands in the way of the series: cards too small, time too short, free space not known."""
        problems = []
        table = self.table(free_bytes)
        if free_bytes is not None:
            unknown = sorted(n for n, v in free_bytes.items() if v is None)
            if unknown:
                problems.append(f"free space not reported by: {', '.join(unknown)}")
            for row in table.itertuples():
                if row.fits is False:
                    short = [c[:-8] for c in table.columns if c.endswith("_left_MB") and getattr(row, c) < 0]
                    problems.append(f"step {row.step} ({row.name}): " + (f"card full on {', '.join(short)}" if short else
                                                                         "fits, but leaves less than the margin"))
        if available_s is not None and self.total_s > available_s:
            problems.append(f"the series takes {self.total_s:.0f} s, {self.total_s - available_s:.0f} s more than the {available_s:.0f} s available")
        return problems


class Runner:
    """Carries a plan out in the background. ``sleep`` and ``clock`` can be replaced in tests."""

    def __init__(self, rig, sessions_root, plan: Plan, testpc=None, live=None, conditions=None, stop_on_fault: bool = True,
                 abort_on_fault: bool = False, start_in_s: float = 3.0, poll_s: float = 2.0, burst_spec: dict | None = None):
        self.rig, self.root, self.plan, self.testpc, self.live, self.conditions = rig, sessions_root, plan, testpc, live, conditions
        self.stop_on_fault, self.abort_on_fault, self.start_in_s, self.poll_s = stop_on_fault, abort_on_fault, start_in_s, poll_s
        self.burst_spec = burst_spec
        self.log: list[dict] = []
        self.sessions: list = []
        self.state, self.step, self.step_started = "not started", -1, 0.0
        self._abort, self._skip = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def _say(self, text: str, level: str = "note", **extra) -> None:
        self.log.append({"utc": time.time(), "step": self.step + 1, "text": text, "level": level, **extra})
        if self.live is not None:
            try:
                self.live.source.mark(text, level, key="sequence")
            except (AttributeError, ValueError):
                pass
        if self.conditions is not None and level == "note":
            self.conditions.operation(text, ends_steady=False, source="sequence")

    def start(self) -> "Runner":
        if self._thread and self._thread.is_alive():
            raise RuntimeError("the series is already running")
        self._abort.clear()
        self._thread = threading.Thread(target=self._run, name="rigkit-sequence", daemon=True)
        self._thread.start()
        return self

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def skip(self) -> None:
        """End the step in hand now and go on with the next."""
        self._skip.set()

    def abort(self) -> None:
        """End the step in hand and the series."""
        self._abort.set()

    def wait(self, timeout: float | None = None) -> bool:
        if self._thread:
            self._thread.join(timeout)
        return not self.running()

    def status(self) -> dict:
        step = self.plan.steps[self.step] if 0 <= self.step < len(self.plan.steps) else None
        elapsed = time.time() - self.step_started if step and self.state == "recording" else 0.0
        return {"state": self.state, "step": self.step + 1, "of": len(self.plan.steps), "name": step["name"] if step else None,
                "elapsed_s": elapsed, "remaining_s": max(step["duration_s"] - elapsed, 0.0) if step and self.state == "recording" else None,
                "sessions": [s.folder.name for s in self.sessions]}

    def _faulted(self) -> str | None:
        try:
            status = self.rig.status_all()
        except Exception as exc:                       # a bus error is a reason to look, not to crash the series
            return f"status could not be read: {exc}"
        for row in status.to_dict("records") if hasattr(status, "to_dict") else status:
            state = str(row.get("state"))
            if state not in ("running", "None") and row.get("node") in self.rig.remote_nodes():
                return f"{row.get('node')} is {state}"
        return None

    def _run(self) -> None:
        from .session import new_session

        parent = None
        try:
            for k, step in enumerate(self.plan.steps):
                if self._abort.is_set():
                    break
                self.step, self.state = k, "preparing"
                self._skip.clear()
                session = new_session(step["cfg"], self.root, name=f"{step['cfg']['experiment']['name']}-{k + 1:02d}", parent=parent)
                parent = session
                self.sessions.append(session)
                self.rig.cfg = step["cfg"]
                for node in self.rig.remote_nodes():
                    self.rig.push_config(node)
                self.rig.time_sync(count=3, interval_s=0.05)
                run_id = session.folder.name
                start_utc_ns = self.rig.arm(run_id, start_in_s=self.start_in_s)
                session.log("armed", run_id=run_id, start_utc_ns=start_utc_ns, step=k + 1, name=step["name"], note=step["note"],
                            changes=step["set"])
                self._say(f"sequence step {k + 1} of {len(self.plan.steps)}: {step['name']} started ({step['duration_s']:.0f} s)")
                if step["load"] and self.testpc is not None:
                    spec = step["load"] if isinstance(step["load"], dict) else self.burst_spec
                    self.testpc.call("burst_start", **({"spec": spec} if spec else {}))
                self.state, self.step_started = "recording", time.time()
                ended, deadline = "ran its length", time.monotonic() + self.start_in_s + step["duration_s"]
                while time.monotonic() < deadline:
                    if self._abort.wait(min(self.poll_s, max(deadline - time.monotonic(), 0))):
                        ended = "aborted"
                        break
                    if self._skip.is_set():
                        ended = "skipped by the operator"
                        break
                    fault = self._faulted() if self.stop_on_fault else None
                    if fault:
                        ended = f"ended early: {fault}"
                        break
                self.state = "stopping"
                if step["load"] and self.testpc is not None:
                    self.testpc.call("burst_stop")
                self.rig.stop()
                session.log("stopped", run_id=run_id, ended=ended)
                self._say(f"sequence step {k + 1}: {step['name']} {ended}", "note" if ended == "ran its length" else "warning")
                if ended.startswith("ended early") and self.abort_on_fault:
                    self._abort.set()
                if k + 1 < len(self.plan.steps) and not self._abort.is_set():
                    self.state = "between steps"
                    self._abort.wait(self.plan.gap_s)
            self.state = "aborted" if self._abort.is_set() else "finished"
        except Exception as exc:
            self.state = f"failed: {type(exc).__name__}: {exc}"
            self._say(f"sequence stopped by an error: {exc}", "error")
            try:
                self.rig.stop()
            except Exception:
                pass
