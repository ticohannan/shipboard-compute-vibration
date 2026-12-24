# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Offload with verification, and picking a run up again from its session folder."""
import json
import time

import pytest

from rigkit import offload, session
from rigkit.rig import Rig


@pytest.fixture
def recorded(cfg, lib, tmp_path):
    rig = Rig.simulated(cfg, lib)
    for node in rig.remote_nodes():
        rig.push_config(node)
    sess = session.new_session(cfg, tmp_path / "sessions")
    rig.time_sync(count=3, interval_s=0.01)
    rig.arm(sess.folder.name, start_in_s=0.0)
    time.sleep(0.4)
    return rig, sess


def test_offload_from_bus_verifies_copies_and_is_repeatable(recorded, tmp_path, monkeypatch):
    rig, sess = recorded
    rig.stop()
    table = offload.from_bus(rig, sess.folder, second_copy=tmp_path / "backup")
    assert set(table.node) == {"pi", "teensy_a", "teensy_b"} and table.copies_ok.all() and (table.copies == 2).all()
    assert table.sound.all() and table.complete.all() and table.fetched.all()
    manifest = json.loads((sess.folder / "offload.json").read_text())
    entry = next(f for f in manifest["files"] if f["node"] == "teensy_a")
    assert len(entry["sha256"]) == 64 and entry["run_file"]["blocks"] > 10 and entry["via"] == "bus"
    assert (tmp_path / "backup" / sess.folder.name / "cards" / "teensy_a" / entry["name"]).exists()
    again = offload.from_bus(rig, sess.folder, second_copy=tmp_path / "backup")
    assert not again.fetched.any() and len(again) == len(table)          # nothing fetched twice
    assert offload.verify(sess.folder).ok.all() and offload.missing(rig, sess.folder) == []
    # A copy that rots is found, and the logger's file is then not erased.
    copy = sess.folder / "cards" / "teensy_a" / entry["name"]
    blob = bytearray(copy.read_bytes())
    blob[len(blob) // 2] ^= 0xFF
    copy.write_bytes(blob)
    checked = offload.verify(sess.folder)
    assert list(checked[~checked.ok].state) == ["CONTENT DIFFERS"]
    # Before anything is erased a person certifies copies on two disks. Here both folders are on one
    # disk, which is refused; then the backup folder is made to count as a second disk.
    assert offload.certify(sess.folder, "Tester")["certified"] is False
    assert all(r["why_not"] for r in offload.erase_verified(rig, sess.folder, confirm="ERASE"))
    real = offload.disk_id
    monkeypatch.setattr(offload, "disk_id", lambda p: "second#2" if "backup" in str(p) or "usb" in str(p) else real(p))
    refused = offload.certify(sess.folder, "Tester")
    assert refused["certified"] is False and [r["name"] for r in refused["short"]] == [entry["name"]]      # the rotten copy
    assert any("not certified" in r["why_not"] for r in offload.erase_verified(rig, sess.folder))
    copy.write_bytes((tmp_path / "backup" / sess.folder.name / "cards" / "teensy_a" / entry["name"]).read_bytes())    # mend it
    with pytest.raises(ValueError):
        offload.certify(sess.folder, " ")
    done = offload.certify(sess.folder, "Tester", note="laptop and external drive")
    assert done["certified"] and done["who"] == "Tester" and len(done["disks"]) == 2 and done["files"] == 3
    assert json.loads((sess.folder / "offload.json").read_text())["certified"]["statement"].startswith("Tester confirms")
    third = offload.copy_to(sess.folder, tmp_path / "usb")
    assert third.fetched.all() and (third.copies == 3).all() and offload.copy_to(sess.folder, tmp_path / "usb").fetched.sum() == 0
    plan = offload.erase_verified(rig, sess.folder, min_copies=2)
    assert not any(r["deleted"] for r in plan) and all(r["would_delete"] for r in plan)
    copy.write_bytes(b"rotten" + copy.read_bytes()[6:])        # the laptop's copy of one file rots after certification
    plan = {r["node"]: r for r in offload.erase_verified(rig, sess.folder, min_copies=2)}
    assert plan["teensy_a"]["sound_copies"] == 2 and plan["teensy_a"]["disks"] == 1      # backup and usb count as one disk here
    assert "1 disk" in plan["teensy_a"]["why_not"] and not plan["teensy_a"]["would_delete"]
    assert plan["pi"]["would_delete"] and plan["teensy_b"]["would_delete"]
    done = offload.erase_verified(rig, sess.folder, min_copies=2, confirm="ERASE")
    assert [r["node"] for r in done if r["deleted"]] == ["pi", "teensy_b"]
    assert [f["name"] for f in rig.list_files("teensy_a") if f["name"].startswith("run_")] == [entry["name"]]
    assert not [f for f in rig.list_files("teensy_b") if f["name"].startswith("run_")]


def test_offload_from_card_and_damaged_or_cut_files(recorded, tmp_path):
    rig, sess = recorded
    node = next(n for n in rig.bus.transport.nodes if n.name == "teensy_a")
    node.power_loss()                       # leaves a cut-off part and resumes
    rig.time_sync(count=2, interval_s=0.01)
    time.sleep(0.3)
    rig.stop()
    card = tmp_path / "card"
    card.mkdir()
    for name, blob in node.files.items():
        (card / name).write_bytes(blob)
    damaged = bytearray((card / f"run_{sess.folder.name}_p001.rkr").read_bytes())
    damaged[len(damaged) // 2] ^= 0x55
    (card / f"run_{sess.folder.name}_p001.rkr").write_bytes(damaged)
    table = offload.from_card(card, sess.folder).set_index("name")
    cut, bad = table.loc[f"run_{sess.folder.name}_p000.rkr"], table.loc[f"run_{sess.folder.name}_p001.rkr"]
    assert cut.node == "teensy_a" and cut.copies_ok and cut.sound and not cut.complete and "cut short" in cut.problems
    assert bad.copies_ok and not bad.sound and "check sum" in bad.problems     # copied faithfully; damaged at the source
    assert {m["node"] for m in offload.missing(rig, sess.folder)} == {"pi", "teensy_b"}    # teensy_a's are in, as they were
    other = offload.from_card(card, sess.folder, node="teensy_b", pattern="run_")
    assert "file says node teensy_a" in " ".join(other.problems)
    (card / "notes.txt").write_text("not a run file")
    assert offload.check_run_file(card / "notes.txt")["sound"] is False


def test_reattach_finds_the_running_session(recorded, tmp_path):
    rig, sess = recorded
    found, running = session.reattach(tmp_path / "sessions", rig)
    assert found.folder == sess.folder and set(running) == {"pi", "teensy_a", "teensy_b"}
    entry = found.entries()[-1]
    assert entry["event"] == "reattached" and entry["config_matches"]["teensy_a"] is True
    with pytest.raises(FileNotFoundError):
        session.reattach(tmp_path / "elsewhere", rig)
    rig.stop()
    assert session.reattach(tmp_path / "sessions", rig) is None
