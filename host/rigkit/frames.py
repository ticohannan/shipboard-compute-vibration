# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Where things are and which way they point: coordinate frames from the configuration.

Three levels, each placed in the one above:

``platform``  what the rig rides on. x toward the bow (forward), y to port (left), z up;
              origin at a reference point chosen on the platform.
``case``      the computer case. Its own axes and origin (a named exterior corner), placed on
              the platform by a position and yaw, pitch, roll angles.
devices       each sensor or camera has a ``mount``: the frame it is measured in (usually
              ``case``), its position there, the part it sits on, and where its own axes point.

A sensor's axes are written as a map from sensor axis to frame axis, the way a technician
reads them off the board: ``{"x": "+y", "y": "-x", "z": "+z"}`` means the sensor's x arrow
points along the frame's +y.

Any value may be missing (null): placement that is only known after a trial is filled in then,
because readings are turned into case or platform axes at analysis time, never in the loggers.
Functions here say exactly which values are missing.
"""

from __future__ import annotations

import math
from html import escape

import numpy as np

AXIS_VECTORS = {"+x": (1, 0, 0), "-x": (-1, 0, 0), "+y": (0, 1, 0), "-y": (0, -1, 0), "+z": (0, 0, 1), "-z": (0, 0, -1)}


class FrameUnknown(ValueError):
    """A placement value needed for a transform is not in the configuration yet."""


def axes_matrix(axes: dict) -> np.ndarray:
    """3x3 matrix that turns a vector in sensor axes into the parent frame's axes."""
    try:
        cols = [AXIS_VECTORS[axes[k]] for k in ("x", "y", "z")]
    except (KeyError, TypeError):
        raise ValueError(f"axes must map x, y and z to one of {sorted(AXIS_VECTORS)}; got {axes!r}") from None
    m = np.array(cols, dtype=float).T
    if abs(np.linalg.det(m) - 1.0) > 1e-9:
        raise ValueError(f"axes {axes} are not a right-handed set: two arrows share a direction or one is flipped")
    return m


def euler_matrix(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    """Child-to-parent rotation: yaw about z, then pitch about the new y, then roll about the new x."""
    y, p, r = (math.radians(v) for v in (yaw_deg, pitch_deg, roll_deg))
    rz = np.array([[math.cos(y), -math.sin(y), 0], [math.sin(y), math.cos(y), 0], [0, 0, 1]])
    ry = np.array([[math.cos(p), 0, math.sin(p)], [0, 1, 0], [-math.sin(p), 0, math.cos(p)]])
    rx = np.array([[1, 0, 0], [0, math.cos(r), -math.sin(r)], [0, math.sin(r), math.cos(r)]])
    return rz @ ry @ rx


def _frame_step(cfg: dict, frame: str) -> tuple[np.ndarray | None, np.ndarray | None, str | None, list[str]]:
    """(rotation to parent, position in parent, parent name, missing values) of a named frame."""
    spec = cfg.get("frames", {}).get(frame)
    if spec is None:
        raise ValueError(f"no frame named '{frame}' in the configuration")
    parent = spec.get("parent")
    if parent is None:
        return np.eye(3), np.zeros(3), None, []
    missing, rot, pos = [], None, None
    angles = spec.get("rotation_deg")
    if angles and all(angles.get(k) is not None for k in ("yaw", "pitch", "roll")):
        rot = euler_matrix(angles["yaw"], angles["pitch"], angles["roll"])
    else:
        missing.append(f"frames.{frame}.rotation_deg")
    if spec.get("position_m") is not None and None not in spec["position_m"]:
        pos = np.array(spec["position_m"], dtype=float)
    else:
        missing.append(f"frames.{frame}.position_m")
    return rot, pos, parent, missing


def device_transform(cfg: dict, device_id: str, target: str = "platform") -> dict:
    """Rotation and position that take the device's own axes into ``target`` (a frame name).

    Returns {"rotation": 3x3 or None, "position_m": 3-vector or None, "missing": [...]}.
    The rotation needs only orientations; the position also needs every offset on the way.
    """
    mount = cfg["devices"][device_id].get("mount")
    if not mount:
        return {"rotation": None, "position_m": None, "missing": [f"devices.{device_id}.mount"]}
    missing = []
    rot = None
    if mount.get("axes"):
        rot = axes_matrix(mount["axes"])
    else:
        missing.append(f"devices.{device_id}.mount.axes")
    pos = None
    if mount.get("position_m") is not None and None not in mount["position_m"]:
        pos = np.array(mount["position_m"], dtype=float)
    else:
        missing.append(f"devices.{device_id}.mount.position_m")
    frame = mount.get("frame", "case")
    while frame != target:
        step_rot, step_pos, parent, step_missing = _frame_step(cfg, frame)
        if parent is None:
            raise ValueError(f"frame '{target}' is not above '{mount.get('frame', 'case')}'")
        missing += step_missing
        pos = step_rot @ pos + step_pos if pos is not None and step_rot is not None and step_pos is not None else None
        rot = step_rot @ rot if rot is not None and step_rot is not None else None
        frame = parent
    return {"rotation": rot, "position_m": pos, "missing": missing}


def to_frame(cfg: dict, device_id: str, xyz, target: str = "platform") -> np.ndarray:
    """Vectors measured by a device (acceleration, rotation rate), shape (n, 3), in ``target`` axes."""
    t = device_transform(cfg, device_id, target)
    if t["rotation"] is None:
        need = [m for m in t["missing"] if not m.endswith("position_m")]
        raise FrameUnknown(f"cannot turn {device_id} into {target} axes; not yet in the configuration: {', '.join(need)}")
    return np.asarray(xyz, dtype=float) @ t["rotation"].T


def validate_frames(cfg: dict) -> list[str]:
    """Problems that are errors (bad axis maps, unknown frames). Missing values are not errors."""
    problems = []
    frames = cfg.get("frames", {})
    for name, spec in frames.items():
        if spec.get("parent") is not None and spec["parent"] not in frames:
            problems.append(f"frame '{name}': unknown parent '{spec['parent']}'")
    for dev_id, dev in cfg.get("devices", {}).items():
        mount = dev.get("mount")
        if not mount:
            continue
        if mount.get("frame", "case") not in frames:
            problems.append(f"device '{dev_id}': mount frame '{mount.get('frame', 'case')}' is not defined")
        if mount.get("axes"):
            try:
                axes_matrix(mount["axes"])
            except ValueError as exc:
                problems.append(f"device '{dev_id}': {exc}")
    return problems


def placement_table(cfg: dict):
    """One row per device with a mount: where it is, which way it points, and what is still missing."""
    import pandas as pd

    rows = []
    for dev_id, dev in cfg["devices"].items():
        mount = dev.get("mount")
        if not mount:
            continue
        has_platform = "platform" in cfg.get("frames", {})
        t = device_transform(cfg, dev_id, "platform" if has_platform else mount.get("frame", "case"))
        axes = mount.get("axes")
        rows.append({"device": dev_id, "on": mount.get("on", ""), "frame": mount.get("frame", "case"),
                     "position_m": mount.get("position_m"),
                     "axes": ", ".join(f"{k}→{axes[k]}" for k in "xyz") if axes else None,
                     "look_at_m": mount.get("look_at_m"),
                     "platform_axes_known": t["rotation"] is not None,
                     "platform_position_known": t["position_m"] is not None,
                     "missing": "; ".join(t["missing"]), "basis": mount.get("basis", "")})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------

_FONT = "font-family='Segoe UI, Helvetica, Arial, sans-serif'"
_KIND_COLORS = {"accelerometer": "#d1495b", "imu": "#1f8a7d", "microphone": "#7b5ea7", "camera": "#3a6ea5",
                "temperature": "#b7791f"}


def _t(x, y, s, size=10.5, fill="#1b1f24", anchor="start", weight="normal"):
    return (f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' fill='{fill}' text-anchor='{anchor}' "
            f"font-weight='{weight}' {_FONT}>{escape(str(s))}</text>")


def layout_svg(cfg: dict, lib, frame: str = "case", scale: float | None = None) -> str:
    """Two views of a frame's box (from above, and from its left side) with every placed device marked.

    Needs ``frames.<frame>.size_m``. Devices without a position are listed below the views.
    """
    spec = cfg["frames"][frame]
    size = spec.get("size_m")
    if not size or None in size:
        return (f"<svg xmlns='http://www.w3.org/2000/svg' width='620' height='40'><rect width='100%' height='100%' "
                f"fill='#fff'/>{_t(10, 24, f'frames.{frame}.size_m is not set: no drawing')}</svg>")
    sx, sy, sz = size
    scale = scale or 300 / max(sx, sy, sz)
    pad, gap, top = 70, 150, 70
    w_top, h_top = sx * scale, sy * scale            # view from above: x to the right, y up the page
    w_side, h_side = sx * scale, sz * scale          # view from the left side: x to the right, z up the page
    width = pad + w_top + gap + w_side + pad + 60
    placed, unplaced = [], []
    for dev_id, dev in cfg["devices"].items():
        mount = dev.get("mount")
        if not mount or mount.get("frame", "case") != frame:
            continue
        kind = lib.part(dev["part"])["kind"]
        if mount.get("position_m") is None or None in mount["position_m"]:
            unplaced.append(dev_id)
        else:
            placed.append((dev_id, kind, mount))
    box_h = max(h_top, h_side)
    legend_y = top + box_h + 46
    height = legend_y + 18 * (len(placed) + 1) + (30 if unplaced else 0) + 20
    body = ["<rect width='100%' height='100%' fill='#ffffff'/>",
            _t(pad, 24, f"{frame}: sensor and camera positions", 14, weight="bold"),
            _t(pad, 42, spec.get("axes", ""), 10.5, "#5b6570")]
    x0, y0 = pad, top + h_top                         # origin of the top view (bottom left on the page)
    x1, y1 = pad + w_top + gap, top + h_side
    for (ox, oy, w, h, title, up) in ((x0, y0, w_top, h_top, "from above", "y"), (x1, y1, w_side, h_side, "from the left side", "z")):
        body.append(f"<rect x='{ox}' y='{oy - h}' width='{w}' height='{h}' fill='#f3f5f8' stroke='#8b95a1'/>")
        body.append(_t(ox, oy - h - 8, title, 11, "#5b6570"))
        body.append(f"<line x1='{ox}' y1='{oy}' x2='{ox + 46}' y2='{oy}' stroke='#1b1f24' stroke-width='2'/>")
        body.append(f"<line x1='{ox}' y1='{oy}' x2='{ox}' y2='{oy - 46}' stroke='#1b1f24' stroke-width='2'/>")
        body.append(_t(ox + 50, oy + 4, "x", 11, weight="bold"))
        body.append(_t(ox - 4, oy - 50, up, 11, anchor="end", weight="bold"))
        body.append(f"<circle cx='{ox}' cy='{oy}' r='3.5' fill='#1b1f24'/>")
    body.append(_t(x0, y0 + 16, f"origin: {spec.get('origin', '')}"[:70], 10, "#5b6570"))
    for n, (dev_id, kind, mount) in enumerate(placed, start=1):
        px, py, pz = mount["position_m"]
        col = _KIND_COLORS.get(kind, "#52606d")
        for cx, cy in ((x0 + px * scale, y0 - py * scale), (x1 + px * scale, y1 - pz * scale)):
            body.append(f"<circle cx='{cx:.1f}' cy='{cy:.1f}' r='9' fill='{col}'/>")
            body.append(_t(cx, cy + 3.8, n, 10.5, "#ffffff", "middle", "bold"))
        look = mount.get("look_at_m")
        if look and None not in look:
            for (ax, ay), (bx, by) in (((x0 + px * scale, y0 - py * scale), (x0 + look[0] * scale, y0 - look[1] * scale)),
                                       ((x1 + px * scale, y1 - pz * scale), (x1 + look[0] * scale, y1 - look[2] * scale))):
                body.append(f"<line x1='{ax:.1f}' y1='{ay:.1f}' x2='{bx:.1f}' y2='{by:.1f}' stroke='{col}' "
                            f"stroke-width='1.5' stroke-dasharray='5 4'/>")
        axes = mount.get("axes")
        axes_text = "axes " + ", ".join(f"{k}→{axes[k]}" for k in "xyz") if axes else ("looks at " + str(look) if look else "axes not recorded")
        ly = legend_y + 18 * n
        body.append(f"<circle cx='{pad + 8}' cy='{ly - 4}' r='8' fill='{col}'/>")
        body.append(_t(pad + 8, ly - 0.3, n, 10, "#ffffff", "middle", "bold"))
        body.append(_t(pad + 24, ly, f"{dev_id} ({kind}) on {mount.get('on', '?')}: at {mount['position_m']} m, {axes_text}"))
    if unplaced:
        body.append(_t(pad, legend_y + 18 * (len(placed) + 1) + 12, "no position yet: " + ", ".join(unplaced), 10.5, "#b42318"))
    return (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width:.0f} {height:.0f}' width='{width:.0f}' "
            f"height='{height:.0f}' style='max-width:100%;height:auto'>" + "".join(body) + "</svg>")
