# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Bus master service: time marks onto the bus, and a TCP door through which another computer
uses the bus.

``BusService`` owns the bus transport (the RS485 port). It

* sends a TIME_SYNC / TIME_FOLLOWUP pair every ``sync_period_s`` from the system clock, which
  on the rig is disciplined by GPS and PPS;
* accepts one TCP client at a time (the orchestration laptop, as ``socket://host:port``) and
  passes its frames to the bus and the replies back, one request at a time;
* answers frames addressed to its own node itself, without putting them on the bus;
* optionally polls every node's STATUS into a log file;
* optionally sends a short PING (a heartbeat) to chosen stations every few seconds, keeps a tally
  per station of what answered, and reports it as the self-test ``bus_peers`` of its own node.
  The orchestration laptop is such a station once it has handed the bus over: its adapter stays
  on the line and answers (rigkit.heartbeat.BusListener).

The service has a role. As ``master`` it does all of the above. As ``slave`` it sends nothing of
its own: no time marks, polls or heartbeats, and frames from the TCP door are not put on the bus.
It stays on the line as a station, and its node answers frames addressed to it, so another
computer (the orchestration laptop on the bench) can be the master. ``set_role`` switches;
``state`` reports the role and what the service hears, including signs of a second master.

Frames are never interleaved: a request holds the bus until its reply arrives or the wait runs
out, and time marks go out only between requests.
"""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from pathlib import Path

from . import clocks
from .protocol import BROADCAST, REPLY, Frame, FrameError, FrameReader, Msg, wire_bytes


class BusService:
    def __init__(self, transport, node=None, address: int = 1, baud: int = 115200, sync_period_s: float = 1.0,
                 host: str = "0.0.0.0", port: int = 5485, reply_wait_s: float = 35.0, clock=clocks.time_ns):
        self.transport, self.node, self.address, self.baud = transport, node, address, baud
        self.sync_period_s, self.reply_wait_s, self.clock = sync_period_s, reply_wait_s, clock
        self._bus_lock = threading.Lock()
        self._stop = threading.Event()
        self._sync_id = 0
        self._seq = 0
        self.stats = {"sync_sent": 0, "requests": 0, "replies": 0, "no_reply": 0, "local": 0, "clients": 0}
        self._server = socket.create_server((host, port))
        self._server.settimeout(0.2)
        self.port = self._server.getsockname()[1]
        self._threads: list[threading.Thread] = []
        self.status_log: Path | None = None
        self.status_addresses: list[int] = []
        self.status_period_s = 10.0
        self.status_reply_wait_s = 0.15   # a silent node costs this much bus time per poll
        self.heartbeat_addresses: list[int] = []
        self.heartbeat_period_s = 2.0
        self.heartbeat_reply_wait_s = 0.15   # as above, per heartbeat
        self.heartbeat_lost_after = 3        # this many silent heartbeats in a row: the station counts as lost
        self.peers: dict[int, dict] = {}
        self._log_lock = threading.Lock()
        self._heartbeats = 0
        if node is not None:
            node.extra_tests["bus_peers"] = lambda args: self.peer_report()
            node.extra_tests["bus_state"] = lambda args: self.state()
        self.role = "master"
        self.role_since_utc_ns = clock()
        self.role_by: str | None = None          # who asked for the latest change of role
        self.role_file: Path | None = None       # when set, the role is kept here across restarts
        self.conflict_window_s = 10.0            # a foreign request counts as a present conflict this long
        self.foreign: dict[int, dict] = {}       # as master: requests heard from other stations (a second master)
        self.masters_heard: dict[int, dict] = {}  # as slave: stations heard sending requests
        self.line = {"echoes": 0, "late_replies": 0, "frame_errors": 0, "answered_as_slave": 0, "refused_as_slave": 0}
        self._sniffer = FrameReader()
        self._sent: list[bytes] = []             # the latest frames written, to tell an echoing adapter from a second master

    # ---- lifecycle ---------------------------------------------------------------------
    def start(self) -> "BusService":
        if self.role_file and self.role_file.exists():
            try:
                self.role = json.loads(self.role_file.read_text(encoding="utf-8"))["role"]
            except (OSError, ValueError, KeyError):
                pass
        targets = [self._serve, self._listen_loop]
        if self.sync_period_s:
            targets.append(self._sync_loop)
        if self.status_log and self.status_addresses:
            targets.append(self._status_loop)
        if self.heartbeat_addresses and self.heartbeat_period_s:
            targets.append(self._heartbeat_loop)
        for target in targets:
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=3)
        self._server.close()

    # ---- role ------------------------------------------------------------------------------
    def set_role(self, role: str, by: str | None = None) -> dict:
        """Become ``master`` or ``slave``. Waits for an exchange in progress to end, so the line is
        quiet when this returns with ``slave``."""
        if role not in ("master", "slave"):
            raise ValueError("role must be 'master' or 'slave'")
        with self._bus_lock:
            changed = role != self.role
            if changed:
                self.role, self.role_since_utc_ns, self.role_by = role, self.clock(), by
                self.foreign, self.masters_heard = {}, {}
                self._sniffer = FrameReader()
                try:
                    self.transport.read(0)        # what the previous master sent last is not a conflict
                except OSError:
                    pass
        if changed:
            self._log({"utc_ns": self.clock(), "address": self.address, "event": f"role {role}", "by": by})
            if self.role_file:
                try:
                    self.role_file.parent.mkdir(parents=True, exist_ok=True)
                    self.role_file.write_text(json.dumps({"role": role, "utc_ns": self.role_since_utc_ns}), encoding="utf-8")
                except OSError:
                    pass
        return self.state()

    def _write(self, raw: bytes) -> None:
        self._sent = (self._sent + [raw])[-8:]
        self.transport.write(raw)

    def _stray(self, data: bytes) -> None:
        """Bytes that arrived outside an exchange of this service. Call with the bus lock held."""
        if not data:
            return
        for frame in self._sniffer.feed(data):
            self._on_stray(frame)
        self.line["frame_errors"] += self._sniffer.errors
        self._sniffer.errors = 0

    def _on_stray(self, frame: Frame) -> None:
        now = self.clock()
        if frame.is_reply:
            self.line["late_replies"] += 1
            return
        if self.role == "master":
            if frame.encode() in self._sent:      # this service's own frame coming back: an adapter that echoes
                self.line["echoes"] += 1
                return
            seen = self.foreign.setdefault(frame.src, {"frames": 0, "first_utc_ns": now})
            if seen["frames"] == 0:
                self._log({"utc_ns": now, "address": frame.src, "event": "request from another master heard"})
            seen["frames"] += 1
            seen["last_utc_ns"] = now
            return
        seen = self.masters_heard.setdefault(frame.src, {"frames": 0})
        seen["frames"] += 1
        seen["last_utc_ns"] = now
        if self.node and frame.dst in (self.address, BROADCAST):
            reply = self.node.handle(frame)
            if reply is not None and frame.dst == self.address:
                time.sleep(0.001)                 # let the master's transceiver release the line
                self.transport.write(reply.encode())
                self.line["answered_as_slave"] += 1

    def _listen_loop(self) -> None:
        """Reads the line between exchanges: as slave to answer the master, as master to notice another one."""
        while not self._stop.wait(0.01):
            with self._bus_lock:
                try:
                    self._stray(self.transport.read(0.02 if self.role == "slave" else 0))
                except OSError:
                    pass

    def state(self) -> dict:
        """Role, and what this service hears on the line. ``conflict`` names a second master when there is one."""
        now = self.clock()

        def recent(table):
            return {str(a): {"frames": v["frames"], "age_s": round((now - v["last_utc_ns"]) / 1e9, 1)}
                    for a, v in sorted(table.items()) if "last_utc_ns" in v}

        foreign, masters = recent(self.foreign), recent(self.masters_heard)
        conflict = None
        if self.role == "master":
            live = [a for a, v in foreign.items() if v["age_s"] <= self.conflict_window_s]
            if live:
                conflict = f"requests from address {', '.join(live)} heard while this station is master"
        else:
            live = [a for a, v in masters.items() if v["age_s"] <= self.conflict_window_s]
            if len(live) > 1:
                conflict = f"more than one master heard: addresses {', '.join(live)}"
        return {"utc_ns": now, "role": self.role, "role_since_utc_ns": self.role_since_utc_ns, "role_by": self.role_by,
                "address": self.address,
                "baud": self.baud, "conflict": conflict, "foreign_requests": foreign, "masters_heard": masters,
                "line": dict(self.line), "sync_sent": self.stats["sync_sent"], "requests": self.stats["requests"],
                "no_reply": self.stats["no_reply"], "clients": self.stats["clients"],
                "heartbeat_addresses": list(self.heartbeat_addresses), "peers": self.peer_report()["peers"]}

    # ---- time marks ------------------------------------------------------------------------
    def send_time_mark(self) -> None:
        """One sync pair. The follow-up carries the time at which the sync frame's last byte left:
        the system clock just before the write, plus the frame's length on the line."""
        with self._bus_lock:
            if self.role != "master":
                return
            self._sync_id = (self._sync_id + 1) & 0xFFFF
            self._seq = (self._seq + 1) & 0xFF
            sync = Frame(BROADCAST, self.address, self._seq, Msg.TIME_SYNC, struct.pack("<H", self._sync_id)).encode()
            local_before = self.node.local_us() if self.node else 0
            t_write = self.clock()
            self._write(sync)
            utc_at_end = t_write + int(len(sync) * 10 / self.baud * 1e9)
            self._seq = (self._seq + 1) & 0xFF
            follow = Frame(BROADCAST, self.address, self._seq, Msg.TIME_FOLLOWUP,
                           struct.pack("<HQ", self._sync_id, utc_at_end)).encode()
            self._write(follow)
            self.stats["sync_sent"] += 1
        if self.node:   # this computer's own node keeps the same pairs, for its run file
            self.node._pairs = (self.node._pairs + [(local_before, t_write)])[-64:]
            self.node.on_time_pair(local_before, t_write, self._sync_id)

    def _sync_loop(self) -> None:
        while not self._stop.wait(self.sync_period_s):
            try:
                self.send_time_mark()
            except OSError:
                pass

    # ---- requests ------------------------------------------------------------------------------
    def exchange(self, raw: bytes, wait_s: float | None = None, for_client: bool = False) -> bytes:
        """Pass one encoded frame (with its trailing zero) to its destination; return the encoded reply or b''.

        ``for_client`` marks a frame from the TCP client: only then does a newer client frame end the wait.
        The service's own polls and heartbeats wait their full time, or traffic from the client would
        make stations look silent."""
        try:
            frame = Frame.decode(raw[:-1])
        except FrameError:
            return b""
        self.stats["requests"] += 1
        out = b""
        if self.node and frame.dst in (self.address, BROADCAST):
            reply = self.node.handle(frame)
            self.stats["local"] += 1
            if reply is not None and frame.dst == self.address:
                return reply.encode()
        if frame.dst == self.address:
            return out
        with self._bus_lock:
            if self.role != "master":         # a slave puts nothing of its own on the line
                self.line["refused_as_slave"] += 1
                return b""
            self._stray(self.transport.read(0))   # what arrived since the last exchange
            self._write(raw)
            if frame.dst == BROADCAST:
                return b""
            reader = FrameReader()
            deadline = time.monotonic() + (self.reply_wait_s if wait_s is None else wait_s)
            while time.monotonic() < deadline and not self._stop.is_set():
                data = self.transport.read(0.05)
                for got in reader.feed(data):
                    if got.src == frame.dst and got.seq == frame.seq and got.type == (frame.type | REPLY):
                        self.stats["replies"] += 1
                        return got.encode()
                    self._on_stray(got)
                if for_client and self._client_gave_up():
                    break
            self.stats["no_reply"] += 1
            return b""

    def _client_gave_up(self) -> bool:
        """True when the client has already sent another frame: it stopped waiting, so free the bus."""
        return bool(self._pending)

    def _serve(self) -> None:
        self._pending = bytearray()
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except (socket.timeout, OSError):
                continue
            self.stats["clients"] += 1
            conn.settimeout(0.05)
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._pending = bytearray()
            reader_stop = threading.Event()
            frames: list[bytes] = []
            lock = threading.Lock()

            def pump():
                buf = bytearray()
                while not reader_stop.is_set():
                    try:
                        data = conn.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    buf.extend(data)
                    while (end := buf.find(0)) >= 0:
                        with lock:
                            frames.append(bytes(buf[:end + 1]))
                            self._pending = bytearray(b"x")
                        del buf[:end + 1]
                reader_stop.set()

            t = threading.Thread(target=pump, daemon=True)
            t.start()
            while not self._stop.is_set() and not (reader_stop.is_set() and not frames):
                with lock:
                    raw = frames.pop(0) if frames else None
                    if not frames:
                        self._pending = bytearray()
                if raw is None:
                    time.sleep(0.002)
                    continue
                reply = self.exchange(raw, for_client=True)
                if reply:
                    try:
                        conn.sendall(reply)
                    except OSError:
                        break
            reader_stop.set()
            conn.close()

    # ---- status log -------------------------------------------------------------------------------
    def _status_loop(self) -> None:
        while not self._stop.wait(self.status_period_s):
            for addr in self.status_addresses if self.role == "master" else []:
                self._seq = (self._seq + 1) & 0xFF
                raw = Frame(addr, self.address, self._seq, Msg.STATUS).encode()
                reply = self.exchange(raw, wait_s=self.status_reply_wait_s)
                entry = {"utc_ns": self.clock(), "address": addr, "reply": None}
                if reply:
                    payload = Frame.decode(reply[:-1]).payload
                    if payload[:1] == b"\x00":
                        entry["reply"] = json.loads(payload[1:])
                self._note_peer(addr, entry["reply"] is not None, None)
                self._log(entry)

    def _log(self, entry: dict) -> None:
        if self.status_log:
            with self._log_lock, self.status_log.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    # ---- heartbeat ----------------------------------------------------------------------------------
    def heartbeat(self, addr: int) -> bool:
        """One PING to a station; True when it answered. The payload is "hb" and a running count."""
        self._heartbeats += 1
        self._seq = (self._seq + 1) & 0xFF
        raw = Frame(addr, self.address, self._seq, Msg.PING, b"hb" + struct.pack("<I", self._heartbeats)).encode()
        t0 = clocks.monotonic()
        answered = bool(self.exchange(raw, wait_s=self.heartbeat_reply_wait_s))
        self._note_peer(addr, answered, clocks.monotonic() - t0)
        return answered

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self.heartbeat_period_s):
            for addr in self.heartbeat_addresses if self.role == "master" else []:
                try:
                    self.heartbeat(addr)
                except OSError:
                    self._note_peer(addr, False, None)

    def _note_peer(self, addr: int, answered: bool, round_trip_s: float | None) -> None:
        """Tally of one station. A heartbeat station that starts or stops answering gets a line in the status log."""
        p = self.peers.setdefault(addr, {"polls": 0, "replies": 0, "missed_run": 0, "last_reply_utc_ns": None,
                                         "rtt_ms": None, "answering": None})
        p["polls"] += 1
        was = p["answering"]
        if answered:
            p["replies"] += 1
            p["missed_run"] = 0
            p["last_reply_utc_ns"] = self.clock()
            if round_trip_s is not None:
                p["rtt_ms"] = round(1000 * round_trip_s, 2)
            p["answering"] = True
        else:
            p["missed_run"] += 1
            if p["missed_run"] >= self.heartbeat_lost_after:
                p["answering"] = False
        if p["answering"] != was and addr in self.heartbeat_addresses:
            self._log({"utc_ns": self.clock(), "address": addr,
                       "event": "heartbeat answering" if p["answering"] else "heartbeat lost",
                       "missed_run": p["missed_run"]})

    def peer_report(self) -> dict:
        """What this bus master hears from each station it polls (self-test ``bus_peers``)."""
        now = self.clock()
        peers = {}
        blank = {"polls": 0, "replies": 0, "missed_run": 0, "last_reply_utc_ns": None, "rtt_ms": None, "answering": None}
        for addr in sorted(set(self.peers) | set(self.heartbeat_addresses)):
            p = self.peers.get(addr, blank)
            last = p["last_reply_utc_ns"]
            peers[str(addr)] = {"hb": addr in self.heartbeat_addresses, "answering": p["answering"],
                                "polls": p["polls"], "replies": p["replies"], "missed_run": p["missed_run"],
                                "age_s": None if last is None else round((now - last) / 1e9, 1), "rtt_ms": p["rtt_ms"]}
        return {"utc_ns": now, "sync_sent": self.stats["sync_sent"], "clients": self.stats["clients"],
                "heartbeat_period_s": self.heartbeat_period_s, "peers": peers}


def serial_gps_reader(port: str, baud: int = 9600):
    """Returns ``reader(seconds)`` that gives the NMEA lines seen on a serial port in that time."""
    import serial

    ser = serial.Serial(port, baud, timeout=0.1)

    def reader(seconds: float) -> list[str]:
        lines, deadline = [], time.monotonic() + seconds
        while True:
            raw = ser.readline()
            if raw:
                lines.append(raw.decode("ascii", "replace"))
            if time.monotonic() >= deadline and not ser.in_waiting:
                return lines

    return reader


__all__ = ["BusService", "serial_gps_reader", "wire_bytes"]
