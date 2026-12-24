# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""DS18B20 probes through the Linux 1-Wire driver (Raspberry Pi, ``dtoverlay=w1-gpio``)."""

from __future__ import annotations

from pathlib import Path

W1_ROOT = Path("/sys/bus/w1/devices")


def parse_w1_slave(text: str) -> dict:
    """Parse the two-line ``w1_slave`` file: CRC verdict on line 1, ``t=`` millidegrees on line 2."""
    lines = text.strip().splitlines()
    crc_ok = len(lines) >= 1 and lines[0].strip().endswith("YES")
    temp = None
    if len(lines) >= 2 and "t=" in lines[1]:
        temp = int(lines[1].rsplit("t=", 1)[1]) / 1000.0
    note = ""
    if temp == 85.0:
        note = "85.000 is the power-on value: the probe lost power or did not convert"
    return {"crc_ok": crc_ok, "temp_c": temp if crc_ok else None, "note": note}


def scan(root: Path = W1_ROOT) -> list[str]:
    return sorted(p.name for p in root.glob("28-*"))


def read_all(root: Path = W1_ROOT) -> list[dict]:
    out = []
    for name in scan(root):
        try:
            result = parse_w1_slave((root / name / "w1_slave").read_text())
        except OSError as exc:
            result = {"crc_ok": False, "temp_c": None, "note": str(exc)}
        out.append({"device": name, **result})
    return out


# ---- reading without making the caller wait -------------------------------------------------------
# A DS18B20 needs up to 750 ms for a 12-bit conversion (93.75 ms at 9 bits; datasheet). Reading
# ``w1_slave`` starts a conversion and waits for it, probe after probe. The driver (Linux 5.8 and
# later) can instead start one conversion on every probe of a bus at once: write ``trigger`` to
# ``w1_bus_master*/therm_bulk_read``, then read each probe's ``temperature``, which then returns the
# stored result without converting again. ``TempReader`` does that in a background thread and keeps
# the newest values, so whoever asks gets an answer at once.

def bulk_files(root: Path = W1_ROOT) -> list[Path]:
    return sorted(Path(root).glob("w1_bus_master*/therm_bulk_read"))


def bulk_trigger(root: Path = W1_ROOT) -> bool:
    """Start a conversion on all probes of every bus. False when the driver has no bulk read."""
    done = False
    for path in bulk_files(root):
        try:
            path.write_text("trigger\n")
            done = True
        except OSError:
            pass
    return done


def bulk_pending(root: Path = W1_ROOT) -> bool:
    """True while at least one probe is still converting (the driver reports -1)."""
    for path in bulk_files(root):
        try:
            if path.read_text().strip() == "-1":
                return True
        except OSError:
            pass
    return False


def read_temperature(root: Path, name: str) -> float | None:
    """A probe's ``temperature`` entry in degrees C; None when empty, missing, or the power-on value 85."""
    try:
        text = (Path(root) / name / "temperature").read_text().strip()
        value = int(text) / 1000.0
    except (OSError, ValueError):
        return None
    return None if value == 85.0 else value


def read_slave(root: Path, name: str) -> float | None:
    """A probe through ``w1_slave`` (converts and waits); None on a CRC error or the power-on value."""
    try:
        result = parse_w1_slave((Path(root) / name / "w1_slave").read_text())
    except OSError:
        return None
    return result["temp_c"] if result["temp_c"] is not None and not result["note"] else None


class TempReader:
    """Reads all probes once per ``period_s`` in the background and keeps the newest values.

    ``names()`` returns the Linux names to read; ``stamp()`` returns the clock value stored with each
    reading. With the driver's bulk read every probe converts at the same moment and the pass takes
    one conversion time; all readings of a pass then carry the same stamp. Without it the probes are
    read one after another through ``w1_slave``, each with its own stamp, and a pass takes one
    conversion time per probe. ``on_pass(readings)`` gets ``{name: (stamp, value or None)}``.
    """

    def __init__(self, root, names, stamp, period_s: float = 1.0, on_pass=None, conversion_wait_s: float = 1.5):
        import threading

        self.root, self.names, self.stamp, self.period_s, self.on_pass = Path(root), names, stamp, period_s, on_pass
        self.conversion_wait_s = conversion_wait_s
        self.latest: dict[str, tuple[int, float | None]] = {}
        self.passes = 0
        self.method = ""
        self.pass_s = 0.0
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="rigkit-onewire", daemon=True)

    def start(self) -> "TempReader":
        if not self._thread.is_alive():
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=5)

    def read_pass(self) -> dict:
        import time

        names, readings = list(self.names()), {}
        if names and bulk_trigger(self.root):
            self.method = "bulk"
            t = self.stamp()
            deadline = time.monotonic() + self.conversion_wait_s
            while bulk_pending(self.root) and time.monotonic() < deadline and not self._stop.wait(0.02):
                pass
            for name in names:
                readings[name] = (t, read_temperature(self.root, name))
        else:
            self.method = "one by one"
            for name in names:
                t = self.stamp()
                readings[name] = (t, read_slave(self.root, name))
        return readings

    def _loop(self) -> None:
        import time

        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                readings = self.read_pass()
            except Exception:           # a failing probe or driver must not end the reader
                readings = {}
            self.pass_s = time.monotonic() - t0
            with self._cond:
                self.latest.update(readings)
                self.passes += 1
                self._cond.notify_all()
            if readings and self.on_pass:
                try:
                    self.on_pass(readings)
                except Exception:
                    pass
            self._stop.wait(max(0.0, self.period_s - (time.monotonic() - t0)))

    def wait_pass(self, after: int, timeout: float) -> int:
        """Wait until more than ``after`` passes are done; returns the pass count."""
        with self._cond:
            self._cond.wait_for(lambda: self.passes > after or self._stop.is_set(), timeout)
            return self.passes
