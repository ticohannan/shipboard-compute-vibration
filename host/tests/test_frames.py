# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import numpy as np
import pandas as pd
import pytest

from rigkit import config, frames, signals
from rigkit.conditions import ConditionLog, relative_wave_direction
from rigkit.pinode import gps_track, parse_rmc


def test_axis_maps_and_bad_ones():
    m = frames.axes_matrix({"x": "+y", "y": "-x", "z": "+z"})
    assert np.allclose(m @ [1, 0, 0], [0, 1, 0]) and np.allclose(m @ [0, 1, 0], [-1, 0, 0])
    with pytest.raises(ValueError, match="right-handed"):
        frames.axes_matrix({"x": "+x", "y": "+y", "z": "-z"})
    with pytest.raises(ValueError, match="must map"):
        frames.axes_matrix({"x": "+x", "y": "up", "z": "+z"})


def test_device_readings_turn_into_case_and_platform_axes(cfg, lib):
    assert config.validate(cfg, lib) == []
    # acc_motherboard stands on edge: its y arrow points up the case, its z arrow toward the right panel.
    in_case = frames.to_frame(cfg, "acc_motherboard", [[0.0, 1.0, 0.0], [0.0, 0.0, 1.0]], "case")
    assert np.allclose(in_case, [[0, 0, 1], [0, -1, 0]])
    with pytest.raises(frames.FrameUnknown, match="frames.case.rotation_deg"):
        frames.to_frame(cfg, "acc_motherboard", [[0, 1, 0]], "platform")
    # Once the case is placed (front panel facing port, 2 m ahead of the reference point) the chain is complete.
    placed = config.set_value(cfg, "frames.case.rotation_deg", {"yaw": 90, "pitch": 0, "roll": 0})
    placed = config.set_value(placed, "frames.case.position_m", [2.0, 0.5, 1.0])
    t = frames.device_transform(placed, "acc_gpu_end", "platform")
    assert t["missing"] == [] and np.allclose(t["position_m"], [2.0 - 0.10, 0.5 + 0.36, 1.18])
    assert np.allclose(frames.to_frame(placed, "acc_gpu_end", [[1, 0, 0]], "platform"), [[0, 1, 0]])  # case x is platform y
    table = frames.placement_table(placed).set_index("device")
    assert table.loc["acc_gpu_end", "platform_axes_known"] and not table.loc["imu_1", "platform_axes_known"]
    assert "devices.imu_1.mount.axes" in table.loc["imu_1", "missing"]


def test_frame_problems_are_reported(cfg, lib):
    bad = config.set_value(cfg, "devices.acc_gpu_end.mount.axes", {"x": "+x", "y": "+x", "z": "+z"})
    assert any("acc_gpu_end" in p and "right-handed" in p for p in config.validate(bad, lib))
    bad = config.set_value(cfg, "devices.acc_gpu_end.mount.frame", "rack")
    assert any("mount frame 'rack'" in p for p in config.validate(bad, lib))


def test_layout_drawing(cfg, lib):
    svg = frames.layout_svg(cfg, lib)
    assert svg.startswith("<svg") and "acc_gpu_end (accelerometer) on free end of the GPU card" in svg
    assert "no position yet: imu_1" in svg and "cam_0 (camera)" in svg and "stroke-dasharray" in svg
    assert "size_m is not set" in frames.layout_svg(config.set_value(cfg, "frames.case.size_m", None), lib)


def test_euler_order():
    r = frames.euler_matrix(90, 0, 0)
    assert np.allclose(r @ [1, 0, 0], [0, 1, 0])
    r = frames.euler_matrix(0, 10, 0)            # bow down by 10 degrees: the x axis dips
    assert r[2, 0] < 0


def test_relative_wave_direction():
    assert relative_wave_direction(90, 90) == 180          # waves from dead ahead: head seas
    assert relative_wave_direction(90, 270) == 0           # from astern: following seas
    assert relative_wave_direction(0, 90) == 90 and relative_wave_direction(0, 270) == 90
    assert relative_wave_direction(350, 20) == 150


def test_condition_log_entries_corrections_series_and_segments(tmp_path):
    log = ConditionLog(tmp_path / "trial" / "conditions.jsonl")
    log.operation("test start", at="2026-12-22T15:00:00Z", ends_steady=False)
    log.operation("generator 2 on", at="2026-12-22T15:20:00Z")
    log.condition("2026-12-22T15:00:00Z", "2026-12-22T15:40:00Z", heading_deg=135, wave_rel_deg=180, wave_height_m=0.4,
                  state="at anchor")
    log.condition("2026-12-22T15:40:00Z", None, wave_rel_deg=90, state="drifting")
    # Later, from the pilot's log: the heading in the first ten minutes was different.
    log.condition("2026-12-22T15:00:00Z", "2026-12-22T15:10:00Z", source="pilot log", heading_deg=120)

    at = log.at(["2026-12-22T15:05:00Z", "2026-12-22T15:30:00Z", "2026-12-22T15:50:00Z"])
    assert list(at.heading_deg)[:2] == [120, 135] and pd.isna(at.heading_deg.iloc[2])
    assert list(at.heading_deg_source)[:2] == ["pilot log", "operator"]
    assert list(at.wave_rel_deg) == [180, 180, 90] and list(at.state) == ["at anchor", "at anchor", "drifting"]

    # A file from another instrument, whose clock was 2 s slow, fills what nobody typed in.
    csv = tmp_path / "logger.csv"
    csv.write_text("time,SOG,COG\n2026-12-22 15:04:58,0.4,200\n2026-12-22 15:29:58,0.5,210\n")
    log.register_series("position logger", csv, "time", {"SOG": "speed_kn", "COG": "course_deg"}, source="handheld",
                        clock_offset_s=2.0)
    at = log.at(["2026-12-22T15:05:00Z", "2026-12-22T15:30:00Z", "2026-12-22T15:50:00Z"])
    assert list(at.course_deg)[:2] == [200, 210] and pd.isna(at.course_deg.iloc[2])
    assert at.course_deg_source.iloc[0] == "position logger" and (tmp_path / "trial" / "external" / "logger.csv").exists()

    seg = log.steady_segments("2026-12-22T15:00:00Z", "2026-12-22T16:00:00Z", min_s=300)
    assert list(seg.seconds) == [600, 600, 1200, 1200]      # cut at the correction, the generator, the change to drifting
    assert list(seg.state) == ["at anchor"] * 3 + ["drifting"]
    assert list(log.operations().text) == ["test start", "generator 2 on"]


def test_band_split_separates_slow_motion_from_vibration():
    rate = 200.0
    t = np.arange(int(rate * 120)) / rate
    slow, fast = 0.10 * np.sin(2 * np.pi * 0.3 * t), 0.02 * np.sin(2 * np.pi * 30 * t)
    low, high = signals.band_split(1.0 + slow + fast, rate, split_hz=5.0)
    mid = slice(2000, -2000)
    assert np.max(np.abs(low[mid] - slow[mid])) < 0.002 and np.max(np.abs(high[mid] - fast[mid])) < 0.002
    assert abs(signals.significant_amplitude(low) - 2 * 0.10 / np.sqrt(2)) < 0.003


def test_gravity_reading_of_a_tilted_sensor_is_removed():
    g = signals.gravity_in_sensor([0, 10, 0], [0, 0, 10])
    assert np.allclose(g[0], [0, 0, 1]) and np.isclose(g[1, 1], np.sin(np.radians(10))) and np.isclose(g[2, 0], -np.sin(np.radians(10)))
    roll = 5 * np.sin(np.linspace(0, 6, 50))
    reading = signals.gravity_in_sensor(roll, np.zeros(50)) + [0.0, 0.03, 0.0]     # a real 0.03 g sideways push
    assert np.allclose(signals.remove_gravity(reading, roll, np.zeros(50)), [0.0, 0.03, 0.0])


def test_gps_sentences_give_a_track():
    rmc = "$GPRMC,123519,A,4807.038,N,01131.000,E,022.4,084.4,230394,003.1,W*6A"
    fix = parse_rmc(rmc)
    assert fix["valid"] and abs(fix["lat_deg"] - 48.1173) < 1e-4 and abs(fix["lon_deg"] - 11.516667) < 1e-5
    assert fix["speed_kn"] == 22.4 and fix["course_deg"] == 84.4 and fix["utc"] == "2094-03-23T12:35:19Z"
    assert parse_rmc(rmc.replace("022.4", "022.5")) is None                     # checksum no longer fits

    class FakeRun:
        events = [(1, rmc), (2, "$GPGGA,garbage*00"), (3, "not a sentence")]

    track = gps_track(FakeRun())
    assert len(track) == 1 and track.course_deg.iloc[0] == 84.4
