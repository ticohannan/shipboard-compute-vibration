# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Byte transports for the control bus, and the bus master that talks over them.

``open_transport(url)`` accepts:

``COM5`` or ``/dev/ttyUSB0``    a serial port (USB adapter with an RS485 transceiver)
``socket://192.168.50.10:5485``  a TCP bridge to the bus on another computer
"""

from __future__ import annotations

import json
import struct
import threading
import time

from . import clocks
from .protocol import BROADCAST, REPLY, Frame, FrameReader, Msg, Status, json_payload, wire_bytes


class BusError(IOError):
    """No valid reply (timeout, or only damaged frames)."""


class NodeError(IOError):
    """The node answered with an error status."""

    def __init__(self, status: int, text: str = ""):
        self.status = status
        super().__init__(f"node replied '{Status.names.get(status, status)}' {text}".strip())


class SerialTransport:
    def __init__(self, url: str, baud: int = 115200):
        import serial  # pyserial; imported here so the rest of rigkit works without it

        self._ser = serial.serial_for_url(url, baudrate=baud, timeout=0)
        self.baud = baud

    def write(self, data: bytes) -> None:
        self._ser.write(data)
        self._ser.flush()

    def read(self, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        while True:
            data = self._ser.read(4096)
            if data or time.monotonic() >= deadline:
                return data
            time.sleep(0.0005)

    def close(self) -> None:
        self._ser.close()


class LoopbackTransport:
    """In-process bus with simulated nodes; used for tests and for the notebook's practice mode.

    ``baud`` adds the time the bytes would take on a real line, so throughput figures
    measured in practice mode are of the right order.
    """

    def __init__(self, nodes, baud: int | None = None):
        self.nodes = list(nodes)
        self.baud = baud
        self._reader = FrameReader()
        self._rx = bytearray()
        self.corrupt_next = 0  # tests: damage this many replies

    def write(self, data: bytes) -> None:
        self._wait(len(data))
        for frame in self._reader.feed(data):
            for node in self.nodes:
                if frame.dst in (node.address, BROADCAST):
                    reply = node.handle(frame)
                    if reply is not None and frame.dst != BROADCAST:
                        raw = bytearray(reply.encode())
                        if self.corrupt_next:
                            self.corrupt_next -= 1
                            raw[len(raw) // 2] ^= 0x55
                        self._wait(len(raw))
                        self._rx += raw

    def _wait(self, n: int) -> None:
        if self.baud:
            time.sleep(n * 10 / self.baud)

    def read(self, timeout: float) -> bytes:
        data = bytes(self._rx)
        self._rx.clear()
        return data

    def close(self) -> None:
        pass


class PipeTransport:
    """A bus made of local programs that read frames on stdin and answer on stdout.

    Used to run the firmware's host build (firmware/teensy/rig_node/host_test) under the
    same tests as the simulated nodes. Every program sees every frame, as on a shared bus.
    """

    def __init__(self, commands):
        import subprocess
        import threading

        self._procs = [subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
                       for cmd in commands]
        self._rx = bytearray()
        self._lock = threading.Lock()
        self._event = threading.Event()
        for proc in self._procs:
            threading.Thread(target=self._pump, args=(proc,), daemon=True).start()

    def _pump(self, proc) -> None:
        while True:
            data = proc.stdout.read(4096)
            if not data:
                return
            with self._lock:
                self._rx += data
            self._event.set()

    def write(self, data: bytes) -> None:
        for proc in self._procs:
            proc.stdin.write(data)
            proc.stdin.flush()

    def read(self, timeout: float) -> bytes:
        self._event.wait(timeout)
        with self._lock:
            data = bytes(self._rx)
            self._rx.clear()
            self._event.clear()
        return data

    def close(self) -> None:
        for proc in self._procs:
            proc.stdin.close()
            proc.wait(timeout=5)
            proc.stdout.close()


class Wire:
    """An in-process shared line: every tap hears what the other taps write, as stations on one
    RS485 cable do. For tests and the notebook's practice mode."""

    def __init__(self):
        self.taps: list[WireTap] = []

    def tap(self) -> "WireTap":
        tap = WireTap(self)
        self.taps.append(tap)
        return tap


class WireTap:
    """One station's connection to a ``Wire``. ``connected = False`` is a pulled plug: nothing
    goes out and nothing comes in until it is set back."""

    def __init__(self, wire: Wire):
        self._wire = wire
        self._rx = bytearray()
        self._cond = threading.Condition()
        self.connected = True

    def write(self, data: bytes) -> None:
        if not self.connected:
            return
        for tap in self._wire.taps:
            if tap is not self and tap.connected:
                with tap._cond:
                    tap._rx += data
                    tap._cond.notify_all()

    def read(self, timeout: float) -> bytes:
        with self._cond:
            if not self._rx and timeout > 0:
                self._cond.wait(timeout)
            data = bytes(self._rx)
            self._rx.clear()
        return data

    def close(self) -> None:
        self.connected = False


def open_transport(url: str, baud: int = 115200):
    return SerialTransport(url, baud)


class Bus:
    """Bus master: sends a request, waits for the matching reply, retries on silence."""

    def __init__(self, transport, address: int = 16, timeout: float = 0.5, retries: int = 2):
        self.transport = transport
        self.address = address
        self.timeout = timeout
        self.retries = retries
        self._seq = 0
        self._reader = FrameReader()
        self._lock = threading.RLock()   # one exchange at a time: background monitors share the bus with the cells
        self.lock = self._lock           # public name: the live collector holds it for one poll at a time
        self.stats = {"requests": 0, "retries": 0, "timeouts": 0, "bytes_out": 0, "bytes_in": 0, "busy_s": 0.0}
        self.foreign: dict[int, dict] = {}   # requests heard from other stations: a second master on the line

    @property
    def crc_errors(self) -> int:
        return self._reader.errors

    def broadcast(self, mtype: int, payload: bytes = b"") -> None:
        with self._lock:
            self._seq = (self._seq + 1) & 0xFF
            raw = Frame(BROADCAST, self.address, self._seq, mtype, payload).encode()
            self.transport.write(raw)
            self.stats["bytes_out"] += len(raw)

    def request(self, dst: int, mtype: int, payload: bytes = b"", timeout: float | None = None,
                retries: int | None = None) -> bytes:
        """Send one request; return the reply payload after the status byte."""
        with self._lock:
            t0 = clocks.monotonic()
            try:
                return self._request(dst, mtype, payload, timeout, self.retries if retries is None else retries)
            finally:
                self.stats["busy_s"] += clocks.monotonic() - t0

    def _request(self, dst: int, mtype: int, payload: bytes, timeout: float | None, retries: int) -> bytes:
        timeout = self.timeout if timeout is None else timeout
        self.stats["requests"] += 1
        for attempt in range(retries + 1):
            self._seq = (self._seq + 1) & 0xFF
            raw = Frame(dst, self.address, self._seq, mtype, payload).encode()
            self.transport.write(raw)
            self.stats["bytes_out"] += len(raw)
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                data = self.transport.read(max(remaining, 0))
                self.stats["bytes_in"] += len(data)
                for frame in self._reader.feed(data):
                    if (frame.dst == self.address and frame.src == dst and frame.seq == self._seq
                            and frame.type == (mtype | REPLY)):
                        if not frame.payload:
                            raise BusError("reply without a status byte")
                        if frame.payload[0] != Status.OK:
                            raise NodeError(frame.payload[0], frame.payload[1:].decode("utf-8", "replace"))
                        return frame.payload[1:]
                    self._note_foreign(frame)
                if not data and time.monotonic() >= deadline:
                    break
            if attempt < retries:
                self.stats["retries"] += 1
        self.stats["timeouts"] += 1
        raise BusError(f"no reply from address {dst} to message 0x{mtype:02X} after {retries + 1} tries")

    def _note_foreign(self, frame: Frame) -> None:
        if not frame.is_reply and frame.src != self.address:
            seen = self.foreign.setdefault(frame.src, {"frames": 0})
            seen["frames"] += 1
            seen["last"] = time.monotonic()

    def sniff(self) -> None:
        """Read what is waiting on the line without sending: a master uses this to notice another one."""
        with self._lock:
            for frame in self._reader.feed(self.transport.read(0)):
                self._note_foreign(frame)

    def time_mark(self, sync_id: int, clock=clocks.time_ns) -> None:
        """One TIME_SYNC and its TIME_FOLLOWUP from this computer's clock."""
        with self._lock:
            self.broadcast(Msg.TIME_SYNC, struct.pack("<H", sync_id & 0xFFFF))
            self.broadcast(Msg.TIME_FOLLOWUP, struct.pack("<HQ", sync_id & 0xFFFF, clock()))

    def request_json(self, dst: int, mtype: int, obj=None, timeout: float | None = None, retries: int | None = None):
        reply = self.request(dst, mtype, json_payload(obj) if obj is not None else b"", timeout, retries)
        return json.loads(reply.decode("utf-8")) if reply else None

    # ---- tests of the link itself -------------------------------------------------

    def ping(self, dst: int, payload: bytes = b"rigkit") -> float:
        """Round-trip time in seconds; raises BusError when there is no echo."""
        t0 = time.perf_counter()
        if self.request(dst, Msg.PING, payload) != payload:
            raise BusError("ping payload came back changed")
        return time.perf_counter() - t0

    def throughput(self, dst: int, payload_len: int = 512, count: int = 50) -> dict:
        """Send ``count`` pings of ``payload_len`` bytes; report payload rate and errors."""
        payload = bytes((i * 31 + 7) & 0xFF for i in range(payload_len))
        before = dict(self.stats), self.crc_errors
        ok = 0
        times = []
        t0 = time.perf_counter()
        for _ in range(count):
            try:
                times.append(self.ping(dst, payload))
                ok += 1
            except BusError:
                pass
        elapsed = time.perf_counter() - t0
        wire = 2 * wire_bytes(payload_len) * ok
        return {
            "payload_len": payload_len, "sent": count, "ok": ok, "lost": count - ok,
            "retries": self.stats["retries"] - before[0]["retries"],
            "crc_errors": self.crc_errors - before[1],
            "elapsed_s": elapsed,
            "one_way_payload_bytes_per_s": payload_len * ok / elapsed if elapsed else 0.0,
            "wire_bits_per_s": wire * 10 / elapsed if elapsed else 0.0,
            "round_trip_ms_median": 1000 * sorted(times)[len(times) // 2] if times else None,
            "round_trip_ms_max": 1000 * max(times) if times else None,
        }
