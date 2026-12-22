# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Notebook menus for changing connections. Each applied change is checked, saved to the
configuration file, and redrawn; a change that would create a conflict is refused."""

from __future__ import annotations

from pathlib import Path

import ipywidgets as w

from . import config as cfgmod
from . import diagram
from .library import Library


def _set_options(dropdown, options, prefer=None) -> None:
    """Replace a dropdown's options and select ``prefer`` when it is offered, else the first."""
    options = list(options)
    dropdown.options = options
    values = [o[1] if isinstance(o, tuple) else o for o in options]
    if values:
        dropdown.value = prefer if prefer in values else values[0]


class ConnectionEditor:
    """``ConnectionEditor("configs/my_experiment.json").widget`` shows the menus and the drawings."""

    def __init__(self, cfg_path, lib: Library | None = None, on_change=None):
        self.path = Path(cfg_path)
        self.lib = lib or Library()
        self.cfg = cfgmod.load(self.path)
        self.on_change = on_change
        self._undo: list[dict] = []
        self.changes: list[tuple] = []

        style = {"description_width": "110px"}
        wide = w.Layout(width="420px")
        # Move a device to another bus
        self.dev = w.Dropdown(description="Sensor", style=style, layout=wide)
        self.target = w.Dropdown(description="Move to", style=style, layout=wide)
        self.address = w.Dropdown(description="I2C address", style=style, layout=wide)
        self.move_btn = w.Button(description="Move", button_style="primary")
        # Change one pin
        self.pin_dev = w.Dropdown(description="Sensor", style=style, layout=wide)
        self.pin_signal = w.Dropdown(description="Signal", style=style, layout=wide)
        self.pin_new = w.Dropdown(description="New pin", style=style, layout=wide)
        self.pin_btn = w.Button(description="Change pin", button_style="primary")
        # RS485 termination
        self.term_box = w.VBox()
        # Common
        self.undo_btn = w.Button(description="Undo last change", disabled=True)
        self.message = w.HTML()
        self.view = w.ToggleButtons(description="View", style=style)
        self.picture = w.HTML()

        self.dev.observe(self._on_device, names="value")
        self.pin_dev.observe(self._on_pin_device, names="value")
        self.pin_signal.observe(self._on_pin_signal, names="value")
        self.view.observe(lambda _: self._draw(), names="value")
        self.move_btn.on_click(lambda _: self.apply_move())
        self.pin_btn.on_click(lambda _: self.apply_pin())
        self.undo_btn.on_click(lambda _: self.undo())

        tabs = w.Tab([w.VBox([self.dev, self.target, self.address, self.move_btn]),
                      w.VBox([self.pin_dev, self.pin_signal, self.pin_new, self.pin_btn]),
                      self.term_box])
        for i, title in enumerate(["Move a sensor to another bus", "Change a pin", "RS485 termination"]):
            tabs.set_title(i, title)
        self.widget = w.VBox([tabs, w.HBox([self.undo_btn, self.message]), self.view, self.picture])
        self._refresh()

    # ---- menus follow the configuration ------------------------------------------
    def _refresh(self) -> None:
        movable = [d for d in self.cfg["devices"] if cfgmod.compatible_buses(self.cfg, self.lib, d)]
        _set_options(self.dev, movable, self.dev.value)
        with_pins = [d for d, dev in self.cfg["devices"].items() if dev.get("pins")]
        _set_options(self.pin_dev, with_pins, self.pin_dev.value)
        self._on_device(None)
        self._on_pin_device(None)
        boxes = []
        for link_id, link in self.cfg.get("links", {}).items():
            if link["type"] != "rs485":
                continue
            for st in link["stations"]:
                box = w.Checkbox(value=bool(st.get("termination")), indent=False,
                                 description=f"{link_id}: 120 Ω on at {st['node']}")
                box.observe(lambda change, l=link_id, n=st["node"]: self.apply_termination(l, n, change["new"]),
                            names="value")
                boxes.append(box)
        self.term_box.children = boxes
        views = ["Overview"] + [n for n in self.cfg["nodes"]
                                if self.lib.board(self.cfg["nodes"][n]["board"])["header"]["columns"]]
        _set_options(self.view, views, self.view.value)
        self.undo_btn.disabled = not self._undo
        self._draw()

    def _on_device(self, _):
        d = self.dev.value
        if not d:
            self.target.options, self.address.options = [], []
            return
        dev = self.cfg["devices"][d]
        options = []
        for t in cfgmod.compatible_buses(self.cfg, self.lib, d):
            label = self.cfg["buses"][t].get("label", t) if t in self.cfg["buses"] else f"new bus on {t.replace(':', ' port ')}"
            options.append((f"{t}: {label}" if t in self.cfg["buses"] else label, t))
        _set_options(self.target, options)
        addresses = self.lib.part(dev["part"]).get("i2c_addresses", [])
        _set_options(self.address, addresses, dev.get("address"))
        self.address.layout.display = "" if addresses else "none"

    def _on_pin_device(self, _):
        d = self.pin_dev.value
        _set_options(self.pin_signal, list(self.cfg["devices"][d].get("pins", {})) if d else [])
        self._on_pin_signal(None)

    def _on_pin_signal(self, _):
        d, s = self.pin_dev.value, self.pin_signal.value
        if not d or not s:
            self.pin_new.options = []
            return
        need = self.lib.part(self.cfg["devices"][d]["part"]).get("signals", {}).get(s, {}).get("needs", "digital")
        node = cfgmod.device_node(self.cfg, d)
        current = self.cfg["devices"][d]["pins"][s]
        _set_options(self.pin_new, [(f"{p} (free, {need}; now on {current})", p)
                                    for p in cfgmod.free_pins(self.cfg, self.lib, node, need)])

    # ---- applying changes -------------------------------------------------------------
    def _commit(self, new: dict, text: str) -> None:
        self._undo.append(self.cfg)
        for path, old, value in cfgmod.diff(self.cfg, new):
            self.changes.append((path, old, value))
        self.cfg = new
        cfgmod.save(new, self.path)
        self._say(f"{text}. Saved to {self.path.name}.", ok=True)
        self._refresh()
        if self.on_change:
            self.on_change(new)

    def _say(self, text: str, ok: bool) -> None:
        colour = "#1a7f37" if ok else "#b42318"
        self.message.value = f"<span style='color:{colour};font-weight:600'>{text}</span>"

    def apply_move(self) -> bool:
        d, t = self.dev.value, self.target.value
        if not d or not t:
            return False
        try:
            address = self.address.value if self.address.options else None
            new = cfgmod.move_device(self.cfg, self.lib, d, t, address=address)
        except cfgmod.ConfigError as exc:
            self._say(str(exc), ok=False)
            return False
        self._commit(new, f"Moved {d} to {new['devices'][d]['bus']}")
        return True

    def apply_pin(self) -> bool:
        d, s, p = self.pin_dev.value, self.pin_signal.value, self.pin_new.value
        if not (d and s and p):
            return False
        try:
            new = cfgmod.set_device_pin(self.cfg, self.lib, d, s, p)
        except cfgmod.ConfigError as exc:
            self._say(str(exc), ok=False)
            return False
        self._commit(new, f"{d} {s} is now on pin {p}")
        return True

    def apply_termination(self, link_id: str, node: str, on: bool) -> None:
        new = cfgmod.set_termination(self.cfg, link_id, node, on)
        if new != self.cfg:
            self._commit(new, f"Termination at {node} {'on' if on else 'off'}")
            warn = [p for p in cfgmod.validate(new, self.lib) if "termination" in p]
            if warn:
                self._say(warn[0], ok=False)

    def undo(self) -> None:
        if not self._undo:
            return
        self.cfg = self._undo.pop()
        cfgmod.save(self.cfg, self.path)
        self._say(f"Undone. Saved to {self.path.name}.", ok=True)
        self._refresh()
        if self.on_change:
            self.on_change(self.cfg)

    def _draw(self) -> None:
        view = self.view.value or "Overview"
        if view == "Overview":
            self.picture.value = diagram.overview_svg(self.cfg, self.lib)
        else:
            self.picture.value = diagram.pinmap_svg(self.cfg, self.lib, view)
