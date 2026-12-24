# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The swing arm adapter: the checks of the package servoshaker, on this project's run files."""
import numpy as np
import pytest

pytest.importorskip("servoshaker")      # the swing-arm checks are an optional part of rigkit

from rigkit import practice, swingarm  # noqa: E402
from rigkit.dataset import Dataset


def test_kinematics_against_hand_calculation():
    t = np.arange(0, 20, 1 / 500.0)
    r, a_deg, f = 0.15, 30.0, 1.0
    a, w = np.radians(a_deg), 2 * np.pi * f
    flat = swingarm.expected(t, r, a_deg, f, "horizontal")
    assert np.allclose(flat["axial_g"], 1.0) and np.abs(flat["rate_dps"]).max() == pytest.approx(a_deg * w, rel=1e-4)
    assert swingarm.harmonics(t, flat["tangential_g"], f)["amplitude"][0, 0] == pytest.approx(r * a * w * w / swingarm.G, rel=1e-6)
    centripetal = swingarm.harmonics(t, flat["radial_g"], f)
    assert centripetal["mean"][0] == pytest.approx(-r * a * a * w * w / 2 / swingarm.G, rel=1e-6)       # always toward the shaft
    assert centripetal["amplitude"][1, 0] == pytest.approx(r * a * a * w * w / 2 / swingarm.G, rel=1e-6)
    hanging = swingarm.expected(np.array([0.0]), r, 0.0, f, "vertical")
    assert hanging["radial_g"][0] == pytest.approx(-1.0) and hanging["tangential_g"][0] == pytest.approx(0.0)
    # in a vertical plane the reading along the swing vanishes at the arm's own pendulum frequency (small swing)
    f0 = swingarm.pendulum_hz(r)
    assert f0 == pytest.approx(1.2869, abs=1e-3)
    still = swingarm.expected(t, r, 2.0, f0, "vertical")
    assert np.abs(still["tangential_g"]).max() < 1e-4
    with pytest.raises(ValueError):
        swingarm.expected(t, r, a_deg, f, "sideways")
    assert swingarm.find_frequency(t, flat["rate_dps"], 1.04) == pytest.approx(1.0, abs=2e-3)
    limits = swingarm.servo_limits(30.0, 1.0)
    assert limits["within"] and limits["peak_rate_dps"] == pytest.approx(188.5, abs=0.1)
    assert not swingarm.servo_limits(45.0, 2.0)["within"] and limits["servo_speed_dps"] == 460.0
    cx, cy, radius = swingarm.fit_circle(3 + 5 * np.cos(np.linspace(0, 1, 20)), -2 + 5 * np.sin(np.linspace(0, 1, 20)))
    assert (cx, cy, radius) == pytest.approx((3.0, -2.0, 5.0), abs=1e-6)
    assert swingarm.time_offset_ms(0.0, 2 * np.pi * 0.05, 1.0) == pytest.approx(50.0)


@pytest.fixture(scope="module")
def swing(tmp_path_factory):
    pytest.importorskip("cv2")
    from rigkit import config

    folder = tmp_path_factory.mktemp("swing")
    cfg = config.load(pytest.importorskip("conftest").EXAMPLE)
    truth = practice.make_swing(folder, cfg, seconds=12.0, acc_scale=1.05)
    return Dataset(folder), truth


def test_imu_on_the_arm_checks_itself(swing):
    ds, truth = swing
    table = swingarm.check_imu(ds, "imu_0", radius_m=truth["radius_m"], frequency_hz=1.02)
    assert table.attrs["frequency_hz"] == pytest.approx(truth["frequency_hz"], abs=2e-3)
    assert table.attrs["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.01)          # the real swing, not the command
    assert table.attrs["third_order"] < 0.01 and table.attrs["pendulum_hz"] == pytest.approx(1.287, abs=1e-3)
    rows = table.set_index("quantity")
    assert rows.loc["along the swing, at f", "ratio"] == pytest.approx(1.0, abs=0.02)
    assert rows.loc["along the arm, at 2f", "ratio"] == pytest.approx(1.0, abs=0.03)
    assert rows.loc["along the arm, mean", "ratio"] == pytest.approx(1.0, abs=0.005)
    wrong_radius = swingarm.check_imu(ds, "imu_0", radius_m=2 * truth["radius_m"], frequency_hz=1.0).set_index("quantity")
    assert abs(wrong_radius.loc["along the swing, at f", "ratio"] - 1.0) > 0.3          # a wrong radius shows
    flipped = swingarm.check_imu(ds, "imu_0", radius_m=truth["radius_m"], frequency_hz=1.0, radial="-x").set_index("quantity")
    assert flipped.loc["along the arm, mean", "ratio"] == pytest.approx(-1.0, abs=0.01)    # and so does an axis the wrong way round
    with pytest.raises(ValueError):
        swingarm.check_imu(ds, "acc_0", radius_m=0.15, frequency_hz=1.0)


def test_accelerometer_against_the_swing_seen_elsewhere(swing):
    ds, truth = swing
    table = swingarm.check_accelerometer(ds, "acc_0", truth["radius_m"], truth["swing_deg"], 1.0).set_index("quantity")
    assert table.loc["along the swing, at f", "ratio"] == pytest.approx(truth["acc_scale"], abs=0.02)      # reads 5 % high: found
    assert table.loc["along the arm, mean", "ratio"] == pytest.approx(truth["acc_scale"], abs=0.01)


def test_camera_sees_the_same_swing_and_its_delay(swing):
    ds, truth = swing
    seen = swingarm.tag_swing(ds.tags(), 1.0, radius_m=truth["radius_m"])
    assert seen["frames"] > 300 and seen["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.02)
    assert seen["radius_px"] == pytest.approx(truth["radius_px"], rel=0.02)
    assert seen["pivot_px"] == pytest.approx(truth["pivot_px"], abs=4.0)
    assert seen["px_per_m"] == pytest.approx(truth["radius_px"] / truth["radius_m"], rel=0.02) and seen["residual_deg"] < 0.5
    offset = swingarm.camera_offset_ms(ds, "imu_0", 1.0, truth["radius_m"])
    assert offset["offset_ms"] == pytest.approx(1000 * truth["camera_late_s"], abs=4.0)       # a small share of the 33 ms frame
    assert offset["camera_swing_deg"] == pytest.approx(offset["sensor_swing_deg"], rel=0.02)
    with pytest.raises(ValueError):
        swingarm.tag_swing(ds.tags().head(5), 1.0)


def test_swing_from_the_tag_turning_agrees_with_the_arc(swing):
    ds, truth = swing
    arc = swingarm.tag_swing(ds.tags(), 1.0)
    turn = swingarm.tag_turn_swing(ds.tags(), 1.0, origin_s=arc["origin_s"])
    assert not arc["straightened"] and turn["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.02)
    assert turn["swing_deg"] == pytest.approx(arc["swing_deg"], rel=0.02) and abs(turn["phase_rad"] - arc["phase_rad"]) < 0.03
    with pytest.raises(ValueError):
        swingarm.tag_turn_swing(ds.tags().drop(columns=["turn_deg"]), 1.0)


def test_arm_track_against_the_command_and_after_a_move(swing):
    ds, truth = swing
    arm = swingarm.tag_track(ds.tags(), radius_m=truth["radius_m"])
    assert len(arm) > 300 and arm.attrs["frame_s"] == pytest.approx(1 / 30.0, rel=0.01) and not arm.attrs["straightened"]
    assert arm.attrs["pivot_px"] == pytest.approx(truth["pivot_px"], abs=4.0)
    assert arm.angle_deg.max() - arm.angle_deg.min() == pytest.approx(2 * truth["swing_deg"], rel=0.02)
    assert arm.twist_deg.std() < 0.6 and np.abs(arm.off_arc_mm).max() < 0.5          # a stiff arm: one angle, on its arc
    told = swingarm.against_command(arm, ds.folder / "servo_swing.csv")
    assert told["gain"] == pytest.approx(truth["swing_deg"] / truth["commanded_deg"], abs=0.01)    # the arm reaches 90 % of the command
    assert told["error_rms_deg"] < 0.2 and abs(told["shift_s"]) < 0.2 and list(told["table"].columns) == ["t_s", "commanded_deg", "arm_deg", "error_deg"]
    t, deg = swingarm.read_command(ds.folder / "servo_swing.csv")
    assert deg.max() == pytest.approx(truth["commanded_deg"], rel=0.01) and t[0] == 0.0
    assert len(swingarm.moves(arm)) == 0                                             # a swing has no rests in it
    # the controller's own log, and a record of moves
    from servoshaker import practice as arm_practice

    made = arm_practice.make_swing(seconds=4.0)
    t, deg = swingarm.read_command(made["log"])
    assert len(t) > 100 and np.abs(deg).max() == pytest.approx(made["truth"]["commanded_deg"], rel=0.02)
    stepped = arm_practice.make_moves()
    import pandas as pd

    table = swingarm.moves(pd.DataFrame({"t_s": stepped["t"], "angle_deg": stepped["angle_deg"]}))
    assert list(table.move_deg.round(0)) == [30.0, -50.0, 30.0] and (table.overshoot_percent > 1.0).all()


def test_a_wide_lens_bends_the_arc_and_its_calibration_straightens_it(tmp_path):
    pytest.importorskip("cv2")
    from servoshaker import checks

    from rigkit import camera, config, lenscal

    lens = lenscal.practice_lens((640, 360))
    cfg = config.load(pytest.importorskip("conftest").EXAMPLE)
    cfg["devices"]["cam_0"]["settings"].update({"width": 640, "height": 360, "tag_size_mm": 40.0})
    truth = practice.make_swing(tmp_path / "bent", cfg, seconds=8.0, lens=lens)
    bent = swingarm.tag_swing(Dataset(tmp_path / "bent").tags(), 1.0)
    assert not bent["straightened"] and abs(bent["swing_deg"] / truth["swing_deg"] - 1.0) > 0.05         # 8 % too much, uncorrected
    known = lenscal.to_config(cfg, "cam_0", {**lens, "rms_px": 0.3, "views": 14, "coverage": 0.9, "fov_deg": [124, 69]}, date="2027-01-01")
    practice.make_swing(tmp_path / "straight", known, seconds=8.0, lens=lens)
    ds = Dataset(tmp_path / "straight")
    seen = swingarm.tag_swing(ds.tags(), 1.0, radius_m=truth["radius_m"])
    assert seen["straightened"] and seen["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.01)
    assert seen["pivot_px"] == pytest.approx(truth["pivot_px"], abs=3.0) and seen["radius_px"] == pytest.approx(truth["radius_px"], rel=0.01)
    assert swingarm.tag_turn_swing(ds.tags(), 1.0)["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.02)
    # the same recording on its own, with no session around it: plain columns for the arm's own checks
    alone = camera.video_tags(ds.folder / "video" / "cam_0.avi", fps=30.0, lens=lens, tag_size_mm=40.0)
    assert alone.t_s.iloc[-1] == pytest.approx(8.0, abs=0.1) and (alone.method == "pose").all()
    track = camera.one_tag(alone)
    assert track.attrs["straightened"] and {"t_s", "x_px", "y_px", "turn_deg", "z_mm"} <= set(track.columns)
    assert np.abs(track.z_mm - track.z_mm.median()).max() < 4.0                      # the arm stays in its plane
    assert checks.tag_swing(track.t_s, track.x_px, track.y_px, 1.0)["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.01)
    assert checks.angle_swing(track.t_s, -track.turn_deg, 1.0)["swing_deg"] == pytest.approx(truth["swing_deg"], rel=0.02)
    light = camera.video_brightness(ds.folder / "video" / "cam_0.avi", fps=30.0, box=(0, 300, 200, 360))
    assert len(light) == alone.frame.max() + 1 and light.t_s.iloc[1] == pytest.approx(1 / 30.0) and 100 < light.brightness.mean() < 140
    # a lens calibrated at another picture size is not used
    other = lenscal.to_config(cfg, "cam_0", {**lenscal.practice_lens(), "rms_px": 0.3, "views": 14, "coverage": 0.9, "fov_deg": [124, 69]},
                              date="2027-01-01")
    raw = camera.detect_video(ds.folder / "video" / "cam_0.avi")
    assert camera.tag_table(raw, other, "cam_0", frame_size=(640, 360)).attrs["lens"] is None
    assert camera.tag_table(raw, known, "cam_0", frame_size=(640, 360)).attrs["lens"]["model"] == "fisheye"
