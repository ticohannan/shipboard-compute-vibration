# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A simulated logger node: the notebook's practice mode and the unit tests run against it.

The sensor data it returns is synthetic and is labelled *simulated* everywhere.
"""

from __future__ import annotations

import io

import numpy as np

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

    def local_us(self) -> int:
        import time

        elapsed = time.monotonic() - self._t0
        return int((elapsed * (1 + self.clock_ppm * 1e-6) + self.clock_offset_s) * 1e6)

    def storage_free(self) -> int:
        return self._storage_free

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
        raw = np.round(x / scale).astype(dtype) if dtype.startswith("int") else x.astype(dtype)
        header = {"device": device_id, "rate_hz": rate, "channels": channels, "dtype": dtype, "scale": scale,
                  "unit": unit, "t0_local_us": self.local_us(), "simulated": True}
        return header, raw

    # ---- runs: a short synthetic run file appears on STOP ------------------------
    def start_run(self) -> None:
        self._run_started_us = self.local_us()

    def stop_run(self) -> None:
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
                      extra={"simulated": True})
        for local, utc in self._pairs:
            w.time_pair(local, utc)
        for i, (s, raw) in enumerate(zip(streams, data)):
            per_block = max(int(s["rate_hz"] * 0.1), 1)
            for k in range(0, len(raw), per_block):
                w.samples(i, self._run_started_us + int(k / s["rate_hz"] * 1e6), raw[k:k + per_block])
        w.close(now, dropped_samples=0)
        self.files[f"run_{self.run_id}_p000.rkr"] = buf.getvalue()

    # ---- self-tests ---------------------------------------------------------------
    def selftest(self, args: dict):
        test = args["test"]
        if test == "i2c_scan":
            found = {}
            for d, dev in self.devices.items():
                if dev.get("bus_type") == "i2c":
                    found.setdefault(dev.get("port", "?"), []).append(dev.get("address"))
            return {"found": found, "simulated": True}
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
