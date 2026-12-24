# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Pictures of the rig as its configuration describes it, and one page that holds them all.

``power_svg``        supplies and what each feeds, as a tree, with fuses and currents
``ground_svg``       which grounds are joined, where they meet earth, what must stay open
``line_svg``         the stations of an RS485 link in cable order, with addresses and termination
``rewiring_table``   what moves between two configurations, wire by wire
``views_page``       one HTML page with these, the overview, the pin maps and the wiring list
``save_views``       write that page to a file

Everything is drawn from the configuration alone, so a page can be made again at any time from a
session's frozen ``config.json``: it shows what was expected, not what was measured.

From a terminal in ``host/``::

    python -m rigkit.views laptop/configs/bench_example.json rig.html
    python -m rigkit.views new.json changes.html --against old.json
"""

from __future__ import annotations

from html import escape
from pathlib import Path

from . import config as cfgmod
from . import power
from .diagram import INK, MUTED, PANEL, _svg, _text, _wrap, overview_svg, pinmap_svg, wiring_table
from .library import Library

SUPPLY_COLORS = {"ac": "#c2410c", "dc": "#1d4ed8", "battery": "#1f8a7d"}
EARTH_COLOR, OPEN_COLOR, BAD = "#1f8a7d", "#b42318", "#b42318"


def _amps(value) -> str:
    return "?" if value is None else f"{value:g}"


def _head(cfg: dict, what: str) -> list[str]:
    return [_text(20, 24, f"{cfg['experiment']['name']}: {what}", 15, "bold"),
            _text(20, 40, f"configuration {cfgmod.config_hash(cfg)[:12]} \u00b7 drawn from the configuration, not measured",
                  10.5, fill=MUTED)]


def _empty(cfg: dict, what: str, message: str) -> str:
    return _svg(560, 90, _head(cfg, what) + [_text(20, 68, message, 11.5, fill=MUTED)])


# ---------------------------------------------------------------------------
# Power tree
# ---------------------------------------------------------------------------

def power_svg(cfg: dict, box_w: int = 196, gap: int = 84) -> str:
    """Supplies and loads as a tree, left to right: what sits behind what, and what each feeds."""
    p = power.section(cfg)
    sources, loads = p["sources"], p["loads"]
    if not sources:
        return _empty(cfg, "power", "This configuration has no power section.")
    budget = {r["source"]: r for r in power.budget(cfg)}
    children: dict[str, list[tuple[str, str]]] = {s: [] for s in sources}
    roots = []
    for sid, s in sources.items():
        (children[s["behind"]] if s.get("behind") in sources else roots).append(("source", sid))
    for lid, load in loads.items():
        if load.get("source") in sources:
            children[load["source"]].append(("load", lid))
    box_h, row_h, top = 56, 68, 62
    place: dict[tuple[str, str], tuple[int, float]] = {}
    next_row = [0]

    def lay(item: tuple[str, str], depth: int, seen: frozenset) -> float:
        kind, name = item
        kids = [k for k in children.get(name, [])] if kind == "source" and name not in seen else []
        if not kids:
            y = next_row[0]
            next_row[0] += 1
        else:
            ys = [lay(k, depth + 1, seen | {name}) for k in kids]
            y = sum(ys) / len(ys)
        place[item] = (depth, y)
        return y

    for r in roots:
        lay(r, 0, frozenset())
    depth_max = max(d for d, _ in place.values())
    width = 40 + (depth_max + 1) * box_w + depth_max * gap
    height = top + next_row[0] * row_h + 46
    body = _head(cfg, "power")

    def xy(item):
        d, y = place[item]
        return 20 + d * (box_w + gap), top + y * row_h

    for item, (d, _) in place.items():
        kind, name = item
        if kind != "source":
            continue
        x, y = xy(item)
        col = SUPPLY_COLORS.get(sources[name].get("type"), "#52606d")
        for kid in children[name]:
            if kid not in place:
                continue
            kx, ky = xy(kid)
            mid = x + box_w + gap / 2
            body.append(f"<path d='M{x + box_w} {y + box_h / 2:.1f} H{mid:.1f} V{ky + box_h / 2:.1f} H{kx}' "
                        f"fill='none' stroke='{col}' stroke-width='2'/>")
            fuse = loads[kid[1]].get("fuse_a") if kid[0] == "load" else None
            if fuse is not None:
                body.append(f"<rect x='{mid + 4:.1f}' y='{ky + box_h / 2 - 8:.1f}' width='{gap / 2 - 8:.1f}' height='16' rx='3' "
                            f"fill='#ffffff' stroke='{col}'/>")
                body.append(_text(mid + gap / 4, ky + box_h / 2 + 3.5, f"{fuse:g} A", 9, anchor="middle"))
    for item in place:
        kind, name = item
        x, y = xy(item)
        if kind == "source":
            s, b = sources[name], budget[name]
            over = b["rating_a"] is not None and b["peak_a"] > b["rating_a"]
            col = SUPPLY_COLORS.get(s.get("type"), "#52606d")
            body.append(f"<rect x='{x}' y='{y}' width='{box_w}' height='{box_h}' rx='8' fill='{PANEL}' "
                        f"stroke='{BAD if over else col}' stroke-width='{2.5 if over else 1.5}'/>")
            body.append(f"<rect x='{x}' y='{y}' width='5' height='{box_h}' fill='{col}'/>")
            body.append(_text(x + 12, y + 17, name, 12, "bold"))
            volts = "" if s.get("volts") is None else f"{s['volts']:g} V "
            rating = "" if s.get("rating_a") is None else f" · {s['rating_a']:g} A"
            body.append(_text(x + 12, y + 32, f"{volts}{str(s.get('type', '')).upper()}{rating}", 10.5))
            earth = "earthed" if s.get("earthed") else "not earthed"
            feeds = f" · loads {b['typical_a']:.2f} / {b['peak_a']:.2f} A" if b["loads"] else ""
            body.append(_text(x + 12, y + 47, earth + feeds, 10, fill=BAD if over else (EARTH_COLOR if s.get("earthed") else MUTED)))
        else:
            load = loads[name]
            body.append(f"<rect x='{x}' y='{y}' width='{box_w}' height='{box_h}' rx='8' fill='#ffffff' stroke='#c5ccd6'/>")
            body.append(_text(x + 12, y + 17, name, 12, "bold"))
            body.append(_text(x + 12, y + 32, _wrap(f"into {load['into']}" if load.get("into") else "", int(box_w / 5.6))[0], 10.5))
            body.append(_text(x + 12, y + 47, f"{_amps(load.get('typical_a'))} / {_amps(load.get('peak_a'))} A typical / peak", 10, fill=MUTED))
    ly = height - 22
    lx = 20
    for kind, col in SUPPLY_COLORS.items():
        body.append(f"<line x1='{lx}' y1='{ly}' x2='{lx + 26}' y2='{ly}' stroke='{col}' stroke-width='3'/>")
        body.append(_text(lx + 32, ly + 4, f"{kind.upper()} supply" if kind != "battery" else "battery", 10.5))
        lx += 130
    body.append(_text(lx, ly + 4, "boxed number on a line: fuse.  Red outline: loads above the rating.", 10.5, fill=MUTED))
    return _svg(max(width, lx + 400), height, body)


# ---------------------------------------------------------------------------
# Grounds
# ---------------------------------------------------------------------------

def ground_svg(cfg: dict, box_w: int = 200, gap: int = 26) -> str:
    """Groups of joined grounds, the earth they reach, the connections kept open, and any loop."""
    p = power.section(cfg)
    if not p["sources"] and not p["grounds"]:
        return _empty(cfg, "grounds", "This configuration has no power section.")
    opens = power.open_grounds(cfg)
    named = {n for g in p["grounds"] for n in g.get("between", [])}
    # A supply that stands alone (a UPS, the mains) says nothing here unless a ground entry names it.
    groups = [g for g in power.ground_groups(cfg)
              if len(g["members"]) > 1 or g["members"][0] not in p["sources"] or g["members"][0] in named]
    known = {m for g in groups for m in g["members"]}
    for row in opens:
        for name in row["between"]:
            if name not in known and name != power.EARTH:
                groups.append({"members": [name], "earthed": False})
                known.add(name)
    lh, top = 15, 62
    box_h = 40 + lh * max(len(g["members"]) for g in groups)
    width = 40 + len(groups) * box_w + (len(groups) - 1) * gap
    earth_y = top + box_h + 44
    body = _head(cfg, "grounds")
    centre = {}
    for i, g in enumerate(groups):
        x = 20 + i * (box_w + gap)
        for m in g["members"]:
            centre[m] = x + box_w / 2
        col = EARTH_COLOR if g["earthed"] else "#8a94a0"
        body.append(f"<rect x='{x}' y='{top}' width='{box_w}' height='{box_h}' rx='8' fill='{PANEL}' stroke='{col}' stroke-width='1.5'/>")
        body.append(_text(x + 10, top + 18, "grounds joined" if len(g["members"]) > 1 else "on its own", 11.5, "bold"))
        for j, m in enumerate(g["members"]):
            body.append(_text(x + 14, top + 36 + lh * j, m, 10.5))
        cx = x + box_w / 2
        if g["earthed"]:
            body.append(f"<line x1='{cx}' y1='{top + box_h}' x2='{cx}' y2='{earth_y}' stroke='{EARTH_COLOR}' stroke-width='2.5'/>")
        else:
            body.append(_text(cx, top + box_h + 16, "not earthed", 10.5, fill=MUTED, anchor="middle"))
    centre[power.EARTH] = None
    body.append(f"<line x1='20' y1='{earth_y}' x2='{width - 20}' y2='{earth_y}' stroke='{EARTH_COLOR}' stroke-width='4'/>")
    body.append(_text(20, earth_y + 16, "earth", 11, "bold", EARTH_COLOR))
    y = earth_y + 44
    for row in opens:
        a, b = row["between"]
        xa = centre.get(a) if centre.get(a) is not None else 30
        xb = centre.get(b) if centre.get(b) is not None else 30
        if a == power.EARTH or b == power.EARTH:
            xa, xb = (xb, xb) if a == power.EARTH else (xa, xa)
        lo, hi = min(xa, xb), max(xa, xb)
        if hi - lo < 1:
            hi = lo + 60
        body.append(f"<line x1='{lo}' y1='{y}' x2='{hi}' y2='{y}' stroke='{OPEN_COLOR}' stroke-width='2' stroke-dasharray='6 5'/>")
        for xx in (lo, hi):
            body.append(f"<line x1='{xx}' y1='{y - 6}' x2='{xx}' y2='{y + 6}' stroke='{OPEN_COLOR}' stroke-width='2'/>")
        note = "  \u2192  closing it would make a ground loop" if row["would_close_loop"] else ""
        body.append(_text(lo, y - 9, f"keep open: {a} – {b} at {row['at']}{note}", 10.5, fill=OPEN_COLOR))
        y += 34
    joined = [g for g in p["grounds"] if g.get("state") == "joined" and len(g.get("between", [])) == 2]
    if joined:
        body.append(_text(20, y + 4, "Joined on purpose (besides the supply wiring)", 11.5, "bold"))
        y += 20
        for g in joined:
            body.append(_text(28, y + 2, f"{g['between'][0]} – {g['between'][1]} at {g.get('at', '')}", 10.5))
            y += lh
        y += 10
    loops = power.ground_loops(cfg)
    body.append(_text(20, y + 6, "Ground loops: none" if not loops else f"GROUND LOOPS: {len(loops)}", 11.5, "bold",
                      MUTED if not loops else BAD))
    y += 22
    for lp in loops:
        for piece in _wrap(f"{lp['closed_by'][0]} – {lp['closed_by'][1]} ({lp['at']}) closes a ring through "
                           + " – ".join(lp["through"]), 150):
            body.append(_text(28, y + 2, piece, 10.5, fill=BAD))
            y += lh
    longest = max([len(f"keep open: {r['between'][0]} – {r['between'][1]} at {r['at']}") + 40 for r in opens] + [60])
    return _svg(max(width, 40 + longest * 5.6), y + 16, body)


# ---------------------------------------------------------------------------
# RS485 line
# ---------------------------------------------------------------------------

def line_svg(cfg: dict, link_id: str | None = None, box_w: int = 190, gap: int = 60) -> str:
    """The stations of an RS485 link in the order they are listed, which is their order along the cable."""
    links = {k: v for k, v in cfg.get("links", {}).items() if v.get("type") == "rs485"}
    if link_id is None and links:
        link_id = next(iter(links))
    if link_id not in links:
        return _empty(cfg, "control bus", "This configuration has no RS485 link.")
    link = links[link_id]
    stations = link.get("stations", [])
    chars = int(box_w / 5.8)
    texts = []
    for st in stations:
        label = cfg["nodes"].get(st["node"], {}).get("label", st["node"])
        texts.append((label, f"address {st.get('address')} · {st.get('port', '')}", _wrap(st.get("transceiver", ""), chars)))
    top, line_y = 84, 74
    box_h = 62 + 14 * max((len(t[2]) for t in texts), default=1)
    width = 40 + len(stations) * box_w + max(len(stations) - 1, 0) * gap
    col = "#c2410c"
    body = _head(cfg, f"control bus ({link.get('label') or link_id})")
    baud = f"{link['baud']:,} baud" if link.get("baud") else ""
    state = "run without termination" if link.get("terminated") is False else "termination at the stations marked"
    body.append(_text(20, 58, " \u00b7 ".join(x for x in (baud, state, "stations left to right in cable order") if x), 10.5, fill=MUTED))
    if stations:
        body.append(f"<line x1='{20 + box_w / 2}' y1='{line_y}' x2='{width - 20 - box_w / 2}' y2='{line_y}' stroke='{col}' stroke-width='4'/>")
    for i, (st, (label, addr, trans)) in enumerate(zip(stations, texts)):
        x = 20 + i * (box_w + gap)
        cx = x + box_w / 2
        end = i in (0, len(stations) - 1)
        body.append(f"<line x1='{cx}' y1='{line_y}' x2='{cx}' y2='{top}' stroke='{col}' stroke-width='2.5'/>")
        body.append(f"<circle cx='{cx}' cy='{line_y}' r='5' fill='{col}'/>")
        body.append(f"<rect x='{x}' y='{top}' width='{box_w}' height='{box_h}' rx='8' fill='{PANEL}' stroke='#c5ccd6'/>")
        body.append(_text(x + 10, top + 18, label, 12, "bold"))
        body.append(_text(x + 10, top + 33, f"{st['node']} · {addr}", 10, fill=MUTED))
        for j, piece in enumerate(trans):
            body.append(_text(x + 10, top + 48 + 14 * j, piece, 10.5))
        by = top + box_h - 20
        if st.get("termination"):
            body.append(f"<rect x='{x + 10}' y='{by}' width='70' height='15' rx='3' fill='{col}'/>")
            body.append(_text(x + 45, by + 11, "120 Ω on", 10, "bold", "#ffffff", "middle"))
        if end:
            body.append(_text(x + box_w - 10, by + 11, "end of the cable", 10, fill=MUTED, anchor="end"))
        if st.get("termination") and not end:
            body.append(_text(x + 10, top + box_h + 14, "termination away from the cable's end", 10, fill=BAD))
    return _svg(max(width, 560), top + box_h + 26, body)


# ---------------------------------------------------------------------------
# What changes between two configurations
# ---------------------------------------------------------------------------

def rewiring_table(old: dict, new: dict, lib: Library, changes_only: bool = True):
    """Wire by wire, what to do to get from ``old`` to ``new``: move, add, remove (or stay).

    A wire is one signal of one device. Devices keep their identity by their id, so a device that was
    renamed shows as one removed and one added. RS485 station settings that differ are listed too.
    """
    import pandas as pd

    def wires(cfg):
        return {(r["device"], r["signal"], r["device_pin"]): r for r in cfgmod.wiring_rows(cfg, lib)}

    before, after = wires(old), wires(new)
    rows = []
    for key in sorted(set(before) | set(after), key=lambda k: tuple(str(x) for x in k)):
        a, b = before.get(key), after.get(key)
        where_a = f"{a['node']} pin {a['node_pin']}" if a else ""
        where_b = f"{b['node']} pin {b['node_pin']}" if b else ""
        action = "add" if a is None else "remove" if b is None else "stay" if where_a == where_b else "move"
        rows.append({"action": action, "device": key[0], "signal": key[1], "device_pin": key[2], "from": where_a, "to": where_b,
                     "bus": (b or a).get("bus", ""), "components": (b or a).get("components", "")})
    for link_id in sorted(set(old.get("links", {})) | set(new.get("links", {}))):
        sa = {s["node"]: s for s in old.get("links", {}).get(link_id, {}).get("stations", [])}
        sb = {s["node"]: s for s in new.get("links", {}).get(link_id, {}).get("stations", [])}
        for node in sorted(set(sa) | set(sb)):
            for field in ("termination", "transceiver", "address", "port", "ip"):
                va, vb = sa.get(node, {}).get(field), sb.get(node, {}).get(field)
                if va != vb:
                    rows.append({"action": "set", "device": f"{link_id} station {node}", "signal": field, "device_pin": "",
                                 "from": "" if va is None else str(va), "to": "" if vb is None else str(vb), "bus": link_id, "components": ""})
        order_a, order_b = [s for s in sa if s in sb], [s for s in sb if s in sa]
        if order_a != order_b:
            rows.append({"action": "set", "device": f"{link_id} cable", "signal": "station order", "device_pin": "",
                         "from": ", ".join(order_a), "to": ", ".join(order_b), "bus": link_id, "components": ""})
    frame = pd.DataFrame(rows, columns=["action", "device", "signal", "device_pin", "from", "to", "bus", "components"])
    if changes_only:
        frame = frame[frame["action"] != "stay"]
    rank = {"remove": 0, "move": 1, "add": 2, "set": 3, "stay": 4}
    frame = frame.assign(_r=frame["action"].map(rank)).sort_values(["_r", "from", "to", "device", "signal"]).drop(columns="_r")
    frame.insert(len(frame.columns), "checked", "\u2610")
    return frame.reset_index(drop=True)


# ---------------------------------------------------------------------------
# One page
# ---------------------------------------------------------------------------

def inline(svg: str) -> str:
    """An SVG for use inside an HTML page: without the namespace address, which HTML does not need,
    so that the page holds no outside address at all."""
    return svg.replace(" xmlns='http://www.w3.org/2000/svg'", "")


def views_page(cfg: dict, lib: Library | None = None, title: str | None = None, old: dict | None = None) -> str:
    """One HTML page, with no outside resources, holding every drawing and list for a configuration.

    With ``old``, a first section lists what changes from that configuration to this one."""
    import pandas as pd

    from . import report

    lib = lib or Library()
    card = lambda inner: f'<div class="card" style="overflow-x:auto">{inner}</div>'      # noqa: E731
    name = cfg.get("experiment", {}).get("name", "")
    sections = []
    problems = cfgmod.validate(cfg, lib)
    if problems:
        sections.append(("Problems in this configuration", card("<ul>" + "".join(f"<li>{escape(p)}</li>" for p in problems) + "</ul>")))
    if old is not None:
        changes = rewiring_table(old, cfg, lib)
        note = (f'<p class="sub">From configuration {cfgmod.config_hash(old)[:12]} ({escape(old.get("experiment", {}).get("name", ""))}) '
                f'to {cfgmod.config_hash(cfg)[:12]}. Remove first, then move, then add.</p>')
        sections.append(("What changes", card(note + report.table_html(changes))))
    sections.append(("Overview", card(overview_svg(cfg, lib))))
    for link_id, link in cfg.get("links", {}).items():
        if link.get("type") == "rs485":
            sections.append((f"Control bus: {link.get('label') or link_id}", card(line_svg(cfg, link_id))))
    if cfg.get("power"):
        loads = pd.DataFrame(power.load_table(cfg))
        sections.append(("Power", card(power_svg(cfg)) + card(report.table_html(loads, {
            "load": "Load", "source": "From", "into": "Into", "fuse_a": "Fuse (A)", "typical_a": "Typical (A)",
            "peak_a": "Peak (A)", "fed_through": "Fed through", "basis": "Basis"}))))
        opens = pd.DataFrame([{"a": r["between"][0], "b": r["between"][1], "at": r["at"], "basis": r["basis"],
                               "loop": r["would_close_loop"]} for r in power.open_grounds(cfg)],
                             columns=["a", "b", "at", "basis", "loop"])
        sections.append(("Grounds", card(ground_svg(cfg)) + card(report.table_html(opens, {
            "a": "Keep open between", "b": "and", "at": "At", "basis": "How", "loop": "Closing it makes a loop"}))))
    for node, spec in cfg.get("nodes", {}).items():
        used = any(r["node"] == node for r in cfgmod.wiring_rows(cfg, lib, node))
        if not used or lib.board(spec["board"]).get("open_ports"):
            continue
        table = wiring_table(cfg, lib, node).drop(columns=["node", "part"])
        sections.append((f"Pins: {spec.get('label', node)}", card(pinmap_svg(cfg, lib, node)) + card(report.table_html(table))))
    if cfg.get("frames"):
        try:
            from . import frames

            sections.append(("Placement", card(frames.layout_svg(cfg, lib)) + card(report.table_html(frames.placement_table(cfg)))))
        except Exception as exc:  # a drawing that cannot be made must not cost the page
            sections.append(("Placement", card(f"<p>Not drawn: {escape(str(exc))}</p>")))
    undecided = [{"entry": path, "basis": basis} for path, basis in _basis_notes(cfg) if "assumed" in basis or "not " in basis]
    if undecided:
        sections.append(("Still assumed or not decided", card(report.table_html(pd.DataFrame(undecided), {"entry": "Entry", "basis": "Basis"}))))
    subtitle = (f"Configuration {cfgmod.config_hash(cfg)[:12]}. Drawn from the configuration file: "
                "it shows the rig as planned, not as measured.")
    return report.page(title or f"{name}: the rig as configured", [(h, inline(c)) for h, c in sections], subtitle=subtitle)


def _basis_notes(cfg: dict, prefix: str = "") -> list[tuple[str, str]]:
    out = []
    if isinstance(cfg, dict):
        for key, value in cfg.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if key == "basis" and isinstance(value, str):
                out.append((prefix, value))
            else:
                out += _basis_notes(value, path)
    elif isinstance(cfg, list):
        for i, value in enumerate(cfg):
            out += _basis_notes(value, f"{prefix}[{i}]")
    return out


def save_views(cfg: dict, path, lib: Library | None = None, title: str | None = None, old: dict | None = None) -> Path:
    path = Path(path)
    path.write_text(views_page(cfg, lib, title, old), encoding="utf-8")
    return path


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m rigkit.views", description="Draw a configuration as one HTML page.")
    ap.add_argument("config", help="configuration file (a session's config.json works)")
    ap.add_argument("out", help="HTML file to write")
    ap.add_argument("--against", help="an earlier configuration: adds the list of what changes")
    args = ap.parse_args(argv)
    cfg = cfgmod.load(args.config)
    old = cfgmod.load(args.against) if args.against else None
    print(save_views(cfg, args.out, old=old))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
