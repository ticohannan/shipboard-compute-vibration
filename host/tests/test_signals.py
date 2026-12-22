# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import numpy as np
import pytest

from rigkit import onewire, serialcsv, session, signals
from rigkit.capture import read_capture, write_capture


def test_six_position_calibration_recovers_offset_and_sensitivity():
    offset, sens = np.array([0.05, -0.03, 0.10]), np.array([1.02, 0.98, 1.01])
    means = {}
    for i, axis in enumerate("xyz"):
        for sign in (+1, -1):
            g = np.zeros(3)
            g[i] = sign
            means[("+" if sign > 0 else "-") + axis] = tuple(g * sens + offset)
    cal = signals.six_position_calibration(means)
    assert np.allclose(cal["offset_g"], offset) and np.allclose(cal["sensitivity"], sens)
    assert np.allclose(signals.apply_calibration(means["+z"], cal), [0, 0, 1])
    with pytest.raises(ValueError):
        signals.six_position_calibration({"+x": (1, 0, 0)})


def test_tilt_angles():
    roll, pitch = signals.tilt_deg(0, np.sin(np.radians(10)), np.cos(np.radians(10)))
    assert abs(roll - 10) < 1e-9 and abs(pitch) < 1e-9
    roll, pitch = signals.tilt_deg(-np.sin(np.radians(20)), 0, np.cos(np.radians(20)))
    assert abs(pitch - 20) < 1e-9 and abs(roll) < 1e-9


def test_spectrum_finds_the_line_and_its_rms():
    rate = 26667
    t = np.arange(rate * 2) / rate
    x = 1.0 + 0.05 * np.sin(2 * np.pi * 120 * t)
    assert abs(signals.dominant_frequency(x, rate) - 120) <= 1
    assert abs(signals.band_rms(x, rate, 100, 140) - 0.05 / np.sqrt(2)) < 0.002


def test_microphone_levels_and_settings():
    rate = 44100
    t = np.arange(rate) / rate
    rng = np.random.default_rng(0)
    quiet = 10 ** (-65 / 20) * rng.standard_normal(rate)
    loud = 10 ** (-30 / 20) * np.sqrt(2) * np.sin(2 * np.pi * 240 * t)
    q, l = signals.microphone_levels(quiet, rate), signals.microphone_levels(loud, rate)
    assert abs(q["rms_dbfs"] + 65) < 0.5 and abs(l["rms_dbfs"] + 30) < 0.1 and not l["clipped"]
    assert abs(l["approx_spl_db"] - 93) < 0.2          # -30 dBFS is 1 dB under the 94 dB SPL point at -29 dBFS
    s = signals.microphone_settings(q, l)
    assert abs(s["digital_gain_db"] - 15) < 0.2        # peak -27 dBFS raised to -12 dBFS
    assert s["threshold_separates_quiet_from_loud"]


def test_divider_and_current_calibration(cfg):
    comps = cfg["devices"]["ct_test_pc"]["components"]
    report = signals.divider_report(comps, 5.0)
    # Same figures as docs/bringup/cr4110-teensy41.md: ratio 0.643, 3.21 V, 5.13 V, 28 kOhm, about 250 Hz.
    assert round(report["ratio"], 3) == 0.643 and round(report["pin_v_at_full_scale"], 2) == 3.21
    assert round(report["source_v_that_reaches_pin_limit"], 2) == 5.13 and report["load_on_source_ohm"] == 28000
    assert 240 < report["low_pass_corner_hz"] < 255 and report["safe"]
    assert signals.nominal_current_gain(10) == 2.0 and signals.nominal_current_gain(20, turns=2) == 2.0
    fit = signals.fit_current_calibration([0.02, 1.27, 2.52, 3.77], [0.0, 2.5, 5.0, 7.5])
    assert abs(fit["gain_a_per_v"] - 2.0) < 1e-6 and abs(fit["offset_a"] + 0.04) < 1e-6


def test_capture_file_round_trip():
    raw = (np.arange(30).reshape(10, 3) - 15).astype("int16")
    blob = write_capture({"device": "d", "rate_hz": 100.0, "channels": ["x", "y", "z"], "dtype": "int16",
                          "scale": 0.5, "unit": "g"}, raw)
    header, frame = read_capture(blob)
    assert header["unit"] == "g" and np.allclose(frame[["x", "y", "z"]].values, raw * 0.5)
    assert np.allclose(frame.t_s.values, np.arange(10) / 100)
    with pytest.raises(ValueError):
        read_capture(b"nope" + blob[4:])


def test_bringup_sketch_output_is_parsed():
    lines = ["iis3dwb_x3_bringup start", "sensor 0 (CS pin 10): WHO_AM_I=0x7B OK",
             "sensor,samples_per_s,mean_x_g,mean_y_g,mean_z_g,rms_x_mg,rms_y_mg,rms_z_mg,tagErr,ovr",
             "0,26775,0.012,-0.004,1.003,2.1,2.0,3.4,0,0", "# note", "1,26852,0.020,0.001,0.998,2.2,1.9,3.1,0,0", ""]
    frame, notes = serialcsv.parse_lines(lines)
    assert list(frame.samples_per_s) == [26775, 26852] and frame.shape == (2, 10)
    assert "# note" in notes and notes[0] == "iis3dwb_x3_bringup start"
    frame, _ = serialcsv.parse_lines(["t_ms,probe0_C,probe1_C", "1000,21.5,CRC_ERR", "2000,21.6,21.4"])
    assert frame.probe1_C.tolist() == ["CRC_ERR", 21.4]


def test_w1_slave_parsing():
    good = "72 01 4b 46 7f ff 0e 10 57 : crc=57 YES\n72 01 4b 46 7f ff 0e 10 57 t=23125\n"
    assert onewire.parse_w1_slave(good) == {"crc_ok": True, "temp_c": 23.125, "note": ""}
    bad = good.replace("YES", "NO")
    assert onewire.parse_w1_slave(bad)["temp_c"] is None
    assert "power-on" in onewire.parse_w1_slave(good.replace("t=23125", "t=85000"))["note"]


def test_camera_checks():
    cv2 = pytest.importorskip("cv2")
    from rigkit import camera

    img = np.full((480, 640), 128, np.uint8)
    for k, (x, y) in enumerate([(50, 50), (400, 60), (200, 300)]):
        tag = camera.make_tag(k, 100)
        img[y:y + 100, x:x + 100] = np.where(tag > 127, 215, 35)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    result = camera.assess(img, expected_ids=[0, 1, 2])
    assert result["ok"], result["problems"]
    assert [t["id"] for t in result["tags"]] == [0, 1, 2] and all(95 < t["side_px"] < 105 for t in result["tags"])
    assert any("tags not found: [5]" in p for p in camera.assess(img, expected_ids=[0, 5])["problems"])
    dark = camera.assess((img * 0.15).astype(np.uint8), expected_ids=[0, 1, 2])
    assert not dark["ok"] and any("too dark" in p for p in dark["problems"])
    shifted = np.roll(img, 4, axis=1)
    track = camera.track_displacement([img, shifted])
    assert abs(track[0]["dx_px"][1] - 4) < 0.3 and abs(track[0]["dy_px"][1]) < 0.3


def test_sessions_record_changes(cfg, tmp_path):
    from datetime import datetime, timezone

    from rigkit import config

    first = session.new_session(cfg, tmp_path, now=datetime(2026, 12, 22, 15, 0, 0, tzinfo=timezone.utc))
    assert first.folder.name == "20261222T150000Z_bench_example" and first.config["experiment"]["parent"] is None
    changed = config.set_value(first.config, "devices.acc_gpu_end.settings.full_scale_g", 16)
    second = session.new_session(changed, tmp_path, parent=first,
                                 now=datetime(2026, 12, 22, 17, 30, 0, tzinfo=timezone.utc))
    entry = second.entries()[0]
    assert entry["changes"] == [{"path": "devices.acc_gpu_end.settings.full_scale_g", "old": 4, "new": 16}]
    assert second.config["experiment"]["parent"] == config.config_hash(first.config)
    assert session.latest_session(tmp_path).folder == second.folder
