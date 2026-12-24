# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Spectra for looking at vibration and sound: averaged FFT, spectrogram (STFT), notches, peaks.

Everything takes samples shaped (n,) or (n, channels) and a sample rate, and knows nothing about
where the samples came from: a recorded stretch (``rigkit.dataset``), a capture, or the live signal.
The notebook's controls for these are in ``rigkit.explore``.
"""

from __future__ import annotations

import re

import numpy as np

SCALES = ("amplitude", "psd", "db")


def parse_notches(text) -> list[tuple[float, float]]:
    """Frequency bands to take out, from text: ``"1750-1850, 60±2, 120+-3"`` -> [(1750, 1850), (58, 62), (117, 123)].
    A list of pairs is passed through. A lone number means that frequency ±1 %."""
    if not text:
        return []
    if not isinstance(text, str):
        return [(float(a), float(b)) for a, b in text]
    out = []
    for item in re.split(r"[,;]", text):
        item = item.strip().lower().replace("hz", "").replace(" ", "")
        if not item:
            continue
        m = re.fullmatch(r"([\d.]+)(?:±|\+-|\+/-)([\d.]+)", item)
        if m:
            centre, half = float(m.group(1)), float(m.group(2))
            out.append((centre - half, centre + half))
            continue
        m = re.fullmatch(r"([\d.]+)(?:-|to|\.\.)([\d.]+)", item)
        if m:
            lo, hi = sorted((float(m.group(1)), float(m.group(2))))
            out.append((lo, hi))
            continue
        m = re.fullmatch(r"[\d.]+", item)
        if m:
            centre = float(item)
            out.append((centre * 0.99, centre * 1.01))
            continue
        raise ValueError(f"cannot read the notch '{item}': write 1750-1850, 60±2 or 1800")
    return [(lo, hi) for lo, hi in out if hi > lo > 0]


def apply_notches(x, rate_hz: float, notches, order: int = 4):
    """The samples with each band taken out (zero-phase Butterworth band-stop). Bands at or above half the
    sample rate are ignored. The mean is kept."""
    from scipy.signal import butter, sosfiltfilt

    x = np.asarray(x, dtype=float)
    for lo, hi in parse_notches(notches):
        hi = min(hi, 0.499 * rate_hz)
        if lo >= hi or len(x) < 30 * order:
            continue
        sos = butter(order, [lo, hi], btype="bandstop", fs=rate_hz, output="sos")
        x = sosfiltfilt(sos, x, axis=0)
    return x


def notch_mask(freq, notches) -> np.ndarray:
    """True for every frequency inside a notch."""
    freq = np.asarray(freq, dtype=float)
    mask = np.zeros(len(freq), dtype=bool)
    for lo, hi in parse_notches(notches):
        mask |= (freq >= lo) & (freq <= hi)
    return mask


def _segment(n: int, rate_hz: float, resolution_hz: float) -> int:
    return int(min(n, max(16, round(rate_hz / max(resolution_hz, 1e-9)))))


def to_scale(power, scale: str, reference: float = 1.0):
    """Mean-square values (unit² or unit²/Hz) as ``amplitude`` (RMS, or RMS per root hertz), ``psd`` or ``db``."""
    power = np.asarray(power, dtype=float)
    if scale == "psd":
        return power
    if scale == "db":
        return 10 * np.log10(np.maximum(power, 1e-30) / reference**2)
    return np.sqrt(power)


def spectrum(x, rate_hz: float, resolution_hz: float = 1.0, average: str = "mean", scale: str = "amplitude",
             overlap: float = 0.5, window: str = "hann", density: bool = False):
    """Averaged spectrum (Welch): the record is cut into overlapping segments of ``rate_hz / resolution_hz``
    samples, each windowed and transformed, and the segments' powers combined.

    ``average``: ``"mean"`` (steady content stands out of the noise), ``"median"`` (ignores short bursts),
    ``"max"`` (keeps the largest value any segment saw: short events stay visible) or ``"none"`` (one
    transform of the whole record at its full resolution).
    ``scale``: ``"amplitude"`` gives the RMS of a sine at that frequency in the signal's unit; with
    ``density=True`` the values are per hertz (``"psd"`` in unit²/Hz, or its root). ``"db"`` is 10 log10 of
    the power. Returns (frequencies, values shaped (bins, channels)).
    """
    f, p = power_spectrum(x, rate_hz, resolution_hz, average, overlap, window, density or scale == "psd")
    return f, to_scale(p, scale)


def power_spectrum(x, rate_hz: float, resolution_hz: float = 1.0, average: str = "mean", overlap: float = 0.5,
                   window: str = "hann", density: bool = False):
    """The mean-square spectrum behind ``spectrum``: unit² per line, or unit²/Hz with ``density``."""
    from scipy.signal import spectrogram, welch

    x = np.asarray(x, dtype=float)
    x = x[:, None] if x.ndim == 1 else x
    if len(x) < 16:
        return np.zeros(0), np.zeros((0, x.shape[1]))
    scaling = "density" if density else "spectrum"
    x = x - x.mean(axis=0)
    if average == "none":
        f, p = welch(x, fs=rate_hz, window=window, nperseg=len(x), noverlap=0, scaling=scaling, axis=0, detrend=False)
    elif average == "max":
        nper = _segment(len(x), rate_hz, resolution_hz)
        f, _t, s = spectrogram(x, fs=rate_hz, window=window, nperseg=nper, noverlap=int(nper * overlap), scaling=scaling,
                               axis=0, detrend=False, mode="psd")
        p = s.max(axis=-1)
    else:
        nper = _segment(len(x), rate_hz, resolution_hz)
        f, p = welch(x, fs=rate_hz, window=window, nperseg=nper, noverlap=int(nper * overlap), scaling=scaling, axis=0,
                     detrend=False, average="median" if average == "median" else "mean")
    return f, p


def stft(x, rate_hz: float, resolution_hz: float = 2.0, overlap: float = 0.75, scale: str = "db", f_max: float | None = None,
         max_columns: int = 1200, max_rows: int = 800, window: str = "hann"):
    """Spectrogram of one channel: how the spectrum changes with time.

    Returns (frequencies, times from the first sample, values shaped (frequencies, times)). To stay
    drawable, neighbouring columns and rows are merged by their largest value down to ``max_columns``
    and ``max_rows``, so a short line or a narrow peak is not lost.
    """
    from scipy.signal import spectrogram

    x = np.asarray(x, dtype=float).reshape(-1)
    nper = _segment(len(x), rate_hz, resolution_hz)
    if len(x) < 32 or nper < 16:
        return np.zeros(0), np.zeros(0), np.zeros((0, 0))
    f, t, s = spectrogram(x - x.mean(), fs=rate_hz, window=window, nperseg=nper, noverlap=int(nper * overlap),
                          scaling="spectrum", detrend=False, mode="psd")
    if f_max:
        keep = f <= f_max
        f, s = f[keep], s[keep]
    def pool(a, axis, limit):
        n = a.shape[axis]
        k = int(np.ceil(n / limit))
        if k <= 1:
            return a, 1
        pad = (-n) % k
        if pad:
            a = np.concatenate([a, np.take(a, [-1] * pad, axis=axis)], axis=axis)
        shape = list(a.shape)
        shape[axis:axis + 1] = [a.shape[axis] // k, k]
        return a.reshape(shape).max(axis=axis + 1), k
    s, kt = pool(s, 1, max_columns)
    s, kf = pool(s, 0, max_rows)
    t = t[::kt][:s.shape[1]]
    f = f[::kf][:s.shape[0]]
    return f, t, to_scale(s, scale)


def peaks(freq, values, count: int = 8, min_separation_hz: float | None = None, f_min: float = 0.0, notches=None):
    """The ``count`` largest peaks of one spectrum, largest first, as (frequency, value) rows; notched
    bands are left out."""
    from scipy.signal import find_peaks

    freq, values = np.asarray(freq, dtype=float), np.asarray(values, dtype=float).copy()
    if len(freq) < 3:
        return np.zeros((0, 2))
    values[(freq < f_min) | notch_mask(freq, notches)] = values.min()
    df = freq[1] - freq[0]
    distance = max(int((min_separation_hz or 3 * df) / df), 1)
    idx, _ = find_peaks(values, distance=distance)
    idx = idx[np.argsort(values[idx])[::-1][:count]]
    return np.column_stack([freq[idx], values[idx]])


class RollingSpectrum:
    """A running average of successive spectra: for live data, and for short snapshots with gaps between
    them. Each ``add`` takes samples of one stretch, and the result is the average power of the last
    ``count`` stretches (``count=1``: no averaging), on the first stretch's frequency grid."""

    def __init__(self, count: int = 8, resolution_hz: float | None = None):
        self.count, self.resolution_hz = max(int(count), 1), resolution_hz
        self.freq = None
        self._power: list[np.ndarray] = []
        self.rate_hz = None

    def reset(self) -> None:
        self.freq, self._power, self.rate_hz = None, [], None

    def add(self, x, rate_hz: float) -> None:
        x = np.asarray(x, dtype=float)
        x = x[:, None] if x.ndim == 1 else x
        if len(x) < 16:
            return
        resolution = self.resolution_hz or rate_hz / len(x)
        f, p = power_spectrum(x, rate_hz, resolution_hz=resolution)
        if (self.freq is None or len(f) != len(self.freq) or rate_hz != self.rate_hz
                or (self._power and p.shape[1] != self._power[0].shape[1])):
            self.freq, self._power, self.rate_hz = f, [], rate_hz
        self._power = (self._power + [p])[-self.count:]

    def result(self, scale: str = "amplitude"):
        """(frequencies, values shaped (bins, channels)), or (None, None) before the first stretch."""
        if not self._power:
            return None, None
        return self.freq, to_scale(np.mean(self._power, axis=0), scale)
