# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Heartbeats without hardware: a bus master, a listening station and a simulated logger on one
pretend line; the test PC agent on this computer; the board that shows them."""
import json
import time

import pytest

from rigkit import heartbeat
from rigkit.bridge import BusService
from rigkit.heartbeat import Board, BusListener, Poller
from rigkit.protocol import Msg
from rigkit.simnode import SimNode
from rigkit.testpc import Agent, TestPC
from rigkit.transport import Bus, NodeError, Wire


def wait_for(condition, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def line(tmp_path):
    """Master (address 1) with heartbeats to 16, a listening station 16, a simulated logger 2."""
    wire = Wire()
    service = BusService(wire.tap(), node=SimNode(1, "pi", {}), address=1, sync_period_s=0.05, host="127.0.0.1", port=0)
    service.status_log = tmp_path / "status.jsonl"
    service.heartbeat_addresses, service.heartbeat_period_s, service.heartbeat_reply_wait_s = [16], 0.05, 0.05
    listener = BusListener(wire.tap(), 16, "laptop", master_address=1, log_path=tmp_path / "listener.jsonl",
                           stale_after_s=0.3, silent_after_s=0.8, log_period_s=0.2)
    logger = BusListener(wire.tap(), 2, node=SimNode(2, "teensy_a", {}))
    service.start(), listener.start(), logger.start()
    door = heartbeat._DirectDoor(service)
    bus = Bus(door, 16, timeout=1.0, retries=0)
    yield type("Line", (), dict(wire=wire, service=service, listener=listener, bus=bus, folder=tmp_path))
    listener.stop(), logger.stop(), service.stop()


def test_both_directions_of_the_serial_heartbeat(line):
    assert wait_for(lambda: line.listener.snapshot()["state"] == "ok" and line.listener.answered >= 3)
    snap = line.listener.snapshot()
    assert snap["marks"] >= 3 and snap["marks_missed"] == 0 and "1" in snap["heard"] and snap["mark_lag_ms"] is not None
    # The master's side of it, asked through its door as the laptop does over the LAN.
    report = line.bus.request_json(1, Msg.SELFTEST, {"test": "bus_peers"})
    assert report["peers"]["16"]["answering"] is True and report["peers"]["16"]["hb"] is True
    view = heartbeat.master_view_link(line.bus, 1, 16, "laptop heard by pi")
    assert view.poll_once()["ok"] and "answered" in view.snapshot()["detail"]
    # Ordinary traffic through the door still works with the listener on the line, and the listener
    # sees its own request come round and hears the logger's answer.
    assert line.bus.request_json(2, Msg.IDENT)["name"] == "teensy_a"
    assert wait_for(lambda: line.listener.relayed >= 1 and "2" in line.listener.snapshot()["heard"])


def test_pulled_plug_shows_on_both_sides_and_in_the_logs(line):
    assert wait_for(lambda: line.listener.snapshot()["state"] == "ok" and line.service.peers.get(16, {}).get("answering"))
    tap = line.listener.transport
    tap.connected = False
    assert wait_for(lambda: line.listener.snapshot()["state"] == "silent")
    assert wait_for(lambda: line.service.peers[16]["answering"] is False)
    listener_log = line.folder / "listener.jsonl"      # its log is written a moment after the state changes
    assert wait_for(lambda: "stale -> silent" in listener_log.read_text())
    view = heartbeat.master_view_link(line.bus, 1, 16, "laptop heard by pi", lost_after=1)
    assert not view.poll_once()["ok"] and view.state == "lost" and "no answer from address 16" in view.snapshot()["detail"]
    tap.connected = True
    assert wait_for(lambda: line.listener.snapshot()["state"] == "ok" and line.service.peers[16]["answering"])
    assert view.poll_once()["ok"] and view.state == "ok"
    def events():      # the service sets its flag just before it writes the line: give the line time to land
        lines = (line.folder / "status.jsonl").read_text().splitlines()
        return [e for e in (json.loads(x).get("event") for x in lines) if e]

    wait_for(lambda: len(events()) >= 3)
    assert events() == ["heartbeat answering", "heartbeat lost", "heartbeat answering"]
    changes = [json.loads(x).get("event") for x in (line.folder / "listener.jsonl").read_text().splitlines()]
    assert "ok -> stale" in changes and "stale -> silent" in changes and "silent -> ok" in changes


def test_listening_station_answers_but_takes_no_commands():
    wire = Wire()
    listener = BusListener(wire.tap(), 16, "laptop").start()
    bus = Bus(wire.tap(), 1, timeout=1.0, retries=0)
    try:
        assert bus.ping(16) < 1.0
        assert bus.request_json(16, Msg.IDENT)["firmware"].startswith("rigkit listener")
        assert bus.request_json(16, Msg.STATUS)["role"] == "listener"
        for mtype in (Msg.ARM, Msg.CAPTURE, Msg.FILE_DELETE, Msg.CONFIG_PUT):
            with pytest.raises(NodeError, match="unknown command"):
                bus.request(16, mtype, b"{}")
    finally:
        listener.stop()


def test_heartbeat_waits_out_its_time_while_the_client_is_sending(line):
    """Frames waiting from the TCP client must not cut a heartbeat short."""
    assert wait_for(lambda: line.listener.answered >= 1)
    line.listener.reply_delay_s = 0.08
    line.service.heartbeat_reply_wait_s = 0.5
    line.service._pending = bytearray(b"x")       # as if the client had sent its next frame
    assert line.service.heartbeat(16) is True


def test_port_that_fails_is_reported_and_reopened():
    wire = Wire()
    master = Bus(wire.tap(), 1, timeout=1.0, retries=0)

    class Flaky:
        def __init__(self, tap):
            self.tap, self.fail = tap, False

        def read(self, timeout):
            if self.fail:
                raise OSError("device removed")
            return self.tap.read(timeout)

        def write(self, data):
            self.tap.write(data)

        def close(self):
            pass

    made = []

    def reopen():
        if len(made) == 1:               # the second attempt fails: the port is not back yet
            made.append(None)
            raise OSError("could not open port")
        made.append(Flaky(wire.tap()))
        return made[-1]

    listener = BusListener(None, 16, reopen=reopen, reopen_s=0.05).start()
    try:
        assert wait_for(lambda: listener.transport is not None) and master.ping(16) < 1.0
        made[0].fail = True
        assert wait_for(lambda: listener.snapshot()["state"] == "port error")
        assert "OSError" in listener.snapshot()["detail"]
        assert wait_for(lambda: len(made) == 3 and listener.error is None)
        assert master.ping(16) < 1.0 and listener.port_errors == 1
    finally:
        listener.stop()


def test_poller_states_restart_and_log(tmp_path):
    answers = iter([{"utc_ns": time.time_ns() + 250_000_000, "id": 1}, OSError("unreachable"), OSError("unreachable"),
                    {"utc_ns": time.time_ns(), "id": 2}])

    def poll():
        value = next(answers)
        if isinstance(value, Exception):
            raise value
        return value

    poller = Poller("thing", poll, lost_after=2, log_path=tmp_path / "p.jsonl", restart_key="id")
    assert poller.snapshot()["state"] == "waiting"
    states = [poller.poll_once()["state"] for _ in range(4)]
    assert states == ["ok", "ok", "lost", "ok"]            # one failure alone does not change the state
    assert poller.restarts == 1 and poller.failures == 2
    lines = [json.loads(x) for x in (tmp_path / "p.jsonl").read_text().splitlines()]
    assert 200 < lines[0]["clock_offset_ms"] < 300
    assert [x.get("event") for x in lines] == ["waiting -> ok", None, "ok -> lost", "lost -> ok, restarted"]
    assert "unreachable" in lines[2]["error"]


def test_test_pc_heartbeat_and_its_own_log(tmp_path):
    agent = Agent(tmp_path / "agent", token="s3cret")
    server = agent.serve("127.0.0.1", 0)
    client = TestPC(f"http://127.0.0.1:{server.server_address[1]}", "s3cret")
    try:
        client.call("session", run_id="run-7")
        beat = client.call("heartbeat")
        assert beat["run_id"] == "run-7" and beat["burst_running"] is False and beat["beat"] == 1
        assert beat["started_utc_ns"] == agent.started_utc_ns and beat["since_request_s"] is not None
        link = heartbeat.testpc_link(client, log_path=tmp_path / "pc.jsonl", lost_after=1, timeout_s=1.0)
        assert link.poll_once()["ok"]
        snap = link.snapshot()
        assert snap["state"] == "ok" and abs(snap["clock_offset_ms"]) < 500 and "run run-7, no burst running" in snap["detail"]
        agent.started_utc_ns += 1                           # as after a restart of the agent
        assert link.poll_once()["event"] == "restarted" and link.restarts == 1
        # The agent's own heartbeat file is written without anyone asking, and comes back with the run's files.
        agent.start_heartbeat_log(0.05)
        assert wait_for(lambda: (agent.folder / "heartbeat.jsonl").exists())
        assert "heartbeat.jsonl" in [f["name"] for f in client.call("files")["files"]]
        assert json.loads((agent.folder / "heartbeat.jsonl").read_text().splitlines()[0])["run_id"] == "run-7"
        bad = heartbeat.testpc_link(TestPC(client.url, "nope"), lost_after=1)
        assert not bad.poll_once()["ok"] and "403" in bad.snapshot()["detail"]
        agent.stop_heartbeat_log()
        server.shutdown()
        server.server_close()
        assert not link.poll_once()["ok"] and link.snapshot()["state"] == "lost"
    finally:
        agent.stop_heartbeat_log()
        server.shutdown()


def test_board_reports_changes_and_feeds_go_no_go():
    class Source:
        def __init__(self, state):
            self.state = state

        def start(self):
            return self

        def stop(self):
            self.stopped = True

        def snapshot(self):
            return {"link": "x", "state": self.state, "age_s": 0.4, "simulated": False, "detail": "a <b> c"}

    logged = []
    a, b = Source("ok"), Source("lost")
    board = Board(log=lambda event, **data: logged.append((event, data["link"], data["was"], data["state"])))
    board.add("first", a).add("second", b)
    assert list(board.table().state) == ["ok", "lost"]
    assert board.checks() == [("status: first", True), ("status: second", False)]
    b.state = "ok"
    html = board.html()
    assert "a &lt;b&gt; c" in html and html.count(">OK<") == 2
    assert logged == [("link state", "first", None, "ok"), ("link state", "second", None, "lost"),
                      ("link state", "second", "lost", "ok")]
    board.stop()
    assert a.stopped and b.stopped


def test_practice_mode_links_come_up(cfg, tmp_path):
    assert heartbeat.bus_links(cfg, None, tmp_path, practice=False, bus_url=None) == {}     # laptop is the master
    board = Board()
    for name, source in heartbeat.bus_links(cfg, None, tmp_path, practice=True).items():
        board.add(name, source)
    try:
        assert wait_for(lambda: all(ok for _, ok in board.checks()), seconds=8.0), board.table().to_dict("records")
        assert list(board.table().link) == ["rs485: pi heard by laptop", "rs485: laptop heard by pi"]
        assert all(row["simulated"] for row in board.refresh())
        assert (tmp_path / "heartbeat_rs485_listener.jsonl").exists() and (tmp_path / "heartbeat_rs485_master_view.jsonl").exists()
    finally:
        board.stop()


def test_command_line_polls_an_agent(tmp_path, capsys):
    server = Agent(tmp_path / "agent").serve("127.0.0.1", 0)
    try:
        heartbeat.main(["testpc", f"http://127.0.0.1:{server.server_address[1]}", "--seconds", "1.3"])
    finally:
        server.shutdown()
    assert "ok" in capsys.readouterr().out


def test_real_serial_ports_joined_by_a_pseudo_terminal_pair(tmp_path):
    """The serial code path itself (pyserial, port open and reopen), on two pseudo-terminals joined
    back to back. Runs where the operating system has them; not on Windows."""
    pytest.importorskip("serial")
    pty = pytest.importorskip("pty")
    import os
    import threading

    from rigkit.transport import SerialTransport

    (m1, s1), (m2, s2) = pty.openpty(), pty.openpty()
    stop = threading.Event()

    def pump(src, dst):
        while not stop.is_set():
            try:
                os.write(dst, os.read(src, 4096))
            except OSError:
                return

    for pair in ((m1, m2), (m2, m1)):
        threading.Thread(target=pump, args=pair, daemon=True).start()
    service = BusService(SerialTransport(os.ttyname(s1), 115200), address=1, sync_period_s=0.1, host="127.0.0.1", port=0)
    service.heartbeat_addresses, service.heartbeat_period_s = [16], 0.1
    listener = BusListener.open(os.ttyname(s2), 115200, 16, name="laptop", master_address=1).start()
    assert wait_for(lambda: listener.transport is not None)
    service.start()
    try:
        assert wait_for(lambda: listener.snapshot()["state"] == "ok" and listener.answered >= 3 and listener.marks >= 3)
        assert service.peer_report()["peers"]["16"]["answering"] is True and listener.frame_errors == 0
    finally:
        listener.stop()
        service.stop()
        stop.set()


def test_clock_check_compares_two_computers_through_this_one():
    now = time.time_ns
    pi = Poller("pi", lambda: {"utc_ns": now() + 2_000_000_000})          # this computer is 2 s behind the Pi
    pc = Poller("pc", lambda: {"utc_ns": now() + 2_020_000_000})          # the test PC is 20 ms ahead of the Pi
    pi.time_reference = True
    board = Board()
    board.add("rs485: laptop heard by pi", pi).add("LAN: test PC agent", pc)
    assert heartbeat.add_clock_checks(board, limit_ms=50) == ["time: bus master against this computer",
                                                              "time: test PC agent against bus master"]
    assert heartbeat.add_clock_checks(board) == []                         # adding twice changes nothing
    assert heartbeat.ClockCheck("x", Poller("never asked", dict)).snapshot()["state"] == "waiting"
    pi.poll_once(), pc.poll_once()
    rows = {r["link"]: r for r in board.refresh()}
    assert rows["time: bus master against this computer"]["state"] == "time off"
    assert abs(rows["time: bus master against this computer"]["offset_ms"] - 2000) < 5
    assert rows["time: test PC agent against bus master"]["state"] == "ok"
    assert abs(rows["time: test PC agent against bus master"]["offset_ms"] - 20) < 5
    pc.poll = lambda: {"utc_ns": now() + 2_300_000_000}                   # the test PC's clock has left its source
    pc.poll_once()
    row = {r["link"]: r for r in board.refresh()}["time: test PC agent against bus master"]
    assert row["state"] == "time off" and "limit 50 ms" in row["detail"]
    alone = Board().add("LAN: test PC agent", pc)                          # no bus master on the board: against this computer
    assert heartbeat.add_clock_checks(alone) == ["time: test PC agent against this computer"]
    board.stop()
