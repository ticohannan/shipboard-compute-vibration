# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A sensor on a swinging arm, read from this project's run files.

The arm, its firmware, the kinematics and the checks themselves live in their own project,
open-servo-shaker (https://github.com/ticohannan/open-servo-shaker, package ``servoshaker``), which
works on plain arrays. This module is the adapter: it reads a session's sensors and tags and hands
them over, and returns the results as tables.

    table = swingarm.check_imu(ds, "imu_0", radius_m=0.10, frequency_hz=1.0, plane="vertical",
                               radial="x", tangential="y", axial="z")
    seen = swingarm.tag_swing(ds.tags(), frequency_hz=1.0)                # the same swing, from a tag on the arm
    swingarm.tag_turn_swing(ds.tags(), frequency_hz=1.0)                 # and from the tag's own turning, for a short arc
    arm = swingarm.tag_track(ds.tags(), radius_m=0.10)                   # the arm's angle in every frame, two ways
    swingarm.against_command(arm, "controller.log")                      # against what the controller commanded
    swingarm.moves(arm)                                                  # how it arrived after each move
    swingarm.camera_offset_ms(ds, "imu_0", 1.0, radius_m=0.10)           # camera against logger, from the two phases

What the checks can and cannot show, the formulas and the servo's limits: that project's docs/guide.md.
"""

from __future__ import annotations

import numpy as np

try:
    from servoshaker import checks as _checks
    from servoshaker import track as _track
except ImportError as error:        # an optional part of rigkit: only the swing-arm checks need it
    raise ImportError("rigkit.swingarm needs the package servoshaker: pip install "
                      "git+https://github.com/ticohannan/open-servo-shaker (host/requirements.txt has the pinned line)") from error
from servoshaker.fit import find_frequency, fit_circle, harmonics, time_offset_ms  # noqa: F401  (part of this module's interface)
from servoshaker.kinematics import G, expected, pendulum_hz, servo_limits  # noqa: F401


def _table(result: dict, **attrs):
    import pandas as pd

    table = pd.DataFrame(result["rows"])
    table.attrs.update({k: v for k, v in result.items() if k != "rows"})
    table.attrs.update(attrs)
    return table


def check_imu(ds, device: str, radius_m: float, frequency_hz: float, start=None, seconds: float | None = None,
              plane: str = "vertical", radial: str = "x", tangential: str = "y", axial: str = "z", centre_deg: float = 0.0,
              origin_s: float | None = None):
    """A six-channel inertial sensor on the arm: its accelerometer against its own gyroscope
    (``servoshaker.checks.check_imu``), read from the dataset ``ds``.

    ``radial``, ``tangential`` and ``axial`` name the sensor's axis that points outward along the arm, in
    the direction of increasing angle, and along the shaft (``"-x"`` for an axis pointing the other way).
    ``attrs``: ``frequency_hz``, ``swing_deg`` (the real amplitude), ``phase_rad`` of the angle counted
    from ``origin_s`` (seconds from the dataset's first sample; default: the stretch's own start),
    ``third_order``, ``pendulum_hz``.
    """
    from .motion import imu_units

    part = ds.read(device, start=start, seconds=seconds)
    if len(part) < 64:
        raise ValueError(f"no samples of {device} in that stretch")
    acc, gyro = imu_units(ds.cfg, device, part.data)
    if gyro is None:
        raise ValueError(f"{device} has no rotation rates: use check_accelerometer with the swing the camera saw")
    origin = float(part.seconds[0] if origin_s is None else origin_s)
    result = _checks.check_imu(part.seconds - origin, acc, gyro, radius_m, frequency_hz, plane, radial, tangential, axial, centre_deg)
    return _table(result, device=device, origin_s=origin)


def check_accelerometer(ds, device: str, radius_m: float, swing_deg: float, frequency_hz: float, start=None,
                        seconds: float | None = None, plane: str = "vertical", radial: str = "x", tangential: str = "y",
                        centre_deg: float = 0.0):
    """An accelerometer on the arm against a swing known from elsewhere: ``swing_deg`` from the camera
    (``tag_swing``) or from an inertial sensor on the same arm (``check_imu(...).attrs["swing_deg"]``)."""
    part = ds.read(device, start=start, seconds=seconds)
    if len(part) < 64:
        raise ValueError(f"no samples of {device} in that stretch")
    step = max(int(part.rate_hz // 2000), 1)                 # a few hertz of swing does not need every sample
    t = (part.seconds - part.seconds[0])[::step]
    result = _checks.check_accelerometer(t, part.data[::step, :3], radius_m, swing_deg, frequency_hz, plane, radial, tangential, centre_deg)
    return _table(result, device=device, origin_s=float(part.seconds[0]))


def tag_swing(tags, frequency_hz: float, tag=None, camera: str | None = None, radius_m: float | None = None,
              origin_s: float | None = None, fixed: bool = False) -> dict:
    """The swing as a camera saw it, from a tag on the arm (``Dataset.tags()``): ``servoshaker.checks.tag_swing``
    on the centres of the tag that moves most (or of ``tag``, from ``camera``). The phase is counted from
    ``origin_s`` (seconds from the dataset's first sample; default: the first frame used). For swings under
    about 15 degrees the arc is too short to find its own pivot: see that function, or ``tag_turn_swing``.

    Where the camera has a lens calibration the centres are taken with the lens's distortion removed
    (``straightened`` in the result is then true); without one a wide lens bends the arc and the swing
    comes out wrong (``docs/bringup/camera-lens-and-tags.md``)."""
    from .camera import one_tag

    track = one_tag(tags, tag, camera)
    if len(track) < 16:
        raise ValueError("fewer than 16 frames with the tag in them")
    t_s = track["t_s"].to_numpy(dtype=float)
    origin = float(t_s[0] if origin_s is None else origin_s)
    out = _checks.tag_swing(t_s - origin, track["x_px"].to_numpy(dtype=float), track["y_px"].to_numpy(dtype=float), frequency_hz,
                            radius_m=radius_m, fixed=fixed)
    out.update({"tag": track.attrs["tag"], "origin_s": origin, "straightened": track.attrs["straightened"]})
    return out


def tag_turn_swing(tags, frequency_hz: float, tag=None, camera: str | None = None, origin_s: float | None = None,
                   fixed: bool = False) -> dict:
    """The swing from the tag's own turning in the picture (``servoshaker.checks.angle_swing``), which needs
    no pivot and so also works for a short arc. The turning is counted in the same sense as ``tag_swing``'s
    angle, so the two phases can be compared. Needs the tag's corners in the table (recordings read since
    they were kept); with a lens calibration the corners are straightened first."""
    from .camera import one_tag

    track = one_tag(tags, tag, camera)
    if len(track) < 16 or "turn_deg" not in track or track["turn_deg"].isna().any():
        raise ValueError("fewer than 16 frames with the tag's corners in them")
    t_s = track["t_s"].to_numpy(dtype=float)
    origin = float(t_s[0] if origin_s is None else origin_s)
    out = _checks.angle_swing(t_s - origin, -track["turn_deg"].to_numpy(dtype=float), frequency_hz, fixed)
    out.update({"tag": track.attrs["tag"], "origin_s": origin, "straightened": track.attrs["straightened"]})
    return out


def tag_track(tags, tag=None, camera: str | None = None, radius_m: float | None = None, pivot_px=None):
    """The arm's angle in every frame, from the tag on it (``servoshaker.track.arm_track``), as a table:
    ``t_s``, ``frame``, ``angle_deg`` (about the pivot), ``turn_deg`` (the tag's own turning, in the same
    sense), ``twist_deg``, ``off_arc_px`` (and ``off_arc_mm`` with ``radius_m``), ``out_of_plane_mm``
    (where the camera has a lens calibration and the tag's printed size is known) and ``rate_dps``.
    ``attrs``: ``pivot_px``, ``radius_px``, ``frame_s``, ``tag``, ``straightened``. A short arc needs
    ``pivot_px``. What each column shows: that project's docs/guide.md, section 4."""
    import pandas as pd

    from .camera import one_tag

    seen = one_tag(tags, tag, camera)
    if len(seen) < 16:
        raise ValueError("fewer than 16 frames with the tag in them")
    arm = _track.arm_track(seen["t_s"].to_numpy(dtype=float), seen["x_px"].to_numpy(dtype=float), seen["y_px"].to_numpy(dtype=float),
                           turn_deg=-seen["turn_deg"].to_numpy(dtype=float) if "turn_deg" in seen else None, pivot_px=pivot_px,
                           radius_m=radius_m, z_mm=seen["z_mm"].to_numpy(dtype=float) if "z_mm" in seen else None)
    out = pd.DataFrame({"t_s": arm["t"], "frame": seen["frame"].to_numpy(),
                        **{k: v for k, v in arm.items() if k not in ("t", "pivot_px", "radius_px", "frame_s")}})
    out.attrs.update({"pivot_px": arm["pivot_px"], "radius_px": arm["radius_px"], "frame_s": arm["frame_s"], **seen.attrs})
    return out


def read_command(source, swing: int = 0):
    """The commanded angle against the controller's own time, as (t_s, command_deg): from the
    controller's serial log (text, or a file of it; ``swing`` picks one of several), or from a table or
    file with the columns ``t_us`` and ``commanded_deg``."""
    from pathlib import Path

    if hasattr(source, "columns"):
        t = source["t_s"] if "t_s" in source.columns else (source["t_us"] - source["t_us"].iloc[0]) / 1e6
        return np.asarray(t, dtype=float), np.asarray(source["commanded_deg" if "commanded_deg" in source.columns else "cmd_deg"], dtype=float)
    text = Path(source).read_text(encoding="utf-8") if isinstance(source, Path) or "\n" not in str(source) else str(source)
    if text.lstrip().startswith("t_us"):
        import io

        import pandas as pd

        return read_command(pd.read_csv(io.StringIO(text)))
    from servoshaker import log

    swings = log.parse(text)["swings"]
    if not swings:
        raise ValueError("no swing in that log")
    return np.asarray(swings[swing]["t_s"], dtype=float), np.asarray(swings[swing]["cmd_deg"], dtype=float)


def against_command(arm, command, angle: str = "angle_deg", swing: int = 0, max_shift_s: float = 5.0) -> dict:
    """What the arm did (``tag_track``) against what was commanded (``read_command`` says what ``command``
    may be): ``servoshaker.track.against_command``. Returns ``gain``, ``shift_s`` (which holds the two
    clocks' difference as well as the servo's lag), ``error_rms_deg``, ``error_max_deg`` and ``table``
    (time, command, arm and error)."""
    import pandas as pd

    t_command, command_deg = read_command(command, swing)
    got = _track.against_command(arm["t_s"].to_numpy(dtype=float), arm[angle].to_numpy(dtype=float), t_command, command_deg, max_shift_s)
    table = pd.DataFrame({"t_s": got.pop("t"), "commanded_deg": got.pop("command_deg"), "arm_deg": got.pop("arm_deg"),
                          "error_deg": got.pop("error_deg")})
    return {**got, "table": table}


def moves(arm, angle: str = "angle_deg", **options):
    """Every move of the arm between two rests (``servoshaker.track.moves``), as a table: where from and to,
    the time from 10 % to 90 % of the way, peak rate, overshoot and settling time. Times are no finer than
    the camera's frames (``frame_s``)."""
    import pandas as pd

    rows = _track.moves(arm["t_s"].to_numpy(dtype=float), arm[angle].to_numpy(dtype=float), **options)
    return pd.DataFrame(rows, columns=["t", "from_deg", "to_deg", "move_deg", "rise_s", "peak_dps", "overshoot_percent", "settle_s", "frame_s"])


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
