# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Power sources, loads and ground connections of a rig, from the configuration.

The optional ``power`` section of a configuration has three parts::

    "power": {
      "sources": {"rail_5v": {"type": "dc", "volts": 5.0, "rating_a": 3.0,
                              "earthed": false, "behind": "ups", "basis": "..."}},
      "loads":   {"teensy_a": {"source": "rail_5v", "into": "VIN", "fuse_a": 0.5,
                               "typical_a": 0.15, "peak_a": 0.3, "basis": "..."}},
      "grounds": [{"between": ["teensy_a", "test_pc"], "at": "sensor mounts",
                   "state": "open", "basis": "..."}]
    }

A source is fed from the mains, from a battery, or from another source
(``behind``). A load takes its supply from one source; its name is a node, a
device, or any other name (a network switch, a light). ``grounds`` lists the
connections between grounds that are not the supply wiring itself, each either
``joined`` or deliberately ``open``.

Nothing here talks to hardware: the functions check the section, add up the
currents and look for ground loops, so that the plan can be read and tested
before anything is wired.
"""
from __future__ import annotations

EARTH = "earth"
SOURCE_TYPES = ("ac", "dc", "battery")
GROUND_STATES = ("joined", "open")


def section(cfg: dict) -> dict:
    p = cfg.get("power") or {}
    return {"sources": p.get("sources", {}), "loads": p.get("loads", {}), "grounds": p.get("grounds", [])}


def _chain(sources: dict, source_id: str) -> list[str]:
    """The source and everything it sits behind, nearest first; stops at a repeat."""
    seen: list[str] = []
    cur = source_id
    while cur in sources and cur not in seen:
        seen.append(cur)
        cur = sources[cur].get("behind")
    return seen


def validate_power(cfg: dict) -> list[str]:
    """Problems in the ``power`` section; an empty list when it is consistent or absent."""
    p = section(cfg)
    sources, loads = p["sources"], p["loads"]
    problems: list[str] = []
    for sid, s in sources.items():
        if s.get("type") not in SOURCE_TYPES:
            problems.append(f"power source '{sid}': type must be one of {', '.join(SOURCE_TYPES)}")
        behind = s.get("behind")
        if behind is not None and behind not in sources:
            problems.append(f"power source '{sid}': is behind unknown source '{behind}'")
        cur, steps = behind, 0
        while cur in sources and steps <= len(sources):
            if cur == sid:
                problems.append(f"power source '{sid}': is behind itself")
                break
            cur, steps = sources[cur].get("behind"), steps + 1
    for lid, load in loads.items():
        src = load.get("source")
        if src not in sources:
            problems.append(f"power load '{lid}': unknown source '{src}'")
        peak, fuse = load.get("peak_a"), load.get("fuse_a")
        typical = load.get("typical_a")
        if peak is not None and typical is not None and typical > peak:
            problems.append(f"power load '{lid}': typical current {typical} A is above its peak {peak} A")
        if peak is not None and fuse is not None and fuse < peak:
            problems.append(f"power load '{lid}': fuse {fuse} A is below its peak current {peak} A")
    if not problems:
        for row in budget(cfg):
            if row["rating_a"] is not None and row["peak_a"] > row["rating_a"]:
                problems.append(f"power source '{row['source']}': loads add up to {row['peak_a']:.2f} A peak, "
                                f"above its rating of {row['rating_a']} A")
    for i, g in enumerate(p["grounds"]):
        between = g.get("between", [])
        if len(between) != 2 or between[0] == between[1]:
            problems.append(f"power ground {i + 1}: 'between' needs two different names")
        if g.get("state") not in GROUND_STATES:
            problems.append(f"power ground {i + 1}: state must be one of {', '.join(GROUND_STATES)}")
    return problems


def budget(cfg: dict) -> list[dict]:
    """One row per source: the typical and peak current of its own loads against its rating.

    Loads of a source further down the chain are not added to the source it is
    behind, because the two are usually at different voltages.
    """
    p = section(cfg)
    rows = []
    for sid, s in p["sources"].items():
        mine = [l for l in p["loads"].values() if l.get("source") == sid]
        unknown = sum(1 for l in mine if l.get("peak_a") is None)
        rows.append({
            "source": sid,
            "volts": s.get("volts"),
            "rating_a": s.get("rating_a"),
            "loads": len(mine),
            "typical_a": round(sum(l.get("typical_a") or 0.0 for l in mine), 4),
            "peak_a": round(sum(l.get("peak_a") or 0.0 for l in mine), 4),
            "loads_without_current": unknown,
            "behind": s.get("behind"),
        })
    return rows


def load_table(cfg: dict) -> list[dict]:
    """One row per load, with the chain of sources behind it."""
    p = section(cfg)
    rows = []
    for lid, load in p["loads"].items():
        chain = _chain(p["sources"], load.get("source"))
        rows.append({
            "load": lid,
            "source": load.get("source"),
            "into": load.get("into", ""),
            "fuse_a": load.get("fuse_a"),
            "typical_a": load.get("typical_a"),
            "peak_a": load.get("peak_a"),
            "fed_through": " < ".join(chain),
            "earthed_source": any(p["sources"][s].get("earthed") for s in chain[:1]),
            "basis": load.get("basis", ""),
        })
    return rows


def ground_edges(cfg: dict) -> list[tuple[str, str, str]]:
    """Every ground connection as (a, b, where): supply wiring, earthed sources, joined entries.

    A load shares ground with its source. A source whose output is earthed is
    joined to ``earth``. A source behind another does not pass its ground on
    by that alone (a supply's output is isolated from its input unless
    ``earthed`` says otherwise).
    """
    p = section(cfg)
    edges: list[tuple[str, str, str]] = []
    for sid, s in p["sources"].items():
        if s.get("earthed"):
            edges.append((sid, EARTH, f"{sid} is earthed"))
    for lid, load in p["loads"].items():
        if load.get("source") in p["sources"] and lid != load["source"]:
            edges.append((lid, load["source"], f"supply of {lid}"))
    for g in p["grounds"]:
        if g.get("state") == "joined" and len(g.get("between", [])) == 2:
            a, b = g["between"]
            edges.append((a, b, g.get("at", "")))
    return edges


def ground_loops(cfg: dict) -> list[dict]:
    """Ground loops in the plan: each connection that closes a ring, with the ring it closes.

    The connections are taken in order; one that joins two names already
    joined by earlier connections closes a loop. The result names that
    connection and the path it runs in parallel with. An empty list means the
    grounds form a tree.
    """
    adj: dict[str, list[tuple[str, str]]] = {}
    loops: list[dict] = []

    def path(a: str, b: str) -> list[str] | None:
        stack, seen = [(a, [a])], {a}
        while stack:
            cur, route = stack.pop()
            if cur == b:
                return route
            for nxt, _ in adj.get(cur, []):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append((nxt, route + [nxt]))
        return None

    for a, b, where in ground_edges(cfg):
        route = path(a, b)
        if route is not None:
            loops.append({"closed_by": [a, b], "at": where, "through": route})
        adj.setdefault(a, []).append((b, where))
        adj.setdefault(b, []).append((a, where))
    return loops


def ground_groups(cfg: dict) -> list[dict]:
    """The sets of names whose grounds are joined, and whether each set reaches earth."""
    adj: dict[str, set[str]] = {}
    for a, b, _ in ground_edges(cfg):
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    p = section(cfg)
    for name in list(p["sources"]) + list(p["loads"]):
        adj.setdefault(name, set())
    seen: set[str] = set()
    groups = []
    for start in sorted(adj):
        if start in seen or start == EARTH:
            continue
        stack, members = [start], set()
        while stack:
            cur = stack.pop()
            if cur in members:
                continue
            members.add(cur)
            if cur != EARTH:  # earth marks a group as earthed; it does not merge two groups
                stack.extend(adj.get(cur, ()))
        seen |= members
        groups.append({"members": sorted(members - {EARTH}), "earthed": EARTH in members})
    return groups


def open_grounds(cfg: dict) -> list[dict]:
    """The connections that must stay open, for a checklist.

    ``would_close_loop`` is true when the two names are already joined by another
    path, so that closing this connection too would make a ground loop.
    """
    adj: dict[str, set[str]] = {}
    for a, b, _ in ground_edges(cfg):
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)

    def joined(a: str, b: str) -> bool:
        stack, seen = [a], {a}
        while stack:
            cur = stack.pop()
            if cur == b:
                return True
            for nxt in adj.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    rows = []
    for g in section(cfg)["grounds"]:
        if g.get("state") == "open" and len(g.get("between", [])) == 2:
            a, b = g["between"]
            rows.append({"between": [a, b], "at": g.get("at", ""), "basis": g.get("basis", ""),
                         "would_close_loop": joined(a, b)})
    return rows


def report_text(cfg: dict) -> str:
    """The power plan as plain text: budget, loads, ground groups, loops and open connections."""
    if not cfg.get("power"):
        return "This configuration has no power section."
    out = ["Power sources"]
    for r in budget(cfg):
        rating = "no rating" if r["rating_a"] is None else f"rated {r['rating_a']} A"
        behind = f", behind {r['behind']}" if r["behind"] else ""
        missing = f", {r['loads_without_current']} load(s) without a current" if r["loads_without_current"] else ""
        out.append(f"  {r['source']}: {r['volts']} V, {rating}{behind}; {r['loads']} load(s), "
                   f"{r['typical_a']:.2f} A typical, {r['peak_a']:.2f} A peak{missing}")
    out.append("Loads")
    for r in load_table(cfg):
        fuse = "no fuse" if r["fuse_a"] is None else f"fuse {r['fuse_a']} A"
        into = f" into {r['into']}" if r["into"] else ""
        out.append(f"  {r['load']}: from {r['source']}{into}, {fuse}")
    out.append("Grounds joined together")
    for g in ground_groups(cfg):
        out.append(f"  {', '.join(g['members'])}: {'earthed' if g['earthed'] else 'not earthed'}")
    loops = ground_loops(cfg)
    out.append("Ground loops" if loops else "Ground loops: none")
    for lp in loops:
        out.append(f"  {lp['closed_by'][0]} - {lp['closed_by'][1]} ({lp['at']}) closes a ring through "
                   f"{' - '.join(lp['through'])}")
    rows = open_grounds(cfg)
    if rows:
        out.append("Connections to keep open")
        for r in rows:
            warn = " (closing it would make a ground loop)" if r["would_close_loop"] else ""
            out.append(f"  {r['between'][0]} - {r['between'][1]} at {r['at']}{warn}")
    problems = validate_power(cfg)
    if problems:
        out.append("Problems")
        out += [f"  {p}" for p in problems]
    return "\n".join(out)
