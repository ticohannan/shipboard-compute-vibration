# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Alarms for the live display: rules checked against the collector's events.

A mark (rigkit.live) says that something happened once. An alarm says that something is wrong *now*
and stays up until it is over: a sensor at the end of its range, a sensor whose reading does not move,
a temperature above a limit, a card that will be full before the run ends, a logger that has gone
silent, a load job that reports wrong results.

A rule is a dict, so the set can be kept in the experiment file (``experiment.alarms``) and changed
while a run goes on:

    {"id": "hot", "on": "stats", "kinds": ["temperature"], "test": "above", "value": 60.0,
     "hold_s": 10, "level": "error", "text": "above 60 degC"}

``on``      the event kind the rule looks at: ``stats`` (sensor statistics), ``status`` (a logger),
            ``testpc`` (the computer under test).
``kinds`` / ``devices`` / ``nodes``   which sensors or loggers it applies to (all when left out).
``test``    ``above`` or ``below`` (``field`` against ``value``), ``full_scale`` (a sample within
            ``fraction`` of the end of the sensor's range), ``flat`` (the reading's spread at or under
            ``value`` in every channel), ``equals`` / ``not_equals``.
``field``   which value: for ``stats`` one of mean, rms, min, max, peak (the largest magnitude of any
            channel); for ``status`` and ``testpc`` a name in the event, dotted for nested ones
            (``gpu.temperature.gpu``).
``hold_s``  the condition must last this long before the alarm is raised (0: at once).
``clear_s`` and be gone this long before it is cleared.
``level``   ``warning`` or ``error``.

The limits in ``DEFAULT_RULES`` are assumed starting values, to be set for the rig in use.
"""

from __future__ import annotations

import time

DEFAULT_RULES = [
    {"id": "range", "on": "stats", "kinds": ["accelerometer", "imu", "microphone"], "test": "full_scale",
     "fraction": 0.98, "hold_s": 0, "clear_s": 5, "level": "error", "text": "at the end of its range (clipping)"},
    {"id": "flat", "on": "stats", "kinds": ["accelerometer", "imu", "microphone"], "test": "flat", "value": 0.0,
     "hold_s": 5, "clear_s": 2, "level": "error", "text": "reading does not change (stuck or disconnected)"},
    {"id": "temperature", "on": "stats", "kinds": ["temperature"], "test": "above", "field": "max", "value": 70.0,
     "hold_s": 10, "clear_s": 10, "level": "error", "text": "above {value:g} degC"},
    {"id": "storage", "on": "status", "test": "below", "field": "remaining_s", "value": 900.0, "hold_s": 0,
     "clear_s": 5, "level": "warning", "running_only": True, "text": "card full in under {value:g} s at the present rate"},
    {"id": "silent", "on": "status", "test": "equals", "field": "state", "value": "NO REPLY", "hold_s": 5,
     "clear_s": 0, "level": "error", "text": "does not answer"},
    {"id": "fault", "on": "status", "test": "equals", "field": "state", "value": "fault", "hold_s": 0,
     "clear_s": 0, "level": "error", "text": "stopped with a fault"},
    {"id": "testpc_silent", "on": "testpc", "test": "equals", "field": "state", "value": "NO REPLY", "hold_s": 10,
     "clear_s": 0, "level": "error", "text": "agent does not answer"},
    {"id": "gpu_temperature", "on": "testpc", "test": "above", "field": "gpu.temperature.gpu", "value": 90.0,
     "hold_s": 10, "clear_s": 10, "level": "warning", "text": "GPU above {value:g} degC"},
]

_TESTS = {"above", "below", "full_scale", "flat", "equals", "not_equals"}
_ON = {"stats", "status", "testpc"}


def check_rules(rules) -> list[dict]:
    """The rules with defaults filled in. Raises ValueError naming the first thing wrong."""
    out, seen = [], set()
    for rule in rules:
        r = {"hold_s": 0.0, "clear_s": 0.0, "level": "warning", "text": "", "enabled": True, **rule}
        if not r.get("id") or r["id"] in seen:
            raise ValueError(f"every alarm rule needs its own id (got {r.get('id')!r})")
        seen.add(r["id"])
        if r.get("on") not in _ON:
            raise ValueError(f"rule {r['id']}: 'on' must be one of {sorted(_ON)}")
        if r.get("test") not in _TESTS:
            raise ValueError(f"rule {r['id']}: 'test' must be one of {sorted(_TESTS)}")
        if r["level"] not in ("warning", "error"):
            raise ValueError(f"rule {r['id']}: level must be warning or error")
        if r["test"] in ("above", "below", "equals", "not_equals") and ("field" not in r or "value" not in r):
            raise ValueError(f"rule {r['id']}: test '{r['test']}' needs 'field' and 'value'")
        if r["test"] == "full_scale" and r["on"] != "stats":
            raise ValueError(f"rule {r['id']}: full_scale applies to sensor statistics only")
        out.append(r)
    return out


def full_scale(cfg: dict, lib, device_id: str) -> float | None:
    """The end of a sensor's range in the unit its statistics come in, from the configuration.

    Accelerometers: ``settings.full_scale_g``. Microphones report in fractions of full scale, IMUs in
    raw 16-bit counts. None where the range is not known.
    """
    dev = cfg["devices"][device_id]
    kind = lib.part(dev["part"])["kind"]
    if kind == "accelerometer":
        return float(dev.get("settings", {}).get("full_scale_g") or 0) or None
    if kind == "microphone":
        return 1.0
    if kind == "imu":
        return 32767.0
    return None


def _field(event: dict, name: str):
    if name in event:                      # names such as "temperature.gpu" hold dots themselves
        return event[name]
    value, rest = event, name
    while rest and isinstance(value, dict):
        for cut in range(len(rest), 0, -1):
            head = rest[:cut]
            if head in value and (cut == len(rest) or rest[cut] == "."):
                value, rest = value[head], rest[cut + 1:]
                break
        else:
            return None
    return value if not rest else None


def _numbers(value) -> list[float]:
    items = value if isinstance(value, (list, tuple)) else [value]
    return [float(v) for v in items if isinstance(v, (int, float)) and not isinstance(v, bool)]


class Alarms:
    """Checks events against the rules and keeps the list of what is wrong now.

    ``devices`` is the display's device table (rigkit.live.rig_meta) with ``full_scale`` added where it
    is known. ``feed(event)`` returns the changes that event made: dicts with ``active`` True (raised)
    or False (cleared).
    """

    def __init__(self, rules=None, devices: dict | None = None, clock=time.time):
        self.devices = devices or {}
        self.clock = clock
        self._since: dict[tuple, float] = {}     # (rule, subject) -> when its condition began to hold
        self._gone: dict[tuple, float] = {}      # (rule, subject) -> when it stopped holding, while active
        self.active: dict[tuple, dict] = {}
        self.set_rules(DEFAULT_RULES if rules is None else rules)

    def set_rules(self, rules) -> list[dict]:
        self.rules = check_rules(rules)
        ids = {r["id"] for r in self.rules if r["enabled"]}
        for key in [k for k in self.active if k[0] not in ids]:      # a rule taken away takes its alarms along
            del self.active[key]
        return self.rules

    def _applies(self, rule: dict, event: dict) -> bool:
        if rule["on"] != event.get("kind"):
            return False
        subject = event.get("key", "")
        if rule["on"] == "stats":
            dev = self.devices.get(subject, {})
            return (not rule.get("kinds") or dev.get("kind") in rule["kinds"]) and (
                not rule.get("devices") or subject in rule["devices"]) and (
                not rule.get("nodes") or dev.get("node") in rule["nodes"])
        if rule["on"] == "status":
            return not rule.get("nodes") or subject in rule["nodes"]
        return True

    def _holds(self, rule: dict, event: dict):
        """(True/False/None when the event says nothing about it, the value seen)."""
        test = rule["test"]
        if rule.get("running_only") and event.get("state") != "running":
            return False, None
        if test == "full_scale":
            limit = self.devices.get(event.get("key", ""), {}).get("full_scale")
            peaks = [abs(v) for v in _numbers(event.get("min")) + _numbers(event.get("max"))]
            if not limit or not peaks:
                return None, None
            return max(peaks) >= float(rule.get("fraction", 0.98)) * limit, max(peaks)
        if test == "flat":
            spread = [hi - lo for lo, hi in zip(_numbers(event.get("min")), _numbers(event.get("max")))]
            if not spread:
                return None, None
            return max(spread) <= float(rule.get("value", 0.0)), max(spread)
        if rule["on"] == "stats" and rule["field"] == "peak":
            values = [abs(v) for v in _numbers(event.get("min")) + _numbers(event.get("max"))]
        else:
            got = _field(event, rule["field"])
            if test in ("equals", "not_equals"):
                if got is None and rule["field"] not in event:
                    return (False if test == "equals" else None), None
                return ((got == rule["value"]) == (test == "equals")), got
            values = _numbers(got)
        if not values:
            return None, None
        worst = max(values) if test == "above" else min(values)
        return (worst > float(rule["value"])) if test == "above" else (worst < float(rule["value"])), worst

    def feed(self, event: dict) -> list[dict]:
        now, changes = self.clock(), []
        for rule in self.rules:
            if not rule["enabled"] or not self._applies(rule, event):
                continue
            holds, value = self._holds(rule, event)
            if holds is None:
                continue
            subject = event.get("key") or rule["on"]
            key = (rule["id"], subject)
            if holds:
                self._gone.pop(key, None)
                began = self._since.setdefault(key, now)
                if key in self.active:
                    self.active[key]["value"] = value
                elif now - began >= float(rule["hold_s"]):
                    alarm = {"rule": rule["id"], "subject": subject, "level": rule["level"], "value": value,
                             "since": began, "active": True,
                             "text": f"{subject}: " + (rule["text"] or rule["id"]).format(**{"value": rule.get("value", 0)})}
                    self.active[key] = alarm
                    changes.append(dict(alarm))
            else:
                self._since.pop(key, None)
                if key in self.active:
                    gone = self._gone.setdefault(key, now)
                    if now - gone >= float(rule["clear_s"]):
                        alarm = self.active.pop(key)
                        self._gone.pop(key, None)
                        changes.append({**alarm, "active": False, "lasted_s": round(now - alarm["since"], 1)})
        return changes

    def table(self) -> list[dict]:
        """What is wrong now, errors first."""
        return sorted((dict(a) for a in self.active.values()), key=lambda a: (a["level"] != "error", a["since"]))
