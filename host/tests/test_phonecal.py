# Copyright (c) 2026, McKay Roach. BSD 3-Clause License, see LICENSE.
"""Accelerometers compared under a phone's vibration: made-up records whose answer is known."""
import json

import numpy as np
import pytest

from rigkit import caltrack, config, phonecal
from rigkit.dataset import Dataset
from rigkit.runfile import RunWriter

RATE = 26667.0
TRUE = np.array((1.03, 0.97, 1.01))


@pytest.fixture(scope="module")
def placements():
    return phonecal.measure(phonecal.simulate(TRUE, seed=1))


def test_a_known_tone_reads_its_frequency_and_level():
    t = np.arange(int(2 * RATE)) / RATE
    x = np.stack([0.3 * np.sin(2 * np.pi * 183.3 * t), 0.4 * np.sin(2 * np.pi * 183.3 * t), np.ones_like(t)], axis=1)
    m = phonecal.tone(x + 0.003 * np.random.default_rng(0).standard_normal(x.shape), RATE)
    assert m["problems"] == [] and m["frequency_hz"] == pytest.approx(183.3, abs=0.3)
    assert m["rms_g"][:2] == pytest.approx([0.3 / np.sqrt(2), 0.4 / np.sqrt(2)], rel=2e-3) and m["rms_g"][2] < 0.002
    assert m["total_g"] == pytest.approx(0.5 / np.sqrt(2), rel=2e-3)


@pytest.mark.parametrize("options", [{}, {"directions": 3}, {"pulse_s": (0.6, 0.4), "seconds": 4.0}, {"frequency_hz": 231.0},
                                     {"level_g": 0.05}])
def test_the_sensitivity_of_each_axis_is_recovered(options):
    got = phonecal.fit(phonecal.measure(phonecal.simulate(TRUE, seed=2, **options)))
    assert got["usable"] and got["swapped"], got["problems"]
    assert got["sensitivity"] == pytest.approx(TRUE, rel=2e-3)
    assert 0.01 <= max(got["uncertainty"]) < 0.02


def test_changing_places_cancels_the_plates_uneven_motion(placements):
    rows = phonecal.compare(placements)
    assert all(r["place_effect"] == pytest.approx(1.15, rel=0.02) for r in rows)
    assert all(0.96 < r["ratio"] < 1.04 and r["frequency_ratio"] == pytest.approx(1.0, abs=1e-3) for r in rows)
    once = phonecal.fit([p[:1] for p in placements])        # without it all of the plate's 15 % goes into the result
    assert not once["swapped"] and once["sensitivity"] == pytest.approx(1.15 * TRUE, rel=0.01)
    assert any("places were not changed" in line for line in phonecal.judge(once))


def test_measurements_that_cannot_be_used_say_why():
    good = phonecal.simulate(seed=3, directions=3)[0][0][1]

    def why(x, rate=RATE, **options):
        return " ".join(phonecal.tone(x, rate, **options)["problems"])

    assert why(good) == ""
    assert "too short" in why(good[:20000])
    assert "clipped" in why(good, full_scale_g=1.2)
    assert "too slow" in why(good[::133], RATE / 133) and "too slow" in why(good[::133], RATE / 133, near_hz=175.0)
    still = phonecal.simulate(seed=3, directions=3, level_g=0.0)[0][0][1]
    assert "too weak" in why(still)
    assert "not steady" in why(np.concatenate([good[:16000], still]))
    with pytest.raises(ValueError):
        phonecal.tone(good[:, 0], RATE)
    with pytest.raises(ValueError):
        phonecal.tone(np.full((60000, 3), np.nan), RATE)


def test_a_quiet_record_shows_a_machines_line_at_the_phones_frequency():
    rng = np.random.default_rng(4)
    t = np.arange(int(4 * RATE)) / RATE
    x_axis = np.array([1.0, 0.0, 0.0])
    phone = 0.2 * np.sin(2 * np.pi * 175.0 * t)[:, None] * x_axis

    def measured(hum_g):
        hum = hum_g * np.sin(2 * np.pi * 172.0 * t)[:, None] * x_axis + 0.003 * rng.standard_normal((len(t), 3))
        return phonecal.tone(hum + phone, RATE), phonecal.tone(hum + phone, RATE, quiet=hum)

    alone, checked = measured(0.01)
    assert checked["problems"] == [] and checked["total_g"] * np.sqrt(2) == pytest.approx(0.2, rel=0.01)
    alone, checked = measured(0.05)                     # a quarter of the phone's level: only the quiet record shows it
    assert alone["problems"] == [] and "too weak" in checked["problems"][0]


def test_one_sensor_at_a_time_with_the_reference_before_and_after(placements):
    before = placements[0][0][0]
    louder = {**before, "rms_g": [1.02 * v for v in before["rms_g"]], "total_g": 1.02 * before["total_g"], "problems": []}
    both = phonecal.bracket(before, louder)
    assert both["total_g"] == pytest.approx(1.01 * before["total_g"], rel=1e-3) and both["drift"] == pytest.approx(0.02)
    assert not both["problems"] and before["problems"] == []
    far = {**louder, "rms_g": [1.2 * v for v in before["rms_g"]], "total_g": 1.2 * before["total_g"]}
    assert "level changed by +20 %" in phonecal.bracket(before, far)["problems"][0] and before["problems"] == []


def test_too_few_directions_and_a_loose_sensor_are_refused(placements):
    assert not phonecal.fit(placements[:2])["usable"] and not phonecal.fit([])["usable"]
    same = phonecal.fit([placements[0]] * 3)
    assert not same["usable"] and same["sensitivity"] is None and "too few directions" in same["problems"][0]
    ref, dev = placements[3][0]
    loose = {**dev, "rms_g": [1.4 * v for v in dev["rms_g"]], "total_g": 1.4 * dev["total_g"]}
    bad = phonecal.fit(placements[:3] + [[(ref, loose), placements[3][1]]])
    assert not bad["usable"] and "disagree" in bad["problems"][0]
    other = {**dev, "frequency_hz": 1.3 * dev["frequency_hz"]}
    assert "different frequencies" in phonecal.fit(placements[:3] + [[(ref, other)]])["problems"][0]


def test_storing_keeps_the_gravity_calibration(cfg, placements):
    got = phonecal.fit(placements)
    with pytest.raises(ValueError, match="six positions"):
        phonecal.store(cfg, "acc_1", got, "acc_0")
    gravity = {"offset_g": [0.0, 0.0, 0.0], "sensitivity": [1.0, 1.0, 1.0], "basis": "measured, six-position"}
    cfg = config.set_value(cfg, "devices.acc_0.calibration", gravity)
    cfg = config.set_value(cfg, "devices.acc_1.calibration", {**gravity, "sensitivity": [1.03, 0.97, 1.01]})
    new = phonecal.store(cfg, "acc_1", got, "acc_0", date="2026-01-01")
    cal = new["devices"]["acc_1"]["calibration"]
    assert cal["sensitivity"] == [1.03, 0.97, 1.01] and cal["basis"] == "measured, six-position"
    assert cal["phone"]["sensitivity"] == pytest.approx(TRUE, rel=2e-3) and cal["phone"]["reference"] == "acc_0"
    assert "phone" not in cfg["devices"]["acc_1"]["calibration"]
    said = phonecal.judge(got, cal)
    assert len(said) == 3 and all("agrees" in line and "gravity" in line for line in said)
    assert any("LOOK" in line for line in phonecal.judge(got, {"sensitivity": [1.15, 0.97, 1.01]}))

    replaced = phonecal.store(cfg, "acc_1", got, "acc_0", replace=True)
    assert replaced["devices"]["acc_1"]["calibration"]["sensitivity"] == pytest.approx(TRUE, rel=2e-3)
    assert replaced["devices"]["acc_1"]["calibration"]["offset_g"] == [0.0, 0.0, 0.0]
    with pytest.raises(ValueError, match="itself calibrated with a phone"):
        phonecal.store(replaced, "acc_2", got, "acc_1", replace=True)
    with pytest.raises(ValueError, match="not to replace"):
        phonecal.store(cfg, "acc_1", phonecal.fit([p[:1] for p in placements]), "acc_0", replace=True)
    with pytest.raises(ValueError, match="own reference"):
        phonecal.store(cfg, "acc_0", got, "acc_0")
    with pytest.raises(ValueError, match="not stored"):
        phonecal.store(cfg, "acc_1", phonecal.fit(placements[:2]), "acc_0")


def test_from_a_recorded_run(cfg, tmp_path):
    """One run holds both sensors at once: the reference is read with its calibration, the device without."""
    offset, scale = np.array([0.1, 0.0, -0.05]), np.array([1.02, 0.99, 1.0])
    cfg = config.set_value(cfg, "devices.acc_0.calibration", {"offset_g": offset.tolist(), "sensitivity": scale.tolist()})
    cfg = config.set_value(cfg, "devices.acc_1.calibration", {"offset_g": [0, 0, 0], "sensitivity": [2.0, 2.0, 2.0]})
    records = phonecal.simulate(TRUE, seed=5, directions=3)
    quiet = phonecal.simulate(TRUE, seed=6, directions=3, level_g=0.0)[0][0]
    stretches = [quiet] + [pair for pairs in records for pair in pairs]
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    path = tmp_path / "cards" / "teensy_a" / "run_phone_p000.rkr"
    path.parent.mkdir(parents=True)
    streams = [{"device": d, "dtype": "int16", "channels": ["x", "y", "z"], "rate_hz": RATE, "scale": 0.000122, "unit": "g"}
               for d in ("acc_0", "acc_1")]
    t0, seconds = 1_700_000_000, 2 * len(stretches)
    with open(path, "wb") as f:
        w = RunWriter(f, "teensy_a", "phone", streams, None, t0 * 10**9, extra={"simulated": True, "part": 0, "resumed": 0})
        for s in range(seconds + 1):
            w.time_pair(s * 1_000_000, (t0 + s) * 10**9, s)
        for i, x in enumerate((np.concatenate([a for a, _ in stretches]) * scale + offset, np.concatenate([b for _, b in stretches]))):
            raw = np.round(x / 0.000122).astype("int16")
            for b in range(0, len(raw), 2048):
                w.samples(i, int(b / RATE * 1e6), raw[b:b + 2048])
        w.close(seconds * 1_000_000, dropped_samples=0)
    ds = Dataset(tmp_path)

    def both(k):
        start = 2.0 * (k + 1) + 0.1
        ref = phonecal.from_dataset(ds, "acc_0", start, 1.8, reference=True, quiet_start=0.1)
        return ref, phonecal.from_dataset(ds, "acc_1", start, 1.8, near_hz=ref["frequency_hz"], quiet_start=0.1)

    got = phonecal.fit([[both(2 * i), both(2 * i + 1)] for i in range(3)])
    assert got["usable"], got["problems"]
    assert got["sensitivity"] == pytest.approx(TRUE, rel=3e-3)
    with pytest.raises(ValueError, match="six positions"):
        ds.cfg["devices"]["acc_0"]["calibration"] = {"sensitivity": None}
        phonecal.from_dataset(ds, "acc_0", 2.1, 1.8, reference=True)


def test_the_phones_result_is_followed_from_session_to_session(cfg, placements, tmp_path):
    cfg = config.set_value(cfg, "devices.acc_0.calibration", {"sensitivity": [1.0, 1.0, 1.0]})
    (tmp_path / "s1").mkdir()
    config.save(phonecal.store(cfg, "acc_1", phonecal.fit(placements), "acc_0"), tmp_path / "s1" / "config.json")
    assert "phone.sensitivity[0]" in set(caltrack.history(tmp_path).query("device == 'acc_1'").value)
