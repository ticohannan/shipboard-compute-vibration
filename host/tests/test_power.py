# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import copy

from rigkit import config, power


def test_example_power_section_is_consistent(cfg, lib):
    assert power.validate_power(cfg) == []
    assert config.validate(cfg, lib) == []
    assert power.ground_loops(cfg) == []


def test_configuration_without_power_section_is_accepted(cfg, lib):
    del cfg["power"]
    assert config.validate(cfg, lib) == []
    assert power.budget(cfg) == [] and power.ground_loops(cfg) == []
    assert "no power section" in power.report_text(cfg)


def test_budget_adds_the_loads_of_each_source(cfg):
    rail = {r["source"]: r for r in power.budget(cfg)}["rail_5v"]
    assert rail["loads"] == 3
    assert abs(rail["typical_a"] - 0.46) < 1e-9 and abs(rail["peak_a"] - 0.76) < 1e-9


def test_overload_weak_fuse_and_unknown_source_are_reported(cfg, lib):
    c = copy.deepcopy(cfg)
    c["power"]["sources"]["rail_5v"]["rating_a"] = 0.5
    assert any("above its rating" in p for p in config.validate(c, lib))
    c = copy.deepcopy(cfg)
    c["power"]["loads"]["teensy_a"]["fuse_a"] = 0.2
    assert any("fuse 0.2 A is below" in p for p in power.validate_power(c))
    c = copy.deepcopy(cfg)
    c["power"]["loads"]["teensy_a"]["source"] = "nowhere"
    assert any("unknown source 'nowhere'" in p for p in power.validate_power(c))
    c = copy.deepcopy(cfg)
    c["power"]["sources"]["mains"]["behind"] = "rail_5v"
    assert any("behind itself" in p for p in power.validate_power(c))


def test_one_ground_group_earthed_in_one_place(cfg):
    groups = power.ground_groups(cfg)
    logic = next(g for g in groups if "teensy_a" in g["members"])
    assert {"teensy_b", "pi", "laptop", "ct_test_pc", "rail_5v"} <= set(logic["members"])
    assert logic["earthed"]


def test_closing_an_open_connection_makes_a_loop(cfg):
    rows = {tuple(r["between"]): r for r in power.open_grounds(cfg)}
    assert rows[("teensy_a", "test_pc")]["would_close_loop"]
    c = copy.deepcopy(cfg)
    for g in c["power"]["grounds"]:
        if g["between"] == ["teensy_a", "test_pc"]:
            g["state"] = "joined"
    loops = power.ground_loops(c)
    assert len(loops) == 1 and loops[0]["closed_by"] == ["teensy_a", "test_pc"]
    assert "earth" in loops[0]["through"]
    assert "closes a ring" in power.report_text(c)


def test_floating_rig_has_no_loop_when_the_laptop_is_unplugged(cfg):
    c = copy.deepcopy(cfg)
    c["power"]["grounds"] = [g for g in c["power"]["grounds"] if g["at"] != "laptop's USB RS485 adapter"]
    logic = next(g for g in power.ground_groups(c) if "teensy_a" in g["members"])
    assert not logic["earthed"]
    rows = {tuple(r["between"]): r for r in power.open_grounds(c)}
    assert not rows[("teensy_a", "test_pc")]["would_close_loop"]


def test_rs485_line_may_run_without_termination_when_marked(cfg, lib):
    c = copy.deepcopy(cfg)
    for st in c["links"]["rs485"]["stations"]:
        st["termination"] = False
    assert any("termination" in p for p in config.validate(c, lib))
    c["links"]["rs485"]["terminated"] = False
    assert config.validate(c, lib) == []
    c["links"]["rs485"]["stations"][0]["termination"] = True
    assert any("marked as run without termination" in p for p in config.validate(c, lib))
