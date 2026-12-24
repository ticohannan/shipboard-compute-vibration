# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Things going wrong: a logger losing power, alarms, practice faults, and a display started again during a run."""
import json
import time

import numpy as np
import pytest

from rigkit import alarms, faults, live
from rigkit.conditions import ConditionLog
from rigkit.dashboard import start_live
from rigkit.dataset import Dataset
from rigkit.rig import Rig
from rigkit.runfile import read_run

from test_live import get, kinds, post


@pytest.fixture
def rig(cfg, lib):
    return Rig.simulated(cfg, lib)


def node(rig, name):
    return next(n for n in rig.bus.transport.nodes if n.name == name)


# ---- power loss ---------------------------------------------------------------------------------------
def test_simulated_logger_resumes_its_run_after_power_loss(rig, tmp_path):
    store = live.LiveStore()
    col = live.Collector(rig, store)
    rig.time_sync(count=3, interval_s=0.01)
    rig.arm("r9", start_in_s=0.0)
    time.sleep(0.5)
    col.poll_once(now=0.0)
    assert node(rig, "teensy_a").power_loss(off_s=0.3) is True
    col.poll_once(now=10.0)
    status = store.latest("status", "teensy_a")
    assert status["state"] == "running" and status["resumes"] == 1 and status["part"] == 1 and status["time_pairs"] == 0
    marks = [m for m in kinds(store, "mark") if m.get("source") == "resume"]
    assert len(marks) == 1 and marks[0]["level"] == "error" and "went on recording" in marks[0]["text"]
    col.poll_once(now=20.0)
    assert len([m for m in kinds(store, "mark") if m.get("source") == "resume"]) == 1      # said once
    rig.time_sync(count=3, interval_s=0.01)
    time.sleep(0.5)
    rig.stop()
    files = sorted(f["name"] for f in rig.list_files("teensy_a") if f["name"].startswith("run_"))
    assert files == ["run_r9_p000.rkr", "run_r9_p001.rkr"] and "run.state" not in {f["name"] for f in rig.list_files("teensy_a")}
    for name in files:
        (tmp_path / name).write_bytes(rig.read_file("teensy_a", name))
    cut, resumed = read_run(tmp_path / files[0]), read_run(tmp_path / files[1])
    assert cut.end is None and resumed.end is not None and resumed.header["resumed"] == 1
    ds = Dataset(tmp_path, cfg=rig.cfg)
    whole = ds.read("acc_0")
    assert ds.resumed == {"teensy_a": 1} and np.all(np.diff(whole.t) > 0) and 0.25 < np.diff(whole.t).max() < 2.0


def test_resume_can_be_switched_off_and_gives_up_on_a_bad_marker(rig):
    a = node(rig, "teensy_a")
    rig.arm("r1", start_in_s=0.0, resume=False)
    assert a.power_loss() is False and a.state == "idle"
    a.files["run.state"] = b"{not json"
    assert a.resume_run() is False and "run.state" not in a.files
    a.files["run.state"] = json.dumps({"run_id": "r2", "resumes": a.MAX_RESUMES}).encode()
    assert a.resume_run() is False                        # a node that keeps restarting stops trying


# ---- alarms -------------------------------------------------------------------------------------------
def test_alarm_rules_hold_and_clear_times():
    now = [0.0]
    devices = {"acc": {"kind": "accelerometer", "node": "a", "full_scale": 4.0}, "t1": {"kind": "temperature", "node": "p"}}
    al = alarms.Alarms(devices=devices, clock=lambda: now[0])
    stat = lambda key, lo, hi: {"kind": "stats", "key": key, "min": lo, "max": hi}        # noqa: E731
    assert al.feed(stat("acc", [-0.1, -0.1, 0.9], [0.1, 0.1, 1.1])) == []
    raised = al.feed(stat("acc", [-0.1, -4.0, 0.9], [0.1, 0.1, 1.1]))
    assert [c["rule"] for c in raised] == ["range"] and raised[0]["active"] and "acc" in raised[0]["text"]
    assert al.feed(stat("acc", [-0.1, -4.0, 0.9], [0.1, 0.1, 1.1])) == []                  # raised once
    now[0] = 2.0
    assert al.feed(stat("acc", [-0.1, -0.1, 0.9], [0.1, 0.1, 1.1])) == []                  # gone, but not for 5 s yet
    now[0] = 8.0
    cleared = al.feed(stat("acc", [-0.1, -0.1, 0.9], [0.1, 0.1, 1.1]))
    assert [(c["rule"], c["active"]) for c in cleared] == [("range", False)] and cleared[0]["lasted_s"] == 8.0
    # flat: only after it has lasted 5 s
    assert al.feed(stat("acc", [0.5, 0.5, 0.5], [0.5, 0.5, 0.5])) == []
    now[0] = 14.0
    assert [c["rule"] for c in al.feed(stat("acc", [0.5, 0.5, 0.5], [0.5, 0.5, 0.5]))] == ["flat"]
    # temperature above the limit for 10 s; storage only while running; nested test PC fields
    al.feed(stat("t1", [71.0], [71.5]))
    now[0] = 25.0
    assert [c["rule"] for c in al.feed(stat("t1", [71.0], [71.5]))] == ["temperature"]
    assert al.feed({"kind": "status", "key": "a", "state": "idle", "remaining_s": 60}) == []
    assert [c["rule"] for c in al.feed({"kind": "status", "key": "a", "state": "running", "remaining_s": 60})] == ["storage"]
    al.feed({"kind": "testpc", "key": "", "gpu": {"temperature.gpu": 95}})
    now[0] = 36.0
    assert [c["rule"] for c in al.feed({"kind": "testpc", "key": "", "gpu": {"temperature.gpu": 95}})] == ["gpu_temperature"]
    assert [a["level"] for a in al.table()][0] == "error" and len(al.table()) == 4
    al.set_rules([r for r in alarms.DEFAULT_RULES if r["id"] != "storage"])               # a rule removed takes its alarm
    assert len(al.table()) == 3
    for bad in ([{"id": "x", "on": "stats", "test": "above"}], [{"id": "x", "on": "nothing", "test": "flat"}],
                [{"id": "x", "on": "status", "test": "full_scale"}], [{"on": "stats", "test": "flat"}]):
        with pytest.raises(ValueError):
            alarms.check_rules(bad)


def test_collector_raises_alarms_from_practice_faults_and_reports_what_was_caught(rig, tmp_path):
    store = live.LiveStore(log_path=tmp_path / "live.jsonl")
    pc = live.SimulatedTestPC()
    col = live.Collector(rig, store, testpc=pc, folder=tmp_path)
    col.set_alarm("flat", hold_s=0)
    col.set_alarm("silent", hold_s=0)
    inj = faults.Injector(rig, testpc=pc, folder=tmp_path)
    col.poll_once(now=0.0)
    assert kinds(store, "alarm") == []
    inj.sensor("acc_1", "stuck")
    inj.sensor("acc_2", "clipping")
    inj.node("teensy_b", "silent")
    col.poll_once(now=10.0)
    up = {e["key"]: e for e in kinds(store, "alarm") if e["active"]}
    assert {"flat:acc_1", "range:acc_2", "silent:teensy_b"} <= set(up) and up["range:acc_2"]["level"] == "error"
    assert any(m["text"].startswith("ALARM acc_1") for m in kinds(store, "mark"))
    assert {r["target"] for r in inj.active()} == {"acc_1", "acc_2", "teensy_b"}
    caught = {r["target"]: r for r in inj.caught(kinds(store, "mark"))}
    assert all(caught[t]["noticed_after_s"] is not None for t in ("acc_1", "acc_2", "teensy_b"))
    inj.clear()
    col.set_alarm("flat", clear_s=0)
    col.set_alarm("range", clear_s=0)
    col._down.clear()
    col.poll_once(now=20.0)
    col.poll_once(now=30.0)
    assert col.alarms.table() == []
    assert any("over after" in m["text"] for m in kinds(store, "mark"))
    col.set(alarms=False)                                    # switched off: nothing is raised
    inj.sensor("acc_1", "dead")
    col.poll_once(now=40.0)
    assert col.alarms.table() == []
    assert len((tmp_path / "faults.jsonl").read_text().splitlines()) == 5
    with pytest.raises(ValueError):
        col.set_alarm("no such rule", value=1)
    with pytest.raises(ValueError):
        inj.sensor("acc_1", "melted")


def test_test_pc_faults_card_full_and_scenario(rig, tmp_path):
    store = live.LiveStore()
    pc = live.SimulatedTestPC()
    col = live.Collector(rig, store, testpc=pc)
    inj = faults.Injector(rig, testpc=pc)
    col._testpc()
    inj.testpc_fault("wrong_results")
    col._testpc()
    inj.testpc_fault("gpu_link")
    col._testpc()
    inj.testpc_fault("hang")
    col._testpc()
    texts = [m["text"] for m in kinds(store, "mark")]
    assert any("load job" in t and "mismatch" in t for t in texts) and any("GPU link" in t for t in texts)
    assert any("does not answer" in t for t in texts)
    rig.arm("r1", start_in_s=0.0)
    inj.node("teensy_a", "card_full")
    col.poll_once(now=0.0)
    assert store.latest("status", "teensy_a")["state"] == "fault" and ("fault", "teensy_a") in col.alarms.active
    inj.clear()
    inj.play("quick", speed=20.0)
    deadline = time.time() + 5
    while inj.running() and time.time() < deadline:
        time.sleep(0.05)
    assert [e["what"] for e in inj.log[-3:]] == ["sensor", "node", "clear"] and inj.active() == []

    class Real:
        is_simulated = False
    with pytest.raises(ValueError):
        faults.Injector(Real())


# ---- the display started again during a run, operator buttons -------------------------------------------
def test_display_started_again_carries_on_and_buttons_reach_the_conditions_log(rig, tmp_path):
    cond = ConditionLog(tmp_path / "conditions.jsonl")
    first = start_live(rig, tmp_path, port=0, conditions=cond, status_period_s=0.25, stats_period_s=0.25)
    try:
        rig.time_sync(count=2, interval_s=0.01)
        rig.arm("r5", start_in_s=0.0)
        data = json.loads(get(first.url + "data?since=0"))
        assert [b["text"] for b in data["meta"]["buttons"]][:2] == ["Engine start", "Engine stop"]
        assert post(first.url + "mark", {"button": 2})[1]["mark"]["text"] == "Generator on"
        assert post(first.url + "mark", {"text": "typed note"})[0] == 200
        assert post(first.url + "mark", {"button": 99})[0] == 400
        time.sleep(0.8)
    finally:
        first.stop()                      # the notebook is gone; the loggers record on
    assert set(rig.running()) == {"pi", "teensy_a", "teensy_b"} and rig.running()["teensy_a"]["run_id"] == "r5"
    ops = cond.operations()
    assert list(ops["text"]) == ["Generator on", "typed note"] and list(ops["ends_steady"]) == [True, False]
    again = start_live(rig, tmp_path, port=0, status_period_s=0.25)
    try:
        events = json.loads(get(again.url + "data?since=0"))["events"]
        marks = [e["text"] for e in events if e["kind"] == "mark"]
        assert "Generator on" in marks and any("display started again" in m for m in marks)
        assert any(e["kind"] == "status" and e["key"] == "teensy_a" for e in events)
        time.sleep(0.6)
    finally:
        again.stop()
    rig.stop()
    log = live.read_log(tmp_path / "live.jsonl")
    assert sum(e["kind"] == "mark" and e["text"] == "Generator on" for e in log) == 1      # shown again, not logged twice
    assert [e["id"] for e in log] != [] and log[-1]["t"] >= log[0]["t"]


def test_stop_reaches_every_logger_even_when_one_is_silent(rig):
    from rigkit.transport import BusError

    rig.arm("r3", start_in_s=0.0)
    node(rig, "teensy_a").faults["silent"] = True              # the first one asked does not answer
    with pytest.raises(BusError, match="no confirmation from: teensy_a"):
        rig.stop()
    assert node(rig, "teensy_b").state == "idle" and node(rig, "pi").state == "idle"
    assert node(rig, "teensy_a").state == "running"
    node(rig, "teensy_a").faults.clear()
    rig.stop()
    assert rig.running() == {}
