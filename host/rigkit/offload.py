# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Getting the recordings off the loggers and proving that every copy is whole.

Two ways in: over the control bus (``from_bus``: small files, the Pi's files, short runs) and from a
card or folder (``from_card``: a card pulled from a logger and put in a reader, or a USB or network
folder). Both end the same way:

* every file is copied to ``<session>/cards/<node>/`` and, if asked, to a second place;
* each copy is read back from disk and its SHA-256 compared with what was read from the source;
* every run file is checked block by block (header and payload check sums, block numbering, end block);
* the result is entered in ``<session>/offload.json``: name, size, SHA-256, where each copy is, and
  what the block check found.

``verify`` reads every listed copy again at any later time. ``copy_to`` adds a further checked copy in
another place afterwards: an external drive, or a folder that a cloud service keeps in step.

Before anything is erased a person certifies the copies (``certify``): every file must have sound
copies on at least two disks, and the person's name goes on record with the time. The software tells
disks apart by volume; two volumes on one physical disk look like two disks to it, and a network or
cloud folder looks like whatever disk it is kept on locally. Whether the places are really separate is
what the person's name stands for. ``erase_verified`` deletes from a logger only files covered by a
certification that is still true when it runs, and only when told to in so many words.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import struct
import time
import zlib
from pathlib import Path

import numpy as np

from . import runfile

MANIFEST = "offload.json"
_CHUNK = 4 << 20


def sha256_file(path, progress=None) -> str:
    digest, done = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while True:
            block = f.read(_CHUNK)
            if not block:
                return digest.hexdigest()
            digest.update(block)
            done += len(block)
            if progress:
                progress(done)


def disk_id(path) -> str:
    """Which disk (volume) a path is on: the drive letter or mount with the volume's number. Two paths with
    the same id are on the same volume. For a path that does not exist yet, its nearest existing parent."""
    import os

    p = Path(path).resolve()
    while not p.exists() and p.parent != p:
        p = p.parent
    return f"{p.drive or p.anchor}#{os.stat(p).st_dev}"


def check_run_file(path) -> dict:
    """Read a run file's block headers and say whether it is whole.

    ``sound`` is False when blocks are damaged or missing in the middle. A file that simply stops
    (``complete`` False: no end block, as after a power loss) is sound up to where it stops.
    """
    path = Path(path)
    try:
        header, index = runfile.index_run(path, cache=False)
    except (ValueError, OSError, KeyError) as exc:
        return {"sound": False, "complete": False, "blocks": 0, "problems": [f"not readable as a run file: {exc}"]}
    problems = []
    types, seq, stream = index["type"], index["seq"], index["stream"]
    samples = types == runfile.SAMPLES
    lost = 0
    for s in sorted(set(stream[samples].tolist())):
        steps = seq[samples & (stream == s)].astype("int64")
        if len(steps) > 1:
            jumps = np.diff(steps)
            lost += int((jumps[jumps > 1] - 1).sum())
    if lost:
        problems.append(f"{lost} sample blocks missing by their numbering")
    bad = 0
    with open(path, "rb") as f:                       # every payload against its own check sum
        for offset, length in zip(index["offset"].tolist(), index["length"].tolist()):
            f.seek(offset)
            body = f.read(length + 4)
            if len(body) < length + 4 or zlib.crc32(body[:length]) != struct.unpack("<I", body[length:])[0]:
                bad += 1
    if bad:
        problems.append(f"{bad} blocks fail their check sum")
    complete = bool((types == runfile.END).any())
    data_end = int((index["offset"] + index["length"]).max()) + 4 if len(types) else 0
    trailing = path.stat().st_size - data_end if len(types) else 0
    if trailing > 0:
        problems.append(f"{trailing} bytes after the last sound block could not be read"
                        + (" (the file was cut short there)" if not complete else ""))
    if not complete:
        problems.append("no end block: the recording was cut short (power loss, card full or still recording)")
    flags = index["flags"][samples]
    return {"sound": not lost and not bad and not (trailing > 0 and complete), "complete": complete,
            "blocks": int(samples.sum()), "flagged_lost": int((flags & runfile.FLAG_LOST > 0).sum()),
            "flagged_read_error": int((flags & runfile.FLAG_READ_ERROR > 0).sum()), "node": header.get("node"),
            "run_id": header.get("run_id"), "part": header.get("part", 0), "resumed": header.get("resumed", 0),
            "problems": problems}


def _load(folder: Path) -> dict:
    path = folder / MANIFEST
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"schema": "rigkit.offload/1", "files": []}


def _save(folder: Path, manifest: dict) -> None:
    tmp = folder / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    tmp.replace(folder / MANIFEST)


def _enter(folder: Path, manifest: dict, entry: dict) -> dict:
    manifest["files"] = [f for f in manifest["files"] if (f["node"], f["name"]) != (entry["node"], entry["name"])]
    manifest["files"].append(entry)
    _save(folder, manifest)
    return entry


def _finish(folder: Path, node: str, name: str, source_sha: str, size: int, via: str, second_copy, manifest: dict) -> dict:
    """The file is at ``cards/<node>/<name>``: read it back, check it, copy it on, enter it."""
    first = folder / "cards" / node / name
    copies = [first]
    if second_copy:
        second = Path(second_copy) / folder.name / "cards" / node / name
        second.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(first, second)
        copies.append(second)
    read_back = {str(p): sha256_file(p) for p in copies}
    entry = {"node": node, "name": name, "size": size, "sha256": source_sha, "via": via,
             "copied_utc": time.time(), "copies": [str(p) for p in copies],
             "copies_ok": [read_back[str(p)] == source_sha for p in copies], "disks": [disk_id(p) for p in copies]}
    if name.endswith(".rkr"):
        entry["run_file"] = check_run_file(first)
    return _enter(folder, manifest, entry)


def from_bus(rig, folder, nodes=None, run_id: str | None = None, pattern: str = "run_", second_copy=None,
             progress=None):
    """Download files over the control bus into the session folder and verify them. Returns a table.

    ``pattern`` picks files by the start of their name (``run_`` for run files; ``""`` for everything);
    ``run_id`` narrows that to one run. Files already entered with the same size and sound copies are
    not fetched again, so the call can be repeated after an interruption.
    """
    import pandas as pd

    folder = Path(folder)
    manifest, rows = _load(folder), []
    have = {(f["node"], f["name"]): f for f in manifest["files"]}
    for node in nodes or rig.remote_nodes():
        for info in rig.list_files(node):
            name = info["name"]
            if not name.startswith(pattern) or (run_id and not name.startswith(f"run_{run_id}_")):
                continue
            old = have.get((node, name))
            if old and old["size"] == info["size"] and all(old["copies_ok"]) and all(Path(p).exists() for p in old["copies"]):
                rows.append({**old, "fetched": False})
                continue
            blob = rig.read_file(node, name, progress=(lambda done, total, n=node, f=name: progress(n, f, done, total))
                                 if progress else None)
            dest = folder / "cards" / node / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
            entry = _finish(folder, node, name, hashlib.sha256(blob).hexdigest(), len(blob), "bus", second_copy, manifest)
            rows.append({**entry, "fetched": True})
    return _table(pd.DataFrame(rows))


def from_card(card_folder, folder, node: str | None = None, pattern: str = "run_", second_copy=None, progress=None):
    """Copy a logger's files from a card (or any folder) into the session folder and verify them.

    The node is taken from each run file's header; ``node`` names it for files that are not run files,
    and settles it when a header says otherwise (which is then noted as a problem).
    """
    import pandas as pd

    folder, card = Path(folder), Path(card_folder)
    manifest, rows = _load(folder), []
    for src in sorted(p for p in card.iterdir() if p.is_file() and p.name.startswith(pattern)):
        owner, note = node, None
        if src.suffix == ".rkr":
            try:
                said = next(runfile.scan_run(src, payload_types=())).get("node")
            except (ValueError, StopIteration, OSError):
                said = None
            if said and node and said != node:
                note = f"file says node {said}, entered as {node}"
            owner = node or said
        if not owner:
            rows.append({"node": None, "name": src.name, "size": src.stat().st_size, "problems": "node not known: give node="})
            continue
        dest = folder / "cards" / owner / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest, done, total = hashlib.sha256(), 0, src.stat().st_size
        with open(src, "rb") as fin, open(dest, "wb") as fout:
            while True:
                block = fin.read(_CHUNK)
                if not block:
                    break
                digest.update(block)
                fout.write(block)
                done += len(block)
                if progress:
                    progress(owner, src.name, done, total)
        entry = _finish(folder, owner, src.name, digest.hexdigest(), total, f"card ({card})", second_copy, manifest)
        if note:
            entry.setdefault("run_file", {}).setdefault("problems", []).append(note)
            _enter(folder, manifest, entry)
        rows.append({**entry, "fetched": True})
    return _table(pd.DataFrame(rows))


def _table(frame):
    if frame.empty:
        return frame
    out = frame[[c for c in ("node", "name", "size", "via", "fetched") if c in frame]].copy()
    if "copies_ok" in frame:
        out["copies"] = [len(c) if isinstance(c, list) else 0 for c in frame["copies_ok"]]
        if "disks" in frame:
            out["disks"] = [len({d for d, ok in zip(ds, oks) if ok}) if isinstance(ds, list) else 0
                            for ds, oks in zip(frame["disks"], frame["copies_ok"])]
        out["copies_ok"] = [bool(c) and all(c) if isinstance(c, list) else False for c in frame["copies_ok"]]
    if "run_file" in frame:
        checks = [c if isinstance(c, dict) else {} for c in frame["run_file"]]
        out["sound"] = [c.get("sound") for c in checks]
        out["complete"] = [c.get("complete") for c in checks]
        out["problems"] = ["; ".join(c.get("problems", [])) for c in checks]
    elif "problems" in frame:
        out["problems"] = frame["problems"]
    if "sha256" in frame:
        out["sha256"] = [s[:16] + "…" if isinstance(s, str) else None for s in frame["sha256"]]
    return out


def verify(folder, progress=None):
    """Read every copy listed in the session's ``offload.json`` again. One row per copy; ``ok`` is True
    when the copy is there, has the listed size and the listed SHA-256."""
    import pandas as pd

    folder, rows = Path(folder), []
    for f in _load(folder)["files"]:
        for place in f["copies"]:
            p = Path(place)
            if not p.exists() and not p.is_absolute():
                p = folder / place
            if not p.exists():                      # the session folder was moved: look where the copy would be now
                moved = folder / "cards" / f["node"] / f["name"]
                p = moved if place == f["copies"][0] and moved.exists() else p
            state = "missing"
            if p.exists():
                state = "size differs" if p.stat().st_size != f["size"] else (
                    "ok" if sha256_file(p) == f["sha256"] else "CONTENT DIFFERS")
            rows.append({"node": f["node"], "name": f["name"], "copy": str(p), "size": f["size"], "state": state,
                         "ok": state == "ok"})
            if progress:
                progress(f["node"], f["name"], state)
    return pd.DataFrame(rows, columns=["node", "name", "copy", "size", "state", "ok"])


def copy_to(folder, place, progress=None):
    """Add a checked copy of every offloaded file in another place: ``<place>/<session>/cards/<logger>/``.

    For the external drive plugged in afterwards, or a folder that a cloud service keeps in step (the
    copy is checked where it lands on this computer; what the service then does with it is not seen from
    here). Files that already have a sound copy there are left alone. Returns the offload table.
    """
    import pandas as pd

    folder = Path(folder)
    manifest, rows = _load(folder), []
    for entry in manifest["files"]:
        dest = Path(place) / folder.name / "cards" / entry["node"] / entry["name"]
        known = [k for k, p in enumerate(entry["copies"]) if Path(p) == dest]
        if known and entry["copies_ok"][known[0]] and dest.exists() and dest.stat().st_size == entry["size"]:
            rows.append({**entry, "fetched": False})
            continue
        source = next((Path(p) for p, ok in zip(entry["copies"], entry["copies_ok"]) if ok and Path(p).exists()), None)
        if source is None:
            rows.append({**entry, "fetched": False})
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        ok = sha256_file(dest) == entry["sha256"]
        for k in sorted(known, reverse=True):
            for key in ("copies", "copies_ok", "disks"):
                if key in entry:
                    del entry[key][k]
        entry.setdefault("disks", [disk_id(p) for p in entry["copies"]])
        entry["copies"].append(str(dest))
        entry["copies_ok"].append(ok)
        entry["disks"].append(disk_id(dest))
        if progress:
            progress(entry["node"], entry["name"], "ok" if ok else "CONTENT DIFFERS")
        rows.append({**entry, "fetched": True})
    _save(folder, manifest)
    return _table(pd.DataFrame(rows))


def certify(folder, who: str, min_disks: int = 2, note: str = "") -> dict:
    """A person puts their name to the copies: every offloaded file has sound copies on at least
    ``min_disks`` disks, read again now.

    Returns ``{"certified": True, ...}`` and writes the certification into ``offload.json``, or
    ``{"certified": False, "short": [...]}`` naming the files that fall short, and writes nothing. The
    disks are told apart by volume (see the module text): the name on record is what says they are
    separate drives.
    """
    if not str(who).strip():
        raise ValueError("certify needs the name of the person who checked the copies")
    folder = Path(folder)
    manifest = _load(folder)
    checked = verify(folder)
    good = {(r.node, r.name, r.copy) for r in checked.itertuples() if r.ok}
    short, disks = [], set()
    for entry in manifest["files"]:
        on = {disk_id(p) for p in entry["copies"] if (entry["node"], entry["name"], str(p)) in good}
        disks |= on
        if len(on) < min_disks:
            short.append({"node": entry["node"], "name": entry["name"], "sound_copies": sum((entry["node"], entry["name"], str(p)) in good
                                                                                           for p in entry["copies"]), "disks": len(on)})
    if short or not manifest["files"]:
        return {"certified": False, "short": short, "why": "nothing offloaded yet" if not manifest["files"] else
                f"{len(short)} files have sound copies on fewer than {min_disks} disks"}
    manifest["certified"] = {"who": str(who).strip(), "utc": time.time(), "min_disks": min_disks, "disks": sorted(disks),
                             "files": len(manifest["files"]), "note": note,
                             "statement": f"{str(who).strip()} confirms that every file listed here has sound copies on "
                                          f"{min_disks} or more separate disks"}
    _save(folder, manifest)
    return {"certified": True, **manifest["certified"]}


def missing(rig, folder, pattern: str = "run_") -> list[dict]:
    """Files on the loggers that are not yet safely in the session folder (not entered, another size, or a
    copy that failed its check)."""
    have = {(f["node"], f["name"]): f for f in _load(Path(folder))["files"]}
    out = []
    for node in rig.remote_nodes():
        for info in rig.list_files(node):
            if not info["name"].startswith(pattern):
                continue
            entry = have.get((node, info["name"]))
            if not entry or entry["size"] != info["size"] or not all(entry["copies_ok"]):
                out.append({"node": node, **info, "why": "not offloaded" if not entry else "copy differs or failed its check"})
    return out


def erase_verified(rig, folder, min_copies: int = 2, confirm: str = "", pattern: str = "run_",
                   require_certified: bool = True) -> list[dict]:
    """Delete from the loggers the files of which at least ``min_copies`` sound copies exist *now*, on as
    many separate disks, and which a person has certified (``certify``) since they were copied.

    Every copy is read again first. Nothing is deleted unless ``confirm="ERASE"``; without it the call
    returns what it would delete and why not. Files of a run that is still recording are left alone by the node.
    """
    from .protocol import Msg

    folder = Path(folder)
    checked = verify(folder)
    good = checked[checked.ok].groupby(["node", "name"]).size() if len(checked) else {}
    manifest = _load(folder)
    sizes = {(f["node"], f["name"]): f["size"] for f in manifest["files"]}
    certified_utc = (manifest.get("certified") or {}).get("utc", 0.0)
    ok_paths = {(r.node, r.name): set() for r in checked.itertuples()}
    for r in checked.itertuples():
        if r.ok:
            ok_paths[(r.node, r.name)].add(disk_id(r.copy))
    copied = {(f["node"], f["name"]): f["copied_utc"] for f in manifest["files"]}
    out = []
    for node in rig.remote_nodes():
        for info in rig.list_files(node):
            key = (node, info["name"])
            if not info["name"].startswith(pattern):
                continue
            copies = int(good.get(key, 0)) if len(checked) else 0
            row = {"node": node, "name": info["name"], "size": info["size"], "sound_copies": copies,
                   "disks": len(ok_paths.get(key, ())), "deleted": False}
            why = ("not offloaded" if key not in sizes else "size on the logger differs from the copy" if sizes[key] != info["size"]
                   else f"{copies} sound copies, {min_copies} needed" if copies < min_copies
                   else f"copies on {row['disks']} disk, {min_copies} needed" if row["disks"] < min_copies
                   else "not certified since it was copied (offload.certify)" if require_certified and certified_utc < copied.get(key, 0)
                   else "")
            row["why_not"] = why
            if not why:
                row["would_delete"] = True
                if confirm == "ERASE":
                    rig.bus.request(rig.addresses[node], Msg.FILE_DELETE, info["name"].encode("utf-8"))
                    row["deleted"] = True
            else:
                row["would_delete"] = False
            out.append(row)
    return out
