# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The Teensy firmware's node core, built for this computer, under the same bus tests as the simulator.

firmware/teensy/rig_node/host_test/emulator.cpp wraps rk_node.cpp (the code that runs on the
Teensy) with a pretend board. These tests need g++; they are skipped where it is missing.
"""
import random
import shutil
import subprocess
import time
from pathlib import Path

import numpy as np
import pytest

from rigkit import timesync
from rigkit.protocol import Msg
from rigkit.rig import Rig
from rigkit.runfile import read_run
from rigkit.transport import Bus, BusError, NodeError, PipeTransport

SKETCH = Path(__file__).resolve().parents[2] / "firmware" / "teensy" / "rig_node"

pytestmark = pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")


@pytest.fixture(scope="module")
def emulator(tmp_path_factory):
    exe = tmp_path_factory.mktemp("build") / "rig_node_emulator"
    subprocess.run(["g++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", f"-I{SKETCH}",
                    str(SKETCH / "host_test" / "emulator.cpp"), str(SKETCH / "rk_node.cpp"), "-o", str(exe)],
                   check=True)
    return exe


@pytest.fixture
def rig(emulator, cfg, lib, tmp_path):
    commands = []
    for name, address, ppm in [("teensy_a", 2, 30), ("teensy_b", 3, -15)]:
        (tmp_path / name).mkdir()
        commands.append([str(emulator), "--address", str(address), "--name", name, "--dir", str(tmp_path / name),
                         "--clock-ppm", str(ppm), "--part-bytes", "400000"])
    transport = PipeTransport(commands)
    rig = Rig(cfg, lib, Bus(transport, 16, timeout=2.0, retries=1))
    rig.folder = tmp_path
    yield rig
    transport.close()


def test_frames_match_the_python_codec(rig):
    rng = random.Random(7)
    for n in [0, 1, 2, 253, 254, 255, 256, 508, 509, 1000, 1024]:
        for zeros in (0.0, 0.3, 1.0):
            payload = bytes(0 if rng.random() < zeros else rng.randrange(1, 256) for _ in range(n))
            assert rig.bus.request(2, Msg.PING, payload) == payload
    assert rig.bus.crc_errors == 0 and rig.bus.stats["retries"] == 0


def test_identity_status_and_unknown_message(rig):
    ident = rig.ident("teensy_a")
    assert ident["name"] == "teensy_a" and ident["firmware"].startswith("rig_node") and ident["config_sha256"] is None
    status = rig.bus.request_json(3, Msg.STATUS)
    assert status["state"] == "idle" and status["run_id"] is None and status["frame_errors"] == 0
    with pytest.raises(NodeError, match="unknown command"):
        rig.bus.request(2, 0x7E)
    with pytest.raises(BusError):
        Bus(rig.bus.transport, 16, timeout=0.2, retries=0).request(9, Msg.PING, b"x")  # nobody at address 9


def test_config_push_builds_the_stream_table_and_survives_restart(rig, emulator):
    sha = rig.push_config("teensy_b")
    assert rig.node_config_hash("teensy_b") == sha
    assert rig.bus.request_json(3, Msg.STATUS)["streams"] == 6      # 3 IMUs, 2 microphones, current
    assert (rig.folder / "teensy_b" / "node.json").exists()
    with pytest.raises(NodeError, match="hash differs"):
        rig.bus.request(3, Msg.CONFIG_COMMIT, bytes(32))
    # A node started again on the same folder comes up with the stored configuration.
    again = PipeTransport([[str(emulator), "--address", "3", "--name", "teensy_b", "--dir", str(rig.folder / "teensy_b")]])
    try:
        bus = Bus(again, 16, timeout=2.0)
        assert bus.request_json(3, Msg.CONFIG_HASH)["sha256"] == sha
        assert bus.request_json(3, Msg.STATUS)["streams"] == 6
    finally:
        again.close()


def test_capture_peek_and_file_services(rig):
    rig.push_config("teensy_a")
    header, data = rig.capture("acc_2", 0.5)
    assert header["rate_hz"] == 26667 and header["node"] == "teensy_a" and abs(len(data) - 13334) <= 1
    assert abs(data.z.mean() - 1.0) < 0.001 and 0.013 < data.x.std() < 0.015     # 20 mg sine: 14.1 mg RMS
    peek = rig.peek("acc_0")
    assert peek["channels"] == ["x", "y", "z"] and abs(peek["mean"][2] - 1.0) < 0.001 and peek["n"] > 1000
    names = [f["name"] for f in rig.list_files("teensy_a")]
    assert names == ["cap_acc_2.rkc", "node.json"]
    rig.bus.request(2, Msg.FILE_DELETE, b"cap_acc_2.rkc")
    with pytest.raises(NodeError, match="not found"):
        rig.bus.request(2, Msg.FILE_INFO, b"cap_acc_2.rkc")
    with pytest.raises(NodeError, match="not found"):
        rig.bus.request_json(2, Msg.CAPTURE, {"device": "imu_0", "duration_ms": 10})   # imu_0 is on the other node


def test_bus_speed_gives_the_rate_of_each_stream(rig):
    nominal = {"iis3dwb": 26667, "lsm6dsv16x": 200, "ics43434": 44118, "cr4110": 20}  # rk_parts.h
    for node in ("teensy_a", "teensy_b"):
        rig.push_config(node)
        result = rig.selftest(node, "bus_speed")
        assert result["errors"] == 0 and result["reads_per_s"]
        for device, rate in result["reads_per_s"].items():
            assert rate == pytest.approx(nominal[rig.cfg["devices"][device]["part"]], rel=0.01), device


def test_time_marks_and_clock_fit(rig):
    rig.time_sync(count=12, interval_s=0.1)
    for node, ppm in [("teensy_a", 30), ("teensy_b", -15)]:
        pairs = rig.time_pairs(node)
        assert len(pairs) == 8
        fit = timesync.fit_clock(pairs)
        assert fit["residual_max_us"] < 20000     # pipe and scheduler jitter on this computer, not line timing


def test_run_writes_a_readable_run_file_in_parts(rig):
    rig.push_config("teensy_a")
    rig.time_sync(count=3, interval_s=0.05)
    start = rig.bus.request_json(2, Msg.ARM, {"run_id": "t1", "start_utc_ns": time.time_ns() + 300_000_000})
    assert start is None and rig.bus.request_json(2, Msg.STATUS)["state"] == "armed"
    with pytest.raises(NodeError, match="busy"):
        rig.bus.request_json(2, Msg.ARM, {"run_id": "t2", "start_utc_ns": 0})
    time.sleep(0.5)
    status = rig.bus.request_json(2, Msg.STATUS)
    assert status["state"] == "running" and status["run_id"] == "t1" and not status["start_unsynced"]
    assert rig.peek("acc_1")["n"] > 0          # statistics come from the run's own blocks
    with pytest.raises(NodeError, match="busy"):
        rig.bus.request_json(2, Msg.CAPTURE, {"device": "acc_2", "duration_ms": 10})
    rig.time_sync(count=2, interval_s=0.05)
    time.sleep(1.0)
    rig.bus.request_json(2, Msg.STOP, {"stop_utc_ns": 0})
    assert rig.bus.request_json(2, Msg.STATUS)["state"] == "idle"

    parts = sorted(f["name"] for f in rig.list_files("teensy_a") if f["name"].startswith("run_t1_"))
    assert len(parts) >= 2 and parts[0] == "run_t1_p000.rkr"      # 0.48 MB/s into 400 kB parts
    total = 0
    for i, name in enumerate(parts):
        run = read_run(rig.read_file("teensy_a", name))
        assert run.problems == [] and run.header["part"] == i and run.header["run_id"] == "t1"
        assert run.end["last_part"] == (i == len(parts) - 1)
        summary = run.summary()
        assert list(summary.device) == ["acc_0", "acc_1", "acc_2"]   # the pushed configuration is key-sorted
        assert summary.seq_gaps.sum() == (0 if i == 0 else 3)      # numbering carries on across parts
        total += int(summary.samples[0])
    assert 0.9 * 26667 * 1.2 < total < 26667 * 4.0                 # 1.2 s or more of data, with slack for a slow computer
    first = read_run((rig.folder / "teensy_a" / parts[0]).read_bytes())
    assert len(first.time_pairs) >= 3 and first.header["config_sha256"] == rig.node_config_hash("teensy_a")
    frame = first.frame("acc_2")
    assert "utc" in frame and abs(frame.z.mean() - 1.0) < 0.001
    assert abs(first.summary().measured_rate_hz[0] - 26667) < 150
    # Sample times in UTC start at the agreed start time (placed with few early pairs, on a shared computer: allow 100 ms).
    assert abs(frame.utc.iloc[0].value - first.header["start_utc_ns"]) < 100e6


def test_unsynced_start_is_flagged(rig):
    rig.push_config("teensy_b")
    rig.bus.request_json(3, Msg.ARM, {"run_id": "u1", "start_utc_ns": time.time_ns()})
    time.sleep(0.3)
    assert rig.bus.request_json(3, Msg.STATUS)["start_unsynced"] is True
    rig.bus.request_json(3, Msg.STOP, {"stop_utc_ns": 0})
    run = read_run((rig.folder / "teensy_b" / "run_u1_p000.rkr").read_bytes())
    assert run.header["start_unsynced"] is True and run.problems == []
    amps = run.frame("ct_test_pc")
    assert amps.amps.between(2.9, 3.1).all() and np.isclose(run.streams[run.stream_index("imu_0")]["rate_hz"], 200)   # version 1 polls the IMUs at 200 Hz


def test_live_collector_reads_the_firmware_during_a_run(rig):
    from rigkit import live

    for node in ("teensy_a", "teensy_b"):
        rig.push_config(node)
    store = live.LiveStore()
    col = live.Collector(rig, store)
    rig.time_sync(count=3, interval_s=0.05)
    for address in (2, 3):
        rig.bus.request_json(address, Msg.ARM, {"run_id": "live1", "start_utc_ns": time.time_ns() + 200_000_000})
    time.sleep(0.8)
    col.poll_once(now=0.0)
    for address in (2, 3):
        rig.bus.request_json(address, Msg.STOP, {"stop_utc_ns": 0})
    status = {e["key"]: e for e in store.since(0) if e["kind"] == "status"}
    assert status["teensy_a"]["state"] == "running" and status["teensy_a"]["dropped_samples"] == 0
    assert status["teensy_a"]["remaining_s"] > 0 and status["pi"]["state"] == "NO REPLY"
    stats = {e["key"]: e for e in store.since(0) if e["kind"] == "stats"}
    wanted = {d for d, v in col.devices.items() if v["node"] != "pi"}     # no Pi behind this bus: asked once, then left alone
    assert set(stats) == wanted                              # every stream answers PEEK while it is being recorded
    assert col._counts["failed"] == 1 and "pi" in col._down
    assert all(len(e["rms"]) == len(e["channels"]) and e["n"] > 0 for e in stats.values())


def test_live_signal_from_the_firmware_matches_the_simulated_node(rig):
    """The same checks as tests/test_live.py makes on the Python node, on the code that runs on the Teensy."""
    rig.push_config("teensy_a")
    idle = rig.live("acc_0", 100)
    assert idle["idle"] and idle["n"] == 0 and idle["channels"] == 3
    rig.time_sync(count=3, interval_s=0.05)
    rig.bus.request_json(2, Msg.ARM, {"run_id": "lv", "start_utc_ns": time.time_ns() + 100_000_000})
    time.sleep(0.4)
    rig.live("acc_0", 100)
    time.sleep(0.5)
    a = rig.live("acc_0", 100)
    time.sleep(0.3)
    b = rig.live("acc_0", 100)
    assert not a["idle"] and not a["lost"] and a["every"] == 267 and abs(a["rate_hz"] - 26667 / 267) < 0.01
    assert 35 <= a["n"] <= 65 and 20 <= b["n"] <= 45
    assert np.allclose(a["samples"].mean(axis=0), [0, 0, 1], atol=0.02)
    # The 20 mg line at 120 Hz lies above the reduced band. A single mean of 267 samples would leave 3 mg of
    # it folded down to 20 Hz; the three-stage filter leaves less than a tenth of that.
    assert a["samples"][:, 0].std() < 3e-4
    gap = (b["t0_us"] - a["t0_us"]) / 1e6 - a["n"] / a["rate_hz"]
    assert abs(gap) < 0.005                                               # the second reply continues the first
    assert rig.live("acc_0", 20)["n"] == 0
    time.sleep(0.4)
    slow = rig.live("acc_0", 20)
    assert 4 <= slow["n"] <= 12 and abs(slow["rate_hz"] - 20) < 0.1
    time.sleep(1.5)                                                       # 500 per second unread: the ring of 192 overflows
    rig.live("acc_1", 500)
    time.sleep(1.0)
    over = rig.live("acc_1", 500)
    assert over["lost"] and over["full"] and over["n"] == 162
    assert rig.live("acc_0", 0)["n"] == 0
    status = rig.bus.request_json(2, Msg.STATUS)
    assert status["state"] == "running" and status["dropped_samples"] == 0     # recording went on untouched
    rig.bus.request_json(2, Msg.STOP, {"stop_utc_ns": 0})
    parts = sorted(f["name"] for f in rig.list_files("teensy_a") if f["name"].startswith("run_lv_"))
    run = read_run((rig.folder / "teensy_a" / parts[0]).read_bytes())
    assert run.summary().blocks_flagged_lost.sum() == 0 and run.summary().seq_gaps.sum() == 0
    with pytest.raises(NodeError, match="not found"):
        rig.bus.request(2, Msg.LIVE, b'{"device":"no_such_sensor","rate_hz":10}')


def test_firmware_live_slots_run_out_and_a_stale_one_is_freed(rig):
    rig.push_config("teensy_b")
    rig.bus.request_json(3, Msg.ARM, {"run_id": "sl", "start_utc_ns": 0})
    devices = ["imu_0", "imu_1", "imu_2", "mic_left", "mic_right", "ct_test_pc"]
    for d in devices:
        rig.live(d, 20)
    rig.push_config("teensy_a")
    for d in ("acc_0", "acc_1", "acc_2"):                 # the other node has its own slots
        rig.live(d, 20)
    time.sleep(0.4)
    six = rig.live("imu_2", 20)
    assert six["channels"] == 6 and six["n"] >= 3
    floats = rig.live("ct_test_pc", 20)
    assert floats["n"] >= 3 and np.allclose(floats["samples"], 3.0, atol=0.2)          # a float32 stream, in amperes
    rig.bus.request_json(3, Msg.STOP, {"stop_utc_ns": 0})


def test_firmware_preview_samples_without_writing(rig):
    rig.push_config("teensy_a")
    before = {f["name"] for f in rig.list_files("teensy_a")}
    assert rig.preview(True, nodes=["teensy_a"]) == {"teensy_a": "ok"}
    assert rig.bus.request_json(2, Msg.STATUS)["state"] == "preview"
    rig.live("acc_0", 100)
    time.sleep(0.5)
    got = rig.live("acc_0", 100)
    assert got["n"] >= 30 and got["preview"] and got["idle"] and not got["lost"]
    assert np.allclose(got["samples"].mean(axis=0), [0, 0, 1], atol=0.02)
    peek = rig.peek("acc_1")
    assert peek["n"] > 0 and abs(peek["mean"][2] - 1.0) < 0.01           # statistics from the preview's own blocks
    assert {f["name"] for f in rig.list_files("teensy_a")} == before     # nothing written
    header, data = rig.capture("acc_2", 0.2)                             # a capture ends the preview
    assert len(data) > 1000 and rig.bus.request_json(2, Msg.STATUS)["state"] == "idle"
    rig.preview(True, nodes=["teensy_a"])
    rig.time_sync(count=3, interval_s=0.05)
    rig.bus.request_json(2, Msg.ARM, {"run_id": "pv", "start_utc_ns": time.time_ns() + 100_000_000})   # straight from preview
    time.sleep(0.6)
    assert rig.bus.request_json(2, Msg.STATUS)["state"] == "running"
    assert "busy" in rig.preview(True, nodes=["teensy_a"])["teensy_a"]
    rig.preview(False, nodes=["teensy_a"])
    assert rig.bus.request_json(2, Msg.STATUS)["state"] == "running"
    rig.bus.request_json(2, Msg.STOP, {"stop_utc_ns": 0})
    run = read_run((rig.folder / "teensy_a" / "run_pv_p000.rkr").read_bytes())
    assert run.problems == [] and run.summary().blocks_flagged_lost.sum() == 0


def test_firmware_takes_a_run_up_again_after_losing_power(emulator, cfg, lib, tmp_path):
    """The node's program is killed while it records and started again on the same card folder: it goes on
    recording the same run in a new part file without being asked, and STOP ends it as usual."""
    from rigkit.dataset import Dataset

    folder = tmp_path / "teensy_a"
    folder.mkdir()
    command = [str(emulator), "--address", "2", "--name", "teensy_a", "--dir", str(folder), "--sync-us", "100000"]

    def connect():
        transport = PipeTransport([command])
        return transport, Rig(cfg, lib, Bus(transport, address=16, timeout=2.0))

    transport, rig = connect()
    rig.push_config("teensy_a")
    rig.time_sync(count=3, interval_s=0.05)
    rig.bus.request_json(2, Msg.ARM, {"run_id": "pw", "start_utc_ns": time.time_ns() + 100_000_000})
    time.sleep(1.0)
    first = rig.bus.request_json(2, Msg.STATUS)
    assert first["state"] == "running" and first["resumes"] == 0 and (folder / "run.state").exists()
    transport._procs[0].kill()                                  # the power goes
    transport._procs[0].wait()
    time.sleep(0.4)                                             # stays off for a moment
    transport, rig = connect()                                  # and comes back: nobody sends ARM
    time.sleep(0.6)
    status = rig.bus.request_json(2, Msg.STATUS)
    assert status["state"] == "running" and status["run_id"] == "pw" and status["resumes"] == 1 and status["part"] == 1
    assert status["time_pairs"] == 0 and status["start_unsynced"] is True     # its clock began again: marks are needed
    rig.time_sync(count=3, interval_s=0.05)
    time.sleep(0.5)
    rig.bus.request_json(2, Msg.STOP, {"stop_utc_ns": 0})
    assert not (folder / "run.state").exists()                  # stopped on purpose: nothing to resume next time
    transport.close()
    cut, resumed = read_run((folder / "run_pw_p000.rkr").read_bytes()), read_run((folder / "run_pw_p001.rkr").read_bytes())
    assert cut.header["resumed"] == 0 and resumed.header["resumed"] == 1 and resumed.header["part"] == 1
    assert sum(len(b) for b in cut.blocks) > 50 and cut.end is None            # cut off, and readable up to the cut
    assert resumed.end is not None and any("resumed after restart" in text for _, text in resumed.events)
    ds = Dataset(tmp_path, cfg=cfg)
    assert ds.resumed == {"teensy_a": 1} and ds.problems == []
    table = ds.devices().set_index("device")
    assert table.loc["acc_0", "files"] == 2 and 1.5 < ds.duration_s < 6
    whole = ds.read("acc_0")
    gap = np.diff(whole.t).max()
    assert 0.35 < gap < 3.0 and np.all(np.diff(whole.t) > 0)   # one hole where the power was off, and time runs on
    assert abs(whole.t[0] - time.time()) < 60 and abs(whole.t[-1] - time.time()) < 60
    transport, rig = connect()                                  # a third start: no marker, so it stays idle
    time.sleep(0.3)
    assert rig.bus.request_json(2, Msg.STATUS)["state"] == "idle"
    transport.close()


def check_outputs(rig):
    """LED outputs, the same checks for the firmware's node code and for the Python node."""
    import json

    from rigkit import config

    rig.cfg = config.set_value(rig.cfg, "devices.sync_led_a.settings.flash_period_s", 0.4)
    for node in ("teensy_a", "teensy_b"):
        rig.push_config(node)
    table = rig.outputs().set_index("device")
    assert list(table.role) == ["sync", "sync", "light", "light"] and (table.level == 0).all()
    assert rig.output("case_light_1", on=True)["level"] == 255 and rig.output("case_light_1", level=40)["level"] == 40
    assert rig.output("case_light_1")["level"] == 40                         # asking alone changes nothing
    with pytest.raises(NodeError):
        rig.output("case_light_1", level=300)
    with pytest.raises(NodeError):
        rig.bus.request_json(2, Msg.OUTPUT, {"device": "case_light_1", "on": 1})       # that LED is on the other logger
    with pytest.raises(NodeError):
        rig.output("sync_led_a", flash_ms=60000)
    idle = rig.output("sync_led_a", flash_ms=20)
    assert idle["flashes"] == 1 and idle["role"] == "sync" and idle["t_local_us"] > 0
    rig.time_sync(count=3, interval_s=0.05)
    for address in (2, 3):
        rig.bus.request_json(address, Msg.ARM, {"run_id": "leds", "start_utc_ns": 0})
    time.sleep(1.5)
    by_hand = rig.output("sync_led_b", flash_ms=30)
    rig.output("case_light_2", on=True)
    time.sleep(0.2)
    for address in (2, 3):
        rig.bus.request_json(address, Msg.STOP, {"stop_utc_ns": 0})
    events = {}
    for node in ("teensy_a", "teensy_b"):
        parts = sorted(f["name"] for f in rig.list_files(node) if f["name"].startswith("run_leds_p"))     # a run can span part files
        events[node] = [(t, json.loads(text)) for name in parts for t, text in read_run(rig.read_file(node, name)).events
                        if text.startswith('{"output"')]
    a = [(t, e) for t, e in events["teensy_a"] if e["output"] == "sync_led_a"]
    assert len(a) >= 2 and [e["n"] for _, e in a] == list(range(1, len(a) + 1)) and all(e["flash_ms"] == 100 for _, e in a)
    gaps = np.diff([t for t, _ in a]) / 1e6
    assert ((gaps > 0.39) & (gaps < 0.56)).all()              # the period, plus up to 0.1 s of spread, plus the loop
    b = dict((e["output"], (t, e)) for t, e in events["teensy_b"])
    assert b["sync_led_b"][1] == {"output": "sync_led_b", "flash_ms": 30, "n": 1}
    assert abs(b["sync_led_b"][0] - by_hand["t_local_us"]) < 50               # the instant written is the instant reported
    assert b["case_light_2"][1] == {"output": "case_light_2", "level": 255}
    assert rig.output("sync_led_b")["flashes"] == 1


def test_led_outputs_on_the_firmware_node(rig):
    check_outputs(rig)


def test_led_outputs_on_the_python_node(cfg, lib):
    check_outputs(Rig.simulated(cfg, lib))


def check_pps(rig, late_b_us: float = 0.0):
    """GPS PPS input, the same checks for the firmware's node code and for the Python node."""
    if not rig.is_simulated:            # a simulated node is made with its configuration; the firmware waits for it
        before = rig.bus.request_json(2, Msg.STATUS)
        assert before["pps_pin"] == -1 and before["pps_edges"] == 0 and before["pps_age_ms"] is None
        assert rig.bus.request_json(2, Msg.TIME_REPORT)["pps"] == []
    for node in ("teensy_a", "teensy_b"):
        rig.push_config(node)
    rig.time_sync(count=3, interval_s=0.05)
    time.sleep(2.3)
    for address in (2, 3):
        status = rig.bus.request_json(address, Msg.STATUS)
        assert status["pps_pin"] == 3 and status["pps_edges"] in (2, 3) and status["pps_rejected"] == 0
        assert 0 <= status["pps_age_ms"] < 1100
        held = rig.bus.request_json(address, Msg.TIME_REPORT)["pps"]
        assert len(held) == status["pps_edges"] and np.allclose(np.diff(held), 1e6, atol=300)     # one a second, on the node clock
    table = rig.pps().set_index("device")
    assert list(table.index) == ["pps_a", "pps_b"] and list(table.pin) == ["3", "3"] and (table.edges >= 2).all()
    assert (table.rejected == 0).all() and table.mark_offset_us.notna().all()
    for address in (2, 3):
        rig.bus.request_json(address, Msg.ARM, {"run_id": "pps", "start_utc_ns": 0})
    for _ in range(8):
        rig.time_sync(count=2, interval_s=0.05)
        time.sleep(0.4)
    for address in (2, 3):
        rig.bus.request_json(address, Msg.STOP, {"stop_utc_ns": 0})
    offsets = {}
    for node, address in (("teensy_a", 2), ("teensy_b", 3)):
        parts = sorted(f["name"] for f in rig.list_files(node) if f["name"].startswith("run_pps_p"))
        runs = [read_run(rig.read_file(node, name)) for name in parts]
        edges = [t for run in runs for t in run.pps_edges]
        info = [i for run in runs for i in run.pps_info]
        pairs = [p for run in runs for p in run.time_pairs]
        assert len(edges) >= 3 and all(run.problems == [] for run in runs)
        numbers = [n for n, _gap in info]
        assert numbers == list(range(numbers[0], numbers[0] + len(numbers))) and numbers[0] >= 3      # counted from the input's setup
        assert np.allclose([gap for _n, gap in info], 1e6, atol=300) and np.allclose(np.diff(edges), 1e6, atol=300)
        assert rig.bus.request_json(address, Msg.STATUS)["pps_edges"] >= numbers[-1]
        fit = timesync.best_clock(pairs, edges)
        assert fit["source"] == "pps" and fit["edges_used"] == len(edges) and fit["seconds_missing"] == 0
        assert fit["residual_max_us"] < 300 and fit["marks_compared"] >= 3
        offsets[node] = fit["mark_offset_us"]
        # every edge sits on a whole second of the clock built from them
        on_edges = np.asarray(fit["to_utc_ns"](np.array(edges, dtype=float)))
        assert np.abs(on_edges - np.round(on_edges / 1e9) * 1e9).max() < 1000          # ns
    assert abs(offsets["teensy_a"]) < 20000        # pipe and scheduler delays on this computer, not line timing
    if late_b_us:       # an edge stamped late moves what the marks measure against it by as much, the other way
        assert abs((offsets["teensy_b"] - offsets["teensy_a"]) - late_b_us) < 0.4 * late_b_us


@pytest.fixture
def pps_rig(emulator, cfg, lib, tmp_path):
    commands = []
    for name, address, ppm, extra in [("teensy_a", 2, 30, []), ("teensy_b", 3, -15, ["--pps-late-us", "20000"])]:
        (tmp_path / name).mkdir()
        commands.append([str(emulator), "--address", str(address), "--name", name, "--dir", str(tmp_path / name),
                         "--clock-ppm", str(ppm), "--part-bytes", "400000", "--pps", "1", *extra])
    transport = PipeTransport(commands)
    rig = Rig(cfg, lib, Bus(transport, 16, timeout=2.0, retries=1))
    rig.folder = tmp_path
    yield rig
    transport.close()


def test_pps_edges_on_the_firmware_node(pps_rig):
    check_pps(pps_rig, late_b_us=20000.0)


def test_pps_edges_on_the_python_node(cfg, lib):
    check_pps(Rig.simulated(cfg, lib))


def test_firmware_rejects_edges_that_come_too_soon(emulator, cfg, lib, tmp_path):
    (tmp_path / "teensy_a").mkdir()
    transport = PipeTransport([[str(emulator), "--address", "2", "--name", "teensy_a", "--dir", str(tmp_path / "teensy_a"),
                                "--pps", "1", "--pps-bounce-us", "5000"]])
    try:
        rig = Rig(cfg, lib, Bus(transport, 16, timeout=2.0, retries=1))
        rig.push_config("teensy_a")
        time.sleep(2.3)
        status = rig.bus.request_json(2, Msg.STATUS)
        assert status["pps_edges"] in (2, 3) and status["pps_rejected"] == status["pps_edges"]
        assert np.allclose(np.diff(rig.bus.request_json(2, Msg.TIME_REPORT)["pps"]), 1e6, atol=300)
    finally:
        transport.close()


def test_python_node_rejects_edges_that_come_too_soon():
    from rigkit.simnode import SimNode

    node = SimNode(2, "teensy_a", {"pps_a": {"kind": "timing", "part": "pps_input", "pins": {"in": "3"}}})
    node.faults["no_pps"] = True                    # only the edges given here
    for t in (1_000_000, 1_005_000, 2_000_000, 2_099_999, 3_000_000):
        node.pps_edge(t)
    status = node.status()
    assert status["pps_pin"] == 3 and status["pps_edges"] == 3 and status["pps_rejected"] == 2
    assert node._pps_recent == [1_000_000, 2_000_000, 3_000_000]


def test_config_note_names_a_fresh_node_and_another_configuration(rig):
    assert "run section 11.3 first" in rig.config_note("teensy_a")
    rig.push_config("teensy_a")
    assert rig.config_note("teensy_a") == ""
    rig.cfg["experiment"]["name"] += " changed"
    assert "another configuration" in rig.config_note("teensy_a")
