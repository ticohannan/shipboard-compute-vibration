# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Lens calibration for the cameras: focal length, picture centre and distortion from a printed board.

A wide lens bends straight lines, more towards the edge of the picture, so a movement of so many
pixels is not the same distance everywhere. Calibrating the lens once per camera (and again after its
focus ring is touched) lets tag positions be worked out in millimetres wherever the tag is.

    board = lenscal.make_board()                              # 6 x 4 tags of 32 mm
    Path("board.svg").write_text(lenscal.board_svg(board))    # print at 100 %, measure the bar, glue it flat
    board = lenscal.make_board(tag_mm=31.8, gap_mm=7.95)      # the sizes as measured on the print
    views = lenscal.views_from_video("cam_0_board.avi", board)   # the board shown to the camera from all sides
    lens = lenscal.calibrate(views, (1280, 720))
    cfg = lenscal.to_config(cfg, "cam_0", lens, date="2027-01-05")

The board is a grid of AprilTags, found with the same detector as the tags in the case. Every tag is
known by its number, so a view counts even when part of the board is outside the picture, which is what
it takes to cover the corners of a wide lens.

Three lens models are fitted: ``pinhole`` (three radial and two tangential terms), ``rational`` (six
radial terms, for strong distortion) and ``fisheye`` (equidistant, for very wide lenses). ``calibrate``
keeps the simplest one whose error is within 15 % (assumed margin) of the best. The result is a plain
dict, stored under the camera's ``calibration`` in the configuration, where ``caltrack.history``
follows it from session to session.

Needs OpenCV (``opencv-python``). The limits in ``judge`` are assumed starting values.
"""

from __future__ import annotations

import numpy as np

from .camera import _FAMILIES, _cv2, to_gray

MODELS = ("fisheye", "pinhole", "rational")     # from the fewest terms to the most
MODEL_MARGIN = 1.15                             # assumed: a simpler model within this factor of the best error is kept
LIMITS = {"views_min": 10, "coverage_min": 0.6, "rms_px_max": 1.0}     # all assumed


# ---- the board ------------------------------------------------------------------------------------------

def make_board(cols: int = 6, rows: int = 4, tag_mm: float = 32.0, gap_mm: float = 8.0, first_id: int = 100,
               family: str = "tag36h11") -> dict:
    """A grid of AprilTags numbered row by row from ``first_id`` (100, so that the board's tags are not
    taken for tags in the case). Sizes are those of the printed sheet: measure them after printing."""
    return {"cols": int(cols), "rows": int(rows), "tag_mm": float(tag_mm), "gap_mm": float(gap_mm),
            "first_id": int(first_id), "family": family}


def board_size_mm(board: dict) -> tuple[float, float]:
    step = board["tag_mm"] + board["gap_mm"]
    return board["cols"] * step - board["gap_mm"], board["rows"] * step - board["gap_mm"]


def tag_corners_mm(board: dict, tag_id: int) -> np.ndarray | None:
    """The four corners of one tag on the board in millimetres (x to the right, y down, z = 0), in the
    order the detector gives them: top left, top right, bottom right, bottom left."""
    k = int(tag_id) - board["first_id"]
    if not 0 <= k < board["cols"] * board["rows"]:
        return None
    step, s = board["tag_mm"] + board["gap_mm"], board["tag_mm"]
    x, y = (k % board["cols"]) * step, (k // board["cols"]) * step
    return np.array([[x, y, 0], [x + s, y, 0], [x + s, y + s, 0], [x, y + s, 0]], dtype=np.float64)


def _cells(board: dict, tag_id: int) -> np.ndarray:
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[board["family"]]))
    return cv2.aruco.generateImageMarker(dictionary, int(tag_id), dictionary.markerSize + 2) > 127     # True: white cell


def board_image(board: dict, px_per_mm: float = 8.0, margin_mm: float | None = None) -> np.ndarray:
    """The board as a grey picture (for tests and for showing on a screen), white margin around it."""
    cv2 = _cv2()
    margin = board["gap_mm"] if margin_mm is None else margin_mm
    w_mm, h_mm = board_size_mm(board)
    img = np.full((int(round((h_mm + 2 * margin) * px_per_mm)), int(round((w_mm + 2 * margin) * px_per_mm))), 255, np.uint8)
    side = int(round(board["tag_mm"] * px_per_mm))
    for k in range(board["cols"] * board["rows"]):
        corner = tag_corners_mm(board, board["first_id"] + k)[0]
        x0, y0 = (int(round((corner[0] + margin) * px_per_mm)), int(round((corner[1] + margin) * px_per_mm)))
        cells = _cells(board, board["first_id"] + k).astype(np.uint8) * 255
        img[y0:y0 + side, x0:x0 + side] = cv2.resize(cells, (side, side), interpolation=cv2.INTER_NEAREST)
    return img


def board_svg(board: dict, page_mm: tuple[float, float] = (279.4, 215.9)) -> str:
    """The board as a drawing in true size for printing (default page: US Letter, landscape), with a
    100 mm bar to check the print's scale. Print at 100 % ("actual size"), not "fit to page"."""
    w_mm, h_mm = board_size_mm(board)
    if w_mm + 20 > page_mm[0] or h_mm + 40 > page_mm[1]:
        raise ValueError(f"a board of {w_mm:.0f} x {h_mm:.0f} mm does not fit a page of {page_mm[0]:.0f} x {page_mm[1]:.0f} mm")
    x_off, y_off = (page_mm[0] - w_mm) / 2, (page_mm[1] - h_mm - 20) / 2
    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{page_mm[0]}mm' height='{page_mm[1]}mm' "
             f"viewBox='0 0 {page_mm[0]} {page_mm[1]}'><rect width='100%' height='100%' fill='#ffffff'/>"]
    for k in range(board["cols"] * board["rows"]):
        tag_id = board["first_id"] + k
        corner = tag_corners_mm(board, tag_id)[0]
        cells = _cells(board, tag_id)
        cell = board["tag_mm"] / cells.shape[0]
        x0, y0 = x_off + corner[0], y_off + corner[1]
        parts.append(f"<rect x='{x0:.3f}' y='{y0:.3f}' width='{board['tag_mm']:.3f}' height='{board['tag_mm']:.3f}' fill='#000000'/>")
        for r, c in zip(*np.nonzero(cells)):
            parts.append(f"<rect x='{x0 + c * cell:.3f}' y='{y0 + r * cell:.3f}' width='{cell:.3f}' height='{cell:.3f}' fill='#ffffff'/>")
    bar_y = y_off + h_mm + 10
    parts.append(f"<rect x='{x_off:.3f}' y='{bar_y:.3f}' width='100' height='1.5' fill='#000000'/>")
    last = board["first_id"] + board["cols"] * board["rows"] - 1
    parts.append(f"<text x='{x_off + 104:.3f}' y='{bar_y + 2:.3f}' font-family='sans-serif' font-size='3.2' fill='#000000'>"
                 f"this bar: 100 mm when printed at 100 %. Tags {board['first_id']} to {last} ({board['family']}), "
                 f"{board['tag_mm']:g} mm, {board['gap_mm']:g} mm apart.</text>")
    return "".join(parts) + "</svg>"


# ---- finding the board in pictures ----------------------------------------------------------------------

def find_board(frame: np.ndarray, board: dict, min_tags: int = 4) -> dict | None:
    """The board's tags in one picture: ``object_mm`` (N x 3) and ``image_px`` (N x 2), four points per
    tag, corners refined to a fraction of a pixel. None when fewer than ``min_tags`` tags are found."""
    cv2 = _cv2()
    dictionary = cv2.aruco.getPredefinedDictionary(getattr(cv2.aruco, _FAMILIES[board["family"]]))
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    gray = to_gray(frame)
    corners, ids, _ = cv2.aruco.ArucoDetector(dictionary, params).detectMarkers(gray)
    obj, img, found = [], [], []
    for c, i in zip(corners, [] if ids is None else ids.flatten()):
        where = tag_corners_mm(board, int(i))
        if where is not None and int(i) not in found:
            obj.append(where)
            img.append(c.reshape(4, 2))
            found.append(int(i))
    if len(found) < min_tags:
        return None
    return {"object_mm": np.concatenate(obj).astype(np.float64), "image_px": np.concatenate(img).astype(np.float64),
            "tags": found, "sharpness": float(cv2.Laplacian(gray, cv2.CV_64F).var())}


def views_from_frames(frames, board: dict, min_tags: int = 4, apart_px: float = 25.0, limit: int = 40) -> list[dict]:
    """Views of the board from pictures, leaving out those in which the board sits where it sat in a
    view already kept (its tags' mean position within ``apart_px``, and as many tags): a calibration
    wants different views, not many of the same. At most ``limit`` views."""
    return list(_distinct(frames, board, min_tags, apart_px, limit))


def _distinct(frames, board: dict, min_tags: int = 4, apart_px: float = 25.0, limit: int = 40):
    kept: list[dict] = []
    for frame in frames:
        view = find_board(frame, board, min_tags)
        if view is None:
            continue
        centre = view["image_px"].mean(axis=0)
        spread = float(view["image_px"].std())
        if any(np.linalg.norm(centre - k["_centre"]) < apart_px and abs(spread - k["_spread"]) < apart_px / 4 for k in kept):
            continue
        view["_centre"], view["_spread"] = centre, spread
        kept.append(view)
        yield view
        if len(kept) >= limit:
            return


def views_from_video(video, board: dict, every: int = 5, **options) -> list[dict]:
    """Views of the board from a recording (every ``every``-th frame is looked at)."""
    cv2 = _cv2()
    cap = cv2.VideoCapture(str(video))

    def frames():
        k = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                return
            if k % every == 0:
                yield frame
            k += 1

    try:
        return views_from_frames(frames(), board, **options)
    finally:
        cap.release()


def capture_views(index: int, board: dict, seconds: float = 40.0, settings: dict | None = None, progress=None, **options):
    """Views of the board straight from a camera: open it with the run's settings (``camera.apply_settings``:
    the same picture size, exposure and focus as in a run), and for ``seconds`` keep every picture in which
    the board sits somewhere new. Move the board slowly through the whole picture meanwhile: near and far,
    tilted, into every corner. Returns (views, (width, height)). ``progress(kept)`` is called when a view is kept."""
    import time

    from .camera import apply_settings

    cv2 = _cv2()
    cap = cv2.VideoCapture(index)
    size = None
    try:
        apply_settings(cap, settings)
        end = time.monotonic() + seconds

        def frames():
            nonlocal size
            while time.monotonic() < end:
                ok, frame = cap.read()
                if not ok:
                    raise IOError(f"camera {index} gave no frame")
                size = (frame.shape[1], frame.shape[0])
                yield frame

        kept = []
        for view in _distinct(frames(), board, **options):
            kept.append(view)
            if progress:
                progress(len(kept))
        return kept, size
    finally:
        cap.release()


# ---- the calibration ------------------------------------------------------------------------------------

def _fit(views: list[dict], size: tuple[int, int], model: str):
    cv2 = _cv2()
    obj = [v["object_mm"].astype(np.float32).reshape(-1, 1, 3) for v in views]
    img = [v["image_px"].astype(np.float32).reshape(-1, 1, 2) for v in views]
    if model == "fisheye":
        def flag(name):                           # OpenCV 4 keeps these under cv2.fisheye, OpenCV 5 under cv2
            return getattr(cv2.fisheye, name, None) or getattr(cv2, name)

        obj = [o.astype(np.float64).reshape(1, -1, 3) for o in obj]
        img = [i.astype(np.float64).reshape(1, -1, 2) for i in img]
        rms, k, d, rvecs, tvecs = cv2.fisheye.calibrate(obj, img, size, np.eye(3), np.zeros((4, 1)),
                                                        flags=flag("CALIB_RECOMPUTE_EXTRINSIC") | flag("CALIB_FIX_SKEW"),
                                                        criteria=(cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 200, 1e-7))
    else:
        flags = cv2.CALIB_RATIONAL_MODEL if model == "rational" else 0
        rms, k, d, rvecs, tvecs = cv2.calibrateCamera(obj, img, size, None, None, flags=flags)
    terms = {"fisheye": 4, "pinhole": 5, "rational": 8}[model]
    return float(rms), k, np.asarray(d, dtype=np.float64).ravel()[:terms], rvecs, tvecs


def coverage(views: list[dict], size: tuple[int, int], grid=(8, 6)) -> float:
    """Share of the picture, cut into ``grid`` cells, in which at least one board corner was seen."""
    seen = np.zeros((grid[1], grid[0]), dtype=bool)
    for v in views:
        col = np.clip((v["image_px"][:, 0] / size[0] * grid[0]).astype(int), 0, grid[0] - 1)
        row = np.clip((v["image_px"][:, 1] / size[1] * grid[1]).astype(int), 0, grid[1] - 1)
        seen[row, col] = True
    return float(seen.mean())


def calibrate(views: list[dict], size: tuple[int, int], model: str = "auto") -> dict:
    """Fit a lens model to views of the board (``views_from_frames``). ``size`` is the picture's
    (width, height) in pixels. Returns the lens as a dict:

    ``model``, ``size``, ``fx``, ``fy`` (focal lengths in pixels), ``cx``, ``cy`` (the picture's centre),
    ``dist`` (the model's distortion terms), ``rms_px`` (how far the board's corners lie from where the
    model puts them), ``views``, ``points``, ``coverage``, ``fov_deg`` (horizontal, vertical),
    ``per_view_rms_px`` and ``tried`` (the error of every model that could be fitted).
    """
    if len(views) < 3:
        raise ValueError("a lens calibration needs at least three views of the board; ten or more different ones are better")
    size = (int(size[0]), int(size[1]))
    fits = {}
    for name in (MODELS if model == "auto" else (model,)):
        try:
            fits[name] = _fit(views, size, name)
        except Exception as exc:                      # the fisheye fit refuses views it finds ill-conditioned
            if model != "auto":
                raise ValueError(f"the {name} model could not be fitted to these views: {exc}") from exc
    fits = {n: f for n, f in fits.items() if np.isfinite(f[0])}
    if not fits:
        raise ValueError("no lens model could be fitted to these views")
    best = min(f[0] for f in fits.values())
    chosen = next(n for n in MODELS if n in fits and fits[n][0] <= MODEL_MARGIN * best)
    rms, k, d, rvecs, tvecs = fits[chosen]
    lens = {"model": chosen, "size": list(size), "fx": float(k[0, 0]), "fy": float(k[1, 1]), "cx": float(k[0, 2]),
            "cy": float(k[1, 2]), "dist": [float(v) for v in d], "rms_px": rms, "views": len(views),
            "points": int(sum(len(v["image_px"]) for v in views)), "coverage": coverage(views, size),
            "tried": {n: round(f[0], 4) for n, f in fits.items()}}
    per_view = []
    for v, rvec, tvec in zip(views, rvecs, tvecs):
        again = project(lens, v["object_mm"], rvec, tvec)
        per_view.append(float(np.sqrt(np.mean(np.sum((again - v["image_px"]) ** 2, axis=1)))))
    lens["per_view_rms_px"] = [round(v, 4) for v in per_view]
    lens["fov_deg"] = [round(v, 2) for v in field_of_view(lens)]
    return lens


def judge(lens: dict, limits: dict | None = None) -> list[str]:
    """What is weak about a calibration, in plain words; an empty list when nothing is."""
    lim = {**LIMITS, **(limits or {})}
    problems = []
    if lens["views"] < lim["views_min"]:
        problems.append(f"{lens['views']} views: use {lim['views_min']} or more, from different sides and distances")
    if lens["coverage"] < lim["coverage_min"]:
        problems.append(f"the board's corners were seen in {100 * lens['coverage']:.0f} % of the picture: show it in the "
                        f"corners and along the edges too, where the lens bends most")
    if lens["rms_px"] > lim["rms_px_max"]:
        worst = int(np.argmax(lens.get("per_view_rms_px") or [0]))
        problems.append(f"corners lie {lens['rms_px']:.2f} px from the model: a blurred or bent board, or a moving one "
                        f"(view {worst} is the worst)")
    return problems


def to_config(cfg: dict, camera_id: str, lens: dict, date: str, basis: str | None = None) -> dict:
    """A copy of the configuration with the lens stored under the camera's ``calibration``."""
    import copy

    new = copy.deepcopy(cfg)
    keep = {k: lens[k] for k in ("model", "size", "fx", "fy", "cx", "cy", "dist", "rms_px", "views", "coverage", "fov_deg")}
    cal = new["devices"][camera_id].setdefault("calibration", {})
    cal["lens"] = {**keep, "date": date}
    cal["basis"] = basis or f"lens: tag board, {lens['views']} views, {date}"
    return new


def lens_of(cfg: dict | None, camera_id: str, size=None) -> dict | None:
    """The lens stored for a camera, or None. With ``size`` (width, height) also None when the lens was
    calibrated at another picture size: its numbers do not carry over."""
    lens = (((cfg or {}).get("devices", {}).get(camera_id) or {}).get("calibration") or {}).get("lens")
    if not lens or (size is not None and None not in tuple(size) and list(lens.get("size", [])) != [int(size[0]), int(size[1])]):
        return None
    return lens


# ---- using a lens ---------------------------------------------------------------------------------------

def _k(lens: dict) -> np.ndarray:
    return np.array([[lens["fx"], 0, lens["cx"]], [0, lens["fy"], lens["cy"]], [0, 0, 1]], dtype=np.float64)


def project(lens: dict, points_mm, rvec, tvec) -> np.ndarray:
    """Where the lens puts points (N x 3, in an object's own axes) for the object's pose ``rvec``, ``tvec``
    (OpenCV's rotation vector and translation, camera axes: x right, y down, z away). N x 2 pixels."""
    cv2 = _cv2()
    pts = np.asarray(points_mm, dtype=np.float64).reshape(-1, 1, 3)
    rvec, tvec = np.asarray(rvec, dtype=np.float64).reshape(3, 1), np.asarray(tvec, dtype=np.float64).reshape(3, 1)
    dist = np.asarray(lens["dist"], dtype=np.float64)
    if lens["model"] == "fisheye":
        out, _ = cv2.fisheye.projectPoints(pts, rvec, tvec, _k(lens), dist.reshape(4, 1))
    else:
        out, _ = cv2.projectPoints(pts, rvec, tvec, _k(lens), dist)
    return out.reshape(-1, 2)


def directions(lens: dict, points_px) -> np.ndarray:
    """Pixels to viewing directions: N x 2 of (x / z, y / z) in camera axes, the distortion taken out."""
    cv2 = _cv2()
    pts = np.asarray(points_px, dtype=np.float64).reshape(-1, 1, 2)
    dist = np.asarray(lens["dist"], dtype=np.float64)
    if lens["model"] == "fisheye":
        out = cv2.fisheye.undistortPoints(pts, _k(lens), dist.reshape(4, 1))
    else:
        out = cv2.undistortPoints(pts, _k(lens), dist)
    return out.reshape(-1, 2)


def straighten(lens: dict, points_px) -> np.ndarray:
    """Pixels as a lens without distortion (same focal length and centre) would have shown them: straight
    lines are straight again. N x 2."""
    d = directions(lens, points_px)
    return np.stack([d[:, 0] * lens["fx"] + lens["cx"], d[:, 1] * lens["fy"] + lens["cy"]], axis=1)


def field_of_view(lens: dict) -> tuple[float, float]:
    """Horizontal and vertical angle of view in degrees, between the middles of opposite edges."""
    w, h = lens["size"]
    d = directions(lens, [[0, lens["cy"]], [w - 1, lens["cy"]], [lens["cx"], 0], [lens["cx"], h - 1]])
    return (float(np.degrees(np.arctan(d[1, 0]) - np.arctan(d[0, 0]))), float(np.degrees(np.arctan(d[3, 1]) - np.arctan(d[2, 1]))))


def tag_pose(lens: dict, corners_px, size_mm: float) -> tuple[np.ndarray, np.ndarray] | None:
    """Where a square tag of known size is, from its four corners in the picture (top left, top right,
    bottom right, bottom left): its centre in millimetres in camera axes (x right, y down, z away from
    the camera) and its rotation matrix (the tag's own axes: x to its right, y to its top, z out of its
    face). The distance is the least certain part: a corner off by a tenth of a pixel moves it by about
    distance x 0.1 / (side in pixels). None when no pose fits."""
    cv2 = _cv2()
    s = float(size_mm) / 2.0
    square = np.array([[-s, s, 0], [s, s, 0], [s, -s, 0], [-s, -s, 0]], dtype=np.float64)
    seen = directions(lens, corners_px).reshape(4, 1, 2)
    try:
        n, rvecs, tvecs, errors = cv2.solvePnPGeneric(square, seen, np.eye(3), None, flags=cv2.SOLVEPNP_IPPE_SQUARE)
    except cv2.error:
        return None
    if not n:
        return None
    best = int(np.argmin(np.asarray(errors).ravel())) if errors is not None and len(errors) else 0
    rotation, _ = cv2.Rodrigues(rvecs[best])
    return np.asarray(tvecs[best], dtype=np.float64).ravel(), rotation


_RAYS: dict = {}


def practice_lens(size=(1280, 720)) -> dict:
    """A made-up wide lens (about 120 degrees across, equidistant with a little extra bending), for practice
    and tests. Every value is made up."""
    w, h = size
    return {"model": "fisheye", "size": [int(w), int(h)], "fx": 600.0 * w / 1280, "fy": 598.0 * w / 1280, "cx": 0.51 * w,
            "cy": 0.48 * h, "dist": [-0.02, 0.004, 0.0, 0.0]}


def practice_views(board: dict, lens: dict, count: int = 14, seed: int = 0) -> list[np.ndarray]:
    """Pictures of the board held in front of a camera with the given lens at ``count`` made-up poses:
    near and far, tilted, and pushed towards the corners of the picture."""
    cv2 = _cv2()
    rng = np.random.default_rng(seed)
    w_mm, h_mm = board_size_mm(board)
    frames = []
    for k in range(count):
        tilt = np.radians(rng.uniform(-35, 35, 2))
        rvec, _ = cv2.Rodrigues(cv2.Rodrigues(np.array([tilt[0], 0, 0]))[0] @ cv2.Rodrigues(np.array([0, tilt[1], np.radians(rng.uniform(-20, 20))]))[0])
        distance = rng.uniform(130, 330)
        aim = np.array([rng.uniform(-0.75, 0.75), rng.uniform(-0.55, 0.55)]) * distance     # where the board's middle sits
        rotation = cv2.Rodrigues(rvec)[0]
        tvec = np.array([aim[0], aim[1], distance]) - rotation @ np.array([w_mm / 2, h_mm / 2, 0])
        frames.append(render_view(board, lens, rvec, tvec))
    return frames


def render_view(board: dict, lens: dict, rvec, tvec, px_per_mm: float = 8.0, background: int = 110) -> np.ndarray:
    """A picture of the board as a camera with this lens would take it, for the board's pose ``rvec``,
    ``tvec`` (millimetres; the board's axes: x right, y down, origin at its first tag's top left corner).
    For practice and for tests: the lens that made the picture is known."""
    cv2 = _cv2()
    w, h = lens["size"]
    sheet = board_image(board, px_per_mm)
    margin = board["gap_mm"]
    rotation, _ = cv2.Rodrigues(np.asarray(rvec, dtype=np.float64).reshape(3, 1))
    t = np.asarray(tvec, dtype=np.float64).reshape(3)
    # from a point on the board (mm) to its viewing direction: a homography, then back for every pixel
    plane_to_view = np.column_stack([rotation[:, 0], rotation[:, 1], t])
    view_to_plane = np.linalg.inv(plane_to_view)
    key = (lens["model"], w, h, lens["fx"], lens["fy"], lens["cx"], lens["cy"], tuple(lens["dist"]))
    if _RAYS.get("key") != key:               # every pixel's viewing direction: the same for all views of one lens
        u, v = np.meshgrid(np.arange(w, dtype=np.float64), np.arange(h, dtype=np.float64))
        _RAYS.update(key=key, rays=directions(lens, np.stack([u.ravel(), v.ravel()], axis=1)))
    rays = _RAYS["rays"]
    on_plane = (view_to_plane @ np.column_stack([rays, np.ones(len(rays))]).T).T
    depth = on_plane[:, 2]
    x_mm, y_mm = on_plane[:, 0] / depth, on_plane[:, 1] / depth
    front = depth > 0          # the board's plane in front of the camera along this ray
    map_x = np.where(front, (x_mm + margin) * px_per_mm, -1).reshape(h, w).astype(np.float32)
    map_y = np.where(front, (y_mm + margin) * px_per_mm, -1).reshape(h, w).astype(np.float32)
    return cv2.remap(sheet, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=int(background))
