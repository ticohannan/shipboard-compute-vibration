# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Analysis tools against a practice session whose content is known."""
import numpy as np
import pytest

from rigkit import analysis, burst, environment, motion, practice, quality
from rigkit.dataset import Dataset

SECONDS = 48.0


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    from rigkit import config

    folder = tmp_path_factory.mktemp("practice")
    cfg = config.load(pytest.importorskip("conftest").EXAMPLE)
    truth = practice.make_session(folder, cfg, seconds=SECONDS, faults=True, seed=3)
    return Dataset(folder), truth


def test_practice_session_reads_as_a_dataset(made):
    ds, truth = made
    assert ds.simulated and ds.problems == [] and abs(ds.duration_s - SECONDS) < 0.2
    assert {c["node"] for c in ds.clocks} == {"pi", "teensy_a", "teensy_b"}
    assert all(c["time_marks"] >= 40 and c["residual_rms_us"] < 5 for c in ds.clocks)
    gps = ds.gps()
    assert len(gps) == int(SECONDS) and abs(gps.course_deg.iloc[0] - truth["course_deg"]) < 1e-6
    track = motion.course_table(gps)
    assert abs(np.nanmedian(track.course_from_fixes_deg) - 90.0) < 1.0
    assert abs(np.nanmedian(track.speed_from_fixes_kn) - truth["speed_kn"]) < 0.5


def test_band_levels_add_up_and_follow_the_session(made):
    ds, truth = made
    x = np.random.default_rng(0).standard_normal((4000, 2))
    bands = analysis.band_rms(x, 1000.0)
    assert np.allclose(np.sqrt((bands**2).sum(axis=0)), x.std(axis=0), rtol=1e-9)        # Parseval
    tone = np.sin(2 * np.pi * 50 * np.arange(4000) / 1000.0)
    assert abs(analysis.band_rms(tone, 1000.0, [(40, 60)])[0, 0] - 1 / np.sqrt(2)) < 1e-6
    levels = analysis.level_table(ds, "acc_0", window_s=4.0)
    assert len(levels) == 12 and levels.attrs["unit"] == "g" and levels.gaps.sum() == 0
    quiet = levels[levels.crest < 5]                                  # windows without a slam
    assert quiet.rms.iloc[-1] > 1.3 * quiet.rms.iloc[0]               # the sea grows through the session
    assert (levels.crest > 8).sum() == len(truth["slam_times_s"])     # each slam stands out in one window
    lines = levels["rms_20_200Hz"]                                    # the machinery lines do not grow
    assert abs(lines[levels.crest < 5].iloc[0] - np.hypot(*truth["line_amplitude_g"]) * np.sqrt(1 + 0.36 + 0.64) / np.sqrt(2)) < 0.004


def test_errors_against_vibration_level(made):
    ds, truth = made
    levels = analysis.level_table(ds, "acc_0", window_s=4.0, sample_s=1.0)
    _header, jobs = burst.read_results(ds.folder / "testpc" / "burst.jsonl")
    joined = analysis.join_jobs(levels, jobs)
    assert joined.jobs.sum() == truth["jobs"] and joined.failed.sum() == len(truth["failed_times_s"])
    by = analysis.failure_rate_by_level(joined, "rms_0_2Hz", bins=3)
    assert by.jobs.sum() == truth["jobs"] and list(by.windows) == [4, 4, 4]
    assert by.failed_share.iloc[-1] > by.failed_share.iloc[0]         # built in: more errors in the rough part
    assert (by.share_low <= by.failed_share).all() and (by.failed_share <= by.share_high).all()
    result = analysis.compare_extremes(by)
    assert result["failures"] == by.failed.iloc[0] + by.failed.iloc[-1] and 0 <= result["p_value"] <= 1
    assert analysis.wilson(0, 100)[0] == 0.0 and 0.02 < analysis.wilson(0, 100)[1] < 0.05
    lo, hi = analysis.poisson_interval(3, 2.0)
    assert lo < 1.5 < hi and analysis.poisson_interval(0, 1.0)[0] == 0.0
    fixed = analysis.failure_rate_by_level(joined, "rms", bins=[0, 0.05, 10])
    assert len(fixed) == 2 and fixed.jobs.sum() == truth["jobs"]
    nothing = analysis.compare_extremes(analysis.failure_rate_by_level(joined.assign(failed=0), "rms", bins=2))
    assert np.isnan(nothing["p_value"]) and "too few" in nothing["note"]


def test_level_before_events_against_baseline(made):
    ds, truth = made
    result = analysis.before_events(ds, "acc_0", [t + 0.3 for t in truth["slam_times_s"]], before_s=0.5, baseline=40,
                                    exclude_s=2.0)
    assert len(result["events"]) == len(truth["slam_times_s"]) and len(result["baseline"]) == 40
    assert result["ratio"] > 3 and result["p_value"] < 0.01
    calm = analysis.before_events(ds, "acc_0", [5.0, 9.0, 13.0], before_s=0.5, baseline=40, band=(20, 200))
    assert 0.8 < calm["ratio"] < 1.25 and calm["p_value"] > 0.05      # nothing special before made-up times


def test_transmissibility_finds_the_built_in_resonance(made):
    ds, truth = made
    tr = analysis.transmissibility(ds, "acc_0", "acc_1", start=22, seconds=24, resolution_hz=0.5)
    assert tr.attrs["valid_to_hz"] > 6000 and tr.frequency_hz.max() <= tr.attrs["valid_to_hz"]
    found = analysis.resonances(tr, "z", f_max=1000)
    assert len(found) == 1
    assert abs(found[0]["frequency_hz"] - truth["resonance_hz"]) < 2.0
    assert 0.75 * truth["resonance_q"] < found[0]["gain"] < 1.2 * truth["resonance_q"]
    assert 0.6 * truth["resonance_q"] < found[0]["q"] < 1.4 * truth["resonance_q"]
    low = tr[(tr.frequency_hz > 25) & (tr.frequency_hz < 35)]
    assert abs(low.gain_z.median() - 1.0) < 0.25                      # well below the resonance the two move together
    same = analysis.transmissibility(ds, "acc_0", "acc_2", start=22, seconds=10, resolution_hz=2)
    band = same[(same.frequency_hz > 20) & (same.frequency_hz < 1000)]
    assert abs(band.gain_x.median() - 0.5) < 0.05 and band.coherence_x.median() > 0.9
    with pytest.raises(ValueError):
        analysis.aligned(ds, ["acc_0", "acc_1"], start=500, seconds=1)


def test_environment_spectrum_profile_and_shock_response(made):
    ds, truth = made
    stats = environment.psd_statistics(ds, "acc_0", window_s=4.0, resolution_hz=2.0, start=0, end=44)
    f, mean, top = stats["frequency_hz"], stats["mean"][:, 2], stats["max"][:, 2]
    assert stats["windows"] == 11 and (top >= mean).all() and (stats["p95"][:, 2] >= stats["p50"][:, 2]).all()
    part = ds.read("acc_0", start=4, seconds=4)
    # The area under the mean density is the mean square of the samples: checked on the stretch before the
    # first slam (a short transient is weighted by where it falls in the segments) and above the slow
    # motion (which half-second segments cannot hold).
    calm = environment.psd_statistics(ds, "acc_0", window_s=4.0, resolution_hz=2.0, start=0, end=12)
    direct = np.sqrt(np.mean([analysis.band_rms(ds.read("acc_0", start=k * 4, seconds=4).data[:, 2], part.rate_hz, [(6, None)])[0, 0] ** 2
                              for k in range(3)]))
    assert calm["windows"] == 3 and abs(environment.grms(f, calm["mean"][:, 2], 6) - direct) < 0.03 * direct
    env = environment.envelope(f, top, 5, 2000, points=8)
    line = np.exp(np.interp(np.log(f[(f >= env.frequency_hz.iloc[0]) & (f <= env.frequency_hz.iloc[-1])]),
                            np.log(env.frequency_hz), np.log(env.psd)))
    bands_f, bands_p = environment.band_average(f, top, 6, 5, 2000)
    at_bands = np.exp(np.interp(np.log(bands_f), np.log(env.frequency_hz), np.log(env.psd)))
    assert (at_bands >= bands_p * 10 ** 0.3 * 0.999).all()            # above every band by the 3 dB margin
    assert env.attrs["grms"] > env.attrs["grms_data"] and len(line) > 100
    assert {round(t["frequency_hz"]) for t in env.attrs["tones"]} >= {30, 120}
    bare = environment.envelope(f, top, 5, 2000, points=8, remove_tones=True)
    assert bare.attrs["tones_removed"] and bare.attrs["grms"] < env.attrs["grms"]
    assert abs(environment.profile_grms([10, 100], [0.01, 0.01]) - np.sqrt(0.9)) < 1e-9
    assert abs(environment.profile_grms([10, 20], [0.01, 0.02]) - np.sqrt(0.5 * 0.03 * 10)) < 1e-6     # +3 dB/octave: a ramp
    assert np.allclose(environment.time_compression([1.0], 3600.0, 3600.0), [1.0])
    assert environment.time_compression([1.0], 7200.0, 3600.0, m=7.5)[0] == pytest.approx(2 ** (2 / 7.5))
    # shock response: a half sine of 1 g lasting 10 ms
    rate = 20000.0
    pulse = np.concatenate([np.zeros(100), np.sin(np.pi * np.arange(200) / 200), np.zeros(4000)])
    fs, response = environment.srs(pulse, rate, q=10)
    assert fs.max() <= rate / 10 and 1.5 < response.max() < 1.8       # a half sine peaks near 1.65 at Q = 10
    assert 60 < fs[np.argmax(response)] < 110                         # at about 0.8 / pulse length
    assert abs(response[-1] - 1.0) < 0.12                             # stiff systems just follow the pulse
    slam = ds.read("acc_0", start=truth["slam_times_s"][0] - 0.2, seconds=1.0).data[:, 2]
    fs, response = environment.srs(slam - slam.mean(), part.rate_hz)
    assert abs(fs[np.argmax(response)] - truth["slam_hz"]) < 25


def test_ship_motion_from_the_inertial_sensor(made):
    ds, truth = made
    table = motion.motion_table(ds, "imu_0", window_s=16.0)
    assert len(table) == 3
    mid = table.iloc[1]
    strength = practice.sea(24.0, SECONDS)
    assert abs(mid.roll_rms_deg - truth["roll_amplitude_deg"] * strength / np.sqrt(2)) < 0.25
    assert abs(mid.pitch_rms_deg - truth["pitch_amplitude_deg"] * strength / np.sqrt(2)) < 0.15
    assert abs(mid.roll_period_s - truth["roll_period_s"]) < 0.5 and abs(mid.pitch_period_s - truth["pitch_period_s"]) < 0.5
    assert abs(mid.heave_significant_m - 4 * truth["heave_amplitude_m"] * strength / np.sqrt(2)) < 0.25
    assert abs(mid.heave_period_s - truth["heave_period_s"]) < 0.7
    assert table.roll_rms_deg.iloc[2] > table.roll_rms_deg.iloc[0]
    # the pieces on their own
    t = np.arange(0, 60, 0.05)
    roll = 5 * np.sin(2 * np.pi * t / 9.0)
    from rigkit.signals import gravity_in_sensor
    acc = gravity_in_sensor(roll, np.zeros_like(roll))
    gyro = np.stack([np.gradient(roll, t), np.zeros_like(t), np.zeros_like(t)], axis=1)
    got_roll, got_pitch = motion.attitude(acc, gyro, 20.0)
    assert np.abs(got_roll - roll)[200:].max() < 0.2 and np.abs(got_pitch).max() < 0.05
    slow, _ = motion.attitude(acc, None, 20.0, tau_s=0.5)
    assert np.abs(slow - roll)[200:].max() < 2.0                       # without rates: only as fast as the low-pass
    z = 0.7 * np.sin(2 * np.pi * t / 6.0)
    up = -0.7 * (2 * np.pi / 6.0) ** 2 * np.sin(2 * np.pi * t / 6.0) / motion.G
    assert np.abs(motion.heave(up, 20.0) - z)[300:-300].max() < 0.05
    assert abs(motion.dominant_period(z, 20.0) - 6.0) < 0.2 and np.isnan(motion.dominant_period(z[:10], 20.0))
    raw = np.ones((4, 6)) * 1000
    acc_g, gyro_dps = motion.imu_units({"devices": {"i": {"settings": {"accel_full_scale_g": 4, "gyro_full_scale_dps": 500}}}}, "i", raw)
    assert np.allclose(acc_g, 0.122) and np.allclose(gyro_dps, 17.5)


def test_quality_check_finds_the_built_in_faults(made, tmp_path):
    ds, truth = made
    q = quality.check(ds)
    assert q.verdict == "fail"
    by = {}
    for f in q.findings:
        by.setdefault(f["subject"], []).append(f["text"])
    bad = "acc_2"
    assert any("gap" in t for t in by[bad]) and any("end of the range" in t for t in by[bad]) and any("does not change" in t for t in by[bad])
    assert "acc_0" not in by and "acc_1" not in by and "imu_0" not in by           # slams are not spikes, motion is not a fault
    row = q.sensors.set_index("device").loc[bad]
    assert row.gaps == 1 and 0.8 < row.lost_s < 1.1 and row.state == "fail" and row.clipped_share > 0
    good = q.sensors.set_index("device").loc["acc_0"]
    assert good.state == "ok" and good.coverage > 0.99 and abs(good.rate_error) < 1e-3 and abs(good.mean_magnitude_g - 1) < 0.02
    assert q.testpc["wrong_result"] == len(truth["failed_times_s"]) and (q.clocks.time_marks > 40).all()
    path = q.save(tmp_path)
    assert path.read_text(encoding="utf-8").count("<table") >= 4 and "SIMULATED" in path.read_text(encoding="utf-8")
    import json
    saved = json.loads((tmp_path / "quality.json").read_text())
    assert saved["verdict"] == "fail" and len(saved["sensors"]) == len(q.sensors)
    clean = quality.check(ds, limits={"lost_share_fail": 1.0, "clip_fail": 1.0, "flat_s_fail": 1e9, "clip_warn": 1.0, "lost_s_warn": 1e9})
    assert clean.verdict in ("pass", "pass with warnings")


def test_session_report_is_one_file_with_everything_in_it(made, tmp_path):
    import shutil

    from rigkit import report

    ds, _truth = made
    folder = tmp_path / "copy"
    shutil.copytree(ds.folder, folder)
    path = report.session_report(folder)
    text = path.read_text(encoding="utf-8")
    assert path.name == "report.html" and "SIMULATED DATA" in text
    for heading in ("Recording quality", "Level against time", "Vibration spectra", "Motion at imu_0",
                    "Load jobs against vibration level", "Marks", "Sensors", "Clocks", "Files", "Configuration"):
        assert f"<h2>{heading}</h2>" in text, heading
    assert text.count("data:image/png;base64,") == 3
    assert "http://" not in text and "https://" not in text and "<script" not in text      # nothing fetched from outside
    assert "<h2>The rig as configured</h2>" in text and (path.parent / "rig.html").stat().st_size > 10000
    assert (folder / "report.json").exists()
    assert report.table_html(None).startswith("<p") and "&lt;b&gt;" in report.page("<b>", [("x", "y")])


def test_windows_near_power_events_are_flagged_and_split(made):
    import pandas as pd

    ds, truth = made
    levels = analysis.level_table(ds, "acc_0", window_s=4.0, sample_s=1.0)
    _header, jobs = burst.read_results(ds.folder / "testpc" / "burst.jsonl")
    joined = analysis.join_jobs(levels, jobs)
    t0 = float(levels.attrs["t0_utc"])
    notes = pd.DataFrame({"utc": pd.to_datetime([t0 + 10.0, t0 + 30.0, t0 + 40.0], unit="s", utc=True),
                          "text": ["UPS on battery", "Course change", "cups put away"]})
    times = analysis.event_times(notes)
    assert len(times) == 1 and abs(times[0] - (t0 + 10.0)) < 1e-3      # whole words only: "cups" is not "UPS"
    assert len(analysis.event_times(notes.iloc[:0])) == 0
    mixed = notes.assign(source=["operator", "operator", "operator"])
    mixed.loc[len(mixed)] = [mixed.utc.iloc[0], "Kernel-Power: restarted without a clean shutdown", "windows"]
    assert len(analysis.event_times(mixed)) == 1 and len(analysis.event_times(mixed, source=None)) == 2
    # The stretch 8.1 s to 15.9 s touches two windows. Its ends are kept off the window edges at 8 s and 16 s,
    # because window starts come from the loggers' time stamps and sit some microseconds off the round figures.
    near = analysis.flag_windows(joined, times, before_s=1.9, after_s=5.9)
    assert list(near.t_s[near.near_event].round(3)) == [8.0, 12.0]
    split = analysis.split_by_flag(near)
    assert split["flagged"]["windows"] == 2 and split["other"]["windows"] == len(levels) - 2
    assert split["flagged"]["jobs"] + split["other"]["jobs"] == truth["jobs"]
    assert split["flagged"]["failed"] + split["other"]["failed"] == len(truth["failed_times_s"])
    none = analysis.split_by_flag(analysis.flag_windows(joined, []))
    assert none["flagged"]["jobs"] == 0 and np.isnan(none["flagged"]["failed_share"])
