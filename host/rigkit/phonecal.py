# Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.
"""Accelerometers checked against each other with a vibrating smartphone as the source.

A phone shakes hard enough to measure and at a steady pitch, but nobody knows how hard: its level
changes with the battery, the grip and the surface. So the phone is never the reference here. The
reference is one accelerometer that was calibrated with gravity (six positions,
``signals.six_position_calibration``). The phone shakes it and a second sensor together, and the
second sensor's sensitivity follows from the ratio. A phone cannot give an offset: that needs gravity.

    with the phone, the reference and the device on one stiff plate, for three or more phone directions:
        ref = phonecal.tone(ref_xyz, ref_rate)                       # calibrated, in g
        dev = phonecal.tone(dev_xyz, dev_rate, near_hz=ref["frequency_hz"])   # as recorded, not calibrated
        ... the two sensors change places and the same is measured again (ref2, dev2)
        placements.append([(ref, dev), (ref2, dev2)])
    fit = phonecal.fit(placements)                                   # sensitivity of x, y, z, with an uncertainty
    cfg = phonecal.store(cfg, "acc_1", fit, reference="acc_0")       # kept beside the gravity calibration

How it works. The squared vibration level summed over three perpendicular axes does not depend on how a
sensor is turned, so the sensors need not be lined up exactly. For each direction of the phone

    sum over axes of (device level / sensitivity)^2 = (reference level)^2

and three directions that shake different axes give the three sensitivities. They are told apart best
when each direction shakes mostly one axis: sensors square to the plate, phone square to them. A plate
never moves alike everywhere; changing the sensors' places and multiplying the two results cancels that.

Only sensors sampled well above the phone's frequency can be checked this way (the IIS3DWB). An inertial
sensor polled at 200 samples/s cannot follow a vibration near 200 Hz and is refused; gravity and the swing
arm (``rigkit.swingarm``) check it in the range it is used for.

The limits here are assumed starting values.
"""

from __future__ import annotations

import copy

import numpy as np

SEARCH_HZ = (100.0, 350.0)  # assumed: where a phone's vibration motor is looked for
SEGMENT_S = 0.25            # level is worked out per segment of this length, so a pulsing phone can be used
HALF_BAND_HZ = 10.0         # a segment's line and its skirts lie within this distance of its peak
WANDER_HZ = 6.0             # a segment's peak is looked for this far from the overall one
MIN_RATE_RATIO = 5.0        # samples per cycle of the vibration needed, so its first harmonics are recorded too
MIN_SEGMENTS = 6            # steady segments needed (they overlap by half: about 0.9 s of vibration)
MIN_SNR_DB = 20.0           # assumed: at 20 dB, noise that was misjudged by its full size changes a level by 0.5 %
MAX_FREQUENCY_GAP = 0.05    # device and reference must see the same frequency within this share
CLIP_SHARE = 0.98           # of the range: a reading beyond this counts as clipped
CLIPPED = "clipped: the vibration goes beyond the sensor's range"
FLOOR = 0.01                # assumed: 1 % of doubt remains per measurement however well the numbers repeat
TOLERANCE = 0.02            # the IIS3DWB's sensitivity tolerance as delivered (documented, DS12569 Rev 8, table 3)


def _segments(x, rate_hz: float):
    """Mean-square spectrum of overlapping segments: frequency, array (segment, frequency, axis).
    Adding up the lines around a peak gives the vibration's mean square."""
    n = max(int(round(SEGMENT_S * rate_hz)), 8)
    if len(x) < n:
        return np.zeros(0), np.zeros((0, 0, x.shape[1]))
    window = np.hanning(n + 1)[:n]
    starts = np.arange(0, len(x) - n + 1, max(n // 2, 1))
    out = []
    for s in starts:
        piece = x[s:s + n]
        out.append(2 * np.abs(np.fft.rfft((piece - piece.mean(axis=0)) * window[:, None], axis=0)) ** 2 / (n * (window ** 2).sum()))
    return np.fft.rfftfreq(n, 1 / rate_hz), np.array(out)


def tone(xyz, rate_hz: float, near_hz: float | None = None, quiet=None, full_scale_g: float | None = None,
         search_hz=SEARCH_HZ) -> dict:
    """The phone's vibration in one record: frequency and level (rms, g) of each axis, while it was steady.

    ``xyz`` is (n, 3) in g. ``near_hz``: the frequency the reference saw, which keeps the device from
    picking another line. ``quiet``: a record of the same sensor with the phone in place and still, to take
    a machine's line at the same frequency out; without it the noise is judged from the frequencies beside
    the line. ``full_scale_g`` switches the clipping check on (for values as recorded).

    Pauses are left out, so a phone that buzzes in pulses of half a second or more can be used.
    ``problems`` is empty when the measurement can be used; ``spread`` is the level's relative scatter.
    """
    x = np.asarray(xyz, dtype=float)
    if x.ndim != 2 or x.shape[1] < 3:
        raise ValueError("a record of three axes is needed, shaped (samples, 3)")
    x = x[:, :3]
    if not np.isfinite(x).all():
        raise ValueError("the record has values that are not numbers")
    problems: list[str] = []
    result = {"frequency_hz": None, "rms_g": [0.0, 0.0, 0.0], "total_g": 0.0, "snr_db": None, "spread": None,
              "steady_s": 0.0, "problems": problems}
    reach = max(WANDER_HZ, 0.03 * near_hz) if near_hz else 0.0      # both sensors' clocks may be off
    look = (near_hz - reach, near_hz + reach) if near_hz else search_hz
    if rate_hz < MIN_RATE_RATIO * look[0]:
        problems.append(f"{rate_hz:.0f} samples/s is too slow for a phone's vibration: check this sensor with gravity or the swing arm")
        return result
    look = (look[0], min(look[1], rate_hz / MIN_RATE_RATIO))
    f, p = _segments(x, rate_hz)
    if len(p) < MIN_SEGMENTS:
        problems.append("record too short")
        return result
    if full_scale_g and np.abs(x).max() >= CLIP_SHARE * full_scale_g:
        problems.append(CLIPPED)

    total = p.sum(axis=2)                           # (segment, frequency), all axes together
    inside = np.flatnonzero((f >= look[0]) & (f <= look[1]))
    loud = total[:, inside].sum(axis=1)
    centre = f[inside[np.argmax(total[loud >= np.quantile(loud, 0.5)][:, inside].mean(axis=0))]]
    near = np.flatnonzero(np.abs(f - centre) <= WANDER_HZ)
    df = f[1] - f[0]
    level, peak = np.zeros((len(p), 3)), np.zeros(len(p))
    noise = np.zeros((len(p), 3))
    quiet_level = None
    if quiet is not None:
        fq, q = _segments(np.asarray(quiet, dtype=float)[:, :3], rate_hz)
        if not len(q):
            raise ValueError("the quiet record is shorter than one segment")
        quiet_level = q[:, np.abs(fq - centre) <= HALF_BAND_HZ].sum(axis=1).mean(axis=0)
    for i in range(len(p)):
        top = near[np.argmax(total[i, near])]
        band = np.abs(f - f[top]) <= HALF_BAND_HZ + df / 100
        weights = total[i, band]
        peak[i] = (f[band] * weights).sum() / max(weights.sum(), 1e-300)
        level[i] = p[i, band].sum(axis=0)
        if quiet_level is None:
            beside = (np.abs(f - f[top]) > HALF_BAND_HZ + 2 * df) & (np.abs(f - f[top]) <= 4 * HALF_BAND_HZ)
            noise[i] = np.median(p[i, beside], axis=0) / np.log(2) * band.sum() if beside.any() else 0.0
        else:
            noise[i] = quiet_level
    size = np.sqrt(level.sum(axis=1))
    steady = size >= 0.8 * np.quantile(size, 0.9)   # leaves out pauses, run-up and run-down
    if steady.sum() < MIN_SEGMENTS:
        problems.append("vibration not steady for long enough: use one long buzz")
    clean = np.clip(level[steady] - noise[steady], 0, None)
    ms = clean.mean(axis=0)
    levels = np.sqrt(clean.sum(axis=1))
    spread = float(levels.std() / levels.mean()) if levels.mean() > 0 else 1.0
    snr = 10 * np.log10(max(clean.sum(axis=1).mean(), 1e-300) / max(noise[steady].sum(axis=1).mean(), 1e-300))
    if snr < MIN_SNR_DB:
        problems.append(f"too weak: {snr:.0f} dB above the noise, {MIN_SNR_DB:.0f} dB needed")
    seen = float(np.average(peak[steady], weights=levels ** 2)) if levels.sum() > 0 else float(centre)
    result.update({"frequency_hz": seen, "rms_g": np.sqrt(ms).tolist(), "total_g": float(np.sqrt(ms.sum())),
                   "snr_db": float(snr), "spread": spread, "steady_s": float((steady.sum() + 1) * SEGMENT_S / 2)})
    return result


def bracket(before: dict, after: dict, limit: float = 0.05) -> dict:
    """One reference measurement from two, taken before and after the device's when only one sensor can be
    recorded at a time. The phone's drift between them is reported, and refused above ``limit``."""
    out = copy.deepcopy(before)
    ms = (np.square(before["rms_g"]) + np.square(after["rms_g"])) / 2
    out["problems"] = before["problems"] + after["problems"]
    if not before["total_g"] or not after["total_g"]:
        return out
    drift = after["total_g"] / before["total_g"] - 1
    out.update({"rms_g": np.sqrt(ms).tolist(), "total_g": float(np.sqrt(ms.sum())), "drift": float(drift),
                "frequency_hz": (before["frequency_hz"] + after["frequency_hz"]) / 2,
                "spread": max(before["spread"], after["spread"])})
    if abs(drift) > limit:
        out["problems"].append(f"the phone's level changed by {100 * drift:+.0f} % between the two reference records")
    return out


def _trouble(placements) -> list[str]:
    out = []
    for i, pairs in enumerate(placements, 1):
        if not 1 <= len(pairs) <= 2:
            raise ValueError("each phone direction holds one (reference, device) pair, or two with the sensors' places changed")
        for j, (ref, dev) in enumerate(pairs):
            where = f"direction {i}" + (", places changed" if j else "")
            out += [f"{where}, reference: {t}" for t in ref["problems"]] + [f"{where}, device: {t}" for t in dev["problems"]]
            if ref["frequency_hz"] and dev["frequency_hz"]:
                if abs(dev["frequency_hz"] / ref["frequency_hz"] - 1) > MAX_FREQUENCY_GAP:
                    out.append(f"{where}: the two sensors saw different frequencies "
                               f"({ref['frequency_hz']:.0f} and {dev['frequency_hz']:.0f} Hz)")
    return out


def compare(placements) -> list[dict]:
    """Device level over reference level for each phone direction, all axes together: 1.00 when they agree.
    ``place_effect`` is how much more the plate moved at the device's first place (1.00: alike)."""
    rows = []
    for pairs in placements:
        r = [dev["total_g"] / ref["total_g"] if ref["total_g"] else np.nan for ref, dev in pairs]
        ref, dev = pairs[0]
        same = bool(ref["frequency_hz"] and dev["frequency_hz"])
        rows.append({"frequency_hz": ref["frequency_hz"], "reference_g": ref["total_g"], "device_g": dev["total_g"],
                     "ratio": float(np.sqrt(np.prod(r))) if len(r) == 2 else float(r[0]),
                     "place_effect": float(np.sqrt(r[0] / r[1])) if len(r) == 2 and r[1] else None,
                     "frequency_ratio": dev["frequency_hz"] / ref["frequency_hz"] if same else None})
    return rows


def fit(placements) -> dict:
    """Sensitivity of the device's x, y and z from three or more phone directions.

    ``placements``: one entry per direction, each a list of (reference tone, device tone) pairs: the pair as
    first mounted and, to cancel the plate's uneven motion, a second one with the sensors' places changed.
    ``sensitivity`` has the meaning it has in ``signals.apply_calibration`` (true = raw / sensitivity).
    ``uncertainty`` is one standard deviation, relative, per axis. It covers scatter and how well the
    directions tell the axes apart; it cannot see an error that all directions share, such as the
    reference's own. ``usable`` is False when ``problems`` is not empty.
    """
    from scipy.optimize import least_squares

    problems = _trouble(placements)
    out = {"sensitivity": None, "uncertainty": None, "residual": None, "frequency_hz": None, "directions": len(placements),
           "swapped": bool(placements) and all(len(p) == 2 for p in placements),
           "problems": problems, "usable": False}
    if len(placements) < 3:
        problems.append("three phone directions are needed for three axes")
    if any(not t["total_g"] for p in placements for pair in p for t in pair):
        return out
    if len(placements) < 3:
        return out

    power = [np.square([dev["rms_g"] for _r, dev in p]) for p in placements]                 # (pair, axis)
    target = np.array([np.mean([np.log(ref["total_g"]) for ref, _d in p]) for p in placements])

    def misfit(log_s):
        return np.array([0.5 * np.log((q * np.exp(-2 * log_s)).sum(axis=1)).mean() for q in power]) - target

    # The start: one factor for all axes. The step limit keeps an axis that no direction shook from running away.
    start = np.full(3, misfit(np.zeros(3)).mean())
    found = least_squares(misfit, start, bounds=(start - 0.7, start + 0.7), x_scale=0.01)
    values = np.linalg.svd(found.jac, compute_uv=False)
    residual = float(np.sqrt((found.fun ** 2).sum() / max(len(placements) - 3, 1)))
    # Doubt of one direction: scatter of the segments' mean, for both sensors, and the floor.
    each = np.sqrt([np.mean([(ref["spread"] ** 2 / max(ref["steady_s"] / SEGMENT_S, 1)
                              + dev["spread"] ** 2 / max(dev["steady_s"] / SEGMENT_S, 1)) for ref, dev in p]) / len(p) + FLOOR ** 2
                    for p in placements])
    sigma = max(float(each.max()), residual)
    if values[-1] < 0.1:
        problems.append("the phone shook the device in too few directions: turn the phone so that each axis is shaken in turn")
        return {**out, "residual": residual}
    s = np.exp(found.x)
    u = sigma * np.sqrt(np.diag(np.linalg.inv(found.jac.T @ found.jac)))
    if residual > 0.05:
        problems.append(f"the directions disagree by {100 * residual:.0f} %: something was loose or moved")
    out.update({"sensitivity": [float(v) for v in s], "uncertainty": [float(v) for v in u], "residual": residual,
                "frequency_hz": float(np.mean([ref["frequency_hz"] for p in placements for ref, _d in p])), "usable": not problems})
    return out


def judge(result: dict, calibration: dict | None = None) -> list[str]:
    """What the fit says, in plain words, set beside the device's stored gravity calibration when it has one."""
    lines = list(result["problems"])
    if result["sensitivity"] is None:
        return lines + ["no result"]
    if not result["swapped"]:
        lines.append("the sensors' places were not changed in every direction: the plate's uneven motion is still in the result")
    if max(result["uncertainty"]) > TOLERANCE:
        lines.append(f"uncertain by {100 * max(result['uncertainty']):.1f} %, more than the {100 * TOLERANCE:.0f} % a sensor may be off "
                     "as delivered: a check, not a calibration")
    stored = (calibration or {}).get("sensitivity")
    expected = stored if stored and None not in stored else [1.0, 1.0, 1.0]
    against = "gravity" if expected is stored else "the datasheet value"
    for axis, s, u, e in zip("xyz", result["sensitivity"], result["uncertainty"], expected):
        gap, limit = s / e - 1, 2 * np.hypot(u, 0.0 if expected is stored else TOLERANCE / 2)
        lines.append(f"{axis}: {s:.3f} ± {2 * u:.3f}, {100 * gap:+.1f} % from {against}: " + ("agrees" if abs(gap) <= limit else "LOOK"))
    return lines


def store(cfg: dict, device: str, result: dict, reference: str, replace: bool = False, date: str | None = None) -> dict:
    """A copy of the configuration with the result under the device's ``calibration.phone``.

    The gravity calibration beside it is what the analysis uses and stays as it is. ``replace=True`` puts
    the phone's sensitivity in its place, for a sensor that cannot be turned over; that is refused unless
    places were changed and the result is better than the tolerance as delivered.
    """
    if not result["usable"]:
        raise ValueError("not stored: " + "; ".join(result["problems"] or ["no result"]))
    if device == reference:
        raise ValueError("a sensor cannot be its own reference")
    ref_cal = cfg["devices"][reference].get("calibration") or {}
    ref_s = ref_cal.get("sensitivity")
    if not ref_s or None in ref_s:
        raise ValueError(f"{reference} has no gravity calibration: do its six positions first (notebook section 8.1)")
    import time

    new = copy.deepcopy(cfg)
    cal = new["devices"][device].get("calibration") or {}
    new["devices"][device]["calibration"] = cal
    basis = f"phone vibration against {reference}, {date or time.strftime('%Y-%m-%d')}"
    cal["phone"] = {"sensitivity": [round(v, 5) for v in result["sensitivity"]], "uncertainty": [round(v, 5) for v in result["uncertainty"]],
                    "frequency_hz": round(result["frequency_hz"], 1), "reference": reference, "basis": basis}
    if replace:
        if "phone vibration" in str(ref_cal.get("basis")):
            raise ValueError(f"{reference} was itself calibrated with a phone: use a sensor calibrated with gravity")
        if not result["swapped"] or max(result["uncertainty"]) > TOLERANCE:
            raise ValueError("good enough for a check, not to replace a calibration: " + "; ".join(judge(result)[:3]))
        cal["sensitivity"] = cal["phone"]["sensitivity"]
        cal["basis"] = "measured, " + basis + "; offset " + ("as before" if cal.get("offset_g") else "not known")
    return new


def from_dataset(ds, device: str, start, seconds: float, near_hz: float | None = None, reference: bool = False,
                 quiet_start=None) -> dict:
    """``tone`` of a stretch of a recorded run: the reference with its stored calibration, the device without.
    Both are recorded at the same time, so no bracketing is needed. ``quiet_start``: a stretch of the same
    length with the phone in place and still."""
    dev = (ds.cfg or {}).get("devices", {}).get(device, {})
    if reference and not (dev.get("calibration") or {}).get("sensitivity"):
        raise ValueError(f"{device} has no gravity calibration: do its six positions first (notebook section 8.1)")

    def read(t, calibrate):
        part = ds.read(device, start=t, seconds=seconds, calibrate=calibrate)
        if part.unit != "g":
            raise ValueError(f"{device} is not a vibration sensor: check it with gravity or the swing arm")
        if len(part) < 8:
            raise ValueError(f"no samples of {device} in that stretch")
        return part

    part = read(start, reference)
    out = tone(part.data, part.rate_hz, near_hz, quiet=read(quiet_start, reference).data if quiet_start is not None else None)
    limit = dev.get("settings", {}).get("full_scale_g")
    if limit and np.abs(read(start, False).data).max() >= CLIP_SHARE * limit:       # judged on the values as recorded
        out["problems"].append(CLIPPED)
    if part.gaps:
        out["problems"].append("samples are missing in this stretch")
    return out


def simulate(sensitivity=(1.03, 0.97, 1.01), offset=(0.05, -0.08, 0.10), frequency_hz: float = 175.0, level_g: float = 0.5,
             directions: int = 4, place_effect: float = 1.15, seconds: float = 2.0, rate_hz: float = 26667.0,
             noise_g: float = 0.004, pulse_s=None, seed: int = 0):
    """Made-up records of a phone on a plate, whose answer is known: a list like ``placements``, with raw
    records in place of tones: per direction, two (reference, device) pairs of (n, 3) arrays.

    The device sits a quarter turn and up to 10 degrees off from the reference, the plate moves
    ``place_effect`` times more at the device's first place, the phone's level differs from record pair to record pair and drifts, and the
    vibration has a second and a third harmonic. ``pulse_s=(on, off)`` makes it buzz in pulses."""
    from scipy.spatial.transform import Rotation

    rng = np.random.default_rng(seed)
    turn = Rotation.from_euler("zyx", [90 + rng.uniform(-10, 10), *rng.uniform(-10, 10, 2)], degrees=True).as_matrix()
    axes = np.eye(3) + 0.15                                 # phone along x, y, z of the plate, never exactly
    axes = np.vstack([axes, rng.standard_normal((max(directions - 3, 0), 3))])[:directions]

    def shake(t, direction, scale, phase):
        level = scale * (1 + 0.03 * np.sin(2 * np.pi * 0.4 * t + phase))
        if pulse_s:
            level = level * ((t % sum(pulse_s)) < pulse_s[0])
        w = 2 * np.pi * frequency_hz * t + phase
        side = np.cross(direction, [0.3, -0.5, 0.8])        # a little motion across, a quarter turn late
        return np.sqrt(2) * level[:, None] * (np.sin(w)[:, None] * direction + 0.2 * np.cos(w)[:, None] * side
                                              + 0.1 * np.sin(2 * w + 1)[:, None] * direction + 0.05 * np.sin(3 * w)[:, None] * side)

    t = np.arange(int(seconds * rate_hz)) / rate_hz
    gravity = np.array([0.0, 0.0, 1.0])
    out = []
    for direction in axes / np.linalg.norm(axes, axis=1)[:, None]:
        pairs = []
        for swapped in (False, True):
            scale, phase = level_g * rng.uniform(0.8, 1.2), rng.uniform(0, 6)
            at_ref, at_dev = (place_effect, 1.0) if swapped else (1.0, place_effect)
            ref = shake(t, direction, scale * at_ref, phase) + gravity + noise_g * rng.standard_normal((len(t), 3))
            true = (shake(t, direction, scale * at_dev, phase) + gravity) @ turn.T
            pairs.append((ref, true * sensitivity + offset + noise_g * rng.standard_normal((len(t), 3))))
        out.append(pairs)
    return out


def measure(records, rate_hz: float = 26667.0, full_scale_g: float | None = 4.0, quiet=None) -> list:
    """Records shaped like ``simulate``'s turned into the tones that ``fit`` and ``compare`` take. ``quiet``:
    a (reference, device) pair of records with the phone still."""
    quiet_ref, quiet_dev = quiet or (None, None)
    out = []
    for pairs in records:
        row = []
        for ref, dev in pairs:
            r = tone(ref, rate_hz, quiet=quiet_ref, full_scale_g=full_scale_g)
            row.append((r, tone(dev, rate_hz, near_hz=r["frequency_hz"], quiet=quiet_dev, full_scale_g=full_scale_g)))
        out.append(row)
    return out
