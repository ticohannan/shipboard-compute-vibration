# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Camera checks: is the picture bright and sharp enough, and are the AprilTags found?

Needs OpenCV 4.7 or later (``opencv-python``), whose ArUco detector reads AprilTag families.
"""

from __future__ import annotations

import threading
import time

import numpy as np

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


def detect_tags(frame: np.ndarray, family: str = "tag36h11") -> list[dict]:
    """AprilTags in a frame: id, corner pixels, centre and mean side length in pixels."""
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[family]))
    detector = cv2.aruco.ArucoDetector(dictionary, cv2.aruco.DetectorParameters())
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


def grab(index: int = 0, width: int | None = None, height: int | None = None, warmup_frames: int = 5):
    """One frame from a local camera (Windows: DirectShow index)."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(index)
    try:
        if width:
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
        if height:
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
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
    """

    def __init__(self, source=0, name: str = "cam_0", width: int | None = None, height: int | None = None,
                 fps: float = 30.0, tags_every: int = 3, family: str = "tag36h11", record_to=None, on_tags=None,
                 jpeg_quality: int = 75):
        self.source, self.name, self.width, self.height, self.fps = source, name, width, height, fps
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
                utc_ns = time.time_ns()
                self.error = None
                if self.record_to:
                    if writer is None:
                        h, w = frame.shape[:2]
                        writer = cv2.VideoWriter(str(self.record_to) + ".avi", cv2.VideoWriter_fourcc(*"MJPG"),
                                                 self.fps, (w, h), frame.ndim == 3)
                        log = open(str(self.record_to) + "_frames.csv", "w", encoding="utf-8")
                        log.write("frame,utc_ns\n")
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

def detect_video(video, frames_csv=None, family: str = "tag36h11", every: int = 1):
    """Find the tags in every ``every``-th frame of a recording. One row per tag and frame: frame number,
    the frame's time (``utc_ns`` from ``<camera>_frames.csv``, written by ``CameraFeed``), tag id, centre
    and mean side length in pixels."""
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
                for tag in detect_tags(frame, family):
                    rows.append({"frame": k, "utc_ns": times.get(k, 0), "tag": tag["id"], "cx_px": tag["centre"][0],
                                 "cy_px": tag["centre"][1], "side_px": tag["side_px"]})
            k += 1
    finally:
        cap.release()
    return pd.DataFrame(rows, columns=["frame", "utc_ns", "tag", "cx_px", "cy_px", "side_px"])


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


def tag_table(raw, cfg: dict | None, camera_id: str):
    """Tag movement from the rows of ``detect_video``.

    For every tag: movement of its centre from its median position, in pixels (right, down); in
    millimetres where the tag's printed size is known, scaled by that tag's own median size in the
    picture; and along the axes of the frame the camera is mounted in (``d<axis>_<frame>_mm``) where the
    camera's position and viewing point are in the configuration. One camera sees movement across its
    view only: movement along the viewing direction is not in these columns. ``toward_camera_percent``
    is the tag's growth in the picture, which is that movement as a share of the distance to the tag.

    Sizes and names come from the camera's settings: ``tags: {"3": {"label": "gpu_end", "size_mm": 20}}``,
    or ``tag_size_mm`` for all tags of that camera.
    """
    dev = (cfg or {}).get("devices", {}).get(camera_id, {})
    settings, mount = dev.get("settings", {}), dev.get("mount") or {}
    named = {str(k): v for k, v in (settings.get("tags") or {}).items()}
    axes = camera_axes(mount)
    frame_name = mount.get("frame", "case")
    out = raw.copy()
    out["label"] = [named.get(str(t), {}).get("label", "") for t in out["tag"]]
    for col in ("dx_px", "dy_px", "dx_mm", "dy_mm", "toward_camera_percent"):
        out[col] = np.nan
    world = [f"d{a}_{frame_name}_mm" for a in "xyz"]
    for col in world:
        out[col] = np.nan
    for tag, rows in out.groupby("tag").groups.items():
        g = out.loc[rows]
        cx, cy, side = g["cx_px"].median(), g["cy_px"].median(), g["side_px"].median()
        dx, dy = g["cx_px"] - cx, g["cy_px"] - cy
        out.loc[rows, "dx_px"], out.loc[rows, "dy_px"] = dx, dy
        out.loc[rows, "toward_camera_percent"] = 100.0 * (g["side_px"] / side - 1.0) if side else np.nan
        size_mm = named.get(str(tag), {}).get("size_mm", settings.get("tag_size_mm"))
        if size_mm and side:
            mm = float(size_mm) / side
            out.loc[rows, "dx_mm"], out.loc[rows, "dy_mm"] = dx * mm, dy * mm
            if axes is not None:
                moved = np.outer(dx * mm, axes[0]) + np.outer(dy * mm, axes[1])
                for k, col in enumerate(world):
                    out.loc[rows, col] = moved[:, k]
    return out
