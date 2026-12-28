# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The test PC agent, the burst load and the Windows diagnostics parsers, on this computer."""
import json
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
import pytest

from rigkit import burst, burstjob, windiag
from rigkit.testpc import Agent, TestPC


@pytest.fixture
def pc(tmp_path):
    agent = Agent(tmp_path / "agent", token="s3cret")
    server = agent.serve("127.0.0.1", 0)
    client = TestPC(f"http://127.0.0.1:{server.server_address[1]}", "s3cret")
    client.agent, client.folder = agent, tmp_path
    yield client
    for ext in list(agent.externals.values()):
        ext.stop()
    server.shutdown()


def test_kernels_are_repeatable_and_checks_catch_errors(monkeypatch):
    a = burstjob.run({"kernel": "cpu_int_matmul", "n": 96, "rounds": 3})
    assert a["digest"] == burstjob.run({"kernel": "cpu_int_matmul", "n": 96, "rounds": 3})["digest"]
    assert a["digest"] != burstjob.run({"kernel": "cpu_int_matmul", "n": 96, "rounds": 3, "seed": 2})["digest"]
    assert burstjob.run({"kernel": "ram_pattern", "size_mb": 4, "hold_s": 0})["metrics"]["mismatched_words"] == 0
    # The row-sum identity notices one wrong element in a 200 x 200 product.
    rng = np.random.default_rng(0)
    m, n = rng.standard_normal((200, 200)), rng.standard_normal((200, 200))
    c = m @ n
    assert burstjob.row_sum_residual(np, m, n, c) < 1e-12
    c[17, 23] += 1e-3
    assert burstjob.row_sum_residual(np, m, n, c) > 1e-8
    # The GPU kernels are the same code with another array library: here numpy stands in for it.
    monkeypatch.setattr(burstjob, "_modules", lambda device: (np, np))
    assert burstjob.run({"kernel": "gpu_int_matmul", "n": 96, "rounds": 3})["digest"] == a["digest"]
    assert burstjob.run({"kernel": "gpu_float_matmul", "n": 128})["ok"]
    assert burstjob.run({"kernel": "gpu_vram_pattern", "size_mb": 2, "hold_s": 0})["ok"]


def test_exit_codes_are_named():
    assert burst.describe_exit(0xC0000005) == "0xC0000005 ACCESS_VIOLATION"
    assert burst.describe_exit(13) == "exit 13"
    assert burst.describe_exit(-9) == ("signal SIGKILL" if hasattr(signal, "SIGKILL") else "signal 9")   # Windows has no SIGKILL


def test_agent_refuses_a_wrong_token(pc):
    with pytest.raises(IOError, match="403"):
        TestPC(pc.url, "nope").call("status")
    assert pc.call("status")["burst_running"] is False


def test_burst_records_every_kind_of_ending(pc):
    pc.call("session", run_id="run 1/a")
    spec = {"limits": {"cpu": 3, "ram": 1, "gpu": 1}, "timeout_s": 1.5, "seed": 3,
            "mix": [{"kernel": "cpu_int_matmul", "weight": 6, "n": 64, "rounds": 2},
                    {"kernel": "cpu_float_matmul", "weight": 3, "n": 64},
                    {"kernel": "ram_pattern", "weight": 1, "size_mb": 2, "hold_s": 0.05},
                    {"kernel": "gpu_int_matmul", "weight": 1, "n": 64},            # no GPU library here: left out
                    {"kernel": "fault", "weight": 4, "mode": "crash"},
                    {"kernel": "fault", "weight": 4, "mode": "garbage"},
                    {"kernel": "fault", "weight": 1, "mode": "hang"}]}
    reference = pc.call("burst_reference", spec=spec)["reference"]
    assert [r["outcome"] for r in reference] == ["ok", "ok", "ok", "crash", "crash", "bad_output", "timeout"]
    assert "cupy" in reference[3]["stderr_tail"]
    pc.call("burst_start")
    time.sleep(2.5)
    pc.agent.burst.golden[0] = "0" * 64        # from here on the integer product's answer counts as wrong
    time.sleep(2.5)
    counts = pc.call("burst_stop")["counts"]
    assert {"ok", "wrong_result", "crash", "bad_output", "timeout"} <= set(counts) and counts["ok"] > 10

    header, jobs = burst.read_results(pc.download("burst.jsonl", pc.folder / "dl"))
    assert header["spec"]["limits"]["cpu"] == 3 and set(jobs.kernel) == {"cpu_int_matmul", "cpu_float_matmul", "ram_pattern", "fault"}
    crash = jobs[jobs.outcome == "crash"].iloc[0]
    assert crash.exit == "exit 13" and crash.returncode == 13
    assert (jobs[jobs.outcome == "timeout"].wall_s >= 1.5).all()
    wrong = jobs[jobs.outcome == "wrong_result"].iloc[0]
    assert wrong.kernel == "cpu_int_matmul" and wrong.detail["expected"] == "0" * 64
    assert (jobs.end_utc_ns > jobs.start_utc_ns).all()
    windows = burst.summarize(jobs, window_s=1.0)
    assert {"jobs_per_s", "slowdown", "crash", "wrong_result"} <= set(windows.columns)
    assert windows[windows.kernel == "cpu_int_matmul"].wrong_result.sum() == len(jobs[jobs.outcome == "wrong_result"])
    assert 0.3 < windows.slowdown.dropna().median() < 3


def test_external_workload_is_launched_once_then_found_running(pc):
    pc.call("session", run_id="ext")
    spec = {"command": [sys.executable, "-c", "import time; print('model server up', flush=True); time.sleep(60)"],
            "watch_s": 0.1}
    first = pc.call("external_ensure", name="model", **spec)
    assert first["running"] and first["launched"]
    second = pc.call("external_ensure", name="model", **spec)
    assert second["running"] and not second["launched"] and second["pid"] == first["pid"]
    assert pc.call("status")["externals"] == {"model": True}
    time.sleep(0.8)                                              # let it write its first line
    pc.agent.externals["model"].proc.kill()                      # the workload dies during the run
    time.sleep(0.6)
    assert pc.call("status")["externals"] == {"model": False}
    pc.call("external_stop", name="model")
    log = [json.loads(line) for line in (pc.folder / "agent" / "ext" / "external_model.jsonl").read_text().splitlines()]
    events = [e["event"] for e in log]
    assert events[:3] == ["launched", "ensure", "ensure"] and "down" in events and events[-1] == "stopped"
    assert b"model server up" in (pc.folder / "agent" / "ext" / "external_model.log").read_bytes()
    assert pc.call("external_ensure", name="absent", process_name="no-such-program-xyz") == {
        "running": False, "launched": False, "error": "not running, and no command was given"}


def test_external_workload_already_running_is_probed(pc):
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200); self.end_headers(); self.wfile.write(b'{"text":"same answer"}')

    server = HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    pc.call("session", run_id="probe")
    got = pc.call("external_ensure", name="llm", health_url=url, watch_s=0.1,
                  probe={"url": url + "/generate", "json": {"prompt": "2+2", "seed": 1}, "every_s": 0.2})
    assert got == {"running": True, "launched": False, "pid": None, "exit_code": None}
    time.sleep(0.8)
    pc.call("external_stop", name="llm")
    server.shutdown()
    probes = [json.loads(line) for line in (pc.folder / "agent" / "probe" / "external_llm.jsonl").read_text().splitlines()]
    probes = [p for p in probes if p["event"] == "probe"]
    assert len(probes) >= 2 and all(p["ok"] for p in probes) and len({p["sha256"] for p in probes}) == 1


def test_diagnostics_degrade_cleanly_off_windows_and_files_are_served(pc):
    pc.call("session", run_id="diag")
    if not windiag.IS_WINDOWS:
        assert pc.call("diag_start") == {"skipped": "not Windows"}
    assert pc.call("diag_events")["skipped"] == (None if windiag.IS_WINDOWS else "not Windows")
    names = [f["name"] for f in pc.call("files")["files"]]
    assert "events.json" in names
    with pytest.raises(IOError, match="404"):
        pc.download("../../etc/passwd", pc.folder / "dl")


def test_windows_event_parsing_and_classes():
    since = datetime(2026, 12, 22, 6, 0, tzinfo=timezone.utc)
    command = windiag.events_command("System", since)
    assert "LogName='System'" in command and "2026-12-22T06:00:00Z" in command and "Level=1,2,3" in command
    assert "Id=1000,1001,1002" in windiag.events_command("Application", since, ids=[1000, 1001, 1002])
    recorded = json.dumps([
        {"utc": "2026-12-22T06:10:02.0000000Z", "Id": 17, "Level": 3, "LevelDisplayName": "Warning",
         "ProviderName": "Microsoft-Windows-WHEA-Logger",
         "message": "A corrected hardware error has occurred. Component: PCI Express Root Port"},
        {"utc": "2026-12-22T06:10:01.0000000Z", "Id": 153, "Level": 2, "LevelDisplayName": "Error",
         "ProviderName": "nvlddmkm", "message": ""},
        {"utc": "2026-12-22T06:12:00.0000000Z", "Id": 41, "Level": 1, "LevelDisplayName": "Critical",
         "ProviderName": "Microsoft-Windows-Kernel-Power", "message": "The system has rebooted without cleanly shutting down first."},
        {"utc": "2026-12-22T06:11:00.0000000Z", "Id": 1000, "Level": 2, "LevelDisplayName": "Error",
         "ProviderName": "Application Error", "message": "Faulting application name: python.exe"}])
    events = windiag.parse_events(recorded)
    assert [e["provider"] for e in events][:2] == ["nvlddmkm", "Microsoft-Windows-WHEA-Logger"]   # sorted by time
    assert [windiag.classify_event(e) for e in events] == ["gpu_driver_error", "hardware_corrected_pcie",
                                                           "program_crash", "unexpected_restart"]
    assert windiag.parse_events("") == [] and len(windiag.parse_events(json.dumps(json.loads(recorded)[0]))) == 1


def test_gpu_log_parsing_and_link_changes():
    help_text = 'List of valid properties to query for the switch "--query-gpu":\n"timestamp"\n"temperature.gpu"\n' \
                '"pcie.link.gen.current" or "pcie.link.gen.gpucurrent"\n"pcie.link.width.current"\n"power.draw"\n'
    fields = windiag.supported_gpu_fields(help_text)
    assert fields == ["timestamp", "temperature.gpu", "power.draw", "pcie.link.gen.current", "pcie.link.width.current"]
    assert windiag.gpu_log_command(fields, "gpu.csv")[1].startswith("--query-gpu=timestamp,temperature.gpu")
    log = ("timestamp, temperature.gpu, power.draw [W], pcie.link.gen.current, pcie.link.width.current\n"
           "2026/12/22 06:10:00.000, 61, 240.5, 4, 16\n2026/12/22 06:10:01.000, 62, [N/A], 4, 16\n"
           "2026/12/22 06:10:02.000, 62, 238.0, 1, 8\n")
    frame = windiag.parse_gpu_log(log)
    assert list(frame.columns)[2] == "power.draw" and np.isnan(frame["power.draw"][1]) and frame["temperature.gpu"][2] == 62
    changes = windiag.gpu_link_changes(frame)
    assert [(c["what"], c["from"], c["to"]) for c in changes] == [("pcie.link.gen.current", 4, 1), ("pcie.link.width.current", 16, 8)]
    assert windiag.perf_log_command("p.csv")[-7:] == ["-si", "1", "-f", "CSV", "-o", "p.csv", "-y"]
    assert windiag.enable_crash_dumps_commands("python.exe", r"C:\dumps")[0][2].endswith(r"LocalDumps\python.exe")


def test_windows_time_status_is_judged():
    good = ("Leap Indicator: 0(no warning)\nStratum: 2 (secondary reference - syncd by (S)NTP)\n"
            "Last Successful Sync Time: 12/22/2026 6:10:02 AM\nSource: 192.168.50.10,0x9\nPoll Interval: 6 (64s)\n"
            "Phase Offset: 0.0003125s\n")
    status = windiag.parse_w32tm_status(good)
    assert status == {"source": "192.168.50.10,0x9", "stratum": 2, "phase_offset_s": 0.0003125,
                      "last_sync": "12/22/2026 6:10:02 AM"}
    assert windiag.time_source_problem(status, "192.168.50.10") is None
    assert "offset" in windiag.time_source_problem({**status, "phase_offset_s": 1.5}, "192.168.50.10")
    cmos = windiag.parse_w32tm_status("Stratum: 1 (primary reference - syncd by radio clock)\nSource: Local CMOS Clock\n")
    assert "not following the server" in windiag.time_source_problem(cmos, "192.168.50.10")
    assert "expected 192.168.50.10" in windiag.time_source_problem({"source": "time.windows.com,0x9"}, "192.168.50.10")
