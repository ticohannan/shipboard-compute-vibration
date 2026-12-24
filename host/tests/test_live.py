# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Live collector, dashboard service and replay, against simulated nodes."""
import json
import time
import urllib.error
import urllib.request

import numpy as np
import pytest

from rigkit import live, replay, windiag
from rigkit.dashboard import Dashboard, start_live, start_replay
from rigkit.rig import Rig
from rigkit.runfile import read_run, scan_run
from rigkit.testpc import Agent, TestPC


@pytest.fixture
def rig(cfg, lib):
    return Rig.simulated(cfg, lib)


def kinds(store, kind):
    return [e for e in store.since(0) if e["kind"] == kind]


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.read()


def post(url, obj):
    request = urllib.request.Request(url, data=json.dumps(obj).encode())
    try:
        with urllib.request.urlopen(request, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_store_ids_log_and_json_safety(tmp_path):
    store = live.LiveStore(maxlen=5, log_path=tmp_path / "live.jsonl")
    for k in range(8):
        store.push("stats", "a", value=np.float32(k), bad=float("nan"), arr=np.arange(2))
    events = store.since(0)
    assert [e["id"] for e in events] == [4, 5, 6, 7, 8]            # the oldest fell out of the ring
    assert [e["id"] for e in store.since(6)] == [7, 8] and store.since(8) == []
    assert events[-1]["bad"] is None and events[-1]["arr"] == [0, 1] and events[-1]["value"] == 7.0
    json.dumps(events, allow_nan=False)
    (tmp_path / "live.jsonl").open("a").write('{"id": 9, "cut off')
    assert len(live.read_log(tmp_path / "live.jsonl")) == 8        # the log keeps everything; the torn line is ignored


def test_collector_polls_status_and_every_sensor(rig, tmp_path):
    store = live.LiveStore()
    col = live.Collector(rig, store, folder=tmp_path)
    col.poll_once(now=100.0)
    status = {e["key"]: e for e in kinds(store, "status")}
    assert set(status) == {"pi", "teensy_a", "teensy_b", "laptop"}
    assert status["teensy_a"]["state"] == "idle" and status["teensy_a"]["remaining_s"] > 3600
    stats = {e["key"]: e for e in kinds(store, "stats")}
    assert set(stats) == set(col.devices) and "cam_0" not in stats and "gps" not in stats
    vib = next(d for d, v in col.devices.items() if v["kind"] == "accelerometer")
    assert stats[vib]["channels"] == ["x", "y", "z"] and abs(stats[vib]["mean"][2] - 1.0) < 0.01
    assert store.meta["simulated"] is True and store.meta["devices"][vib]["node"] == "teensy_a"
    # Nothing is due again until its period has passed; slow sensors wait for their own, longer period.
    col.poll_once(now=100.5)
    assert len(kinds(store, "stats")) == len(stats)
    col.poll_once(now=101.01)
    slow = [d for d, v in col.devices.items() if v["kind"] in live.SLOW_KINDS]
    assert len(kinds(store, "stats")) == 2 * len(stats) - len(slow)


def test_settings_change_while_running(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store)
    col.poll_once(now=0.0)
    n0 = len(kinds(store, "stats"))
    col.enable("teensy_b", on=False)                       # a whole node off
    col.set(stats_period_s=0.25, status_period_s=4)
    assert kinds(store, "settings")[-1]["stats_period_s"] == 0.25      # the change itself is on record
    col.poll_once(now=10.0)
    fresh = kinds(store, "stats")[n0:]
    assert fresh and all(col.devices[e["key"]]["node"] != "teensy_b" for e in fresh)
    col.set(paused=True)
    before = len(store.since(0))
    col.poll_once(now=20.0)
    assert len(store.since(0)) == before
    col.set(paused=False, devices={next(iter(col.devices)): False})
    with pytest.raises(ValueError):
        col.set(devices={"no_such_sensor": True})
    with pytest.raises(ValueError):
        col.set(stats_period_s=0)
    with pytest.raises(ValueError):
        col.set(arm=True)                                   # the collector has no settings that act on a node


def test_bus_limit_keeps_status_and_drops_sensor_polls(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store, settings={"bus_share_limit": 0.05})
    col._busy.append((time.monotonic(), 4.0))               # as if our polls had filled the last seconds
    col.poll_once(now=0.0)
    assert len(kinds(store, "status")) == 3 and kinds(store, "stats") == []
    assert col._counts["skipped"] == len(col.devices)
    assert kinds(store, "bus")[0]["share"] > 0.05


def test_collector_gives_way_to_a_cell_using_the_bus(rig):
    import threading

    store = live.LiveStore()
    col = live.Collector(rig, store)
    held, release = threading.Event(), threading.Event()

    def cell():
        with rig.bus.lock:
            held.set()
            release.wait(5)

    t = threading.Thread(target=cell)
    t.start()
    held.wait(5)
    col._status("teensy_a")
    release.set()
    t.join()
    assert kinds(store, "status") == [] and col._counts["skipped"] == 1


def test_run_state_and_storage_countdown(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store)
    rig.time_sync(count=3, interval_s=0.01)
    rig.arm("r1", start_in_s=0.0)
    time.sleep(0.05)
    col.poll_once(now=0.0)
    time.sleep(0.2)
    col.poll_once(now=5.0)
    a = [e for e in kinds(store, "status") if e["key"] == "teensy_a"]
    assert a[-1]["state"] == "running" and a[-1]["run_elapsed_s"] >= 0.2
    assert a[-1]["est_free"] < a[0]["est_free"]            # counts down although the node's own figure stands still
    rig.stop()


def test_last_row_of_growing_logs(tmp_path):
    gpu = tmp_path / "gpu_log.csv"
    gpu.write_text("timestamp, index, temperature.gpu, power.draw [W], pstate\n"
                   "2026/01/01 00:00:01.000, 0, 50, 100.5, P0\n2026/01/01 00:00:02.000, 0, 51, [N/A], P0\n2026/01/01 00:0")
    row = windiag.last_row(gpu)
    assert row["temperature.gpu"] == 51 and row["power.draw"] == "[N/A]" and row["timestamp"].endswith("02.000")
    perf = tmp_path / "perf_log.csv"
    perf.write_text('"(PDH-CSV 4.0) (Central Standard Time)(360)","\\\\\\\\PC\\\\Processor Information(_Total)\\\\% Processor Utility",'
                    '"\\\\\\\\PC\\\\Memory\\\\Available MBytes"\n"01/01/2026 00:00:01.000","12.5","30000"\n')
    assert windiag.short_perf(windiag.last_row(perf)) == {"timestamp": "01/01/2026 00:00:01.000", "cpu_percent": 12.5,
                                                         "memory_available_mb": 30000.0}
    assert windiag.last_row(tmp_path / "missing.csv") == {}
    (tmp_path / "only_header.csv").write_text("a, b\n")
    assert windiag.last_row(tmp_path / "only_header.csv") == {}


def test_agent_live_call_and_collector(rig, tmp_path):
    agent = Agent(tmp_path / "agent")
    server = agent.serve("127.0.0.1", 0)
    client = TestPC(f"http://127.0.0.1:{server.server_address[1]}")
    client.call("session", run_id="r1")
    (agent.folder / "gpu_log.csv").write_text("timestamp, temperature.gpu\n2026/01/01 00:00:01.000, 61\n")
    row = client.call("live")
    assert row["gpu"]["temperature.gpu"] == 61 and row["disk_free"] > 0 and row["burst_counts"] == {}
    store = live.LiveStore()
    live.Collector(rig, store, testpc=client).poll_once(now=0.0)
    assert kinds(store, "testpc")[0]["gpu"]["temperature.gpu"] == 61
    sim = live.SimulatedTestPC(client).call("live")
    assert sim["simulated"] is True and "power.draw" in sim["gpu"]
    server.shutdown()
    server.server_close()
    live.Collector(rig, store, testpc=client).poll_once(now=0.0)      # agent gone: reported, not raised
    assert kinds(store, "testpc")[-1]["state"] == "NO REPLY"


def test_dashboard_serves_page_data_and_settings(rig, tmp_path):
    sess = start_live(rig, tmp_path, port=0, stats_period_s=0.25)
    try:
        assert b"<canvas" in get(sess.url) or b"canvas" in get(sess.url)
        deadline = time.time() + 5
        while time.time() < deadline and not kinds(sess.store, "stats"):
            time.sleep(0.05)
        data = json.loads(get(sess.url + "data?since=0"))
        assert data["controls"] is True and data["settings"]["stats_period_s"] == 0.25
        assert {"status", "stats", "settings", "bus"} <= {e["kind"] for e in data["events"]}
        last = max(e["id"] for e in data["events"])
        assert all(e["id"] > last for e in json.loads(get(sess.url + f"data?since={last}"))["events"])
        code, reply = post(sess.url + "settings", {"stats_period_s": 2, "devices": {"mic_left": False}})
        assert code == 200 and sess.source.settings["stats_period_s"] == 2.0
        assert sess.source.settings["devices"]["mic_left"] is False
        assert post(sess.url + "settings", {"nonsense": 1})[0] == 400
        assert (tmp_path / "live.jsonl").stat().st_size > 0
    finally:
        sess.stop()
    assert not sess.source.running


def test_watching_without_a_source_cannot_change_settings():
    board = Dashboard(live.LiveStore(), source=None, port=0).start()
    try:
        assert json.loads(get(board.url + "data"))["controls"] is False
        assert post(board.url + "settings", {"paused": True})[0] == 403
    finally:
        board.stop()


@pytest.fixture
def recorded(rig, tmp_path):
    """A session folder with run files from two simulated loggers, live events and a test PC log."""
    store = live.LiveStore(log_path=tmp_path / "live.jsonl")
    col = live.Collector(rig, store)
    rig.time_sync(count=5, interval_s=0.01)
    rig.arm("r1", start_in_s=0.0)
    time.sleep(0.6)
    col.poll_once(now=0.0)
    rig.stop()
    for node in ("teensy_a", "teensy_b"):
        name = next(f["name"] for f in rig.list_files(node) if f["name"].startswith("run_"))
        (tmp_path / f"{node}_{name}").write_bytes(rig.read_file(node, name))
    (tmp_path / "testpc").mkdir()
    stamp = time.strftime("%Y/%m/%d %H:%M:%S", time.gmtime())
    (tmp_path / "testpc" / "gpu_log.csv").write_text(f"timestamp, temperature.gpu [C]\n{stamp}.000, 55\n")
    return tmp_path


def test_scan_run_matches_read_run(recorded):
    path = next(recorded.glob("teensy_a_*.rkr"))
    whole = read_run(path)
    blocks = scan_run(path)
    header = next(blocks)
    assert header["streams"] == whole.streams
    counts = [0] * len(whole.streams)
    pairs = 0
    for btype, stream, _t, _seq, _flags, payload in blocks:
        if btype == 1:
            s = whole.streams[stream]
            counts[stream] += len(payload) // (np.dtype(s["dtype"]).itemsize * len(s["channels"]))
        pairs += btype == 2
    assert counts == [len(whole.raw(i)) for i in range(len(whole.streams))] and pairs == len(whole.time_pairs)
    skipped = [b for b in scan_run(path, payload_types=(2,))][1:]
    assert all(b[5] is None for b in skipped if b[0] == 1) and len(skipped) > pairs


def test_replay_events_are_ordered_and_carry_waveform_and_spectrum(recorded):
    player = replay.Replay(live.LiveStore(), recorded, window_s=0.25)
    events = list(player.events())
    times = [e["t"] for e in events]
    assert times == sorted(times) and abs(times[0] - time.time()) < 120       # on the UTC clock, from the time marks
    by_kind = {}
    for e in events:
        by_kind.setdefault(e["kind"], []).append(e)
    assert {"stats", "wave", "spectrum", "status", "testpc"} <= set(by_kind)
    assert all("lost" in e for e in by_kind["stats"] if e["key"] in player.covered)   # from run files, not the live record
    assert any(e["key"].startswith("temp") for e in by_kind["stats"])         # no run file for the Pi here: live record used
    vib = next(d for d, v in player.store.meta["devices"].items() if v["channels"] == ["x", "y", "z"])
    spec = [e for e in by_kind["spectrum"] if e["key"] == vib][-1]
    peak = spec["freq_hz"][int(np.argmax(spec["amp"][0]))]
    assert 105 < peak < 135                                                    # the simulated 120 Hz line
    wave = [e for e in by_kind["wave"] if e["key"] == vib][0]
    assert 150 < wave["rate_hz"] < 260 and abs(np.mean(wave["samples"][2]) - 1.0) < 0.01
    assert any(e.get("gpu", {}).get("temperature.gpu") == 55 for e in by_kind["testpc"])


def test_replay_plays_into_the_dashboard_and_obeys_speed_and_pause(recorded):
    sess = start_replay(recorded, speed=50, port=0)
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not any(e.get("state") == "finished" for e in kinds(sess.store, "replay")):
            time.sleep(0.05)
        data = json.loads(get(sess.url + "data"))
        assert data["meta"]["mode"] == "replay" and data["meta"]["simulated"] is True
        assert {"wave", "spectrum", "stats"} <= {e["kind"] for e in data["events"]}
        changed = post(sess.url + "settings", {"replay_speed": 2, "paused": True})[1]["settings"]
        assert changed["replay_speed"] == 2.0 and changed["paused"] is True and changed["duration_s"] > 0
        assert post(sess.url + "settings", {"stats_period_s": 1})[0] == 400      # a live setting means nothing to a replay
    finally:
        sess.stop()
    assert not sess.source.running


def test_reduce_wave_and_spectrum_bins():
    rate = 1000.0
    t = np.arange(4000) / rate
    x = np.stack([0.5 * np.sin(2 * np.pi * 50 * t), np.ones_like(t)], axis=1)
    wave, wave_rate = replay.reduce_wave(x, rate, 100)
    assert wave.shape == (400, 2) and wave_rate == 100 and np.allclose(wave[:, 1], 1)
    freq, amp = replay.spectrum_bins(x, rate)
    k = int(np.argmax(amp[:, 0]))
    assert abs(freq[k] - 50) < 3 and abs(amp[k, 0] - 0.5 / np.sqrt(2)) < 0.02   # RMS of a 0.5 amplitude sine
    assert amp[:, 1].max() < 1e-9                                               # the mean is removed


def test_camera_feed_overlay_and_recording(tmp_path):
    cv2 = pytest.importorskip("cv2")
    from rigkit import camera
    from rigkit.dashboard import camera_feeds

    seen = []
    feed = camera.CameraFeed(camera.practice_frame, name="cam_x", fps=40, tags_every=1, record_to=tmp_path / "cam_x",
                             on_tags=lambda t, tags: seen.append((t, tags))).start()
    n, jpeg = feed.jpeg(after=3, timeout=5)
    feed.stop()
    assert n > 3 and jpeg[:2] == b"\xff\xd8" and feed.error is None
    assert {t["id"] for t in seen[-1][1]} == {0, 1}
    lines = (tmp_path / "cam_x_frames.csv").read_text().splitlines()
    assert lines[0] == "frame,utc_ns" and len(lines) > 4 and (tmp_path / "cam_x.avi").stat().st_size > 1000
    video = cv2.VideoCapture(str(tmp_path / "cam_x.avi"))
    assert video.read()[0]
    video.release()


def test_camera_tags_become_sensor_events(cfg, lib):
    pytest.importorskip("cv2")
    from rigkit.dashboard import camera_feeds

    store = live.LiveStore()
    feeds = camera_feeds(cfg, lib, store, simulate=True, tag_period_s=0.0)
    assert [f.name for f in feeds] == ["cam_0", "cam_1"]
    feeds[0].start()
    feeds[0].jpeg(after=6, timeout=5)
    feeds[0].stop()
    tags = [e for e in store.since(0) if e["key"] == "cam_0:tag1"]
    assert tags and tags[0]["unit"] == "px" and tags[0]["mean"] == [0, 0]


def test_a_hung_test_pc_does_not_hold_up_the_bus_polls(rig):
    import socket

    silent = socket.socket()                     # accepts connections and never answers
    silent.bind(("127.0.0.1", 0))
    silent.listen(5)
    store = live.LiveStore()
    live.Collector.TESTPC_TIMEOUT_S, keep = 0.5, live.Collector.TESTPC_TIMEOUT_S
    try:
        col = live.Collector(rig, store, testpc=TestPC(f"http://127.0.0.1:{silent.getsockname()[1]}"),
                             settings={"stats_period_s": 0.25, "testpc_period_s": 0.25}).start()
        time.sleep(1.5)
        col.stop()
    finally:
        live.Collector.TESTPC_TIMEOUT_S = keep
        silent.close()
    assert kinds(store, "testpc") and all(e["state"] == "NO REPLY" for e in kinds(store, "testpc"))
    vib = next(d for d, v in col.devices.items() if v["kind"] == "accelerometer")
    assert len([e for e in kinds(store, "stats") if e["key"] == vib]) >= 4      # sensors kept their own pace


def test_link_board_rows_reach_the_store(rig):
    from rigkit import heartbeat

    answers = iter([{"utc_ns": time.time_ns()}])
    board = heartbeat.Board()
    board.add("LAN: something", heartbeat.Poller("LAN: something", lambda: next(answers), period_s=30))
    try:
        store = live.LiveStore()
        live.Collector(rig, store, links=board).poll_once(now=0.0)
        rows = kinds(store, "links")[0]["rows"]
        assert rows[0]["link"] == "LAN: something" and set(rows[0]) == {"link", "state", "age_s", "detail", "simulated"}
        assert board.states == {}                      # the board's own change log is left to the board
    finally:
        board.stop()


# ---- reduced live signal from the loggers (LIVE) ---------------------------------------------------

def start_run(rig, run_id="lv"):
    rig.time_sync(count=3, interval_s=0.01)
    rig.arm(run_id, start_in_s=0.0)


def test_live_message_gives_reduced_samples_only_while_recording(rig):
    idle = rig.live("acc_0", 100)
    assert idle["idle"] and idle["n"] == 0 and idle["channels"] == 3
    start_run(rig)
    first = rig.live("acc_0", 100)                       # switches it on; little or nothing gathered yet
    time.sleep(0.5)
    a = rig.live("acc_0", 100)
    time.sleep(0.3)
    b = rig.live("acc_0", 100)
    assert not a["idle"] and not a["lost"] and a["every"] == 267 and abs(a["rate_hz"] - 26667 / 267) < 0.01
    assert 35 <= a["n"] <= 60 and 20 <= b["n"] <= 40                      # about 100 per second
    assert np.allclose(a["samples"].mean(axis=0), [0, 0, 1], atol=0.01)     # 1 g on z, in physical units
    # The 20 mg line at 120 Hz lies above the reduced band. A single mean of 267 samples would leave 3 mg of
    # it folded down to 20 Hz; the three-stage filter leaves less than a tenth of that.
    assert a["samples"][:, 0].std() < 3e-4
    gap = (b["t0_us"] - a["t0_us"]) / 1e6 - a["n"] / a["rate_hz"]
    assert abs(gap) < 0.002 and first["n"] <= 5                           # the second reply continues the first
    assert rig.live("acc_0", 20)["n"] == 0                                # new rate: starts clean
    time.sleep(0.3)
    slow = rig.live("acc_0", 20)
    assert 3 <= slow["n"] <= 9 and abs(slow["rate_hz"] - 20) < 0.1
    assert rig.live("acc_0", 0)["n"] == 0                                 # off
    rig.stop()
    with pytest.raises(Exception, match="no live signal"):
        rig.live("temp_0", 1)                                             # a probe read once a second has none


def test_live_ring_overflow_is_flagged_and_slots_are_limited(lib):
    from rigkit.protocol import LIVE_RING, LIVE_SLOTS, Frame, Msg, Status, unpack_live
    from rigkit.simnode import SimNode

    node = SimNode(2, "n", {f"a{i}": {"kind": "accelerometer", "rate_hz": 1000.0, "channels": ["x", "y", "z"]}
                            for i in range(LIVE_SLOTS + 1)})

    def live(device, rate):
        reply = node.handle(Frame(2, 16, 1, Msg.LIVE, json.dumps({"device": device, "rate_hz": rate}).encode()))
        return reply.payload[0], reply.payload[1:]

    node.state = "running"
    for i in range(LIVE_SLOTS):
        assert live(f"a{i}", 500)[0] == Status.OK
    code, text = live(f"a{LIVE_SLOTS}", 500)
    assert code == Status.BUSY and b"slot" in text
    live("a0", 0)
    assert live(f"a{LIVE_SLOTS}", 500)[0] == Status.OK                    # a freed slot can be taken
    node._live_last["a1"] = node.local_us() / 1e6 - 1.0                   # one second unread at 500 per second
    got = unpack_live(live("a1", 500)[1])
    assert got["lost"] and got["full"] and got["n"] == 162                # what fits one reply; the ring kept the newest
    rest = unpack_live(live("a1", 500)[1])
    assert not rest["lost"] and got["n"] + rest["n"] <= LIVE_RING + 5


def test_collector_turns_the_live_signal_into_wave_and_spectrum_events(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store)
    assert set(col.settings["live"].values()) == {False} and "temp_0" not in col.settings["live"]   # off until asked
    col.poll_once(now=0.0)
    assert kinds(store, "wave") == [] and rig.bus.transport.nodes[0]._live == {}
    start_run(rig)
    col.enable_live("acc_0", "imu_1", rate_hz=100)
    for k in range(8):
        time.sleep(0.2)
        col.poll_once(now=10.0 + k)
    waves = kinds(store, "wave")
    assert {e["key"] for e in waves} == {"acc_0", "imu_1"}
    acc = [e for e in waves if e["key"] == "acc_0"]
    assert acc[-1]["channels"] == ["x", "y", "z"] and acc[-1]["unit"] == "g" and len(acc[-1]["samples"]) == 3
    assert abs(np.mean(acc[-1]["samples"][2]) - 1.0) < 0.01 and abs(acc[-1]["t"] - time.time()) < 2
    assert sum(len(e["samples"][0]) for e in acc) > 100
    spec = [e for e in kinds(store, "spectrum") if e["key"] == "acc_0"]
    assert spec and max(spec[-1]["freq_hz"]) <= 50.0 + 1e-6               # up to half the reduced rate
    with pytest.raises(ValueError):
        col.set(live={"temp_0": True})
    node_a = next(n for n in rig.bus.transport.nodes if n.name == "teensy_a")
    assert "acc_0" in node_a._live
    col.enable_live("acc_0", on=False)
    col.poll_once(now=100.0)
    assert "acc_0" not in node_a._live                                     # the logger was told to stop
    rig.stop()


def test_live_signal_that_a_logger_cannot_give_is_switched_off_with_a_note(rig, monkeypatch):
    from rigkit.simnode import SimNode

    monkeypatch.setattr(SimNode, "live_info", lambda self, device: None)
    store = live.LiveStore()
    col = live.Collector(rig, store)
    col.enable_live("acc_1")
    col.poll_once(now=0.0)
    assert col.settings["live"]["acc_1"] is False
    assert any("live signal switched off" in e["text"] for e in kinds(store, "note"))
    assert kinds(store, "settings")[-1]["live"]["acc_1"] is False


def test_live_signal_is_dropped_first_when_the_bus_is_busy(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store, settings={"bus_share_limit": 0.05})
    start_run(rig)
    col.enable_live("acc_0")
    col._busy.append((time.monotonic(), 4.0))
    col.poll_once(now=0.0)
    assert kinds(store, "wave") == [] and len(kinds(store, "status")) == 3
    rig.stop()


def test_page_switches_the_live_signal_and_replay_shows_what_was_recorded_live(rig, tmp_path):
    sess = start_live(rig, tmp_path, port=0)
    try:
        start_run(rig)
        code, reply = post(sess.url + "settings", {"live": {"mic_left": True}, "live_rate_hz": 200})
        assert code == 200 and reply["settings"]["live"]["mic_left"] is True and reply["settings"]["live_rate_hz"] == 200
        deadline = time.time() + 8
        while time.time() < deadline and len(kinds(sess.store, "wave")) < 3:
            time.sleep(0.05)
        assert kinds(sess.store, "wave")[0]["key"] == "mic_left"
        assert json.loads(get(sess.url + "data"))["meta"]["live_rates_hz"] == live.LIVE_RATES_HZ
    finally:
        sess.stop()
        rig.stop()
    player = replay.Replay(live.LiveStore(), tmp_path)       # no run files copied: the live record is all there is
    assert player.store.meta["simulated"] is True            # and it still says that the data were simulated
    assert any(e["kind"] == "wave" and e["key"] == "mic_left" for e in player.events())


# ---- marks: things worth a second look, on the record and on the plots -------------------------------

def test_marks_from_loggers_test_pc_links_and_operator(rig, tmp_path):
    from rigkit import heartbeat

    answer = {"burst_running": True, "burst_counts": {"ok": 5}, "gpu": {"pcie.link.gen.current": 5.0, "pcie.link.width.current": 16.0}}
    state = {"ok": True}

    def poll():
        if not state["ok"]:
            raise OSError("gone")
        return {"utc_ns": time.time_ns()}

    board = heartbeat.Board()
    board.add("LAN: x", heartbeat.Poller("LAN: x", poll, period_s=30, lost_after=1))
    store = live.LiveStore(log_path=tmp_path / "live.jsonl")
    col = live.Collector(rig, store, testpc=lambda: dict(answer), links=board)
    try:
        board.sources["LAN: x"].poll_once()
        col.poll_once(now=0.0)
        assert kinds(store, "mark") == []                                  # first sight of everything: nothing changed yet
        start_run(rig)
        answer["burst_counts"] = {"ok": 9, "wrong_result": 2}
        answer["gpu"] = {"pcie.link.gen.current": 4.0, "pcie.link.width.current": 16.0}
        node_a = next(n for n in rig.bus.transport.nodes if n.name == "teensy_a")
        node_a.dropped_samples = 3
        state["ok"] = False
        board.sources["LAN: x"].poll_once()
        col.poll_once(now=10.0)
        col.mark("generator 2 on")
        with pytest.raises(ValueError):
            col.mark("x", level="catastrophe")
        texts = {(e["key"], e["level"]): e["text"] for e in kinds(store, "mark")}
        assert texts[("teensy_a", "note")] == "teensy_a: idle \u2192 running"
        assert texts[("teensy_a", "warning")] == "teensy_a: 3 more blocks with samples dropped"
        assert any(e["text"] == "test PC: 2 load jobs ended as wrong result" and e.get("source") == "burst"
                   for e in kinds(store, "mark"))
        assert any(e["text"] == "test PC: GPU link PCIe 5 x16 \u2192 PCIe 4 x16" and e["level"] == "error" for e in kinds(store, "mark"))
        assert texts[("links", "error")] == "LAN: x: ok \u2192 lost" and texts[("operator", "note")] == "generator 2 on"
        n = len(kinds(store, "mark"))
        col.poll_once(now=20.0)
        assert len(kinds(store, "mark")) == n                              # nothing new: no repeats
        rig.bus.transport.nodes.remove(node_a)                             # the logger goes silent
        col.poll_once(now=30.0)
        assert kinds(store, "mark")[-1]["text"] == "teensy_a: no reply (was running)" and kinds(store, "mark")[-1]["level"] == "error"
    finally:
        board.stop()


def test_marks_from_the_page_and_in_replay(rig, tmp_path):
    sess = start_live(rig, tmp_path, port=0)
    try:
        code, reply = post(sess.url + "mark", {"text": "wave from port side <b>"})
        assert code == 200 and reply["mark"]["kind"] == "mark" and reply["mark"]["key"] == "operator"
        assert post(sess.url + "mark", {"text": "x", "level": "nonsense"})[0] == 400
        sess.mark("second note", "warning")
        sess.source.mark("counted live", "error", key="testpc", source="burst")
    finally:
        sess.stop()
    (tmp_path / "testpc").mkdir()
    now_ns = time.time_ns()
    (tmp_path / "testpc" / "burst.jsonl").write_text("\n".join(json.dumps(x) for x in [
        {"header": True}, {"kernel": "cpu_int_matmul", "outcome": "ok", "end_utc_ns": now_ns},
        {"kernel": "gpu_int_matmul", "outcome": "wrong_result", "end_utc_ns": now_ns + 1_000_000}]))
    (tmp_path / "testpc" / "events.json").write_text(json.dumps([
        {"utc": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z", "provider": "nvlddmkm", "id": 13, "class": "gpu_driver_error"},
        {"utc": "not a time", "provider": "x", "id": 1, "class": "other"}]))
    found = [e for e in replay.Replay(live.LiveStore(), tmp_path).events() if e["kind"] == "mark"]
    texts = [e["text"] for e in found]
    assert "wave from port side <b>" in texts and "second note" in texts
    assert "test PC: load job gpu_int_matmul ended as wrong result" in texts
    assert "Windows: gpu driver error (nvlddmkm 13)" in texts
    assert "counted live" not in texts and len(found) == 4        # the job file is here: its own times are used instead
    board = start_replay(tmp_path, speed=1000, port=0)
    try:
        assert post(board.url + "mark", {"text": "x"})[0] == 400  # a replay takes no new marks
    finally:
        board.stop()


# ---- preview: sampling without recording, before a run -------------------------------------------------

def test_preview_gives_live_signal_before_a_run_and_arm_ends_it(rig):
    from rigkit.transport import NodeError

    assert rig.preview(True) == {"pi": "ok", "teensy_a": "ok", "teensy_b": "ok"}
    assert set(rig.status_all().state) == {"preview"}
    rig.live("acc_0", 100)
    time.sleep(0.4)
    got = rig.live("acc_0", 100)
    assert got["n"] >= 20 and got["preview"] and got["idle"]           # samples, and marked as not recording
    assert [f for f in rig.list_files("teensy_a") if f["name"].startswith("run_")] == []
    header, data = rig.capture("acc_1", 0.2)                            # a capture takes the sensor: preview ends
    assert len(data) > 1000 and rig.status_all().set_index("node").state["teensy_a"] == "idle"
    rig.preview(True)
    rig.time_sync(count=3, interval_s=0.01)
    rig.arm("after_preview", start_in_s=0.0)                            # no need to switch the preview off first
    assert set(rig.status_all().state) == {"running"}
    assert "busy" in rig.preview(True)["teensy_a"]                      # a recording is never turned into a preview
    rig.preview(False)
    assert set(rig.status_all().state) == {"running"}                   # and "preview off" leaves it alone
    rig.stop()


def test_collector_preview_switch(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store)
    col.poll_once(now=0.0)
    assert set(rig.status_all().state) == {"idle"}
    col.set(preview=True)
    col.enable_live("acc_0", rate_hz=100)
    for k in range(5):
        time.sleep(0.15)
        col.poll_once(now=10.0 + k)
    assert set(rig.status_all().state) == {"preview"} and kinds(store, "wave")
    assert kinds(store, "mark") == []                                    # going into preview is not an event
    assert kinds(store, "status")[-1]["state"] == "preview"
    start_run(rig)                                                       # the operator arms: preview gives way
    col.poll_once(now=30.0)
    col.poll_once(now=40.0)
    assert set(rig.status_all().state) == {"running"}
    assert [e["text"] for e in kinds(store, "mark")][:1] == ["pi: preview \u2192 running"]
    rig.stop()
    col.poll_once(now=50.0)
    col.poll_once(now=60.0)
    assert set(rig.status_all().state) == {"preview"}                    # after the run the preview comes back
    col.set(preview=False)
    col.poll_once(now=70.0)
    assert set(rig.status_all().state) == {"idle"}
    col.set(preview=True)
    col.poll_once(now=80.0)
    col.poll_once(now=90.0)
    col.stop()                                                           # closing the display ends its previews
    assert set(rig.status_all().state) == {"idle"}


def test_collector_leaves_a_preview_it_did_not_start(rig):
    store = live.LiveStore()
    col = live.Collector(rig, store)
    rig.preview(True, nodes=["teensy_a"])
    col.poll_once(now=0.0)
    col.poll_once(now=10.0)
    col.stop()
    assert rig.status_all().set_index("node").state["teensy_a"] == "preview"
