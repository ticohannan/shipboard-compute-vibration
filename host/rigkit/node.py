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
import threading
import struct
import zlib

import numpy as np

from . import clocks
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
        self.outputs: dict[str, dict] = {}     # LEDs on pins: sync flashes and lights (load_outputs)
        # GPS PPS input (load_pps): edges counted, the latest kept for TIME_REPORT, those of a run for its file
        self.pps_pin: int | None = None
        self.pps_edges = self.pps_rejected = 0
        self._pps_recent: list[int] = []
        self.run_pps: list[tuple[int, int, int]] = []     # (node time, edge number, microseconds since the edge before)
        self.run_events: list[tuple[int, str]] = []   # (node time, text) for the run file, where a subclass keeps them
        self.resumes = 0          # how often the current run was taken up again after a restart
        self.part = 0             # number of the run's part file being written
        self._sync_latch: dict[int, int] = {}
        self._pairs: list[tuple[int, int]] = []
        self._t0 = clocks.monotonic()
        self._live: dict[str, dict] = {}   # device -> reduced-signal state (see _live_reply)
        self.extra_tests: dict = {}   # self-test name -> function(args) -> result, added by the program around the node

    # ---- hooks for subclasses ----------------------------------------------------
    def local_us(self) -> int:
        return int((clocks.monotonic() - self._t0) * 1e6)

    def storage_free(self) -> int:
        raise NotImplementedError

    def acquire(self, device_id: str, seconds: float) -> tuple[dict, np.ndarray]:
        """Record ``seconds`` of one device: (capture header, raw samples shaped (n, channels))."""
        raise NotImplementedError

    MAX_OUTPUTS = 4

    def load_outputs(self, devices: dict) -> None:
        """Take the LEDs on this node's pins from the configuration's devices (part ``led``), as the firmware
        does: role ``sync`` flashes at an instant written into the run file, role ``light`` is switched."""
        self.outputs = {}
        for dev_id, dev in devices.items():
            pin = (dev.get("pins") or {}).get("out")
            if dev.get("part") != "led" or pin is None or len(self.outputs) >= self.MAX_OUTPUTS:
                continue
            s = dev.get("settings") or {}
            self.outputs[dev_id] = {"pin": pin, "role": "light" if s.get("role") == "light" else "sync",
                                    "active_low": bool(s.get("active_low", False)), "flash_ms": int(s.get("flash_ms", 100)),
                                    "period_s": float(s.get("flash_period_s", 10)) if s.get("role") != "light" else 0.0,
                                    "level": 0, "flashes": 0}
            self.output_write(pin, 255 if self.outputs[dev_id]["active_low"] else 0)

    def output_write(self, pin, level: int) -> None:
        """Drive an output pin: 0 off, 255 on, between dimmed. Board hook; nothing to drive here."""

    def log_event(self, text: str, local_us: int | None = None) -> None:
        """Put an event into the run file. Here it is kept for the subclass that writes the file."""
        self.run_events.append((self.local_us() if local_us is None else local_us, text))

    def _output(self, args: dict):
        out = self.outputs.get(args.get("device"))
        if out is None:
            return Status.NOT_FOUND, str(args.get("device")).encode()
        now = self.local_us()
        drive = lambda level: self.output_write(out["pin"], 255 - level if out["active_low"] else level)   # noqa: E731
        flash_ms = float(args.get("flash_ms") or 0)
        if flash_ms > 0:
            if flash_ms > 5000:
                return Status.BAD_ARGUMENT, b"flash_ms above 5000"
            drive(255)
            out["flashes"] += 1
            if self.state == "running":
                self.log_event(json.dumps({"output": args["device"], "flash_ms": int(flash_ms), "n": out["flashes"]},
                                          separators=(",", ":")), now)
            threading.Timer(flash_ms / 1000.0, lambda: drive(out["level"])).start()
        elif "level" in args or "on" in args:
            level = float(args["level"]) if "level" in args else (255 if args["on"] else 0)
            if not 0 <= level <= 255:
                return Status.BAD_ARGUMENT, b"level 0 to 255"
            out["level"] = int(level)
            drive(out["level"])
            if self.state == "running":
                self.log_event(json.dumps({"output": args["device"], "level": out["level"]}, separators=(",", ":")), now)
        return self._json({"device": args["device"], "role": out["role"], "level": out["level"], "flashes": out["flashes"],
                           "t_local_us": now})

    def selftest(self, args: dict) -> dict | None:
        """Result of a self-test, or None when the test name is unknown."""
        return None

    def start_run(self) -> None:
        """Called on ARM, after ``run_id`` and ``start_utc_ns`` are set."""

    def stop_run(self) -> None:
        """Called on STOP while a run is active."""

    def on_time_pair(self, local_us: int, utc_ns: int, sync_id: int) -> None:
        """Called for every completed sync mark."""

    def live_info(self, device_id: str) -> dict | None:
        """{"rate_hz", "channels", "dtype", "scale"} of a stream that can give a reduced live signal, or None."""
        return None

    def live_source(self, device_id: str):
        """(node time in us of the first sample, raw samples shaped (n, channels)) recorded since the last call."""
        return self.local_us(), np.zeros((0, 1))

    def _live_reply(self, device: str, rate_hz: float):
        """LIVE, as the firmware does it: the mean of every ``every`` samples is kept in a ring of
        LIVE_RING while a run records; each call hands out what has gathered and sets the rate."""
        from .protocol import LIVE_IDLE, LIVE_LOST, LIVE_PREVIEW, LIVE_RING, LIVE_SLOTS, LIVE_STALE_US, pack_live

        info = self.live_info(device)
        if info is None:
            return Status.NOT_FOUND, b"no live signal for this device"
        channels, as_int = len(info["channels"]), info["dtype"] == "int16"
        idle = {"running": 0, "preview": LIVE_IDLE | LIVE_PREVIEW}.get(self.state, LIVE_IDLE)
        sampling = self.state in ("running", "preview")
        now = self.local_us()
        for d in [d for d, st in self._live.items() if d != device and now - st["read_us"] > LIVE_STALE_US]:
            del self._live[d]
        if rate_hz <= 0:
            self._live.pop(device, None)
            return Status.OK, pack_live(0, 0.0, info["scale"], [], channels, as_int, idle, 0)
        every = int(min(max(round(info["rate_hz"] / rate_hz), 1), 30000))
        st = self._live.get(device)
        if st is None:
            if len(self._live) >= LIVE_SLOTS:
                return Status.BUSY, b"no free live slot"
            st = self._live[device] = {"every": 0}
        if st["every"] != every:
            cic = as_int and every > 1
            st.update(every=every, pending=np.zeros((0, channels)), pending_us=0, ring=[], newest_us=0, lost=False,
                      cic=cic, settle=3 if cic else 0, integ=np.zeros((3, channels), dtype=np.int64),
                      comb=np.zeros((3, channels), dtype=np.int64))
        st["read_us"] = now
        period_us = every * 1e6 / info["rate_hz"]
        if sampling:
            t0, raw = self.live_source(device)
            x = np.asarray(raw).reshape(-1, channels)
            if len(x):
                if not len(st["pending"]):
                    st["pending_us"] = t0
                x = np.concatenate([st["pending"], x])
                groups = len(x) // every
                used = x[:groups * every]
                if not groups:
                    out = np.zeros((0, channels))
                elif st["cic"]:      # three integrators at the full rate, three differences at the reduced rate
                    d = used.astype(np.int64)
                    with np.errstate(over="ignore"):
                        for k in range(3):
                            d = st["integ"][k] + np.cumsum(d, axis=0, dtype=np.int64)   # wraps, as in the firmware
                            st["integ"][k] = d[-1]
                        d = d[every - 1::every]
                        for k in range(3):
                            prev = np.concatenate([st["comb"][k][None, :], d[:-1]])
                            st["comb"][k] = d[-1]
                            d = d - prev
                    out = d.astype(np.float64) / float(every) ** 3 * info["scale"]
                else:
                    out = used.astype(np.float64).reshape(groups, every, channels).mean(axis=1) * info["scale"]
                last_start = st["pending_us"] + (groups - 1) * period_us
                skip = min(st["settle"], len(out))
                st["settle"] -= skip
                out = out[skip:]
                if len(out):
                    st["newest_us"] = last_start + (-period_us / 2 if st["cic"] else period_us / 2)
                    st["ring"].extend(out)
                    if len(st["ring"]) > LIVE_RING:
                        st["ring"], st["lost"] = st["ring"][-LIVE_RING:], True
                st["pending"], st["pending_us"] = x[groups * every:], st["pending_us"] + groups * period_us
        ring = st["ring"]
        t_first = max(st["newest_us"] - (len(ring) - 1) * period_us, 0) if ring else 0
        reply = pack_live(t_first, info["rate_hz"] / every, info["scale"], ring, channels, as_int,
                          (LIVE_LOST if st["lost"] else 0) | idle, every)
        sent = (len(reply) - 24) // (channels * (2 if as_int else 4))
        st["ring"], st["lost"] = ring[sent:], False
        return Status.OK, reply

    def identity(self) -> dict:
        return {"name": self.name, "firmware": self.firmware, "board": self.board, "config_sha256": self.config_sha}

    def status(self) -> dict:
        self.collect_pps()
        now = self.local_us()
        return {"state": self.state, "run_id": self.run_id, "local_us": now,
                "storage_free": self.storage_free(), "dropped_samples": self.dropped_samples,
                "time_pairs": len(self._pairs), "resumes": self.resumes, "part": self.part,
                "pps_pin": -1 if self.pps_pin is None else self.pps_pin, "pps_edges": self.pps_edges,
                "pps_age_ms": (now - self._pps_recent[-1]) // 1000 if self._pps_recent else None,
                "pps_rejected": self.pps_rejected}

    # ---- GPS PPS input: recorded, never used to set the clock ---------------------------------------
    PPS_MIN_GAP_US = 150000      # an edge sooner than this after the last one is not recorded (assumed, as in the firmware)

    def load_pps(self, devices: dict) -> None:
        """Take the PPS input from the configuration's devices (part ``pps_input``, pin ``in``), as the firmware does."""
        pin = next(((dev.get("pins") or {}).get("in") for dev in devices.values() if dev.get("part") == "pps_input"), None)
        pin = int(pin) if pin is not None and str(pin).lstrip("-").isdigit() else pin
        if pin != self.pps_pin:
            self.pps_pin, self.pps_edges, self.pps_rejected, self._pps_recent = pin, 0, 0, []

    def collect_pps(self) -> None:
        """Board hook: hand any edges captured since the last call to ``pps_edge``. Nothing to collect here."""

    def pps_edge(self, local_us: int) -> None:
        """One rising PPS edge at node time ``local_us`` (called by whatever captures the edges)."""
        if self.pps_pin is None:
            return
        gap = local_us - self._pps_recent[-1] if self._pps_recent else 0
        if self._pps_recent and gap < self.PPS_MIN_GAP_US:
            self.pps_rejected += 1
            return
        self.pps_edges += 1
        self._pps_recent = (self._pps_recent + [int(local_us)])[-8:]
        if self.state == "running":
            self.log_pps(int(local_us), self.pps_edges, int(gap))

    def log_pps(self, local_us: int, number: int, gap_us: int) -> None:
        """Put a PPS edge into the run file. Here it is kept for the subclass that writes the file."""
        self.run_pps.append((local_us, number, gap_us))

    MAX_RESUMES = 50

    def resume_run(self) -> bool:
        """Call when the node starts. If it stopped while recording (the marker file ``run.state`` is
        there), it goes on recording the same run in a new part file, as the firmware does. The clock
        of a restarted node begins again, so the new part says in its header that it is a resumption."""
        size = self.file_size("run.state")
        if not size or self.state != "idle":
            return False
        try:
            marker = json.loads(self.file_read("run.state", 0, size))
            run_id, resumes = marker["run_id"], int(marker.get("resumes", 0)) + 1
        except (ValueError, KeyError, TypeError):
            run_id, resumes = None, 0
        if not run_id or resumes > self.MAX_RESUMES or not self.devices:
            self.file_delete("run.state")
            return False
        names = set(self.file_names())
        self.part = next(n for n in range(1000) if f"run_{run_id}_p{n:03d}.rkr" not in names)
        self.run_id, self.resumes, self.start_utc_ns = run_id, resumes, 0
        self.file_write("run.state", json.dumps({"run_id": run_id, "resumes": resumes}).encode())
        self.state = "running"
        self.start_run()
        return True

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
            self.collect_pps()
            return self._json({"pairs": self._pairs[-8:], "pps": self._pps_recent[-4:]})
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
            try:
                self.load_outputs(json.loads(bytes(self.config_text)).get("devices", {}))
                self.load_pps(json.loads(bytes(self.config_text)).get("devices", {}))
            except ValueError:
                pass
            return Status.OK, b""
        if mtype == Msg.CONFIG_HASH:
            return self._json({"sha256": self.config_sha})
        if self.state == "preview" and mtype in (Msg.ARM, Msg.STOP, Msg.SELFTEST, Msg.CAPTURE, Msg.CONFIG_PUT,
                                                 Msg.CONFIG_COMMIT, Msg.FILE_DELETE):
            self.state = "idle"       # anything that needs the sensors or the card for itself ends a preview
        if mtype == Msg.OUTPUT:
            return self._output(json.loads(payload))
        if mtype == Msg.PREVIEW:
            on = bool(json.loads(payload).get("on")) if payload else False
            if on and self.state not in ("idle", "preview"):
                return Status.BUSY, b"armed or running"
            if on or self.state == "preview":
                self.state = "preview" if on else "idle"
            return Status.OK, b""
        if mtype == Msg.ARM:
            if self.state != "idle":
                return Status.BUSY, b"already armed or running"
            args = json.loads(payload)
            self.collect_pps()              # edges from before the run are counted, not recorded
            self.run_id, self.start_utc_ns = args["run_id"], args.get("start_utc_ns", 0)
            self.resumes = self.part = 0
            self.run_events, self.run_pps = [], []
            for out in self.outputs.values():
                out["flashes"] = 0
            if args.get("resume", 1):       # the marker that lets a restarted node take the run up again
                self.file_write("run.state", json.dumps({"run_id": self.run_id, "resumes": 0}).encode())
            self.state = "running"
            self.start_run()
            return Status.OK, b""
        if mtype == Msg.STOP:
            if self.state != "idle":
                self.stop_run()
            self.state = "idle"
            self.file_delete("run.state")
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
        if mtype == Msg.LIVE:
            args = json.loads(payload)
            if args["device"] not in self.devices:
                return Status.NOT_FOUND, args["device"].encode()
            return self._live_reply(args["device"], float(args.get("rate_hz", 0)))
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
