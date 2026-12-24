# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Experiment configuration: load, save, check, and edit.

The configuration is plain JSON (a dict here). It has five sections:

``experiment``  name, planned duration, notes
``nodes``       every computer or microcontroller: board, addresses, storage
``links``       connections between nodes (Ethernet LAN, RS485 bus) and their stations
``buses``       sensor buses inside one node (I2C, SPI, I2S, 1-Wire, UART)
``devices``     every sensor: part, bus, extra pins, passive components, settings,
                data stream and calibration

Pin numbers of a bus come from the board definition when the bus names a board
port, so moving a sensor to another bus moves its wiring with it.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from .library import Library

SCHEMA = "rigkit.experiment/1"
SHARED_BUS_TYPES = {"i2c", "spi", "i2s", "onewire"}  # several devices may sit on these pins


class ConfigError(ValueError):
    pass


def load(path) -> dict:
    cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    if cfg.get("schema") != SCHEMA:
        raise ConfigError(f"{path}: schema is {cfg.get('schema')!r}, expected {SCHEMA!r}")
    return cfg


def save(cfg: dict, path) -> None:
    Path(path).write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def config_hash(cfg: dict) -> str:
    """SHA-256 of the canonical JSON text; identifies a configuration in logs and on the nodes."""
    text = json.dumps(cfg, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Resolving buses and pins
# ---------------------------------------------------------------------------

def bus_pins(cfg: dict, lib: Library, bus_id: str) -> dict[str, str]:
    """Signal name -> node pin for a bus (from the board port, or the bus's own ``pins``)."""
    bus = cfg["buses"][bus_id]
    if bus.get("pins"):
        return dict(bus["pins"])
    if bus.get("port"):
        board = lib.board(cfg["nodes"][bus["node"]]["board"])
        port = board["ports"].get(bus["port"])
        if port is None:
            if board.get("open_ports"):
                return {}
            raise ConfigError(f"bus '{bus_id}': board {board['id']} has no port '{bus['port']}'")
        return dict(port["pins"])
    return {}


def device_bus_type(cfg: dict, device_id: str) -> str | None:
    bus_id = cfg["devices"][device_id].get("bus")
    return cfg["buses"][bus_id]["type"] if bus_id else None


def device_node(cfg: dict, device_id: str) -> str:
    dev = cfg["devices"][device_id]
    if dev.get("bus"):
        return cfg["buses"][dev["bus"]]["node"]
    return dev["node"]


def pin_claims(cfg: dict, lib: Library) -> list[dict]:
    """Every use of a node pin: one row per (node, pin, user).

    ``group`` names what may share the pin: all claims of one bus share a group.
    """
    claims = []
    for bus_id, bus in cfg.get("buses", {}).items():
        users = [d for d, dev in cfg["devices"].items() if dev.get("bus") == bus_id]
        for signal, pin in bus_pins(cfg, lib, bus_id).items():
            claims.append({"node": bus["node"], "pin": pin, "signal": signal, "bus": bus_id,
                           "bus_type": bus["type"], "device": ", ".join(users) or "(no device)",
                           "group": f"bus:{bus_id}", "shared": bus["type"] in SHARED_BUS_TYPES})
    for dev_id, dev in cfg.get("devices", {}).items():
        node = device_node(cfg, dev_id)
        for signal, pin in dev.get("pins", {}).items():
            claims.append({"node": node, "pin": pin, "signal": signal, "bus": dev.get("bus"),
                           "bus_type": "pin", "device": dev_id, "group": f"device:{dev_id}:{signal}",
                           "shared": False})
    for link_id, link in cfg.get("links", {}).items():
        for st in link.get("stations", []):
            if not st.get("port"):
                continue
            board = lib.board(cfg["nodes"][st["node"]]["board"])
            port = board["ports"].get(st["port"])
            for signal, pin in (port or {}).get("pins", {}).items():
                claims.append({"node": st["node"], "pin": pin, "signal": signal, "bus": link_id,
                               "bus_type": link["type"], "device": st.get("transceiver", link_id),
                               "group": f"link:{link_id}:{st['node']}", "shared": False})
    return claims


# ---------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------

def validate(cfg: dict, lib: Library) -> list[str]:
    """Return a list of problems; an empty list means the configuration is consistent."""
    problems: list[str] = []
    nodes, buses, devices = cfg.get("nodes", {}), cfg.get("buses", {}), cfg.get("devices", {})

    for node_id, node in nodes.items():
        if node.get("board") not in lib.boards:
            problems.append(f"node '{node_id}': unknown board '{node.get('board')}'")
    for bus_id, bus in buses.items():
        if bus.get("node") not in nodes:
            problems.append(f"bus '{bus_id}': unknown node '{bus.get('node')}'")
            continue
        board = lib.board(nodes[bus["node"]]["board"])
        port = board["ports"].get(bus.get("port")) if bus.get("port") else None
        if bus.get("port") and port is None and not board.get("open_ports"):
            problems.append(f"bus '{bus_id}': board {board['id']} has no port '{bus['port']}'")
        elif port and port["type"] != bus["type"]:
            problems.append(f"bus '{bus_id}': port {bus['port']} is {port['type']}, not {bus['type']}")
    if problems:
        return problems

    for dev_id, dev in devices.items():
        if dev.get("part") not in lib.parts:
            problems.append(f"device '{dev_id}': unknown part '{dev.get('part')}'")
            continue
        part = lib.part(dev["part"])
        bus_id = dev.get("bus")
        if bus_id:
            if bus_id not in buses:
                problems.append(f"device '{dev_id}': unknown bus '{bus_id}'")
                continue
            btype = buses[bus_id]["type"]
            if btype not in part["bus_types"]:
                problems.append(f"device '{dev_id}': part {dev['part']} does not support {btype}")
        elif dev.get("node") not in nodes:
            problems.append(f"device '{dev_id}': needs a 'bus' or a 'node'")
            continue
        elif part["bus_types"]:
            problems.append(f"device '{dev_id}': part {dev['part']} needs a bus ({', '.join(part['bus_types'])})")
        board = lib.board(nodes[device_node(cfg, dev_id)]["board"])
        for signal, spec in part.get("signals", {}).items():
            only_for = spec.get("only_for")
            needed = only_for is None or only_for == device_bus_type(cfg, dev_id)
            pin = dev.get("pins", {}).get(signal)
            if needed and pin is None:
                problems.append(f"device '{dev_id}': signal '{signal}' has no pin")
            elif pin is not None and not board.get("open_ports") and pin not in board["capabilities"].get(spec["needs"], []):
                problems.append(f"device '{dev_id}': pin {pin} on {board['name']} cannot be used as {spec['needs']} ('{signal}')")
        allowed = part.get("i2c_addresses")
        if allowed and device_bus_type(cfg, dev_id) == "i2c":
            if dev.get("address") not in allowed:
                problems.append(f"device '{dev_id}': I2C address {dev.get('address')} is not one of {allowed}")

    # Two devices with the same address on one I2C bus; two straps the same on one I2S bus.
    for bus_id, bus in buses.items():
        members = [d for d, dev in devices.items() if dev.get("bus") == bus_id]
        if bus["type"] == "i2c":
            seen: dict[str, str] = {}
            for d in members:
                addr = devices[d].get("address")
                if addr in seen:
                    problems.append(f"bus '{bus_id}': {seen[addr]} and {d} both use I2C address {addr}")
                seen[addr] = d
        if bus["type"] == "i2s":
            seen = {}
            for d in members:
                sel = devices[d].get("straps", {}).get("select")
                if sel in seen:
                    problems.append(f"bus '{bus_id}': {seen[sel]} and {d} are both the '{sel}' channel")
                seen[sel] = d

    # GPS PPS inputs: one per node; a named source must be a device with a PPS output; and the edge needs
    # a common ground between the two ends, which the power section can show.
    pps_seen: dict[str, str] = {}
    for dev_id, dev in devices.items():
        if dev.get("part") != "pps_input" or dev.get("node") not in nodes:
            continue
        node_id = dev["node"]
        if node_id in pps_seen:
            problems.append(f"node '{node_id}': {pps_seen[node_id]} and {dev_id} are both PPS inputs; a node records one")
        pps_seen[node_id] = dev_id
        source = dev.get("source")
        if source is None:
            continue
        if source not in devices or "pps" not in lib.parts.get(devices[source].get("part"), {}).get("signals", {}):
            problems.append(f"device '{dev_id}': source '{source}' is not a device with a PPS output")
            continue
        if cfg.get("power"):
            from .power import ground_groups

            there = device_node(cfg, source)
            groups = [set(g["members"]) for g in ground_groups(cfg)]
            mine, theirs = (next((g for g in groups if n in g), None) for n in (node_id, there))
            if mine is not None and theirs is not None and mine is not theirs:
                problems.append(f"device '{dev_id}': {node_id} and {there} (where {source} is) share no ground in the power "
                                "section; the PPS edge needs one")

    # Pin conflicts: a pin may carry several claims only when they all belong to one shared bus.
    by_pin: dict[tuple, list[dict]] = {}
    for c in pin_claims(cfg, lib):
        by_pin.setdefault((c["node"], c["pin"]), []).append(c)
    for (node, pin), cs in sorted(by_pin.items()):
        groups = {c["group"] for c in cs}
        if len(groups) > 1:
            who = "; ".join(sorted(f"{c['device']} {c['signal']} ({c['bus'] or 'direct'})" for c in cs))
            problems.append(f"pin conflict on {node} pin {pin}: {who}")
        board = lib.board(nodes[node]["board"])
        if not board.get("open_ports") and pin not in lib.header_pins(board["id"]):
            problems.append(f"{node}: pin {pin} is not on the {board['name']} header")

    # Links: station nodes exist, addresses unique, termination only at two stations.
    for link_id, link in cfg.get("links", {}).items():
        stations = link.get("stations", [])
        for st in stations:
            if st["node"] not in nodes:
                problems.append(f"link '{link_id}': unknown node '{st['node']}'")
        if link["type"] == "rs485":
            addrs = [st.get("address") for st in stations]
            if len(set(addrs)) != len(addrs) or None in addrs:
                problems.append(f"link '{link_id}': every station needs its own address")
            n_term = sum(1 for st in stations if st.get("termination"))
            if link.get("terminated") is False:
                # A short line run without termination on purpose (see docs/bringup/power-grounding-rs485.md).
                if n_term:
                    problems.append(f"link '{link_id}': marked as run without termination, but {n_term} "
                                    "station(s) have the 120 ohm termination on")
            elif n_term != 2:
                problems.append(f"link '{link_id}': {n_term} stations have the 120 ohm termination on; "
                                "it belongs on exactly the two stations at the ends of the cable, or the link "
                                "is marked \"terminated\": false when a short line runs without it")
        if link["type"] == "ethernet":
            ips = [st.get("ip") for st in stations]
            if len(set(ips)) != len(ips) or None in ips:
                problems.append(f"link '{link_id}': every station needs its own static IP address")
    from .frames import validate_frames

    problems += validate_frames(cfg)
    from .power import validate_power

    problems += validate_power(cfg)
    return problems


# ---------------------------------------------------------------------------
# Editing (each function returns a changed copy and never edits its argument)
# ---------------------------------------------------------------------------

def compatible_buses(cfg: dict, lib: Library, device_id: str, same_node: bool = True) -> list[str]:
    """Buses the device could move to: existing ones, plus unused board ports as ``node:port``."""
    dev = cfg["devices"][device_id]
    part = lib.part(dev["part"])
    current = dev.get("bus")
    if not current:
        return []
    btype = cfg["buses"][current]["type"]
    node = cfg["buses"][current]["node"]
    out = []
    for bus_id, bus in cfg["buses"].items():
        if bus_id != current and bus["type"] in part["bus_types"] and bus["type"] == btype \
                and (bus["node"] == node or not same_node):
            out.append(bus_id)
    used_ports = {(b["node"], b.get("port")) for b in cfg["buses"].values()}
    for n in ([node] if same_node else list(cfg["nodes"])):
        for port in lib.ports_of_type(cfg["nodes"][n]["board"], btype):
            if (n, port) not in used_ports:
                out.append(f"{n}:{port}")
    return out


def move_device(cfg: dict, lib: Library, device_id: str, target: str, address: str | None = None) -> dict:
    """Move a device to another bus. ``target`` is a bus id, or ``node:port`` to open a new bus there.

    Raises ConfigError, and leaves the configuration unchanged, when the move would
    create a problem (address clash, pin conflict, unsupported bus type).
    """
    new = copy.deepcopy(cfg)
    dev = new["devices"][device_id]
    old_bus = new["buses"][dev["bus"]]
    if target not in new["buses"]:
        if ":" not in target:
            raise ConfigError(f"unknown bus '{target}'")
        node, port = target.split(":", 1)
        bus_id = f"{node}_{port}".lower()
        template = {k: v for k, v in old_bus.items() if k not in ("node", "port", "pins", "label")}
        new["buses"][bus_id] = {"node": node, "port": port, **template}
        target = bus_id
    dev["bus"] = target
    if address is not None:
        dev["address"] = address
    before = set(validate(cfg, lib))
    added = [p for p in validate(new, lib) if p not in before]
    if added:
        raise ConfigError("move refused: " + "; ".join(added))
    return new


def set_device_pin(cfg: dict, lib: Library, device_id: str, signal: str, pin: str) -> dict:
    new = copy.deepcopy(cfg)
    new["devices"][device_id].setdefault("pins", {})[signal] = pin
    before = set(validate(cfg, lib))
    added = [p for p in validate(new, lib) if p not in before]
    if added:
        raise ConfigError("pin change refused: " + "; ".join(added))
    return new


def free_pins(cfg: dict, lib: Library, node: str, capability: str) -> list[str]:
    board = lib.board(cfg["nodes"][node]["board"])
    used = {c["pin"] for c in pin_claims(cfg, lib) if c["node"] == node}
    return [p for p in board["capabilities"].get(capability, []) if p not in used]


def set_termination(cfg: dict, link_id: str, node: str, on: bool) -> dict:
    new = copy.deepcopy(cfg)
    for st in new["links"][link_id]["stations"]:
        if st["node"] == node:
            st["termination"] = bool(on)
            return new
    raise ConfigError(f"link '{link_id}' has no station '{node}'")


def set_value(cfg: dict, path: str, value) -> dict:
    """Set one value by dotted path, for example ``devices.mic_left.settings.digital_gain_db``."""
    new = copy.deepcopy(cfg)
    keys = path.split(".")
    obj = new
    for k in keys[:-1]:
        obj = obj[int(k)] if isinstance(obj, list) else obj.setdefault(k, {})
    if isinstance(obj, list):
        obj[int(keys[-1])] = value
    else:
        obj[keys[-1]] = value
    return new


def diff(a: dict, b: dict, prefix: str = "") -> list[tuple[str, object, object]]:
    """Differences between two configurations as (dotted path, old, new)."""
    out = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            out += diff(a.get(k), b.get(k), f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        for i, (x, y) in enumerate(zip(a, b)):
            out += diff(x, y, f"{prefix}.{i}")
    elif a != b:
        out.append((prefix, a, b))
    return out


# ---------------------------------------------------------------------------
# Wiring list
# ---------------------------------------------------------------------------

def components_of(cfg: dict, lib: Library, device_id: str) -> list[dict]:
    """Passive components on a device's wiring: those on the breakout plus those in the configuration."""
    dev = cfg["devices"][device_id]
    return list(lib.part(dev["part"]).get("builtin_components", [])) + list(dev.get("components", []))


def describe_component(c: dict) -> str:
    kind = c["type"]
    if kind == "resistor":
        v = c["value_ohm"]
        val = f"{v / 1000:g} kΩ" if v >= 1000 else f"{v:g} Ω"
    elif kind == "capacitor":
        v = c["value_f"]
        val = f"{v * 1e6:g} µF" if v >= 1e-6 else f"{v * 1e9:g} nF"
    else:
        val = str(c.get("value", ""))
    between = " to ".join(c.get("between", []))
    fitted = "" if c.get("fitted", True) else " (NOT FITTED)"
    where = f", {c['location']}" if c.get("location") else ""
    return f"{c.get('role', kind)}: {val} {between}{where}{fitted}".strip()


def wiring_rows(cfg: dict, lib: Library, node: str | None = None) -> list[dict]:
    """Pin-by-pin wiring list: one row per wire between a node pin (or rail) and a device pin."""
    rows = []
    for dev_id, dev in cfg["devices"].items():
        dnode = device_node(cfg, dev_id)
        if node and dnode != node:
            continue
        part = lib.part(dev["part"])
        comps = components_of(cfg, lib, dev_id)

        def comp_text(signal):
            return "; ".join(describe_component(c) for c in comps if signal in c.get("between", []))

        base = {"node": dnode, "device": dev_id, "part": dev["part"], "bus": dev.get("bus") or "",
                "basis": dev.get("basis", "")}
        if dev.get("bus"):
            for signal, pin in bus_pins(cfg, lib, dev["bus"]).items():
                if signal in part.get("bus_signals", {}):
                    rows.append({**base, "node_pin": pin, "signal": signal,
                                 "device_pin": part["bus_signals"][signal], "components": comp_text(signal)})
        for signal, pin in dev.get("pins", {}).items():
            spec = part.get("signals", {}).get(signal, {})
            rows.append({**base, "node_pin": pin, "signal": signal,
                         "device_pin": spec.get("device_pin", signal), "components": comp_text(signal)})
        for strap, value in dev.get("straps", {}).items():
            spec = part.get("straps", {}).get(strap, {})
            rows.append({**base, "node_pin": spec.get("options", {}).get(value, value), "signal": f"{strap} = {value}",
                         "device_pin": spec.get("device_pin", strap), "components": ""})
        for rail, pins in part.get("power", {}).items():
            rows.append({**base, "node_pin": rail, "signal": "power" if rail != "GND" else "ground",
                         "device_pin": ", ".join(pins), "components": ""})
    for link_id, link in cfg.get("links", {}).items():
        if link["type"] != "rs485":
            continue
        for st in link["stations"]:
            if node and st["node"] != node:
                continue
            board = lib.board(cfg["nodes"][st["node"]]["board"])
            port = board["ports"].get(st.get("port"), {"pins": {}})
            base = {"node": st["node"], "device": st.get("transceiver", "rs485"), "part": "rs485 transceiver",
                    "bus": link_id, "basis": st.get("basis", "")}
            term = "120 Ω termination ON" if st.get("termination") else "120 Ω termination off"
            for signal, pin in port["pins"].items():
                rows.append({**base, "node_pin": pin, "signal": signal,
                             "device_pin": {"tx": "TXD", "rx": "RXD"}.get(signal, signal), "components": ""})
            rows.append({**base, "node_pin": st.get("port") or "", "signal": "A+ / B− pair",
                         "device_pin": "A+, B−", "components": term})
    return rows
