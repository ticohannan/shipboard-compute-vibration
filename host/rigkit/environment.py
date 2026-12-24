# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The vibration environment as numbers a test laboratory can use: spectral density with its spread,
an enveloping test profile with breakpoints, overall g RMS, and the shock response spectrum.

    stats = environment.psd_statistics(ds, "acc_0", window_s=10, resolution_hz=1)
    env = environment.envelope(stats["frequency_hz"], stats["max"][:, 2], f_lo=5, f_hi=2000, points=8)
    env.attrs["grms"]                                    # of the straight-line profile
    f, s = environment.srs(x, rate_hz, q=10)             # of one recorded transient

These describe what was recorded where the sensor sat. Turning them into a qualification test needs
decisions that are not in the data: margins, test duration, which axes, and the standard the test is
run to.
"""

from __future__ import annotations

import numpy as np

from .dataset import Dataset


def psd_statistics(ds: Dataset, device: str, window_s: float = 10.0, resolution_hz: float = 1.0, start=None, end=None,
                   axes: str = "sensor", channels: int = 3, percentiles=(50, 95), max_windows: int = 400) -> dict:
    """Power spectral density of each window, and across the windows its mean, maximum and percentiles.

    Arrays are shaped (frequencies, channels), in unit²/Hz. With more than ``max_windows`` windows in the
    stretch, that many are taken, spread evenly. The maximum over windows ("max hold") is the usual
    basis for an enveloping test profile; the mean describes the energy over the whole stretch.
    """
    from scipy import signal

    from .dataset import as_utc_seconds

    s = ds.streams[device]
    t_first = max(as_utc_seconds(start, ds.t0), float(s.utc[0]))
    t_last = min(as_utc_seconds(end, ds.t0) if end is not None else ds._end(s), ds._end(s))
    count = int((t_last - t_first + 0.5 / float(s.info["rate_hz"])) // window_s)   # a window may lack half a sample
    if count < 1:
        raise ValueError("the stretch is shorter than one window")
    picks = np.arange(count) if count <= max_windows else np.unique(np.linspace(0, count - 1, max_windows).round().astype(int))
    stack, freq, names, rate = [], None, None, float(s.info["rate_hz"])
    for k in picks:
        part = ds.read(device, start=t_first + k * window_s, seconds=window_s, axes=axes)
        if len(part) < 0.9 * window_s * rate or part.gaps:
            continue                                  # a window with a hole in it would blur the estimate
        nper = int(min(max(part.rate_hz / resolution_hz, 16), len(part)))
        freq, p = signal.welch(part.data[:, :channels], part.rate_hz, nperseg=nper, detrend="constant", axis=0)
        if stack and p.shape != stack[0].shape:
            continue
        stack.append(p)
        names = part.channels[:channels]
    if not stack:
        raise ValueError("no window without gaps in that stretch")
    stack = np.array(stack)
    out = {"frequency_hz": freq, "channels": names, "unit": s.info.get("unit", ""), "windows": len(stack),
           "window_s": window_s, "resolution_hz": float(freq[1] - freq[0]), "mean": stack.mean(axis=0), "max": stack.max(axis=0)}
    for q in percentiles:
        out[f"p{q:g}"] = np.percentile(stack, q, axis=0)
    return out


def grms(freq, psd, f_lo: float | None = None, f_hi: float | None = None) -> float:
    """Root of the area under a spectral density between two frequencies (overall RMS in that band)."""
    freq, psd = np.asarray(freq, dtype=float), np.asarray(psd, dtype=float)
    pick = (freq >= (f_lo or 0.0)) & (freq <= (f_hi or freq[-1]))
    area = getattr(np, "trapezoid", None) or np.trapz          # numpy 2 renamed it
    return float(np.sqrt(area(psd[pick], freq[pick])))


def profile_grms(freq, psd) -> float:
    """Overall RMS of a profile given by breakpoints joined with straight lines on log-log axes."""
    freq, psd = np.asarray(freq, dtype=float), np.asarray(psd, dtype=float)
    area = 0.0
    for f1, f2, p1, p2 in zip(freq[:-1], freq[1:], psd[:-1], psd[1:]):
        n = np.log(p2 / p1) / np.log(f2 / f1)
        area += p1 * f1 * np.log(f2 / f1) if abs(n + 1) < 1e-9 else p1 * f1 / (n + 1) * ((f2 / f1) ** (n + 1) - 1)
    return float(np.sqrt(area))


def band_average(freq, psd, fraction: int = 6, f_lo: float | None = None, f_hi: float | None = None):
    """A spectral density averaged over bands of 1/``fraction`` octave (energy kept: each band's mean density).
    Returns (band centre frequencies, densities). Bands narrower than the spectrum's own lines keep the
    nearest line's value."""
    freq, psd = np.asarray(freq, dtype=float), np.asarray(psd, dtype=float)
    f_lo, f_hi = max(f_lo or freq[1], freq[1]), min(f_hi or freq[-1], freq[-1])
    count = max(int(np.ceil(np.log2(f_hi / f_lo) * fraction)), 1)
    edges = f_lo * 2 ** (np.arange(count + 1) / fraction)
    centres, levels = np.sqrt(edges[:-1] * edges[1:]), np.zeros(count)
    for k in range(count):
        pick = (freq >= edges[k]) & (freq < edges[k + 1])
        levels[k] = psd[pick].mean() if pick.any() else np.interp(centres[k], freq, psd)
    return centres, levels


def tones(freq, psd, above_db: float = 10.0, f_lo: float | None = None, f_hi: float | None = None) -> list[dict]:
    """Narrow lines standing at least ``above_db`` over the density beside them (machinery
    orders). A straight-line random profile cannot describe these; a test usually adds them as sine tones.
    Each with its frequency and RMS amplitude (root of the line's area over its three nearest lines)."""
    freq, psd = np.asarray(freq, dtype=float), np.asarray(psd, dtype=float)
    df, out = freq[1] - freq[0], []
    for k in range(5, len(freq) - 1):
        if not (f_lo or 0) <= freq[k] <= (f_hi or freq[-1]) or psd[k] < psd[k - 1] or psd[k] < psd[k + 1]:
            continue
        beside = float(np.median(np.concatenate([psd[max(k - 12, 1):k - 2], psd[k + 3:k + 13]])))    # the floor beside the line
        if beside > 0 and psd[k] > beside * 10 ** (above_db / 10):
            out.append({"frequency_hz": float(freq[k]), "rms": float(np.sqrt(psd[k - 1:k + 2].sum() * df)),
                        "above_db": float(10 * np.log10(psd[k] / beside)), "floor": beside})
    return out


def envelope(freq, psd, f_lo: float, f_hi: float, points: int = 8, margin_db: float = 3.0, fraction: int | None = 6,
             remove_tones: bool = False):
    """A test profile that lies above a measured spectral density everywhere between ``f_lo`` and ``f_hi``:
    ``points`` breakpoints, evenly spaced in log frequency, joined by straight lines on log-log axes.

    The data is first averaged over 1/``fraction``-octave bands (``fraction=None``: enveloped line by line),
    so that a narrow machinery line raises the profile by the energy it holds and not to its own height.
    ``attrs["tones"]`` lists such lines; with ``remove_tones`` they are taken out before the profile is
    drawn (the profile then covers the random part only, and the tones are for the test to add as
    sines). ``margin_db`` lifts the profile above the data
    (3 dB doubles the density; assumed default, set by the test's own rules). Returns a table of
    breakpoints (frequency, density, slope to the next in dB per octave); ``attrs["grms"]`` is the
    profile's overall RMS and ``attrs["grms_data"]`` that of the data in the band.
    """
    import pandas as pd

    freq, psd = np.asarray(freq, dtype=float), np.asarray(psd, dtype=float)
    data_grms = grms(freq, psd, f_lo, f_hi)
    lines = tones(freq, psd, f_lo=f_lo, f_hi=f_hi)
    if remove_tones and lines:
        psd = psd.copy()
        for line in lines:
            k = int(np.argmin(np.abs(freq - line["frequency_hz"])))
            psd[max(k - 2, 0):k + 3] = line["floor"]
    if fraction:
        freq, psd = band_average(freq, psd, fraction, f_lo, f_hi)
        f_lo, f_hi = freq[0], freq[-1]
    pick = (freq >= f_lo) & (freq <= f_hi) & (freq > 0) & (psd > 0)
    f, p = freq[pick], psd[pick] * 10 ** (margin_db / 10)
    if len(f) < points:
        raise ValueError("fewer spectral lines in the band than breakpoints asked for")
    fb = np.geomspace(f[0], f[-1], points)
    mids = np.concatenate([[f[0]], np.sqrt(fb[:-1] * fb[1:]), [f[-1]]])
    level = np.array([p[(f >= mids[k]) & (f <= mids[k + 1])].max() if ((f >= mids[k]) & (f <= mids[k + 1])).any()
                      else np.interp(fb[k], f, p) for k in range(points)])
    for _ in range(200):                     # lift breakpoints until no spectral line pokes through
        line = np.exp(np.interp(np.log(f), np.log(fb), np.log(level)))
        short = p / line
        worst = int(np.argmax(short))
        if short[worst] <= 1.0 + 1e-9:
            break
        k = int(np.clip(np.searchsorted(fb, f[worst]) - 1, 0, points - 2))
        nearer = k if abs(np.log(f[worst] / fb[k])) <= abs(np.log(fb[k + 1] / f[worst])) else k + 1
        level[nearer] *= short[worst] * 1.001
    slope = np.concatenate([10 * np.log10(level[1:] / level[:-1]) / np.log2(fb[1:] / fb[:-1]), [np.nan]])
    out = pd.DataFrame({"frequency_hz": fb, "psd": level, "slope_db_per_octave": slope})
    out.attrs.update({"grms": profile_grms(fb, level), "grms_data": data_grms, "margin_db": margin_db,
                      "band_fraction": fraction, "tones": lines, "tones_removed": bool(remove_tones and lines)})
    return out


def time_compression(psd, field_s: float, test_s: float, m: float = 7.5):
    """Spectral density for a test of ``test_s`` meant to do the fatigue damage of ``field_s`` in service:
    density scaled by (field_s / test_s) ** (2 / m). ``m`` is the material's fatigue exponent; 7.5 is a
    value commonly used for random vibration (assumed here: take it, and the largest ratio allowed, from
    the standard the test is run to)."""
    return np.asarray(psd, dtype=float) * (field_s / test_s) ** (2.0 / m)


def srs(x, rate_hz: float, freqs=None, q: float = 10.0):
    """Shock response spectrum (maximax absolute acceleration) of a transient.

    The largest response of a single-degree-of-freedom system of natural frequency f and quality factor
    ``q`` (10 = 5 % damping, the customary choice) shaken at its base by ``x``. Computed with the
    ramp-invariant digital filter (Smallwood, 1981). Natural frequencies above a tenth of the sample
    rate are left out, since the filter's error grows there. Returns (frequencies, response in x's unit).
    """
    from scipy.signal import lfilter

    x = np.asarray(x, dtype=float)
    x = np.concatenate([x - x[: max(len(x) // 50, 1)].mean(), np.zeros(int(rate_hz / max(np.min(freqs) if freqs is not None else 5.0, 1e-3)))])
    if freqs is None:
        freqs = 5.0 * 2 ** (np.arange(0, np.log2(rate_hz / 10 / 5.0) * 6 + 1) / 6)       # sixth-octave steps from 5 Hz
    freqs = np.asarray(freqs, dtype=float)
    freqs = freqs[freqs <= rate_hz / 10]
    zeta, dt, out = 1.0 / (2.0 * q), 1.0 / rate_hz, np.zeros(len(freqs))
    for k, fn in enumerate(freqs):
        wn = 2 * np.pi * fn
        wd = wn * np.sqrt(1 - zeta**2)
        e, kk = np.exp(-zeta * wn * dt), wd * dt
        c, sp = e * np.cos(kk), e * np.sin(kk) / kk
        y = lfilter([1 - sp, 2 * (sp - c), e * e - sp], [1.0, -2 * c, e * e], x)
        out[k] = np.abs(y).max()
    return freqs, out
