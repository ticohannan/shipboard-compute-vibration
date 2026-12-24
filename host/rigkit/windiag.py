# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Hardware diagnostics that Windows 10 and 11 expose, collected with built-in tools only.

What is collected (administrator rights are needed for some of it):

* event logs since a start time: System warnings and errors (hardware errors from WHEA-Logger,
  display driver resets from nvlddmkm, unexpected restarts from Kernel-Power, bug checks, disk
  and time-service events) and Application crash, hang and error-report events;
* an inventory: processor, memory modules, graphics adapter and driver, board, BIOS, drives and
  their reliability counters, operating system, time-service state;
* a once-per-second log of GPU state from nvidia-smi (temperature, power, load, memory, clock
  throttling, PCIe link generation and width, memory error counters where the card has them);
* a once-per-second log of Windows performance counters from typeperf;
* crash dumps of the load processes (Windows Error Reporting LocalDumps).

The command builders and parsers here are tested with recorded output; the commands themselves
have not yet run on the test PC.
"""

from __future__ import annotations

import csv
import io
import json
import platform
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

IS_WINDOWS = platform.system() == "Windows"

# Event providers worth separating out when summarising (source name -> what it means).
PROVIDERS = {
    "Microsoft-Windows-WHEA-Logger": "hardware error reported by processor, memory or PCI Express",
    "nvlddmkm": "NVIDIA display driver error or reset",
    "Display": "display driver stopped responding and recovered",
    "Microsoft-Windows-Kernel-Power": "unexpected restart or power event",
    "BugCheck": "system crash (bug check)",
    "disk": "disk error", "stornvme": "NVMe drive error", "Ntfs": "file system error",
    "Microsoft-Windows-Time-Service": "time synchronisation event",
    "Application Error": "a program crashed", "Application Hang": "a program stopped responding",
    "Windows Error Reporting": "error report made for a crash or hang",
}

INVENTORY_CLASSES = ["Win32_Processor", "Win32_PhysicalMemory", "Win32_VideoController", "Win32_BaseBoard",
                     "Win32_BIOS", "Win32_DiskDrive", "Win32_OperatingSystem", "Win32_ComputerSystem"]

GPU_FIELDS = ["timestamp", "index", "name", "pci.bus_id", "driver_version", "temperature.gpu", "utilization.gpu",
              "utilization.memory", "memory.used", "memory.total", "power.draw", "fan.speed", "pstate",
              "clocks.current.graphics", "clocks.current.memory", "clocks_throttle_reasons.active",
              "pcie.link.gen.current", "pcie.link.gen.max", "pcie.link.width.current", "pcie.link.width.max",
              "ecc.errors.corrected.volatile.total", "ecc.errors.uncorrected.volatile.total",
              "retired_pages.pending"]

PERF_COUNTERS = [r"\Processor Information(_Total)\% Processor Utility", r"\Processor Information(_Total)\% of Maximum Frequency",
                 r"\System\Processor Queue Length", r"\Memory\Available MBytes", r"\Memory\Committed Bytes",
                 r"\Memory\Page Faults/sec", r"\PhysicalDisk(_Total)\Avg. Disk sec/Write",
                 r"\Thermal Zone Information(*)\Temperature"]


def powershell(command: str, timeout: float = 60.0) -> str:
    """Run one PowerShell command and return its output text."""
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, timeout=timeout)
    return result.stdout


def _ps_time(utc: datetime) -> str:
    return utc.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def events_command(log: str, since_utc: datetime, ids: list[int] | None = None, max_events: int = 2000) -> str:
    """PowerShell that lists events of one log since a time: warnings and worse, or the given event IDs."""
    what = f"Id={','.join(map(str, ids))}" if ids else "Level=1,2,3"
    return ("Get-WinEvent -FilterHashtable @{LogName='%s'; StartTime=[datetime]::Parse('%s').ToUniversalTime(); %s} "
            "-MaxEvents %d -ErrorAction SilentlyContinue | "
            "Select-Object @{n='utc';e={$_.TimeCreated.ToUniversalTime().ToString('o')}}, Id, Level, "
            "LevelDisplayName, ProviderName, @{n='message';e={if ($_.Message) {$_.Message.Substring(0, "
            "[Math]::Min(800, $_.Message.Length))} else {''}}} | ConvertTo-Json -Depth 3 -Compress"
            % (log, _ps_time(since_utc), what, max_events))


def parse_events(text: str) -> list[dict]:
    """Events from the JSON that ``events_command`` produces (one object, a list, or nothing)."""
    text = text.strip()
    if not text:
        return []
    data = json.loads(text)
    data = data if isinstance(data, list) else [data]
    out = []
    for e in data:
        provider = e.get("ProviderName") or ""
        out.append({"utc": e.get("utc"), "id": e.get("Id"), "level": e.get("LevelDisplayName") or e.get("Level"),
                    "provider": provider, "meaning": PROVIDERS.get(provider, ""), "message": e.get("message", "")})
    return sorted(out, key=lambda e: e["utc"] or "")


def classify_event(event: dict) -> str:
    """Coarse class of an event, for counting against vibration: one of the labels below, or 'other'."""
    provider, eid, msg = event["provider"], event["id"], (event.get("message") or "").lower()
    if provider == "Microsoft-Windows-WHEA-Logger":
        if "corrected" in msg:
            if "pci express" in msg:
                return "hardware_corrected_pcie"
            if "memory" in msg:
                return "hardware_corrected_memory"
            return "hardware_corrected_other"
        return "hardware_fatal"
    if provider == "nvlddmkm":
        return "gpu_driver_error"
    if provider == "Display" and eid == 4101:
        return "gpu_driver_reset"
    if provider == "Microsoft-Windows-Kernel-Power" and eid == 41:
        return "unexpected_restart"
    if provider == "BugCheck" or (provider == "Microsoft-Windows-WER-SystemErrorReporting" and eid == 1001):
        return "system_crash"
    if provider in ("disk", "stornvme", "Ntfs", "volmgr"):
        return "storage_error"
    if provider == "Application Error":
        return "program_crash"
    if provider == "Application Hang":
        return "program_hang"
    return "other"


def collect_events(since_utc: datetime) -> list[dict]:
    if not IS_WINDOWS:
        return []
    events = parse_events(powershell(events_command("System", since_utc)))
    events += parse_events(powershell(events_command("Application", since_utc, ids=[1000, 1001, 1002])))
    for e in events:
        e["class"] = classify_event(e)
    return sorted(events, key=lambda e: e["utc"] or "")


def inventory_command() -> str:
    parts = [f"'{c}' = @(Get-CimInstance {c} | Select-Object * -ExcludeProperty Cim*)" for c in INVENTORY_CLASSES]
    parts.append("'StorageReliability' = @(Get-PhysicalDisk | Get-StorageReliabilityCounter | Select-Object * -ExcludeProperty Cim*)")
    return "@{" + "; ".join(parts) + "} | ConvertTo-Json -Depth 4 -Compress"


def snapshot(folder, label: str) -> dict:
    """Write the inventory, time-service state and a full nvidia-smi report into ``folder``."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = {}
    if not IS_WINDOWS:
        return {"skipped": "not Windows"}
    jobs = {f"inventory_{label}.json": lambda: powershell(inventory_command(), 120),
            f"w32tm_{label}.txt": lambda: subprocess.run(["w32tm", "/query", "/status", "/verbose"],
                                                         capture_output=True, text=True, timeout=30).stdout,
            f"nvidia_smi_{label}.xml": lambda: subprocess.run(["nvidia-smi", "-q", "-x"], capture_output=True,
                                                              text=True, timeout=30).stdout}
    for name, job in jobs.items():
        try:
            text = job()
            (folder / name).write_text(text, encoding="utf-8")
            written[name] = len(text)
        except (OSError, subprocess.TimeoutExpired) as exc:
            written[name] = f"failed: {exc}"
    return written


def parse_w32tm_status(text: str) -> dict:
    """Source, stratum and offset from ``w32tm /query /status /verbose``."""
    out = {"source": None, "stratum": None, "phase_offset_s": None, "last_sync": None}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        key, value = key.strip().lower(), value.strip()
        if key == "source":
            out["source"] = value
        elif key == "stratum":
            out["stratum"] = int(value.split()[0]) if value[:1].isdigit() else None
        elif key == "phase offset":
            out["phase_offset_s"] = float(value.rstrip("s"))
        elif key == "last successful sync time":
            out["last_sync"] = value
    return out


def time_source_problem(status: dict, server_ip: str, max_offset_s: float = 0.05) -> str | None:
    """None when Windows time follows ``server_ip``; otherwise the reason in words. 50 ms limit is an assumed default."""
    source = status.get("source") or ""
    if "cmos" in source.lower() or "local" in source.lower():
        return (f"time source is '{source}': Windows is not following the server. Check that UDP port 123 "
                "reaches it, then repeat the setup commands")
    if server_ip not in source:
        return f"time source is '{source}', expected {server_ip}"
    offset = status.get("phase_offset_s")
    if offset is not None and abs(offset) > max_offset_s:
        return f"offset to the server is {offset:+.3f} s"
    return None


def supported_gpu_fields(help_text: str, wanted=GPU_FIELDS) -> list[str]:
    """The wanted nvidia-smi query fields that this driver lists in ``nvidia-smi --help-query-gpu``."""
    known = set(re.findall(r'"([a-z_.0-9]+)"', help_text))
    return [f for f in wanted if f in known]


def gpu_log_command(fields: list[str], out_file, period_s: int = 1) -> list[str]:
    return ["nvidia-smi", f"--query-gpu={','.join(fields)}", "--format=csv,nounits", "-l", str(period_s),
            "-f", str(out_file)]


def perf_log_command(out_file, period_s: int = 1, counters=PERF_COUNTERS) -> list[str]:
    return ["typeperf", *counters, "-si", str(period_s), "-f", "CSV", "-o", str(out_file), "-y"]


def parse_gpu_log(text: str):
    """nvidia-smi CSV log as a DataFrame; numeric columns converted, '[N/A]' left empty."""
    import pandas as pd

    rows = list(csv.reader(io.StringIO(text), skipinitialspace=True))
    if not rows:
        return pd.DataFrame()
    frame = pd.DataFrame(rows[1:], columns=[re.sub(r"\s*\[.*\]$", "", h) for h in rows[0]])
    for col in frame.columns:
        if col not in ("timestamp", "name", "pci.bus_id", "driver_version", "pstate", "clocks_throttle_reasons.active"):
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame


def last_row(path, tail_bytes: int = 8192) -> dict:
    """Header and newest complete line of a growing CSV log (nvidia-smi or typeperf) as one dictionary.

    Reads only the first line and the file's tail, so it is cheap on a log of any length.
    Units in square brackets and typeperf's leading ``\\\\COMPUTER`` are dropped from the names.
    """
    try:
        with open(path, "rb") as f:
            head = f.readline().decode("utf-8", "replace")
            size = f.seek(0, 2)
            f.seek(max(size - tail_bytes, 0))
            tail = f.read().decode("utf-8", "replace")
    except OSError:
        return {}
    lines = [ln for ln in tail.split("\n")[:-1] if ln.strip()]     # the piece after the last newline is unfinished
    if not head.strip() or not lines or lines[-1].strip() == head.strip():
        return {}
    names = next(csv.reader([head], skipinitialspace=True))
    values = next(csv.reader([lines[-1]], skipinitialspace=True))
    out = {}
    for name, value in zip(names, values):
        name = re.sub(r"^\\\\[^\\]+", "", re.sub(r"\s*\[.*\]$", "", name.strip()))
        if name.startswith("(PDH-CSV"):
            name = "timestamp"
        try:
            out[name] = float(value)
        except ValueError:
            out[name] = value.strip()
    return out


PERF_SHORT = {"% Processor Utility": "cpu_percent", "% of Maximum Frequency": "cpu_frequency_percent",
              "Available MBytes": "memory_available_mb", "Processor Queue Length": "processor_queue",
              "Avg. Disk sec/Write": "disk_write_s"}


def short_perf(row: dict) -> dict:
    """Short names for the performance counters a live display shows; other counters keep their names."""
    out = {}
    for name, value in row.items():
        short = next((v for k, v in PERF_SHORT.items() if name.endswith(k)), None)
        out[short or name] = value
    return out


def gpu_link_changes(frame) -> list[dict]:
    """Rows where the PCIe link generation or width differs from the row before: a link that renegotiated."""
    out = []
    for col in ("pcie.link.gen.current", "pcie.link.width.current"):
        if col in frame:
            changed = frame[col].ne(frame[col].shift()) & frame[col].shift().notna()
            for i in frame.index[changed]:
                out.append({"timestamp": frame.timestamp[i], "what": col, "from": frame[col][i - 1], "to": frame[col][i]})
    return out


def enable_crash_dumps_commands(image: str, folder) -> list[list[str]]:
    """Registry commands that make Windows keep a small dump of every crash of ``image`` (for example python.exe)."""
    key = rf"HKLM\SOFTWARE\Microsoft\Windows\Windows Error Reporting\LocalDumps\{image}"
    return [["reg", "add", key, "/v", "DumpFolder", "/t", "REG_EXPAND_SZ", "/d", str(folder), "/f"],
            ["reg", "add", key, "/v", "DumpType", "/t", "REG_DWORD", "/d", "1", "/f"],
            ["reg", "add", key, "/v", "DumpCount", "/t", "REG_DWORD", "/d", "200", "/f"]]


def system_dump_files() -> list[dict]:
    """Kernel crash dumps and live kernel reports present on this computer."""
    out = []
    for folder in (r"C:\Windows\Minidump", r"C:\Windows\LiveKernelReports"):
        p = Path(folder)
        if p.exists():
            for f in p.rglob("*.dmp"):
                out.append({"file": str(f), "bytes": f.stat().st_size,
                            "modified_utc": datetime.fromtimestamp(f.stat().st_mtime, timezone.utc).isoformat()})
    return out
