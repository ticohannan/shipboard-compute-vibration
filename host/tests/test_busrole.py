# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Bus roles without hardware: the service as master and as slave, a second master noticed from
both ends, the portal's page, interface and terminal view, and the ordered switch from the laptop."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from rigkit import busrole, clocks, heartbeat, portal
from rigkit.bridge import BusService
from rigkit.heartbeat import Board, BusListener
from rigkit.protocol import Frame, Msg
from rigkit.rig import Rig
from rigkit.simnode import SimNode
from rigkit.transport import Bus, BusError, Wire


def wait_for(condition, seconds=4.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def line(tmp_path):
    wire = Wire()
    service = BusService(wire.tap(), node=SimNode(1, "pi", {}), address=1, sync_period_s=0.05, host="127.0.0.1", port=0)
    service.status_log, service.role_file = tmp_path / "status.jsonl", tmp_path / "bus_role.json"
    service.conflict_window_s = 0.5
    service.start()
    logger = BusListener(wire.tap(), 2, node=SimNode(2, "teensy_a", {})).start()
    yield type("Line", (), dict(wire=wire, service=service, folder=tmp_path))
    logger.stop(), service.stop()


def test_service_as_slave_sends_nothing_and_answers_another_master(line):
    assert wait_for(lambda: line.service.stats["sync_sent"] >= 2)
    state = line.service.set_role("slave")
    assert state["role"] == "slave" and json.loads(line.service.role_file.read_text())["role"] == "slave"
    sent = line.service.stats["sync_sent"]
    laptop = Bus(line.wire.tap(), 16, timeout=1.0, retries=0)
    assert laptop.request_json(1, Msg.IDENT)["name"] == "pi"            # the Pi's node answers on the serial line
    assert laptop.request_json(2, Msg.IDENT)["name"] == "teensy_a"
    laptop.time_mark(1)
    assert wait_for(lambda: len(line.service.node._pairs) >= 1)          # and takes time marks like any station
    time.sleep(0.3)
    assert line.service.stats["sync_sent"] == sent and laptop.foreign == {}
    state = line.service.state()
    assert state["masters_heard"]["16"]["frames"] >= 3 and state["conflict"] is None
    assert line.service.exchange(Frame(2, 16, 1, Msg.PING, b"x").encode()) == b""     # nothing from the door goes out
    assert any("frames from the TCP door were not put on the line" in t for t in
               portal.advice({**line.service.state(), "clients": 1}))
    # A restarted service keeps the role.
    again = BusService(line.wire.tap(), address=1, host="127.0.0.1", port=0, sync_period_s=0)
    again.role_file = line.service.role_file
    again.start()
    assert again.role == "slave"
    again.stop()
    events = [json.loads(x).get("event") for x in (line.folder / "status.jsonl").read_text().splitlines()]
    assert "role slave" in events


def test_slave_with_no_master_says_so(line):
    line.service.set_role("slave")
    assert any(text.startswith("NO MASTER") for text in portal.advice(line.service.state()))


def test_second_master_is_noticed_from_both_ends_and_an_echo_is_not_one(line):
    assert wait_for(lambda: line.service.stats["sync_sent"] >= 2)
    assert line.service.state()["conflict"] is None
    tap = line.wire.tap()
    tap.write(line.service._sent[-1])                                    # the service's own frame coming back
    assert wait_for(lambda: line.service.line["echoes"] == 1) and line.service.state()["conflict"] is None
    laptop = Bus(tap, 16, timeout=0.3, retries=0)                        # a second master starts talking
    for _ in range(3):
        try:
            laptop.ping(2)
        except BusError:
            pass
    assert wait_for(lambda: line.service.state()["conflict"] is not None)
    state = line.service.state()
    assert "16" in state["foreign_requests"] and "address 16" in state["conflict"]
    assert portal.advice(state)[0].startswith("TWO MASTERS")
    assert wait_for(lambda: (laptop.sniff(), 1 in laptop.foreign)[1])   # the laptop hears the Pi's time marks
    events = [json.loads(x).get("event") for x in (line.folder / "status.jsonl").read_text().splitlines()]
    assert events.count("request from another master heard") == 1
    assert wait_for(lambda: line.service.state()["conflict"] is None, 3.0)   # it clears once the other one stops


def test_portal_page_interface_and_terminal(line, capsys, tmp_path):
    pin_file = tmp_path / "portal_pin"
    pin = portal.ensure_pin(pin_file)
    assert len(pin) == 6 and pin.isdigit() and portal.ensure_pin(pin_file) == pin        # made once, then kept
    gate = portal.Portal(line.service, "pi", token_file=pin_file)
    url = f"http://127.0.0.1:{gate.serve('127.0.0.1', 0).server_address[1]}"
    post = lambda **form: urllib.request.urlopen(urllib.request.Request(
        url + "/api/role", data=urllib.parse.urlencode(form).encode())).read().decode()
    try:
        page = urllib.request.urlopen(url + "/").read().decode()
        assert "RS485 MASTER" in page and "To switch to slave" in page and "Switch this station to SLAVE" in page
        assert "name='token' type='password'" in page and 'fetch("/live"' in page and "http-equiv" not in page
        live = urllib.request.urlopen(url + "/live").read().decode()
        assert "RS485 MASTER" in live and "<form" not in live              # the refreshed part leaves the PIN field alone
        client = portal.PortalClient(url, pin)
        state = client.state()
        assert state["role"] == "master" and state["name"] == "pi" and state["pin_needed"] is True
        assert pin not in json.dumps(state) and pin not in page             # reading never shows the PIN
        with pytest.raises(IOError, match="403.*wrong PIN"):
            portal.PortalClient(url, "000000" if pin != "000000" else "111111").set_role("slave")
        with pytest.raises(IOError, match="403.*needs the PIN"):
            portal.PortalClient(url).set_role("slave")
        with pytest.raises(IOError, match="400"):
            client.set_role("captain")
        state = client.set_role("slave")
        assert state["role"] == "slave" and state["role_by"] == "notebook at 127.0.0.1"
        # The page's own buttons: a form post, answered with a redirect back to the page.
        page = post(role="master", token=pin)
        assert "RS485 MASTER" in page and "set by page at 127.0.0.1" in page and line.service.role == "master"
        assert "Not switched: wrong PIN" in post(role="slave", token="nope") and line.service.role == "master"
        assert set(client.time_checks()) == {"pps", "gps", "chrony"}

        common = ["--url", url, "--token-file", str(pin_file)]
        assert portal.main(["status", *common]) == 0
        text = capsys.readouterr().out
        assert "ROLE: MASTER" in text and "set by page at 127.0.0.1" in text and "CONFLICT: none" in text
        assert "TO SWITCH TO SLAVE" in text and "1. On this computer" in text
        assert portal.main(["role", "slave", *common]) == 0                 # the terminal reads the PIN file itself
        assert "Role is now SLAVE." in capsys.readouterr().out and line.service.role_by == "terminal at 127.0.0.1"
        # Going back to master is refused from the terminal while another master is heard.
        laptop = Bus(line.wire.tap(), 16, timeout=0.5, retries=0)
        laptop.ping(1)
        assert portal.main(["role", "master", *common]) == 2
        assert "Not switched: another master is still heard" in capsys.readouterr().out and line.service.role == "slave"
        assert portal.main(["status", "--url", "http://127.0.0.1:9"]) == 1
        assert "No answer from the portal" in capsys.readouterr().out

        # The PIN from the terminal; a new one holds at once, the old one no longer.
        assert portal.main(["pin", *common]) == 0 and pin in capsys.readouterr().out
        assert portal.main(["pin", "new", *common]) == 0
        fresh = portal.read_pin(pin_file)
        assert fresh in capsys.readouterr().out
        if fresh != pin:
            with pytest.raises(IOError, match="403"):
                client.set_role("master")
        assert portal.PortalClient(url, fresh).state()["pin_needed"]
        assert portal.main(["pin", "--url", url]) == 1                      # no PIN file known
        capsys.readouterr()
    finally:
        gate.stop()


def test_wrong_pins_lock_role_changes_for_a_while(line, monkeypatch):
    gate = portal.Portal(line.service, "pi", token="2468")
    for _ in range(portal.MAX_WRONG):
        with pytest.raises(PermissionError, match="wrong PIN"):
            gate.check_pin("1111")
    with pytest.raises(PermissionError, match="locked"):
        gate.check_pin("2468")                                              # even the right one, while locked
    gate._locked_until = 0.0
    gate.check_pin("2468")
    for _ in range(portal.MAX_WRONG + 2):                                   # asking without a PIN is refused but not counted
        with pytest.raises(PermissionError, match="needs the PIN"):
            gate.check_pin(None)
    gate.check_pin("2468")
    assert portal.Portal(line.service, "pi").check_pin(None) is None        # no PIN set: nothing is asked
    assert portal.Portal(line.service, "pi").state()["pin_needed"] is False


def test_page_terminal_and_interface_at_the_same_time(line, capsys):
    """Several browsers, a terminal view and a notebook use the portal together; role changes from
    two of them at once leave one definite role, and every reader keeps getting answers."""
    import threading

    gate = portal.Portal(line.service, "pi", token="2468")
    url = f"http://127.0.0.1:{gate.serve('127.0.0.1', 0).server_address[1]}"
    errors, counts, stop = [], {"page": 0, "live": 0, "state": 0, "time": 0}, threading.Event()

    def reader(path, key):
        while not stop.is_set():
            try:
                body = urllib.request.urlopen(url + path, timeout=5).read()
                assert body
                counts[key] += 1
            except Exception as exc:
                errors.append(f"{path}: {exc}")

    def switcher(who, roles):
        client = portal.PortalClient(url, "2468", client=who)
        for role in roles:
            try:
                client.set_role(role)
            except Exception as exc:
                errors.append(f"{who}: {exc}")

    readers = [threading.Thread(target=reader, args=a) for a in
               [("/", "page"), ("/", "page"), ("/live", "live"), ("/live", "live"), ("/api/state", "state"), ("/api/time", "time")]]
    watch = threading.Thread(target=portal.main, args=(["watch", "--url", url, "--seconds", "1.5"],))
    switchers = [threading.Thread(target=switcher, args=a) for a in
                 [("notebook", ["slave", "master"] * 6), ("terminal", ["master", "slave"] * 6)]]
    try:
        for t in readers + [watch] + switchers:
            t.start()
        for t in switchers + [watch]:
            t.join(timeout=30)
        stop.set()
        for t in readers:
            t.join(timeout=10)
        assert errors == []
        assert min(counts.values()) >= 1 and counts["live"] >= 5
        state = portal.PortalClient(url).state()
        assert state["role"] in ("master", "slave") and state["role"] == line.service.role
        assert state["role_by"].split(" at ")[0] in ("notebook", "terminal")
        assert capsys.readouterr().out.count("ROLE: ") >= 2                  # the terminal view kept redrawing
    finally:
        stop.set()
        gate.stop()


@pytest.fixture
def practice(cfg, lib, tmp_path):
    rig = Rig.simulated(cfg, lib)
    logged = []
    board = Board(log=lambda event, **data: logged.append({"event": event, **data}))
    control = busrole.connect(cfg, rig, board, log=board.log, folder=tmp_path, practice=True)
    control.settle_s = 6.0          # quiet_s stays above the time-mark period, or a sending master is missed
    control.practice_service.conflict_window_s = 3.0   # above the 1 s between the laptop's time marks
    yield type("Practice", (), dict(rig=rig, board=board, control=control, logged=logged, folder=tmp_path))
    board.stop()


def state_of(board, name):
    return {r["link"]: r["state"] for r in board.refresh()}.get(name)


def test_switch_to_laptop_master_and_back_in_order(practice):
    control, board = practice.control, practice.board
    assert control.role == "slave" and wait_for(lambda: state_of(board, "bus roles") == "ok")
    steps = control.switch("master")
    assert [s["ok"] for s in steps] == [True] * 5, steps
    assert "told to be slave" in steps[1]["step"] and "line is quiet" in steps[2]["step"]
    assert control.practice_service.role == "slave" and control.role == "master"
    assert "rs485: pi heard by laptop" not in board.sources and state_of(board, "bus roles") == "ok"
    assert wait_for(lambda: control.marker.sent >= 1 and len(control.practice_service.node._pairs) >= 1)
    assert control.bus.request_json(2, Msg.IDENT)["name"] == "teensy_a"
    steps = control.switch("slave")
    assert [s["ok"] for s in steps] == [True] * 7, steps
    assert control.practice_service.role == "master" and control.marker is None
    assert wait_for(lambda: state_of(board, "rs485: laptop heard by pi") == "ok" and state_of(board, "bus roles") == "ok")
    assert control.bus.request_json(2, Msg.IDENT)["name"] == "teensy_a"          # now through the door
    steps = control.switch("slave")                       # pressing the button for the role already held is harmless
    assert len(steps) == 2 and steps[1]["ok"] and "told to be master" in steps[1]["step"]
    assert [e["step"][:2] for e in practice.logged if e["event"] == "bus role step"][:5] == ["1.", "2.", "3.", "4.", "5."]
    assert control.diagnose().ok.all()


def test_conflict_shows_on_the_board_and_in_the_diagnosis(practice):
    control, board = practice.control, practice.board
    control.switch("master")
    control.portal.set_role("master")                        # somebody presses the Pi's button without telling
    assert wait_for(lambda: state_of(board, "bus roles") == "conflict", 6.0)
    assert wait_for(lambda: "both laptop and pi are set to master" in control.snapshot()["detail"], 6.0)
    assert wait_for(lambda: "hears requests from address 1" in control.snapshot()["detail"], 6.0)
    assert wait_for(lambda: control.practice_service.state()["conflict"], 4.0)    # the Pi has heard the laptop too
    table = control.diagnose()
    assert not table[table.check == "exactly one master"].ok.item()
    assert not table[table.check == "laptop hears a second master"].ok.item()
    assert any(f.startswith("TWO MASTERS") for f in table.finding)
    steps = control.switch("master")                      # the button for the role wanted settles it
    assert steps[1]["ok"] and control.practice_service.role == "slave"
    assert wait_for(lambda: state_of(board, "bus roles") == "ok", 15.0)
    # Both slaves: nobody is timing the loggers.
    control.switch("slave")
    control.portal.set_role("slave")
    assert wait_for(lambda: state_of(board, "bus roles") == "no master", 6.0)


def test_switch_is_put_back_when_the_pi_cannot_be_told_or_the_line_is_not_quiet(practice):
    control = practice.control
    real = control.portal.set_role
    control.portal.set_role = lambda role: (_ for _ in ()).throw(OSError("unreachable"))
    steps = control.switch("master")
    assert not steps[1]["ok"] and "put back" in steps[-1]["step"] and "repeat with force" in steps[-1]["detail"]
    assert control.role == "slave" and control.practice_service.role == "master"
    # With force the laptop goes on to the quiet-line check, which finds the Pi still sending and stops.
    steps = control.switch("master", force=True)
    assert "skipped (force)" in steps[1]["detail"] and not steps[2]["ok"] and "address 1" in steps[2]["detail"]
    assert control.role == "slave"
    control.portal.set_role = real
    # The Pi asks for its PIN: the switch is put back with the reason, and goes through once the PIN is given.
    control.practice_portal.token = "2468"
    steps = control.switch("master")
    assert not steps[1]["ok"] and "wants its PIN" in steps[1]["detail"] and control.role == "slave"
    control.portal.token = "2468"
    assert all(s["ok"] for s in control.switch("master")) and control.role == "master"


def test_node_time_rows_follow_marks_and_notice_a_wrong_clock(practice, cfg, lib):
    board, rig = practice.board, practice.rig
    names = [n for n in board.sources if n.startswith("time: teensy")]
    assert names == ["time: teensy_a", "time: teensy_b"]
    link = board.sources["time: teensy_a"]
    assert wait_for(lambda: link.poll_once()["ok"], 4.0)
    snap = link.snapshot()
    assert snap["state"] == "ok" and abs(snap["clock_offset_ms"]) < 20 and "time mark" in snap["detail"]
    assert (practice.folder / "time_teensy_a.jsonl").exists()
    assert not any(isinstance(s, heartbeat.ClockCheck) and "teensy" in n for n, s in board.sources.items())
    # The same node judged from a computer whose clock is 2 s off: the row says so.
    off = heartbeat.node_time_link(rig.bus, "teensy_a", rig.addresses["teensy_a"], clock=lambda: clocks.time_ns() + 2_000_000_000)
    assert off.poll_once()["state"] == "time off" and "-2000" in off.snapshot()["detail"][:120].replace(",", "")
    # No marks any more: lost, with the reason.
    for closer in practice.control.closers:
        if getattr(closer, "__self__", None).__class__.__name__ == "TimeMarker":
            closer()
    stale = heartbeat.node_time_link(rig.bus, "teensy_a", rig.addresses["teensy_a"], max_mark_age_s=0.3, lost_after=1)
    time.sleep(0.5)
    assert stale.poll_once()["state"] == "lost" and "not being timed" in stale.snapshot()["detail"]


def test_pps_rows_count_edges_and_say_why_when_they_stop(practice, cfg, lib):
    board, rig = practice.board, practice.rig
    assert [n for n in board.sources if n.startswith("pps: ")] == ["pps: teensy_a", "pps: teensy_b"]     # the Pi has no PPS input
    link = board.sources["pps: teensy_a"]
    assert wait_for(lambda: link.poll_once()["state"] == "ok", 4.0), link.snapshot()
    time.sleep(1.2)
    link.poll_once()
    snap = link.snapshot()
    assert snap["state"] == "ok" and "edges, the last" in snap["detail"] and "against the PPS seconds" in snap["detail"]
    assert link.last["pps_edges"] >= 2 and link.last["edge_age_ms"] < 1100 and abs(link.last["mark_offset_us"]) < 20000
    assert abs(link.last["edges_per_s"] - 1.0) < 0.2 and (practice.folder / "pps_teensy_a.jsonl").exists()
    # Time marks that are far from the PPS seconds: the row says so (here the limit is put below this computer's own jitter).
    strict = heartbeat.node_pps_link(rig.bus, "teensy_a", rig.addresses["teensy_a"], limit_us=-1.0)
    assert strict.poll_once()["state"] == "marks off"
    # The pulse stops (GPS without a fix, wire off): lost, with the reason.
    node = next(n for n in rig.bus.transport.nodes if n.name == "teensy_a")
    node.collect_pps()
    node.faults["no_pps"] = True
    gone = heartbeat.node_pps_link(rig.bus, "teensy_a", rig.addresses["teensy_a"], max_edge_age_s=0.3, lost_after=1)
    time.sleep(1.4)
    assert gone.poll_once()["state"] == "lost" and "no PPS edge for" in gone.snapshot()["detail"]
    # A node without a PPS input in its configuration.
    none = heartbeat.node_pps_link(rig.bus, "pi", rig.addresses["pi"], lost_after=1)
    assert none.poll_once()["state"] == "lost" and "no PPS input" in none.snapshot()["detail"]

