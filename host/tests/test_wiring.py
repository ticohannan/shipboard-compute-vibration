# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The wiring adapter: a configuration as a wiremodel system, its drawings, checks and proposals."""
import copy
import json

import pytest

pytest.importorskip("wiremodel")      # the wiring models are an optional part of rigkit

from conftest import EXAMPLE  # noqa: E402

from rigkit import config, wiring  # noqa: E402
from rigkit.library import Library  # noqa: E402


@pytest.fixture()
def cfg():
    return config.load(EXAMPLE)


def test_example_configuration_gives_a_sound_system(cfg):
    lib = Library()
    assert config.validate(cfg, lib) == []
    assert wiring.problems(cfg, lib) == []
    sysd = wiring.system(cfg, lib)
    assert set(sysd["links"]) == {"rs485", "pulse_gps", "feed_teensy_b"}
    assert sysd["notes"] == []
    assert [s["board"] for s in sysd["links"]["rs485"]["stations"]] == [s["node"] for s in cfg["links"]["rs485"]["stations"]]
    assert sysd["boards"]["teensy_b"]["construction"] == "protoboard with jumpers"
    wires = sysd["boards"]["teensy_a"]["wires"]
    assert {"from": ["controller", "10"], "to": ["acc_0", "19 CS"], "signal": "cs", "shared": True} in wires


def test_pulse_takes_inputs_and_the_series_resistor_from_the_devices(cfg):
    pl = wiring.system(cfg)["links"]["pulse_gps"]
    assert [r["to"]["board"] for r in pl["runs"]] == ["pi", "teensy_a", "teensy_b"]
    far = pl["runs"][2]
    assert far["series_ohm"]["typ"] == 100 and far["series_ohm"]["min"] == pytest.approx(95)
    assert far["series_ohm"]["label"] == "assumed"
    assert "series_ohm" not in pl["runs"][0]


def test_feed_takes_the_load_current_from_the_power_section(cfg):
    fl = wiring.system(cfg)["links"]["feed_teensy_b"]
    assert fl["i_peak"]["typ"] == cfg["power"]["loads"]["teensy_b"]["peak_a"]
    assert fl["i_peak"]["label"] == "assumed" and fl["i_peak"]["max"] > fl["i_peak"]["typ"]
    assert fl["pairs"] == 2


def test_without_a_wiring_section_nothing_is_modelled_and_the_reason_is_given(cfg):
    del cfg["wiring"]
    sysd = wiring.system(cfg)
    assert sysd["links"] == {}
    assert any("segments_m" in n for n in sysd["notes"]) and any("wiring.pulses.gps" in n for n in sysd["notes"])
    assert wiring.problems(cfg) == []
    assert set(sysd["boards"]) == set(cfg["nodes"])


def test_wiring_section_naming_something_unknown_is_a_problem(cfg):
    cfg["wiring"]["links"]["rs485"]["stubs_m"]["nobody"] = {"typ": 0.2, "unit": "m", "label": "assumed"}
    cfg["wiring"]["feeds"]["ghost"] = {}
    found = wiring.problems(cfg)
    assert any("nobody" in p for p in found) and any("ghost" in p for p in found)


def test_a_bare_number_is_refused(cfg):
    cfg["wiring"]["links"]["rs485"]["segments_m"][0] = 0.3
    assert any("bare value" in p for p in wiring.problems(cfg))


def test_build_writes_drawings_decks_and_report(cfg, tmp_path):
    made = wiring.build(cfg, tmp_path, simulate=False)
    for name in ("system.svg", "system.json", "report.md", "results.json", "board-teensy_a.svg", "link-rs485.svg",
                 "link-pulse_gps.svg", "decks/feed_teensy_b__worst.cir"):
        assert name in made and (tmp_path / name).exists()
    res = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    status = {c["check"]: c["status"] for c in res["links"]["feed_teensy_b"]["checks"]}
    assert status["v_peak"] in ("ok", "depends")
    assert "assumed" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_termination_without_bias_shows_in_the_idle_level(cfg):
    for st in cfg["links"]["rs485"]["stations"]:
        st["transceiver"] = "XY-485"
        st["termination"] = True
    rows = {c["check"]: c for c in wiring.results(cfg, simulate=False)["links"]["rs485"]["checks"]}
    assert rows["idle_v"]["status"] in ("fails", "depends")
    for st in cfg["links"]["rs485"]["stations"]:
        st["termination"] = False
    rows = {c["check"]: c for c in wiring.results(cfg, simulate=False)["links"]["rs485"]["checks"]}
    assert rows["idle_v"]["status"] == "ok"


def test_proposals_are_applied_described_and_checked(cfg, tmp_path):
    folder = tmp_path / "proposals"
    folder.mkdir()
    stations = copy.deepcopy(cfg["links"]["rs485"]["stations"])
    for st in stations:
        st["termination"] = False
    one = {"proposal": "wiremodel.proposal/1", "id": "no-termination-at-pi", "title": "Termination off at the Pi",
           "by": "example", "date": "2026-01-01", "status": "open", "reason": "short cable",
           "expects": {"links.rs485.stations.0.node": "pi"}, "changes": {"links": {"rs485": {"stations": stations, "terminated": False}}}}
    (folder / "10-term.json").write_text(json.dumps(one), encoding="utf-8")
    s = wiring.with_proposals(cfg, folder)
    assert s["conflicts"] == [] and s["stale"] == []
    assert s["changes"] == ["links.rs485.stations.0.termination: true -> false",
                            "links.rs485.stations.3.termination: true -> false", "links.rs485.terminated: nothing -> false"]
    assert config.validate(s["merged"], Library()) == []
    text = wiring.changes_md(s)
    assert "Termination off at the Pi" in text and "short cable" in text
    two = dict(one, id="other", changes={"links": {"rs485": {"stations": cfg["links"]["rs485"]["stations"][::-1]}}})
    (folder / "20-order.json").write_text(json.dumps(two), encoding="utf-8")
    assert wiring.with_proposals(cfg, folder)["conflicts"]
    out = tmp_path / "out"
    assert wiring.main([str(EXAMPLE), str(out), "--proposals", str(folder), "--no-sim"]) == 1
    assert "Conflict" in (out / "changes.md").read_text(encoding="utf-8")


def test_with_ngspice_the_build_adds_simulated_figures_and_plots(cfg, tmp_path):
    from wiremodel import ngspice
    if not ngspice.find():
        pytest.skip("ngspice not installed")
    made = wiring.build(cfg, tmp_path)
    assert "waves-rs485.svg" in made and "waves-pulse_gps.svg" in made
    res = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))
    feed = res["links"]["feed_teensy_b"]
    assert feed["simulated"]["typ"]["ran"]
    assert feed["simulated"]["typ"]["values"]["v_peak"] == pytest.approx(feed["typ"]["v_peak"], abs=0.02)
