# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""GPS PPS edges: the clock built on them, the time marks measured against them, and the practice
session's known answers. The nodes' side (capture, STATUS, run file blocks) is in test_firmware.py."""
import copy
import io

import numpy as np
import pytest

from rigkit import config, practice, quality, report, timesync
from rigkit.dataset import Dataset
from rigkit.runfile import PPS, RunWriter, index_run, read_run

SECONDS = 120.0


def made_up(n=600, ppm=35.0, wander_us=300.0, delay_us=300.0, tick_us=200.0, wrong_s=0.0, seed=1):
    """A logger clock that runs ``ppm`` fast and wanders, time marks stamped late, PPS edges with 1 us of jitter."""
    rng = np.random.default_rng(seed)

    def local(s):
        return 5e6 + s * 1e6 * (1 + ppm * 1e-6) + wander_us * np.sin(2 * np.pi * s / 400.0)

    late = (delay_us + rng.uniform(0, tick_us, n)) / 1e6
    pairs = [(int(round(local(k + late[k]))), int((1.7e9 + k + wrong_s) * 1e9)) for k in range(n)]
    edges = [int(round(local(k) + rng.normal(0, 1))) for k in range(n)]
    return local, pairs, edges


def error_us(fit, local, seconds):
    return (np.asarray(fit["to_utc_ns"](local(seconds))) - (1.7e9 + seconds) * 1e9) / 1e3


def test_pps_clock_follows_a_wandering_oscillator_and_measures_the_marks():
    local, pairs, edges = made_up()
    s = np.linspace(2, 597, 800)
    marks = timesync.fit_clock(pairs)
    pps = timesync.fit_clock_pps(pairs, edges)
    assert marks["source"] == "marks" and pps["source"] == "pps"
    # One line through late marks: off by the lateness (300 + 100 us) and by the wander (300 us amplitude).
    assert abs(error_us(marks, local, s).mean() + 400) < 10 and np.abs(error_us(marks, local, s)).max() > 600
    # The clock through the edges: within their capture jitter.
    assert np.sqrt(np.mean(error_us(pps, local, s) ** 2)) < 2.0 and np.abs(error_us(pps, local, s)).max() < 6.0
    assert pps["edges"] == pps["edges_used"] == 600 and pps["edges_rejected"] == 0 and pps["seconds_missing"] == 0
    assert abs(pps["rate_error_ppm"] - 35.0) < 0.5 and pps["residual_rms_us"] < 2.0
    assert abs(pps["wander_rms_us"] - 300 / np.sqrt(2)) < 15                 # a sine of 300 us about its line
    # The marks against the edges: late by 300 us plus half the 200 us stamping step, spread evenly over that step.
    assert abs(pps["mark_offset_us"] + 400) < 15 and abs(pps["mark_jitter_us"] - 200 / np.sqrt(12)) < 4
    assert -505 < pps["mark_offset_min_us"] and pps["mark_offset_max_us"] < -295 and pps["marks_compared"] >= 598
    assert timesync.best_clock(pairs, edges)["source"] == "pps"
    assert "600 PPS edges" in timesync.describe_clock(pps) and "from the PPS seconds" in timesync.describe_clock(pps)
    assert "600 time marks" in timesync.describe_clock(marks) and "no PPS edges" in timesync.describe_clock(marks)
    assert "could not be tied" in timesync.describe_clock(None)


def test_pps_edges_that_are_noise_or_missing():
    local, pairs, edges = made_up()
    noisy = edges[:400] + edges[420:] + [int(local(100.37)), int(local(250.5)), edges[300] + 400]
    fit = timesync.fit_clock_pps(pairs, noisy)
    assert fit["edges"] == 583 and fit["edges_rejected"] == 3 and fit["seconds_missing"] == 20
    s = np.concatenate([np.linspace(2, 399, 300), np.linspace(420, 597, 200)])
    assert np.abs(error_us(fit, local, s)).max() < 6.0
    # Across the 20 s without edges the clock is a straight line: off by no more than the wander's bend over 20 s.
    assert np.abs(error_us(fit, local, np.linspace(399, 420, 50))).max() < 12.0
    # Before the first and after the last edge it goes on with the marks' rate, from the edge.
    assert np.abs(error_us(fit, local, np.array([-3.0, 602.0]))).max() < 25.0


def test_marks_only_have_to_name_the_second():
    for wrong in (0.004, -0.3, 0.45):                   # marks wrong by 4 ms, by 300 ms: the edges put it right
        local, pairs, edges = made_up(n=120, wrong_s=wrong)
        fit = timesync.fit_clock_pps(pairs, edges)
        assert np.abs(error_us(fit, local, np.linspace(1, 118, 100))).max() < 6.0
        assert abs(fit["mark_offset_us"] - (wrong * 1e6 - 400)) < 30       # the median of 120 marks spread over 200 us
    local, pairs, edges = made_up(n=120)
    assert timesync.fit_clock_pps(pairs, edges[:2]) is None and timesync.fit_clock_pps([], edges) is None
    assert timesync.best_clock(pairs, edges[:2])["source"] == "marks" and timesync.best_clock(pairs[:1], []) is None
    one = timesync.fit_clock_pps(pairs[60:61], edges)         # a single mark names the seconds, at the nominal rate
    assert one is not None and np.abs(error_us(one, local, np.linspace(1, 118, 100))).max() < 6.0
    # What a board row can say from a node's latest few marks and edges.
    live = timesync.live_mark_offset_us(pairs[-8:], edges[-4:])
    assert abs(live + 400) < 110 and timesync.live_mark_offset_us(pairs[-8:], []) is None


def test_run_file_keeps_pps_edges():
    buffer = io.BytesIO()
    w = RunWriter(buffer, "teensy_a", "r", [], None, 0)
    local, pairs, edges = made_up(n=30)
    for k, (t, utc) in enumerate(pairs):
        w.time_pair(t, utc, k)
    for k, e in enumerate(edges):
        w.pps(e, k + 1, 0 if k == 0 else e - edges[k - 1])
    w.close(pairs[-1][0] + 1000, dropped_samples=0)
    run = read_run(buffer.getvalue())
    assert run.problems == [] and run.pps_edges == edges and run.pps_info[0] == (1, 0)
    assert run.pps_info[5] == (6, edges[5] - edges[4])
    fit, plain = run.clock_fit(), run.clock_fit(use_pps=False)
    assert fit["source"] == "pps" and plain["source"] == "marks" and abs(fit["mark_offset_us"] + 400) < 30


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pps") / "20270101T000000Z_practice"
    cfg = config.load(pytest.importorskip("conftest").EXAMPLE)
    truth = practice.make_session(folder, cfg, seconds=SECONDS, start_utc=1.8e9 + 0.37, seed=3)
    return Dataset(folder), truth


def test_practice_session_gives_the_known_clock_answers(made):
    ds, truth = made
    known = truth["pps"]
    assert known["nodes"] == ["teensy_a", "teensy_b"] and abs(known["mark_offset_us"] + 450) < 1e-9
    clocks = {c["node"]: c for c in ds.clocks}
    table = ds.clock_table().set_index("node")
    assert list(table.source) == ["marks", "pps", "pps"] and np.isnan(table.mark_offset_us["pi"])
    assert clocks["pi"]["source"] == "marks" and clocks["pi"]["pps_edges"] == 0
    for node in known["nodes"]:
        c = clocks[node]
        assert c["source"] == "pps" and c["pps_edges"] == c["edges_used"] == 120 and c["seconds_missing"] == 0
        # the median of 119 marks spread evenly over 200 us is known to about 9 us (one standard deviation)
        assert abs(c["mark_offset_us"] - known["mark_offset_us"]) < 30 and abs(c["mark_jitter_us"] - known["mark_jitter_us"]) < 8
        assert c["residual_rms_us"] < 3 * known["edge_jitter_us"]
        assert abs(c["wander_rms_us"] - known["wander_us"] / np.sqrt(2)) < 15
        # Sample times: the logger's clock at session time t, turned to UTC, is t0 + t within the edges' jitter.
        to_utc = next(f[2] for f in ds._files if f[1] == node)
        t = np.linspace(2, SECONDS - 2, 400)
        err = (to_utc(practice.node_clock_us(truth, node, t)) - (truth["t0_utc"] + t)) * 1e6
        assert np.sqrt(np.mean(err**2)) < 3.0 and np.abs(err).max() < 8.0
    # The same file read alone, and with its edges ignored: the marks' line is off by the lateness and the wander.
    path = next(ds.folder.glob("cards/teensy_a/*.rkr"))
    _header, index = index_run(path, cache=False)
    assert (index["type"] == PPS).sum() == 120
    run = read_run(path)
    plain = run.clock_fit(use_pps=False)
    t = np.linspace(2, SECONDS - 2, 400)
    off = (np.asarray(plain["to_utc_ns"](practice.node_clock_us(truth, "teensy_a", t))) / 1e9 - (truth["t0_utc"] + t)) * 1e6
    assert abs(off.mean() + 450) < 40 and np.abs(off).max() > 450 + 0.5 * known["wander_us"]


def test_quality_check_and_report_tell_where_the_clock_comes_from(made, tmp_path, cfg):
    ds, truth = made
    q = quality.check(ds)
    assert q.verdict == "pass" and set(q.clocks.source) == {"marks", "pps"}
    html = report.page("check", report.quality_sections(q))
    assert "Clock from" in html and "Time marks against PPS" in html and "pulse-per-second" in html
    # PPS inputs in the configuration and no edges in the record: said, per logger.
    practice.make_session(tmp_path / "none", cfg, seconds=20.0, pps=False)
    q = quality.check(tmp_path / "none")
    assert q.verdict == "pass with warnings"
    warnings = [f for f in q.findings if f["level"] == "warning"]
    assert sorted(f["subject"] for f in warnings) == ["teensy_a", "teensy_b"] and "0 edges" in warnings[0]["text"]
    assert "Time marks against PPS" not in report.page("check", report.quality_sections(q))
    # Seconds without an edge, and edges that are not PPS edges.
    practice.make_session(tmp_path / "holes", cfg, seconds=60.0, pps={"missing_s": (20, 30), "noise_edges": 3})
    texts = [f["text"] for f in quality.check(tmp_path / "holes").findings if f["subject"] == "teensy_a"]
    assert any("no usable PPS edge in 10 of 60 seconds" in t for t in texts) and any("3 of 53 edges" in t for t in texts)
    # Time marks far from the PPS seconds (here the marks arrive 5 ms late).
    practice.make_session(tmp_path / "late", cfg, seconds=20.0, pps={"mark_delay_us": 5000.0})
    texts = [f["text"] for f in quality.check(tmp_path / "late").findings if f["level"] == "warning"]
    assert len(texts) == 2 and all("from the PPS seconds" in t and "-50" in t for t in texts)


def test_configuration_checks_for_pps_inputs(cfg, lib):
    assert config.validate(cfg, lib) == []
    assert cfg["devices"]["pps_a"]["pins"]["in"] == cfg["devices"]["pps_b"]["pins"]["in"] == "3"
    two = copy.deepcopy(cfg)
    two["devices"]["pps_x"] = {"part": "pps_input", "node": "teensy_a", "pins": {"in": "5"}}
    assert any("both PPS inputs" in p for p in config.validate(two, lib))
    source = config.set_value(cfg, "devices.pps_a.source", "imu_0")
    assert any("not a device with a PPS output" in p for p in config.validate(source, lib))
    taken = config.set_value(cfg, "devices.pps_b.pins.in", "2")              # pin 2 on that logger drives a case light
    assert any("pin conflict on teensy_b pin 2" in p for p in config.validate(taken, lib))
    unwired = copy.deepcopy(cfg)
    del unwired["devices"]["pps_a"]["pins"]
    assert any("signal 'in' has no pin" in p for p in config.validate(unwired, lib))
    # No ground shared with the GPS's end: the edge has no reference.
    apart = copy.deepcopy(cfg)
    apart["power"]["sources"]["bank"] = {"type": "dc", "volts": 5.0, "rating_a": 3.0, "earthed": False, "basis": "assumed"}
    apart["power"]["loads"]["teensy_b"]["source"] = "bank"
    apart["power"]["grounds"] = [g for g in apart["power"]["grounds"] if "teensy_b" not in g["between"] or g["state"] != "joined"]
    problems = config.validate(apart, lib)
    assert any("pps_b" in p and "share no ground" in p for p in problems), problems
