# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import copy

import pytest

from rigkit import config, diagram


def test_example_is_consistent(cfg, lib):
    assert config.validate(cfg, lib) == []


def test_board_headers_hold_every_port_pin(lib):
    for board_id, board in lib.boards.items():
        header = set(lib.header_pins(board_id))
        for port in board["ports"].values():
            for pin in port["pins"].values():
                assert pin in header, (board_id, pin)
        for pins in board["capabilities"].values():
            assert set(pins) <= header, board_id
    assert len(lib.header_pins("teensy41")) == 48 and len(lib.header_pins("rpi5")) == 40


def test_move_refused_on_address_clash_then_allowed_with_other_address(cfg, lib):
    with pytest.raises(config.ConfigError, match="0x6B"):
        config.move_device(cfg, lib, "imu_0", "b_i2c1")
    before = copy.deepcopy(cfg)
    new = config.move_device(cfg, lib, "imu_0", "b_i2c1", address="0x6A")
    assert cfg == before  # the argument is never edited
    assert new["devices"]["imu_0"]["bus"] == "b_i2c1"
    assert config.bus_pins(new, lib, "b_i2c1") == {"sda": "17", "scl": "16"}
    rows = [r for r in config.wiring_rows(new, lib, "teensy_b") if r["device"] == "imu_0" and r["signal"] == "sda"]
    assert rows[0]["node_pin"] == "17"  # the wiring list follows the move


def test_move_to_unused_port_checks_pin_conflicts(cfg, lib):
    assert config.compatible_buses(cfg, lib, "acc_gpu_end") == ["teensy_a:SPI1"]
    # SPI1 MISO is pin 1, which the RS485 transceiver already uses as Serial1 TX.
    with pytest.raises(config.ConfigError, match="pin conflict on teensy_a pin 1"):
        config.move_device(cfg, lib, "acc_gpu_end", "teensy_a:SPI1")


def test_pin_change_rules(cfg, lib):
    with pytest.raises(config.ConfigError, match="pin conflict"):
        config.set_device_pin(cfg, lib, "ct_test_pc", "out", "18")  # I2C SDA
    with pytest.raises(config.ConfigError, match="cannot be used as analog"):
        config.set_device_pin(cfg, lib, "ct_test_pc", "out", "2")
    assert "15" in config.free_pins(cfg, lib, "teensy_b", "analog")
    new = config.set_device_pin(cfg, lib, "ct_test_pc", "out", "15")
    assert config.diff(cfg, new) == [("devices.ct_test_pc.pins.out", "14", "15")]


def test_validation_catches_common_mistakes(cfg, lib):
    three = config.set_termination(cfg, "rs485", "teensy_a", True)
    assert any("termination" in p for p in config.validate(three, lib))
    both_left = config.set_value(cfg, "devices.mic_right.straps.select", "left")
    assert any("both the 'left' channel" in p for p in config.validate(both_left, lib))
    wrong_bus = config.set_value(cfg, "devices.imu_0.bus", "a_spi")
    assert any("does not support spi" in p for p in config.validate(wrong_bus, lib))
    same_ip = config.set_value(cfg, "links.lan.stations.1.ip", "192.168.50.20")
    assert any("static IP" in p for p in config.validate(same_ip, lib))


def test_hash_is_stable_and_sensitive(cfg):
    assert config.config_hash(cfg) == config.config_hash(copy.deepcopy(cfg))
    assert config.config_hash(cfg) != config.config_hash(config.set_value(cfg, "links.rs485.baud", 1000000))


def test_save_load_round_trip(cfg, tmp_path):
    config.save(cfg, tmp_path / "c.json")
    assert config.load(tmp_path / "c.json") == cfg


def test_drawings_follow_the_configuration(cfg, lib):
    overview = diagram.overview_svg(cfg, lib)
    assert overview.startswith("<svg") and "acc_gpu_end" in overview and "120 Ω end" in overview
    assert "b_i2c0 sda (imu_0)" in diagram.pinmap_svg(cfg, lib, "teensy_b")
    moved = config.move_device(cfg, lib, "imu_0", "b_i2c1", address="0x6A")
    pins = diagram.pinmap_svg(moved, lib, "teensy_b")
    assert "b_i2c0 sda (imu_0)" not in pins and "b_i2c1 sda (2 devices)" in pins
    clash = config.set_value(cfg, "devices.ct_test_pc.pins.out", "18")
    assert "CONFLICT" in diagram.pinmap_svg(clash, lib, "teensy_b")
    table = diagram.wiring_table(cfg, lib, "teensy_b")
    ct = table[(table.device == "ct_test_pc") & (table.signal == "out")].iloc[0]
    assert "10 kΩ" in ct.components and "18 kΩ" in ct.components and "100 nF" in ct.components


def test_editor_menus_save_and_undo(cfg, lib, tmp_path):
    from rigkit.widgets import ConnectionEditor

    path = tmp_path / "exp.json"
    config.save(cfg, path)
    seen = []
    editor = ConnectionEditor(path, lib, on_change=seen.append)
    editor.dev.value = "imu_0"
    editor.target.value = "b_i2c1"
    assert not editor.apply_move() and "0x6B" in editor.message.value  # refused, nothing saved
    assert config.load(path) == cfg
    editor.address.value = "0x6A"
    assert editor.apply_move()
    assert config.load(path)["devices"]["imu_0"] == {**cfg["devices"]["imu_0"], "bus": "b_i2c1", "address": "0x6A"}
    editor.view.value = "teensy_b"
    assert "b_i2c1 sda (2 devices)" in editor.picture.value
    editor.undo()
    assert config.load(path) == cfg and len(seen) == 2
