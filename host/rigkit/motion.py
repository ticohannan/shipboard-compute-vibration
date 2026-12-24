# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The slow motion of the platform from an inertial sensor: roll, pitch, heave, and their periods.

    table = motion.motion_table(ds, "imu_0", window_s=60)       # per minute: roll, pitch, heave, periods
    acc_g, gyro_dps = motion.imu_units(ds.cfg, "imu_0", part.data)
    roll, pitch = motion.attitude(acc_g, gyro_dps, part.rate_hz)
    z = motion.heave(motion.vertical_acceleration(acc_g, roll, pitch), part.rate_hz)

Axes are x forward, y to port, z up (the repository's platform convention): read the sensor with
``axes="platform"`` once its mount is in the configuration, or the angles are about the sensor's own
axes. Roll and pitch come from blending the accelerometer's sense of "down" (right on average, wrong
during accelerations) with the integrated rotation rates (right over seconds, drifting over minutes).
Heading is not measured by this sensor set: GPS gives the course over ground (``Dataset.gps``),
which differs from the heading when the vessel drifts or crabs.
"""

from __future__ import annotations

import numpy as np

from .dataset import Dataset
from .signals import gravity_in_sensor, tilt_deg

G = 9.80665     # m/s² per g (standard gravity, by definition)


def imu_units(cfg: dict | None, device: str, raw) -> tuple[np.ndarray, np.ndarray | None]:
    """Raw six-channel IMU counts to g and degrees per second, from the device's range settings.

    Sensitivity scales with the range: 0.061 mg/LSB at ±2 g and 17.5 mdps/LSB at ±500 dps
    (documented: docs/bringup/lsm6dsv16x-teensy41.md and docs/hardware/lsm6dsv16x-micro.md).
    Data already in g (three channels) passes through with no rotation rates.
    """
    raw = np.asarray(raw, dtype=float)
    settings = ((cfg or {}).get("devices", {}).get(device, {}) or {}).get("settings", {})
    if raw.shape[1] < 6:
        return raw[:, :3], None
    acc = raw[:, :3] * float(settings.get("accel_full_scale_g", 4)) * 0.0000305
    gyro = raw[:, 3:6] * float(settings.get("gyro_full_scale_dps", 500)) * 0.000035
    return acc, gyro


def attitude(acc_g, gyro_dps, rate_hz: float, tau_s: float = 10.0) -> tuple[np.ndarray, np.ndarray]:
    """Roll and pitch in degrees (complementary filter with time constant ``tau_s``).

    Slower than ``tau_s`` the accelerometer decides, faster the rotation rates. Roll and pitch rates are
    taken as the rates about x and y, which holds for the moderate angles of a vessel that is not
    capsizing. Without rotation rates the result is the accelerometer's tilt, low-passed.
    """
    from scipy.signal import lfilter, lfilter_zi

    acc = np.asarray(acc_g, dtype=float)
    roll_a, pitch_a = tilt_deg(acc[:, 0], acc[:, 1], acc[:, 2])
    dt = 1.0 / rate_hz
    alpha = tau_s / (tau_s + dt)
    out = []
    for k, from_acc in enumerate((roll_a, pitch_a)):
        zi = lfilter_zi([1 - alpha], [1, -alpha]) * from_acc[0]
        angle = lfilter([1 - alpha], [1, -alpha], from_acc, zi=zi)[0]
        if gyro_dps is not None:
            angle = angle + lfilter([alpha], [1, -alpha], np.asarray(gyro_dps, dtype=float)[:, k] * dt)
        out.append(angle)
    return out[0], out[1]


def vertical_acceleration(acc_g, roll_deg, pitch_deg) -> np.ndarray:
    """Acceleration along the true vertical, in g, with gravity taken out (positive up)."""
    return (np.asarray(acc_g, dtype=float) * gravity_in_sensor(roll_deg, pitch_deg)).sum(axis=1) - 1.0


def heave(acc_up_g, rate_hz: float, f_lo: float = 0.05, f_hi: float = 2.0) -> np.ndarray:
    """Vertical displacement in metres from vertical acceleration, between ``f_lo`` and ``f_hi``.

    Double integration in the frequency domain. Motion slower than ``f_lo`` cannot be recovered from an
    accelerometer (its signal sinks into drift), so swell with a period longer than 1 / f_lo is missing
    from the result; the ends of the record (about one period of f_lo each) are unreliable.
    """
    from scipy.signal.windows import tukey

    a = np.asarray(acc_up_g, dtype=float) * G
    n = len(a)
    edge = min(2.0 / f_lo * rate_hz / n, 0.5) if n else 0.0
    spec = np.fft.rfft((a - a.mean()) * tukey(n, edge))
    f = np.fft.rfftfreq(n, 1.0 / rate_hz)
    keep = (f >= f_lo) & (f <= f_hi)
    out = np.zeros_like(spec)
    out[keep] = -spec[keep] / (2 * np.pi * f[keep]) ** 2
    return np.fft.irfft(out, n)


def dominant_period(x, rate_hz: float, t_min: float = 1.0, t_max: float = 30.0) -> float:
    """Period in seconds of the strongest spectral line between ``t_min`` and ``t_max`` (NaN when the
    record is too short to hold two such periods)."""
    x = np.asarray(x, dtype=float)
    if len(x) < 2 * t_min * rate_hz:
        return float("nan")
    n = 8 * len(x)                               # zero-padded: the peak is found between the record's own lines
    spec = np.abs(np.fft.rfft((x - x.mean()) * np.hanning(len(x)), n))
    f = np.fft.rfftfreq(n, 1.0 / rate_hz)
    pick = (f >= 1.0 / t_max) & (f <= 1.0 / t_min)
    return float(1.0 / f[pick][np.argmax(spec[pick])]) if pick.any() and spec[pick].max() > 0 else float("nan")


def motion_table(ds: Dataset, device: str, window_s: float = 60.0, start=None, end=None, axes: str = "sensor",
                 tau_s: float = 10.0, heave_band=(0.05, 2.0), work_rate_hz: float = 20.0, pad_s: float = 30.0):
    """Roll, pitch and heave of the place where the sensor sits, per window.

    Columns: ``roll_rms_deg``, ``roll_max_deg`` (largest excursion from the window's mean), ``roll_mean_deg``
    (list or trim), the same for pitch, ``roll_period_s``, ``pitch_period_s``, ``heave_significant_m``
    (four standard deviations: crest to trough of the "significant" motion), ``heave_period_s`` and
    ``acc_up_rms_g``. Each window is worked out with ``pad_s`` of record on either side, so the filters
    have settled inside it; at the two ends of the record that padding is missing. An inertial sensor
    away from the centre of rotation also feels the rotation as heave: the result is the motion at the
    sensor, not of the vessel's centre.
    """
    import pandas as pd
    from scipy.signal import resample_poly

    from .dataset import as_utc_seconds

    s = ds.streams[device]
    t = max(as_utc_seconds(start, ds.t0), float(s.utc[0]))
    stop = min(as_utc_seconds(end, ds.t0) if end is not None else ds._end(s), ds._end(s))
    rows = []
    while t < stop - 1e-6:
        part = ds.read(device, start=t - pad_s, end=min(t + window_s, stop) + pad_s, axes=axes)
        if len(part) > 4 * part.rate_hz:
            step = max(int(round(part.rate_hz / work_rate_hz)), 1)
            data = resample_poly(part.data, 1, step, axis=0) if step > 1 else part.data
            rate = part.rate_hz / step
            times = part.t[0] + np.arange(len(data)) / rate
            acc, gyro = imu_units(ds.cfg, device, data)
            roll, pitch = attitude(acc, gyro, rate, tau_s)
            up = vertical_acceleration(acc, roll, pitch)
            z = heave(up, rate, *heave_band)
            inside = (times >= t) & (times < t + window_s)
            if inside.sum() > 2 * rate:
                r, p, zz = roll[inside], pitch[inside], z[inside]
                rows.append({"t_s": t - ds.t0, "utc": pd.to_datetime(t, unit="s", utc=True), "seconds": inside.sum() / rate,
                             "roll_mean_deg": float(r.mean()), "roll_rms_deg": float(r.std()),
                             "roll_max_deg": float(np.abs(r - r.mean()).max()),
                             "pitch_mean_deg": float(p.mean()), "pitch_rms_deg": float(p.std()),
                             "pitch_max_deg": float(np.abs(p - p.mean()).max()),
                             "roll_period_s": dominant_period(r, rate), "pitch_period_s": dominant_period(p, rate),
                             "heave_significant_m": float(4 * zz.std()), "heave_period_s": dominant_period(zz, rate),
                             "acc_up_rms_g": float(up[inside].std()), "gaps": part.gaps})
        t += window_s
    table = pd.DataFrame(rows)
    table.attrs.update({"device": device, "axes": axes, "window_s": window_s, "heave_band_hz": tuple(heave_band)})
    return table


def course_table(track, min_speed_kn: float = 0.5):
    """Course and speed worked out from successive GPS positions, beside the receiver's own values.

    Adds ``course_from_fixes_deg`` and ``speed_from_fixes_kn`` (great-circle between neighbouring fixes).
    Below ``min_speed_kn`` a course means nothing (position noise decides it) and is left empty.
    ``track`` is ``Dataset.gps()``.
    """
    out = track.copy()
    if len(out) < 2:
        out["course_from_fixes_deg"], out["speed_from_fixes_kn"] = np.nan, np.nan
        return out
    lat, lon = np.radians(out["lat_deg"].to_numpy(dtype=float)), np.radians(out["lon_deg"].to_numpy(dtype=float))
    t = out["t_s"].to_numpy(dtype=float)
    dlat, dlon = np.diff(lat), np.diff(lon)
    a = np.sin(dlat / 2) ** 2 + np.cos(lat[:-1]) * np.cos(lat[1:]) * np.sin(dlon / 2) ** 2
    dist_m = 2 * 6371008.8 * np.arcsin(np.sqrt(a))                       # mean Earth radius (IUGG)
    bearing = np.degrees(np.arctan2(np.sin(dlon) * np.cos(lat[1:]),
                                    np.cos(lat[:-1]) * np.sin(lat[1:]) - np.sin(lat[:-1]) * np.cos(lat[1:]) * np.cos(dlon))) % 360
    with np.errstate(divide="ignore", invalid="ignore"):
        speed = dist_m / np.diff(t) / 0.514444                            # m/s per knot (1852 m per hour)
    bearing = np.where(speed >= min_speed_kn, bearing, np.nan)
    out["course_from_fixes_deg"] = np.concatenate([[np.nan], bearing])
    out["speed_from_fixes_kn"] = np.concatenate([[np.nan], speed])
    return out
