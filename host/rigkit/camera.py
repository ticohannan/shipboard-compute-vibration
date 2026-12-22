# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Camera checks: is the picture bright and sharp enough, and are the AprilTags found?

Needs OpenCV 4.7 or later (``opencv-python``), whose ArUco detector reads AprilTag families.
"""

from __future__ import annotations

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
