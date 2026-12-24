# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A live dashboard as a web page served from the laptop: no internet and no extra packages needed.

    board = Dashboard(store, source=collector, cameras=[feed], title="Bench run").start()
    print(board.url)            # open in a browser; add ?view=show for the presentation layout

``store`` is the ``LiveStore`` a ``Collector`` or a ``Replay`` fills. ``source`` is that collector or
replay: the page's menus change its settings through it. The page asks for new events a few times
a second and draws them itself, so a slow or closed browser never holds the collector up.

By default the page is served to this computer only. With ``host="0.0.0.0"`` other computers on the
LAN can watch (a second screen, a recording computer); they can change settings only when
``remote_control=True``.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PAGE = Path(__file__).with_name("web") / "dashboard.html"


class Dashboard:
    def __init__(self, store, source=None, cameras=(), title: str | None = None, host: str = "127.0.0.1",
                 port: int = 8050, remote_control: bool = False):
        self.store, self.source, self.title = store, source, title
        self.cameras = {c.name: c for c in cameras}
        self.host, self.port, self.remote_control = host, port, remote_control
        self.server: ThreadingHTTPServer | None = None

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host
        return f"http://{host}:{self.server.server_address[1] if self.server else self.port}/"

    def snapshot(self, since: int = 0) -> dict:
        """What the page receives for one request."""
        return {"events": self.store.since(since), "meta": self.store.meta, "now": time.time(),
                "title": self.title or self.store.meta.get("experiment") or "Rig",
                "settings": dict(self.source.settings) if self.source is not None else {},
                "cameras": [{"name": n, "error": c.error} for n, c in self.cameras.items()]}

    def start(self) -> "Dashboard":
        board = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):   # quiet
                pass

            def _send(self, code: int, body: bytes, ctype: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _json(self, code: int, obj) -> None:
                self._send(code, json.dumps(obj, separators=(",", ":")).encode("utf-8"), "application/json")

            def _local(self) -> bool:
                return self.client_address[0] in ("127.0.0.1", "::1")

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(url.query)
                if url.path == "/":
                    return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                if url.path == "/favicon.ico":
                    return self._send(204, b"", "image/x-icon")
                if url.path == "/data":
                    try:
                        since = int(query.get("since", ["0"])[0])
                    except ValueError:
                        since = 0
                    snap = board.snapshot(since)
                    snap["controls"] = board.source is not None and (board.remote_control or self._local())
                    return self._json(200, snap)
                if url.path.startswith("/cam/") and url.path.endswith(".mjpg"):
                    return self._stream(board.cameras.get(url.path[5:-5]))
                self._json(404, {"error": "not found"})

            def _stream(self, feed) -> None:
                if feed is None:
                    return self._json(404, {"error": "no such camera"})
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                last = -1
                try:
                    while board.server is not None:
                        last, jpeg = feed.jpeg(after=last)
                        if jpeg:
                            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                             + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                except OSError:
                    pass                     # the browser went away
                self.close_connection = True

            def do_POST(self):
                if self.path not in ("/settings", "/mark"):
                    return self._json(404, {"error": "not found"})
                if board.source is None or not (board.remote_control or self._local()):
                    return self._json(403, {"error": "settings can be changed from the laptop only"})
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    changes = json.loads(self.rfile.read(length) or b"{}")
                    if self.path == "/mark":
                        if not hasattr(board.source, "mark"):
                            return self._json(400, {"error": "marks are added during a live session"})
                        if "button" in changes:                      # one of the operator's one-tap buttons
                            return self._json(200, {"mark": board.source.press(int(changes["button"]))})
                        return self._json(200, {"mark": board.source.mark(changes["text"], changes.get("level", "note"))})
                    self._json(200, {"settings": board.source.set(**changes)})
                except (TypeError, ValueError, KeyError) as exc:
                    self._json(400, {"error": f"{type(exc).__name__}: {exc}"})

        self.server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, name="rigkit-dashboard", daemon=True).start()
        return self

    def stop(self) -> None:
        server, self.server = self.server, None
        if server:
            server.shutdown()
            server.server_close()


class LiveSession:
    """The pieces of one running display, kept together so one call stops them all."""

    def __init__(self, store, source, board, cameras=()):
        self.store, self.source, self.board, self.cameras = store, source, board, list(cameras)

    @property
    def url(self) -> str:
        return self.board.url

    def set(self, **changes) -> dict:
        return self.source.set(**changes)

    def mark(self, text: str, level: str = "note") -> dict:
        """A note on the record, shown as a line across every time plot (live sessions)."""
        return self.source.mark(text, level)

    def stop(self) -> None:
        self.source.stop()
        for feed in self.cameras:
            feed.stop()
        self.board.stop()


def camera_feeds(cfg: dict, lib, store=None, simulate: bool = False, record_folder=None, tag_period_s: float = 0.2):
    """A ``CameraFeed`` for every camera in the configuration.

    Tag positions go into ``store`` as sensors named ``<camera>:tag<id>``: the tag centre's movement in
    pixels from where it was first seen, at most once per ``tag_period_s`` per camera.
    """
    from . import camera

    feeds = []
    for d, dev in cfg["devices"].items():
        if lib.part(dev["part"])["kind"] != "camera":
            continue
        s, first, last = dev.get("settings", {}), {}, [0.0]

        def on_tags(t, tags, d=d, first=first, last=last):
            if store is None or t - last[0] < tag_period_s:
                return
            last[0] = t
            for tag in tags:
                x0, y0 = first.setdefault(tag["id"], tag["centre"])
                move = [tag["centre"][0] - x0, tag["centre"][1] - y0]
                store.push("stats", f"{d}:tag{tag['id']}", t=t, n=1, unit="px", channels=["dx", "dy"],
                           mean=move, rms=[0, 0], min=move, max=move)

        feeds.append(camera.CameraFeed(camera.practice_frame if simulate else dev.get("index", 0), name=d,
                                       width=s.get("width"), height=s.get("height"), fps=s.get("fps", 30),
                                       family=s.get("tag_family", "tag36h11"), on_tags=on_tags, settings=s,
                                       record_to=(Path(record_folder) / d) if record_folder else None))
    return feeds


def start_live(rig, folder, testpc=None, links=None, cameras: bool = False, record_video: bool = False, title: str | None = None,
               host: str = "127.0.0.1", port: int = 8050, remote_control: bool = False, conditions=None,
               **settings) -> LiveSession:
    """Start the collector, the camera feeds and the page for a session folder.

    Events are also written to ``<folder>/live.jsonl``. ``settings`` are the collector's
    (``stats_period_s=2`` and so on) and can be changed later with ``.set(...)`` or from the page.
    ``links`` is a ``rigkit.heartbeat.Board`` whose rows the page then shows. ``cameras=True`` needs OpenCV; ``record_video=True`` also writes ``<folder>/video/<camera>.avi``
    with a time for every frame. ``conditions`` is a ``rigkit.conditions.ConditionLog``: the page's one-tap
    buttons and typed notes are then entered there too, with their time, as operations.

    Calling it again for the same folder (after the notebook was restarted during a run, say) carries on:
    the events already in ``live.jsonl`` are shown again and new ones are added after them.
    """
    from . import live

    folder = Path(folder)
    store = live.LiveStore(log_path=folder / "live.jsonl")
    earlier = store.reload()
    collector = live.Collector(rig, store, testpc=testpc, folder=folder, settings=settings or None, links=links,
                               conditions=conditions)
    if earlier:
        collector.mark(f"display started again; {earlier} earlier events of this session shown from its log", "note",
                       key="display")
    feeds = []
    if cameras:
        video = folder / "video" if record_video else None
        if video:
            video.mkdir(parents=True, exist_ok=True)
        feeds = camera_feeds(rig.cfg, rig.lib, store, simulate=rig.is_simulated, record_folder=video)
    board = Dashboard(store, collector, feeds, title, host, port, remote_control).start()
    collector.start()
    for feed in feeds:
        feed.start()
    return LiveSession(store, collector, board, feeds)


def start_replay(folder, speed: float = 1.0, loop: bool = False, title: str | None = None, host: str = "127.0.0.1",
                 port: int = 8051, remote_control: bool = False, **options) -> LiveSession:
    """Play a session folder's recorded files on the same page. ``options`` go to ``rigkit.replay.Replay``."""
    from . import live, replay

    store = live.LiveStore()
    player = replay.Replay(store, folder, speed=speed, loop=loop, **options)
    board = Dashboard(store, player, (), title, host, port, remote_control).start()
    player.start()
    return LiveSession(store, player, board)
