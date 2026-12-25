# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Board and system drawings, link checks and ngspice decks from a configuration.

The models, the drawings and the decks come from their own project, open-wiring-model
(https://github.com/ticohannan/open-wiring-model, package ``wiremodel``). This module is the
adapter: it turns a configuration into that package's system file. Boards, parts and pin wires
come from ``nodes``, ``devices``, ``buses`` and ``links`` as they are; what only a wiring model
needs (cable types and lengths, stubs, added bias, which module stands for a transceiver) is in
the configuration's optional ``wiring`` section::

    "wiring": {
      "boards": {"teensy_b": {"construction": "protoboard with jumpers"}},
      "links":  {"rs485": {"cable": "cat5e_pair", "segments_m": [...], "stubs_m": {"laptop": {...}},
                           "bias_ohm": {"pi": {...}}, "modules": {"pi": "xy485"}, "unpowered": []}},
      "pulses": {"gps": {"module": "gps_pps", "series_ohm": {...},
                         "runs": {"pi": {"cable": "jumper_pair", "length_m": {...}},
                                  "pps_b": {"cable": "cat5e_pair", "length_m": {...}, "series_ohm": {...}}}}},
      "feeds":  {"teensy_b": {"from": "pi", "supply_module": "supply_5v", "cable": "cat5e_pair",
                              "pairs": 2, "length_m": {...}, "fuse_ohm": {...}}},
      "modules": {}, "cables": {}
    }

Every value there is a quantity with a label (documented, measured, calculated or assumed); see
docs/bringup/wiring-model.md.

    python -m rigkit.wiring config.json out_folder [--proposals folder] [--no-sim] [--strict] [--report-only]
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config as cfgmod
from .library import Library

try:
    from wiremodel import build as _build
    from wiremodel import overlay as _overlay
    from wiremodel.system import SCHEMA as _SCHEMA
    from wiremodel.system import library_for as _library_for
    from wiremodel.system import problems as _problems
except ImportError as error:        # an optional part of rigkit: only the wiring models need it
    raise ImportError("rigkit.wiring needs the package wiremodel: pip install "
                      "git+https://github.com/ticohannan/open-wiring-model (host/requirements.txt has the pinned line)") from error

CONTROLLER_MODULES = {"teensy41": "teensy41", "rpi5": "rpi5"}   # rigkit board id -> wiremodel module


def section(cfg: dict) -> dict:
    return cfg.get("wiring") or {}


def _transceiver_module(station: dict, chosen: dict) -> str:
    if station["node"] in chosen:
        return chosen[station["node"]]
    return "xy485" if "xy-485" in station.get("transceiver", "").lower() else "rs485_generic"


def _labelled(value, unit: str, basis: str, spread: float = 0.0) -> dict:
    """A plain configuration number as a quantity, labelled from the entry's ``basis`` text."""
    first = (basis or "").strip().lower()
    label = next((name for name in ("documented", "measured", "calculated") if first.startswith(name)), "assumed")
    out = {"typ": value, "unit": unit, "label": label, "note": basis or ""}
    if spread:
        out["min"], out["max"] = value * (1 - spread), value * (1 + spread)
    return out


def boards(cfg: dict, lib: Library) -> dict:
    w = section(cfg).get("boards", {})
    out = {}
    for node_id, node in cfg["nodes"].items():
        board = lib.board(node["board"])
        b = {"label": node.get("label", node_id), "construction": w.get(node_id, {}).get("construction", "not stated"),
             "controller": {"label": board.get("name", node["board"])}, "parts": {}, "wires": []}
        if node["board"] in CONTROLLER_MODULES:
            b["controller"]["module"] = CONTROLLER_MODULES[node["board"]]
        for row in cfgmod.wiring_rows(cfg, lib, node_id):
            part_id = row["device"]
            if part_id not in b["parts"]:
                name = lib.parts[row["part"]]["name"] if row["part"] in lib.parts else row["part"]
                b["parts"][part_id] = {"label": f"{part_id}: {name}" if name != part_id else part_id, "blackbox": True}
            if not row["node_pin"]:
                continue
            wire = {"from": ["controller", str(row["node_pin"])], "to": [part_id, str(row["device_pin"])],
                    "signal": row["signal"], "shared": True}
            if row["components"]:
                wire["via"] = row["components"]
            if "assumed" in (row.get("basis") or "").lower():
                wire["label"] = "assumed"
            b["wires"].append(wire)
        out[node_id] = b
    return out


def links(cfg: dict, lib: Library) -> tuple[dict, list[str]]:
    """The links that can be modelled, and a line for each one that cannot yet."""
    w = section(cfg)
    out, notes = {}, []
    for link_id, link in cfg.get("links", {}).items():
        if link["type"] != "rs485":
            continue
        extra = w.get("links", {}).get(link_id)
        if not extra or "segments_m" not in extra:
            notes.append(f"link '{link_id}': no cable lengths in wiring.links.{link_id}.segments_m, so it is not modelled")
            continue
        stations = []
        for st in link["stations"]:
            s = {"board": st["node"], "module": _transceiver_module(st, extra.get("modules", {})),
                 "termination": bool(st.get("termination")), "powered": st["node"] not in extra.get("unpowered", [])}
            if st["node"] in extra.get("stubs_m", {}):
                s["stub_m"] = extra["stubs_m"][st["node"]]
            if st["node"] in extra.get("bias_ohm", {}):
                s["bias_ohm"] = extra["bias_ohm"][st["node"]]
            stations.append(s)
        out[link_id] = {"type": "rs485", "label": link.get("label", link_id), "baud": link.get("baud", 115200),
                        "cable": extra.get("cable", "cat5e_pair"), "stations": stations, "segments_m": extra["segments_m"]}

    for dev_id, dev in cfg.get("devices", {}).items():
        receivers = [d for d, x in cfg["devices"].items() if x.get("part") == "pps_input" and x.get("source") == dev_id]
        if not receivers:
            continue
        extra = w.get("pulses", {}).get(dev_id)
        if not extra or not extra.get("runs"):
            notes.append(f"pulse from '{dev_id}': no runs in wiring.pulses.{dev_id}, so it is not modelled")
            continue
        src_node = cfgmod.device_node(cfg, dev_id)
        targets = ([(src_node, src_node, None)] if "pps" in dev.get("pins", {}) else []) + \
                  [(r, cfgmod.device_node(cfg, r), cfg["devices"][r]) for r in receivers]
        runs = []
        for key, node, rdev in targets:
            run = extra["runs"].get(key)
            if run is None:
                notes.append(f"pulse from '{dev_id}': no entry for '{key}' in wiring.pulses.{dev_id}.runs; that input is left out")
                continue
            module = CONTROLLER_MODULES.get(cfg["nodes"][node]["board"])
            if module is None:
                notes.append(f"pulse from '{dev_id}': node '{node}' has no input model; that input is left out")
                continue
            r = {"to": {"board": node, "module": module, "port": "gpio_in"}, "cable": run.get("cable", "jumper_pair"),
                 "length_m": run["length_m"]}
            series = run.get("series_ohm")
            if series is None and rdev:
                fitted = [c for c in rdev.get("components", []) if c.get("type") == "resistor" and c.get("role") == "series"
                          and c.get("fitted", True)]
                if fitted:
                    series = _labelled(fitted[0]["value_ohm"], "ohm", "assumed: 5 % resistor, from the device's components", 0.05)
            if series is not None:
                r["series_ohm"] = series
            runs.append(r)
        if runs:
            pl = {"type": "pulse", "label": f"Pulse from {dev_id}", "source": {"board": src_node, "module": extra.get("module", "gps_pps"),
                                                                              "port": extra.get("port", "PPS")}, "runs": runs}
            for k in ("series_ohm", "skew_limit_s"):
                if k in extra:
                    pl[k] = extra[k]
            out[f"pulse_{dev_id}"] = pl

    loads = (cfg.get("power") or {}).get("loads", {})
    for load_id, extra in w.get("feeds", {}).items():
        if load_id not in cfg["nodes"] or CONTROLLER_MODULES.get(cfg["nodes"][load_id]["board"]) != "teensy41":
            notes.append(f"feed to '{load_id}': only a node on a board with a supply-input model can be a load")
            continue
        fl = {"type": "feed", "label": f"Supply to {cfg['nodes'][load_id].get('label', load_id)}",
              "source": {"board": extra.get("from", ""), "module": extra.get("supply_module", "supply_5v"), "port": "out"},
              "load": {"board": load_id, "module": "teensy41", "port": "VIN"}, "cable": extra.get("cable", "cat5e_pair"),
              "pairs": extra.get("pairs", 1), "length_m": extra["length_m"]}
        if "fuse_ohm" in extra:
            fl["fuse_ohm"] = extra["fuse_ohm"]
        load = loads.get(load_id, {})
        for key, name in (("typical_a", "i_typ"), ("peak_a", "i_peak")):
            if extra.get(name) is not None:
                fl[name] = extra[name]
            elif load.get(key) is not None:
                fl[name] = _labelled(load[key], "A", load.get("basis", ""), 0.5 if "assumed" in load.get("basis", "assumed") else 0.0)
        out[f"feed_{load_id}"] = fl
    return out, notes


def system(cfg: dict, lib: Library | None = None) -> dict:
    """The configuration as a wiremodel system file (a dict)."""
    lib = lib or Library()
    made, notes = links(cfg, lib)
    w = section(cfg)
    return {"schema": _SCHEMA, "name": cfg.get("experiment", {}).get("name", "rig"), "boards": boards(cfg, lib),
            "links": made, "modules": w.get("modules", {}), "cables": w.get("cables", {}), "notes": notes}


def problems(cfg: dict, lib: Library | None = None) -> list[str]:
    lib = lib or Library()
    w = section(cfg)
    out = []
    for group in ("boards", "feeds"):
        out += [f"wiring.{group}: unknown node '{n}'" for n in w.get(group, {}) if n not in cfg["nodes"]]
    for link_id, extra in w.get("links", {}).items():
        if link_id not in cfg.get("links", {}):
            out.append(f"wiring.links: unknown link '{link_id}'")
            continue
        nodes = {st["node"] for st in cfg["links"][link_id].get("stations", [])}
        for key in ("stubs_m", "bias_ohm", "modules"):
            out += [f"wiring.links.{link_id}.{key}: '{n}' is not a station of that link" for n in extra.get(key, {}) if n not in nodes]
    out += [f"wiring.pulses: unknown device '{d}'" for d in w.get("pulses", {}) if d not in cfg.get("devices", {})]
    if out:
        return out
    try:
        sysd = system(cfg, lib)
    except Exception as e:  # noqa: BLE001 - reported as text
        return [f"wiring: {e}"]
    return _problems(sysd, _library_for(sysd))


def results(cfg: dict, lib: Library | None = None, simulate: bool = True) -> dict:
    sysd = system(cfg, lib)
    res = _build.results(sysd, _library_for(sysd), simulate)
    res["notes"] = sysd["notes"]
    return res


def build(cfg: dict, folder, lib: Library | None = None, simulate: bool = True) -> list[str]:
    """Write drawings, decks, ``report.md`` and ``results.json`` for a configuration into a folder."""
    sysd = system(cfg, lib)
    made = _build.write(sysd, folder, _library_for(sysd), simulate)
    (Path(folder) / "system.json").write_text(json.dumps(sysd, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if sysd["notes"]:
        report = Path(folder) / "report.md"
        report.write_text(report.read_text(encoding="utf-8") + "\n## Not modelled\n\n"
                          + "\n".join(f"- {n}" for n in sysd["notes"]) + "\n", encoding="utf-8")
    return sorted(made + ["system.json"])


def with_proposals(cfg: dict, folder) -> dict:
    """Apply a folder of proposals (wiremodel.proposal/1) to a configuration.

    Returns ``{"merged", "proposals", "changes", "conflicts", "stale"}``; ``merged`` is the
    configuration with every open and built proposal applied.
    """
    return _overlay.summary(cfg, _overlay.load_folder(folder))


def changes_md(summary: dict, title: str = "Proposed changes") -> str:
    L = [f"# {title}", "", "Made from the configuration and the proposals folder; not edited by hand.", ""]
    for c in summary["conflicts"]:
        L.append(f"- **Conflict:** {c}")
    for c in summary["stale"]:
        L.append(f"- **Stale:** {c}")
    if summary["conflicts"] or summary["stale"]:
        L.append("")
    for p in summary["proposals"]:
        who = ", ".join(x for x in (p["by"], p["date"]) if x)
        L += [f"## {p['title']} (`{p['id']}`, {p['status']}{', ' + who if who else ''})", ""]
        if p["reason"]:
            L += [p["reason"], ""]
        L += [f"- `{line}`" for line in p["changes"]] or ["- not applied"]
        L.append("")
    if not summary["proposals"]:
        L += ["No proposals.", ""]
    return "\n".join(L).rstrip() + "\n"


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m rigkit.wiring",
                                 description="Board and system drawings, link checks and ngspice decks from a configuration.")
    ap.add_argument("config", help="configuration file")
    ap.add_argument("out", help="folder to write (made if missing)")
    ap.add_argument("--proposals", help="folder of proposal files to apply first")
    ap.add_argument("--no-sim", action="store_true", help="do not run ngspice even if it is installed")
    ap.add_argument("--strict", action="store_true", help="exit code 1 also when a check depends on an unknown")
    ap.add_argument("--report-only", action="store_true",
                    help="exit code 1 only for conflicts, stale proposals and problems, not for a failing check")
    args = ap.parse_args(argv)
    cfg = cfgmod.load(args.config)
    lib = Library()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    bad = False
    if args.proposals:
        s = with_proposals(cfg, args.proposals)
        (out / "changes.md").write_text(changes_md(s), encoding="utf-8")
        (out / "config-merged.json").write_text(json.dumps(s["merged"], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        for c in s["conflicts"]:
            print("CONFLICT:", c)
        for c in s["stale"]:
            print("STALE:", c)
        bad = bool(s["conflicts"] or s["stale"])
        cfg = s["merged"]
    found = cfgmod.validate(cfg, lib) + problems(cfg, lib)
    for p in found:
        print("PROBLEM:", p)
    if found:
        return 1
    build(cfg, out, lib, simulate=not args.no_sim)
    res = json.loads((out / "results.json").read_text(encoding="utf-8"))
    for lid, r in res["links"].items():
        for c in r["checks"]:
            if c["kind"] == "check" and c["status"] in ("fails", "depends"):
                print(f"{c['status'].upper()}: {lid}: {c['text']}")
                bad = bad or (not args.report_only and (c["status"] == "fails" or args.strict))
    print(out / "report.md")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
