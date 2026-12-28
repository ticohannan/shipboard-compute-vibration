# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Who is master of the control bus, seen and switched from the orchestration computer.

Two computers can be the master: this one, through its own serial adapter (bench work), or the
bus service on another computer (``rigkit.bridge.BusService`` on the Pi), which this one then
reaches through that service's TCP door while its own adapter listens. Two masters at once
destroy each other's frames, and none at all leaves the loggers untimed, so a change of role is
done in a fixed order, each step checked:

to make the service master ("slave" here)     to make this computer master
1 this computer stops sending                  1 this computer stops listening, leaves the door
2 the service is told to be master             2 the service is told to be slave, and confirms
3 this computer's adapter starts listening     3 this computer listens: the line must be quiet
4 this computer connects to the door           4 this computer opens its adapter as master,
5 checks: door answers, heartbeat both ways      and sends time marks from its own clock
                                               5 checks: every station answers

``BusControl`` does this, holds the role, and is a source for ``heartbeat.Board``: its row shows
both roles and any sign of a conflict. ``diagnose`` lists what each side sees, with what to do.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from . import clocks, heartbeat
from .heartbeat import OK, Board, BusListener, Poller
from .portal import PortalClient, advice
from .protocol import FrameReader, Msg
from .transport import Bus, BusError

CONFLICT_WINDOW_S = 10.0


class _NoLine:
    """Transport of a bus that is between roles: every exchange fails at once with the reason."""

    def write(self, data: bytes) -> None:
        raise BusError("this computer is not connected to the bus: finish the role switch (notebook section 4.2)")

    def read(self, timeout: float) -> bytes:
        return b""

    def close(self) -> None:
        pass


class TimeMarker:
    """Sends a time mark every ``period_s`` from this computer's clock while it is the bus master,
    and reads the line between marks so that requests from another master are noticed."""

    def __init__(self, bus: Bus, period_s: float = 1.0, clock=clocks.time_ns):
        self.bus, self.period_s, self.clock = bus, period_s, clock
        self.sent = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> "TimeMarker":
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self.period_s):
            try:
                self.bus.sniff()
                self.bus.time_mark(self.sent + 1, self.clock)
                self.sent += 1
            except Exception:
                pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)


class BusControl:
    """This computer's role on the control bus.

    ``bus`` is the ``Bus`` the rig's cells use; a switch replaces its transport, so the cells go on
    working. ``open_serial()`` returns a transport on this computer's adapter and ``open_door()``
    one to the service's TCP door. ``portal`` is a ``PortalClient`` for the service, or None when
    there is none to ask. ``role`` is what ``bus`` is connected as now: ``master`` or ``slave``.
    """

    ROW = "bus roles"

    def __init__(self, bus: Bus, role: str, open_serial, open_door, portal: PortalClient | None, board: Board | None = None,
                 log=None, folder=None, me: str = "laptop", master: str = "pi", my_address: int = 16, master_address: int = 1,
                 link_id: str = "rs485", listener_factory=None, quiet_s: float = 1.5, settle_s: float = 8.0,
                 simulated: bool = False):
        self.bus, self.role, self.open_serial, self.open_door, self.portal = bus, role, open_serial, open_door, portal
        self.board, self.log, self.folder = board, log, Path(folder) if folder else None
        self.me, self.master, self.my_address, self.master_address, self.link_id = me, master, my_address, master_address, link_id
        self.listener_factory, self.quiet_s, self.settle_s, self.simulated = listener_factory, quiet_s, settle_s, simulated
        self.names = (f"{link_id}: {master} heard by {me}", f"{link_id}: {me} heard by {master}")
        self.listener: BusListener | None = None
        self.marker: TimeMarker | None = None
        self.closers: list = []
        self.steps: list[dict] = []
        self.clock_limit_ms: float | None = None
        self._widget = None
        self._lock = threading.Lock()
        self._portal_poll = Poller(f"{master} portal", self._ask_portal, period_s=2.0, lost_after=2) if portal else None

    # ---- board source --------------------------------------------------------------------------
    def start(self) -> "BusControl":
        if self._portal_poll:
            self._portal_poll.start()
        return self

    def stop(self) -> None:
        if self._portal_poll:
            self._portal_poll.stop()
        if self.marker:
            self.marker.stop()
        for close in self.closers:
            close()

    def _ask_portal(self) -> dict:
        return self.portal.state()

    def remote(self) -> dict | None:
        """The service's state as last read from its portal, or None when it does not answer."""
        poll = self._portal_poll
        return poll.last if poll and poll.state == OK else None

    def conflicts(self) -> list[str]:
        """Signs of a second master, from both ends of the line."""
        found, remote, now = [], self.remote(), time.monotonic()
        if self.role == "master" and remote and remote["role"] == "master":
            found.append(f"both {self.me} and {self.master} are set to master")
        if remote and remote.get("conflict"):
            found.append(f"{self.master} reports: {remote['conflict']}")
        if self.role == "master":
            live = [str(a) for a, v in self.bus.foreign.items() if now - v["last"] <= CONFLICT_WINDOW_S]
            if live:
                found.append(f"{self.me} is master and hears requests from address {', '.join(live)}")
        elif self.listener is not None:
            masters = self.listener.snapshot()["masters"]
            if len(masters) > 1:
                found.append(f"{self.me} hears more than one master: addresses {', '.join(masters)}")
        return found

    def snapshot(self) -> dict:
        remote, conflicts = self.remote(), self.conflicts()
        theirs = remote["role"] if remote else "unknown"
        if conflicts:
            state = "conflict"
        elif self.role == "slave" and theirs == "slave":
            state = "no master"
        elif self.role not in ("master", "slave"):
            state = "switching"
        elif theirs == "unknown" and self.role == "slave":
            state = "unknown"
        else:
            state = OK
        detail = f"{self.me} {self.role.upper()}, {self.master} {theirs.upper()}"
        if theirs == "unknown":
            detail += f" ({self.master}'s portal does not answer" + (")" if self.portal else ": none configured)")
        if conflicts:
            detail += "; " + "; ".join(conflicts)
        elif state == "no master":
            detail += "; nobody sends time marks"
        elif self.role == "master" and self.marker:
            detail += f"; {self.marker.sent} time marks sent from this computer's clock"
        age = self._portal_poll.snapshot()["age_s"] if self._portal_poll else None
        return {"link": self.ROW, "state": state, "age_s": age, "simulated": self.simulated, "detail": detail,
                "role": self.role, "remote_role": theirs, "conflicts": conflicts}

    # ---- entering and leaving a role -----------------------------------------------------------
    def attach(self) -> "BusControl":
        """Set up the background parts for the role ``bus`` already has. No switch is made."""
        if self.board is not None and self.ROW not in self.board.sources:
            self.board.add(self.ROW, self)
        if self.role == "slave":
            self._start_listening()
        else:
            self.marker = TimeMarker(self.bus).start()
        return self

    def _log_path(self, name: str):
        return self.folder / f"heartbeat_{self.link_id}_{name}.jsonl" if self.folder else None

    def _start_listening(self) -> None:
        if self.listener_factory:
            self.listener = self.listener_factory()
        else:
            self.listener = BusListener(None, self.my_address, self.me, self.master_address, reopen=self.open_serial,
                                        log_path=self._log_path("listener"), label=self.names[0], simulated=self.simulated)
        view = heartbeat.master_view_link(self.bus, self.master_address, self.my_address, self.names[1],
                                          self._log_path("master_view"), simulated=self.simulated)
        if self.board is not None:
            self.board.add(self.names[0], self.listener)
            self.board.add(self.names[1], view)
            self._clock_checks()
        else:
            self.listener.start()

    def refresh_clock_checks(self) -> None:
        self._clock_checks()

    def _clock_checks(self) -> None:
        """Rebuild the board's clock checks: their reference is the service when it is master, else this computer."""
        if self.board is None or self.clock_limit_ms is None:
            return
        for name, source in list(self.board.sources.items()):
            if isinstance(source, heartbeat.ClockCheck):
                self.board.sources.pop(name)
                self.board.states.pop(name, None)
        heartbeat.add_clock_checks(self.board, self.clock_limit_ms)

    def _stop_listening(self) -> None:
        if self.board is not None:
            for name in self.names:
                self.board.remove(name)
        elif self.listener is not None:
            self.listener.stop()
        self.listener = None

    def _detach(self) -> None:
        """Take this computer off the bus in whatever role it has."""
        if self.marker:
            self.marker.stop()
            self.marker = None
        self._stop_listening()
        with self.bus._lock:                  # not in the middle of an exchange
            old, self.bus.transport = self.bus.transport, _NoLine()
        try:
            old.close()
        except Exception:
            pass
        self.role = "switching"

    def _line_is_quiet(self) -> tuple[bool, str]:
        """Listen on this computer's adapter for ``quiet_s``. Quiet means no station sends requests."""
        try:
            port = self.open_serial()
        except Exception as exc:
            return False, f"cannot open this computer's adapter: {type(exc).__name__}: {exc}"
        reader, senders, end = FrameReader(), {}, time.monotonic() + self.quiet_s
        try:
            while time.monotonic() < end:
                for frame in reader.feed(port.read(0.05)):
                    if not frame.is_reply and frame.src != self.my_address:
                        senders[frame.src] = senders.get(frame.src, 0) + 1
        finally:
            port.close()
        if senders:
            return False, "still sending: " + ", ".join(f"address {a} ({n} requests in {self.quiet_s:g} s)" for a, n in senders.items())
        return True, f"no requests heard in {self.quiet_s:g} s" + (f" ({reader.errors} damaged frames)" if reader.errors else "")

    # ---- the switch --------------------------------------------------------------------------------
    def switch(self, target: str, force: bool = False) -> list[dict]:
        """Make this computer ``master`` or ``slave`` (the service takes the other role).

        Returns the steps taken, each ``{"step", "ok", "detail"}``. A step that fails ends the switch and
        the previous roles are put back. ``force`` goes on when the service cannot be told (it is off or
        absent); the quiet-line check still protects against a second master."""
        if target not in ("master", "slave"):
            raise ValueError("target must be 'master' or 'slave'")
        with self._lock:
            self.steps = []
            if target == self.role:      # already there: make sure the other side has the matching role
                self._step(f"{self.me} is already {target}", True)
                other = "slave" if target == "master" else "master"
                ok, detail = self._tell(other)
                self._step(f"{self.master} is told to be {other}", ok or (force and target == "master"), detail)
            elif target == "slave":
                self._to_slave(force)
            else:
                self._to_master(force)
            if self.board is not None:
                self.board.refresh()
            return self.steps

    def _step(self, text: str, ok: bool, detail: str = "") -> bool:
        entry = {"step": f"{len(self.steps) + 1}. {text}", "ok": ok, "detail": detail}
        self.steps.append(entry)
        if self.log:
            self.log("bus role step", **entry, simulated=self.simulated)
        return ok

    def _tell(self, role: str) -> tuple[bool, str]:
        if self.portal is None:
            return False, f"no portal configured for {self.master}"
        try:
            state = self.portal.set_role(role)
            if self._portal_poll:
                self._portal_poll.poll_once()
            return state["role"] == role, f"{self.master} reports role {state['role']}"
        except Exception as exc:
            if "answered 403" in str(exc):
                return False, (f"{self.master} wants its PIN ({exc}). Type it in the PIN box, or set PI_TOKEN; "
                               f"on {self.master}, `python3 rig_pi.py pin` shows it")
            return False, f"{self.master}'s portal does not answer: {type(exc).__name__}: {exc}"

    def _open_as_master(self) -> None:
        self.bus.transport = self.open_serial()
        self.bus.foreign.clear()
        self.marker = TimeMarker(self.bus).start()
        self.role = "master"
        self._clock_checks()

    def _open_as_slave(self) -> None:
        self.bus.transport = self.open_door()
        self.role = "slave"
        self._start_listening()

    def _to_slave(self, force: bool) -> None:
        self._detach()
        self._step(f"{self.me} stops sending and closes its adapter as master", True)
        ok, detail = self._tell("master")
        if not self._step(f"{self.master} is told to be master", ok, detail):
            quiet, heard = self._line_is_quiet()
            if quiet:
                self._open_as_master()
            self._step(f"put back: {self.me} is master again", quiet, heard)
            return
        try:
            self._open_as_slave()
            self._step(f"{self.me}'s adapter listens; {self.me} connects to {self.master}'s door", True)
        except Exception as exc:
            self._step(f"{self.me} connects to {self.master}'s door", False, f"{type(exc).__name__}: {exc}")
            return
        self._verify_slave()

    def _verify_slave(self) -> None:
        try:
            rtt = self.bus.ping(self.master_address)
            self._step(f"{self.master} answers through its door", True, f"{1000 * rtt:.0f} ms")
        except Exception as exc:
            self._step(f"{self.master} answers through its door", False, str(exc))
        end = time.monotonic() + self.settle_s
        hears = heard = False
        while time.monotonic() < end and not (hears and heard):
            hears = self.listener.snapshot()["state"] == OK
            try:
                peer = self.bus.request_json(self.master_address, Msg.SELFTEST, {"test": "bus_peers"})["peers"].get(str(self.my_address))
                heard = bool(peer and peer["answering"])
            except Exception:
                heard = False
            time.sleep(0.2)
        self._step(f"serial heartbeat: {self.me} hears {self.master}'s time marks", hears,
                   self.listener.snapshot()["detail"])
        self._step(f"serial heartbeat: {self.master} gets answers from {self.me}", heard,
                   "" if heard else f"{self.master} does not hear address {self.my_address}: adapter, wiring, or "
                   f"{self.my_address} missing from its heartbeat_addresses")
        conflicts = self.conflicts()
        self._step("no second master", not conflicts, "; ".join(conflicts))

    def _to_master(self, force: bool) -> None:
        self._detach()
        self._step(f"{self.me} stops listening and leaves {self.master}'s door", True)
        ok, detail = self._tell("slave")
        if not ok and force:
            self._step(f"{self.master} is told to be slave", True, f"skipped (force): {detail}")
        elif not self._step(f"{self.master} is told to be slave", ok, detail):
            self._put_back_slave("if it is switched off or not on the LAN, repeat with force")
            return
        quiet, heard = self._line_is_quiet()
        if not self._step(f"the line is quiet before {self.me} starts", quiet, heard):
            self._put_back_slave("another station is acting as master: find it before trying again")
            return
        try:
            self._open_as_master()
            self._step(f"{self.me} opens its adapter as master and sends time marks from its own clock", True)
        except Exception as exc:
            self._step(f"{self.me} opens its adapter as master", False, f"{type(exc).__name__}: {exc}")
            return
        try:
            rtt = self.bus.ping(self.master_address)
            self._step(f"{self.master} answers on the serial line as a slave", True, f"{1000 * rtt:.0f} ms")
        except Exception as exc:
            self._step(f"{self.master} answers on the serial line as a slave", bool(force), str(exc))

    def _put_back_slave(self, note: str) -> None:
        ok, detail = self._tell("master")
        try:
            self._open_as_slave()
            self._step(f"put back: {self.master} master, {self.me} listening", ok, f"{detail}; {note}")
        except Exception as exc:
            self._step(f"put back: {self.me} listening", False, f"{type(exc).__name__}: {exc}; {note}")

    # ---- diagnosis ---------------------------------------------------------------------------------
    def diagnose(self):
        """What each side sees, one finding per row, with what to do about it."""
        import pandas as pd

        if self._portal_poll:
            self._portal_poll.poll_once()
        remote, rows = self.remote(), []

        def row(check, finding, ok, todo=""):
            rows.append({"check": check, "finding": finding, "ok": bool(ok), "what to do": "" if ok else todo})

        row(f"{self.me}: role", self.role, self.role in ("master", "slave"),
            "a switch did not finish: press the button for the role wanted again")
        row(f"{self.master}: role (asked over the LAN)", remote["role"] if remote else "no answer", remote is not None,
            f"check the LAN and that the service runs on {self.master} (systemctl status rig-pi); its page is "
            f"{self.portal.url if self.portal else 'not configured'}")
        if remote:
            masters = [n for n, r in ((self.me, self.role), (self.master, remote["role"])) if r == "master"]
            row("exactly one master", ", ".join(masters) or "none", len(masters) == 1,
                "both master: press the button for the role wanted, which stops one of them first. None: the same; "
                "the loggers are untimed until one starts")
            row(f"{self.master} hears a second master", remote["conflict"] or "no", not remote["conflict"],
                "something else sends requests: another notebook or program on this computer's port, or a third station")
            for text in advice(remote):
                row(f"{self.master} advises", text, False, "see the text")
        now = time.monotonic()
        if self.role == "master":
            live = {a: v for a, v in self.bus.foreign.items() if now - v["last"] <= CONFLICT_WINDOW_S}
            row(f"{self.me} hears a second master", ", ".join(f"address {a} ({v['frames']} requests)" for a, v in live.items()) or "no",
                not live, f"address {self.master_address} is {self.master}: switch it to slave (its page, or the button here). "
                "Any other address: find that station")
            stats = self.bus.stats
            row("requests answered", f"{stats['requests'] - stats['timeouts']} of {stats['requests']}, retries {stats['retries']}, "
                f"damaged frames {self.bus.crc_errors}", stats["timeouts"] == 0 and self.bus.crc_errors == 0,
                "timeouts with damaged frames point at collisions (second master) or wiring; timeouts alone at a station that is off")
        elif self.listener is not None:
            snap = self.listener.snapshot()
            row(f"{self.me}: adapter as listening station", snap["state"] + ": " + snap["detail"], snap["state"] == OK,
                "port error: another program holds the port, or the adapter is unplugged. silent: no master is sending, "
                "or the A and B wires are open or swapped")
            row(f"{self.me} hears one master", ", ".join(f"address {a}" for a in snap["masters"]) or "none",
                len(snap["masters"]) == 1, "none: nobody is master. Two: stop one of them")
            if self.board is not None and self.names[1] in self.board.sources:
                view = self.board.sources[self.names[1]].snapshot()
                row(f"{self.master} gets heartbeat answers from {self.me}", view["state"] + ": " + view["detail"],
                    view["state"] == OK, "the laptop hears but is not heard: transmit side of its adapter, direction "
                    "switching, or its address missing from heartbeat_addresses on the Pi")
        return pd.DataFrame(rows, columns=["check", "finding", "ok", "what to do"])

    # ---- notebook ------------------------------------------------------------------------------------
    def steps_table(self):
        import pandas as pd

        return pd.DataFrame(self.steps, columns=["step", "ok", "detail"])

    def widget(self):
        """Role line, a button per role, a diagnose button, and the steps of the latest switch."""
        import ipywidgets as w
        from IPython.display import display

        status = w.HTML()
        to_slave = w.Button(description=f"{self.master.capitalize()} is master (runs)", button_style="primary",
                            layout=w.Layout(width="auto"))
        to_master = w.Button(description=f"{self.me.capitalize()} is master (bench)", layout=w.Layout(width="auto"))
        force = w.Checkbox(description=f"force: {self.master} is off or absent", indent=False, layout=w.Layout(width="auto"))
        check = w.Button(description="Diagnose", layout=w.Layout(width="auto"))
        pin = w.Password(placeholder=f"{self.master} PIN", layout=w.Layout(width="9em"),
                         value=str(self.portal.token) if self.portal and self.portal.token else "")
        out = w.Output()

        def show():
            snap = self.snapshot()
            colour = Board.COLOURS.get(snap["state"], "#cf222e")
            status.value = (f"<span style='background:{colour};color:#fff;padding:2px 10px;border-radius:3px;font-weight:600'>"
                            f"{snap['state'].upper()}</span> &nbsp; {snap['detail']}" + (" (simulated)" if self.simulated else ""))

        def run(target):
            def handler(_):
                if self.portal is not None and pin.value:
                    self.portal.token = pin.value
                with out:
                    out.clear_output(wait=True)
                    print(f"Switching: {self.me} becomes {target} ...")
                    self.switch(target, force=force.value)
                    out.clear_output(wait=True)
                    display(self.steps_table())
                    if not all(s["ok"] for s in self.steps):
                        print("A step failed. Press Diagnose for what each side sees.")
                show()
            return handler

        def diagnose(_):
            with out:
                out.clear_output(wait=True)
                display(self.diagnose())
            show()

        to_slave.on_click(run("slave"))
        to_master.on_click(run("master"))
        check.on_click(diagnose)
        show()
        self._widget = status
        return w.VBox([status, w.HBox([to_slave, to_master, pin, force, check]), out])


def connect(cfg: dict, rig, board: Board, log=None, folder=None, practice: bool = False, bus_url: str | None = None,
            port: str | None = None, portal_port: int = 5480, token: str | None = None, link_id: str = "rs485",
            lan_id: str = "lan", me: str = "laptop", master: str = "pi", node_time: bool = True,
            clock_limit_ms: float | None = 50.0) -> BusControl:
    """Set up role control, the serial heartbeat and the per-node time rows on ``board`` for a connected rig
    (and a ``pps:`` row for every node with a GPS PPS input in the configuration).

    Real rig: the role is the one ``rig`` was connected with (``bus_url`` starting ``socket://`` means the
    service is master and this computer listens). Practice mode: the rig's simulated nodes keep their
    in-process bus, on which this computer sends time marks, and role switching runs on a separate pretend
    line with a pretend service, so every button can be tried."""
    link = cfg["links"][link_id]
    stations = {st["node"]: st for st in link["stations"]}
    mine, theirs = stations[me], stations[master]
    folder = Path(folder) if folder else None
    if practice:
        control = _practice(cfg, board, log, folder, link_id, me, master)
        marker = TimeMarker(rig.bus).start()        # the simulated nodes are timed by this computer
        control.closers.append(marker.stop)
    else:
        from .transport import SerialTransport

        ips = {st["node"]: st["ip"] for st in cfg["links"][lan_id]["stations"]}
        door = bus_url if (bus_url or "").startswith("socket://") else f"socket://{ips[master]}:5485"
        control = BusControl(rig.bus, "slave" if (bus_url or "").startswith("socket://") else "master",
                             lambda: SerialTransport(port or mine["port"], link["baud"]),
                             lambda: SerialTransport(door, link["baud"]),
                             PortalClient(f"http://{ips[master]}:{portal_port}", token), board, log, folder, me, master,
                             mine["address"], theirs["address"], link_id)
    control.clock_limit_ms = clock_limit_ms
    control.attach()
    if node_time:
        for node in rig.remote_nodes():
            board.add(f"time: {node}", heartbeat.node_time_link(
                rig.bus, node, rig.addresses[node], folder / f"time_{node}.jsonl" if folder else None, simulated=practice))
        for node in sorted({dev.get("node") for dev in cfg["devices"].values() if dev.get("part") == "pps_input"}
                           & set(rig.remote_nodes())):
            board.add(f"pps: {node}", heartbeat.node_pps_link(
                rig.bus, node, rig.addresses[node], folder / f"pps_{node}.jsonl" if folder else None, simulated=practice))
    return control


def _practice(cfg, board, log, folder, link_id, me, master) -> BusControl:
    """A pretend line in this process: a bus service with its portal, one simulated logger, and this
    computer's two ways onto the line."""
    from .bridge import BusService
    from .portal import Portal
    from .simnode import SimNode
    from .transport import Wire

    link = cfg["links"][link_id]
    stations = {st["node"]: st for st in link["stations"]}
    mine, theirs = stations[me], stations[master]
    wire = Wire()
    service = BusService(wire.tap(), node=SimNode(theirs["address"], master, {}), address=theirs["address"],
                         baud=link["baud"], sync_period_s=1.0, host="127.0.0.1", port=0)
    service.heartbeat_addresses, service.heartbeat_period_s = [mine["address"]], 1.0
    service.start()
    portal = Portal(service, f"{master} (practice)")
    server = portal.serve("127.0.0.1", 0)
    other = next((st for st in link["stations"] if st["node"] not in (me, master)), None)
    extra = BusListener(wire.tap(), other["address"], node=SimNode(other["address"], other["node"], {})).start() if other else None
    control = BusControl(Bus(heartbeat._DirectDoor(service), mine["address"], timeout=1.0, retries=0), "slave",
                         wire.tap, lambda: heartbeat._DirectDoor(service),
                         PortalClient(f"http://127.0.0.1:{server.server_address[1]}"), board, log, folder, me, master,
                         mine["address"], theirs["address"], link_id, quiet_s=1.3, simulated=True)
    control.practice_service, control.practice_wire, control.practice_portal = service, wire, portal
    control.closers += [portal.stop, service.stop] + ([extra.stop] if extra else [])
    return control
