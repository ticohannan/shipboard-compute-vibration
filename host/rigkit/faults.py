# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Practice faults: make the simulated rig fail on purpose, to rehearse what the people and the displays do.

Only the practice rig (``Rig.simulated``) can be made to fail this way; a real rig is refused. Every
fault is written down with its time (``Injector.log`` and, with a folder, ``faults.jsonl``), so that
afterwards it can be checked which ones the alarms, the marks and the quality report caught.

    inj = faults.Injector(rig, testpc=live_pc, folder=sess.folder)
    inj.sensor("acc_1", "stuck")          # dead, stuck, clipping, noisy; None to mend
    inj.node("teensy_a", "silent")        # silent, card_full, dropping, power_loss, no_pps; None to mend
    inj.testpc_fault("hang")                  # hang, wrong_results, gpu_link, gpu_hot; None to mend
    inj.bus(corrupt=5)                    # damage the next five replies
    inj.clear()
    inj.play("rehearsal")                 # a timed sequence of faults in the background; inj.stop() ends it
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

SENSOR_FAULTS = ("dead", "stuck", "clipping", "noisy")
NODE_FAULTS = ("silent", "card_full", "dropping", "power_loss", "no_pps")
TESTPC_FAULTS = ("hang", "wrong_results", "gpu_link", "gpu_hot")

# name -> steps of (seconds after the start, what, arguments). "{vib}" is the first accelerometer,
# "{node}" its logger, "{other}" another logger.
SCENARIOS = {
    "rehearsal": [
        (5, "sensor", ("{vib}", "stuck")),
        (20, "sensor", ("{vib}", None)),
        (25, "testpc", ("wrong_results",)),
        (30, "testpc", (None,)),
        (35, "node", ("{other}", "silent")),
        (50, "node", ("{other}", None)),
        (55, "sensor", ("{vib}", "clipping")),
        (65, "sensor", ("{vib}", None)),
        (70, "node", ("{node}", "power_loss")),
        (85, "testpc", ("hang",)),
        (100, "testpc", (None,)),
        (105, "node", ("{node}", "card_full")),
    ],
    "quick": [
        (1, "sensor", ("{vib}", "stuck")),
        (3, "node", ("{other}", "silent")),
        (5, "clear", ()),
    ],
}


class Injector:
    def __init__(self, rig, testpc=None, folder=None):
        if not getattr(rig, "is_simulated", False):
            raise ValueError("faults can be injected into the practice rig only")
        self.rig, self.testpc = rig, testpc
        self.nodes = {n.name: n for n in rig.bus.transport.nodes}
        self.path = Path(folder) / "faults.jsonl" if folder else None
        self.log: list[dict] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _note(self, what: str, target: str, fault) -> dict:
        entry = {"utc": time.time(), "what": what, "target": target, "fault": fault}
        self.log.append(entry)
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        return entry

    def sensor(self, device_id: str, fault: str | None) -> dict:
        if fault is not None and fault not in SENSOR_FAULTS:
            raise ValueError(f"sensor fault must be one of {SENSOR_FAULTS} or None")
        node = self.nodes[self.rig.node_of(device_id)]
        sensors = node.faults.setdefault("sensors", {})
        if fault is None:
            sensors.pop(device_id, None)
        else:
            sensors[device_id] = fault
        return self._note("sensor", device_id, fault)

    def node(self, name: str, fault: str | None) -> dict:
        if fault is not None and fault not in NODE_FAULTS:
            raise ValueError(f"node fault must be one of {NODE_FAULTS} or None")
        node = self.nodes[name]
        if hasattr(node, "collect_pps"):
            node.collect_pps()      # edges up to this moment belong to the state before the change
        if fault is None:
            for key in ("silent", "card_full", "dropping", "no_pps"):
                node.faults.pop(key, None)
            if node.state == "fault":
                node.state = "idle"
        elif fault == "power_loss":
            node.power_loss()
        else:
            node.faults[fault] = 3 if fault == "dropping" else True
        return self._note("node", name, fault)

    def testpc_fault(self, fault: str | None) -> dict:
        if self.testpc is None or not hasattr(self.testpc, "faults"):
            raise ValueError("no simulated test PC to inject into (rigkit.live.SimulatedTestPC)")
        if fault is not None and fault not in TESTPC_FAULTS:
            raise ValueError(f"test PC fault must be one of {TESTPC_FAULTS} or None")
        if fault is None:
            self.testpc.faults.clear()
        else:
            self.testpc.faults[fault] = True
        return self._note("testpc", "testpc", fault)

    def bus(self, corrupt: int = 3) -> dict:
        self.rig.bus.transport.corrupt_next = int(corrupt)
        return self._note("bus", "rs485", f"{int(corrupt)} replies damaged")

    def clear(self) -> dict:
        for node in self.nodes.values():
            node.faults.clear()
            if node.state == "fault":
                node.state = "idle"
        if self.testpc is not None and hasattr(self.testpc, "faults"):
            self.testpc.faults.clear()
        return self._note("clear", "all", None)

    def active(self) -> list[dict]:
        """The faults in force now."""
        rows = []
        for name, node in self.nodes.items():
            rows += [{"target": d, "fault": f} for d, f in node.faults.get("sensors", {}).items()]
            rows += [{"target": name, "fault": k} for k in ("silent", "card_full", "dropping", "no_pps") if node.faults.get(k)]
        if self.testpc is not None:
            rows += [{"target": "testpc", "fault": k} for k, v in getattr(self.testpc, "faults", {}).items() if v]
        return rows

    # ---- timed sequences ---------------------------------------------------------------------------
    def _names(self) -> dict:
        devices = self.rig.cfg["devices"]
        vib = next((d for d in devices if self.rig.lib.part(devices[d]["part"])["kind"] == "accelerometer"
                    and self.rig.node_of(d) in self.nodes), None) or next(iter(self.nodes[next(iter(self.nodes))].devices))
        node = self.rig.node_of(vib)
        other = next((n for n in self.nodes if n != node), node)
        return {"vib": vib, "node": node, "other": other}

    def play(self, scenario="rehearsal", speed: float = 1.0) -> "Injector":
        """Run a scenario (a name from ``SCENARIOS`` or a list of steps) in the background."""
        steps = SCENARIOS[scenario] if isinstance(scenario, str) else list(scenario)
        names = self._names()
        self.stop()
        self._stop = threading.Event()

        def run(stop=self._stop):
            start = time.monotonic()
            for at, what, args in steps:
                if stop.wait(max(start + at / speed - time.monotonic(), 0)):
                    return
                args = tuple(a.format(**names) if isinstance(a, str) else a for a in args)
                try:
                    {"sensor": self.sensor, "node": self.node, "testpc": self.testpc_fault, "bus": self.bus,
                     "clear": self.clear}[what](*args)
                except (ValueError, KeyError) as exc:      # for example: no test PC in this practice session
                    self._note("skipped", what, f"{type(exc).__name__}: {exc}")

        self._thread = threading.Thread(target=run, name="rigkit-faults", daemon=True)
        self._thread.start()
        return self

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._thread = None

    def caught(self, marks) -> list[dict]:
        """For each injected fault: the first alarm or warning the display raised for its target in the 30 s
        after it, or None. ``marks`` is ``Dataset.marks()`` or a list of mark events."""
        rows = marks.to_dict("records") if hasattr(marks, "to_dict") else list(marks)
        out = []
        for entry in self.log:
            if entry["fault"] is None or entry["what"] in ("clear", "skipped"):
                continue
            hits = [m for m in rows if m.get("level") in ("warning", "error") and m.get("key") == entry["target"]
                    and 0 <= float(m["t"]) - entry["utc"] <= 30]
            out.append({**entry, "noticed_after_s": round(float(hits[0]["t"]) - entry["utc"], 1) if hits else None,
                        "by": hits[0].get("text") if hits else None})
        return out
