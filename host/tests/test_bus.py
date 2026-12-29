# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
import random

import pytest

from rigkit import storage, timesync
from rigkit.protocol import Frame, FrameReader, Msg, cobs_decode, cobs_encode, crc16, wire_bytes
from rigkit.rig import Rig, node_view
from rigkit.transport import BusError, NodeError


def test_crc16_check_value():
    assert crc16(b"123456789") == 0x29B1  # CRC-16/CCITT-FALSE check value


def test_cobs_round_trip_and_no_zero_bytes():
    rng = random.Random(1)
    for n in [0, 1, 5, 253, 254, 255, 256, 508, 509, 1030]:
        for _ in range(20):
            data = bytes(rng.choice([0, 0, 1, 255, rng.randrange(256)]) for _ in range(n))
            encoded = cobs_encode(data)
            assert 0 not in encoded and cobs_decode(encoded) == data
    assert cobs_encode(b"\x00") == b"\x01\x01" and cobs_encode(b"\x11\x22\x00\x33") == b"\x03\x11\x22\x02\x33"


def test_reader_resynchronises_after_damage():
    frame = Frame(2, 16, 7, Msg.PING, bytes(range(256)) * 4)
    raw = frame.encode()
    assert len(raw) <= wire_bytes(1024)
    reader = FrameReader()
    damaged = bytearray(raw)
    damaged[40] ^= 0x01
    frames = reader.feed(b"\x05junk\x00" + bytes(damaged) + raw[:100])
    frames += reader.feed(raw[100:])
    assert frames == [frame] and reader.errors == 2


def test_every_node_answers(cfg, lib):
    rig = Rig.simulated(cfg, lib)
    pings = rig.ping_all()
    assert list(pings.node) == ["pi", "teensy_a", "teensy_b"] and pings.reply.all()
    assert rig.ident("teensy_a")["name"] == "teensy_a"
    assert set(rig.status_all().state) == {"idle"}


def test_cells_that_ask_every_node_leave_out_a_silent_one(cfg, lib, capsys):
    rig = Rig.simulated(cfg, lib)
    assert rig.answering() == rig.remote_nodes() and capsys.readouterr().out == ""
    rig.addresses["pi"] = 99      # nobody there
    assert rig.answering() == [n for n in rig.remote_nodes() if n != "pi"]
    assert "pi" in capsys.readouterr().out


def test_retry_recovers_from_a_damaged_reply_and_timeout_is_reported(cfg, lib):
    rig = Rig.simulated(cfg, lib)
    rig.bus.transport.corrupt_next = 1
    assert rig.bus.ping(rig.addresses["teensy_a"]) > 0
    assert rig.bus.stats["retries"] == 1 and rig.bus.crc_errors == 1
    with pytest.raises(BusError):
        rig.bus.request(99, Msg.PING, b"x")
    with pytest.raises(NodeError, match="not found"):
        rig.bus.request_json(rig.addresses["teensy_a"], Msg.CAPTURE, {"device": "nope", "duration_ms": 10})


def test_capture_download_and_crc(cfg, lib):
    rig = Rig.simulated(cfg, lib)
    header, data = rig.capture("acc_2", 0.5)
    assert header["rate_hz"] == 26667 and list(data.columns) == ["t_s", "x", "y", "z"]
    assert len(data) == 13334 and abs(data.z.mean() - 1.0) < 0.01
    assert rig.list_files("teensy_a") == [{"name": "cap_acc_2.rkc", "size": len(rig.read_file("teensy_a", "cap_acc_2.rkc"))}]
    # A byte changed on the way is caught by the CRC-32 check at the end of the download.
    node = next(n for n in rig.bus.transport.nodes if n.name == "teensy_a")
    dispatch = node._dispatch

    def damaged(mtype, payload):
        status, data = dispatch(mtype, payload)
        if mtype == Msg.FILE_READ and payload[:4] == (1000).to_bytes(4, "little"):
            data = bytes([data[0] ^ 1]) + data[1:]
        return status, data

    node._dispatch = damaged
    with pytest.raises(BusError, match="CRC-32"):
        rig.read_file("teensy_a", "cap_acc_2.rkc")


def test_config_push_is_confirmed_by_hash(cfg, lib):
    rig = Rig.simulated(cfg, lib)
    assert rig.node_config_hash("teensy_b") is None
    sha = rig.push_config("teensy_b")
    assert rig.node_config_hash("teensy_b") == sha
    view = node_view(cfg, "teensy_b")
    assert set(view["devices"]) == {"imu_0", "imu_1", "imu_2", "mic_left", "mic_right", "ct_test_pc", "sync_led_b",
                                    "case_light_1", "case_light_2", "pps_b"}


def test_time_fit_recovers_rate_error():
    # A node clock running 35 ppm fast, sync pairs every 2 s with 20 us of receive jitter.
    rng = random.Random(3)
    pairs = []
    for k in range(60):
        true_s = 2.0 * k
        local_us = (true_s * (1 + 35e-6) + 12.5) * 1e6 + rng.uniform(-20, 20)
        pairs.append((local_us, 1_800_000_000_000_000_000 + int(true_s * 1e9)))
    fit = timesync.fit_clock(pairs)
    assert abs(fit["rate_error_ppm"] - 35) < 0.5 and fit["residual_max_us"] < 25
    mid_utc = fit["to_utc_ns"]((61.0 * (1 + 35e-6) + 12.5) * 1e6)
    assert abs(mid_utc - (1_800_000_000_000_000_000 + 61e9)) < 25_000  # within 25 us


def test_sync_pairs_reach_the_nodes(cfg, lib):
    rig = Rig.simulated(cfg, lib)
    rig.time_sync(count=4, interval_s=0.01)
    for node in rig.remote_nodes():
        assert len(rig.time_pairs(node)) == 4


def test_sntp_reply_parsing():
    import struct

    def stamp(unix):
        return struct.pack("!II", int(unix) + timesync.NTP_EPOCH_OFFSET, int((unix % 1) * 2**32))

    t1, t2, t3, t4 = 1000.000, 1000.260, 1000.261, 1000.021  # server 0.25 s ahead, 20 ms round trip
    reply = bytes([0x24, 1]) + bytes(10) + b"PPS\x00" + bytes(16) + stamp(t2) + stamp(t3)
    out = timesync.parse_sntp(reply, t1, t4)
    assert abs(out["offset_s"] - 0.25) < 1e-6 and abs(out["delay_s"] - 0.020) < 1e-6
    assert out["stratum"] == 1 and out["reference_id"] == "PPS"


def test_storage_and_download_numbers(cfg, lib):
    table = storage.stream_table(cfg, lib)
    per_node = table.groupby("node").bytes_per_s.sum()
    assert per_node["teensy_a"] == 3 * 26667 * 6           # 0.48 MB/s, as in docs/bringup/microsd-teensy41.md
    assert per_node["teensy_b"] == 2 * 44100 * 2 + 3 * 960 * 12 + 160
    check = storage.storage_check(cfg, lib, {"teensy_a": 4e9, "teensy_b": 1e9, "pi": None}, duration_s=7200)
    verdict = dict(zip(check.node, check.verdict))
    assert verdict["teensy_a"].startswith("TIGHT") and verdict["teensy_b"].startswith("FAIL")
    assert verdict["pi"].startswith("UNKNOWN")
    plan = storage.download_plan(cfg, lib, duration_s=7200).set_index("node")
    assert "laptop" not in plan.index
    assert plan.loc["teensy_a", "over_the_bus"].startswith("too slow") and plan.loc["pi", "over_the_bus"] == "practical"
    est = storage.download_estimate(1e6, 115200)
    assert 9000 < est["payload_bytes_per_s"] < 11520       # below the 11,520 bytes/s line rate


def test_i2c_free_covers_every_port_with_a_sensor(cfg, lib):
    result = Rig.simulated(cfg, lib).selftest("teensy_b", "i2c_free")
    assert result["ports"] and all(p["free_used"] and p["after_free"] for p in result["ports"].values())
