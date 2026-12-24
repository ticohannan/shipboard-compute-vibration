# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A sensor on a swinging arm: what it should read, what it did read, and what the camera saw.

Without a shaker, an arm on a servo that swings to and fro at a known rate gives every motion sensor a
signal whose size follows from geometry alone: with the sensor at radius r and the angle
theta(t) = centre + A sin(2 pi f t),

    rotation rate about the shaft      theta'                       (gyroscope)
    along the arm's direction of swing r theta'' (+ g sin theta in a vertical plane)
    along the arm, outward             -r theta'^2 (- g cos theta in a vertical plane)

    table = swingarm.check_imu(ds, "imu_0", radius_m=0.10, frequency_hz=1.0, plane="vertical",
                               radial="x", tangential="y", axial="z")
    seen = swingarm.tag_swing(ds.tags(), frequency_hz=1.0)                # the same swing, from a tag on the arm
    swingarm.camera_offset_ms(ds, "imu_0", 1.0, radius_m=0.10)           # camera against logger, from the two phases

What this can and cannot show. A hobby servo does not follow its command exactly (it lags, overshoots
and has backlash), so the commanded amplitude is not the reference: the gyroscope is. Its measured rate
gives the real swing, and the accelerometer's readings are then checked against r and that swing, which
tests the accelerometer's scale against the gyroscope's and the measured radius. An accelerometer
without a gyroscope is checked against the swing the camera saw. All of this is at a few hertz and a
fraction of a g to a few g: a check of scale, sign, axes and timing, not a calibration at the
frequencies of machinery vibration.

In a vertical plane the swing term and the gravity term along the direction of swing oppose each other
and cancel at the arm's own pendulum frequency, sqrt(g / r) / (2 pi) (1.58 Hz at 0.10 m, calculated):
swing well above or below it, or in a horizontal plane.
"""

from __future__ import annotations

import numpy as np

G = 9.80665     # m/s² per g (standard gravity, by definition)


def pendulum_hz(radius_m: float) -> float:
    """The frequency at which, in a vertical plane, the reading along the direction of swing vanishes."""
    return float(np.sqrt(G / radius_m) / (2 * np.pi))


def expected(t, radius_m: float, amplitude_deg: float, frequency_hz: float, plane: str = "vertical", phase_rad: float = 0.0,
             centre_deg: float = 0.0) -> dict:
    """What a sensor at ``radius_m`` reads while the arm swings: arrays over the times ``t``.

    ``angle_deg`` (from straight down in a vertical plane), ``rate_dps`` about the shaft, and the
    accelerometer's reading in g along three axes of the arm: ``radial_g`` (outward from the shaft),
    ``tangential_g`` (the direction of increasing angle) and ``axial_g`` (along the shaft). ``plane``:
    ``"vertical"`` (shaft horizontal, the arm hangs) or ``"horizontal"`` (shaft vertical and pointing up).
    """
    if plane not in ("vertical", "horizontal"):
        raise ValueError("plane must be 'vertical' or 'horizontal'")
    t = np.asarray(t, dtype=float)
    w, a = 2 * np.pi * frequency_hz, np.radians(amplitude_deg)
    arg = w * t + phase_rad
    theta = np.radians(centre_deg) + a * np.sin(arg)
    rate, accel = a * w * np.cos(arg), -a * w * w * np.sin(arg)
    radial, tangential = -radius_m * rate**2 / G, radius_m * accel / G
    if plane == "vertical":
        radial, tangential, axial = radial - np.cos(theta), tangential + np.sin(theta), np.zeros_like(t)
    else:
        axial = np.ones_like(t)
    return {"angle_deg": np.degrees(theta), "rate_dps": np.degrees(rate), "radial_g": radial, "tangential_g": tangential,
            "axial_g": axial}


def harmonics(t, x, frequency_hz: float, orders=(1, 2, 3)) -> dict:
    """Least-squares fit of a mean and of sines at multiples of ``frequency_hz`` to ``x`` (n,) or (n, channels).

    Returns ``mean``, ``amplitude`` and ``phase_rad`` (each amplitude and phase shaped (orders, channels);
    the fitted part of order k is amplitude * sin(2 pi k f t + phase)) and ``residual_rms``.
    """
    t = np.asarray(t, dtype=float)
    x = np.asarray(x, dtype=float)
    x = x[:, None] if x.ndim == 1 else x
    columns = [np.ones_like(t)]
    for k in orders:
        columns += [np.sin(2 * np.pi * k * frequency_hz * t), np.cos(2 * np.pi * k * frequency_hz * t)]
    design = np.stack(columns, axis=1)
    coef, *_ = np.linalg.lstsq(design, x, rcond=None)
    s, c = coef[1::2], coef[2::2]
    return {"mean": coef[0], "amplitude": np.hypot(s, c), "phase_rad": np.arctan2(c, s), "orders": list(orders),
            "residual_rms": np.sqrt(((x - design @ coef) ** 2).mean(axis=0))}


def find_frequency(t, x, guess_hz: float, span: float = 0.1, steps: int = 201) -> float:
    """The frequency near ``guess_hz`` (within ±``span`` as a share) at which a sine fits ``x`` best."""
    t, x = np.asarray(t, dtype=float), np.asarray(x, dtype=float)
    x = x - x.mean()
    best = (0.0, guess_hz)
    for _ in range(2):                       # a coarse pass, then a fine one around its best
        for f in np.linspace(best[1] * (1 - span), best[1] * (1 + span), steps):
            power = np.abs(np.exp(-2j * np.pi * f * t) @ x)
            if power > best[0]:
                best = (power, f)
        span /= steps / 4
    return float(best[1])


def servo_limits(amplitude_deg: float, frequency_hz: float, servo_speed_dps: float = 460.0) -> dict:
    """Can a servo make this swing? The swing's fastest rate against the servo's speed without load
    (default 460 deg/s: calculated from the 0.13 s per 60 degrees at 5 V in the DS3235 datasheet, copy in
    datasheets/ds3235/), and the highest frequency at which this amplitude stays within 70 % of it (assumed
    margin: the arm is a load). Near the limit the swing turns from a sine
    into a triangle, which the fit shows as third-order content."""
    peak = 2 * np.pi * frequency_hz * amplitude_deg
    return {"peak_rate_dps": float(peak), "servo_speed_dps": servo_speed_dps, "within": bool(peak <= 0.7 * servo_speed_dps),
            "highest_frequency_hz": float(0.7 * servo_speed_dps / (2 * np.pi * amplitude_deg)) if amplitude_deg else float("inf")}


def _axis(xyz, name: str):
    """One axis of an (n, 3) array by name: "x", "y", "z", or "-x" for the axis pointing the other way."""
    return (-1.0 if name.startswith("-") else 1.0) * np.asarray(xyz)[:, "xyz".index(name.lstrip("+-"))]


def _swing_rows(t, radial, tangential, frequency_hz, radius_m, swing_deg, plane, centre_deg, phase_rad):
    """Measured against expected for the two accelerometer axes that the swing drives."""
    model = expected(t, radius_m, swing_deg, frequency_hz, plane, phase_rad, centre_deg)
    rows = []
    for name, got, want, order in (("along the swing, at f", tangential, model["tangential_g"], 0),
                                   ("along the arm, at 2f", radial, model["radial_g"], 1),
                                   ("along the arm, mean", radial, model["radial_g"], None)):
        fit_got, fit_want = harmonics(t, got, frequency_hz), harmonics(t, want, frequency_hz)
        if order is None:
            measured, wanted = float(fit_got["mean"][0]), float(fit_want["mean"][0])
        else:
            measured, wanted = float(fit_got["amplitude"][order, 0]), float(fit_want["amplitude"][order, 0])
        rows.append({"quantity": name, "unit": "g", "measured": measured, "expected": wanted,
                     "ratio": measured / wanted if abs(wanted) > 1e-9 else np.nan})
    return rows


def check_imu(ds, device: str, radius_m: float, frequency_hz: float, start=None, seconds: float | None = None,
              plane: str = "vertical", radial: str = "x", tangential: str = "y", axial: str = "z", centre_deg: float = 0.0,
              origin_s: float | None = None):
    """A six-channel inertial sensor on the arm: its accelerometer against its own gyroscope.

    ``radial``, ``tangential`` and ``axial`` name the sensor's axis that points outward along the arm, in
    the direction of increasing angle, and along the shaft (``"-x"`` for an axis pointing the other way).
    The swing's frequency is found near ``frequency_hz``; its real amplitude comes from the gyroscope
    (rate amplitude / 2 pi f). The table then sets the accelerometer's readings beside what that swing
    and ``radius_m`` give. A ratio away from 1 on both rows by the same factor points at the radius or
    at one of the two scales; a ratio away from 1 on one row at an axis or its sign.

    ``attrs``: ``frequency_hz``, ``swing_deg`` (the real amplitude), ``phase_rad`` of the angle counted
    from ``origin_s`` (seconds from the dataset's first sample; default: the stretch's own start),
    ``third_order`` (share of third-order content in the rate: a servo at its speed limit),
    ``pendulum_hz``.
    """
    import pandas as pd

    from .motion import imu_units

    part = ds.read(device, start=start, seconds=seconds)
    if len(part) < 64:
        raise ValueError(f"no samples of {device} in that stretch")
    acc, gyro = imu_units(ds.cfg, device, part.data)
    if gyro is None:
        raise ValueError(f"{device} has no rotation rates: use check_accelerometer with the swing the camera saw")
    t = part.seconds - (part.seconds[0] if origin_s is None else origin_s)
    rate = _axis(gyro, axial)
    f = find_frequency(t, rate, frequency_hz)
    fit = harmonics(t, rate, f)
    rate_amp = float(fit["amplitude"][0, 0])
    swing = rate_amp / (2 * np.pi * f)                       # degrees
    phase = float(fit["phase_rad"][0, 0]) - np.pi / 2        # the angle lags its rate by a quarter cycle
    rows = [{"quantity": "rotation rate about the shaft, at f", "unit": "deg/s", "measured": rate_amp, "expected": np.nan, "ratio": np.nan}]
    rows += _swing_rows(t, _axis(acc, radial), _axis(acc, tangential), f, radius_m, swing, plane, centre_deg, phase)
    table = pd.DataFrame(rows)
    table.attrs.update({"device": device, "frequency_hz": f, "swing_deg": swing, "phase_rad": phase,
                        "origin_s": float(part.seconds[0] if origin_s is None else origin_s),
                        "third_order": float(fit["amplitude"][2, 0] / rate_amp) if rate_amp else np.nan,
                        "pendulum_hz": pendulum_hz(radius_m) if plane == "vertical" else None, "radius_m": radius_m, "plane": plane})
    return table


def check_accelerometer(ds, device: str, radius_m: float, swing_deg: float, frequency_hz: float, start=None,
                        seconds: float | None = None, plane: str = "vertical", radial: str = "x", tangential: str = "y",
                        centre_deg: float = 0.0):
    """An accelerometer on the arm against a swing known from elsewhere: ``swing_deg`` from the camera
    (``tag_swing``) or from an inertial sensor on the same arm (``check_imu(...).attrs["swing_deg"]``).
    The swing's frequency and phase are found in the sensor's own reading along the direction of swing."""
    import pandas as pd

    part = ds.read(device, start=start, seconds=seconds)
    if len(part) < 64:
        raise ValueError(f"no samples of {device} in that stretch")
    step = max(int(part.rate_hz // 2000), 1)                 # a few hertz of swing does not need every sample
    t = (part.seconds - part.seconds[0])[::step]
    tang, rad = _axis(part.data[::step, :3], tangential), _axis(part.data[::step, :3], radial)
    f = find_frequency(t, tang, frequency_hz)
    fit = harmonics(t, tang, f)
    # along the swing the reading is in step with the angle or against it, depending on which side of the pendulum frequency
    above = plane == "horizontal" or f > pendulum_hz(radius_m)
    phase = float(fit["phase_rad"][0, 0]) + (np.pi if above else 0.0)
    table = pd.DataFrame(_swing_rows(t, rad, tang, f, radius_m, swing_deg, plane, centre_deg, phase))
    table.attrs.update({"device": device, "frequency_hz": f, "swing_deg": swing_deg, "phase_rad": phase, "origin_s": float(part.seconds[0]),
                        "pendulum_hz": pendulum_hz(radius_m) if plane == "vertical" else None, "radius_m": radius_m, "plane": plane})
    return table


def fit_circle(x, y) -> tuple[float, float, float]:
    """Centre and radius of the circle through points (algebraic least squares)."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    a = np.stack([2 * x, 2 * y, np.ones_like(x)], axis=1)
    (cx, cy, c), *_ = np.linalg.lstsq(a, x * x + y * y, rcond=None)
    return float(cx), float(cy), float(np.sqrt(max(c + cx * cx + cy * cy, 0.0)))


def tag_swing(tags, frequency_hz: float, tag=None, camera: str | None = None, radius_m: float | None = None,
              origin_s: float | None = None, fixed: bool = False) -> dict:
    """The swing as a camera saw it, from a tag on the arm (``Dataset.tags()``).

    The tag's centres lie on an arc; a circle through them gives the pivot and the radius in pixels, and
    the angle about the pivot against time gives the swing's frequency, amplitude and phase. The camera
    has to look along the shaft, or the arc is foreshortened and the amplitude comes out wrong. Returns
    ``frequency_hz``, ``swing_deg``, ``phase_rad``, ``pivot_px``, ``radius_px``, ``frames``,
    ``residual_deg`` (how far the angle strays from a sine with its second and third orders) and, with
    ``radius_m``, ``px_per_m``. The phase is counted from ``origin_s`` (seconds from the dataset's first
    sample; default: the first frame used). ``fixed`` keeps ``frequency_hz`` as given, for comparing
    phases with a fit made elsewhere at that frequency.
    """
    rows = tags
    if camera is not None:
        rows = rows[rows["camera"] == camera]
    if tag is not None:
        rows = rows[rows["tag"] == tag]
    elif len(rows):
        spread = rows.groupby("tag")["cx_px"].std().fillna(0) + rows.groupby("tag")["cy_px"].std().fillna(0)
        rows = rows[rows["tag"] == spread.idxmax()]            # the tag that moves most is the one on the arm
    if len(rows) < 16:
        raise ValueError("fewer than 16 frames with the tag in them")
    t_s = rows["t_s"].to_numpy(dtype=float)
    x, y = rows["cx_px"].to_numpy(dtype=float), rows["cy_px"].to_numpy(dtype=float)
    cx, cy, r = fit_circle(x, y)
    angle = np.unwrap(np.arctan2(x - cx, y - cy))               # from straight down in the picture
    origin = float(t_s[0] if origin_s is None else origin_s)
    t = t_s - origin
    f = frequency_hz if fixed else find_frequency(t, angle, frequency_hz)
    fit = harmonics(t, angle, f)
    out = {"frequency_hz": f, "swing_deg": float(np.degrees(fit["amplitude"][0, 0])), "phase_rad": float(fit["phase_rad"][0, 0]),
           "centre_deg": float(np.degrees(fit["mean"][0])), "pivot_px": (cx, cy), "radius_px": r, "frames": int(len(rows)),
           "residual_deg": float(np.degrees(fit["residual_rms"][0])), "tag": rows["tag"].iloc[0], "origin_s": origin}
    if radius_m:
        out["px_per_m"] = r / radius_m
    return out


def camera_offset_ms(ds, device: str, frequency_hz: float, radius_m: float, tags=None, axial: str = "z", start=None,
                     seconds: float | None = None, **options) -> dict:
    """How much later the camera saw the swing than the inertial sensor on the arm measured it.

    Both are fitted with one frequency (the gyroscope's) and from one instant, and the difference of the
    two phases is turned into time. Over many cycles this resolves a small share of a frame, which a
    single flash cannot. It cannot tell an offset from the same offset plus half a period (the camera
    may look at the arm from either side), so it returns the smallest: for clocks already known to agree
    within a quarter period. Returns ``offset_ms``, the two swings and their amplitudes.
    """
    table = check_imu(ds, device, radius_m, frequency_hz, start=start, seconds=seconds, axial=axial, **options)
    f, origin = table.attrs["frequency_hz"], table.attrs["origin_s"]
    seen = tag_swing(ds.tags() if tags is None else tags, f, radius_m=radius_m, origin_s=origin, fixed=True)
    half = 500.0 / f
    offset = time_offset_ms(seen["phase_rad"], table.attrs["phase_rad"], f)
    offset = (offset + half / 2) % half - half / 2             # either side of the arm: half a period is no difference
    return {"offset_ms": float(offset), "frequency_hz": f, "sensor_swing_deg": table.attrs["swing_deg"],
            "camera_swing_deg": seen["swing_deg"], "frames": seen["frames"], "blind_to_ms": half}


def time_offset_ms(phase_a_rad: float, phase_b_rad: float, frequency_hz: float) -> float:
    """How much later A saw the same swing than B, from the two fitted phases (both counted from the same
    instant). Good to a small share of a cycle, and blind to whole cycles: only for clocks already known
    to agree within half a period."""
    diff = (phase_b_rad - phase_a_rad + np.pi) % (2 * np.pi) - np.pi
    return float(diff / (2 * np.pi * frequency_hz) * 1000.0)
