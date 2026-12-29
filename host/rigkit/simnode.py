# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A simulated logger node: the notebook's practice mode and the unit tests run against it.

The sensor data it returns is synthetic and is labelled *simulated* everywhere.
"""

from __future__ import annotations

import io
import json
import time

import numpy as np

from . import clocks
from .node import Node
from .runfile import RunWriter

# kind -> (dtype, scale, unit) of simulated raw samples
_RAW = {
    "accelerometer": ("int16", 0.000122, "g"),
    "imu": ("int16", 1.0, "raw"),
    "microphone": ("int16", 1.0 / 32768, "FS"),
    "temperature": ("float32", 1.0, "degC"),
    "current": ("float32", 1.0, "A"),
}


class SimNode(Node):
    firmware = "simnode 0.2"
    board = "simulated"
    RUN_FILE_SECONDS = 3.0   # a simulated run file holds at most this much data per device

    def __init__(self, address: int, name: str, devices: dict | None = None, clock_ppm: float = 0.0,
                 clock_offset_s: float = 0.0, storage_free: int = 32_000_000_000, seed: int = 0):
        super().__init__(address, name, devices)
        self.clock_ppm = clock_ppm
        self.clock_offset_s = clock_offset_s
        self._storage_free = storage_free
        self._rng = np.random.default_rng(seed + address)
        self._run_started_us = 0
        self._live_last: dict[str, float] = {}
        # Practice faults (rigkit.faults): "silent", "card_full", "dropping" (blocks lost per status),
        # "sensors" {device: "dead" | "stuck" | "clipping" | "noisy"}.
        self.faults: dict = {}
        self.load_outputs(self.devices)
        self.load_pps(self.devices)
        self.devices = {d: v for d, v in self.devices.items() if v.get("kind") not in ("output", "timing")}
        self._pps_second = int(clocks.time_s())      # the last whole UTC second for which a pretend PPS edge was made

    def handle(self, frame):
        if self.faults.get("silent"):
            return None
        return super().handle(frame)

    def collect_pps(self) -> None:
        """A pretend GPS: one edge at every whole second of this computer's clock since the last call,
        stamped on this node's clock. The practice fault ``no_pps`` stops it."""
        if self.pps_pin is None:
            return
        now_utc, now_local = clocks.time_s(), self.local_us()
        latest = int(now_utc)
        if not self.faults.get("no_pps"):
            for second in range(self._pps_second + 1, latest + 1):
                self.pps_edge(int(now_local - (now_utc - second) * 1e6 * (1 + self.clock_ppm * 1e-6)))
        self._pps_second = latest

    def status(self) -> dict:
        if self.state == "running":
            self.dropped_samples += int(self.faults.get("dropping", 0))
            if self.faults.get("card_full"):
                self.state = "fault"
        return super().status()

    def local_us(self) -> int:
        elapsed = clocks.monotonic() - self._t0
        return int((elapsed * (1 + self.clock_ppm * 1e-6) + self.clock_offset_s) * 1e6)

    def storage_free(self) -> int:
        return 0 if self.faults.get("card_full") else self._storage_free

    def identity(self) -> dict:
        return {**super().identity(), "simulated": True}

    # ---- synthetic sensor data ---------------------------------------------------
    def acquire(self, device_id: str, seconds: float) -> tuple[dict, np.ndarray]:
        rate = float(self.devices[device_id]["rate_hz"])
        return self._synth(device_id, max(int(round(seconds * rate)), 1), self.local_us() / 1e6)

    def live_info(self, device_id: str) -> dict | None:
        dev = self.devices[device_id]
        if dev["kind"] not in _RAW or float(dev["rate_hz"]) < 5:
            return None
        dtype, scale, _unit = _RAW[dev["kind"]]
        return {"rate_hz": float(dev["rate_hz"]), "channels": dev["channels"], "dtype": dtype, "scale": scale}

    def live_source(self, device_id: str):
        rate, now = float(self.devices[device_id]["rate_hz"]), self.local_us() / 1e6
        last = self._live_last.get(device_id)
        if last is None or now - last > 2.0:
            last = max(now - 0.25, 0.0)
        n = int((now - last) * rate)
        self._live_last[device_id] = last + n / rate
        if n <= 0:
            return int(last * 1e6), np.zeros((0, len(self.devices[device_id]["channels"])))
        return int(last * 1e6), self._synth(device_id, n, last)[1]

    def _synth(self, device_id: str, n: int, t_start: float) -> tuple[dict, np.ndarray]:
        dev = self.devices[device_id]
        kind, rate, channels = dev["kind"], float(dev["rate_hz"]), dev["channels"]
        t = t_start + np.arange(n) / rate   # continuous from one call to the next
        noise = self._rng.standard_normal((n, len(channels)))
        dtype, scale, unit = _RAW.get(kind, ("float32", 1.0, ""))
        if kind == "accelerometer":      # 1 g on z, a 120 Hz line and broadband noise, in g
            x = 0.002 * noise
            x[:, -1] += 1.0
            x += 0.02 * np.sin(2 * np.pi * 120 * t)[:, None] * np.array([1.0, 0.5, 0.25])[: len(channels)]
        elif kind == "imu":              # accel in 0.122 mg/LSB, gyro in 17.5 mdps/LSB, slow 0.2 Hz roll
            roll = np.radians(5) * np.sin(2 * np.pi * 0.2 * t)
            acc = np.stack([np.zeros(n), np.sin(roll), np.cos(roll)], axis=1) / 0.000122
            gyr = np.stack([np.degrees(np.gradient(roll, t)) if n > 1 else np.zeros(n), np.zeros(n), np.zeros(n)],
                           axis=1) / 0.0175
            x = np.hstack([acc, gyr])[:, : len(channels)] + 3 * noise
        elif kind == "microphone":       # 240 Hz tone at -30 dBFS over a -65 dBFS floor
            x = 10 ** (-30 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 240 * t)[:, None] + 10 ** (-65 / 20) * noise
        elif kind == "temperature":
            x = 22.0 + 0.05 * noise
        elif kind == "current":
            x = 3.0 + 0.02 * noise
        else:
            x = noise
        fault = self.faults.get("sensors", {}).get(device_id)
        if fault == "dead":
            x = np.zeros_like(x)
        elif fault == "stuck":
            x = np.repeat(x[:1], n, axis=0)
        elif fault == "clipping":
            x = x + 40000 * scale * np.sin(2 * np.pi * 7 * t)[:, None]
        elif fault == "noisy":
            x = x + 200 * (np.abs(x).mean() + scale) * noise
        if dtype.startswith("int"):
            info = np.iinfo(dtype)
            raw = np.clip(np.round(x / scale), info.min, info.max).astype(dtype)
        else:
            raw = x.astype(dtype)
        header = {"device": device_id, "rate_hz": rate, "channels": channels, "dtype": dtype, "scale": scale,
                  "unit": unit, "t0_local_us": self.local_us(), "simulated": True}
        return header, raw

    # ---- runs: a short synthetic run file appears on STOP ------------------------
    def start_run(self) -> None:
        self._run_started_us = self.local_us()

    def stop_run(self) -> None:
        self._write_run_file(complete=True)

    def power_loss(self, off_s: float = 0.0) -> bool:
        """Practice: the node loses power and comes back. What it had recorded stays as a part file cut off
        without its end block; its clock starts again at zero and its time marks are gone; and, as the
        firmware does, it takes the run up again in a new part file. Returns True when it resumed."""
        import time

        if self.state == "running":
            self._write_run_file(complete=False)
        if off_s:
            time.sleep(off_s)
        self._t0 = clocks.monotonic()
        self._pairs, self._live, self._live_last = [], {}, {}
        self.pps_edges, self.pps_rejected, self._pps_recent, self._pps_second, self.run_pps = 0, 0, [], int(clocks.time_s()), []
        self.state, self.run_id, self.dropped_samples = "idle", None, 0
        return self.resume_run()

    def _write_run_file(self, complete: bool) -> None:
        now = self.local_us()
        seconds = min(max((now - self._run_started_us) / 1e6, 0.2), self.RUN_FILE_SECONDS)
        streams, data = [], []
        for d in self.devices:
            if self.devices[d]["kind"] not in _RAW:
                continue
            header, raw = self.acquire(d, seconds)
            streams.append({"device": d, "dtype": header["dtype"], "channels": header["channels"],
                            "rate_hz": header["rate_hz"], "scale": header["scale"], "unit": header["unit"]})
            data.append(raw)
        buf = io.BytesIO()
        w = RunWriter(buf, self.name, self.run_id, streams, self.config_sha, self.start_utc_ns,
                      extra={"simulated": True, "part": self.part, "resumed": self.resumes})
        for local, utc in self._pairs:
            w.time_pair(local, utc)
        events = list(self.run_events)
        for k, (dev_id, out) in enumerate(self.outputs.items()):     # the flashes the firmware makes by itself
            period_us, n = out["period_s"] * 1e6, 0
            t = self._run_started_us + period_us * (1 + (self.address + k) % 4) / 4 if period_us else None
            while t is not None and t <= now:
                n += 1
                events.append((int(t), json.dumps({"output": dev_id, "flash_ms": out["flash_ms"], "n": n}, separators=(",", ":"))))
                t += period_us + float(self._rng.integers(0, 100000))
        for local, text in sorted(events):
            w.event(local, text)
        self.collect_pps()
        for local, number, gap in self.run_pps:
            if local >= self._run_started_us:
                w.pps(local, number, gap)
        for i, (s, raw) in enumerate(zip(streams, data)):
            per_block = max(int(s["rate_hz"] * 0.1), 1)
            for k in range(0, len(raw), per_block):
                w.samples(i, self._run_started_us + int(k / s["rate_hz"] * 1e6), raw[k:k + per_block])
        if complete:
            w.close(now, dropped_samples=0)
        self.files[f"run_{self.run_id}_p{self.part:03d}.rkr"] = buf.getvalue()

    # ---- self-tests ---------------------------------------------------------------
    def selftest(self, args: dict):
        test = args["test"]
        if test == "i2c_scan":
            found = {}
            for d, dev in self.devices.items():
                if dev.get("bus_type") == "i2c":
                    found.setdefault(dev.get("port", "?"), []).append(dev.get("address"))
            return {"found": found, "simulated": True}
        if test == "i2c_free":
            ports = sorted({dev.get("port", "?") for dev in self.devices.values() if dev.get("bus_type") == "i2c"})
            result = {"held": True} if args.get("leave") else {"held": True, "wire_alone": False, "free_used": True, "after_free": True}
            return {"ports": {p: dict(result) for p in ports}, "simulated": True}
        if test == "spi_whoami":
            return {"simulated": True,
                    "found": {d: "0x7B" for d, dev in self.devices.items() if dev.get("bus_type") == "spi"}}
        if test == "onewire_scan":
            roms = [dev.get("rom_id") or f"28{i:012X}{0xA0 + i:02X}" for i, (d, dev) in enumerate(self.devices.items())
                    if dev.get("bus_type") == "onewire"]
            return {"roms": roms, "simulated": True}
        if test == "sd_speed":
            return {"write_mb_per_s": 20.0, "read_mb_per_s": 20.0, "slowest_write_ms": 50.0,
                    "size_mb": args.get("size_mb", 64), "simulated": True}
        if test == "bus_speed":
            return {"simulated": True,
                    "reads_per_s": {d: (460 if dev.get("bus_type") == "i2c" else dev["rate_hz"])
                                    for d, dev in self.devices.items()}, "errors": 0}
        return None
