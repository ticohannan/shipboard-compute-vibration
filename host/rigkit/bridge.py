# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Bus master service: time marks onto the bus, and a TCP door through which another computer
uses the bus.

``BusService`` owns the bus transport (the RS485 port). It

* sends a TIME_SYNC / TIME_FOLLOWUP pair every ``sync_period_s`` from the system clock, which
  on the rig is disciplined by GPS and PPS;
* accepts one TCP client at a time (the orchestration laptop, as ``socket://host:port``) and
  passes its frames to the bus and the replies back, one request at a time;
* answers frames addressed to its own node itself, without putting them on the bus;
* optionally polls every node's STATUS into a log file.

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

from .protocol import BROADCAST, REPLY, Frame, FrameError, FrameReader, Msg, wire_bytes


class BusService:
    def __init__(self, transport, node=None, address: int = 1, baud: int = 115200, sync_period_s: float = 1.0,
                 host: str = "0.0.0.0", port: int = 5485, reply_wait_s: float = 35.0, clock=time.time_ns):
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

    # ---- lifecycle ---------------------------------------------------------------------
    def start(self) -> "BusService":
        targets = [self._serve]
        if self.sync_period_s:
            targets.append(self._sync_loop)
        if self.status_log and self.status_addresses:
            targets.append(self._status_loop)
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

    # ---- time marks ------------------------------------------------------------------------
    def send_time_mark(self) -> None:
        """One sync pair. The follow-up carries the time at which the sync frame's last byte left:
        the system clock just before the write, plus the frame's length on the line."""
        with self._bus_lock:
            self._sync_id = (self._sync_id + 1) & 0xFFFF
            self._seq = (self._seq + 1) & 0xFF
            sync = Frame(BROADCAST, self.address, self._seq, Msg.TIME_SYNC, struct.pack("<H", self._sync_id)).encode()
            local_before = self.node.local_us() if self.node else 0
            t_write = self.clock()
            self.transport.write(sync)
            utc_at_end = t_write + int(len(sync) * 10 / self.baud * 1e9)
            self._seq = (self._seq + 1) & 0xFF
            follow = Frame(BROADCAST, self.address, self._seq, Msg.TIME_FOLLOWUP,
                           struct.pack("<HQ", self._sync_id, utc_at_end)).encode()
            self.transport.write(follow)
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
    def exchange(self, raw: bytes, wait_s: float | None = None) -> bytes:
        """Pass one encoded frame (with its trailing zero) to its destination; return the encoded reply or b''."""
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
            self.transport.read(0)            # drop stale bytes
            self.transport.write(raw)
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
                if self._client_gave_up():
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
                reply = self.exchange(raw)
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
            for addr in self.status_addresses:
                self._seq = (self._seq + 1) & 0xFF
                raw = Frame(addr, self.address, self._seq, Msg.STATUS).encode()
                reply = self.exchange(raw, wait_s=self.status_reply_wait_s)
                entry = {"utc_ns": self.clock(), "address": addr, "reply": None}
                if reply:
                    payload = Frame.decode(reply[:-1]).payload
                    if payload[:1] == b"\x00":
                        entry["reply"] = json.loads(payload[1:])
                with self.status_log.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")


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
