# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A control-bus node on a Linux single-board computer (the Raspberry Pi of the rig).

It answers the same messages as a microcontroller node. Its sensors are DS18B20 probes
through the kernel's 1-Wire driver and a GPS receiver's NMEA text; files live in a folder;
runs are logged by a background thread into a run file.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
import zlib
from pathlib import Path

import numpy as np

from . import onewire
from .node import Node
from .runfile import RunWriter


def parse_pps_assert(text: str) -> tuple[float, int] | None:
    """'/sys/class/pps/pps0/assert' holds 'seconds.nanoseconds#sequence'."""
    try:
        stamp, seq = text.strip().split("#")
        return float(stamp), int(seq)
    except ValueError:
        return None


def nmea_checksum_ok(sentence: str) -> bool:
    sentence = sentence.strip()
    if not sentence.startswith("$") or "*" not in sentence:
        return False
    body, _, given = sentence[1:].partition("*")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(given[:2], 16)
    except ValueError:
        return False


def parse_gga(sentence: str) -> dict | None:
    """Fix quality and satellite count from a GGA sentence."""
    if not nmea_checksum_ok(sentence):
        return None
    f = sentence.split("*")[0].split(",")
    if len(f) < 10 or not f[0].endswith("GGA"):
        return None
    return {"utc": f[1], "fix_quality": int(f[6] or 0), "satellites": int(f[7] or 0),
            "hdop": float(f[8]) if f[8] else None, "has_fix": (f[6] or "0") != "0"}


def _nmea_degrees(value: str, hemisphere: str) -> float | None:
    if not value:
        return None
    dot = value.index(".")
    degrees = float(value[:dot - 2]) + float(value[dot - 2:]) / 60.0
    return -degrees if hemisphere in ("S", "W") else degrees


def parse_rmc(sentence: str) -> dict | None:
    """Time, position, speed and course over ground from an RMC sentence.

    Course over ground is the direction of travel, not the heading: they differ when drifting."""
    if not nmea_checksum_ok(sentence):
        return None
    f = sentence.split("*")[0].split(",")
    if len(f) < 10 or not f[0].endswith("RMC") or len(f[1]) < 6 or len(f[9]) != 6:
        return None
    return {"utc": f"20{f[9][4:6]}-{f[9][2:4]}-{f[9][0:2]}T{f[1][0:2]}:{f[1][2:4]}:{f[1][4:]}Z",
            "valid": f[2] == "A", "lat_deg": _nmea_degrees(f[3], f[4]), "lon_deg": _nmea_degrees(f[5], f[6]),
            "speed_kn": float(f[7]) if f[7] else None, "course_deg": float(f[8]) if f[8] else None}


def gps_track(run):
    """Position, speed and course from the GPS sentences stored in a run file, indexed by the GPS's own UTC."""
    import pandas as pd

    rows = [r for r in (parse_rmc(text) for _, text in run.events) if r and r["valid"]]
    frame = pd.DataFrame(rows, columns=["utc", "valid", "lat_deg", "lon_deg", "speed_kn", "course_deg"])
    frame["utc"] = pd.to_datetime(frame["utc"], utc=True)
    return frame.set_index("utc").drop(columns="valid")


class LinuxNode(Node):
    firmware = "rigkit linux node 0.2"
    board = "linux"

    def __init__(self, address: int, name: str, data_dir, w1_root=onewire.W1_ROOT, pps_path="/sys/class/pps/pps0/assert",
                 gps_reader=None):
        """``gps_reader(seconds)`` returns the NMEA lines received in that time, or None when there is no GPS."""
        super().__init__(address, name, {})
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.w1_root = Path(w1_root)
        self.pps_path = Path(pps_path)
        self.gps_reader = gps_reader
        self._run_thread: threading.Thread | None = None
        self._run_stop = threading.Event()
        self._run_lock = threading.Lock()
        self._writer: RunWriter | None = None
        self._run_file = None
        self._temps: onewire.TempReader | None = None
        self._run_names: dict[str, int] = {}     # Linux probe name -> stream index, while a run records
        stored = self.data_dir / "node.json"
        if stored.exists():
            self._apply(stored.read_bytes())
        self.resume_run()        # the service stopped while recording: take the run up again in a new part file

    def local_us(self) -> int:
        return time.monotonic_ns() // 1000

    def storage_free(self) -> int:
        return shutil.disk_usage(self.data_dir).free

    # ---- files in a folder -------------------------------------------------------
    def _path(self, name: str) -> Path:
        if "/" in name or "\\" in name or name.startswith("."):
            raise ValueError("bad file name")
        return self.data_dir / name

    def file_names(self) -> list[str]:
        return sorted(p.name for p in self.data_dir.iterdir() if p.is_file() and not p.name.startswith("."))

    def file_size(self, name: str) -> int | None:
        p = self._path(name)
        return p.stat().st_size if p.is_file() else None

    def file_read(self, name: str, offset: int, length: int) -> bytes:
        with open(self._path(name), "rb") as f:
            f.seek(offset)
            return f.read(length)

    def file_crc32(self, name: str):
        if self.file_size(name) > 8 * 1024 * 1024:
            return None
        return zlib.crc32(self._path(name).read_bytes())

    def file_write(self, name: str, data: bytes) -> None:
        self._path(name).write_bytes(data)
        if name == "node.json":
            self._apply(data)

    def file_delete(self, name: str) -> bool:
        p = self._path(name)
        if not p.is_file():
            return False
        p.unlink()
        return True

    # ---- configuration -> device table ----------------------------------------------
    def _apply(self, text: bytes) -> None:
        import hashlib
        import json

        view = json.loads(text)
        self.config_text = bytearray(text)
        self.config_sha = hashlib.sha256(text).hexdigest()
        devices = {}
        for dev_id, dev in view.get("devices", {}).items():
            if dev.get("part") == "ds18b20":
                devices[dev_id] = {"kind": "temperature", "rate_hz": 1.0, "channels": ["temp_c"],
                                   "rom_id": dev.get("rom_id")}
        self.devices = devices
        self.load_outputs(view.get("devices", {}))
        self.load_pps(view.get("devices", {}))      # recorded if something calls pps_edge; the Pi's own PPS goes to chrony

    def output_write(self, pin, level: int) -> None:
        """Drive a GPIO with Raspberry Pi OS's ``pinctrl`` (on or off; no dimming). Switching takes some
        milliseconds after the time was read, so the Pi's outputs are for lights; sync flashes belong on
        the Teensys. Not yet run on a Pi."""
        import shutil
        import subprocess

        number = str(pin).upper().replace("GPIO", "")
        if shutil.which("pinctrl") and number.isdigit():
            subprocess.run(["pinctrl", "set", number, "op", "dh" if level >= 128 else "dl"], check=False, timeout=2)

    def log_pps(self, local_us: int, number: int, gap_us: int) -> None:
        with self._run_lock:
            if self._writer is not None:
                self._writer.pps(local_us, number, gap_us)

    def log_event(self, text: str, local_us: int | None = None) -> None:
        with self._run_lock:
            if self._writer is not None:
                self._writer.event(self.local_us() if local_us is None else local_us, text)

    def _probe_names(self) -> dict[str, str]:
        """Device id -> Linux 1-Wire name. Configured rom_id wins; the rest are matched in sorted order."""
        found = onewire.scan(self.w1_root)
        out, free = {}, [n for n in found]
        for dev_id, dev in self.devices.items():
            if dev.get("rom_id") in found:
                out[dev_id] = dev["rom_id"]
                free.remove(dev["rom_id"])
        for dev_id in self.devices:
            if dev_id not in out and free:
                out[dev_id] = free.pop(0)
        return out

    def temp_reader(self) -> onewire.TempReader:
        """The background probe reader, started on first use. It reads all probes once a second and keeps
        the newest values, so PEEK, captures and the run log never wait for a conversion themselves."""
        if self._temps is None:
            self._temps = onewire.TempReader(self.w1_root, lambda: list(self._probe_names().values()), self.local_us,
                                             period_s=1.0, on_pass=self._on_temps).start()
        return self._temps

    def close(self) -> None:
        if self._temps is not None:
            self._temps.stop()
            self._temps = None

    def acquire(self, device_id: str, seconds: float):
        """The newest reading at once; for more than a second, one reading per pass of the reader."""
        name = self._probe_names().get(device_id)
        reader = self.temp_reader()
        n = max(int(round(seconds)), 1)
        values, t0_us = [], self.local_us()
        seen = reader.wait_pass(0, timeout=5.0)        # only the very first call after start-up waits
        for k in range(n):
            stamp, value = reader.latest.get(name, (self.local_us(), None))
            if k == 0:
                t0_us = stamp
            values.append(float("nan") if value is None else value)
            if k + 1 < n:
                seen = reader.wait_pass(seen, timeout=5.0)
        header = {"device": device_id, "rate_hz": 1.0, "channels": ["temp_c"], "dtype": "float32", "scale": 1.0,
                  "unit": "degC", "t0_local_us": t0_us, "node": self.name, "w1_name": name,
                  "read_method": reader.method}
        return header, np.array(values, dtype="float32").reshape(-1, 1)

    # ---- self-tests ------------------------------------------------------------------
    def selftest(self, args: dict):
        test = args["test"]
        if test == "onewire_scan":
            readings = onewire.read_all(self.w1_root)
            reader = self.temp_reader()
            reader.wait_pass(0, timeout=5.0)
            return {"roms": [r["device"] for r in readings], "readings": readings,
                    "assigned": self._probe_names(), "read_method": reader.method,
                    "pass_s": round(reader.pass_s, 3)}
        if test == "pps":
            first = parse_pps_assert(self.pps_path.read_text()) if self.pps_path.exists() else None
            if first is None:
                return {"ok": False, "error": f"{self.pps_path} missing: PPS overlay not loaded or wrong pin"}
            time.sleep(float(args.get("wait_s", 2.2)))
            second = parse_pps_assert(self.pps_path.read_text())
            pulses = second[1] - first[1]
            return {"ok": pulses >= 1, "pulses": pulses, "last_edge_unix": second[0],
                    "fraction_of_second": round(second[0] % 1.0, 6)}
        if test == "gps":
            if not self.gps_reader:
                return {"ok": False, "error": "no GPS port configured"}
            lines = self.gps_reader(float(args.get("seconds", 2.5)))
            good = [ln for ln in lines if nmea_checksum_ok(ln)]
            gga = next((g for g in (parse_gga(ln) for ln in good) if g), None)
            return {"ok": bool(gga and gga["has_fix"]), "sentences": len(lines), "checksum_ok": len(good), "gga": gga}
        if test == "chrony":
            try:
                tracking = subprocess.run(["chronyc", "-c", "tracking"], capture_output=True, text=True, timeout=5)
                sources = subprocess.run(["chronyc", "-c", "sources"], capture_output=True, text=True, timeout=5)
            except (OSError, subprocess.TimeoutExpired) as exc:
                return {"ok": False, "error": str(exc)}
            f = tracking.stdout.strip().split(",")
            ok = tracking.returncode == 0 and len(f) > 4
            return {"ok": ok, "reference": f[1] if ok else None, "stratum": int(f[2]) if ok else None,
                    "system_offset_s": float(f[4]) if ok else None,
                    "sources": [ln.split(",")[:3] for ln in sources.stdout.strip().splitlines()]}
        if test == "sd_speed":
            from .notebook import disk_write_speed

            return disk_write_speed(self.data_dir, size_mb=int(args.get("size_mb", 16)))
        return None

    # ---- runs ----------------------------------------------------------------------------
    def start_run(self) -> None:
        streams = [{"device": d, "dtype": "float32", "channels": ["temp_c"], "rate_hz": 1.0, "scale": 1.0,
                    "unit": "degC"} for d in self.devices]
        self._run_file = open(self.data_dir / f"run_{self.run_id}_p{self.part:03d}.rkr", "wb")
        self._writer = RunWriter(self._run_file, self.name, self.run_id, streams, self.config_sha, self.start_utc_ns,
                                 extra={"part": self.part, "resumed": self.resumes, "clock": "local_us (CLOCK_MONOTONIC)"})
        for local, utc in self._pairs:
            self._writer.time_pair(local, utc)
        names = self._probe_names()
        self._run_names = {names[d]: i for i, d in enumerate(self.devices) if d in names}
        self.temp_reader()
        self._run_stop.clear()
        self._run_thread = threading.Thread(target=self._run_loop, daemon=True)
        self._run_thread.start()

    def _on_temps(self, readings: dict) -> None:
        """Called by the probe reader after every pass: during a run, each reading becomes one block."""
        if self.state != "running" or (self.start_utc_ns and time.time_ns() < self.start_utc_ns):
            return
        with self._run_lock:
            if self._writer is None:
                return
            for name, (stamp, value) in readings.items():
                if name in self._run_names:
                    bad = value is None
                    self._writer.samples(self._run_names[name], stamp,
                                         np.array([[float("nan") if bad else value]], dtype="float32"),
                                         flags=2 if bad else 0)

    def _run_loop(self) -> None:
        wait = (self.start_utc_ns - time.time_ns()) / 1e9 if self.start_utc_ns else 0
        if wait > 0 and self._run_stop.wait(wait):
            return
        while not self._run_stop.is_set():       # temperatures arrive through _on_temps
            t0 = time.monotonic()
            if self.gps_reader:
                for line in self.gps_reader(0.0):
                    with self._run_lock:
                        self._writer.event(self.local_us(), line.strip())
            with self._run_lock:
                self._run_file.flush()
            self._run_stop.wait(max(0.0, 1.0 - (time.monotonic() - t0)))

    def on_time_pair(self, local_us: int, utc_ns: int, sync_id: int) -> None:
        with self._run_lock:
            if self._writer is not None:
                self._writer.time_pair(local_us, utc_ns, sync_id)

    def stop_run(self) -> None:
        self._run_stop.set()
        if self._run_thread:
            self._run_thread.join(timeout=5)
        with self._run_lock:
            if self._writer is not None:
                self._writer.close(self.local_us(), last_part=True)
                os.fsync(self._run_file.fileno())
                self._run_file.close()
            self._writer = None
