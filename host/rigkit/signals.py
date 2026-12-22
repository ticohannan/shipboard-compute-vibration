# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Calibration and quick-look signal calculations. Plain numpy and scipy; no hardware access."""

from __future__ import annotations

import numpy as np

# ---------------------------------------------------------------------------
# Accelerometers and tilt
# ---------------------------------------------------------------------------

SIX_POSITIONS = ("+x", "-x", "+y", "-y", "+z", "-z")


def six_position_calibration(means: dict) -> dict:
    """Offset and sensitivity per axis from six static readings, gravity as the reference.

    ``means`` maps "+x", "-x", ... (the axis pointing up) to the mean (ax, ay, az) in g.
    offset = (up + down) / 2 and sensitivity = (up - down) / 2 for each axis.
    Corrected value = (raw - offset) / sensitivity.
    """
    missing = [p for p in SIX_POSITIONS if p not in means]
    if missing:
        raise ValueError(f"missing positions: {missing}")
    offset, sens = [], []
    for i, axis in enumerate("xyz"):
        up, down = means[f"+{axis}"][i], means[f"-{axis}"][i]
        offset.append((up + down) / 2)
        sens.append((up - down) / 2)
    # Cross-axis check: with x up, y and z should read their offsets.
    cross = max(abs(means[f"{s}{a}"][j] - offset[j]) for a in "xyz" for s in "+-" for j in range(3) if "xyz"[j] != a)
    return {"offset_g": [round(float(v), 6) for v in offset], "sensitivity": [round(float(v), 6) for v in sens],
            "worst_cross_axis_g": round(float(cross), 6)}


def apply_calibration(xyz, calibration: dict):
    cal_o = np.asarray(calibration.get("offset_g") or [0, 0, 0], dtype=float)
    cal_s = np.asarray(calibration.get("sensitivity") or [1, 1, 1], dtype=float)
    return (np.asarray(xyz, dtype=float) - cal_o) / cal_s


def tilt_deg(ax, ay, az):
    """Roll and pitch in degrees from a static accelerometer reading (z up when level)."""
    ax, ay, az = (np.asarray(v, dtype=float) for v in (ax, ay, az))
    roll = np.degrees(np.arctan2(ay, az))
    pitch = np.degrees(np.arctan2(-ax, np.hypot(ay, az)))
    return roll, pitch


def tilt_check(readings: dict) -> list[dict]:
    """Compare measured tilt with reference angles. ``readings`` maps (roll_ref, pitch_ref) -> (ax, ay, az)."""
    rows = []
    for (roll_ref, pitch_ref), (ax, ay, az) in readings.items():
        roll, pitch = tilt_deg(ax, ay, az)
        rows.append({"roll_ref": roll_ref, "pitch_ref": pitch_ref, "roll": float(roll), "pitch": float(pitch),
                     "roll_error": float(roll - roll_ref), "pitch_error": float(pitch - pitch_ref)})
    return rows


# ---------------------------------------------------------------------------
# Spectra
# ---------------------------------------------------------------------------

def psd(x, rate_hz: float, resolution_hz: float = 1.0):
    """Welch power spectral density of a 1-D signal, mean removed. Returns (frequency, PSD in unit²/Hz)."""
    from scipy.signal import welch

    x = np.asarray(x, dtype=float)
    nperseg = int(min(len(x), max(16, round(rate_hz / resolution_hz))))
    return welch(x - x.mean(), fs=rate_hz, nperseg=nperseg)


def band_rms(x, rate_hz: float, f_lo: float = 0.0, f_hi: float | None = None) -> float:
    """RMS inside a frequency band, from the PSD (for acceleration in g this is Grms)."""
    f, p = psd(x, rate_hz)
    f_hi = rate_hz / 2 if f_hi is None else f_hi
    band = (f >= f_lo) & (f <= f_hi)
    trapezoid = getattr(np, "trapezoid", None) or np.trapz  # numpy 2 renamed trapz
    return float(np.sqrt(trapezoid(p[band], f[band]))) if band.sum() > 1 else 0.0


def dominant_frequency(x, rate_hz: float, f_min: float = 1.0) -> float:
    f, p = psd(x, rate_hz)
    mask = f >= f_min
    return float(f[mask][np.argmax(p[mask])])


# ---------------------------------------------------------------------------
# Microphones
# ---------------------------------------------------------------------------

def dbfs(x) -> float:
    """RMS level against digital full scale (1.0), in dB."""
    rms = float(np.sqrt(np.mean(np.square(np.asarray(x, dtype=float)))))
    return 20 * np.log10(max(rms, 1e-12))


def microphone_levels(x, rate_hz: float, block_s: float = 0.125, sensitivity_dbfs_at_94: float = -29.0) -> dict:
    """Level summary of a microphone capture in full-scale units (-1..1).

    ``sensitivity_dbfs_at_94``: RMS reading at 94 dB SPL; -29 dB for the ICS-43434
    (docs/bringup/ics43434-teensy41.md).
    """
    x = np.asarray(x, dtype=float)
    n = max(int(block_s * rate_hz), 1)
    blocks = x[: len(x) // n * n].reshape(-1, n)
    levels = 20 * np.log10(np.maximum(np.sqrt(np.mean(blocks**2, axis=1)), 1e-12))
    peak = float(np.max(np.abs(x)))
    return {"rms_dbfs": dbfs(x), "peak_fs": peak, "peak_dbfs": 20 * np.log10(max(peak, 1e-12)),
            "clipped": bool(peak >= 0.999), "floor_dbfs": float(np.percentile(levels, 10)),
            "loud_dbfs": float(np.percentile(levels, 95)),
            "approx_spl_db": dbfs(x) - sensitivity_dbfs_at_94 + 94.0, "block_levels_dbfs": levels}


def microphone_settings(quiet: dict, loud: dict, headroom_db: float = 12.0, margin_db: float = 10.0) -> dict:
    """Suggest a digital gain and an event threshold from a quiet and a loud capture.

    The gain raises the loud capture's peak to ``headroom_db`` below full scale; it is
    0 dB when the peak is already at or above that level, and never negative. The
    threshold sits ``margin_db`` above the quiet capture's floor, after the gain.
    """
    gain = max(0.0, -headroom_db - loud["peak_dbfs"])
    threshold = quiet["floor_dbfs"] + gain + margin_db
    usable = loud["loud_dbfs"] + gain > threshold
    return {"digital_gain_db": round(float(gain), 1), "event_threshold_dbfs": round(float(threshold), 1),
            "threshold_separates_quiet_from_loud": bool(usable),
            "warning": "loud capture clipped: the level is beyond the microphone's range" if loud["clipped"] else ""}


# ---------------------------------------------------------------------------
# Voltage dividers and current transducers
# ---------------------------------------------------------------------------

def divider_ratio(components: list[dict]) -> float:
    """Pin voltage / source voltage of a two-resistor divider described in a device's components."""
    top = next(c["value_ohm"] for c in components if c.get("role") == "divider top")
    bottom = next(c["value_ohm"] for c in components if c.get("role") == "divider bottom")
    return bottom / (top + bottom)


def divider_report(components: list[dict], source_full_scale_v: float, pin_limit_v: float = 3.3) -> dict:
    ratio = divider_ratio(components)
    top = next(c["value_ohm"] for c in components if c.get("role") == "divider top")
    bottom = next(c["value_ohm"] for c in components if c.get("role") == "divider bottom")
    cap = next((c["value_f"] for c in components if c["type"] == "capacitor" and c.get("fitted", True)), None)
    r_parallel = top * bottom / (top + bottom)
    return {"ratio": ratio, "pin_v_at_full_scale": source_full_scale_v * ratio,
            "safe": source_full_scale_v * ratio < pin_limit_v,
            "source_v_that_reaches_pin_limit": pin_limit_v / ratio, "load_on_source_ohm": top + bottom,
            "low_pass_corner_hz": None if not cap else 1 / (2 * np.pi * r_parallel * cap)}


def nominal_current_gain(range_a: float, turns: float = 1, full_scale_v: float = 5.0) -> float:
    """Amps per volt of transducer output before calibration."""
    return range_a / turns / full_scale_v


def fit_current_calibration(sensor_v, reference_a) -> dict:
    """Least-squares line through (transducer output volts, reference meter amps) points.

    amps = gain_a_per_v * volts + offset_a. Needs at least two loads; three or more show linearity.
    """
    v = np.asarray(sensor_v, dtype=float)
    a = np.asarray(reference_a, dtype=float)
    if len(v) < 2 or len(v) != len(a):
        raise ValueError("need two or more matching points")
    gain, offset = np.polyfit(v, a, 1)
    residual = a - (gain * v + offset)
    return {"gain_a_per_v": round(float(gain), 6), "offset_a": round(float(offset), 6), "points": int(len(v)),
            "worst_error_a": round(float(np.max(np.abs(residual))), 6),
            "worst_error_pct_of_max": round(float(100 * np.max(np.abs(residual)) / max(np.max(np.abs(a)), 1e-12)), 4)}


# ---------------------------------------------------------------------------
# Slow motion and fast vibration; gravity in a tilting sensor
# ---------------------------------------------------------------------------

def band_split(x, rate_hz: float, split_hz: float, order: int = 4):
    """Split a signal into the part below ``split_hz`` (slow platform motion) and the part above it
    (structure and machinery vibration). Zero-phase Butterworth filters; the two parts add up to
    the input minus its mean. Returns (low, high)."""
    from scipy.signal import butter, sosfiltfilt

    x = np.asarray(x, dtype=float)
    centred = x - x.mean(axis=0)
    sos = butter(order, split_hz, btype="low", fs=rate_hz, output="sos")
    low = sosfiltfilt(sos, centred, axis=0)
    return low, centred - low


def significant_amplitude(x) -> float:
    """Twice the standard deviation: the usual 'significant' amplitude of a narrow-band motion record."""
    return float(2.0 * np.std(np.asarray(x, dtype=float)))


def gravity_in_sensor(roll_deg, pitch_deg):
    """What a level-mounted accelerometer (x forward, y left, z up) reads from gravity alone, in g,
    when tilted by roll (about x) and pitch (about y). Shape (n, 3)."""
    r, p = np.radians(np.asarray(roll_deg, dtype=float)), np.radians(np.asarray(pitch_deg, dtype=float))
    return np.stack([-np.sin(p), np.sin(r) * np.cos(p), np.cos(r) * np.cos(p)], axis=-1)


def remove_gravity(acc_g, roll_deg, pitch_deg):
    """Acceleration with the tilt-dependent gravity reading taken out, leaving motion only.

    ``acc_g`` is (n, 3) in g in level axes (x forward, y left, z up); roll and pitch come from an
    attitude estimate (an IMU's fused output, or a slow low-pass of the accelerometer itself)."""
    return np.asarray(acc_g, dtype=float) - gravity_in_sensor(roll_deg, pitch_deg)
