# Test PC agent

`rig_testpc_agent.py` runs on the computer under test (Windows 11) and takes orders from the orchestration notebook over the test LAN. It does three things.

**Burst load.** A stream of short-lived processes, each computing something whose answer can be checked: integer matrix products (bit-exact digest), floating-point products checked by a row-sum identity, SHA-256 chains, and fill-wait-read-back patterns in system memory or GPU memory. Limits per resource class (`cpu`, `ram`, `gpu`) choose what is saturated. Because every job is its own process, a job that crashes, hangs or returns a wrong answer is one recorded line with its UTC time, exit code (Windows stop codes are named, for example `0xC0000005 ACCESS_VIOLATION`) and error text, and the stream goes on. The result file gives failures by kind and the change in job time against the run's own median, in time windows to set beside the vibration data.

**External workload.** Given a command, a process name or a health URL, the agent confirms the workload is running or starts it, watches it, logs every time it goes down or comes back, and can send it a fixed request at intervals, recording the response time and a hash of the answer. This is the path for a client-provided local model workload.

**Diagnostics.** Using only what Windows ships (`Get-WinEvent`, `Get-CimInstance`, `typeperf`, `w32tm`) and `nvidia-smi` from the GPU driver: hardware-error, driver-reset, restart, crash and hang events since the run began; an inventory with drive reliability counters; once-per-second GPU state including the PCIe link generation and width; once-per-second performance counters; crash dumps of the load processes.

**Heartbeat.** The agent answers `POST /heartbeat` with its clock, the run and the state of the loads, which the notebook polls every 2 s for its link-status board. It also appends the same line to `heartbeat.jsonl` in the run's folder every 5 s (`--heartbeat-s`, 0 turns it off): after a crash, the last line shows until when the PC was alive.

The logic is in `host/rigkit` and is tested in `host/tests/test_testpc.py` on Linux, with the GPU kernels run on numpy in place of CuPy and the Windows parsers fed recorded text. None of it has run on the test PC yet: expect to adjust commands there.

## Setup on the test PC

1. Install Python 3.12 (WinPython or python.org) and, while the PC has internet: `pip install numpy` and, for the GPU kernels, the CuPy build that matches the installed CUDA (`pip install cupy-cuda12x`; see the CuPy installation guide for the current package names and the CUDA runtime it needs).
2. Copy the repository's `host` folder to the PC.
3. Point Windows time at the Pi (notebook section 6 prints the commands) so result timestamps are on GPS time.
4. Allow the agent's port through the firewall for the test LAN only, and start it from an administrator prompt (event logs, drive counters and crash-dump settings need it):

   ```
   python host\testpc\rig_testpc_agent.py --root D:\rig_runs --host <test LAN address> --port 5486 --token <shared word>
   ```

The agent starts whatever program its caller names. Keep it on the closed test LAN, bound to that address, with a token.

## Trying a kernel by hand

```
python -m rigkit.burstjob "{\"kernel\": \"gpu_int_matmul\", \"n\": 1024, \"rounds\": 4}"
```

(run from the `host` folder) prints one line with `ok`, the digest and the time taken.

Prepared with assistance from AI.
