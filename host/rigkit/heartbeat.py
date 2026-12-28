# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Heartbeats between the computers of a rig, and one board that shows them.

Three kinds of source, each with ``start()``, ``stop()`` and ``snapshot()``:

``BusListener``   a station that stays on the control bus without being its master. It answers
                  PING, IDENT and STATUS, hears the master's time marks and heartbeats, and counts
                  what it hears. The orchestration laptop runs one on its RS485 adapter once
                  another computer has become the bus master.
``Poller``        asks something at a fixed period and keeps the tally: answers, failures, round
                  trip, clock difference, restarts. ``testpc_link`` polls the test PC agent's
                  ``heartbeat`` call; ``master_view_link`` asks the bus master, over the LAN,
                  whether it hears this station on the serial line (its self-test ``bus_peers``).
``ClockCheck``    compares the clocks that two pollers report (or one poller's with this
                  computer's) and says when they differ by more than a limit.
``Board``         holds sources by name, shows them as a table or a notebook widget that keeps
                  itself up to date, and reports every change of state to a log function.

Every source can append JSON lines to a file of its own.

Without the notebook, from the ``host`` folder::

    python -m rigkit.heartbeat listen COM5 --address 16 --master 1
    python -m rigkit.heartbeat master COM6 --peer 16
    python -m rigkit.heartbeat testpc http://192.168.50.30:5486 --token <word>
"""

from __future__ import annotations

import json
import struct
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import clocks
from .node import Node
from .protocol import BROADCAST, Frame, FrameReader, Msg, Status

OK = "ok"


def _utc_text(utc_ns: int) -> str:
    return datetime.fromtimestamp(utc_ns / 1e9, timezone.utc).isoformat(timespec="milliseconds")


def _append(path: Path | None, entry: dict) -> None:
    if path is None:
        return
    try:
        with Path(path).open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except OSError:
        pass   # a full or missing disk must not stop the monitor


class StationNode(Node):
    """A node that only listens and answers: PING, IDENT, STATUS and the time messages."""

    firmware = "rigkit listener 0.1"
    board = "pc"
    ANSWERS = {Msg.PING, Msg.IDENT, Msg.STATUS, Msg.TIME_SYNC, Msg.TIME_FOLLOWUP, Msg.TIME_REPORT}

    def storage_free(self):
        return None

    def status(self) -> dict:
        return {**super().status(), "role": "listener"}

    def _dispatch(self, mtype: int, payload: bytes):
        if mtype not in self.ANSWERS:
            return Status.UNKNOWN_COMMAND, b"listening station"
        return super()._dispatch(mtype, payload)


class BusListener:
    """A station on the control bus that never starts an exchange.

    ``transport`` is an open transport, or None with ``reopen`` (a function that returns one): the
    listener then opens the port itself and opens it again after an error, such as a USB adapter
    that was unplugged. ``node`` answers the frames addressed to this station; by default a
    ``StationNode``. State is judged by the frames heard from ``master_address``:
    ``ok`` within ``stale_after_s``, then ``stale``, and ``silent`` after ``silent_after_s`` or
    when nothing was ever heard; ``port error`` while the port cannot be used.
    """

    def __init__(self, transport, address: int, name: str = "laptop", master_address: int = 1, node: Node | None = None,
                 log_path=None, stale_after_s: float = 3.5, silent_after_s: float = 10.0, reply_delay_s: float = 0.001,
                 log_period_s: float = 5.0, reopen=None, reopen_s: float = 2.0, clock=clocks.time_ns,
                 simulated: bool = False, label: str | None = None):
        self.transport, self.address, self.master_address = transport, address, master_address
        self.node = node or StationNode(address, name)
        self.log_path = Path(log_path) if log_path else None
        self.stale_after_s, self.silent_after_s, self.reply_delay_s = stale_after_s, silent_after_s, reply_delay_s
        self.log_period_s, self.reopen, self.reopen_s, self.clock = log_period_s, reopen, reopen_s, clock
        self.simulated = simulated
        self.label = label or f"control bus: station {master_address} heard by {name}"
        self.closers: list = []
        self.error: str | None = None
        self.port_errors = 0
        self.heard: dict[int, dict] = {}       # source address -> frames, time of the latest
        self.masters: dict[int, float] = {}    # source address of requests and broadcasts -> time of the latest
        self.marks = self.marks_missed = self.answered = self.relayed = self.own_echo = self.frame_errors = 0
        self._lags_ms: list[float] = []
        self._sync_rx: tuple[int, int] | None = None
        self._last_sync_id: int | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @classmethod
    def open(cls, port: str, baud: int, address: int, **kwargs) -> "BusListener":
        """Listener on a serial port. A port that cannot be opened shows as ``port error`` and is tried again."""
        def reopen():
            from .transport import SerialTransport

            return SerialTransport(port, baud)

        return cls(None, address, reopen=reopen, **kwargs)

    # ---- lifecycle -----------------------------------------------------------------------------
    def start(self) -> "BusListener":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        if self.transport is not None:
            try:
                self.transport.close()
            except OSError:
                pass
        for close in self.closers:
            close()

    # ---- the listening thread --------------------------------------------------------------------
    def _run(self) -> None:
        reader = FrameReader()
        last_state, next_log = None, time.monotonic() + self.log_period_s
        while not self._stop.is_set():
            if self.transport is None:
                if not self._open():
                    self._stop.wait(self.reopen_s)
                reader = FrameReader()
            else:
                try:
                    data = self.transport.read(0.05)
                    if data:
                        rx_ns, rx_mono = self.clock(), time.monotonic()
                        for frame in reader.feed(data):
                            self._on_frame(frame, rx_ns, rx_mono)
                        self.frame_errors += reader.errors
                        reader.errors = 0
                except Exception as exc:   # serial drivers raise more than OSError when a port goes away
                    self._port_failed(exc)
            snap = self.snapshot()
            changed = snap["state"] != last_state
            if changed or time.monotonic() >= next_log:
                entry = {"utc": _utc_text(self.clock()), **snap}
                if changed:
                    entry["event"] = f"{last_state} -> {snap['state']}"
                _append(self.log_path, entry)
                last_state, next_log = snap["state"], time.monotonic() + self.log_period_s

    def _open(self) -> bool:
        if self.reopen is None:
            return False
        try:
            self.transport = self.reopen()
            self.error = None
            return True
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            return False

    def _port_failed(self, exc: Exception) -> None:
        self.error = f"{type(exc).__name__}: {exc}"
        self.port_errors += 1
        try:
            self.transport.close()
        except Exception:
            pass
        self.transport = None

    def _on_frame(self, frame: Frame, rx_ns: int, rx_mono: float) -> None:
        with self._lock:
            if frame.src == self.address:
                # This station's own address as source: its requests coming round through the
                # master's TCP door, or an adapter that echoes what it sends.
                if frame.is_reply:
                    self.own_echo += 1
                else:
                    self.relayed += 1
                return
            h = self.heard.setdefault(frame.src, {"frames": 0, "last": rx_mono})
            h["frames"] += 1
            h["last"] = rx_mono
            if not frame.is_reply:
                self.masters[frame.src] = rx_mono
            try:
                if frame.dst == BROADCAST and frame.type == Msg.TIME_SYNC:
                    self._sync_rx = (struct.unpack("<H", frame.payload[:2])[0], rx_ns)
                elif frame.dst == BROADCAST and frame.type == Msg.TIME_FOLLOWUP:
                    sync_id, utc_ns = struct.unpack("<HQ", frame.payload[:10])
                    self.marks += 1
                    if self._last_sync_id is not None:
                        gap = (sync_id - self._last_sync_id - 1) & 0xFFFF
                        if gap < 1000:          # a larger step is a restarted master, not lost marks
                            self.marks_missed += gap
                    self._last_sync_id = sync_id
                    if self._sync_rx and self._sync_rx[0] == sync_id:
                        self._lags_ms = (self._lags_ms + [(self._sync_rx[1] - utc_ns) / 1e6])[-16:]
            except struct.error:
                pass
        if frame.dst == BROADCAST:
            self.node.handle(frame)
        elif frame.dst == self.address and not frame.is_reply:
            reply = self.node.handle(frame)
            if reply is not None:
                time.sleep(self.reply_delay_s)   # let the master's transceiver release the line
                self.transport.write(reply.encode())
                self.answered += 1

    # ---- what the board shows --------------------------------------------------------------------
    def snapshot(self) -> dict:
        now = time.monotonic()
        with self._lock:
            heard = {str(a): {"frames": h["frames"], "age_s": round(now - h["last"], 1)}
                     for a, h in sorted(self.heard.items())}
            lags = sorted(self._lags_ms)
            masters = sorted(str(a) for a, t in self.masters.items() if now - t <= self.silent_after_s)
        master = heard.get(str(self.master_address))
        age = master["age_s"] if master else None
        if self.error:
            state = "port error"
        elif age is None or age > self.silent_after_s:
            state = "silent"
        else:
            state = OK if age <= self.stale_after_s else "stale"
        lag = round(lags[len(lags) // 2], 2) if lags else None
        if self.error:
            detail = self.error
        elif age is None:
            detail = f"nothing heard from address {self.master_address}"
        else:
            detail = (f"time marks {self.marks} ({self.marks_missed} missed)"
                      + (f", arriving {lag:+.1f} ms after their time" if lag is not None else "")
                      + f"; requests answered {self.answered}; damaged frames {self.frame_errors}; "
                      + "stations heard " + ", ".join(heard))
        return {"link": self.label, "state": state, "age_s": age, "simulated": self.simulated, "detail": detail,
                "marks": self.marks, "marks_missed": self.marks_missed, "mark_lag_ms": lag, "answered": self.answered,
                "frame_errors": self.frame_errors, "relayed": self.relayed, "own_echo": self.own_echo,
                "port_errors": self.port_errors, "heard": heard, "masters": masters}


class Poller:
    """Calls ``poll()`` every ``period_s``; ``poll`` returns a dict, or raises when there is no good answer.

    State: ``waiting`` until the first result, ``ok`` after an answer, ``lost`` after ``lost_after``
    failures in a row. When the answer has ``utc_ns`` (the other computer's clock), the difference to
    this computer's clock at the middle of the exchange is kept as ``clock_offset_ms``. ``restart_key``
    names a value in the answer that changes when the other side restarts.
    """

    def __init__(self, label: str, poll, period_s: float = 2.0, lost_after: int = 2, log_path=None,
                 restart_key: str | None = None, describe=None, clock=clocks.time_ns, simulated: bool = False, judge=None):
        self.label, self.poll, self.period_s, self.lost_after = label, poll, period_s, lost_after
        self.judge = judge                     # judge(answer) -> a state other than ok, or None
        self.own_row_only = False              # True: its clock is judged in its own row, no ClockCheck is added
        self.log_path = Path(log_path) if log_path else None
        self.restart_key, self.describe, self.clock, self.simulated = restart_key, describe, clock, simulated
        self.closers: list = []
        self.state = "waiting"
        self.polls = self.failures = self.fails_run = self.restarts = 0
        self.rtt_ms = self.clock_offset_ms = self.error = self.last = None
        self._last_ok: float | None = None
        self._identity = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "Poller":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self.state = "stopped"
        for close in self.closers:
            close()

    def _run(self) -> None:
        while True:
            self.poll_once()
            if self._stop.wait(self.period_s):
                return

    def poll_once(self) -> dict:
        was, event = self.state, None
        t0_ns, t0 = self.clock(), clocks.monotonic()
        self.polls += 1
        try:
            reply = self.poll()
            self.rtt_ms = round(1000 * (clocks.monotonic() - t0), 2)
            self.last, self.error, self.fails_run, self._last_ok, self.state = reply, None, 0, time.monotonic(), OK
            if "clock_offset_ms" in reply:         # measured inside the poll, around the one exchange that matters
                self.clock_offset_ms = reply["clock_offset_ms"]
            elif isinstance(reply.get("utc_ns"), int):
                self.clock_offset_ms = round((reply["utc_ns"] - (t0_ns + self.clock()) / 2) / 1e6, 2)
            if self.judge:
                self.state = self.judge(reply) or OK
            if self.restart_key:
                identity = reply.get(self.restart_key)
                if self._identity is not None and identity != self._identity:
                    self.restarts += 1
                    event = "restarted"
                self._identity = identity
        except Exception as exc:   # whatever the poll raises, the monitor keeps running
            reply = None
            self.error = f"{type(exc).__name__}: {exc}"[:300]
            self.failures += 1
            self.fails_run += 1
            if self.fails_run >= self.lost_after:
                self.state = "lost"
        entry = {"utc": _utc_text(t0_ns), "ok": reply is not None, "state": self.state, "rtt_ms": self.rtt_ms if reply else None,
                 "clock_offset_ms": self.clock_offset_ms if reply else None, "error": self.error, "reply": reply}
        if self.state != was:
            event = f"{was} -> {self.state}" + (", restarted" if event else "")
        if event:
            entry["event"] = event
        _append(self.log_path, entry)
        return entry

    def snapshot(self) -> dict:
        age = None if self._last_ok is None else round(time.monotonic() - self._last_ok, 1)
        if self.describe and self.own_row_only and self.last is not None and self.state not in ("lost", "stopped", "waiting"):
            detail = self.describe(self.last)
        elif self.state == OK:
            detail = f"round trip {self.rtt_ms:.0f} ms"
            if self.clock_offset_ms is not None:
                detail += f"; its clock {self.clock_offset_ms:+.1f} ms against this one"
            if self.restarts:
                detail += f"; restarted {self.restarts}x"
            if self.describe and self.last is not None:
                detail += "; " + self.describe(self.last)
        else:
            detail = self.error or "no answer yet"
        return {"link": self.label, "state": self.state, "age_s": age, "simulated": self.simulated, "detail": detail,
                "polls": self.polls, "failures": self.failures, "fails_run": self.fails_run, "rtt_ms": self.rtt_ms,
                "clock_offset_ms": self.clock_offset_ms, "restarts": self.restarts, "last": self.last}


def describe_agent(reply: dict) -> str:
    """One line on the test PC's loads from a heartbeat answer."""
    parts = [f"run {reply.get('run_id') or 'none'}"]
    counts = reply.get("burst_counts") or {}
    if reply.get("burst_running"):
        bad = sum(n for kind, n in counts.items() if kind != "ok")
        parts.append(f"burst running: {counts.get('ok', 0)} ok, {bad} not ok")
    else:
        parts.append("no burst running")
    for name, up in (reply.get("externals") or {}).items():
        parts.append(f"{name} {'up' if up else 'DOWN'}")
    parts.append(f"diagnostic loggers {reply.get('diagnostic_loggers', 0)}")
    if reply.get("system_uptime_s") is not None:
        parts.append(f"system up {reply['system_uptime_s'] / 3600:.1f} h")
    return ", ".join(parts)


def testpc_link(client, log_path=None, period_s: float = 2.0, timeout_s: float = 2.0, label: str = "LAN: test PC agent",
                **kwargs) -> Poller:
    """Poller for a test PC agent, from the notebook's ``TestPC`` client. Uses its own short timeout,
    so a test PC that has stopped answering shows within a few seconds."""
    from .testpc import TestPC

    quick = TestPC(client.url, client.token, timeout=timeout_s)
    return Poller(label, lambda: quick.call("heartbeat"), period_s, log_path=log_path, restart_key="started_utc_ns",
                  describe=describe_agent, **kwargs)


def master_view_link(bus, master_address: int, station_address: int, label: str, log_path=None, period_s: float = 2.0,
                     **kwargs) -> Poller:
    """Poller that asks the bus master (through ``bus``, which may be its TCP door) whether it gets
    heartbeat answers from ``station_address`` on the serial line."""
    def poll() -> dict:
        report = bus.request_json(master_address, Msg.SELFTEST, {"test": "bus_peers"})
        peer = report["peers"].get(str(station_address))
        if peer is None or not peer["hb"]:
            raise IOError(f"the bus master sends no heartbeat to address {station_address} "
                          "(heartbeat_addresses in its settings)")
        if peer["answering"] is None:
            raise IOError(f"the bus master has not yet had a heartbeat answer from address {station_address}")
        if not peer["answering"]:
            raise IOError(f"the bus master gets no answer from address {station_address} on the serial line: "
                          f"{peer['missed_run']} heartbeats in a row unanswered, {peer['replies']} of {peer['polls']} answered")
        return {"utc_ns": report["utc_ns"], **peer}

    def describe(reply: dict) -> str:
        return (f"serial heartbeats answered {reply['replies']} of {reply['polls']}, "
                f"latest {reply['age_s']} s ago in {reply['rtt_ms']} ms")

    link = Poller(label, poll, period_s, log_path=log_path, describe=describe, **kwargs)
    link.time_reference = True     # its answers carry the clock of the rig's time source
    return link


class ClockCheck:
    """Difference between the clock one poller's answers carry and a reference: another poller's
    clock, or this computer's when ``reference`` is None.

    Each poller measures "their clock minus mine" at the middle of an exchange, so each value is
    uncertain by half its round trip; the difference of two is uncertain by the sum of both halves.
    That is enough to catch a clock that has left its time source (tens of milliseconds to seconds),
    not to measure how well it follows. State: ``ok`` within ``limit_ms``, ``time off`` beyond it,
    ``waiting`` while either poller has no current answer.
    """

    def __init__(self, label: str, poller: Poller, reference: Poller | None = None, limit_ms: float = 50.0):
        self.label, self.poller, self.reference, self.limit_ms = label, poller, reference, limit_ms

    def start(self) -> "ClockCheck":
        return self

    def stop(self) -> None:
        pass

    def snapshot(self) -> dict:
        used = [p for p in (self.poller, self.reference) if p is not None]
        ready = all(p.state == OK and p.clock_offset_ms is not None for p in used)
        offset = uncertainty = None
        if ready:
            offset = round(self.poller.clock_offset_ms - (self.reference.clock_offset_ms if self.reference else 0.0), 2)
            uncertainty = round(sum(p.rtt_ms for p in used) / 2, 2)
        state = "waiting" if offset is None else OK if abs(offset) <= self.limit_ms else "time off"
        detail = ("no current answer from " + ", ".join(p.label for p in used if p.state != OK or p.clock_offset_ms is None)
                  if offset is None else f"{offset:+.1f} ms, uncertain by {uncertainty:.1f} ms; limit {self.limit_ms:g} ms")
        ages = [p.snapshot()["age_s"] for p in used]
        return {"link": self.label, "state": state, "age_s": None if None in ages else max(ages),
                "simulated": any(p.simulated for p in used), "detail": detail, "offset_ms": offset,
                "uncertainty_ms": uncertainty, "limit_ms": self.limit_ms}


def add_clock_checks(board: "Board", limit_ms: float = 50.0) -> list[str]:
    """Add a ``ClockCheck`` to ``board`` for every poller on it whose answers carry a clock.

    The reference is the poller that asks the bus master (the rig's time source) when the board has
    one: that poller is checked against this computer, every other one against it. Without it,
    every poller is checked against this computer. Returns the names added."""
    pollers = {n: s for n, s in board.sources.items() if isinstance(s, Poller) and not s.own_row_only}
    ref_name, reference = next(((n, s) for n, s in pollers.items() if getattr(s, "time_reference", False)), (None, None))
    added = []
    for name, poller in pollers.items():
        against = None if poller is reference else reference
        short = name.split(": ", 1)[-1]
        title = (f"time: bus master against this computer" if poller is reference
                 else f"time: {short} against " + ("bus master" if against else "this computer"))
        if title not in board.sources:
            board.add(title, ClockCheck(title, poller, against, limit_ms))
            added.append(title)
    return added


def node_time_link(bus, node: str, address: int, log_path=None, period_s: float = 5.0, max_mark_age_s: float = 5.0,
                   limit_ms: float = 50.0, clock=clocks.time_ns, **kwargs) -> Poller:
    """Poller that follows one logger node's time: are time marks arriving, and what UTC does the node
    hold now compared with this computer's clock.

    A logger's clock is not set. The node keeps (own clock, UTC) pairs from the bus master's time marks,
    writes them into its run files, and its samples are placed in UTC from them. This poll does the
    same conversion live: STATUS gives the node's clock now, TIME_REPORT the latest pairs, and the
    node's UTC "now" is compared with this computer's clock at the middle of the STATUS exchange.
    State: ``ok``; ``time off`` beyond ``limit_ms``; lost when the node does not answer, holds no pair,
    or its latest time mark is older than ``max_mark_age_s``.
    """
    from .timesync import fit_clock

    def poll() -> dict:
        t0 = clock()
        status = bus.request_json(address, Msg.STATUS)
        t1 = clock()
        pairs = [tuple(p) for p in bus.request_json(address, Msg.TIME_REPORT)["pairs"]]
        if not pairs:
            raise IOError("the node holds no time mark: nothing has timed it since it started")
        local, utc = pairs[-1]
        age = max((status["local_us"] - local) / 1e6, 0.0)
        if age > max_mark_age_s:
            raise IOError(f"no time mark for {age:.0f} s: the node is not being timed (is there a bus master sending them?)")
        fit = fit_clock(pairs) if len(pairs) >= 2 else {}
        node_utc = utc + (status["local_us"] - local) * 1000
        return {"clock_offset_ms": round((node_utc - (t0 + t1) / 2) / 1e6, 2), "uncertainty_ms": round((t1 - t0) / 2e6, 2),
                "mark_age_s": round(age, 2), "time_pairs": status.get("time_pairs"), "node_state": status.get("state"),
                "start_unsynced": status.get("start_unsynced"), "rate_error_ppm": fit.get("rate_error_ppm"),
                "residual_rms_us": fit.get("residual_rms_us"), "latest_pair": [local, utc]}

    def describe(r: dict) -> str:
        text = (f"time mark {r['mark_age_s']:.1f} s ago; node UTC {r['clock_offset_ms']:+.1f} ms against this computer, "
                f"uncertain by {r['uncertainty_ms']:.1f} ms")
        if r["rate_error_ppm"] is not None:
            text += f"; node clock rate {r['rate_error_ppm']:+.1f} ppm, fit residual {r['residual_rms_us']:.0f} µs"
        return text + ("; RUN STARTED WITHOUT TIME MARKS" if r.get("start_unsynced") else "")

    def judge(r: dict):
        return "time off" if abs(r["clock_offset_ms"]) > limit_ms + r["uncertainty_ms"] else None

    link = Poller(f"time: {node}", poll, period_s, log_path=log_path, describe=describe, judge=judge, clock=clock, **kwargs)
    link.own_row_only = True
    return link


def node_pps_link(bus, node: str, address: int, log_path=None, period_s: float = 5.0, max_edge_age_s: float = 2.5,
                  limit_us: float = 2000.0, clock=clocks.time_ns, **kwargs) -> Poller:
    """Poller that follows one logger node's GPS PPS input: are edges arriving once a second, and how far
    are the bus master's time marks from the edges' whole seconds.

    STATUS gives the edge count, the age of the last edge and the count of rejected (too early) edges;
    TIME_REPORT the latest edges and time marks, from which ``timesync.live_mark_offset_us`` measures the
    marks against the PPS seconds. State: ``ok``; ``marks off`` when that offset is beyond ``limit_us``
    (assumed: twice the largest send delay assumed); ``noisy`` when edges were rejected since the last
    poll; ``wrong rate`` when the edges since the last poll are not one a second; lost when the node does
    not answer, has no PPS input, or its last edge is older than ``max_edge_age_s``.
    """
    from .timesync import live_mark_offset_us

    before: dict = {}

    def poll() -> dict:
        status = bus.request_json(address, Msg.STATUS)
        if "pps_edges" not in status:
            raise IOError("the node does not report a PPS input (firmware older than this program?)")
        if status.get("pps_pin", -1) in (-1, None):
            raise IOError("the configuration the node holds has no PPS input: push the configuration")
        if status.get("pps_age_ms") is None:
            raise IOError("no PPS edge since the node started: check the wire from the GPS and that the GPS has a fix")
        age = status["pps_age_ms"] / 1000.0
        if age > max_edge_age_s:
            raise IOError(f"no PPS edge for {age:.0f} s: the GPS lost its fix, or the wire is off")
        report = bus.request_json(address, Msg.TIME_REPORT)
        offset = live_mark_offset_us([tuple(p) for p in report.get("pairs", [])], report.get("pps", []))
        rate = None
        if before and status["local_us"] > before["local_us"]:
            rate = (status["pps_edges"] - before["edges"]) / ((status["local_us"] - before["local_us"]) / 1e6)
        new_rejects = status.get("pps_rejected", 0) - before.get("rejected", status.get("pps_rejected", 0))
        before.update({"local_us": status["local_us"], "edges": status["pps_edges"], "rejected": status.get("pps_rejected", 0)})
        return {"pps_edges": status["pps_edges"], "edge_age_ms": status["pps_age_ms"], "pps_rejected": status.get("pps_rejected", 0),
                "new_rejects": new_rejects, "edges_per_s": None if rate is None else round(rate, 3),
                "mark_offset_us": None if offset is None else round(offset, 1), "node_state": status.get("state")}

    def describe(r: dict) -> str:
        text = f"{r['pps_edges']} edges, the last {r['edge_age_ms']} ms ago"
        if r["mark_offset_us"] is not None:
            text += f"; time marks {r['mark_offset_us']:+.0f} µs against the PPS seconds"
        if r["pps_rejected"]:
            text += f"; {r['pps_rejected']} edges rejected as noise"
        return text

    def judge(r: dict):
        if r["mark_offset_us"] is not None and abs(r["mark_offset_us"]) > limit_us:
            return "marks off"
        if r["new_rejects"] > 0:
            return "noisy"
        if r["edges_per_s"] is not None and abs(r["edges_per_s"] - 1.0) > 0.25:
            return "wrong rate"
        return None

    link = Poller(f"pps: {node}", poll, period_s, log_path=log_path, describe=describe, judge=judge, clock=clock, **kwargs)
    link.own_row_only = True
    return link


class _DirectDoor:
    """Transport that hands frames straight to a ``BusService`` in this process (practice mode)."""

    def __init__(self, service):
        self._service, self._rx, self._buf = service, bytearray(), bytearray()

    def write(self, data: bytes) -> None:
        self._buf += data
        while (end := self._buf.find(0)) >= 0:
            self._rx += self._service.exchange(bytes(self._buf[:end + 1]))
            del self._buf[:end + 1]

    def read(self, timeout: float) -> bytes:
        data = bytes(self._rx)
        self._rx.clear()
        return data

    def close(self) -> None:
        pass


def bus_links(cfg: dict, rig, folder=None, practice: bool = False, bus_url: str | None = None, port: str | None = None,
              link_id: str = "rs485", me: str = "laptop", master: str = "pi") -> dict:
    """The two heartbeat sources of the serial line between this computer and the bus master.

    Real rig, bus reached through the master's TCP door (``bus_url`` starts with ``socket://``): a
    listener on this computer's own serial port, and a poller that asks the master what it hears.
    Real rig with this computer as bus master: nothing, because its port carries the requests.
    Practice mode: a bus master and a listener in this process on a pretend line.
    """
    link = cfg["links"][link_id]
    stations = {st["node"]: st for st in link["stations"]}
    mine, theirs = stations[me], stations[master]
    folder = Path(folder) if folder else None
    names = (f"{link_id}: {master} heard by {me}", f"{link_id}: {me} heard by {master}")
    logs = [folder / f"heartbeat_{link_id}_{who}.jsonl" if folder else None for who in ("listener", "master_view")]
    if practice:
        from .bridge import BusService
        from .simnode import SimNode
        from .transport import Bus, Wire

        wire = Wire()
        service = BusService(wire.tap(), node=SimNode(theirs["address"], master, {}), address=theirs["address"],
                             baud=link["baud"], sync_period_s=1.0, host="127.0.0.1", port=0)
        service.heartbeat_addresses, service.heartbeat_period_s = [mine["address"]], 1.0
        service.start()
        listener = BusListener(wire.tap(), mine["address"], me, theirs["address"], log_path=logs[0], simulated=True,
                               label=names[0])
        view = master_view_link(Bus(_DirectDoor(service), mine["address"], timeout=1.0, retries=0), theirs["address"],
                                mine["address"], names[1], logs[1], simulated=True)
        view.closers.append(service.stop)
        return {names[0]: listener, names[1]: view}
    if not (bus_url or "").startswith("socket://"):
        return {}
    listener = BusListener.open(port or mine["port"], link["baud"], mine["address"], name=me,
                                master_address=theirs["address"], log_path=logs[0], label=names[0])
    view = master_view_link(rig.bus, theirs["address"], mine["address"], names[1], logs[1])
    return {names[0]: listener, names[1]: view}


class Board:
    """Named heartbeat sources shown together.

    ``log`` is called as ``log("link state", link=..., state=..., was=..., detail=...)`` on every
    change of state; pass a session's ``log`` to put the changes in the session log.
    """

    COLOURS = {OK: "#1a7f37", "waiting": "#6e7781", "stale": "#9a6700", "time off": "#9a6700"}

    def __init__(self, log=None, period_s: float = 1.0):
        self.log, self.period_s = log, period_s
        self.sources: dict[str, object] = {}
        self.states: dict[str, str] = {}
        self._widget = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def add(self, name: str, source) -> "Board":
        self.sources[name] = source.start()
        return self

    def remove(self, name: str) -> None:
        """Stop and drop a source, and any clock check that used it."""
        source = self.sources.pop(name, None)
        if source is None:
            return
        source.stop()
        self.states.pop(name, None)
        for other, check in list(self.sources.items()):
            if isinstance(check, ClockCheck) and source in (check.poller, check.reference):
                self.sources.pop(other)
                self.states.pop(other, None)

    def start(self) -> "Board":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        for source in self.sources.values():
            source.stop()

    def _run(self) -> None:
        while not self._stop.wait(self.period_s):
            self.refresh()

    def refresh(self) -> list[dict]:
        """Take a snapshot of every source, report changes of state, redraw the widget."""
        rows = [{"link": name, **{k: v for k, v in source.snapshot().items() if k != "link"}}
                for name, source in list(self.sources.items())]
        for row in rows:
            was = self.states.get(row["link"])
            if row["state"] != was:
                self.states[row["link"]] = row["state"]
                if self.log:
                    self.log("link state", link=row["link"], state=row["state"], was=was, detail=row["detail"],
                             simulated=row["simulated"])
        if self._widget is not None:
            self._widget.value = self._html(rows)
        return rows

    def table(self):
        import pandas as pd

        rows = self.refresh()
        return pd.DataFrame([{"link": r["link"], "state": r["state"], "last heard (s ago)": r["age_s"],
                              "detail": r["detail"] + (" (simulated)" if r["simulated"] else "")} for r in rows],
                            columns=["link", "state", "last heard (s ago)", "detail"])

    def checks(self) -> list[tuple[str, bool]]:
        """One (text, pass) pair per source, for a go / no-go table."""
        return [(f"status: {r['link']}", r["state"] == OK) for r in self.refresh()]

    def _html(self, rows: list[dict]) -> str:
        from html import escape

        cell = "padding:3px 10px;border-bottom:1px solid #8884;text-align:left;vertical-align:top"
        out = [f"<table style='border-collapse:collapse;font-size:13px'><tr><th style='{cell}'>link</th>"
               f"<th style='{cell}'>state</th><th style='{cell}'>last heard</th><th style='{cell}'>detail</th></tr>"]
        for r in rows:
            colour = self.COLOURS.get(r["state"], "#cf222e")
            age = "" if r["age_s"] is None else f"{r['age_s']:.1f} s ago"
            out.append(f"<tr><td style='{cell}'>{escape(r['link'])}</td>"
                       f"<td style='{cell}'><span style='background:{colour};color:#fff;padding:1px 8px;border-radius:3px;"
                       f"font-weight:600'>{escape(r['state'].upper())}</span></td><td style='{cell}'>{age}</td>"
                       f"<td style='{cell}'>{escape(r['detail'])}{' (simulated)' if r['simulated'] else ''}</td></tr>")
        out.append(f"</table><div style='font-size:11px;opacity:.7'>updated {_utc_text(time.time_ns())[11:19]} UTC</div>")
        return "".join(out)

    def html(self) -> str:
        return self._html(self.refresh())

    def widget(self):
        """A table that the board keeps up to date while other cells run. Starts the board."""
        import ipywidgets

        if self._widget is None:
            self._widget = ipywidgets.HTML()
        self._widget.value = self.html()
        self.start()
        return self._widget


# ---- command line --------------------------------------------------------------------------------
def main(argv=None) -> None:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m rigkit.heartbeat", description="Heartbeat checks without the notebook.")
    sub = parser.add_subparsers(dest="what", required=True)
    p = sub.add_parser("listen", help="be a listening station on a serial port and print what is heard")
    p.add_argument("port")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--address", type=int, default=16)
    p.add_argument("--master", type=int, default=1)
    p.add_argument("--log")
    p = sub.add_parser("master", help="be a bus master that sends time marks and heartbeats (stands in for the Pi service)")
    p.add_argument("port")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--address", type=int, default=1)
    p.add_argument("--peer", type=int, action="append", required=True, help="station to send heartbeats to; repeatable")
    p.add_argument("--period", type=float, default=2.0)
    p = sub.add_parser("testpc", help="poll a test PC agent's heartbeat")
    p.add_argument("url")
    p.add_argument("--token")
    p.add_argument("--log")
    for p in sub.choices.values():
        p.add_argument("--seconds", type=float, default=0, help="stop after this long; 0 runs until Ctrl-C")
    args = parser.parse_args(argv)

    if args.what == "master":
        from .bridge import BusService
        from .transport import SerialTransport

        service = BusService(SerialTransport(args.port, args.baud), address=args.address, baud=args.baud, host="127.0.0.1", port=0)
        service.heartbeat_addresses, service.heartbeat_period_s = args.peer, args.period
        service.start()
        source, show, stop = None, lambda: json.dumps(service.peer_report()["peers"]), service.stop
    else:
        if args.what == "listen":
            source = BusListener.open(args.port, args.baud, args.address, master_address=args.master, log_path=args.log)
        else:
            from .testpc import TestPC

            source = testpc_link(TestPC(args.url, args.token), log_path=args.log)
        source.start()
        show, stop = lambda: "{state:10s} {detail}".format(**source.snapshot()), source.stop
    end = time.monotonic() + args.seconds if args.seconds else None
    try:
        while end is None or time.monotonic() < end:
            time.sleep(1.0)
            print(_utc_text(time.time_ns())[11:19], show(), flush=True)
    except KeyboardInterrupt:
        pass
    stop()


if __name__ == "__main__":
    main()
