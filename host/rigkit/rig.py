# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""High-level operations on a rig: the calls the notebook cells make.

A ``Rig`` joins an experiment configuration to a control bus. ``Rig.simulated``
builds the same object on an in-process bus of simulated nodes.
"""

from __future__ import annotations

import hashlib
import json
import struct
import time
import zlib

from . import clocks
from . import config as cfgmod
from .capture import read_capture
from .library import Library
from .protocol import Msg, pack_file_read
from .simnode import SimNode
from .transport import Bus, BusError, LoopbackTransport, NodeError, open_transport


def stream_of(cfg: dict, lib: Library, device_id: str) -> dict:
    """The device's data stream: the part's default with the device's own overrides."""
    dev = cfg["devices"][device_id]
    return {**lib.part(dev["part"]).get("stream", {}), **dev.get("stream", {})}


def node_view(cfg: dict, node: str) -> dict:
    """The part of the configuration one node needs, with the hash of the whole file."""
    buses = {b: v for b, v in cfg["buses"].items() if v["node"] == node}
    devices = {d: v for d, v in cfg["devices"].items() if cfgmod.device_node(cfg, d) == node}
    return {"node": node, "experiment": cfg["experiment"]["name"], "config_sha256": cfgmod.config_hash(cfg),
            "buses": buses, "devices": devices}


def _sim_devices(cfg: dict, lib: Library, node: str) -> dict:
    out = {}
    for d, dev in cfg["devices"].items():
        if cfgmod.device_node(cfg, d) != node:
            continue
        part, stream = lib.part(dev["part"]), stream_of(cfg, lib, d)
        bus = cfg["buses"].get(dev.get("bus") or "", {})
        out[d] = {"kind": part["kind"], "part": dev["part"], "pins": dev.get("pins", {}), "settings": dev.get("settings", {}),
                  "rate_hz": stream["rate_hz"], "channels": stream["channels"],
                  "bus_type": bus.get("type"), "port": bus.get("port"), "address": dev.get("address"),
                  "rom_id": dev.get("rom_id")}
    return out


class Rig:
    def __init__(self, cfg: dict, lib: Library, bus: Bus, link_id: str = "rs485", simulated: bool = False):
        self.cfg, self.lib, self.bus, self.link_id, self.is_simulated = cfg, lib, bus, link_id, simulated
        self.addresses = {st["node"]: st["address"] for st in cfg["links"][link_id]["stations"]}

    # ---- construction ----------------------------------------------------------
    @classmethod
    def simulated(cls, cfg: dict, lib: Library, link_id: str = "rs485", me: str = "laptop",
                  line_timing: bool = False) -> "Rig":
        link = cfg["links"][link_id]
        nodes = [SimNode(st["address"], st["node"], _sim_devices(cfg, lib, st["node"]), clock_ppm=20.0 * i)
                 for i, st in enumerate(link["stations"]) if st["node"] != me]
        my_address = next(st["address"] for st in link["stations"] if st["node"] == me)
        transport = LoopbackTransport(nodes, baud=link["baud"] if line_timing else None)
        return cls(cfg, lib, Bus(transport, my_address, timeout=0.05, retries=1), link_id, simulated=True)

    @classmethod
    def connect(cls, cfg: dict, lib: Library, url: str | None = None, link_id: str = "rs485",
                me: str = "laptop") -> "Rig":
        """Open the real bus. ``url`` defaults to the port of this computer's station in the configuration."""
        link = cfg["links"][link_id]
        mine = next(st for st in link["stations"] if st["node"] == me)
        transport = open_transport(url or mine["port"], link["baud"])
        return cls(cfg, lib, Bus(transport, mine["address"]), link_id)

    def remote_nodes(self) -> list[str]:
        return [n for n, a in self.addresses.items() if a != self.bus.address]

    def node_of(self, device_id: str) -> str:
        return cfgmod.device_node(self.cfg, device_id)

    # ---- link checks -------------------------------------------------------------
    def ping_all(self):
        import pandas as pd

        rows = []
        for node in self.remote_nodes():
            try:
                rows.append({"node": node, "address": self.addresses[node], "reply": True,
                             "round_trip_ms": round(1000 * self.bus.ping(self.addresses[node]), 3)})
            except BusError:
                rows.append({"node": node, "address": self.addresses[node], "reply": False, "round_trip_ms": None})
        return pd.DataFrame(rows)

    def answering(self) -> list[str]:
        """The other stations that answer a ping now; names the ones that do not. For the cells that ask every
        node something, so that a bench without the Pi needs no edits."""
        nodes, silent = [], []
        for node in self.remote_nodes():
            try:
                self.bus.ping(self.addresses[node])
                nodes.append(node)
            except BusError:
                silent.append(node)
        if silent:
            print("No reply, left out: " + ", ".join(silent))
        return nodes

    def throughput(self, node: str, payload_len: int = 512, count: int = 50) -> dict:
        return {"node": node, "simulated": self.is_simulated,
                **self.bus.throughput(self.addresses[node], payload_len, count)}

    def ident(self, node: str) -> dict:
        return self.bus.request_json(self.addresses[node], Msg.IDENT)

    def status_all(self):
        import pandas as pd

        rows = []
        for node in self.remote_nodes():
            try:
                rows.append({"node": node, **self.bus.request_json(self.addresses[node], Msg.STATUS)})
            except BusError:
                rows.append({"node": node, "state": "NO REPLY"})
        return pd.DataFrame(rows)

    def selftest(self, node: str, test: str, timeout: float = 30.0, **args) -> dict:
        return self.bus.request_json(self.addresses[node], Msg.SELFTEST, {"test": test, **args}, timeout=timeout)

    def config_note(self, node: str) -> str:
        """Why a node's self-tests may not match this configuration: it holds none, or another one. Empty when it
        holds this one. The self-tests look only at the devices in the configuration stored on the node."""
        held = self.node_config_hash(node)
        if held is None:
            return "" if self.is_simulated else "no configuration on this node yet, so it tests nothing: run section 11.3 first"
        return "" if held == self._node_text(node)[1] else "the node holds another configuration than this notebook: run section 11.3"

    # ---- data ---------------------------------------------------------------------
    def peek(self, device_id: str) -> dict:
        return self.bus.request_json(self.addresses[self.node_of(device_id)], Msg.PEEK, {"device": device_id})

    def preview(self, on: bool = True, nodes=None) -> dict:
        """Ask idle nodes to sample without recording (or to stop), so PEEK and LIVE show the sensors before a
        run. Returns node -> "ok" or the reason it was refused. ARM ends a preview by itself."""
        out = {}
        for node in nodes or self.remote_nodes():
            try:
                self.bus.request_json(self.addresses[node], Msg.PREVIEW, {"on": 1 if on else 0})
                out[node] = "ok"
            except (BusError, IOError) as exc:
                out[node] = str(exc)
        return out

    def live(self, device_id: str, rate_hz: float, timeout: float | None = None, retries: int | None = None) -> dict:
        """Set a sensor's reduced live rate (0 switches it off) and fetch what the node has gathered since the
        last call: see ``protocol.unpack_live``. Samples come only while a run records."""
        from .protocol import json_payload, unpack_live

        reply = self.bus.request(self.addresses[self.node_of(device_id)], Msg.LIVE,
                                 json_payload({"device": device_id, "rate_hz": rate_hz}), timeout, retries)
        return unpack_live(reply)

    def capture(self, device_id: str, seconds: float = 5.0):
        """Record a few seconds on the node, fetch the file, return (header, DataFrame)."""
        node = self.node_of(device_id)
        info = self.bus.request_json(self.addresses[node], Msg.CAPTURE,
                                     {"device": device_id, "duration_ms": int(seconds * 1000)},
                                     timeout=seconds + 5)
        return read_capture(self.read_file(node, info["file"]))

    def list_files(self, node: str) -> list[dict]:
        files, start = [], 0
        while True:
            page = self.bus.request_json(self.addresses[node], Msg.FILE_LIST, {"start": start})
            files += page["files"]
            if not page["more"]:
                return files
            start = len(files)

    def read_file(self, node: str, name: str, chunk: int = 1000, progress=None) -> bytes:
        """Download a file in chunks and check its CRC-32 against the node's."""
        addr = self.addresses[node]
        info = json.loads(self.bus.request(addr, Msg.FILE_INFO, name.encode("utf-8")))
        data = bytearray()
        while len(data) < info["size"]:
            part = self.bus.request(addr, Msg.FILE_READ, pack_file_read(name, len(data), chunk))
            if not part:
                raise BusError(f"{node}:{name} ended at {len(data)} of {info['size']} bytes")
            data += part
            if progress:
                progress(len(data), info["size"])
        # Large files report no CRC-32 (summing them on the node takes too long); every frame
        # still carries its own CRC, and run files check every block.
        if info.get("crc32") is not None and zlib.crc32(bytes(data)) != info["crc32"]:
            raise BusError(f"{node}:{name}: CRC-32 differs after download")
        return bytes(data)

    # ---- configuration on the nodes -----------------------------------------------
    def _node_text(self, node: str) -> tuple[bytes, str]:
        """The configuration text a node is sent, and its SHA-256."""
        text = json.dumps(node_view(self.cfg, node), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return text, hashlib.sha256(text).hexdigest()

    def push_config(self, node: str, chunk: int = 900) -> str:
        text, digest = self._node_text(node)
        addr = self.addresses[node]
        for offset in range(0, len(text), chunk):
            self.bus.request(addr, Msg.CONFIG_PUT, struct.pack("<I", offset) + text[offset:offset + chunk])
        self.bus.request(addr, Msg.CONFIG_COMMIT, bytes.fromhex(digest))
        return digest

    def node_config_hash(self, node: str) -> str | None:
        return self.bus.request_json(self.addresses[node], Msg.CONFIG_HASH)["sha256"]

    # ---- time ------------------------------------------------------------------------
    def time_sync(self, count: int = 5, interval_s: float = 0.2, clock=clocks.time_ns) -> None:
        """Send sync and follow-up broadcasts from this computer's clock.

        On the bench this ties the nodes to the laptop clock. In the field the Pi sends
        the same two messages on GPS PPS edges.
        """
        for i in range(count):
            self.bus.broadcast(Msg.TIME_SYNC, struct.pack("<H", i))
            sent = clock()
            self.bus.broadcast(Msg.TIME_FOLLOWUP, struct.pack("<HQ", i, sent))
            time.sleep(interval_s)

    def time_pairs(self, node: str) -> list[tuple[int, int]]:
        return [tuple(p) for p in self.bus.request_json(self.addresses[node], Msg.TIME_REPORT)["pairs"]]

    # ---- run control --------------------------------------------------------------------
    def storage_free(self) -> dict[str, int | None]:
        out = {}
        for node in self.remote_nodes():
            try:
                out[node] = self.bus.request_json(self.addresses[node], Msg.STATUS).get("storage_free")
            except BusError:
                out[node] = None
        return out

    # ---- LEDs on output pins: sync flashes and lights ---------------------------------------------
    def pps(self):
        """The GPS PPS inputs in the configuration: device, node, pin and, from the nodes that answer, the
        edges counted, the age of the last edge, the edges rejected as too early, and the time marks' offset
        from the PPS seconds (from the node's latest marks and edges; negative when marks are late)."""
        import pandas as pd

        from .timesync import live_mark_offset_us

        rows = []
        for d, dev in self.cfg["devices"].items():
            if dev.get("part") != "pps_input":
                continue
            row = {"device": d, "node": self.node_of(d), "pin": dev.get("pins", {}).get("in")}
            try:
                status = self.bus.request_json(self.addresses[row["node"]], Msg.STATUS, retries=0)
                report = self.bus.request_json(self.addresses[row["node"]], Msg.TIME_REPORT, retries=0)
                row.update(edges=status["pps_edges"], age_ms=status["pps_age_ms"], rejected=status["pps_rejected"],
                           mark_offset_us=live_mark_offset_us([tuple(p) for p in report["pairs"]], report.get("pps", [])))
            except (BusError, NodeError, KeyError) as exc:
                row.update(edges=None, age_ms=None, rejected=None, mark_offset_us=None, problem=str(exc))
            rows.append(row)
        return pd.DataFrame(rows)

    def outputs(self):
        """The LEDs in the configuration: device, node, pin, role (sync or light) and, from the nodes that
        answer, the level each is at and how often it has flashed in this run."""
        import pandas as pd

        rows = []
        for d, dev in self.cfg["devices"].items():
            if self.lib.part(dev["part"])["kind"] != "output":
                continue
            row = {"device": d, "node": self.node_of(d), "pin": dev.get("pins", {}).get("out"),
                   "role": dev.get("settings", {}).get("role", "sync")}
            try:
                state = self.bus.request_json(self.addresses[row["node"]], Msg.OUTPUT, {"device": d}, retries=0)
                row.update(level=state["level"], flashes=state["flashes"])
            except (BusError, NodeError, KeyError) as exc:
                row.update(level=None, flashes=None, problem=str(exc))
            rows.append(row)
        return pd.DataFrame(rows)

    def output(self, device_id: str, on: bool | None = None, level: int | None = None, flash_ms: float | None = None) -> dict:
        """Switch a light (``on=True``, or ``level`` 0 to 255 on a pin that can dim) or flash a sync LED now
        (``flash_ms``). Works in every state. During a run the node writes the instant into its run file, which
        is what ties the cameras' clocks to the logger's (``synccheck.led_alignment``)."""
        args = {"device": device_id}
        if flash_ms is not None:
            args["flash_ms"] = flash_ms
        elif level is not None:
            args["level"] = int(level)
        elif on is not None:
            args["on"] = int(bool(on))
        return self.bus.request_json(self.addresses[self.node_of(device_id)], Msg.OUTPUT, args)

    def arm(self, run_id: str, start_in_s: float = 5.0, clock=clocks.time_ns, resume: bool = True) -> int:
        """Start a run on every node at one agreed time. With ``resume`` (the default) a node that loses
        power during the run goes on recording it in a new part file when it is back; ``resume=False``
        leaves a restarted node idle."""
        start_utc_ns = clock() + int(start_in_s * 1e9)
        for node in self.remote_nodes():
            self.bus.request_json(self.addresses[node], Msg.ARM, {"run_id": run_id, "start_utc_ns": start_utc_ns,
                                                                  "resume": int(resume)})
        return start_utc_ns

    def running(self) -> dict[str, dict]:
        """The nodes that are recording now: name -> their status. For picking a run up again after this
        computer or its notebook was restarted; nothing is changed on the nodes."""
        out = {}
        for node in self.remote_nodes():
            try:
                status = self.bus.request_json(self.addresses[node], Msg.STATUS, retries=0)
            except (BusError, NodeError):
                continue
            if status.get("state") == "running":
                out[node] = status
        return out

    def stop(self, stop_utc_ns: int = 0) -> None:
        """Stop the run on every node. A node that does not answer does not keep the others from being
        stopped: all are asked, and the ones that did not confirm are named in the error raised at the end."""
        silent = []
        for node in self.remote_nodes():
            try:
                self.bus.request_json(self.addresses[node], Msg.STOP, {"stop_utc_ns": stop_utc_ns})
            except BusError as exc:
                silent.append(f"{node} ({exc})")
        if silent:
            raise BusError("stopped the others, but no confirmation from: " + "; ".join(silent)
                           + ". These may still be recording: ask again when they answer.")
