# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""All sessions under a folder as one table: what was recorded when, for how long, and how it went.

    table = catalogue.build(SESSIONS)                    # one row per session folder
    catalogue.save(SESSIONS)                             # catalogue.csv and catalogue.html beside them

Each row comes from the session's own files: its frozen configuration, its log, its run files' block
index, and, where they were written, the quality check and the offload record. A session's row is kept
in ``<session>/catalogue.json`` and worked out again only when something in the folder has changed.
"""

from __future__ import annotations

import json
from pathlib import Path


def _stamp(folder: Path) -> float:
    """Changes when a file is added to the folder or one of the files a row is made from is rewritten."""
    watch = [folder] + [p for name in ("config.json", "log.jsonl", "quality.json", "offload.json", "live.jsonl")
                        for p in [folder / name] if p.exists()] + [p for p in folder.glob("cards/*") if p.is_dir()]
    return max(p.stat().st_mtime for p in watch)


def session_row(folder, refresh: bool = False) -> dict:
    """The catalogue's row for one session folder."""
    import pandas as pd

    from . import config as cfgmod
    from .dataset import Dataset

    folder = Path(folder)
    kept, stamp = folder / "catalogue.json", _stamp(folder)
    if kept.exists() and not refresh:
        try:
            old = json.loads(kept.read_text(encoding="utf-8"))
            if abs(old.get("_stamp", 0) - stamp) < 1e-6 or kept.stat().st_mtime >= stamp and old.get("_stamp", 0) >= stamp - 2:
                return {k: v for k, v in old.items() if not k.startswith("_")}
        except (ValueError, OSError):
            pass
    cfg = json.loads((folder / "config.json").read_text(encoding="utf-8"))
    row = {"session": folder.name, "experiment": cfg.get("experiment", {}).get("name", ""),
           "config": cfgmod.config_hash(cfg)[:12], "parent": (cfg.get("experiment", {}).get("parent") or "")[:12]}
    entries = []
    if (folder / "log.jsonl").exists():
        entries = [json.loads(line) for line in (folder / "log.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    created = next((e for e in entries if e["event"] == "session created"), None)
    row["parent_session"] = (created or {}).get("parent") or ""
    row["changes_from_parent"] = len(created.get("changes", [])) if created else 0
    row["armed"] = sum(e["event"] == "armed" for e in entries)
    step = next((e for e in entries if e["event"] == "armed" and e.get("name")), None)
    row["step"] = step["name"] if step else ""
    ds = Dataset(folder, cfg=cfg)
    if ds.streams:
        row.update({"start_utc": pd.to_datetime(ds.t0, unit="s", utc=True).strftime("%Y-%m-%d %H:%M:%S"),
                    "duration_s": round(ds.duration_s, 1), "sensors": len(ds.streams),
                    "loggers": len({s.node for s in ds.streams.values()}), "restarts": sum(ds.resumed.values()),
                    "simulated": bool(ds.simulated)})
    else:
        row.update({"start_utc": "", "duration_s": 0.0, "sensors": 0, "loggers": 0, "restarts": 0, "simulated": False})
    row["data_MB"] = round(sum(p.stat().st_size for p in folder.rglob("*.rkr")) / 1e6, 2)
    row["video_MB"] = round(sum(p.stat().st_size for p in folder.rglob("*.avi")) / 1e6, 2)
    marks = ds.marks() if ds.streams or (folder / "live.jsonl").exists() else []
    row["error_marks"] = int((marks.level == "error").sum()) if len(marks) else 0
    row["notes"] = int((marks.source == "operator").sum()) if len(marks) else 0
    quality = {}
    if (folder / "quality.json").exists():
        quality = json.loads((folder / "quality.json").read_text(encoding="utf-8"))
    row["quality"] = quality.get("verdict", "not checked")
    jobs = quality.get("testpc") or {}
    row["jobs"], row["jobs_not_ok"] = sum(jobs.values()), sum(v for k, v in jobs.items() if k != "ok")
    offload = json.loads((folder / "offload.json").read_text(encoding="utf-8")) if (folder / "offload.json").exists() else None
    row["offloaded"] = "no record" if offload is None else (
        "problems" if not offload["files"] or not all(all(f["copies_ok"]) for f in offload["files"]) else
        "certified" if offload.get("certified") else "checked")
    row["copies"] = min((len(f["copies"]) for f in offload["files"]), default=0) if offload else 0
    try:
        kept.write_text(json.dumps({**row, "_stamp": _stamp(folder)}, indent=1), encoding="utf-8")
    except OSError:
        pass
    return row


def build(root, refresh: bool = False):
    """One row per session folder under ``root`` (folders holding a ``config.json``), oldest first."""
    import pandas as pd

    rows = [session_row(p, refresh) for p in sorted(Path(root).iterdir()) if p.is_dir() and (p / "config.json").exists()]
    return pd.DataFrame(rows)


def lineage(table) -> list[list[str]]:
    """Sessions chained by "next run: same setup with one or two changes": lists of session names, each
    session being the parent the next one was made from (as its log records)."""
    names = set(table.session)
    child_of = {row.session: row.parent_session for row in table.itertuples() if row.parent_session in names}
    chains = []
    for row in table.itertuples():
        if child_of.get(row.session):
            continue
        chain, current = [row.session], row.session
        while True:
            nxt = next((s for s, p in child_of.items() if p == current and s not in chain), None)
            if nxt is None:
                break
            chain.append(nxt)
            current = nxt
        chains.append(chain)
    return chains


def save(root, refresh: bool = False) -> Path:
    """Write ``catalogue.csv`` and ``catalogue.html`` into ``root``. Returns the HTML file's path."""
    from . import report

    root = Path(root)
    table = build(root, refresh)
    table.to_csv(root / "catalogue.csv", index=False, encoding="utf-8-sig", lineterminator="\r\n")
    shown = table.copy()
    if len(shown):
        shown["quality"] = [report.status(v if v in report.STATUS else "info") if v != "not checked" else "not checked" for v in shown["quality"]]
    html = report.page(f"Sessions in {root.name}", [("", '<div class="card">' + report.table_html(shown, raw=("quality",)) + "</div>")],
                       simulated=bool(len(table) and table.simulated.all()))
    (root / "catalogue.html").write_text(html, encoding="utf-8")
    return root / "catalogue.html"
