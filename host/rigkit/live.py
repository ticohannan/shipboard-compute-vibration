# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Live monitoring while an experiment runs: a background collector and the store it fills.

The collector polls, each at its own period:

* every node's STATUS (state, dropped samples, error counters, storage),
* PEEK statistics of every enabled sensor (mean, RMS, minimum, maximum of the latest block),
* the test PC agent's latest diagnostics row,
* the rows of a link-status board (``rigkit.heartbeat.Board``), when one is given,
* for sensors whose live signal is switched on, the reduced samples the logger has gathered (LIVE):
  a waveform at ``live_rate_hz`` and, from the last seconds of it, a spectrum up to half that rate,

and puts each answer into a ``LiveStore`` as one event. Changes worth a second look become ``mark``
events with a time, a level (note, warning, error) and a sentence: a logger changing state or going
silent, samples dropped, bus or card errors counted, a load job with a wrong answer, the GPU's link
changing, a link of the status board changing, and whatever the operator types in (``Collector.mark``).
The page draws marks as lines across every time plot. The dashboard page (``rigkit.dashboard``)
and the notebook read the store; ``rigkit.replay`` fills the same store from recorded files.

Rules it keeps:

* It only reads, with one exception that is off unless asked for: with ``preview`` on it asks idle
  nodes to sample without recording, so that statistics and the live signal are there before a run.
  It never arms, stops or captures, never touches a node that is armed or recording, and ends only
  the previews it started.
* Every period and every sensor's on/off switch can be changed while it runs (``Collector.set``);
  each change is itself an event, so the record shows what was being polled when.
* Polling never queues up. A poll that is due while the bus is busy is skipped, and when the
  collector's own share of bus time passes ``bus_share_limit`` it polls node status only.
* Each exchange takes the bus lock for one request, so notebook cells keep working beside it.
* A poll is sent once, with a short wait and no retry: a missed answer is simply a gap. A node that
  does not answer is asked again only every ``DOWN_RETRY_S``, and its sensors wait until it does,
  so a dead node costs little bus time.
"""

from __future__ import annotations

import json
import math
import shutil
import threading
import time
from collections import deque
from pathlib import Path

from . import clocks
from .protocol import Msg
from .transport import BusError, NodeError

PERIODS_S = [0.25, 0.5, 1.0, 2.0, 4.0, 10.0]     # the choices offered in the menus
LIVE_RATES_HZ = [10, 25, 50, 100, 200, 1000, 100000]   # live signal: choices offered in the menus
# The last two ask for more than a slow bus can carry without gaps (100000 means "as recorded"). The
# logger then hands out the newest stretch it holds each time: short snapshots with gaps between them,
# good for a spectrum of the whole band, averaged over the last ``spectrum_average`` snapshots.
SLOW_KINDS = {"temperature", "gps"}              # sensors with at most one new reading a second
SENSOR_KINDS = {"accelerometer", "imu", "microphone", "temperature", "current"}

# One-tap buttons on the page for what the operator sees happen (example set; an experiment file sets its
# own under experiment.operator_buttons, as texts or {"text": ..., "ends_steady": false}).
OPERATOR_BUTTONS = ["Engine start", "Engine stop", "Generator on", "Generator off", "Course change", "Speed change",
                    {"text": "Impact felt", "ends_steady": False}, {"text": "People at the rig", "ends_steady": False},
                    {"text": "Power dip seen", "ends_steady": False}, {"text": "UPS on battery", "ends_steady": False},
                    {"text": "Power back to normal", "ends_steady": False}]

DEFAULTS = {
    "status_period_s": 1.0,      # node state and counters
    "stats_period_s": 1.0,       # sensor statistics, fast sensors
    "slow_period_s": 2.0,        # sensor statistics, SLOW_KINDS
    "testpc_period_s": 1.0,      # test PC diagnostics row
    "bus_share_limit": 0.5,      # above this share of bus time, sensor statistics pause (assumed limit)
    "paused": False,             # True: nothing is polled
    "devices": {},               # device id -> polled or not
    "live": {},                  # device id -> reduced live signal on or off (all off at the start)
    "live_rate_hz": 50.0,        # rate the loggers reduce to; the logger picks the nearest it can make
    "live_period_s": 0.5,        # how often the gathered samples are fetched
    "live_rates": {},            # device id -> its own rate, where it differs from live_rate_hz
    "spectrum_average": 8,       # snapshots averaged into the spectrum when the live signal has gaps
    "preview": False,            # True: idle loggers sample without recording, for the page before a run
}


class LiveStore:
    """Events in arrival order, each with a rising ``id``. Readers ask for everything after an id."""

    def __init__(self, maxlen: int = 40000, log_path=None):
        self._events: deque = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._next = 1
        self.meta: dict = {}
        self.log_path = Path(log_path) if log_path else None
        self.listeners: list = []      # called with every event after it is stored (must not block)

    def set_meta(self, **meta) -> None:
        with self._lock:
            self.meta = {**self.meta, **meta}

    def push(self, kind: str, key: str = "", t: float | None = None, log: bool = True, **data) -> dict:
        """Add one event. ``t`` is UTC in seconds (now when omitted)."""
        event = {"id": 0, "t": time.time() if t is None else float(t), "kind": kind, "key": key, **_clean(data)}
        with self._lock:
            event["id"] = self._next
            self._next += 1
            self._events.append(event)
            if log and self.log_path:
                with self.log_path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(event, separators=(",", ":")) + "\n")
        for listener in self.listeners:
            listener(event)
        return event

    def reload(self, kinds=("mark", "alarm", "status", "stats", "testpc", "links"), newest: int = 6000) -> int:
        """Take up the events an earlier display wrote to the log, so a display started again (after the
        notebook was restarted during a run) shows what went before. Returns how many were taken."""
        if not (self.log_path and self.log_path.exists()):
            return 0
        events = [e for e in read_log(self.log_path) if e.get("kind") in kinds][-newest:]
        with self._lock:
            for event in events:
                event["id"] = self._next
                self._next += 1
                self._events.append(event)
        return len(events)

    def since(self, last_id: int = 0, limit: int = 4000) -> list[dict]:
        with self._lock:
            if not self._events or self._events[-1]["id"] <= last_id:
                return []
            first = self._events[0]["id"]
            start = max(last_id + 1 - first, 0)
            out = [self._events[i] for i in range(start, len(self._events))]
        return out[-limit:]

    def latest(self, kind: str, key: str = "") -> dict | None:
        with self._lock:
            for event in reversed(self._events):
                if event["kind"] == kind and event["key"] == key:
                    return event
        return None

    def clear(self) -> None:
        with self._lock:
            self._events.clear()


def _clean(obj):
    """JSON-safe copy: NaN and infinity become None (browsers reject them), numpy numbers become Python's."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (str, bool)) or obj is None:
        return obj
    if hasattr(obj, "tolist"):
        return _clean(obj.tolist())
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, int):
        return obj
    try:
        return _clean(float(obj))
    except (TypeError, ValueError):
        return str(obj)


def read_log(path) -> list[dict]:
    """Events from a ``live.jsonl`` file; a cut-off last line is ignored."""
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
    return out


def rig_meta(cfg: dict, lib, nodes: list[str] | None = None) -> dict:
    """What a display needs to know about the rig: nodes, and each sensor's node, kind and channels."""
    from . import config as cfgmod
    from .rig import stream_of

    devices = {}
    for d, dev in cfg["devices"].items():
        kind = lib.part(dev["part"])["kind"]
        if kind not in SENSOR_KINDS:
            continue
        node = cfgmod.device_node(cfg, d)
        if nodes is not None and node not in nodes:
            continue
        stream = stream_of(cfg, lib, d)
        devices[d] = {"node": node, "kind": kind, "part": dev["part"], "channels": stream["channels"],
                      "rate_hz": stream["rate_hz"], "label": dev.get("label") or d}
    return {"experiment": cfg["experiment"].get("name", ""), "devices": devices,
            "nodes": sorted({v["node"] for v in devices.values()} | set(nodes or []))}


class Collector:
    """Background polling of a ``Rig`` (and optionally the test PC agent) into a ``LiveStore``.

    ``testpc`` is anything with ``call("live")`` (a ``rigkit.testpc.TestPC``) or a function returning
    the same dictionary. ``folder`` is the session folder whose disk the laptop row reports.
    """

    TESTPC_TIMEOUT_S = 2.0
    POLL_TIMEOUT_S = 1.0     # an idle node samples for a quarter second before it answers PEEK (assumed margin)
    DOWN_RETRY_S = 5.0

    def __init__(self, rig, store: LiveStore, testpc=None, folder=None, settings: dict | None = None, links=None,
                 conditions=None):
        from .storage import stream_table

        self.rig, self.store, self.testpc, self.folder = rig, store, testpc, folder
        self.conditions = conditions   # a ConditionLog: operator notes and buttons are entered there too
        self.buttons = [{"ends_steady": True, **(b if isinstance(b, dict) else {"text": str(b)})}
                        for b in rig.cfg["experiment"].get("operator_buttons", OPERATOR_BUTTONS)]
        self.links = links             # a heartbeat Board: its sources are read, its own log and widget left alone
        if hasattr(testpc, "url") and hasattr(testpc, "token"):
            # Our own client with a short wait: a test PC that has hung must not hold the display up.
            self.testpc = type(testpc)(testpc.url, testpc.token, timeout=self.TESTPC_TIMEOUT_S)
        self._pc_thread: threading.Thread | None = None
        meta = rig_meta(rig.cfg, rig.lib, rig.remote_nodes())
        self.devices = meta["devices"]
        self.settings = {**DEFAULTS, "devices": {d: True for d in self.devices},
                         "live": {d: False for d, v in self.devices.items() if v["kind"] not in SLOW_KINDS}}
        store.set_meta(**meta, simulated=bool(rig.is_simulated), mode="live", periods_s=PERIODS_S,
                       live_rates_hz=LIVE_RATES_HZ, buttons=self.buttons)
        self._live_on: set[str] = set()                         # sensors the node has been asked to reduce
        self._clock: dict[str, float] = {}                      # node -> UTC seconds minus its clock, from STATUS
        self._units: dict[str, str] = {}
        self._hist: dict[str, tuple] = {}                       # device -> (rate, newest reduced samples, last spectrum time)
        self._seen: dict[str, object] = {}                      # last value of everything marks are made from
        self._rolling: dict[str, object] = {}                   # device -> averaged spectrum of gapped snapshots
        self._previewed: set[str] = set()                       # nodes this collector put into preview
        from . import alarms as alarmsmod

        for d, v in self.devices.items():
            v["full_scale"] = alarmsmod.full_scale(rig.cfg, rig.lib, d)
        self.alarms = alarmsmod.Alarms(rig.cfg["experiment"].get("alarms"), self.devices)
        self.settings["alarms"] = True
        self.settings["alarm_rules"] = self.alarms.rules
        self._alarm_lock = threading.Lock()
        store.listeners.append(self._check_alarms)
        rates = stream_table(rig.cfg, rig.lib).groupby("node")["bytes_per_s"].sum()
        self._write_rate = {n: float(r) * 1.05 for n, r in rates.items()}   # 5 % for block headers, as storage_check
        self._run_start: dict[str, tuple[float, float]] = {}   # node -> (time, free bytes) when it began running
        self._due: dict[str, float] = {}
        self._dead: set[str] = set()
        self._down: dict[str, float] = {}                       # node -> monotonic time of its next status poll
        self._busy: deque = deque()                             # (monotonic time, seconds on the bus) of our exchanges
        self._counts = {"polls": 0, "failed": 0, "skipped": 0}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if settings:
            self.set(**settings)

    # ---- settings: changeable at any time --------------------------------------------------------
    def set(self, **changes) -> dict:
        """Change periods, the bus limit, ``paused``, or ``devices={id: bool}``. Returns the settings in force."""
        with self._lock:
            new = dict(self.settings)
            for key, value in changes.items():
                if key == "devices":
                    unknown = sorted(set(value) - set(self.devices))
                    if unknown:
                        raise ValueError(f"unknown devices: {unknown}")
                    new["devices"] = {**new["devices"], **{d: bool(v) for d, v in value.items()}}
                elif key == "live":
                    unknown = sorted(set(value) - set(new["live"]))
                    if unknown:
                        raise ValueError(f"no live signal for: {unknown}")
                    new["live"] = {**new["live"], **{d: bool(v) for d, v in value.items()}}
                elif key == "live_rate_hz":
                    value = float(value)
                    if not 1 <= value <= 1e6:
                        raise ValueError("live_rate_hz must be 1 or more")
                    new[key] = value
                elif key == "live_rates":
                    unknown = sorted(set(value) - set(new["live"]))
                    if unknown:
                        raise ValueError(f"no live signal for: {unknown}")
                    merged = {**new["live_rates"], **{d: float(v) for d, v in value.items() if v}}
                    new[key] = {d: v for d, v in merged.items() if value.get(d, v)}      # 0 or None: back to the common rate
                elif key == "spectrum_average":
                    new[key] = int(min(max(int(value), 1), 200))
                elif key.endswith("_period_s") and key in DEFAULTS:
                    value = float(value)
                    if not 0.1 <= value <= 3600:
                        raise ValueError(f"{key} must be between 0.1 and 3600 s")
                    new[key] = value
                elif key == "bus_share_limit":
                    new[key] = min(max(float(value), 0.05), 1.0)
                elif key in ("paused", "preview", "alarms"):
                    new[key] = bool(value)
                elif key == "alarm_rules":
                    was = dict(self.alarms.active)
                    new[key] = self.alarms.set_rules(value)          # raises ValueError on a bad rule
                    for gone in set(was) - set(self.alarms.active):
                        self.store.push("alarm", f"{gone[0]}:{gone[1]}", **{**was[gone], "active": False})
                else:
                    raise ValueError(f"unknown setting '{key}'")
            self.settings = new
            self._due.clear()
        self.store.push("settings", **new)
        return new

    def _pick(self, names) -> set[str]:
        picked = {d for d, v in self.devices.items() if d in names or v["node"] in names or v["kind"] in names}
        missing = [x for x in names if x not in self.devices and not any(
            x in (v["node"], v["kind"]) for v in self.devices.values())]
        if missing:
            raise ValueError(f"no device, node or kind named {missing}")
        return picked

    def mark(self, text: str, level: str = "note", key: str = "operator", **extra) -> dict:
        """Put a mark on the record and on every time plot. ``level``: note, warning or error."""
        if level not in ("note", "warning", "error"):
            raise ValueError("level must be note, warning or error")
        if key == "operator" and self.conditions is not None:
            self.conditions.operation(str(text)[:300], ends_steady=bool(extra.pop("ends_steady", False)),
                                      source="operator (live page)")
        extra.pop("ends_steady", None)
        return self.store.push("mark", key, text=str(text)[:300], level=level, **extra)

    def press(self, index: int) -> dict:
        """One of the operator's one-tap buttons (``experiment.operator_buttons``): a mark with the time it
        was pressed, and an entry in the conditions log when one is attached."""
        if not 0 <= index < len(self.buttons):
            raise ValueError(f"no button {index}")
        button = self.buttons[index]
        return self.mark(button["text"], "note", source="button", ends_steady=button["ends_steady"])

    def _check_alarms(self, event: dict) -> None:
        """Every sensor, logger and test PC event is checked against the alarm rules as it is stored."""
        if event["kind"] not in ("stats", "status", "testpc") or not self.settings.get("alarms", True):
            return
        with self._alarm_lock:               # events arrive from the collector's and the test PC's threads
            changes = self.alarms.feed(event)
        for change in changes:
            self.store.push("alarm", f"{change['rule']}:{change['subject']}", **change)
            text = change["text"] if change["active"] else f"{change['text']}: over after {change.get('lasted_s', 0):g} s"
            self.mark(("ALARM " if change["active"] else "") + text, change["level"] if change["active"] else "note",
                      key=change["subject"], source="alarm")

    def set_alarm(self, rule_id: str, **changes) -> list[dict]:
        """Change one alarm rule while running: ``set_alarm("temperature", value=55)``, ``set_alarm("flat", enabled=False)``."""
        rules = [dict(r) for r in self.alarms.rules]
        match = [r for r in rules if r["id"] == rule_id]
        if not match:
            raise ValueError(f"no alarm rule '{rule_id}'; there are {[r['id'] for r in rules]}")
        match[0].update(changes)
        return self.set(alarm_rules=rules)["alarm_rules"]

    def _changed(self, name: str, value):
        """(previous value, True when it differs from the previous one); nothing is 'changed' on first sight."""
        had = name in self._seen
        was = self._seen.get(name)
        self._seen[name] = value
        return was, had and was != value

    def _rose(self, name: str, value) -> float:
        """How much a counter grew since it was last seen (0 on first sight or when it did not grow)."""
        was, changed = self._changed(name, value)
        try:
            return max(float(value) - float(was), 0.0) if changed else 0.0
        except (TypeError, ValueError):
            return 0.0

    def enable(self, *devices, on: bool = True) -> dict:
        """Switch sensors on or off by id, by node name, or by kind (``enable("microphone", on=False)``)."""
        return self.set(devices={d: on for d in self._pick(devices)})

    def enable_live(self, *devices, on: bool = True, rate_hz: float | None = None) -> dict:
        """Switch the reduced live signal on or off by id, node name or kind; optionally set its rate."""
        changes = {"live": {d: on for d in self._pick(devices) if d in self.settings["live"]}}
        if rate_hz is not None:
            changes["live_rate_hz"] = rate_hz
        return self.set(**changes)

    # ---- thread ----------------------------------------------------------------------------------
    def start(self) -> "Collector":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self.store.push("meta", simulated=bool(self.rig.is_simulated), experiment=self.store.meta.get("experiment", ""))
        self.store.push("settings", **self.settings)
        self._thread = threading.Thread(target=self._loop, name="rigkit-live", daemon=True)
        if self.testpc is not None:      # its own thread, so a slow answer never delays the bus polls
            self._pc_thread = threading.Thread(target=self._pc_loop, name="rigkit-live-testpc", daemon=True)
            self._pc_thread.start()
        self._thread.start()
        return self

    def _pc_loop(self) -> None:
        due = time.monotonic()
        while not self._stop.wait(0.05):
            with self._lock:
                period, paused = self.settings["testpc_period_s"], self.settings["paused"]
            if paused or time.monotonic() < due:
                continue
            due = time.monotonic() + period
            try:
                self._testpc()
            except Exception as exc:
                self.store.push("note", "collector", text=f"test PC: {type(exc).__name__}: {exc}")

    def end_previews(self) -> None:
        """Send the nodes this collector put into preview back to idle (a recording is never touched)."""
        for node in sorted(self._previewed):
            if self._seen.get(f"state:{node}") == "preview":
                try:
                    self._exchange(node, Msg.PREVIEW, {"on": 0})
                except (BusError, NodeError, OSError, ValueError):
                    pass                 # it stops by itself a minute after the last question
        self._previewed.clear()

    def stop(self) -> None:
        self._stop.set()
        for thread in (self._thread, self._pc_thread):
            if thread:
                thread.join(timeout=5)
        self._pc_thread = None
        self.end_previews()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _loop(self) -> None:
        while not self._stop.wait(0.02):
            try:
                self.poll_once()
            except Exception as exc:   # a display must never stop because of one bad answer
                self.store.push("note", "collector", text=f"{type(exc).__name__}: {exc}")
                self._stop.wait(1.0)

    # ---- one pass ---------------------------------------------------------------------------------
    def _is_due(self, name: str, period: float, now: float) -> bool:
        due = self._due.get(name)
        if due is None:
            self._due[name] = now          # first time: at once
            due = now
        if now < due:
            return False
        nxt = due + period
        self._due[name] = nxt if nxt > now else now + period    # fell behind: skip, do not catch up
        return True

    def bus_share(self, window_s: float = 5.0) -> float:
        now = time.monotonic()
        while self._busy and self._busy[0][0] < now - window_s:
            self._busy.popleft()
        return min(sum(b for _, b in self._busy) / window_s, 1.0)

    def _exchange(self, node: str, mtype: int, obj=None, timeout: float | None = None, binary: bool = False):
        bus = self.rig.bus
        if not bus.lock.acquire(timeout=0.05):    # a notebook cell is using the bus: skip this poll
            self._counts["skipped"] += 1
            return None
        t0 = time.monotonic()
        try:
            self._counts["polls"] += 1
            call = bus.request if binary else bus.request_json
            return call(self.rig.addresses[node], mtype, obj, timeout=timeout or self.POLL_TIMEOUT_S, retries=0)
        finally:
            self._busy.append((time.monotonic(), time.monotonic() - t0))
            bus.lock.release()

    def poll_once(self, now: float | None = None) -> None:
        """Do whatever is due. The thread calls this; tests call it directly."""
        now = time.monotonic() if now is None else now
        with self._lock:
            s = dict(self.settings)
        if s["paused"]:
            return
        if self._is_due("bus", 1.0, now):
            self._bus_event(s)
        for node in self.rig.remote_nodes():
            if self._is_due(f"status:{node}", s["status_period_s"], now) and time.monotonic() >= self._down.get(node, 0):
                self._status(node)
        for node in self.rig.remote_nodes():
            state = self._seen.get(f"state:{node}")
            if node in self._down:
                continue
            if s["preview"] and state in ("idle", "preview"):
                # at once for an idle node; every 20 s for one in preview, which keeps it from timing out
                if self._is_due(f"preview:{node}", 2.0 if state == "idle" else 20.0, now):
                    try:
                        self._exchange(node, Msg.PREVIEW, {"on": 1})
                        self._previewed.add(node)
                    except (BusError, NodeError, OSError, ValueError):
                        self._counts["failed"] += 1
            elif not s["preview"] and state == "preview" and node in self._previewed:
                try:
                    self._exchange(node, Msg.PREVIEW, {"on": 0})
                    self._previewed.discard(node)
                except (BusError, NodeError, OSError, ValueError):
                    self._counts["failed"] += 1
        if self.folder and self._is_due("laptop", max(s["status_period_s"], 2.0), now):
            usage = shutil.disk_usage(self.folder)
            self.store.push("status", "laptop", state="laptop", storage_free=usage.free, storage_total=usage.total)
        if self.testpc is not None and self._pc_thread is None and self._is_due("testpc", s["testpc_period_s"], now):
            self._testpc()
        if self.links is not None and self._is_due("links", max(s["status_period_s"], 1.0), now):
            rows = [{"link": name, **{k: v for k, v in source.snapshot().items() if k != "link"}}
                    for name, source in list(self.links.sources.items())]
            for r in rows:
                was, changed = self._changed(f"link:{r['link']}", r.get("state"))
                if changed:
                    level = "note" if r.get("state") == "ok" else "error" if r.get("state") == "lost" else "warning"
                    self.mark(f"{r['link']}: {was} \u2192 {r.get('state')}", level, key="links")
            self.store.push("links", rows=[{k: r.get(k) for k in ("link", "state", "age_s", "detail", "simulated")}
                                           for r in rows])
        over = self.bus_share() > s["bus_share_limit"]
        for d, on in s["devices"].items():
            if not on or d in self._dead or self.devices[d]["node"] in self._down:
                continue
            period = s["slow_period_s"] if self.devices[d]["kind"] in SLOW_KINDS else s["stats_period_s"]
            if self._is_due(f"stats:{d}", period, now):
                if over:
                    self._counts["skipped"] += 1
                else:
                    self._stats(d)

        for d, on in s["live"].items():
            node = self.devices[d]["node"]
            if node in self._down:
                continue
            if not on:
                if d in self._live_on:              # tell the logger once to stop reducing this sensor
                    self._live_on.discard(d)
                    self._hist.pop(d, None)
                    try:
                        self._exchange(node, Msg.LIVE, json.dumps({"device": d, "rate_hz": 0}).encode(), binary=True)
                    except (BusError, NodeError, OSError):
                        pass                        # the logger drops it by itself after a few seconds unread
                continue
            if self._is_due(f"live:{d}", s["live_period_s"], now):
                if over:
                    self._counts["skipped"] += 1
                else:
                    self._live_read(d, s["live_rates"].get(d, s["live_rate_hz"]), s["spectrum_average"])

    def _live_read(self, device: str, rate_hz: float, average: int = 8) -> None:
        import numpy as np

        from .protocol import unpack_live
        from .replay import spectrum_bins
        from .spectral import RollingSpectrum

        node = self.devices[device]["node"]
        request = json.dumps({"device": device, "rate_hz": rate_hz}).encode()
        self._live_on.add(device)
        for _ in range(3):                          # a full reply means more is waiting
            try:
                raw = self._exchange(node, Msg.LIVE, request, binary=True)
            except NodeError as exc:                # this logger cannot do it, or has no room for one more
                self._live_on.discard(device)
                with self._lock:
                    self.settings = {**self.settings, "live": {**self.settings["live"], device: False}}
                self.store.push("note", device, text=f"{device}: live signal switched off ({exc})")
                self.store.push("settings", **self.settings)
                return
            except (BusError, OSError, ValueError):
                self._counts["failed"] += 1
                return
            if raw is None:
                return
            r = unpack_live(raw)
            if not r["n"]:
                return
            arrival = clocks.time_s()
            offset = self._clock.get(node)
            t0 = r["t0_us"] / 1e6 + offset if offset is not None else arrival - r["n"] / r["rate_hz"]
            channels = self.devices[device]["channels"][:r["channels"]]
            unit = self._units.get(device, "")
            if r["lost"]:
                # More was asked for than the bus carries: this reply is a snapshot, the newest stretch the
                # logger held. It goes out as it is, and into a spectrum averaged over the last snapshots.
                self.store.push("snap", device, t=t0, rate_hz=r["rate_hz"], unit=unit, channels=channels,
                                samples=np.round(r["samples"], 6).T)
                roll = self._rolling.get(device)
                if roll is None or roll.count != average:
                    roll = self._rolling[device] = RollingSpectrum(average)
                roll.add(r["samples"], r["rate_hz"])
                freq, amp = roll.result()
                if freq is not None and len(freq) > 2:
                    self.store.push("spectrum", device, t=t0, unit=unit, channels=channels, freq_hz=np.round(freq[1:], 3),
                                    amp=amp[1:].T, snapshots=len(roll._power), log=False)
                self._hist.pop(device, None)
                return
            self.store.push("wave", device, t=t0, rate_hz=r["rate_hz"], unit=unit, channels=channels,
                            samples=np.round(r["samples"], 6).T, lost=r["lost"])
            rate, hist, t_spec = self._hist.get(device, (r["rate_hz"], np.zeros((0, r["channels"])), 0.0))
            if rate != r["rate_hz"] or r["lost"]:
                hist = np.zeros((0, r["channels"]))
            hist = np.concatenate([hist, r["samples"]])[-1024:]
            if arrival - t_spec >= 2.0 and len(hist) >= 64:
                freq, amp = spectrum_bins(hist, r["rate_hz"], bins=96)
                self.store.push("spectrum", device, t=t0, unit=unit, channels=channels, freq_hz=np.round(freq, 3),
                                amp=amp.T)
                t_spec = arrival
            self._hist[device] = (r["rate_hz"], hist, t_spec)
            if not r["full"]:
                return

    def _bus_event(self, s: dict) -> None:
        stats = self.rig.bus.stats
        self.store.push("bus", share=round(self.bus_share(), 3), limit=s["bus_share_limit"],
                        requests=stats["requests"], retries=stats["retries"], timeouts=stats["timeouts"],
                        crc_errors=self.rig.bus.crc_errors, **self._counts)

    def _status(self, node: str) -> None:
        try:
            reply = self._exchange(node, Msg.STATUS)
        except (BusError, NodeError, OSError, ValueError) as exc:
            self._counts["failed"] += 1
            self._down[node] = time.monotonic() + self.DOWN_RETRY_S
            self.store.push("status", node, state="NO REPLY", error=str(exc))
            was, changed = self._changed(f"state:{node}", "NO REPLY")
            if changed:
                self.mark(f"{node}: no reply (was {was})", "error", key=node)
            return
        if reply is None:
            return
        self._down.pop(node, None)
        was, changed = self._changed(f"state:{node}", reply.get("state"))
        if changed and {was, reply.get("state")} != {"idle", "preview"}:      # preview on and off is no news
            self.mark(f"{node}: {was} \u2192 {reply.get('state')}", "error" if reply.get("state") == "fault" else "note",
                      key=node)
        if self._rose(f"resumes:{node}", reply.get("resumes")) or (
                reply.get("resumes") and f"resumed:{node}:{reply.get('run_id')}:{reply['resumes']}" not in self._seen):
            self._seen[f"resumed:{node}:{reply.get('run_id')}:{reply['resumes']}"] = True
            self._seen.pop(f"dropped_samples:{node}", None)      # its counters began again with it
            self.mark(f"{node}: restarted during the run and went on recording (part {reply.get('part')}); "
                      f"what it held in memory when it stopped is lost", "error", key=node, source="resume")
        for field, text in (("dropped_samples", "blocks with samples dropped"), ("frame_errors", "bus frame errors"),
                            ("io_errors", "card errors")):
            grew = self._rose(f"{field}:{node}", reply.get(field))
            if grew and reply.get("state") == "running":
                self.mark(f"{node}: {grew:g} more {text}", "warning", key=node)
        if reply.get("local_us") is not None:
            self._clock[node] = clocks.time_s() - reply["local_us"] / 1e6
        extra = {}
        free, rate = reply.get("storage_free"), self._write_rate.get(node)
        if reply.get("state") == "running" and free is not None:
            start = self._run_start.setdefault(node, (time.time(), float(free)))
            if rate:
                # Nodes may report free space only between runs, so count down from the start of the run.
                est = min(float(free), start[1] - rate * (time.time() - start[0]))
                extra = {"write_rate": rate, "est_free": max(est, 0.0), "remaining_s": max(est, 0.0) / rate,
                         "run_elapsed_s": time.time() - start[0]}
        else:
            self._run_start.pop(node, None)
            if rate and free is not None:
                extra = {"write_rate": rate, "est_free": float(free), "remaining_s": float(free) / rate}
        self.store.push("status", node, **reply, **extra)

    def _stats(self, device: str) -> None:
        node = self.devices[device]["node"]
        try:
            reply = self._exchange(node, Msg.PEEK, {"device": device})
        except NodeError as exc:        # the node knows no such stream: stop asking, and say so once
            self._dead.add(device)
            self.store.push("note", device, text=f"{device}: no live statistics from {node} ({exc})")
            return
        except (BusError, OSError, ValueError):
            self._counts["failed"] += 1
            return
        if reply and reply.get("unit"):
            self._units[device] = reply["unit"]
        if reply and reply.get("n"):
            self.store.push("stats", device, **{k: reply.get(k) for k in ("n", "unit", "channels", "mean", "rms",
                                                                         "min", "max")})

    def _testpc(self) -> None:
        try:
            row = self.testpc() if callable(self.testpc) else self.testpc.call("live")
        except (OSError, ValueError) as exc:
            self.store.push("testpc", state="NO REPLY", error=str(exc))
            if self._changed("state:testpc", "NO REPLY")[1]:
                self.mark("test PC: agent does not answer", "error", key="testpc")
            return
        self.store.push("testpc", **row)
        if self._changed("state:testpc", "answering")[1]:
            self.mark("test PC: agent answers again", "note", key="testpc")
        first = "burst_seen" not in self._seen       # counts already there when watching began are not news
        self._seen["burst_seen"] = True
        for outcome, count in (row.get("burst_counts") or {}).items():
            if not first:
                self._seen.setdefault(f"burst:{outcome}", 0)
            grew = self._rose(f"burst:{outcome}", count)
            if grew and outcome != "ok":
                self.mark(f"test PC: {grew:g} load job{'s' if grew > 1 else ''} ended as {outcome.replace('_', ' ')}",
                          "error", key="testpc", source="burst")
        was, changed = self._changed("burst_running", bool(row.get("burst_running")))
        if changed:
            self.mark("test PC: load jobs " + ("started" if row.get("burst_running") else "stopped"), "note", key="testpc")
        gpu = row.get("gpu") or {}
        if gpu.get("pcie.link.gen.current") is not None:
            link = f"PCIe {gpu['pcie.link.gen.current']:g} x{gpu.get('pcie.link.width.current', 0):g}"
            was, changed = self._changed("gpu_link", link)
            if changed:
                self.mark(f"test PC: GPU link {was} \u2192 {link}", "error", key="testpc")


class SimulatedTestPC:
    """Practice mode: the real agent's answer plus made-up GPU and processor values, marked simulated."""

    def __init__(self, client=None):
        self.client, self._t0 = client, time.time()
        self.faults: dict = {}       # practice faults (rigkit.faults): "hang", "wrong_results", "gpu_link", "gpu_hot"
        self._wrong = 0

    def call(self, name: str) -> dict:
        if self.faults.get("hang"):
            raise OSError("timed out (practice fault)")
        row = self.client.call("live") if self.client is not None else {}
        t = time.time() - self._t0
        load = 0.5 + 0.5 * math.sin(t / 7.0)
        row.setdefault("gpu", {}).update({"temperature.gpu": round(48 + 24 * load + math.sin(t), 1),
                                          "utilization.gpu": round(100 * load), "power.draw": round(60 + 240 * load, 1),
                                          "memory.used": round(2000 + 20000 * load), "memory.total": 48000,
                                          "pcie.link.gen.current": 4, "pcie.link.width.current": 16})
        row.setdefault("perf", {}).update({"cpu_percent": round(20 + 60 * abs(math.sin(t / 11.0)), 1),
                                           "memory_available_mb": round(40000 - 20000 * load)})
        if self.faults.get("gpu_hot"):
            row["gpu"]["temperature.gpu"] = 96.0
        if self.faults.get("gpu_link"):
            row["gpu"].update({"pcie.link.gen.current": 1, "pcie.link.width.current": 8})
        if self.faults.get("wrong_results"):
            self._wrong += 1
        if self._wrong:
            counts = dict(row.get("burst_counts") or {})
            counts["mismatch"] = counts.get("mismatch", 0) + self._wrong
            row["burst_counts"] = counts
        row["simulated"] = True
        return row
