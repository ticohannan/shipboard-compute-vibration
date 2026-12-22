# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The Pi's bus service on this computer: simulated Teensy nodes behind it, pretend 1-Wire probes,
and the laptop side reaching everything through the TCP door, as it will on the LAN."""
import time

import pytest

from rigkit import timesync
from rigkit.bridge import BusService
from rigkit.pinode import LinuxNode, nmea_checksum_ok, parse_gga, parse_pps_assert
from rigkit.protocol import Msg
from rigkit.rig import Rig, _sim_devices
from rigkit.runfile import read_run
from rigkit.simnode import SimNode
from rigkit.transport import Bus, LoopbackTransport, SerialTransport

pytest.importorskip("serial")


@pytest.fixture
def rig(cfg, lib, tmp_path):
    w1 = tmp_path / "w1"
    for i, milli in enumerate([21500, 22062, 85000]):          # the third probe reports its power-on value
        (w1 / f"28-00000000000{i}").mkdir(parents=True)
        (w1 / f"28-00000000000{i}" / "w1_slave").write_text(f"aa bb : crc=57 YES\naa bb t={milli}\n")
    pps = tmp_path / "pps_assert"
    pps.write_text("1798000000.000001234#42\n")
    nmea = ["$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47\r\n", "$GPGGA,garbage*00\r\n"]
    pi = LinuxNode(1, "pi", tmp_path / "pi_data", w1_root=w1, pps_path=pps, gps_reader=lambda seconds: list(nmea))
    teensies = [SimNode(2, "teensy_a", _sim_devices(cfg, lib, "teensy_a"), clock_ppm=25),
                SimNode(3, "teensy_b", _sim_devices(cfg, lib, "teensy_b"), clock_ppm=-10)]
    service = BusService(LoopbackTransport(teensies), node=pi, address=1, sync_period_s=0.05, host="127.0.0.1", port=0)
    service.status_log = tmp_path / "status.jsonl"
    service.status_addresses = [2, 3, 9]
    service.status_period_s = 0.2
    service.status_reply_wait_s = 0.02
    service.start()
    transport = SerialTransport(f"socket://127.0.0.1:{service.port}")
    rig = Rig(cfg, lib, Bus(transport, 16, timeout=3.0, retries=1))
    rig.service, rig.pi, rig.folder = service, pi, tmp_path
    yield rig
    transport.close()
    service.stop()


def test_every_node_is_reached_through_the_door(rig):
    pings = rig.ping_all()
    assert list(pings.node) == ["pi", "teensy_a", "teensy_b"] and pings.reply.all()
    assert rig.ident("pi")["firmware"].startswith("rigkit linux node")
    assert rig.ident("teensy_a")["name"] == "teensy_a"
    assert rig.service.stats["local"] >= 2 and rig.service.stats["replies"] >= 3
    header, data = rig.capture("acc_gpu_end", 0.2)             # a 32 kB file through bridge and bus
    assert len(data) == 5333


def test_time_marks_reach_every_node_without_the_laptop(rig):
    time.sleep(0.6)
    for node in ("pi", "teensy_a", "teensy_b"):
        pairs = rig.time_pairs(node)
        assert len(pairs) >= 6
        assert timesync.fit_clock(pairs)["residual_max_us"] < 20000
    assert rig.service.stats["sync_sent"] >= 6


def test_pi_sensors_and_selftests(rig):
    rig.push_config("pi")
    scan = rig.selftest("pi", "onewire_scan")
    assert scan["roms"] == ["28-000000000000", "28-000000000001", "28-000000000002"]
    assert scan["assigned"] == {"temp_0": "28-000000000000", "temp_1": "28-000000000001", "temp_2": "28-000000000002"}
    assert "power-on" in scan["readings"][2]["note"]
    header, data = rig.capture("temp_1", 1)
    assert header["w1_name"] == "28-000000000001" and abs(data.temp_c[0] - 22.062) < 1e-3
    assert rig.selftest("pi", "pps", wait_s=0.01) == {"test": "pps", "ok": False, "pulses": 0,
                                                       "last_edge_unix": 1798000000.000001234,
                                                       "fraction_of_second": 1e-06}
    gps = rig.selftest("pi", "gps", seconds=0)
    assert gps["ok"] and gps["sentences"] == 2 and gps["checksum_ok"] == 1 and gps["gga"]["satellites"] == 8


def test_run_on_the_pi_writes_a_run_file(rig):
    rig.push_config("pi")
    rig.bus.request_json(1, Msg.ARM, {"run_id": "r7", "start_utc_ns": time.time_ns() + 100_000_000})
    time.sleep(1.4)
    rig.bus.request_json(1, Msg.STOP, {"stop_utc_ns": 0})
    run = read_run(rig.read_file("pi", "run_r7_p000.rkr"))
    assert run.problems == [] and run.end["last_part"] is True and len(run.time_pairs) >= 6
    summary = run.summary().set_index("device")
    assert summary.loc["temp_0", "samples"] >= 1 and summary.loc["temp_2", "blocks_flagged_read_error"] >= 1
    assert abs(run.frame("temp_0").temp_c.iloc[0] - 21.5) < 1e-3
    assert any("GPGGA,123519" in text for _, text in run.events)
    utc = run.frame("temp_0").utc.iloc[0].value
    assert abs(utc - time.time_ns()) < 3e9                       # node time converts to the right UTC


def test_status_log_records_answers_and_silence(rig):
    time.sleep(0.7)
    import json

    entries = [json.loads(line) for line in (rig.folder / "status.jsonl").read_text().splitlines()]
    by_addr = {e["address"]: e for e in entries}
    assert by_addr[2]["reply"]["state"] == "idle" and by_addr[9]["reply"] is None


def test_small_parsers():
    assert parse_pps_assert("1798000000.500000000#7\n") == (1798000000.5, 7) and parse_pps_assert("") is None
    good = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
    assert nmea_checksum_ok(good) and not nmea_checksum_ok(good.replace("08", "09"))
    assert parse_gga(good)["has_fix"] and parse_gga("$GPRMC,1*00") is None
