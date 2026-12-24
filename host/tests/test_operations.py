# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Sync check, run sequences, composited video, the session catalogue and calibration tracking."""
import json
import time

import numpy as np
import pytest

from rigkit import caltrack, catalogue, config, practice, quality, sequence, session, synccheck
from rigkit.dataset import Dataset
from rigkit.rig import Rig


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    cv2 = pytest.importorskip("cv2")                       # noqa: F841
    folder = tmp_path_factory.mktemp("sessions") / "20270101T000000Z_practice"
    cfg = config.load(pytest.importorskip("conftest").EXAMPLE)
    truth = practice.make_session(folder, cfg, seconds=24.0, slams=3, seed=5, video=True, clock_error_s={"teensy_b": 0.004})
    return Dataset(folder), truth


def test_tap_alignment_finds_a_logger_whose_clock_is_off(made):
    ds, truth = made
    taps = synccheck.tap_alignment(ds)
    assert taps.attrs["knocks"] == len(truth["slam_times_s"])
    assert np.allclose(sorted(set(taps.t_s.round(1))), np.round(truth["slam_times_s"], 1), atol=0.11)
    by_node = taps.attrs["by_node"]["mean"]
    assert abs((by_node["teensy_b"] - by_node["teensy_a"]) - 4.0) < 1.6        # 4 ms built in; one IMU sample is 1 ms
    assert abs(taps.attrs["worst_ms"] - 4.0) < 1.6 and 1.0 < taps.attrs["resolution_ms"] < 1.1
    same = synccheck.tap_alignment(ds, devices=["acc_0", "acc_1", "acc_2"])
    assert same.attrs["knocks"] == 3 and same[same.device != "acc_1"].offset_ms.abs().max() < 0.2      # one logger, one clock
    assert 0.5 < same[same.device == "acc_1"].offset_ms.mean() < 2.0           # behind its resonance the knock builds up later
    t = np.arange(0, 4, 1 / 2000.0)
    x = 0.001 * np.random.default_rng(1).standard_normal(len(t))
    x[4000:4040] += 0.5
    assert np.allclose(synccheck.onsets(t, x, 2000.0), [2.0], atol=0.002)
    assert len(synccheck.onsets(t[:10], x[:10], 2000.0)) == 0


def test_flash_alignment_between_cameras(made):
    ds, truth = made
    flashes = synccheck.flash_alignment(ds)
    assert flashes.attrs["flashes"] == 3 and abs(flashes.attrs["frame_ms"] - 50.0) < 1.0
    by_camera = flashes.attrs["by_camera"]["mean"]
    assert abs((by_camera["cam_1"] - by_camera["cam_0"]) - 100.0) < 1.0        # the second camera's clock, 0.1 s late


def test_led_alignment_ties_cameras_to_the_loggers(made):
    ds, truth = made
    flashes = ds.flashes()
    assert set(flashes.device) == {"sync_led_a", "sync_led_b"} and set(flashes.node) == {"teensy_a", "teensy_b"}
    assert len(flashes) == sum(len(v) for v in truth["flash_times_s"].values()) >= 7
    seen = synccheck.led_alignment(ds)
    by = seen.attrs["by_led"].set_index(["camera", "device"])
    assert seen.seen.all() and (by.seen == by.flashes).all() and abs(by.frame_ms.iloc[0] - 50.0) < 1
    for led, (x, y) in truth["video"]["led_px"].items():                       # found where it was drawn
        assert abs(by.loc[("cam_0", led)].x_px - x) < 14 and abs(by.loc[("cam_0", led)].y_px - y) < 14
    # Camera delay on the logger's clock: nothing for cam_0, 100 ms for cam_1; four flashes each leave about a quarter frame of doubt
    assert abs(by.loc[("cam_0", "sync_led_a")].delay_ms - 0.0) < 20 and abs(by.loc[("cam_1", "sync_led_a")].delay_ms - 100.0) < 20
    assert abs((by.loc[("cam_1", "sync_led_a")].offset_ms - by.loc[("cam_0", "sync_led_a")].offset_ms) - 100.0) < 1.0
    between = seen.attrs["between_loggers"]
    assert set(between.node) == {"teensy_b"} and (between.clock_difference_ms.abs() < 40).all()      # 4 ms built in: below what four flashes resolve
    assert len(synccheck.led_alignment(ds, cameras=["no such camera"])) == 0


def test_composited_video(made, tmp_path):
    cv2 = pytest.importorskip("cv2")
    from rigkit import compose

    ds, truth = made
    out = compose.video(ds, tmp_path / "clip.avi", start=truth["slam_times_s"][0] - 1.0, seconds=2.0, fps=10.0,
                        traces=[("acc_0", "z"), ("imu_0", ds.streams["imu_0"].info["channels"][2])],
                        size=(640, 480), window_s=4.0)
    assert out["frames"] == 20 and out["camera"] == "cam_0" and out["simulated"] and out["size"] > 20000
    cap = cv2.VideoCapture(str(tmp_path / "clip.avi"))
    frames = []
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        frames.append(frame)
    cap.release()
    assert len(frames) == 20 and frames[0].shape == (480, 640, 3)
    picture, strip = frames[-1][:290], frames[-1][340:]
    assert picture.std() > 20 and strip.std() > 5                               # a camera picture above, traces below
    assert frames[-1][340:, 80:].max() > frames[0][340:, 80:].max() - 60       # and the trace is drawn
    bare = tmp_path / "bare"                                    # a session without a camera recording: traces only
    practice.make_session(bare, ds.cfg, seconds=4.0, slams=1)
    only = compose.video(bare, tmp_path / "traces.avi", start=1.0, seconds=0.5, fps=10.0, size=(640, 360))
    assert only["camera"] is None and only["frames"] == 5 and len(only["traces"]) == 2
    with pytest.raises(ValueError):
        compose.video(ds, tmp_path / "x.avi", start=1e6, seconds=1.0)


def test_sequence_plan_budget_and_run(cfg, lib, tmp_path):
    with pytest.raises(ValueError):
        sequence.Plan(cfg, lib, [{"name": "x", "duration_s": 0}])
    plan = sequence.Plan(cfg, lib, [
        {"name": "at rest", "duration_s": 0.6},
        {"name": "under load", "duration_s": 0.6, "load": "burst", "set": {"experiment.operator": "practice"}},
        {"name": "long", "duration_s": 0.6, "note": "third"},
    ], gap_s=0.1)
    assert plan.total_s == pytest.approx(2.0)
    rates = plan.table()
    assert list(rates.name) == ["at rest", "under load", "long"] and rates.fits.isna().all() and rates.teensy_a_MB.iloc[0] > 0.2
    per_step = rates.teensy_a_MB.iloc[0] * 1e6
    tight = plan.table({"teensy_a": 2.5 * per_step, "teensy_b": 1e12, "pi": 1e12})
    assert list(tight.fits) == [True, True, False] and tight.teensy_a_left_MB.iloc[2] < 0
    problems = plan.check({"teensy_a": 2.5 * per_step, "teensy_b": None, "pi": 1e12}, available_s=1.0)
    assert any("card full on teensy_a" in p for p in problems) and any("free space not reported" in p for p in problems)
    assert any("more than the 1 s available" in p for p in problems)
    assert plan.check({"teensy_a": 1e12, "teensy_b": 1e12, "pi": 1e12}, available_s=100) == []

    class FakePC:
        calls = []

        def call(self, name, **args):
            self.calls.append(name)
            return {}

    rig, pc = Rig.simulated(cfg, lib), FakePC()
    runner = sequence.Runner(rig, tmp_path, plan, testpc=pc, start_in_s=0.0, poll_s=0.1).start()
    assert runner.wait(20) and runner.state == "finished", runner.state
    assert len(runner.sessions) == 3 and pc.calls == ["burst_start", "burst_stop"]
    second = runner.sessions[1]
    assert second.config["experiment"]["operator"] == "practice"
    created = second.entries()[0]
    assert created["parent"] == runner.sessions[0].folder.name and created["changes"][0]["path"] == "experiment.operator"
    assert [e["event"] for e in second.entries()] == ["session created", "armed", "stopped"]
    assert second.entries()[2]["ended"] == "ran its length"
    for s in runner.sessions:                                 # every step left its own run on the loggers
        assert any(f["name"].startswith(f"run_{s.folder.name}_") for f in rig.list_files("teensy_a"))
    assert sum("started" in e["text"] for e in runner.log) == 3
    # a logger that faults ends its step early; skip and abort
    from rigkit import faults
    rig2 = Rig.simulated(cfg, lib)
    long_plan = sequence.Plan(cfg, lib, [{"name": "a", "duration_s": 30}, {"name": "b", "duration_s": 30}, {"name": "c", "duration_s": 30}], gap_s=0.0)
    runner2 = sequence.Runner(rig2, tmp_path / "two", long_plan, start_in_s=0.0, poll_s=0.05)
    (tmp_path / "two").mkdir()
    runner2.start()
    deadline = time.time() + 5
    while runner2.state != "recording" and time.time() < deadline:
        time.sleep(0.02)
    assert runner2.status()["name"] == "a" and runner2.status()["remaining_s"] > 20
    faults.Injector(rig2).node("teensy_a", "card_full")
    while runner2.step < 1 and time.time() < deadline:
        time.sleep(0.02)
    assert "ended early: teensy_a is fault" in runner2.sessions[0].entries()[-1]["ended"]
    faults.Injector(rig2).clear()
    time.sleep(0.2)
    runner2.skip()
    while runner2.step < 2 and time.time() < deadline:
        time.sleep(0.02)
    runner2.abort()
    assert runner2.wait(5) and runner2.state == "aborted" and len(runner2.sessions) == 3
    assert rig2.running() == {}


def test_catalogue_lists_sessions_with_their_state(made, cfg, tmp_path):
    ds, _truth = made
    root = ds.folder.parent
    quality.check(ds).save()
    first = session.new_session(cfg, root, name="empty")
    changed = config.set_value(cfg, "experiment.operator", "someone")
    session.new_session(changed, root, name="next", parent=first)
    table = catalogue.build(root)
    assert len(table) == 3
    row = table.set_index("session").loc[ds.folder.name]
    assert row.duration_s == pytest.approx(24.0, abs=0.2) and row.sensors == 12 and row.simulated
    # teensy_b's clock is made wrong in this session, so it has no PPS edges: the one thing the check reports
    assert row.quality == "pass with warnings"
    assert [f["subject"] for f in quality.check(ds).findings if f["level"] == "warning"] == ["teensy_b"]
    assert row.jobs > 50 and row.offloaded == "no record" and row.video_MB > 0 and row.error_marks == row.jobs_not_ok
    empty = table[table.session.str.endswith("_empty")].iloc[0]
    assert empty.sensors == 0 and empty.quality == "not checked"
    chains = catalogue.lineage(table)
    assert any(len(c) == 2 and c[0].endswith("_empty") and c[1].endswith("_next") for c in chains)
    kept = json.loads((ds.folder / "catalogue.json").read_text())
    assert kept["session"] == ds.folder.name
    assert catalogue.build(root).equals(table)                 # the second time from the kept rows
    path = catalogue.save(root)
    assert path.exists() and (root / "catalogue.csv").read_bytes().startswith(b"\xef\xbb\xbf")
    assert ds.folder.name in path.read_text(encoding="utf-8")


def test_calibration_tracking(made, cfg, tmp_path):
    ds, truth = made
    rest = caltrack.rest_vector(ds, "acc_0", start=0, seconds=4)
    assert abs(rest["magnitude_g"] - 1.0) < 0.02 and len(rest["mean_g"]) == 3
    imu = caltrack.rest_vector(ds, "imu_0", start=0, seconds=4)
    assert abs(imu["magnitude_g"] - 1.0) < 0.03                 # raw counts turned into g by the range setting
    still = {"device": "a", "mean_g": [0.0, 0.0, 1.0], "magnitude_g": 1.0, "still": True, "roll_deg": 0.0, "pitch_deg": 0.0}
    moved = {**still, "mean_g": [0.02, 0.0, 1.0], "magnitude_g": 1.0002, "pitch_deg": -1.15}
    result = caltrack.compare_rest(still, moved)
    assert result["change_mg"][0] == pytest.approx(20.0) and not result["ok"] and result["trust"]
    assert caltrack.compare_rest(still, {**still, "still": False})["trust"] is False
    checks = caltrack.rest_checks(ds, rest_s=3.0)
    assert set(checks.device) >= {"acc_0", "imu_0"} and not checks.at_rest.all()      # the practice vessel is moving
    for k, offset in enumerate([0.010, 0.011, 0.050]):
        c = config.set_value(cfg, "devices.acc_0.calibration", {"offset_g": [offset, 0.0, 0.0], "sensitivity": [1.0, 1.0, 1.0],
                                                                "basis": "practice"})
        c = config.set_value(c, "devices.ct_test_pc.calibration", {"gain_a_per_v": 4.0, "basis": "practice"})
        folder = tmp_path / f"2027010{k + 1}T000000Z_cal"
        folder.mkdir()
        (folder / "config.json").write_text(json.dumps(c))
    history = caltrack.history(tmp_path)
    assert set(history.value) >= {"offset_g[0]", "sensitivity[2]", "gain_a_per_v"} and len(history.session.unique()) == 3
    table = caltrack.drift(history).set_index(["device", "value"])
    moved_row = table.loc[("acc_0", "offset_g[0]")]
    assert moved_row.change == pytest.approx(0.04) and moved_row.look and moved_row.times_changed == 2
    assert not table.loc[("ct_test_pc", "gain_a_per_v")].look and not table.loc[("acc_0", "sensitivity[0]")].look
