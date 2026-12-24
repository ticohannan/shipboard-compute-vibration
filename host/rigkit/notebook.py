# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Helpers for notebook cells: environment check, plots, live view, device picker."""

from __future__ import annotations

import importlib
import platform
import subprocess
import sys
import time

import numpy as np

from . import signals

REQUIRED = {"numpy": "numpy", "scipy": "scipy", "pandas": "pandas", "matplotlib": "matplotlib",
            "ipywidgets": "ipywidgets"}
OPTIONAL = {"serial": "pyserial (serial ports: RS485 adapter, Teensy USB)",
            "cv2": "opencv-python 4.7 or later (cameras, AprilTags)"}


def environment_table():
    """Python and package versions, and what is missing."""
    import pandas as pd

    rows = [{"item": "Python", "version": platform.python_version(), "status": "OK" if sys.version_info >= (3, 10) else "needs 3.10 or later"},
            {"item": "System", "version": f"{platform.system()} {platform.release()}", "status": ""}]
    for module, name in {**REQUIRED, **OPTIONAL}.items():
        try:
            version = getattr(importlib.import_module(module), "__version__", "?")
            status = "OK"
        except ImportError:
            version, status = "", "MISSING (required)" if module in REQUIRED else "missing (optional)"
        rows.append({"item": name, "version": version, "status": status})
    return pd.DataFrame(rows)


def lan_ping(hosts: dict, timeout_ms: int = 1000):
    """Ping each host once with the system ping command. ``hosts`` maps name -> IP address."""
    import pandas as pd

    rows = []
    for name, ip in hosts.items():
        if platform.system() == "Windows":
            cmd = ["ping", "-n", "1", "-w", str(timeout_ms), ip]
        else:
            cmd = ["ping", "-c", "1", "-W", str(max(timeout_ms // 1000, 1)), ip]
        t0 = time.perf_counter()
        try:
            ok = subprocess.run(cmd, capture_output=True, timeout=timeout_ms / 1000 + 2).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        rows.append({"host": name, "ip": ip, "reply": ok, "ms": round(1000 * (time.perf_counter() - t0), 1) if ok else None})
    return pd.DataFrame(rows)


def disk_write_speed(folder, size_mb: int = 64, chunk_kb: int = 1024) -> dict:
    """Write and read back a test file in ``folder``; returns MB/s and the slowest single write."""
    import os
    from pathlib import Path

    path = Path(folder) / "rigkit_speed_test.bin"
    chunk = os.urandom(chunk_kb * 1024)
    n = size_mb * 1024 // chunk_kb
    slowest = 0.0
    t0 = time.perf_counter()
    with open(path, "wb") as f:
        for _ in range(n):
            t = time.perf_counter()
            f.write(chunk)
            slowest = max(slowest, time.perf_counter() - t)
        f.flush()
        os.fsync(f.fileno())
    write_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    with open(path, "rb") as f:
        while f.read(len(chunk)):
            pass
    read_s = time.perf_counter() - t0
    path.unlink()
    return {"size_mb": size_mb, "write_mb_per_s": size_mb / write_s, "read_mb_per_s": size_mb / read_s,
            "slowest_write_ms": 1000 * slowest}


def plot_capture(header: dict, frame, max_points: int = 20000, f_max: float | None = None):
    """Time series and spectrum of a capture, with a line of statistics per channel."""
    import matplotlib.pyplot as plt

    channels = header["channels"]
    rate = header["rate_hz"]
    unit = header.get("unit", "")
    step = max(len(frame) // max_points, 1)
    show_spectrum = len(frame) >= 64
    fig, axes = plt.subplots(1, 2 if show_spectrum else 1, figsize=(12, 3.6), squeeze=False)
    ax = axes[0][0]
    for ch in channels:
        ax.plot(frame["t_s"].values[::step], frame[ch].values[::step], lw=0.7, label=ch)
    ax.set_xlabel("time (s)")
    ax.set_ylabel(unit)
    ax.set_title(f"{header['device']}: {len(frame):,} samples at {rate:,.0f} Hz"
                 + (" (simulated)" if header.get("simulated") else ""))
    ax.legend(loc="upper right", fontsize=8)
    ax.grid(alpha=0.3)
    if show_spectrum:
        ax = axes[0][1]
        for ch in channels:
            f, p = signals.psd(frame[ch].values, rate, resolution_hz=max(rate / 4096, 1 / max(frame["t_s"].iloc[-1], 1e-9)))
            ax.semilogy(f[1:], np.sqrt(p[1:]), lw=0.7, label=ch)
        ax.set_xlabel("frequency (Hz)")
        ax.set_ylabel(f"{unit}/√Hz")
        ax.set_title("amplitude spectral density")
        if f_max:
            ax.set_xlim(0, f_max)
        ax.grid(alpha=0.3, which="both")
    fig.tight_layout()
    return fig


def capture_summary(header: dict, frame):
    import pandas as pd

    rows = []
    for ch in header["channels"]:
        x = frame[ch].values
        rows.append({"channel": ch, "unit": header.get("unit", ""), "mean": x.mean(), "rms about mean": x.std(),
                     "min": x.min(), "max": x.max(),
                     "peak frequency (Hz)": signals.dominant_frequency(x, header["rate_hz"]) if len(x) >= 64 else None})
    return pd.DataFrame(rows)


def live_view(rig, device_id: str, seconds: float = 10.0, period_s: float = 0.5):
    """Redraw the node's latest block statistics for a device until ``seconds`` have passed."""
    import matplotlib.pyplot as plt
    from IPython.display import clear_output, display

    history, t0 = [], time.monotonic()
    while time.monotonic() - t0 < seconds:
        stats = rig.peek(device_id)
        history.append((time.monotonic() - t0, stats["mean"], stats["rms"]))
        fig, axes = plt.subplots(1, 2, figsize=(11, 3))
        t = [h[0] for h in history]
        for i, ch in enumerate(stats["channels"]):
            axes[0].plot(t, [h[1][i] for h in history], marker="o", ms=3, label=ch)
            axes[1].plot(t, [h[2][i] for h in history], marker="o", ms=3, label=ch)
        axes[0].set_title(f"{device_id}: block mean ({stats['unit']})")
        axes[1].set_title(f"{device_id}: block RMS about the mean ({stats['unit']})")
        for ax in axes:
            ax.set_xlabel("time (s)")
            ax.set_xlim(0, seconds)
            ax.grid(alpha=0.3)
            ax.legend(fontsize=8, loc="upper right")
        clear_output(wait=True)
        display(fig)
        plt.close(fig)
        time.sleep(period_s)
    return history


def capture_cost(rig, device_id: str, seconds: float) -> str:
    """Size of a capture and the time to fetch it over the real bus at the configured baud rate."""
    from .rig import stream_of
    from .storage import download_estimate

    stream = stream_of(rig.cfg, rig.lib, device_id)
    size = seconds * stream["rate_hz"] * stream["bytes_per_sample"]
    baud = rig.cfg["links"][rig.link_id]["baud"]
    est = download_estimate(size, baud)
    return (f"{device_id}: {seconds:g} s is about {size / 1000:,.0f} kB; fetching it over the bus at "
            f"{baud:,} baud takes about {est['seconds']:,.0f} s")


def device_checker(rig):
    """Menu: pick a device and a duration, press the button, see the capture."""
    import ipywidgets as w
    import matplotlib.pyplot as plt
    from IPython.display import display

    devices = [d for d in rig.cfg["devices"] if rig.node_of(d) in rig.addresses and rig.node_of(d) in rig.remote_nodes()]
    pick = w.Dropdown(options=devices, description="Device")
    secs = w.BoundedFloatText(value=5, min=0.1, max=30, step=0.5, description="Seconds")
    button = w.Button(description="Capture and plot", button_style="primary")
    out = w.Output()

    def run(_):
        with out:
            out.clear_output(wait=True)
            print(capture_cost(rig, pick.value, secs.value))
            header, frame = rig.capture(pick.value, secs.value)
            display(capture_summary(header, frame))
            plot_capture(header, frame)
            plt.show()

    button.on_click(run)
    return w.VBox([w.HBox([pick, secs, button]), out])


def live_controls(session):
    """Menus for a running live display (``rigkit.dashboard.start_live``): poll rates, pause, sensors on or off.

    Every change takes effect at once, during a run as well as before it. The page shows the same menus.
    """
    import ipywidgets as w

    from .live import PERIODS_S

    col = session.source
    label = lambda v: f"{1 / v:g} per s" if v < 1 else f"every {v:g} s"   # noqa: E731
    style = {"description_width": "110px"}
    rows = []
    for key, text in [("status_period_s", "Node status"), ("stats_period_s", "Sensors"),
                      ("slow_period_s", "Slow sensors"), ("testpc_period_s", "Test PC")]:
        options = sorted(set(PERIODS_S) | {col.settings[key]})
        menu = w.Dropdown(options=[(label(v), v) for v in options], value=col.settings[key], description=text,
                          style=style, layout=w.Layout(width="250px"))
        menu.observe(lambda change, key=key: col.set(**{key: change["new"]}), names="value")
        rows.append(menu)
    pause = w.ToggleButton(value=col.settings["paused"], description="Pause all polling", icon="pause")
    pause.observe(lambda change: col.set(paused=change["new"]), names="value")
    preview = w.ToggleButton(value=col.settings.get("preview", False), icon="eye", layout=w.Layout(width="330px"),
                             description="Preview before a run (nothing is recorded)")
    preview.observe(lambda change: col.set(preview=change["new"]), names="value")
    boxes = {}
    by_node: dict[str, list] = {}
    for d, info in col.devices.items():
        box = w.Checkbox(value=col.settings["devices"][d], description=d, indent=False, layout=w.Layout(width="150px"))
        box.observe(lambda change, d=d: col.set(devices={d: change["new"]}), names="value")
        boxes[d] = box
        by_node.setdefault(info["node"], []).append(box)
    groups = []
    for node, items in by_node.items():
        on, off = w.Button(description="all on", layout=w.Layout(width="70px")), w.Button(description="all off", layout=w.Layout(width="70px"))
        on.on_click(lambda _, items=items: [setattr(b, "value", True) for b in items])
        off.on_click(lambda _, items=items: [setattr(b, "value", False) for b in items])
        groups.append(w.VBox([w.HBox([w.HTML(f"<b>{node}</b>"), on, off]), w.HBox(items, layout=w.Layout(flex_flow="row wrap"))]))
    if col.settings.get("live"):
        rate = w.Dropdown(options=[(f"{v:g} Hz", v) for v in sorted({10, 25, 50, 100, 200, col.settings["live_rate_hz"]})],
                          value=col.settings["live_rate_hz"], description="Live signal", style=style,
                          layout=w.Layout(width="250px"))
        rate.observe(lambda change: col.set(live_rate_hz=change["new"]), names="value")
        fetch = w.Dropdown(options=[(label(v), v) for v in sorted(set(PERIODS_S) | {col.settings["live_period_s"]})],
                           value=col.settings["live_period_s"], description="fetched", style=style,
                           layout=w.Layout(width="250px"))
        fetch.observe(lambda change: col.set(live_period_s=change["new"]), names="value")
        signal = []
        for d in col.settings["live"]:
            box = w.Checkbox(value=col.settings["live"][d], description=d, indent=False, layout=w.Layout(width="150px"))
            box.observe(lambda change, d=d: col.set(live={d: change["new"]}), names="value")
            signal.append(box)
        groups.append(w.VBox([w.HTML("<b>Live signal</b>: reduced waveform from the logger while a run records "
                                     "(at most six sensors per logger)"),
                              w.HBox([rate, fetch]), w.HBox(signal, layout=w.Layout(flex_flow="row wrap"))]))
    link = w.HTML(f'Page: <a href="{session.url}" target="_blank">{session.url}</a> &nbsp; '
                  f'presentation layout: <a href="{session.url}?view=show" target="_blank">{session.url}?view=show</a>')
    return w.VBox([link, w.HBox(rows[:2]), w.HBox(rows[2:]), w.HBox([pause, preview]), *groups])
