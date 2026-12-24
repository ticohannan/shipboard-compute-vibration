# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A view of a bus service for people: a web page, a JSON interface and a terminal view.

The computer that runs ``rigkit.bridge.BusService`` (the Raspberry Pi of the rig) needs no screen.
``Portal`` serves, on the test LAN,

``GET  /``             a page that reloads itself: role, signs of a second master, the stations it
                       polls, counters of the line, and the steps to switch role, with two buttons
``GET  /api/state``    the same as JSON (``BusService.state`` plus ``advice``)
``POST /api/role``     ``{"role": "master"}`` or ``{"role": "slave"}``; also accepts the page's form
``GET  /api/time``     the node's time self-tests (``pps``, ``gps``, ``chrony``), which take a few seconds

Reading needs nothing. A role change needs the PIN when one is set (header ``X-Rig-Token``, or the
page's field): a shared word or number kept in a file on the service's computer, made up at first
start when none exists. Five wrong tries in a row lock role changes for 30 s. The PIN travels
unencrypted, like everything on this page: it keeps a role change from being made by accident or
by someone who was not told the PIN, on a closed LAN; it is not protection on an open network.

Any number of browsers, terminals and notebooks can use the portal at the same time: every request
is served on its own thread, and the terminal view is itself a client of the same interface. The
state names who changed the role last.

``PortalClient`` is the other side, used by the orchestration notebook and by the terminal view::

    python -m rigkit.portal status            one screen of text, for an SSH session
    python -m rigkit.portal watch             the same, redrawn every second
    python -m rigkit.portal role slave        switch, then print what to do on the other computer
    python -m rigkit.portal time              GPS, PPS and chrony checks
    python -m rigkit.portal pin               show the PIN (read from the PIN file on this computer)
    python -m rigkit.portal pin new           make up a new one; it holds from the next request on

``--url`` names another computer's portal (default ``http://127.0.0.1:5480``).
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TIME_TESTS = ("pps", "gps", "chrony")
MAX_WRONG, LOCK_S = 5, 30.0


def read_pin(path) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def new_pin(path) -> str:
    """Write a new six-digit PIN to ``path``, readable by its owner only, and return it."""
    pin = f"{secrets.randbelow(10**6):06d}"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(pin + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return pin


def ensure_pin(path) -> str:
    return read_pin(path) or new_pin(path)


def _clock(utc_ns: int) -> str:
    return datetime.fromtimestamp(utc_ns / 1e9, timezone.utc).strftime("%H:%M:%S")


def _ago(seconds: float) -> str:
    return f"{seconds:.0f} s" if seconds < 120 else f"{seconds / 60:.0f} min" if seconds < 7200 else f"{seconds / 3600:.1f} h"


SIMPLEST = ("Simplest: in the orchestration notebook, section 4.2, press the button for the role wanted. "
            "It does these steps in order over the LAN and checks each one. By hand:")


def switch_steps(role: str, here: str = "this computer", other: str = "the orchestration laptop") -> list[str]:
    """The steps to leave ``role``, in the order that keeps two masters off the line: the old
    master stops first, the new one starts second."""
    if role == "master":
        return [f"On {here}: switch to slave (the page's button, or `rig_pi.py role slave`). It stops time marks, "
                "heartbeats and polls at once and only answers from then on.",
                f"Check here that the role reads SLAVE.",
                f"On {other}: notebook section 4.2, \"Laptop is master\". It listens first and refuses to start "
                "while it still hears a master.",
                "Check here that exactly one master is heard, and in the notebook that every node answers."]
    return [f"On {other}: notebook section 4.2, \"Pi is master\". The laptop stops sending and becomes a listening station. "
            "Or close the program that holds its RS485 port.",
            "Check here that no master is heard any more (the line below goes quiet within 10 s).",
            f"On {here}: switch to master (the page's button, or `rig_pi.py role master`). Time marks start at once.",
            "Check that the stations answer and, in the notebook, that both serial heartbeat rows are OK."]


def advice(state: dict) -> list[str]:
    """Plain-language findings for a state, most urgent first. Empty when nothing needs doing."""
    out = []
    role, hb = state["role"], set(state.get("heartbeat_addresses") or [])
    if state.get("conflict"):
        if role == "master":
            out.append(f"TWO MASTERS: {state['conflict']}. Their frames collide and both lose data. Decide which one is "
                       "master. To keep this one: on the other computer stop the program that sends (notebook section 4.2, "
                       "\"Pi is master\"). To give way: switch this one to slave.")
        else:
            out.append(f"TWO MASTERS: {state['conflict']}. This station is a slave and is not one of them: "
                       "stop one of the two senders.")
    if role == "slave":
        live = [a for a, v in state["masters_heard"].items() if v["age_s"] <= 10]
        if not live:
            out.append("NO MASTER: this station is a slave and hears no requests. Nobody sends time marks, so the loggers "
                       "are not being timed. Make the laptop master (notebook section 4.2) or switch this one to master.")
        if state.get("clients") and state["line"].get("refused_as_slave"):
            out.append(f"{state['line']['refused_as_slave']} frames from the TCP door were not put on the line because this "
                       "station is a slave. A notebook still set to reach the bus through this door gets no answers: "
                       "switch roles in notebook section 4.2.")
    else:
        for addr, peer in state["peers"].items():
            if peer["answering"] is False:
                what = ("its adapter is unplugged, the notebook is not listening (section 4.1), or the A and B wires are swapped"
                        if int(addr) in hb else "no power, wrong address, or wiring")
                out.append(f"Address {addr} does not answer ({peer['missed_run']} in a row): {what}.")
        if state["line"]["frame_errors"]:
            out.append(f"{state['line']['frame_errors']} damaged frames heard between exchanges: check termination at the two "
                       "cable ends only, line bias, ground, then a lower baud rate. Many of them together with silent "
                       "stations also fits a second master.")
    if state["line"]["echoes"]:
        out.append(f"{state['line']['echoes']} of this station's own frames came back: its adapter echoes. Harmless; they are ignored.")
    return out


def render_text(state: dict, name: str = "bus service") -> str:
    """One screen of text for a terminal."""
    now = state["utc_ns"]
    lines = [f"{name}  address {state['address']}  {state['baud']} baud  {_clock(now)} UTC", "",
             f"ROLE: {state['role'].upper()}  since {_clock(state['role_since_utc_ns'])} UTC "
             f"({_ago((now - state['role_since_utc_ns']) / 1e9)})" + (f", set by {state['role_by']}" if state.get("role_by") else "")]
    if state["role"] == "master":
        lines.append(f"  starts every exchange: {state['sync_sent']} time marks sent, {state['requests']} requests, "
                     f"{state['no_reply']} unanswered; door clients so far {state['clients']}")
    else:
        heard = ", ".join(f"address {a} ({v['frames']} requests, latest {v['age_s']} s ago)"
                          for a, v in state["masters_heard"].items()) or "none"
        lines.append(f"  sends nothing of its own; answered {state['line']['answered_as_slave']} requests; masters heard: {heard}")
    lines += ["", "CONFLICT: " + (state["conflict"] or "none")]
    if state["peers"]:
        lines += ["", "addr  heartbeat  answering  answered/asked  latest      round trip"]
        for addr, p in state["peers"].items():
            answering = {True: "yes", False: "NO", None: "-"}[p["answering"]]
            latest = "-" if p["age_s"] is None else f"{p['age_s']} s ago"
            rtt = "-" if p["rtt_ms"] is None else f"{p['rtt_ms']} ms"
            lines.append(f"{addr:>4}  {'yes' if p['hb'] else 'no':9}  {answering:9}  {p['replies']:>6}/{p['polls']:<7}  {latest:10}  {rtt}")
    line = state["line"]
    lines += ["", f"line: damaged frames {line['frame_errors']}, late replies {line['late_replies']}, own echoes {line['echoes']}"]
    found = state.get("advice", advice(state))
    lines += [""] + (["WHAT TO DO"] + [f"  - {text}" for text in found] if found else ["Nothing needs doing."])
    lines += ["", f"TO SWITCH TO {'SLAVE' if state['role'] == 'master' else 'MASTER'}", "  " + SIMPLEST]
    lines += [f"  {i}. {step}" for i, step in enumerate(switch_steps(state["role"]), 1)]
    return "\n".join(lines)


def render_live(state: dict, name: str) -> str:
    """The part of the page that changes: fetched again every 2 s by the page's own script."""
    role = state["role"]
    colour = "#1a7f37" if not state["conflict"] else "#cf222e"
    found = state.get("advice", advice(state))
    rows = "".join(
        f"<tr><td>{escape(a)}</td><td>{'yes' if p['hb'] else 'no'}</td>"
        f"<td>{ {True: 'yes', False: '<b>NO</b>', None: '-'}[p['answering']] }</td><td>{p['replies']} / {p['polls']}</td>"
        f"<td>{'-' if p['age_s'] is None else str(p['age_s']) + ' s ago'}</td><td>{'-' if p['rtt_ms'] is None else p['rtt_ms']}</td></tr>"
        for a, p in state["peers"].items())
    heard = ", ".join(f"address {escape(a)} ({v['frames']} requests, latest {v['age_s']} s ago)"
                      for a, v in state["masters_heard"].items()) or "none"
    detail = (f"{state['sync_sent']} time marks sent, {state['requests']} requests, {state['no_reply']} unanswered"
              if role == "master" else f"sends nothing of its own; masters heard: {heard}")
    by = f", set by {escape(state['role_by'])}" if state.get("role_by") else ""
    line = state["line"]
    return f"""<h2>{escape(name)} <small>address {state['address']}, {state['baud']} baud, {_clock(state['utc_ns'])} UTC</small></h2>
<p><span class="role" style="background:{colour}">RS485 {role.upper()}</span> since {_clock(state['role_since_utc_ns'])} UTC
({_ago((state['utc_ns'] - state['role_since_utc_ns']) / 1e9)}){by}<br>{detail}</p>
<p><b>Conflict:</b> {escape(state['conflict'] or 'none')}</p>
{''.join(f'<div class="warn">{escape(text)}</div>' for text in found) or '<p>Nothing needs doing.</p>'}
<h3>Stations this service asks</h3>
<table><tr><th>address</th><th>heartbeat</th><th>answering</th><th>answered / asked</th><th>latest</th><th>round trip (ms)</th></tr>{rows}</table>
<p><small>line: damaged frames {line['frame_errors']}, late replies {line['late_replies']}, own echoes {line['echoes']}</small></p>
<h3>To switch to {'slave' if role == 'master' else 'master'}</h3>
<p>{escape(SIMPLEST)}</p>
<ol>{''.join('<li>' + escape(step).replace('`', '') + '</li>' for step in switch_steps(role))}</ol>"""


def render_html(state: dict, name: str, pin_needed: bool, message: str = "") -> str:
    """The whole page. The form with the PIN field stays put while the part above it is refreshed,
    so a PIN being typed is not lost; without scripts the page still works and is reloaded by hand."""
    pin = ("<label>PIN <input name='token' type='password' size='8' autocomplete='off' inputmode='numeric'></label> "
           if pin_needed else "")
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(name)}: RS485 {state['role']}</title>
<style>body{{font:15px system-ui,sans-serif;max-width:52em;margin:1.2em auto;padding:0 1em;color:#1f2328;background:#fff}}
@media(prefers-color-scheme:dark){{body{{color:#e6edf3;background:#0d1117}}}}
.role{{display:inline-block;color:#fff;font-weight:700;font-size:1.5em;padding:.2em .7em;border-radius:6px}}
table{{border-collapse:collapse}}td,th{{padding:3px 12px;border-bottom:1px solid #8885;text-align:left}}
.warn{{border-left:5px solid #cf222e;padding:.4em .8em;margin:.5em 0}}button{{font-size:1em;padding:.4em 1em;margin-right:.5em}}
small{{opacity:.7}}</style></head><body>
<div id="live">{render_live(state, name)}</div>
{f'<p><b>{escape(message)}</b></p>' if message else ''}
<form method="post" action="/api/role">{pin}
<button name="role" value="master">Switch this station to MASTER</button>
<button name="role" value="slave">Switch this station to SLAVE</button></form>
<p><a href="/api/time">GPS, PPS and chrony checks</a> (takes a few seconds) &middot; <a href="/api/state">state as JSON</a>
&middot; <span id="age"><a href="/">reload</a></span></p>
<script>
setInterval(function () {{
  fetch("/live", {{cache: "no-store"}}).then(function (r) {{ return r.text(); }}).then(function (t) {{
    document.getElementById("live").innerHTML = t; document.getElementById("age").textContent = "live";
  }}).catch(function () {{ document.getElementById("age").textContent = "NO ANSWER FROM THE SERVICE"; }});
}}, 2000);
</script></body></html>"""


class Portal:
    def __init__(self, service, name: str = "bus service", token: str | None = None, token_file=None):
        """``token`` is a fixed PIN; ``token_file`` a file that holds it and is read at every role change,
        so a new PIN holds at once. With neither, role changes need no PIN."""
        self.service, self.name, self.token, self.token_file = service, name, token, token_file
        self.server: ThreadingHTTPServer | None = None
        self._wrong, self._locked_until = 0, 0.0
        self._guard = threading.Lock()

    def pin(self) -> str | None:
        return self.token or (read_pin(self.token_file) if self.token_file else None)

    def check_pin(self, given: str | None) -> None:
        """Raises PermissionError when the PIN is needed and wrong, or when too many wrong ones came."""
        pin = self.pin()
        if pin is None:
            return
        with self._guard:
            wait = self._locked_until - time.monotonic()
            if wait > 0:
                raise PermissionError(f"too many wrong PINs: role changes are locked for another {wait:.0f} s")
            if given is not None and hmac.compare_digest(str(given).encode("utf-8"), pin.encode("utf-8")):
                self._wrong = 0
                return
            if not given:                         # none sent: asked for, but not counted as a wrong try
                raise PermissionError("this needs the PIN")
            self._wrong += 1
            if self._wrong >= MAX_WRONG:
                self._wrong, self._locked_until = 0, time.monotonic() + LOCK_S
            raise PermissionError("wrong PIN")

    def state(self) -> dict:
        state = self.service.state()
        state["name"] = self.name
        state["pin_needed"] = self.pin() is not None
        state["advice"] = advice(state)
        return state

    def time_checks(self) -> dict:
        node = self.service.node
        if node is None:
            return {"error": "this service has no node of its own"}
        out = {}
        for test in TIME_TESTS:
            try:
                out[test] = node.selftest({"test": test})
            except Exception as exc:
                out[test] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return out

    def serve(self, host: str = "0.0.0.0", port: int = 5480) -> ThreadingHTTPServer:
        portal = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code: int, body: bytes, kind: str = "application/json", headers: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj, default=str).encode("utf-8"))

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                if url.path == "/":
                    message = urllib.parse.parse_qs(url.query).get("m", [""])[0]
                    page = render_html(portal.state(), portal.name, portal.pin() is not None, message)
                    return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
                if url.path == "/live":
                    return self._send(200, render_live(portal.state(), portal.name).encode("utf-8"), "text/html; charset=utf-8")
                if url.path == "/api/state":
                    return self._json(200, portal.state())
                if url.path == "/api/time":
                    return self._json(200, portal.time_checks())
                self._json(404, {"error": "unknown path", "paths": ["/", "/api/state", "/api/role", "/api/time"]})

            def do_POST(self):
                if self.path != "/api/role":
                    return self._json(404, {"error": "POST serves /api/role only"})
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                form = "json" not in (self.headers.get("Content-Type") or "")
                try:
                    args = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode("utf-8")).items()} if form else json.loads(raw or b"{}")
                    if args.get("role") not in ("master", "slave"):
                        raise ValueError("role must be 'master' or 'slave'")
                    portal.check_pin(self.headers.get("X-Rig-Token") or args.get("token"))
                    who = (self.headers.get("X-Rig-Client") or ("page" if form else "interface"))[:40]
                    portal.service.set_role(args["role"], by=f"{who} at {self.client_address[0]}")
                except PermissionError as exc:
                    if form:
                        return self._send(303, b"", headers={"Location": "/?m=" + urllib.parse.quote(f"Not switched: {exc}")})
                    return self._json(403, {"error": str(exc)})
                except (ValueError, AttributeError) as exc:
                    return self._json(400, {"error": str(exc)})
                if form:
                    return self._send(303, b"", headers={"Location": "/"})
                self._json(200, portal.state())

        self.server = ThreadingHTTPServer((host, port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self.server

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


class PortalClient:
    """Reads and switches a bus service through its portal."""

    def __init__(self, url: str, token: str | None = None, timeout: float = 3.0, client: str = "notebook"):
        self.url, self.token, self.timeout, self.client = url.rstrip("/"), token, timeout, client

    def _call(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        headers = {"Content-Type": "application/json", "X-Rig-Client": self.client}
        if self.token:
            headers["X-Rig-Token"] = str(self.token)
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.url + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise IOError(f"portal answered {exc.code}: {exc.read().decode('utf-8', 'replace')}") from None

    def state(self) -> dict:
        return self._call("/api/state")

    def set_role(self, role: str) -> dict:
        return self._call("/api/role", {"role": role})

    def time_checks(self) -> dict:
        return self._call("/api/time", timeout=30.0)


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m rigkit.portal", description="Terminal view of a bus service's portal.")
    parser.add_argument("command", choices=["status", "watch", "role", "time", "pin"])
    parser.add_argument("role", nargs="?", choices=["master", "slave", "new"])
    parser.add_argument("--url", default="http://127.0.0.1:5480")
    parser.add_argument("--token", help="the PIN; default: read from --token-file")
    parser.add_argument("--token-file", help="the service's PIN file on this computer")
    parser.add_argument("--seconds", type=float, default=0, help="watch: stop after this long; 0 runs until Ctrl-C")
    args = parser.parse_args(argv)
    if args.command == "pin":
        if not args.token_file:
            print("No PIN file is known here: the PIN is the portal_token in the service's settings, or none is set.")
            return 1
        try:
            pin = new_pin(args.token_file) if args.role == "new" else read_pin(args.token_file)
        except OSError as exc:
            print(f"Cannot write {args.token_file}: {exc}")
            return 1
        if pin is None:
            print(f"Cannot read {args.token_file}: run this as the user the service runs as, or with sudo.")
            return 1
        print(f"PIN for role changes{' (new)' if args.role == 'new' else ''}: {pin}\n"
              "Needed on the web page and as PI_TOKEN in the notebook. Commands in this terminal read it themselves.")
        return 0
    token = args.token or (read_pin(args.token_file) if args.token_file else None)
    client = PortalClient(args.url, token, client="terminal")
    try:
        if args.command == "role":
            if args.role not in ("master", "slave"):
                parser.error("role needs 'master' or 'slave'")
            before = client.state()
            if before["role"] != args.role and args.role == "master" and any(v["age_s"] <= 10 for v in before["masters_heard"].values()):
                print("Not switched: another master is still heard on the line "
                      f"({', '.join('address ' + a for a in before['masters_heard'])}). Stop it first:")
                print("  " + switch_steps("slave")[0])
                return 2
            state = client.set_role(args.role)
            print(f"Role is now {state['role'].upper()}." if before["role"] != state["role"] else f"Role was already {state['role'].upper()}.")
            done = 1 if before["role"] == "master" else 3
            for i, step in enumerate(switch_steps(before["role"]) if before["role"] != state["role"] else [], 1):
                print(f"  {i}. {'(done) ' if i == done else ''}{step}")
            return 0
        if args.command == "time":
            print(json.dumps(client.time_checks(), indent=1))
            return 0
        end = time.monotonic() + args.seconds if args.seconds else None
        while True:
            state = client.state()
            text = render_text(state, state.get("name", "bus service"))
            print(("\033[2J\033[H" if args.command == "watch" else "") + text, flush=True)
            if args.command == "status" or (end is not None and time.monotonic() >= end):
                return 0
            time.sleep(1.0)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError) as exc:
        print(f"No answer from the portal at {args.url}: {exc}\nIs the service running? On the Pi: systemctl status rig-pi")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
