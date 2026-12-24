# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A control-bus node in Python: answers every message of rigkit.protocol.

``Node`` holds everything that does not depend on where the data comes from: message
handling, time pairs, the stored configuration, files, short captures and statistics.
A subclass supplies the clock, the sensors (``acquire``), self-tests and run logging.
``rigkit.simnode.SimNode`` does that with synthetic data; the Raspberry Pi service does
it with real sensors.
"""

from __future__ import annotations

import hashlib
import json
import struct
import time
import zlib

import numpy as np

from .capture import write_capture
from .protocol import REPLY, Frame, Msg, Status, unpack_file_read


class Node:
    firmware = "rigkit node 0.2"
    board = "python"

    def __init__(self, address: int, name: str, devices: dict | None = None):
        """``devices`` maps device id -> {"kind", "rate_hz", "channels", ...}."""
        self.address = address
        self.name = name
        self.devices = devices or {}
        self.files: dict[str, bytes] = {}
        self.state = "idle"
        self.run_id = None
        self.start_utc_ns = None
        self.config_text = bytearray()
        self.config_sha = None
        self.dropped_samples = 0
        self._sync_latch: dict[int, int] = {}
        self._pairs: list[tuple[int, int]] = []
        self._t0 = time.monotonic()
        self.extra_tests: dict = {}   # self-test name -> function(args) -> result, added by the program around the node

    # ---- hooks for subclasses ----------------------------------------------------
    def local_us(self) -> int:
        return int((time.monotonic() - self._t0) * 1e6)

    def storage_free(self) -> int:
        raise NotImplementedError

    def acquire(self, device_id: str, seconds: float) -> tuple[dict, np.ndarray]:
        """Record ``seconds`` of one device: (capture header, raw samples shaped (n, channels))."""
        raise NotImplementedError

    def selftest(self, args: dict) -> dict | None:
        """Result of a self-test, or None when the test name is unknown."""
        return None

    def start_run(self) -> None:
        """Called on ARM, after ``run_id`` and ``start_utc_ns`` are set."""

    def stop_run(self) -> None:
        """Called on STOP while a run is active."""

    def on_time_pair(self, local_us: int, utc_ns: int, sync_id: int) -> None:
        """Called for every completed sync mark."""

    def identity(self) -> dict:
        return {"name": self.name, "firmware": self.firmware, "board": self.board, "config_sha256": self.config_sha}

    def status(self) -> dict:
        return {"state": self.state, "run_id": self.run_id, "local_us": self.local_us(),
                "storage_free": self.storage_free(), "dropped_samples": self.dropped_samples,
                "time_pairs": len(self._pairs)}

    # files: a dict by default; a subclass may keep them in a folder
    def file_names(self) -> list[str]:
        return sorted(self.files)

    def file_size(self, name: str) -> int | None:
        return len(self.files[name]) if name in self.files else None

    def file_read(self, name: str, offset: int, length: int) -> bytes:
        return self.files[name][offset:offset + length]

    def file_crc32(self, name: str) -> int:
        return zlib.crc32(self.files[name])

    def file_write(self, name: str, data: bytes) -> None:
        self.files[name] = data

    def file_delete(self, name: str) -> bool:
        return self.files.pop(name, None) is not None

    # ---- message handling ----------------------------------------------------------
    def handle(self, frame: Frame) -> Frame | None:
        try:
            status, payload = self._dispatch(frame.type, frame.payload)
        except (KeyError, ValueError, struct.error) as exc:
            status, payload = Status.BAD_ARGUMENT, str(exc).encode("utf-8")
        except OSError as exc:
            status, payload = Status.IO_ERROR, str(exc).encode("utf-8")
        if status is None:
            return None
        return Frame(frame.src, self.address, frame.seq, frame.type | REPLY, bytes([status]) + payload[:1000])

    def _json(self, obj) -> tuple[int, bytes]:
        return Status.OK, json.dumps(obj, separators=(",", ":")).encode("utf-8")

    def _dispatch(self, mtype: int, payload: bytes):
        if mtype == Msg.PING:
            return Status.OK, payload
        if mtype == Msg.IDENT:
            return self._json(self.identity())
        if mtype == Msg.STATUS:
            return self._json(self.status())
        if mtype == Msg.TIME_SYNC:
            (sync_id,) = struct.unpack("<H", payload[:2])
            self._sync_latch = {sync_id: self.local_us()}
            return None, b""
        if mtype == Msg.TIME_FOLLOWUP:
            sync_id, utc_ns = struct.unpack("<HQ", payload[:10])
            if sync_id in self._sync_latch:
                local = self._sync_latch.pop(sync_id)
                self._pairs = (self._pairs + [(local, utc_ns)])[-64:]
                self.on_time_pair(local, utc_ns, sync_id)
            return None, b""
        if mtype == Msg.TIME_REPORT:
            return self._json({"pairs": self._pairs[-8:]})
        if mtype == Msg.CONFIG_PUT:
            (offset,) = struct.unpack("<I", payload[:4])
            if offset == 0:
                self.config_text = bytearray()
            if offset != len(self.config_text):
                return Status.BAD_ARGUMENT, b"offset"
            self.config_text += payload[4:]
            return Status.OK, b""
        if mtype == Msg.CONFIG_COMMIT:
            sha = hashlib.sha256(bytes(self.config_text)).digest()
            if sha != payload:
                return Status.BAD_ARGUMENT, b"hash differs"
            self.config_sha = sha.hex()
            self.file_write("node.json", bytes(self.config_text))
            return Status.OK, b""
        if mtype == Msg.CONFIG_HASH:
            return self._json({"sha256": self.config_sha})
        if mtype == Msg.ARM:
            if self.state != "idle":
                return Status.BUSY, b"already armed or running"
            args = json.loads(payload)
            self.run_id, self.start_utc_ns = args["run_id"], args.get("start_utc_ns", 0)
            self.state = "running"
            self.start_run()
            return Status.OK, b""
        if mtype == Msg.STOP:
            if self.state != "idle":
                self.stop_run()
            self.state = "idle"
            return Status.OK, b""
        if mtype == Msg.SELFTEST:
            args = json.loads(payload)
            extra = self.extra_tests.get(args.get("test"))
            result = extra(args) if extra else self.selftest(args)
            if result is None:
                return Status.BAD_ARGUMENT, f"unknown test {args.get('test')}".encode()
            return self._json({"test": args["test"], **result})
        if mtype == Msg.CAPTURE:
            if self.state != "idle":
                return Status.BUSY, b"running"
            args = json.loads(payload)
            if args["device"] not in self.devices:
                return Status.NOT_FOUND, args["device"].encode()
            header, raw = self.acquire(args["device"], args["duration_ms"] / 1000)
            name = f"cap_{args['device']}.rkc"
            blob = write_capture(header, raw)
            self.file_write(name, blob)
            return self._json({"file": name, "size": len(blob)})
        if mtype == Msg.PEEK:
            args = json.loads(payload)
            if args["device"] not in self.devices:
                return Status.NOT_FOUND, args["device"].encode()
            header, raw = self.acquire(args["device"], 0.25)
            x = raw * header["scale"]
            return self._json({"rate_hz": header["rate_hz"], "n": len(x), "unit": header["unit"],
                               "channels": header["channels"],
                               "mean": [round(float(v), 5) for v in x.mean(axis=0)],
                               "rms": [round(float(v), 5) for v in x.std(axis=0)],
                               "min": [round(float(v), 5) for v in x.min(axis=0)],
                               "max": [round(float(v), 5) for v in x.max(axis=0)]})
        if mtype == Msg.FILE_LIST:
            start = json.loads(payload).get("start", 0) if payload else 0
            names = self.file_names()
            page = [{"name": n, "size": self.file_size(n)} for n in names[start:start + 8]]
            return self._json({"files": page, "more": start + 8 < len(names)})
        if mtype == Msg.FILE_INFO:
            name = payload.decode("utf-8")
            if self.file_size(name) is None:
                return Status.NOT_FOUND, payload
            return self._json({"size": self.file_size(name), "crc32": self.file_crc32(name)})
        if mtype == Msg.FILE_READ:
            name, offset, length = unpack_file_read(payload)
            if self.file_size(name) is None:
                return Status.NOT_FOUND, name.encode()
            return Status.OK, self.file_read(name, offset, min(length, 1000))
        if mtype == Msg.FILE_DELETE:
            return (Status.OK, b"") if self.file_delete(payload.decode("utf-8")) else (Status.NOT_FOUND, payload)
        return Status.UNKNOWN_COMMAND, b""
