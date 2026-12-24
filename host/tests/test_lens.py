# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Lens calibration from the tag board, tag positions worked out with it, reference tags, and camera
settings. The pictures are made with a lens whose numbers are known."""
import copy
import json

import numpy as np
import pandas as pd
import pytest

cv2 = pytest.importorskip("cv2")

from rigkit import caltrack, camera, lenscal, session  # noqa: E402


@pytest.fixture(scope="module")
def made():
    board = lenscal.make_board()
    lens = lenscal.practice_lens()
    frames = lenscal.practice_views(board, lens, 14)
    return board, lens, frames, lenscal.views_from_frames(frames, board)


def test_board_for_printing():
    board = lenscal.make_board()
    assert lenscal.board_size_mm(board) == (232.0, 152.0)                       # fits US Letter and A4, landscape
    assert np.allclose(lenscal.tag_corners_mm(board, 107), [[40, 40, 0], [72, 40, 0], [72, 72, 0], [40, 72, 0]])
    assert lenscal.tag_corners_mm(board, 99) is None and lenscal.tag_corners_mm(board, 124) is None
    svg = lenscal.board_svg(board)
    assert svg.startswith("<svg") and "width='279.4mm'" in svg and "this bar: 100 mm" in svg and "http" not in svg.split(">", 1)[1]
    assert svg.count("fill='#000000'") == 24 + 2                                # 24 tags, the bar and its caption
    with pytest.raises(ValueError):
        lenscal.board_svg(lenscal.make_board(cols=9))
    picture = lenscal.board_image(board, px_per_mm=4)
    found = lenscal.find_board(picture, board)
    assert sorted(found["tags"]) == list(range(100, 124))
    # the corners are found where the board has them: 4 px per mm, 8 mm of margin
    assert np.abs(found["image_px"] - (found["object_mm"][:, :2] + 8.0) * 4.0).max() < 1.0
    assert lenscal.find_board(np.full((200, 300), 128, np.uint8), board) is None


def test_calibration_recovers_a_known_wide_lens(made):
    board, lens, frames, views = made
    assert len(views) >= 12 and all(len(v["tags"]) >= 4 for v in views)
    got = lenscal.calibrate(views, (1280, 720))
    assert got["model"] == "fisheye" and set(got["tried"]) == {"fisheye", "pinhole", "rational"}
    assert got["tried"]["pinhole"] > 1.2 * got["tried"]["fisheye"]              # five terms do not describe this lens as well
    assert got["fx"] == pytest.approx(lens["fx"], rel=0.01) and got["fy"] == pytest.approx(lens["fy"], rel=0.01)
    assert got["cx"] == pytest.approx(lens["cx"], abs=4.0) and got["cy"] == pytest.approx(lens["cy"], abs=4.0)
    assert got["rms_px"] < 1.0 and got["coverage"] > 0.6 and lenscal.judge(got) == []
    assert got["fov_deg"][0] == pytest.approx(lenscal.field_of_view(lens)[0], abs=2.0) and 115 < got["fov_deg"][0] < 130
    # straight lines are straight again: the row of the board's corners that the lens bends most
    def bend(points):
        x, y = points[:, 0], points[:, 1]
        return float(np.abs(y - np.polyval(np.polyfit(x, y, 1), x)).max()) if np.ptp(x) > np.ptp(y) else \
            float(np.abs(x - np.polyval(np.polyfit(y, x, 1), y)).max())

    rows = [v["image_px"][v["object_mm"][:, 1] == y] for v in views for y in np.unique(v["object_mm"][:, 1])]
    worst = max((r for r in rows if len(r) >= 8), key=bend)
    assert bend(worst) > 5.0 and bend(lenscal.straighten(got, worst)) < 1.0
    # weak calibrations are said to be weak; too few views are refused
    few = lenscal.calibrate(views[:4], (1280, 720))
    assert any("4 views" in p for p in lenscal.judge(few))
    middle = []                         # the same views with only what lay in the middle of the picture
    for v in views:
        inside = (np.abs(v["image_px"] - [640, 360]) < [260, 180]).all(axis=1)
        if inside.sum() >= 16:
            middle.append({"object_mm": v["object_mm"][inside], "image_px": v["image_px"][inside], "tags": v["tags"]})
    narrow = lenscal.calibrate(middle, (1280, 720), model="pinhole")
    assert narrow["coverage"] < 0.4 and any("of the picture" in p for p in lenscal.judge(narrow, {"views_min": 1}))
    with pytest.raises(ValueError):
        lenscal.calibrate(views[:2], (1280, 720))
    one = lenscal.calibrate(views, (1280, 720), model="rational")
    assert one["model"] == "rational" and len(one["dist"]) == 8 and list(one["tried"]) == ["rational"]


def test_lens_is_kept_in_the_configuration_and_followed(made, cfg, tmp_path):
    board, lens, frames, views = made
    got = lenscal.calibrate(views, (1280, 720))
    new = lenscal.to_config(cfg, "cam_0", got, date="2027-01-05")
    assert "calibration" not in cfg["devices"]["cam_0"]                         # the configuration given is not changed
    stored = new["devices"]["cam_0"]["calibration"]
    assert stored["lens"]["date"] == "2027-01-05" and "14 views" in stored["basis"] and json.dumps(new)
    assert lenscal.lens_of(new, "cam_0", (1280, 720))["fx"] == got["fx"]
    assert lenscal.lens_of(new, "cam_0", (640, 360)) is None and lenscal.lens_of(new, "cam_1") is None
    assert lenscal.lens_of(None, "cam_0") is None
    # the board's own corners, through the stored lens and back
    again = lenscal.straighten(stored["lens"], lenscal.project(stored["lens"], [[10.0, -20.0, 300.0], [-150.0, 80.0, 200.0]], [0, 0, 0], [0, 0, 0]))
    assert np.allclose(again, [[got["cx"] + got["fx"] * 10 / 300, got["cy"] - got["fy"] * 20 / 300],
                               [got["cx"] - got["fx"] * 150 / 200, got["cy"] + got["fy"] * 80 / 200]], atol=0.05)
    session.new_session(new, tmp_path, name="first")
    history = caltrack.history(tmp_path)
    assert {"lens.fx", "lens.cx", "lens.rms_px"} <= set(history[history.device == "cam_0"].value)


def projected(lens, tags, n=150, corner_noise_px=0.05, shake=True, seed=0):
    """Rows as ``detect_video`` gives them, for tags of 20 mm at known places in front of a camera that
    shakes: tag 0 moves by a known amount, the others are fixed."""
    rng = np.random.default_rng(seed)
    square = np.array([[-10.0, 10, 0], [10, 10, 0], [10, -10, 0], [-10, -10, 0]])
    rows, moves = [], []
    for k in range(n):
        t = k / 30.0
        move = np.array([1.5 * np.sin(2 * np.pi * 2 * t), 0.8 * np.sin(2 * np.pi * 3 * t + 1), 0.6 * np.sin(2 * np.pi * 1 * t)])
        turn = cv2.Rodrigues(np.radians([0.4 * np.sin(7 * t), 0.3 * np.sin(5 * t + 1), 0.5 * np.sin(3 * t)]) * shake)[0]
        shift = np.array([0.7 * np.sin(4 * t), 0.5 * np.sin(6 * t), 0.3 * np.sin(2 * t)]) * shake
        for tag, place in tags.items():
            attitude = cv2.Rodrigues(np.radians([10.0, -15.0, 5.0 * tag]))[0] @ np.diag([1.0, -1.0, -1.0])
            px = lenscal.project(lens, square, cv2.Rodrigues(turn @ attitude)[0], turn @ (place + (move if tag == 0 else 0)) + shift)
            px = px + rng.normal(0, corner_noise_px, (4, 2))
            rows.append({"frame": k, "utc_ns": int((1.8e9 + t) * 1e9), "tag": tag, "cx_px": px[:, 0].mean(), "cy_px": px[:, 1].mean(),
                         "side_px": float(np.mean(np.linalg.norm(px - np.roll(px, 1, axis=0), axis=1))),
                         **dict(zip(camera.CORNERS, px.ravel()))})
        moves.append(move)
    moves = np.array(moves)
    return pd.DataFrame(rows), moves - np.median(moves, axis=0)


PLACES = {0: np.array([120.0, -40.0, 250.0]), 1: np.array([-150.0, 60.0, 260.0]), 2: np.array([160.0, 90.0, 240.0]),
          3: np.array([-20.0, -100.0, 270.0])}


def with_lens(cfg, lens, **settings):
    new = lenscal.to_config(cfg, "cam_0", {**lens, "rms_px": 0.3, "views": 14, "coverage": 0.9, "fov_deg": [124, 69]}, date="2027-01-01")
    new["devices"]["cam_0"]["settings"].update({"tag_size_mm": 20.0, **settings})
    return new


def rms(table, truth, columns=("dx_mm", "dy_mm", "dz_mm")):
    mine = table[table.tag == 0]
    return np.sqrt(np.nanmean((mine[list(columns)].to_numpy() - truth[:, :len(columns)]) ** 2, axis=0))


def test_tag_places_in_millimetres_with_the_camera_shaking(cfg):
    lens = lenscal.practice_lens()
    raw, truth = projected(lens, PLACES)
    # three fixed tags as references: the camera's shift and rotation are both taken out
    three = camera.tag_table(raw, with_lens(cfg, lens, reference_tags=[1, 2, 3]), "cam_0")
    assert (three.method == "pose").all() and three.attrs["problems"] == [] and three.attrs["lens"]["model"] == "fisheye"
    assert (rms(three, truth) < [0.3, 0.3, 0.7]).all()                          # across the view, and along it
    place = three[three.tag == 0][["x_mm", "y_mm", "z_mm"]].median().to_numpy()
    assert np.allclose(place, PLACES[0], atol=3.0)
    assert three[three.tag == 0].camera_moved_mm.mean() > 1.0 and three[three.tag == 1].reference.all()
    assert np.abs(three[three.tag == 2].dx_mm).max() > 0.5                      # a reference keeps what it appeared to do
    # one reference: the shift only, so the camera's rotation stays in; none: all of the camera's movement stays in
    one = camera.tag_table(raw, with_lens(cfg, lens, reference_tags=[1]), "cam_0")
    none = camera.tag_table(raw, with_lens(cfg, lens), "cam_0")
    assert rms(three, truth).sum() < 0.5 * rms(one, truth).sum() and rms(three, truth).sum() < 0.5 * rms(none, truth).sum()
    assert none.camera_moved_mm.isna().all()
    # along the case's axes, from the camera's mount (a rotation of the three camera directions)
    case = three[three.tag == 0][["dx_case_mm", "dy_case_mm", "dz_case_mm"]].to_numpy()
    assert np.allclose(np.linalg.norm(case, axis=1), np.linalg.norm(three[three.tag == 0][["dx_mm", "dy_mm", "dz_mm"]].to_numpy(), axis=1))
    # a still camera needs no reference
    still_raw, still_truth = projected(lens, PLACES, shake=False)
    assert (rms(camera.tag_table(still_raw, with_lens(cfg, lens), "cam_0"), still_truth) < [0.3, 0.3, 0.7]).all()
    # a frame in which no reference is found has no movement values
    holes = raw[~((raw.frame == 5) & (raw.tag != 0))]
    assert camera.tag_table(holes, with_lens(cfg, lens, reference_tags=[1, 2, 3]), "cam_0").query("tag == 0 and frame == 5").dx_mm.isna().all()
    # references without a printed size cannot be placed: said, and nothing is taken out
    unsized = with_lens(cfg, lens, reference_tags=[1, 2, 3])
    unsized["devices"]["cam_0"]["settings"].update({"tag_size_mm": None, "tags": {"0": {"label": "gpu_end", "size_mm": 20.0}}})
    table = camera.tag_table(raw, unsized, "cam_0")
    assert any("no printed size" in p for p in table.attrs["problems"]) and (table[table.tag == 0].label == "gpu_end").all()


def test_without_a_lens_the_picture_scale_is_used(cfg):
    lens = lenscal.practice_lens()
    raw, truth = projected(lens, PLACES)
    plain = copy.deepcopy(cfg)
    plain["devices"]["cam_0"]["settings"].update({"tag_size_mm": 20.0, "reference_tags": [1, 2, 3]})
    table = camera.tag_table(raw, plain, "cam_0")
    assert (table.method == "picture scale").all() and table.dz_mm.isna().all() and table.attrs["lens"] is None
    assert table[table.tag == 0].camera_moved_px.mean() > 1.0
    loose = copy.deepcopy(plain)
    loose["devices"]["cam_0"]["settings"]["reference_tags"] = []
    assert rms(table, truth, ("dx_mm", "dy_mm")).sum() < 0.7 * rms(camera.tag_table(raw, loose, "cam_0"), truth, ("dx_mm", "dy_mm")).sum()
    # rows kept before the corners were kept still work, by the picture scale
    old = camera.tag_table(raw[["frame", "utc_ns", "tag", "cx_px", "cy_px", "side_px"]], with_lens(cfg, lens), "cam_0")
    assert (old.method == "picture scale").all()


class PretendCamera:
    """Takes settings as a camera does, except the gain, which it keeps at its own value."""

    def __init__(self, backend="DSHOW"):
        self.values, self.order, self.backend = {}, [], backend

    def set(self, prop, value):
        self.order.append(prop)
        if prop != cv2.CAP_PROP_GAIN:
            self.values[prop] = value
        return True

    def get(self, prop):
        return self.values.get(prop, 7.0 if prop == cv2.CAP_PROP_GAIN else 0.0)

    def getBackendName(self):
        return self.backend


def test_camera_settings_are_applied_in_order_and_read_back(tmp_path):
    asked = {"width": 1280, "height": 720, "fps": 30, "fourcc": "MJPG", "auto_exposure": False, "exposure": -7, "gain": 0,
             "auto_wb": False, "wb_temperature": 4600}
    cap = PretendCamera()
    reported = camera.apply_settings(cap, asked)
    assert cap.order.index(cv2.CAP_PROP_AUTO_EXPOSURE) < cap.order.index(cv2.CAP_PROP_EXPOSURE)      # automatic off first
    assert cap.values[cv2.CAP_PROP_AUTO_EXPOSURE] == 0.25 and reported["exposure"] == -7 and reported["fourcc"] == "MJPG"
    assert reported["backend"] == "DSHOW" and reported["width"] == 1280
    assert camera.settings_problems(asked, reported) == ["gain: asked for 0, the camera reports 7"]
    linux = PretendCamera("V4L2")
    camera.apply_settings(linux, {"auto_exposure": False, "exposure": 150})
    assert linux.values[cv2.CAP_PROP_AUTO_EXPOSURE] == 1
    camera.apply_settings(linux, {"auto_exposure": True})
    assert linux.values[cv2.CAP_PROP_AUTO_EXPOSURE] == 3
    untouched = PretendCamera()
    camera.apply_settings(untouched, {"tag_family": "tag36h11", "exposure": None})
    assert untouched.order == []                                                # nothing asked for, nothing set
    assert any("no exposure is set" in p for p in camera.settings_problems({"auto_exposure": False}, reported))
    # a recording says what its camera was set to
    feed = camera.CameraFeed(camera.practice_frame, name="cam_0", fps=40, tags_every=0, record_to=tmp_path / "cam_0",
                             settings=asked).start()
    feed.jpeg(after=3, timeout=5.0)
    feed.stop()
    note = json.loads((tmp_path / "cam_0_camera.json").read_text())
    assert note["requested"]["exposure"] == -7 and note["simulated"] and note["frame"] == [640, 360]
    raw = camera.detect_video(tmp_path / "cam_0.avi", tmp_path / "cam_0_frames.csv")
    assert set(camera.CORNERS) <= set(raw.columns) and camera.video_size(tmp_path / "cam_0.avi") == (640, 360)
