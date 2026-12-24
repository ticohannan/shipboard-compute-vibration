# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Experiment sessions: one folder per run with the exact configuration and a log of what was done."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import config as cfgmod


_LOG_LOCK = threading.Lock()   # background monitors log too


class Session:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.config_path = self.folder / "config.json"
        self.log_path = self.folder / "log.jsonl"

    @property
    def config(self) -> dict:
        return cfgmod.load(self.config_path)

    def log(self, event: str, **data) -> dict:
        entry = {"utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "event": event, **data}
        with _LOG_LOCK, self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
        return entry

    def entries(self) -> list[dict]:
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines() if line]

    def save_table(self, name: str, frame) -> Path:
        path = self.folder / f"{name}.csv"
        frame.to_csv(path, index=False)
        self.log("saved", file=path.name, rows=len(frame))
        return path


def new_session(cfg: dict, root, name: str | None = None, parent: Session | None = None, now=None) -> Session:
    """Create a session folder holding a frozen copy of ``cfg``.

    With ``parent``, the new configuration records the parent's hash and the log lists
    every value that changed, so a series of nearly equal runs stays traceable.
    """
    now = now or datetime.now(timezone.utc)
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", name or cfg["experiment"]["name"]).strip("-")
    folder = Path(root) / f"{now.strftime('%Y%m%dT%H%M%SZ')}_{name}"
    folder.mkdir(parents=True, exist_ok=False)
    cfg = json.loads(json.dumps(cfg))
    cfg["experiment"]["parent"] = cfgmod.config_hash(parent.config) if parent else None
    session = Session(folder)
    cfgmod.save(cfg, session.config_path)
    changes = []
    if parent:
        changes = [{"path": p, "old": a, "new": b} for p, a, b in cfgmod.diff(parent.config, cfg)
                   if p != "experiment.parent"]
    session.log("session created", config_sha256=cfgmod.config_hash(cfg),
                parent=str(parent.folder.name) if parent else None, changes=changes)
    return session


def latest_session(root) -> Session | None:
    folders = sorted(p for p in Path(root).glob("*") if (p / "config.json").exists())
    return Session(folders[-1]) if folders else None


def reattach(root, rig) -> tuple[Session, dict] | None:
    """Pick up a run that is still recording, after this computer or its notebook was restarted.

    Asks the loggers what they are recording and opens that run's session folder under ``root`` (a run
    is named after its session folder). Returns the session and the loggers' status, or None when
    nothing is recording. Nothing is sent that changes a logger. Raises FileNotFoundError when the
    loggers record a run whose folder is not under ``root``.
    """
    running = rig.running()
    if not running:
        return None
    run_ids = sorted({s.get("run_id") for s in running.values()})
    folder = Path(root) / str(run_ids[0])
    if len(run_ids) > 1 or not (folder / "config.json").exists():
        raise FileNotFoundError(f"the loggers are recording {run_ids}, and no session folder {folder} with a "
                                f"configuration is here; point root at the folder that holds it")
    session = Session(folder)
    import hashlib

    from .rig import node_view

    cfg = session.config

    def expected(node: str) -> str:       # what the node holds when it was given this session's configuration
        text = json.dumps(node_view(cfg, node), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(text).hexdigest()

    session.log("reattached", run_id=run_ids[0], nodes=sorted(running),
                resumes={n: s.get("resumes", 0) for n, s in running.items()},
                config_matches={n: rig.node_config_hash(n) == expected(n) for n in running})
    return session, running
