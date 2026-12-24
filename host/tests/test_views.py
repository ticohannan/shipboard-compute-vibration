# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import copy
import re

from rigkit import config, views


def test_drawings_name_every_supply_load_and_station(cfg, lib):
    svg = views.power_svg(cfg)
    for name in list(cfg["power"]["sources"]) + list(cfg["power"]["loads"]):
        assert f">{name}<" in svg, name
    assert ">0.5 A<" in svg                                   # the fuse on a logger's branch
    ground = views.ground_svg(cfg)
    assert "Ground loops: none" in ground and ground.count("keep open:") == 4
    line = views.line_svg(cfg)
    assert line.count("120 \u03a9 on") == 2 and line.count("end of the cable") == 2
    for st in cfg["links"]["rs485"]["stations"]:
        assert f">{st['node']} \u00b7 address {st['address']}" in line


def test_drawings_show_what_is_wrong(cfg, lib):
    c = copy.deepcopy(cfg)
    for g in c["power"]["grounds"]:
        if g["between"] == ["teensy_a", "test_pc"]:
            g["state"] = "joined"
    assert "GROUND LOOPS: 1" in views.ground_svg(c)
    c = copy.deepcopy(cfg)
    c["links"]["rs485"]["stations"][1]["termination"] = True
    assert "termination away from the cable" in views.line_svg(c)
    c = copy.deepcopy(cfg)
    c["links"]["rs485"]["terminated"] = False
    assert "run without termination" in views.line_svg(c)
    del c["power"]
    assert "no power section" in views.power_svg(c) and "no power section" in views.ground_svg(c)


def test_rewiring_table_lists_moves_and_station_changes(cfg, lib):
    assert len(views.rewiring_table(cfg, cfg, lib)) == 0
    new = config.move_device(cfg, lib, "imu_0", "b_i2c1", address="0x6A")
    new = config.set_termination(new, "rs485", "teensy_a", True)
    table = views.rewiring_table(cfg, new, lib)
    moved = table[(table.action == "move") & (table.device == "imu_0")]
    assert set(moved.signal) >= {"sda", "scl"} and all(moved["from"] != moved["to"])
    term = table[(table.action == "set") & (table.signal == "termination")]
    assert list(term.device) == ["rs485 station teensy_a"] and list(term.to) == ["True"]
    everything = views.rewiring_table(cfg, new, lib, changes_only=False)
    assert (everything.action == "stay").sum() > len(table)


def test_page_is_one_file_with_no_outside_resources(cfg, lib, tmp_path):
    new = config.move_device(cfg, lib, "imu_0", "b_i2c1", address="0x6A")
    path = views.save_views(new, tmp_path / "rig.html", lib, old=cfg)
    html = path.read_text(encoding="utf-8")
    for heading in ("What changes", "Overview", "Control bus", "Power", "Grounds", "Pins: Teensy A", "Still assumed or not decided"):
        assert heading in html, heading
    outside = [u for u in re.findall(r"(?:src|href)=[\"']([^\"']+)", html) if not u.startswith(("data:", "#"))]
    assert outside == []
    assert "http://" not in html and "https://" not in html and "<script" not in html
    example = str(tmp_path / "cfg.json")
    config.save(cfg, example)
    assert views.main([example, str(tmp_path / "cli.html")]) == 0 and (tmp_path / "cli.html").stat().st_size > 10000
