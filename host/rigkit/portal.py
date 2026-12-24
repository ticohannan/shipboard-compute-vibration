# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A view of a bus service for people: a web page, a JSON interface and a terminal view.

The computer that runs ``rigkit.bridge.BusService`` (the Raspberry Pi of the rig) needs no screen.
``Portal`` serves, on the test LAN,

``GET  /``             a page that reloads itself: role, signs of a second master, the stations it
                       polls, counters of the line, and the steps to switch role, with two buttons
``GET  /api/state``    the same as JSON (``BusService.state`` plus ``advice``)
``POST /api/role``     ``{"role": "master"}`` or ``{"role": "slave"}``; also accepts the page's form
``GET  /api/time``     the node's time self-tests (``pps``, ``gps``, ``chrony``), which take a few seconds

When a token is set, a role change must carry it (header ``X-Rig-Token``, or the form's field).

``PortalClient`` is the other side, used by the orchestration notebook and by the terminal view::

    python -m rigkit.portal status            one screen of text, for an SSH session
    python -m rigkit.portal watch             the same, redrawn every second
    python -m rigkit.portal role slave        switch, then print what to do on the other computer
    python -m rigkit.portal time              GPS, PPS and chrony checks

``--url`` names another computer's portal (default ``http://127.0.0.1:5480``).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TIME_TESTS = ("pps", "gps", "chrony")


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
             f"({_ago((now - state['role_since_utc_ns']) / 1e9)})"]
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


def render_html(state: dict, name: str, token_needed: bool, message: str = "") -> str:
    role, other = state["role"], "slave" if state["role"] == "master" else "master"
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
    token = "<input name='token' placeholder='token' size='10'> " if token_needed else ""
    line = state["line"]
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="2">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(name)}: bus {role}</title>
<style>body{{font:15px system-ui,sans-serif;max-width:52em;margin:1.2em auto;padding:0 1em;color:#1f2328;background:#fff}}
@media(prefers-color-scheme:dark){{body{{color:#e6edf3;background:#0d1117}}}}
.role{{display:inline-block;background:{colour};color:#fff;font-weight:700;font-size:1.5em;padding:.2em .7em;border-radius:6px}}
table{{border-collapse:collapse}}td,th{{padding:3px 12px;border-bottom:1px solid #8885;text-align:left}}
.warn{{border-left:5px solid #cf222e;padding:.4em .8em;margin:.5em 0}}button{{font-size:1em;padding:.4em 1em}}
small{{opacity:.7}}</style></head><body>
<h2>{escape(name)} <small>address {state['address']}, {state['baud']} baud, {_clock(state['utc_ns'])} UTC</small></h2>
<p><span class="role">RS485 {role.upper()}</span> since {_clock(state['role_since_utc_ns'])} UTC
({_ago((state['utc_ns'] - state['role_since_utc_ns']) / 1e9)})<br>{detail}</p>
<p><b>Conflict:</b> {escape(state['conflict'] or 'none')}</p>
{''.join(f'<div class="warn">{escape(text)}</div>' for text in found) or '<p>Nothing needs doing.</p>'}
{f'<p><b>{escape(message)}</b></p>' if message else ''}
<h3>Stations this service asks</h3>
<table><tr><th>address</th><th>heartbeat</th><th>answering</th><th>answered / asked</th><th>latest</th><th>round trip (ms)</th></tr>{rows}</table>
<p><small>line: damaged frames {line['frame_errors']}, late replies {line['late_replies']}, own echoes {line['echoes']}</small></p>
<h3>To switch to {other}</h3>
<p>{escape(SIMPLEST)}</p>
<ol>{''.join('<li>' + escape(step).replace('`', '') + '</li>' for step in switch_steps(role))}</ol>
<form method="post" action="/api/role">{token}<input type="hidden" name="role" value="{other}">
<button>Switch this station to {other.upper()}</button></form>
<p><a href="/api/time">GPS, PPS and chrony checks</a> (takes a few seconds) &middot; <a href="/api/state">state as JSON</a></p>
</body></html>"""


class Portal:
    def __init__(self, service, name: str = "bus service", token: str | None = None):
        self.service, self.name, self.token = service, name, token
        self.server: ThreadingHTTPServer | None = None

    def state(self) -> dict:
        state = self.service.state()
        state["name"] = self.name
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
                    page = render_html(portal.state(), portal.name, bool(portal.token), message)
                    return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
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
                    if portal.token and portal.token not in (self.headers.get("X-Rig-Token"), args.get("token")):
                        raise PermissionError("wrong or missing token")
                    portal.service.set_role(args.get("role", ""))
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

    def __init__(self, url: str, token: str | None = None, timeout: float = 3.0):
        self.url, self.token, self.timeout = url.rstrip("/"), token, timeout

    def _call(self, path: str, body: dict | None = None, timeout: float | None = None) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-Rig-Token"] = self.token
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
    parser.add_argument("command", choices=["status", "watch", "role", "time"])
    parser.add_argument("role", nargs="?", choices=["master", "slave"])
    parser.add_argument("--url", default="http://127.0.0.1:5480")
    parser.add_argument("--token")
    parser.add_argument("--seconds", type=float, default=0, help="watch: stop after this long; 0 runs until Ctrl-C")
    args = parser.parse_args(argv)
    client = PortalClient(args.url, args.token)
    try:
        if args.command == "role":
            if not args.role:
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
