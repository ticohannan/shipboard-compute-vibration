# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Cameras: is the picture bright and sharp enough, are the AprilTags found, and where are they?

``assess`` grades one picture. ``CameraFeed`` reads a camera in the background, with its exposure and
gain held fixed where the configuration says so, and records. ``detect_video`` and ``tag_table`` turn a
recording into tag positions: in millimetres from each tag's printed size, with the lens's distortion
taken out where the camera has a lens calibration (``rigkit.lenscal``), and with the camera's own
shaking removed where tags on something fixed are named as references.

Needs OpenCV 4.7 or later (``opencv-python``), whose ArUco detector reads AprilTag families.
"""

from __future__ import annotations

import threading
import time

import numpy as np

from . import clocks

_FAMILIES = {"tag36h11": "DICT_APRILTAG_36h11", "tag25h9": "DICT_APRILTAG_25h9",
             "tag16h5": "DICT_APRILTAG_16h5", "tag36h10": "DICT_APRILTAG_36h10"}


def _cv2():
    import cv2

    return cv2


def to_gray(frame: np.ndarray) -> np.ndarray:
    return frame if frame.ndim == 2 else _cv2().cvtColor(frame, _cv2().COLOR_BGR2GRAY)


def frame_metrics(frame: np.ndarray) -> dict:
    """Brightness, clipping and sharpness of one 8-bit frame."""
    gray = to_gray(frame)
    lap = _cv2().Laplacian(gray, _cv2().CV_64F)
    return {"mean": float(gray.mean()), "p01": float(np.percentile(gray, 1)), "p99": float(np.percentile(gray, 99)),
            "dark_fraction": float((gray <= 10).mean()), "saturated_fraction": float((gray >= 250).mean()),
            "contrast": float(np.percentile(gray, 99) - np.percentile(gray, 1)), "sharpness": float(lap.var())}


def detect_tags(frame: np.ndarray, family: str = "tag36h11", refine: bool = False) -> list[dict]:
    """AprilTags in a frame: id, corner pixels (top left, top right, bottom right, bottom left of the tag),
    centre and mean side length in pixels. ``refine`` places the corners to a fraction of a pixel, which
    costs time and is worth it where distances are worked out from them."""
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[family]))
    params = cv2.aruco.DetectorParameters()
    if refine:
        params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = cv2.aruco.ArucoDetector(dictionary, params)
    corners, ids, _ = detector.detectMarkers(to_gray(frame))
    tags = []
    for c, i in zip(corners, [] if ids is None else ids.flatten()):
        pts = c.reshape(4, 2)
        side = float(np.mean(np.linalg.norm(pts - np.roll(pts, 1, axis=0), axis=1)))
        tags.append({"id": int(i), "corners": pts.tolist(), "centre": pts.mean(axis=0).tolist(), "side_px": side})
    return sorted(tags, key=lambda t: t["id"])


def make_tag(tag_id: int, side_px: int = 120, family: str = "tag36h11") -> np.ndarray:
    """Tag image for printing or for tests."""
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[family]))
    return cv2.aruco.generateImageMarker(dictionary, tag_id, side_px)


def assess(frame: np.ndarray, expected_ids=(), family: str = "tag36h11", min_side_px: float = 40,
           mean_range=(50, 200), max_saturated=0.05, max_dark=0.30) -> dict:
    """Verdict for one camera frame. All limits are assumed starting values; tune them on the real case."""
    m = frame_metrics(frame)
    tags = detect_tags(frame, family)
    found = {t["id"] for t in tags}
    problems = []
    if m["mean"] < mean_range[0]:
        problems.append(f"too dark (mean {m['mean']:.0f}, want {mean_range[0]} or more): add light or raise exposure")
    if m["mean"] > mean_range[1]:
        problems.append(f"too bright (mean {m['mean']:.0f}, want {mean_range[1]} or less)")
    if m["saturated_fraction"] > max_saturated:
        problems.append(f"{100 * m['saturated_fraction']:.1f} % of pixels saturated: glare or exposure too long")
    if m["dark_fraction"] > max_dark:
        problems.append(f"{100 * m['dark_fraction']:.0f} % of pixels near black")
    missing = sorted(set(expected_ids) - found)
    if missing:
        problems.append(f"tags not found: {missing}")
    if not expected_ids and not tags:
        problems.append("no tags found")
    small = [t["id"] for t in tags if t["side_px"] < min_side_px]
    if small:
        problems.append(f"tags smaller than {min_side_px} px: {small}; move the camera closer or print larger tags")
    return {"ok": not problems, "problems": problems, "metrics": m, "tags": tags}


# ---- camera settings: held fixed, and written down ---------------------------------------------------------

# setting in the configuration -> OpenCV property. What the numbers mean depends on the camera's driver
# (exposure is a power of two in seconds under DirectShow and a count of 0.1 ms steps under V4L2, assumed
# from OpenCV's behaviour, not tried on a camera): set a value, then look at what the camera reports.
_PROPERTIES = {"exposure": "CAP_PROP_EXPOSURE", "gain": "CAP_PROP_GAIN", "brightness": "CAP_PROP_BRIGHTNESS",
               "wb_temperature": "CAP_PROP_WB_TEMPERATURE", "focus": "CAP_PROP_FOCUS", "auto_wb": "CAP_PROP_AUTO_WB",
               "autofocus": "CAP_PROP_AUTOFOCUS", "width": "CAP_PROP_FRAME_WIDTH", "height": "CAP_PROP_FRAME_HEIGHT",
               "fps": "CAP_PROP_FPS"}
_AUTO_EXPOSURE = {"V4L2": (1, 3)}       # driver -> (value for manual, value for automatic); others: (0.25, 0.75), assumed


def apply_settings(cap, settings: dict | None) -> dict:
    """Set a camera as the configuration's ``settings`` say and return what the camera then reports.

    Used keys: ``width``, ``height``, ``fps``, ``fourcc`` (for example "MJPG"), ``auto_exposure`` (false
    holds the exposure fixed), ``exposure``, ``gain``, ``brightness``, ``auto_wb``, ``wb_temperature``,
    ``autofocus``, ``focus``. Keys that are absent or None are left as the camera has them. Automatic
    exposure is switched off before the exposure is set. Not every camera takes every setting: compare
    with ``settings_problems``.
    """
    cv2 = _cv2()
    s = settings or {}
    if s.get("fourcc"):
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*str(s["fourcc"])[:4]))
    for key in ("width", "height", "fps"):
        if s.get(key):
            cap.set(getattr(cv2, _PROPERTIES[key]), float(s[key]))
    if s.get("auto_exposure") is not None:
        manual, auto = _AUTO_EXPOSURE.get(_backend(cap), (0.25, 0.75))
        cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, float(s.get("auto_exposure_value", auto if s["auto_exposure"] else manual)))
    for key in ("auto_wb", "autofocus"):
        if s.get(key) is not None:
            cap.set(getattr(cv2, _PROPERTIES[key]), 1.0 if s[key] else 0.0)
    for key in ("exposure", "gain", "brightness", "wb_temperature", "focus"):
        if s.get(key) is not None:
            cap.set(getattr(cv2, _PROPERTIES[key]), float(s[key]))
    return read_settings(cap)


def _backend(cap) -> str:
    try:
        return str(cap.getBackendName())
    except Exception:
        return ""


def read_settings(cap) -> dict:
    """What a camera reports about itself: the properties of ``apply_settings`` plus ``auto_exposure_value``
    (the driver's own number) and ``backend``."""
    cv2 = _cv2()
    out = {key: float(cap.get(getattr(cv2, name))) for key, name in _PROPERTIES.items()}
    out["auto_exposure_value"] = float(cap.get(cv2.CAP_PROP_AUTO_EXPOSURE))
    code = int(cap.get(cv2.CAP_PROP_FOURCC))
    out["fourcc"] = "".join(chr((code >> 8 * k) & 0xFF) for k in range(4)).strip("\x00 ")
    out["backend"] = _backend(cap)
    return out


def settings_problems(requested: dict | None, reported: dict | None) -> list[str]:
    """Settings the camera did not take: asked for one value, reports another."""
    problems = []
    for key in ("width", "height", "fps", "exposure", "gain", "brightness", "wb_temperature", "focus"):
        want, got = (requested or {}).get(key), (reported or {}).get(key)
        if want is not None and got is not None and abs(float(got) - float(want)) > max(0.02 * abs(float(want)), 0.51):
            problems.append(f"{key}: asked for {want:g}, the camera reports {got:g}")
    if (requested or {}).get("auto_exposure") is False and (reported or {}).get("exposure") is not None \
            and (requested or {}).get("exposure") is None:
        problems.append("automatic exposure is switched off but no exposure is set: the camera keeps whatever it had")
    return problems


def settings_report(index: int = 0, settings: dict | None = None):
    """Open a camera, apply the settings, and list what was asked for beside what the camera reports:
    one row per setting, ``taken`` false where the two differ. For checking, before a run, that the
    exposure and gain really are held."""
    import pandas as pd

    cv2 = _cv2()
    cap = cv2.VideoCapture(index)
    try:
        reported = apply_settings(cap, settings)
    finally:
        cap.release()
    rows = []
    for key, got in reported.items():
        want = (settings or {}).get(key)
        same = want is None or isinstance(got, str) or abs(float(got) - float(want)) <= max(0.02 * abs(float(want)), 0.51)
        rows.append({"setting": key, "asked": want, "reported": got, "taken": bool(same if not isinstance(got, str) else want in (None, got))})
    return pd.DataFrame(rows)


def video_size(video) -> tuple[int, int] | None:
    """A recording's (width, height) in pixels, or None when it cannot be opened."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(str(video))
    try:
        size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    finally:
        cap.release()
    return size if size[0] and size[1] else None


def grab(index: int = 0, width: int | None = None, height: int | None = None, warmup_frames: int = 5,
         settings: dict | None = None):
    """One frame from a local camera (Windows: DirectShow index). ``settings`` as for ``apply_settings``."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(index)
    try:
        if width:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        if height:
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
        if settings:
            apply_settings(cap, settings)
        frame = None
        for _ in range(warmup_frames):
            ok, frame = cap.read()
            if not ok:
                raise IOError(f"camera {index} gave no frame")
        return frame
    finally:
        cap.release()


def track_displacement(frames, family: str = "tag36h11") -> dict:
    """Tag centre positions over a sequence of frames, relative to the first frame, in pixels."""
    tracks: dict[int, list] = {}
    for k, frame in enumerate(frames):
        for t in detect_tags(frame, family):
            tracks.setdefault(t["id"], []).append((k, *t["centre"]))
    out = {}
    for tag_id, pts in tracks.items():
        arr = np.array(pts, dtype=float)
        out[tag_id] = {"frame": arr[:, 0].astype(int), "dx_px": arr[:, 1] - arr[0, 1], "dy_px": arr[:, 2] - arr[0, 2]}
    return out


def practice_frame(t: float, width: int = 640, height: int = 360) -> np.ndarray:
    """A synthetic frame for practice mode: two tags, one swaying slowly. Marked SIMULATED in the picture."""
    cv2 = _cv2()
    img = np.full((height, width), 110, np.uint8)
    for k, (x, y) in enumerate([(90, 110), (380, 120)]):
        x += int(18 * np.sin(2 * np.pi * 0.3 * t)) if k else 0
        img[y:y + 120, x:x + 120] = np.where(make_tag(k, 120) > 127, 215, 35)
    cv2.putText(img, "SIMULATED", (10, height - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 255, 2)
    return img


class CameraFeed:
    """Keeps reading one camera in the background: newest picture as JPEG, tag positions, optional recording.

    ``source`` is a camera index, or a function ``source(seconds since start) -> frame`` (practice mode).
    With ``record_to`` (a path without extension) every frame goes into ``<path>.avi`` (Motion JPEG) and
    one line per frame into ``<path>_frames.csv``: frame number and the computer's UTC time in ns when
    the frame was read. That time includes the camera's and USB's delay (not measured).
    ``on_tags(t_utc_s, tags)`` is called for every frame in which tags were looked for.
    ``settings`` (the camera's settings from the configuration) are applied when the camera is opened
    (``apply_settings``: exposure and gain held fixed where given); what the camera then reports is kept
    in ``reported`` and, with a recording, written to ``<path>_camera.json`` beside what was asked for.
    """

    def __init__(self, source=0, name: str = "cam_0", width: int | None = None, height: int | None = None,
                 fps: float = 30.0, tags_every: int = 3, family: str = "tag36h11", record_to=None, on_tags=None,
                 jpeg_quality: int = 75, settings: dict | None = None):
        self.source, self.name, self.width, self.height, self.fps = source, name, width, height, fps
        self.settings, self.reported = dict(settings or {}), {}
        self.tags_every, self.family, self.record_to, self.on_tags = tags_every, family, record_to, on_tags
        self.jpeg_quality = jpeg_quality
        self.frames = 0
        self.error: str | None = None
        self.tags: list[dict] = []
        self._jpeg: bytes | None = None
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "CameraFeed":
        if not (self._thread and self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name=f"rigkit-{self.name}", daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def jpeg(self, after: int = -1, timeout: float = 2.0) -> tuple[int, bytes | None]:
        """(frame number, JPEG bytes) of the newest frame, waiting for one newer than ``after``."""
        with self._cond:
            self._cond.wait_for(lambda: self.frames > after or self._stop.is_set(), timeout)
            return self.frames, self._jpeg

    def _loop(self) -> None:
        cv2 = _cv2()
        cap = writer = log = None
        t0 = time.monotonic()
        try:
            if not callable(self.source):
                cap = cv2.VideoCapture(self.source)
                if self.width:
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                if self.height:
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                cap.set(cv2.CAP_PROP_FPS, self.fps)
                self.reported = apply_settings(cap, self.settings)
            while not self._stop.is_set():
                if cap is None:
                    frame = self.source(time.monotonic() - t0)
                    self._stop.wait(1.0 / self.fps)
                else:
                    ok, frame = cap.read()
                    if not ok:
                        self.error = "camera gave no frame"
                        self._stop.wait(0.5)
                        continue
                utc_ns = clocks.time_ns()
                self.error = None
                if self.record_to:
                    if writer is None:
                        h, w = frame.shape[:2]
                        writer = cv2.VideoWriter(str(self.record_to) + ".avi", cv2.VideoWriter_fourcc(*"MJPG"),
                                                 self.fps, (w, h), frame.ndim == 3)
                        log = open(str(self.record_to) + "_frames.csv", "w", encoding="utf-8")
                        log.write("frame,utc_ns\n")
                        import json

                        with open(str(self.record_to) + "_camera.json", "w", encoding="utf-8") as f:
                            json.dump({"camera": self.name, "frame": [w, h], "simulated": cap is None,
                                       "requested": self.settings, "reported": self.reported,
                                       "not_taken": settings_problems(self.settings, self.reported)}, f, indent=1)
                    writer.write(frame)
                    log.write(f"{self.frames},{utc_ns}\n")
                if self.tags_every and self.frames % self.tags_every == 0:
                    self.tags = detect_tags(frame, self.family)
                    if self.on_tags:
                        self.on_tags(utc_ns / 1e9, self.tags)
                shown = frame if frame.ndim == 3 else cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
                if self.tags_every:
                    shown = shown.copy()
                    for tag in self.tags:
                        pts = np.array(tag["corners"], dtype=np.int32).reshape(-1, 1, 2)
                        cv2.polylines(shown, [pts], True, (237, 140, 51), 2)
                        cv2.putText(shown, str(tag["id"]), tuple(int(v) for v in tag["centre"]),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (237, 140, 51), 2)
                ok, buf = cv2.imencode(".jpg", shown, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
                with self._cond:
                    if ok:
                        self._jpeg = buf.tobytes()
                    self.frames += 1
                    self._cond.notify_all()
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            if cap is not None:
                cap.release()
            if writer is not None:
                writer.release()
            if log is not None:
                log.close()
            with self._cond:
                self._cond.notify_all()


# ---- tag positions from recorded video: the small version of a camera's record --------------------------

CORNERS = [f"{axis}{k}_px" for k in range(4) for axis in "xy"]      # x0_px, y0_px ... y3_px: the tag's four corners


def detect_video(video, frames_csv=None, family: str = "tag36h11", every: int = 1, refine: bool = True):
    """Find the tags in every ``every``-th frame of a recording. One row per tag and frame: frame number,
    the frame's time (``utc_ns`` from ``<camera>_frames.csv``, written by ``CameraFeed``), tag id, centre
    and mean side length in pixels, and the four corners (``x0_px``, ``y0_px`` ... ``y3_px``: top left,
    top right, bottom right, bottom left of the tag), placed to a fraction of a pixel unless ``refine``
    is off."""
    import pandas as pd

    cv2 = _cv2()
    times = {}
    if frames_csv is not None:
        listed = pd.read_csv(frames_csv)
        times = dict(zip(listed["frame"].astype(int), listed["utc_ns"].astype("int64")))
    cap = cv2.VideoCapture(str(video))
    rows, k = [], 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if k % every == 0:
                for tag in detect_tags(frame, family, refine=refine):
                    rows.append({"frame": k, "utc_ns": times.get(k, 0), "tag": tag["id"], "cx_px": tag["centre"][0],
                                 "cy_px": tag["centre"][1], "side_px": tag["side_px"],
                                 **dict(zip(CORNERS, np.asarray(tag["corners"], dtype=float).ravel()))})
            k += 1
    finally:
        cap.release()
    return pd.DataFrame(rows, columns=["frame", "utc_ns", "tag", "cx_px", "cy_px", "side_px", *CORNERS])


def camera_axes(mount: dict | None):
    """Unit vectors of the picture's right and down directions and of the viewing direction, in the axes
    of the frame the camera is mounted in. Needs the mount's ``position_m`` and ``look_at_m``; ``up``
    (default +z of that frame) says which way the top of the picture points. None when not known."""
    if not mount or mount.get("position_m") is None or mount.get("look_at_m") is None:
        return None
    forward = np.asarray(mount["look_at_m"], dtype=float) - np.asarray(mount["position_m"], dtype=float)
    up = np.asarray(mount.get("up") or [0, 0, 1], dtype=float)
    right = np.cross(forward, up)
    if np.linalg.norm(forward) < 1e-9 or np.linalg.norm(right) < 1e-9:
        return None
    forward, right = forward / np.linalg.norm(forward), right / np.linalg.norm(right)
    return right, np.cross(forward, right), forward


def _rigid(ref_now: np.ndarray, ref_rest: np.ndarray):
    """Rotation and shift that carry the references' rest positions onto where they are seen now (least
    squares). With fewer than three references, or three in a line, a shift alone."""
    shift = (ref_now - ref_rest).mean(axis=0)
    if len(ref_now) < 3:
        return np.eye(3), shift
    a, b = ref_rest - ref_rest.mean(axis=0), ref_now - ref_now.mean(axis=0)
    if np.linalg.matrix_rank(a, tol=1e-6 * max(np.abs(a).max(), 1e-9)) < 2:
        return np.eye(3), shift
    u, _, vt = np.linalg.svd(a.T @ b)
    turn = vt.T @ np.diag([1.0, 1.0, np.sign(np.linalg.det(vt.T @ u.T))]) @ u.T
    return turn, ref_now.mean(axis=0) - turn @ ref_rest.mean(axis=0)


def tag_table(raw, cfg: dict | None, camera_id: str, frame_size=None):
    """Tag movement from the rows of ``detect_video``.

    For every tag: movement of its centre from its median position, in pixels (right, down); in
    millimetres where the tag's printed size is known; and along the axes of the frame the camera is
    mounted in (``d<axis>_<frame>_mm``) where the camera's position and viewing point are in the
    configuration. ``toward_camera_percent`` is the tag's growth in the picture.

    How the millimetres are worked out depends on what is known about the camera (``method`` column):

    ``pose``           the camera has a lens calibration (``lenscal``) made at this picture size, and the
                       rows hold the tags' corners. Each tag's place in front of the camera is worked out
                       from its four corners with the lens's distortion taken out: ``x_mm`` (right),
                       ``y_mm`` (down), ``z_mm`` (away from the camera), and the movements ``dx_mm``,
                       ``dy_mm``, ``dz_mm``. ``xu_px``, ``yu_px`` are the centre as a lens without
                       distortion would show it. The distance is the least certain of the three.
    ``picture scale``  otherwise: pixels times (printed size / the tag's own median size in the picture).
                       Right for small movements near the tag and across the view only; a wide lens
                       makes it wrong towards the edges, and movement along the view is not in it.

    Where the rows hold the corners, ``turn_deg`` is how far the tag has turned in the picture from its
    median attitude (clockwise as the picture is seen), from straightened corners where the lens is known.

    Tags named in the camera's ``reference_tags`` are on something that counts as fixed (the case's own
    structure). What they appear to do is the camera's own movement, and it is taken out of every other
    tag, frame by frame: with one or two references as a shift, with three or more that are not in a line
    as a shift and a rotation (method ``pose``), or as a shift in pixels (``picture scale``).
    ``camera_moved_mm`` (or ``camera_moved_px``) says how far the references appeared to move in that
    frame. A frame in which no reference was found has no movement values. The references' own rows
    keep their apparent movement and have ``reference`` true.

    Sizes and names come from the camera's settings: ``tags: {"3": {"label": "gpu_end", "size_mm": 20}}``,
    or ``tag_size_mm`` for all tags of that camera. ``frame_size`` is the recording's (width, height);
    without it the camera's settings are taken to say it. A lens calibrated at another size is not used.
    """
    from . import lenscal

    dev = (cfg or {}).get("devices", {}).get(camera_id, {})
    settings, mount = dev.get("settings", {}), dev.get("mount") or {}
    named = {str(k): v for k, v in (settings.get("tags") or {}).items()}
    references = {int(t) for t in settings.get("reference_tags") or []}
    axes = camera_axes(mount)
    frame_name = mount.get("frame", "case")
    lens = lenscal.lens_of(cfg, camera_id, frame_size or (settings.get("width"), settings.get("height")))
    have_corners = all(c in raw.columns for c in CORNERS) and len(raw) and raw[CORNERS].notna().all().all()
    out = raw.copy()
    out["label"] = [named.get(str(t), {}).get("label", "") for t in out["tag"]]
    out["reference"] = [int(t) in references for t in out["tag"]]
    world = [f"d{a}_{frame_name}_mm" for a in "xyz"]
    for col in ("dx_px", "dy_px", "dx_mm", "dy_mm", "dz_mm", "toward_camera_percent", "xu_px", "yu_px", "x_mm", "y_mm", "z_mm",
                "turn_deg", "camera_moved_mm", "camera_moved_px", *world):
        out[col] = np.nan
    out["method"] = ""
    posed: dict = {}                    # tag -> rows with a pose
    for tag, rows in out.groupby("tag").groups.items():
        g = out.loc[rows]
        cx, cy, side = g["cx_px"].median(), g["cy_px"].median(), g["side_px"].median()
        out.loc[rows, "dx_px"], out.loc[rows, "dy_px"] = g["cx_px"] - cx, g["cy_px"] - cy
        out.loc[rows, "toward_camera_percent"] = 100.0 * (g["side_px"] / side - 1.0) if side else np.nan
        size_mm = named.get(str(tag), {}).get("size_mm", settings.get("tag_size_mm"))
        if have_corners:
            corners = g[CORNERS].to_numpy(dtype=float).reshape(-1, 4, 2)
            straight = corners if lens is None else lenscal.straighten(lens, corners.reshape(-1, 2)).reshape(-1, 4, 2)
            if lens is not None:
                out.loc[rows, "xu_px"], out.loc[rows, "yu_px"] = straight[:, :, 0].mean(axis=1), straight[:, :, 1].mean(axis=1)
            top = (straight[:, 1] + straight[:, 2]) - (straight[:, 0] + straight[:, 3])       # the tag's own "right" in the picture
            attitude = np.arctan2(top[:, 1], top[:, 0])
            rest = np.arctan2(np.median(np.sin(attitude)), np.median(np.cos(attitude)))
            out.loc[rows, "turn_deg"] = np.degrees((attitude - rest + np.pi) % (2 * np.pi) - np.pi)
            if lens is not None and size_mm:
                places = [lenscal.tag_pose(lens, c, float(size_mm)) for c in corners]
                xyz = np.array([p[0] if p is not None else [np.nan] * 3 for p in places])
                out.loc[rows, ["x_mm", "y_mm", "z_mm"]] = xyz
                out.loc[rows, "method"] = "pose"
                posed[tag] = rows
        if size_mm and side and tag not in posed:
            out.loc[rows, "method"] = "picture scale"
    # ---- the camera's own movement, from the reference tags ----
    ref_rows = out[out["reference"]]
    problems = []
    for method, moved_col in (("pose", "camera_moved_mm"), ("picture scale", "camera_moved_px")):
        rows = out.index[out["method"] == "pose"] if method == "pose" else out.index[out["method"] != "pose"]
        if not len(rows):
            continue
        cols = ["x_mm", "y_mm", "z_mm"] if method == "pose" else ["cx_px", "cy_px"]
        refs = ref_rows[ref_rows["method"] == method] if method == "pose" else ref_rows
        use_refs = bool(references) and len(refs) > 0
        if references and not use_refs:
            problems.append("no reference tag was found" if not len(ref_rows) else
                            "the reference tags have no printed size, so the camera's own movement is not taken out of "
                            "the tags placed by pose")
        rest = {t: g[cols].median().to_numpy(dtype=float) for t, g in refs.groupby("tag")}
        place = out.loc[rows, cols].to_numpy(dtype=float)
        if use_refs:
            import pandas as pd

            ref_place = refs[cols].to_numpy(dtype=float)                       # the references as plain arrays, grouped once
            ref_rest = np.array([rest[t] for t in refs["tag"]])
            ref_at = pd.Series(np.arange(len(refs))).groupby(refs["frame"].to_numpy()).indices
            fixed = np.full_like(place, np.nan)
            moved = np.full(len(rows), np.nan)
            frames = out.loc[rows, "frame"].to_numpy()
            is_ref = out.loc[rows, "reference"].to_numpy()
            for f, pick in pd.Series(np.arange(len(rows))).groupby(frames).indices.items():     # each frame's rows, found once
                at = ref_at.get(f)
                if at is None or not np.isfinite(ref_place[at]).all():
                    continue
                now, still = ref_place[at], ref_rest[at]
                turn, shift = _rigid(now, still) if method == "pose" else (np.eye(2), (now - still).mean(axis=0))
                fixed[pick] = (place[pick] - shift) @ turn          # row vectors: the same as turn.T applied to each
                moved[pick] = float(np.linalg.norm((now - still).mean(axis=0)))
            fixed[is_ref] = place[is_ref]                            # a reference keeps what it appeared to do
            out.loc[rows, moved_col] = moved
            place = fixed
        for tag, g_rows in out.loc[rows].groupby("tag").groups.items():
            at = out.index.get_indexer(g_rows)
            mine = place[np.isin(rows, g_rows)]
            centre = np.nanmedian(mine, axis=0) if np.isfinite(mine).any() else np.zeros(mine.shape[1])
            delta = mine - centre
            if method == "pose":
                out.iloc[at, [out.columns.get_loc(c) for c in ("dx_mm", "dy_mm", "dz_mm")]] = delta
                if axes is not None:
                    out.iloc[at, [out.columns.get_loc(c) for c in world]] = delta @ np.array(axes)
            else:
                size_mm = named.get(str(tag), {}).get("size_mm", settings.get("tag_size_mm"))
                if use_refs:
                    out.iloc[at, [out.columns.get_loc(c) for c in ("dx_px", "dy_px")]] = delta
                if not size_mm or not out.loc[g_rows, "side_px"].median():
                    continue
                mm = float(size_mm) / out.loc[g_rows, "side_px"].median()
                out.iloc[at, [out.columns.get_loc(c) for c in ("dx_mm", "dy_mm")]] = delta * mm
                if axes is not None:
                    out.iloc[at, [out.columns.get_loc(c) for c in world]] = np.outer(delta[:, 0] * mm, axes[0]) + np.outer(delta[:, 1] * mm, axes[1])
    out.attrs["lens"] = None if lens is None else {k: lens[k] for k in ("model", "rms_px", "date") if k in lens}
    out.attrs["reference_tags"] = sorted(references)
    out.attrs["problems"] = problems
    return out


def video_brightness(video, frames_csv=None, fps: float | None = None, box=None):
    """How bright every frame of a recording is: ``t_s`` (as in ``video_tags``), ``frame`` and ``brightness``
    (mean grey level, 0 to 255) of the whole picture or of ``box`` (x0, y0, x1, y1 in pixels: where a sync
    LED sits). For finding a lamp's or an LED's flashes in a recording that belongs to no session."""
    import pandas as pd

    cv2 = _cv2()
    times = {}
    if frames_csv is not None:
        listed = pd.read_csv(frames_csv)
        times = dict(zip(listed["frame"].astype(int), listed["utc_ns"].astype("int64")))
    cap = cv2.VideoCapture(str(video))
    rate = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0)
    rows, k = [], 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            gray = to_gray(frame)
            part = gray if box is None else gray[int(box[1]):int(box[3]), int(box[0]):int(box[2])]
            rows.append({"frame": k, "utc_ns": times.get(k, 0), "brightness": float(part.mean())})
            k += 1
    finally:
        cap.release()
    out = pd.DataFrame(rows, columns=["frame", "utc_ns", "brightness"])
    out.insert(0, "t_s", (out["utc_ns"] - out["utc_ns"].min()) / 1e9 if frames_csv is not None else out["frame"] / rate)
    return out.drop(columns=["utc_ns"])


def one_tag(table, tag=None, camera: str | None = None):
    """One tag's track out of a tag table (``Dataset.tags()``, ``video_tags``), ready to hand to code that
    works on plain columns: ``t_s``, ``frame``, ``x_px``, ``y_px`` (the centre, as a lens without distortion
    would show it where the table has that, otherwise as the picture has it), ``turn_deg`` and whatever
    of ``x_mm``, ``y_mm``, ``z_mm``, ``dx_mm``, ``dy_mm``, ``dz_mm`` the table holds. Without ``tag``, the
    tag that moves most. ``attrs``: ``tag`` and ``straightened``."""
    import pandas as pd

    rows = table
    if camera is not None and "camera" in rows.columns:
        rows = rows[rows["camera"] == camera]
    if tag is not None:
        rows = rows[rows["tag"] == tag]
    elif len(rows):
        spread = rows.groupby("tag")["cx_px"].std().fillna(0) + rows.groupby("tag")["cy_px"].std().fillna(0)
        tag = spread.idxmax()
        rows = rows[rows["tag"] == tag]
    straight = len(rows) > 0 and "xu_px" in rows.columns and bool(rows["xu_px"].notna().all())
    out = pd.DataFrame({"t_s": rows["t_s"].to_numpy(dtype=float), "frame": rows["frame"].to_numpy(),
                        "x_px": rows["xu_px" if straight else "cx_px"].to_numpy(dtype=float),
                        "y_px": rows["yu_px" if straight else "cy_px"].to_numpy(dtype=float)})
    for col in ("turn_deg", "x_mm", "y_mm", "z_mm", "dx_mm", "dy_mm", "dz_mm"):
        if col in rows.columns and rows[col].notna().any():
            out[col] = rows[col].to_numpy(dtype=float)
    out.attrs.update({"tag": tag, "straightened": straight})
    return out


def video_tags(video, frames_csv=None, fps: float | None = None, lens: dict | None = None, tag_size_mm: float | None = None,
               reference_tags=(), family: str = "tag36h11", every: int = 1, name: str = "camera"):
    """Tag positions from one recording that belongs to no session: a camera on its own looking at a test
    piece. Returns the table of ``tag_table`` with ``camera`` and ``t_s`` (seconds from the first frame:
    from ``frames_csv`` where given, otherwise frame number / ``fps``). ``lens`` is a lens from
    ``lenscal.calibrate`` made at this recording's picture size."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(str(video))
    size = (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
    rate = float(fps or cap.get(cv2.CAP_PROP_FPS) or 30.0)
    cap.release()
    raw = detect_video(video, frames_csv, family=family, every=every)
    settings = {"width": size[0], "height": size[1], "tag_size_mm": tag_size_mm, "reference_tags": list(reference_tags)}
    cfg = {"devices": {name: {"settings": settings, "calibration": {"lens": lens} if lens else {}}}}
    table = tag_table(raw, cfg, name, frame_size=size)
    table.insert(0, "camera", name)
    t = (table["utc_ns"] - table["utc_ns"].min()) / 1e9 if frames_csv is not None else table["frame"] / rate
    table.insert(2, "t_s", t)
    return table

