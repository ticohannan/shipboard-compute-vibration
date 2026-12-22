# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Connection drawings generated from the configuration, as SVG text.

``overview_svg``  one picture of the whole rig: computers, links, sensors per bus
``pinmap_svg``    one board header with every used pin labelled, for checking wiring
``wiring_table``  the pin-by-pin wiring list as a DataFrame

In a notebook: ``from IPython.display import SVG; SVG(overview_svg(cfg, lib))``.
"""

from __future__ import annotations

import textwrap
from html import escape

from . import config as cfgmod
from .library import Library

FONT = "font-family='Segoe UI, Helvetica, Arial, sans-serif'"
COLORS = {"i2c": "#1f8a7d", "spi": "#d1495b", "i2s": "#7b5ea7", "uart": "#3a6ea5", "onewire": "#b7791f",
          "rs485": "#c2410c", "ethernet": "#1d4ed8", "usb": "#4b5563", "pin": "#52606d", "sdio": "#52606d"}
INK, MUTED, PAPER, PANEL = "#1b1f24", "#5b6570", "#ffffff", "#f3f5f8"


def _color(kind: str) -> str:
    return COLORS.get(kind, "#52606d")


def _text(x, y, s, size=11, weight="normal", fill=INK, anchor="start") -> str:
    return (f"<text x='{x:.1f}' y='{y:.1f}' font-size='{size}' font-weight='{weight}' fill='{fill}' "
            f"text-anchor='{anchor}' {FONT}>{escape(str(s))}</text>")


def _wrap(s: str, width: int) -> list[str]:
    return textwrap.wrap(str(s), width) or [""]


def _svg(width: float, height: float, body: list[str]) -> str:
    return (f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {width:.0f} {height:.0f}' "
            f"width='{width:.0f}' height='{height:.0f}' style='max-width:100%;height:auto'>"
            f"<rect width='100%' height='100%' fill='{PAPER}'/>" + "".join(body) + "</svg>")


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------

def _node_lines(cfg: dict, lib: Library, node: str, chars: int) -> list[tuple[str, str, str]]:
    """Lines inside a node box as (style, text, colour-kind)."""
    lines: list[tuple[str, str, str]] = []
    for bus_id, bus in cfg["buses"].items():
        if bus["node"] != node:
            continue
        lines.append(("bus", bus.get("label") or f"{bus['type']} {bus.get('port', '')}", bus["type"]))
        members = [d for d, dev in cfg["devices"].items() if dev.get("bus") == bus_id]
        for d in members or ["(no device)"]:
            part = lib.part(cfg["devices"][d]["part"])["name"].split(" (")[0] if d in cfg["devices"] else ""
            for i, piece in enumerate(_wrap(f"{d}: {part}" if part else d, chars - 2)):
                lines.append(("dev" if i == 0 else "cont", piece, bus["type"]))
    direct = [d for d, dev in cfg["devices"].items() if not dev.get("bus") and dev.get("node") == node]
    if direct:
        lines.append(("bus", "Direct pins", "pin"))
        for d in direct:
            part = lib.part(cfg["devices"][d]["part"])["name"].split(" (")[0]
            pins = ", ".join(f"{s} {p}" for s, p in cfg["devices"][d].get("pins", {}).items())
            for i, piece in enumerate(_wrap(f"{d}: {part} [{pins}]", chars - 2)):
                lines.append(("dev" if i == 0 else "cont", piece, "pin"))
    return lines


def overview_svg(cfg: dict, lib: Library, box_w: int = 218, gap: int = 18) -> str:
    """Whole-rig picture: one box per node, one horizontal line per link."""
    chars = int(box_w / 6.1)
    nodes = list(cfg["nodes"])
    links = list(cfg.get("links", {}).items())
    margin, top, lh = 20, 50, 15
    content = {}
    for n in nodes:
        node = cfg["nodes"][n]
        role = _wrap(node.get("role", ""), chars) if node.get("role") else []
        content[n] = (role, _node_lines(cfg, lib, n, chars))
    heights = {n: 46 + lh * len(r) + (8 if r else 0) + sum(19 if st == "bus" else lh for st, _, _ in ls) + 10
               for n, (r, ls) in content.items()}
    box_h = max(heights.values())
    gutter = 150  # left column for link names, clear of every stub
    width = 2 * margin + gutter + len(nodes) * box_w + (len(nodes) - 1) * gap
    link_y0 = top + box_h + 48
    link_gap = 62
    height = link_y0 + link_gap * max(len(links) - 1, 0) + 62
    problems = cfgmod.validate(cfg, lib)

    body = [_text(margin, 24, f"{cfg['experiment']['name']}: connections", 15, "bold"),
            _text(margin, 40, f"configuration {cfgmod.config_hash(cfg)[:12]}"
                  + ("   all checks pass" if not problems else f"   {len(problems)} PROBLEM(S), see validate()"),
                  10.5, fill=MUTED if not problems else "#b42318")]
    xs = {}
    for i, n in enumerate(nodes):
        x = margin + gutter + i * (box_w + gap)
        xs[n] = x
        node = cfg["nodes"][n]
        role, lines = content[n]
        body.append(f"<rect x='{x}' y='{top}' width='{box_w}' height='{box_h}' rx='8' fill='{PANEL}' stroke='#c5ccd6'/>")
        body.append(_text(x + 10, top + 20, node.get("label", n), 12.5, "bold"))
        body.append(_text(x + 10, top + 35, f"{n} · {lib.board(node['board'])['name']}", 10, fill=MUTED))
        y = top + 46
        for piece in role:
            y += lh
            body.append(_text(x + 10, y - 4, piece, 10.5, fill=MUTED))
        y += 8 if role else 0
        for style, s, kind in lines:
            if style == "bus":
                y += 19
                body.append(f"<rect x='{x + 8}' y='{y - 13}' width='{box_w - 16}' height='16' rx='3' "
                            f"fill='{_color(kind)}' fill-opacity='0.16'/>")
                body.append(f"<rect x='{x + 8}' y='{y - 13}' width='4' height='16' fill='{_color(kind)}'/>")
                body.append(_text(x + 17, y - 1, s, 10.5, "bold"))
            else:
                y += lh
                body.append(_text(x + (17 if style == "dev" else 25), y - 3, s, 10.5))

    for k, (link_id, link) in enumerate(links):
        y = link_y0 + k * link_gap
        col = _color(link["type"])
        members = [st["node"] for st in link["stations"] if st["node"] in xs]
        if not members:
            continue
        frac = 0.56 - 0.44 * (k / max(len(links) - 1, 1)) if len(links) > 1 else 0.3
        px = {n: xs[n] + box_w * frac for n in members}
        x_max = max(px.values())
        body.append(f"<line x1='{margin}' y1='{y}' x2='{max(x_max + 20, margin + 40):.1f}' y2='{y}' stroke='{col}' stroke-width='3'/>")
        name = _wrap(link.get("label") or link_id, 24) + ([f"{link['baud']:,} baud"] if link.get("baud") else [])
        for j, piece in enumerate(name):
            body.append(_text(margin, y - 8 - 13 * (len(name) - 1 - j), piece, 11, "bold", col))
        for st in link["stations"]:
            n = st["node"]
            if n not in px:
                continue
            body.append(f"<line x1='{px[n]:.1f}' y1='{top + box_h}' x2='{px[n]:.1f}' y2='{y}' stroke='{col}' stroke-width='2'/>")
            body.append(f"<circle cx='{px[n]:.1f}' cy='{y}' r='4.5' fill='{col}'/>")
            if link["type"] == "ethernet":
                body.append(_text(px[n] + 8, y + 15, st.get("ip", ""), 10.5))
            else:
                body.append(_text(px[n] + 8, y + 15, f"addr {st.get('address')} · {st.get('port', '')}", 10.5))
                if st.get("termination"):
                    body.append(f"<rect x='{px[n] + 8:.1f}' y='{y + 20}' width='86' height='15' rx='3' fill='{col}'/>")
                    body.append(_text(px[n] + 51, y + 31, "120 Ω end", 10, "bold", "#ffffff", "middle"))
    return _svg(width, height, body)


# ---------------------------------------------------------------------------
# Pin map
# ---------------------------------------------------------------------------

def pin_usage(cfg: dict, lib: Library, node: str) -> dict[str, dict]:
    """Header pin -> {"label", "kind", "conflict"} for every used pin of a node."""
    usage: dict[str, dict] = {}
    by_pin: dict[str, list[dict]] = {}
    for c in cfgmod.pin_claims(cfg, lib):
        if c["node"] == node:
            by_pin.setdefault(c["pin"], []).append(c)
    for pin, claims in by_pin.items():
        conflict = len({c["group"] for c in claims}) > 1
        parts = []
        for c in claims:
            if c["bus_type"] == "pin":
                parts.append(f"{c['device']} {c['signal']}")
            elif c["bus_type"] in ("rs485", "ethernet"):
                parts.append(f"{c['bus']} {c['signal']}")
            else:
                devs = c["device"].split(", ")
                who = devs[0] if len(devs) == 1 else f"{len(devs)} devices"
                parts.append(f"{c['bus']} {c['signal']} ({who})")
        usage[pin] = {"label": " + ".join(parts), "kind": claims[0]["bus_type"], "conflict": conflict}
    return usage


def pinmap_svg(cfg: dict, lib: Library, node: str) -> str:
    """Board header, top view, with every used pin coloured by bus type and labelled."""
    board = lib.board(cfg["nodes"][node]["board"])
    columns = board["header"]["columns"]
    title = f"{cfg['nodes'][node].get('label', node)} ({node}): {board['name']} pins"
    if not columns:
        return _svg(560, 60, [_text(16, 24, title, 14, "bold"),
                              _text(16, 44, "No pin header: this computer joins through its ports. See the wiring table.", 11, fill=MUTED)])
    usage = pin_usage(cfg, lib, node)
    row_h, pin_w, label_w, top = 21, 62, 300, 74
    gap_mid = 16 if board["header"].get("physical_numbering") else 120
    rows = max(len(c) for c in columns)
    width = 2 * label_w + 2 * pin_w + gap_mid + 40
    x_left = 20 + label_w
    x_right = x_left + pin_w + gap_mid
    notes = _wrap(board["header"].get("note", ""), 150) + _wrap("Pin data: " + board["source"], 150)
    height = top + rows * row_h + 26 + 13 * len(notes)
    body = [_text(20, 24, title, 14, "bold"),
            _text(20, 40, f"configuration {cfgmod.config_hash(cfg)[:12]} · white = free pin · red outline = conflict", 10.5, fill=MUTED)]
    # legend
    kinds = sorted({u["kind"] for u in usage.values()})
    lx = 20
    for kind in kinds:
        name = {"pin": "direct pin"}.get(kind, kind)
        body.append(f"<rect x='{lx}' y='50' width='12' height='12' rx='2' fill='{_color(kind)}'/>")
        body.append(_text(lx + 17, 60, name, 10.5))
        lx += 30 + 6.3 * len(name)
    body.append(f"<rect x='{x_left - 6}' y='{top - 8}' width='{2 * pin_w + gap_mid + 12}' height='{rows * row_h + 12}' "
                f"rx='8' fill='{PANEL}' stroke='#c5ccd6'/>")
    for ci, col in enumerate(columns):
        for ri, pin in enumerate(col):
            x = x_left if ci == 0 else x_right
            y = top + ri * row_h
            u = usage.get(pin)
            rail = pin in board.get("rails", [])
            fill, stroke, ink = "#ffffff", "#c5ccd6", MUTED
            if rail:
                fill, ink = ("#2f3640", "#ffffff") if pin == "GND" else ("#fbe3e4", "#8a1c24")
            if u and not rail:
                fill, stroke, ink = _color(u["kind"]), _color(u["kind"]), "#ffffff"
            if u and u["conflict"]:
                stroke = "#b42318"
            body.append(f"<rect x='{x}' y='{y}' width='{pin_w}' height='{row_h - 4}' rx='3' fill='{fill}' "
                        f"stroke='{stroke}' stroke-width='{3 if u and u['conflict'] else 1}'/>")
            phys = lib.physical_pin(board["id"], ci, ri)
            name = f"{phys} {pin}" if phys else pin
            body.append(_text(x + pin_w / 2, y + 12.5, name, 10, "bold", ink, "middle"))
            note = board.get("pin_notes", {}).get(pin)
            if u and not rail:
                label = ("CONFLICT: " if u["conflict"] else "") + u["label"]
                label = label if len(label) <= 46 else label[:45] + "…"
                colr = "#b42318" if u["conflict"] else INK
                if ci == 0:
                    body.append(f"<line x1='{x - 6}' y1='{y + 8.5}' x2='{x}' y2='{y + 8.5}' stroke='{stroke}' stroke-width='2'/>")
                    body.append(_text(x - 10, y + 12.5, label, 10.5, fill=colr, anchor="end"))
                else:
                    body.append(f"<line x1='{x + pin_w}' y1='{y + 8.5}' x2='{x + pin_w + 6}' y2='{y + 8.5}' stroke='{stroke}' stroke-width='2'/>")
                    body.append(_text(x + pin_w + 10, y + 12.5, label, 10.5, fill=colr))
            elif note and not rail:
                if ci == 0:
                    body.append(_text(x - 10, y + 12.5, note, 10, fill=MUTED, anchor="end"))
                else:
                    body.append(_text(x + pin_w + 10, y + 12.5, note, 10, fill=MUTED))
    y = top + rows * row_h + 26
    for line in notes:
        body.append(_text(20, y, line, 10.5, fill=MUTED))
        y += 13
    return _svg(width, height, body)


def wiring_table(cfg: dict, lib: Library, node: str | None = None):
    """Pin-by-pin wiring list with a check column for the technician."""
    import pandas as pd

    frame = pd.DataFrame(cfgmod.wiring_rows(cfg, lib, node),
                         columns=["node", "node_pin", "signal", "device", "device_pin", "bus", "components", "part", "basis"])
    frame.insert(len(frame.columns), "checked", "☐")
    return frame


def save_svg(svg: str, path) -> None:
    from pathlib import Path

    Path(path).write_text(svg, encoding="utf-8")
