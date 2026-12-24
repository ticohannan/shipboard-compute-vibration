#!/usr/bin/env python3
# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Agent for the test PC. Start it from an administrator prompt on the test PC:

    python rig_testpc_agent.py --root D:\\rig_runs --port 5486 --token <word shared with the laptop>

The orchestration notebook then starts and stops loads and collects diagnostics through it.
Everything it does is in host/rigkit (testpc.py, burst.py, burstjob.py, windiag.py).
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rigkit.testpc import Agent  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default="rig_runs", help="folder for result files, one subfolder per run")
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on; use the test LAN address to limit it")
    parser.add_argument("--port", type=int, default=5486)
    parser.add_argument("--token", default=None, help="when set, every request must carry it")
    parser.add_argument("--heartbeat-s", type=float, default=5.0,
                        help="seconds between lines in heartbeat.jsonl in the run folder; 0 turns it off")
    args = parser.parse_args()
    agent = Agent(args.root, token=args.token)
    server = agent.serve(args.host, args.port)
    if args.heartbeat_s > 0:
        agent.start_heartbeat_log(args.heartbeat_s)
    print(f"rig test PC agent on {args.host}:{server.server_address[1]}, results in {Path(args.root).resolve()}",
          flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        agent.diag_stop()
        agent.burst_stop()
        server.shutdown()


if __name__ == "__main__":
    main()
