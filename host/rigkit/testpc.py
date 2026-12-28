# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Agent for the computer under test, and the client the notebook uses to drive it.

The agent is a small HTTP service on the test LAN. It can

* run the burst load (rigkit.burst): short checked compute jobs that saturate CPU, memory, GPU;
* launch an external workload, or confirm that one is already running, watch it, and
  optionally send it a fixed request at intervals to time the answer and hash it;
* collect the hardware diagnostics Windows exposes (rigkit.windiag);
* hand the result files to the laptop;
* answer a cheap ``heartbeat`` call, and write its own heartbeat line to a file every few seconds,
  so that after a crash the last line shows until when the computer was alive.

Every call is ``POST /<name>`` with a JSON object of arguments and returns JSON. Files come from
``GET /file?name=...``. When a token is set, each request must carry it in ``X-Rig-Token``.
The agent starts programs named by its caller: run it only on the closed test LAN.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import clocks, windiag
from .burst import BurstRunner

CALLS = {"heartbeat", "status", "live", "time_status", "session", "burst_reference", "burst_start", "burst_stop", "external_ensure", "external_stop",
         "diag_snapshot", "diag_start", "diag_stop", "diag_events", "files"}


def process_names() -> set[str]:
    """Names of running programs (image names on Windows, command names elsewhere), lower case."""
    try:
        if platform.system() == "Windows":
            out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=20).stdout
            return {line.split('","')[0].strip('"').lower() for line in out.splitlines() if line}
        out = subprocess.run(["ps", "-eo", "comm="], capture_output=True, text=True, timeout=20).stdout
        return {line.strip().lower() for line in out.splitlines() if line.strip()}
    except (OSError, subprocess.TimeoutExpired):
        return set()


def system_uptime_s() -> float | None:
    """Seconds since the operating system started, or None when it cannot be read.
    A small value after a gap in the heartbeat means the computer restarted."""
    try:
        if platform.system() == "Windows":
            import ctypes

            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_uint64
            return ctypes.windll.kernel32.GetTickCount64() / 1000.0
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, AttributeError, ValueError, IndexError):
        return None


def http_probe(url: str, body=None, timeout: float = 5.0) -> dict:
    """One request; returns status, seconds and the SHA-256 of the answer (for spotting changed output)."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"} if data else {})
    t0 = clocks.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
            return {"ok": 200 <= response.status < 300, "status": response.status, "seconds": clocks.monotonic() - t0,
                    "sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"ok": False, "status": None, "seconds": clocks.monotonic() - t0, "error": str(exc)}


class External:
    """One external workload: found running or launched, then watched."""

    def __init__(self, folder: Path, name: str, command=None, cwd=None, env=None, process_name=None,
                 health_url=None, start_timeout_s: float = 60.0, restart: bool = False, watch_s: float = 5.0,
                 probe: dict | None = None, clock=clocks.time_ns):
        self.folder, self.name, self.command, self.cwd, self.env = folder, name, command, cwd, env or {}
        self.process_name, self.health_url = process_name, health_url
        self.start_timeout_s, self.restart, self.watch_s, self.probe, self.clock = start_timeout_s, restart, watch_s, probe, clock
        self.proc: subprocess.Popen | None = None
        self.launches = 0
        self.last_running: bool | None = None   # as last seen by ensure() or the watcher
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.log_path = folder / f"external_{name}.jsonl"

    def is_running(self) -> bool:
        if self.health_url:
            return http_probe(self.health_url, timeout=2.0)["ok"]
        if self.process_name:
            return self.process_name.lower() in process_names()
        return self.proc is not None and self.proc.poll() is None

    def _note(self, **entry) -> None:
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"utc_ns": self.clock(), **entry}) + "\n")

    def _launch(self) -> None:
        out = open(self.folder / f"external_{self.name}.log", "ab")
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if platform.system() == "Windows" else 0
        self.proc = subprocess.Popen(self.command, cwd=self.cwd, env={**os.environ, **self.env}, stdout=out,
                                     stderr=subprocess.STDOUT, shell=isinstance(self.command, str), creationflags=flags)
        self.launches += 1
        self._note(event="launched", pid=self.proc.pid)

    def ensure(self) -> dict:
        already = self.is_running()
        if not already:
            if not self.command:
                self._note(event="not running", detail="no command given to start it")
                return {"running": False, "launched": False, "error": "not running, and no command was given"}
            self._launch()
            deadline = time.monotonic() + self.start_timeout_s
            while not self.is_running() and time.monotonic() < deadline and self.proc.poll() is None:
                time.sleep(0.2)
        running = self.last_running = self.is_running()
        self._note(event="ensure", running=running, already_running=already)
        if self._thread is None:
            self._thread = threading.Thread(target=self._watch, daemon=True)
            self._thread.start()
        return {"running": running, "launched": not already, "pid": self.proc.pid if self.proc else None,
                "exit_code": self.proc.poll() if self.proc else None}

    def _watch(self) -> None:
        was_running, next_probe = True, 0.0
        while not self._stop.wait(self.watch_s):
            running = self.last_running = self.is_running()
            if running != was_running:
                self._note(event="up" if running else "down",
                           exit_code=self.proc.poll() if self.proc else None)
                if not running and self.restart and self.command:
                    self._launch()
            was_running = running
            if self.probe and running and time.monotonic() >= next_probe:
                self._note(event="probe", **http_probe(self.probe["url"], self.probe.get("json"),
                                                       self.probe.get("timeout_s", 30.0)))
                next_probe = time.monotonic() + self.probe.get("every_s", 30.0)

    def stop(self, terminate: bool = True) -> dict:
        self._stop.set()
        code = None
        if terminate and self.proc and self.proc.poll() is None:   # only what this agent started
            self.proc.terminate()
            try:
                code = self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                code = self.proc.wait(timeout=10)
        self._note(event="stopped", terminated=bool(terminate and self.proc), exit_code=code)
        return {"stopped": True, "launches": self.launches}


class Agent:
    def __init__(self, root, token: str | None = None, clock=clocks.time_ns):
        self.root, self.token, self.clock = Path(root), token, clock
        self.root.mkdir(parents=True, exist_ok=True)
        self.folder = self.root / "unnamed"
        self.run_id = None
        self.t0_utc = datetime.now(timezone.utc)
        self.burst: BurstRunner | None = None
        self.externals: dict[str, External] = {}
        self.loggers: list[subprocess.Popen] = []
        self.started_utc_ns = clock()            # changes when the agent restarts
        self._beats = 0
        self._last_request = None                # monotonic time of the latest request from the laptop
        self._beat_stop = threading.Event()
        self._beat_thread: threading.Thread | None = None

    # ---- calls ---------------------------------------------------------------------------------
    def heartbeat(self) -> dict:
        """Cheap sign of life with the state of the loads. Starts no program and asks no workload:
        the state of an external workload is the one its watcher saw last."""
        self._beats += 1
        uptime = system_uptime_s()
        return {"utc_ns": self.clock(), "beat": self._beats, "started_utc_ns": self.started_utc_ns,
                "system_uptime_s": None if uptime is None else round(uptime, 1), "run_id": self.run_id,
                "burst_running": bool(self.burst and self.burst.running),
                "burst_counts": dict(self.burst.counts) if self.burst else {},
                "externals": {n: e.last_running for n, e in self.externals.items()},
                "diagnostic_loggers": sum(1 for p in self.loggers if p.poll() is None),
                "since_request_s": None if self._last_request is None
                else round(time.monotonic() - self._last_request, 1)}

    def start_heartbeat_log(self, period_s: float = 5.0) -> None:
        """Append a heartbeat line every ``period_s`` to ``heartbeat.jsonl`` in the current run folder,
        whether or not the laptop is asking. ``since_request_s`` in it shows when the laptop was last heard."""
        if self._beat_thread is not None:
            return

        def loop():
            while not self._beat_stop.wait(period_s):
                try:
                    self.folder.mkdir(parents=True, exist_ok=True)
                    with (self.folder / "heartbeat.jsonl").open("a", encoding="utf-8") as f:
                        f.write(json.dumps(self.heartbeat()) + "\n")
                except OSError:
                    pass

        self._beat_thread = threading.Thread(target=loop, daemon=True)
        self._beat_thread.start()

    def stop_heartbeat_log(self) -> None:
        self._beat_stop.set()

    def status(self) -> dict:
        return {"host": platform.node(), "system": f"{platform.system()} {platform.release()}",
                "python": sys.version.split()[0], "utc_ns": self.clock(), "run_id": self.run_id,
                "burst_running": bool(self.burst and self.burst.running),
                "burst_counts": dict(self.burst.counts) if self.burst else {},
                "externals": {n: e.is_running() for n, e in self.externals.items()},
                "diagnostic_loggers": sum(1 for p in self.loggers if p.poll() is None)}

    def live(self) -> dict:
        """Newest values for a live display: job counts, the last GPU and counter rows, free disk space."""
        import shutil

        return {"utc_ns": self.clock(), "run_id": self.run_id,
                "burst_running": bool(self.burst and self.burst.running),
                "burst_counts": dict(self.burst.counts) if self.burst else {},
                "externals": {n: e.is_running() for n, e in self.externals.items()},
                "diagnostic_loggers": sum(1 for p in self.loggers if p.poll() is None),
                "gpu": windiag.last_row(self.folder / "gpu_log.csv"),
                "perf": windiag.short_perf(windiag.last_row(self.folder / "perf_log.csv")),
                "disk_free": shutil.disk_usage(self.root).free}

    def time_status(self, server_ip: str | None = None) -> dict:
        """What the Windows time service follows, and whether that is ``server_ip``."""
        if not windiag.IS_WINDOWS:
            return {"skipped": "not Windows"}
        text = subprocess.run(["w32tm", "/query", "/status", "/verbose"], capture_output=True, text=True, timeout=30).stdout
        status = windiag.parse_w32tm_status(text)
        if server_ip:
            status["problem"] = windiag.time_source_problem(status, server_ip)
        return status

    def session(self, run_id: str) -> dict:
        safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in run_id)
        self.run_id, self.folder = run_id, self.root / safe
        self.folder.mkdir(parents=True, exist_ok=True)
        self.t0_utc = datetime.now(timezone.utc)
        return {"folder": str(self.folder), "utc_ns": self.clock()}

    def burst_reference(self, spec: dict) -> dict:
        if self.burst and self.burst.running:
            return {"error": "a burst is running"}
        self.folder.mkdir(parents=True, exist_ok=True)
        self.burst = BurstRunner(spec, self.folder / "burst.jsonl", clock=self.clock)
        return {"reference": self.burst.reference()}

    def burst_start(self, spec: dict | None = None) -> dict:
        if self.burst and self.burst.running:
            return {"error": "a burst is already running"}
        reference = None
        if spec is not None or self.burst is None:
            reference = self.burst_reference(spec)["reference"]
        self.burst.start()
        return {"started": True, "utc_ns": self.clock(), "reference": reference}

    def burst_stop(self) -> dict:
        if self.burst:
            self.burst.stop()
        return {"stopped": True, "counts": dict(self.burst.counts) if self.burst else {}}

    def external_ensure(self, name: str, **spec) -> dict:
        self.folder.mkdir(parents=True, exist_ok=True)
        if name not in self.externals:
            self.externals[name] = External(self.folder, name, clock=self.clock, **spec)
        return self.externals[name].ensure()

    def external_stop(self, name: str, terminate: bool = True) -> dict:
        ext = self.externals.pop(name, None)
        return ext.stop(terminate) if ext else {"stopped": False, "error": f"no workload named {name}"}

    def diag_snapshot(self, label: str = "start") -> dict:
        return windiag.snapshot(self.folder, label)

    def diag_start(self, period_s: int = 1, dump_image: str | None = "python.exe") -> dict:
        if not windiag.IS_WINDOWS:
            return {"skipped": "not Windows"}
        started = {}
        try:
            help_text = subprocess.run(["nvidia-smi", "--help-query-gpu"], capture_output=True, text=True, timeout=20).stdout
            fields = windiag.supported_gpu_fields(help_text)
            self.loggers.append(subprocess.Popen(windiag.gpu_log_command(fields, self.folder / "gpu_log.csv", period_s)))
            started["gpu_log.csv"] = fields
        except (OSError, subprocess.TimeoutExpired) as exc:
            started["gpu_log.csv"] = f"failed: {exc}"
        try:
            self.loggers.append(subprocess.Popen(windiag.perf_log_command(self.folder / "perf_log.csv", period_s),
                                                 stdout=subprocess.DEVNULL))
            started["perf_log.csv"] = windiag.PERF_COUNTERS
        except OSError as exc:
            started["perf_log.csv"] = f"failed: {exc}"
        if dump_image:
            (self.folder / "dumps").mkdir(exist_ok=True)
            results = [subprocess.run(cmd, capture_output=True).returncode
                       for cmd in windiag.enable_crash_dumps_commands(dump_image, self.folder / "dumps")]
            started["crash_dumps"] = "enabled" if not any(results) else "failed: needs an administrator prompt"
        return started

    def diag_stop(self) -> dict:
        for proc in self.loggers:
            if proc.poll() is None:
                proc.terminate()
        self.loggers = []
        return {"stopped": True}

    def diag_events(self) -> dict:
        events = windiag.collect_events(self.t0_utc)
        (self.folder / "events.json").write_text(json.dumps(events, indent=1), encoding="utf-8")
        counts: dict[str, int] = {}
        for e in events:
            counts[e["class"]] = counts.get(e["class"], 0) + 1
        return {"since_utc": self.t0_utc.isoformat(), "events": len(events), "by_class": counts,
                "system_dumps": windiag.system_dump_files(), "skipped": None if windiag.IS_WINDOWS else "not Windows"}

    def files(self) -> dict:
        if not self.folder.exists():
            return {"files": []}
        return {"files": [{"name": str(p.relative_to(self.folder)).replace("\\", "/"), "size": p.stat().st_size}
                          for p in sorted(self.folder.rglob("*")) if p.is_file()]}

    def file_path(self, name: str) -> Path | None:
        path = (self.folder / name).resolve()
        return path if path.is_file() and self.folder.resolve() in path.parents else None

    # ---- HTTP ------------------------------------------------------------------------------------
    def serve(self, host: str = "0.0.0.0", port: int = 5486) -> ThreadingHTTPServer:
        agent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):   # quiet
                pass

            def _allowed(self) -> bool:
                if agent.token and self.headers.get("X-Rig-Token") != agent.token:
                    self._send(403, {"error": "wrong or missing token"})
                    return False
                return True

            def _send(self, code: int, obj=None, raw: bytes | None = None) -> None:
                body = raw if raw is not None else json.dumps(obj, default=str).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/octet-stream" if raw is not None else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if not self._allowed():
                    return
                url = urllib.parse.urlparse(self.path)
                if url.path != "/file":
                    return self._send(404, {"error": "GET serves /file only"})
                path = agent.file_path(urllib.parse.parse_qs(url.query).get("name", [""])[0])
                if path is None:
                    return self._send(404, {"error": "no such file"})
                self._send(200, raw=path.read_bytes())

            def do_POST(self):
                if not self._allowed():
                    return
                name = self.path.strip("/")
                if name not in CALLS:
                    return self._send(404, {"error": f"unknown call '{name}'", "calls": sorted(CALLS)})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    args = json.loads(self.rfile.read(length) or b"{}")
                    result = getattr(agent, name)(**args)
                    agent._last_request = time.monotonic()
                    self._send(200, result)
                except (TypeError, ValueError, KeyError, OSError) as exc:
                    self._send(400, {"error": f"{type(exc).__name__}: {exc}"})

        server = ThreadingHTTPServer((host, port), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


class TestPC:
    """Client for the agent. ``TestPC("http://192.168.50.30:5486", token).call("status")``."""

    __test__ = False   # not a test class, despite the name

    def __init__(self, url: str, token: str | None = None, timeout: float = 120.0):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    def _request(self, path: str, body: bytes | None):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-Rig-Token"] = self.token
        request = urllib.request.Request(self.url + path, data=body, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise IOError(f"agent answered {exc.code}: {exc.read().decode('utf-8', 'replace')}") from None

    def call(self, call_name: str, /, **args) -> dict:
        return json.loads(self._request("/" + call_name, json.dumps(args).encode("utf-8")))

    def download(self, name: str, dest_folder) -> Path:
        dest = Path(dest_folder) / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self._request("/file?name=" + urllib.parse.quote(name), None))
        return dest

    def download_all(self, dest_folder) -> list[Path]:
        return [self.download(f["name"], dest_folder) for f in self.call("files")["files"]]
