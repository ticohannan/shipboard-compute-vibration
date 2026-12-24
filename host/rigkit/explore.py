# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Notebook tools for looking into the data: waveform, averaged spectrum and spectrogram with controls.

``spectrum_explorer(Dataset(folder))``   any sensor and any stretch of a recorded session
``live_spectrum(livesess)``              the same picture from the live signal, redrawn as it arrives
``plot_spectra(t, x, rate_hz, ...)``     the figure itself, for use without the controls

All three share the same options: frequency resolution, how segments are averaged, amplitude / PSD /
dB, linear or logarithmic axes, a frequency range, and notches: frequency bands taken out of the
picture (shaded, and left out when the axes are scaled) so that what is beside a strong line can be
seen, or filtered out of the samples themselves.

The pictures are drawn off screen and shown as images, so the live view can redraw from a background
thread and nothing depends on the notebook's plotting mode.
"""

from __future__ import annotations

import io
import threading
import time

import numpy as np

from . import spectral

COLOURS = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23"]     # one per channel, fixed order
LEVEL_COLOURS = {"note": "#9c9c9c", "warning": "#fbb315", "error": "#dc3c3d"}
UNITS = {"amplitude": "{u} RMS", "psd": "{u}\u00b2/Hz", "db": "dB re 1 {u}"}

DEFAULTS = {"resolution_hz": 2.0, "average": "mean", "scale": "amplitude", "log_f": False, "log_y": True, "f_min": 0.0,
            "f_max": 0.0, "notches": "", "filter_samples": False, "stft_channel": None, "stft_resolution_hz": 10.0,
            "peaks": 6}


def plot_spectra(t, x, rate_hz: float, channels, unit: str = "", title: str = "", marks=None, spectrum=None,
                 waterfall=None, **options):
    """Three panels: the samples against time, their averaged spectrum, and a spectrogram of one channel.

    ``t`` in seconds (any origin), ``x`` shaped (n, channels). ``marks``: (time, level, text) rows drawn
    as lines on the time panels. ``spectrum``: (frequencies, values) to draw in place of one computed
    from ``x`` (the live view's running average). ``waterfall``: (frequencies, times, values) in place of
    the spectrogram. Options as in ``DEFAULTS``. Returns (matplotlib Figure, table of peaks).
    """
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    o = {**DEFAULTS, **options}
    notches = spectral.parse_notches(o["notches"])
    x = np.asarray(x, dtype=float)
    x = x[:, None] if x.ndim == 1 else x
    t = np.asarray(t, dtype=float)
    channels = list(channels)[: x.shape[1]]
    if o["filter_samples"] and notches and len(x) > 200:
        x = spectral.apply_notches(x, rate_hz, notches)
    fig = Figure(figsize=(12, 8.6), dpi=90, facecolor="white")
    FigureCanvasAgg(fig)
    ax_t, ax_f, ax_s = fig.subplots(3, 1, gridspec_kw={"height_ratios": [1, 1.25, 1.25], "hspace": 0.42})
    unit_text = unit or "units"

    # samples against time
    step = max(len(t) // 6000, 1)
    for k, name in enumerate(channels):
        if step > 1 and len(t) >= 2 * step:        # many samples per pixel: draw the envelope, so peaks stay visible
            n = (len(t) // step) * step
            lo, hi = x[:n, k].reshape(-1, step).min(axis=1), x[:n, k].reshape(-1, step).max(axis=1)
            ax_t.fill_between(t[:n:step], lo, hi, color=COLOURS[k % 6], alpha=0.75, lw=0.6, label=name)
        else:
            ax_t.plot(t, x[:, k], color=COLOURS[k % 6], lw=0.9, label=name)
    ax_t.set_ylabel(unit_text)
    ax_t.set_xlabel("time (s)")
    ax_t.set_title(title or "samples", loc="left", fontsize=10)
    if len(t):
        ax_t.set_xlim(t[0], t[-1] if t[-1] > t[0] else t[0] + 1)

    # averaged spectrum
    if spectrum is not None:
        freq, values = np.asarray(spectrum[0], dtype=float), np.asarray(spectrum[1], dtype=float)
    else:
        freq, values = spectral.spectrum(x, rate_hz, o["resolution_hz"], o["average"], o["scale"])
    peaks_table = []
    if len(freq) > 2:
        f_lo = max(o["f_min"], freq[1] if o["log_f"] else 0.0)
        f_hi = o["f_max"] if o["f_max"] and o["f_max"] > f_lo else freq[-1]
        shown = (freq >= f_lo) & (freq <= f_hi)
        hidden = spectral.notch_mask(freq, notches)
        log_y = o["log_y"] and o["scale"] != "db"
        for k, name in enumerate(channels[: values.shape[1]]):
            y = values[:, k].astype(float).copy()
            y[hidden] = np.nan                      # left out of the line and of the axis scaling
            if log_y:
                y[y <= 0] = np.nan
            ax_f.plot(freq[shown], y[shown], color=COLOURS[k % 6], lw=1.0, label=name)
            apart = max(3 * (freq[1] - freq[0]), (f_hi - f_lo) / 40)      # peaks closer than this count as one
            found = spectral.peaks(freq[shown], np.nan_to_num(values[shown, k], nan=-1e30), o["peaks"],
                                   min_separation_hz=apart, notches=notches, f_min=f_lo) if o["peaks"] else []
            for f_peak, v_peak in found:
                peaks_table.append({"channel": name, "frequency_hz": round(float(f_peak), 3), "value": float(v_peak)})
            if k == 0 and len(found):
                for f_peak, v_peak in found[:6]:
                    ax_f.annotate(f"{f_peak:.5g}", (f_peak, v_peak), textcoords="offset points", xytext=(0, 5),
                                  ha="center", fontsize=8, color="#444")
        for lo, hi in notches:
            ax_f.axvspan(lo, hi, color="#999", alpha=0.25, lw=0)
        ax_f.set_xscale("log" if o["log_f"] else "linear")
        ax_f.set_yscale("log" if log_y else "linear")
        ax_f.set_xlim(f_lo, f_hi)
        df = freq[1] - freq[0]
        ax_f.set_title(f"spectrum: {df:.4g} Hz per line, {o['average']} of segments" if spectrum is None else
                       "spectrum: running average of the live signal", loc="left", fontsize=10)
    ax_f.set_xlabel("frequency (Hz)")
    ax_f.set_ylabel(UNITS[o["scale"]].format(u=unit_text))
    ax_f.grid(alpha=0.25, which="both" if o["log_f"] else "major")

    # spectrogram of one channel
    pick = o["stft_channel"] if o["stft_channel"] in channels else (channels[0] if channels else None)
    if waterfall is not None:
        sf, st, sv = (np.asarray(a, dtype=float) for a in waterfall)
    elif pick is not None and len(x) > 64:
        sf, st, sv = spectral.stft(x[:, channels.index(pick)], rate_hz, o["stft_resolution_hz"], scale="db",
                                   f_max=o["f_max"] or None)
        st = st + (t[0] if len(t) else 0.0)
    else:
        sf = st = sv = np.zeros(0)
    if sv.size and len(sf) > 1 and len(st) > 1:
        sv = sv.copy()
        visible = sv[~spectral.notch_mask(sf, notches)]
        floor = np.nanpercentile(visible, 5) if visible.size else np.nanmin(sv)
        top = np.nanmax(visible) if visible.size else np.nanmax(sv)
        sv[spectral.notch_mask(sf, notches)] = floor        # notched bands go to the floor: the colours show the rest
        mesh = ax_s.pcolormesh(st, sf, sv, shading="auto", cmap="viridis", vmin=floor, vmax=top, rasterized=True)
        fig.colorbar(mesh, ax=ax_s, pad=0.01, label=f"dB re 1 {unit_text} RMS")
        f_lo = max(o["f_min"], sf[1] if o["log_f"] else 0.0)
        ax_s.set_ylim(f_lo, o["f_max"] if o["f_max"] and o["f_max"] > f_lo else sf[-1])
        ax_s.set_yscale("log" if o["log_f"] else "linear")
        ax_s.set_title(f"spectrogram of {pick}: {sf[1] - sf[0]:.4g} Hz by {st[1] - st[0]:.3g} s" if waterfall is None else
                       f"spectra of the last {len(st)} snapshots", loc="left", fontsize=10)
    ax_s.set_xlabel("time (s)")
    ax_s.set_ylabel("frequency (Hz)")
    for when, level, text in (marks if marks is not None else []):
        for ax in (ax_t, ax_s):
            lo, hi = ax.get_xlim()
            if lo <= when <= hi:
                ax.axvline(when, color=LEVEL_COLOURS.get(level, "#9c9c9c"), lw=1.2, alpha=0.9)
        lo, hi = ax_t.get_xlim()
        if lo <= when <= hi:
            ax_t.annotate(str(text)[:40], (when, 1.0), xycoords=("data", "axes fraction"), xytext=(2, -10),
                          textcoords="offset points", fontsize=7, color="#444", rotation=0, va="top")
    for ax in (ax_t, ax_f):
        handles, labels = ax.get_legend_handles_labels()
        if len(labels) > 1:
            ax.legend(loc="upper right", fontsize=8, ncol=min(len(labels), 6), frameon=False)
    ax_t.grid(alpha=0.25)
    return fig, peaks_table


def png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight")
    return buf.getvalue()


def _option_widgets(w, channels=()):
    """The controls every explorer shares; returns (dict of widgets, box)."""
    wide = {"description_width": "120px"}
    c = {
        "resolution_hz": w.FloatLogSlider(value=2.0, base=10, min=-1.3, max=2.5, step=0.05, description="Resolution (Hz)",
                                          style=wide, continuous_update=False, readout_format=".3g"),
        "average": w.Dropdown(options=[("mean of segments", "mean"), ("median (ignores bursts)", "median"),
                                       ("largest seen (keeps short events)", "max"), ("none: one transform", "none")],
                              value="mean", description="Averaging", style=wide),
        "scale": w.Dropdown(options=[("amplitude (RMS)", "amplitude"), ("power density (PSD)", "psd"), ("decibels", "db")],
                            value="amplitude", description="Show", style=wide),
        "log_f": w.Checkbox(value=False, description="logarithmic frequency", indent=False),
        "log_y": w.Checkbox(value=True, description="logarithmic values", indent=False),
        "f_min": w.BoundedFloatText(value=0, min=0, max=1e6, description="From (Hz)", style=wide, layout=w.Layout(width="230px")),
        "f_max": w.BoundedFloatText(value=0, min=0, max=1e6, description="To (Hz), 0 = all", style=wide,
                                    layout=w.Layout(width="230px")),
        "notches": w.Text(value="", description="Notches (Hz)", placeholder="1750-1850, 60±2", style=wide,
                          continuous_update=False, layout=w.Layout(width="420px")),
        "filter_samples": w.Checkbox(value=False, description="also filter them out of the samples", indent=False),
        "stft_channel": w.Dropdown(options=list(channels) or [None], description="Spectrogram of", style=wide),
        "stft_resolution_hz": w.FloatLogSlider(value=10.0, base=10, min=-0.7, max=2.7, step=0.05, style=wide,
                                               description="its resolution (Hz)", continuous_update=False,
                                               readout_format=".3g"),
        "peaks": w.IntSlider(value=6, min=0, max=20, description="Peaks listed", style=wide, continuous_update=False),
    }
    box = w.VBox([w.HBox([c["resolution_hz"], c["average"], c["scale"]]),
                  w.HBox([c["f_min"], c["f_max"], c["log_f"], c["log_y"]]),
                  w.HBox([c["notches"], c["filter_samples"]]),
                  w.HBox([c["stft_channel"], c["stft_resolution_hz"], c["peaks"]])])
    return c, box


def _peaks_html(rows, unit_text: str) -> str:
    if not rows:
        return ""
    cells = "".join(f"<tr><td>{r['channel']}</td><td style='text-align:right'>{r['frequency_hz']:.6g}</td>"
                    f"<td style='text-align:right'>{r['value']:.4g}</td></tr>" for r in rows)
    return ("<table style='font-size:12px;border-collapse:collapse'><tr><th style='text-align:left;padding-right:14px'>channel</th>"
            f"<th style='padding-right:14px'>peak at (Hz)</th><th>{unit_text}</th></tr>{cells}</table>")


class SpectrumExplorer:
    """Controls and picture for one recorded session. ``.widget`` goes on screen; ``.options`` holds the
    current settings, ``.part`` the samples last shown, ``.figure()`` a matplotlib figure of the same."""

    def __init__(self, ds, device: str | None = None, start: float = 0.0, seconds: float = 2.0):
        import ipywidgets as w

        self.ds, self.part, self.peaks = ds, None, []
        self._w = w
        names = sorted(ds.streams)
        if not names:
            raise ValueError("this dataset holds no run files")
        device = device if device in ds.streams else names[0]
        wide = {"description_width": "120px"}
        self.device = w.Dropdown(options=names, value=device, description="Sensor", style=wide)
        self.channels = w.SelectMultiple(description="Channels", style=wide, rows=4)
        self.axes = w.Dropdown(options=[("as recorded", "sensor"), ("case axes", "case"), ("platform axes", "platform")],
                               value="sensor", description="Axes", style=wide)
        self.start = w.FloatSlider(value=start, min=0, max=max(ds.duration_s, 0.1), step=0.01, description="Start (s)", style=wide,
                                   continuous_update=False, layout=w.Layout(width="640px"), readout_format=".2f")
        self.seconds = w.BoundedFloatText(value=seconds, min=0.01, max=3600, step=0.5, description="Length (s)", style=wide,
                                          layout=w.Layout(width="230px"))
        self.back, self.fwd = w.Button(description="\u25c0", layout=w.Layout(width="44px")), w.Button(description="\u25b6", layout=w.Layout(width="44px"))
        self.prev_mark, self.next_mark = w.Button(description="\u25c0 mark", layout=w.Layout(width="80px")), w.Button(description="mark \u25b6", layout=w.Layout(width="80px"))
        self.controls, box = _option_widgets(w)
        self.image = w.Image(format="png")
        self.info, self.table = w.HTML(), w.HTML()
        self._marks = ds.marks()
        self._busy = False
        self.device.observe(self._on_device, names="value")
        for widget in [self.channels, self.axes, self.start, self.seconds, *self.controls.values()]:
            widget.observe(self._redraw, names="value")
        self.back.on_click(lambda _: self._step(-1))
        self.fwd.on_click(lambda _: self._step(1))
        self.prev_mark.on_click(lambda _: self._to_mark(-1))
        self.next_mark.on_click(lambda _: self._to_mark(1))
        self.widget = w.VBox([w.HBox([self.device, self.axes, self.channels]),
                              w.HBox([self.start, self.back, self.fwd, self.prev_mark, self.next_mark, self.seconds]),
                              box, self.info, self.image, self.table])
        self._on_device()

    @property
    def options(self) -> dict:
        return {k: v.value for k, v in self.controls.items()}

    def _on_device(self, _=None) -> None:
        names = list(self.ds.streams[self.device.value].info["channels"])
        self._busy = True
        self.channels.options = names
        self.channels.value = tuple(names[:3])
        self.controls["stft_channel"].options = names
        self._busy = False
        self._redraw()

    def _step(self, direction: int) -> None:
        self.start.value = min(max(self.start.value + direction * self.seconds.value, 0), self.start.max)

    def _to_mark(self, direction: int) -> None:
        times = sorted(self._marks.t_s) if len(self._marks) else []
        now = self.start.value
        ahead = [t for t in times if t > now + self.seconds.value * 0.5 + 1e-6] if direction > 0 else [t for t in times if t < now - 1e-6]
        if ahead:
            self.start.value = min(max((ahead[0] if direction > 0 else ahead[-1]) - self.seconds.value * 0.25, 0), self.start.max)

    def read(self):
        """The samples the controls point at."""
        part = self.ds.read(self.device.value, start=self.start.value, seconds=self.seconds.value, axes=self.axes.value)
        picked = [c for c in self.channels.value] or list(self.ds.streams[self.device.value].info["channels"])[:3]
        index = [list(self.ds.streams[self.device.value].info["channels"]).index(c) for c in picked]
        return part, index, picked

    def figure(self):
        part, index, picked = self.read()
        self.part = part
        marks = [(r.t_s, r.level, r.text) for r in self._marks.itertuples()] if len(self._marks) else []
        opts = self.options
        if opts["stft_channel"] not in picked:
            opts["stft_channel"] = picked[0]
        title = f"{part.device}: {len(part):,} samples at {part.rate_hz:,.1f} Hz" + (", simulated" if self.ds.simulated else "")
        fig, self.peaks = plot_spectra(part.seconds, part.data[:, index], part.rate_hz, picked, part.unit, title, marks, **opts)
        return fig

    def _redraw(self, _=None) -> None:
        if self._busy:
            return
        try:
            t0 = time.monotonic()
            fig = self.figure()
            self.image.value = png(fig)
            unit = UNITS[self.options["scale"]].format(u=self.part.unit or "units")
            self.table.value = _peaks_html(self.peaks, unit)
            gaps = f"; <b>{self.part.gaps} gaps in this stretch</b>" if self.part.gaps else ""
            self.info.value = (f"<span style='font-size:12px;color:#666'>read and drawn in {time.monotonic() - t0:.2f} s{gaps}"
                               f"{'; nothing recorded here' if not len(self.part) else ''}</span>")
        except Exception as exc:            # a bad notch text or a frame not yet known: say so, keep the controls alive
            self.info.value = f"<span style='color:#b00020'>{type(exc).__name__}: {exc}</span>"


def spectrum_explorer(ds, device: str | None = None, start: float = 0.0, seconds: float = 2.0):
    """Controls for looking into a recorded session: ``display(spectrum_explorer(Dataset(folder)))``.
    Keep the returned object's ``.widget`` on screen; the object itself also gives ``.part`` and ``.figure()``."""
    return SpectrumExplorer(ds, device, start, seconds)


class LiveSpectrum:
    """The same picture from a live (or replaying) display's store, redrawn every ``period_s``.

    A sensor whose live signal is continuous is shown over the last ``window_s`` seconds, its spectrum
    averaged over that window. A sensor asked for faster than the bus carries arrives as snapshots:
    then the newest snapshot is shown, its spectrum is the average over the last ``snapshots`` of them,
    and the lower panel stacks their spectra in time.
    """

    def __init__(self, session, device: str | None = None, window_s: float = 20.0, period_s: float = 1.0):
        import ipywidgets as w

        self.session, self.store, self.period_s = session, session.store, period_s
        self.collector = session.source if hasattr(session.source, "enable_live") else None
        devices = sorted(self.collector.settings["live"]) if self.collector else sorted(self.store.meta.get("devices", {}))
        if not devices:
            raise ValueError("no sensor with a live signal")
        wide = {"description_width": "120px"}
        self.device = w.Dropdown(options=devices, value=device if device in devices else devices[0], description="Sensor", style=wide)
        rates = [(f"{r:g} Hz", float(r)) for r in (10, 25, 50, 100, 200, 1000)] + [("as recorded (snapshots)", 100000.0)]
        self.on = w.ToggleButton(value=False, description="live signal on", icon="wave-square")
        self.rate = w.Dropdown(options=rates, value=100.0, description="Rate", style=wide)
        self.window = w.BoundedFloatText(value=window_s, min=1, max=600, description="Window (s)", style=wide, layout=w.Layout(width="230px"))
        self.snapshots = w.IntSlider(value=8, min=1, max=100, description="Snapshots averaged", style=wide, continuous_update=False)
        self.run = w.ToggleButton(value=True, description="redrawing", icon="refresh")
        self.controls, box = _option_widgets(w)
        self.image, self.info, self.table = w.Image(format="png"), w.HTML(), w.HTML()
        self.widget = w.VBox([w.HBox([self.device, self.on, self.rate, self.run]), w.HBox([self.window, self.snapshots]),
                              box, self.info, self.image, self.table])
        self._since, self._lock = 0, threading.Lock()
        self._reset()
        if self.collector:
            self.on.value = bool(self.collector.settings["live"].get(self.device.value))
            self.on.observe(self._apply, names="value")
            self.rate.observe(self._apply, names="value")
        else:
            self.on.layout.display = self.rate.layout.display = "none"
        self.device.observe(self._on_device, names="value")
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="rigkit-live-spectrum", daemon=True)
        self._thread.start()

    def _reset(self) -> None:
        self._t, self._x, self._rate, self._channels, self._unit = np.zeros(0), None, None, [], ""
        self._roll, self._snap, self._fall = None, None, []

    def _on_device(self, _=None) -> None:
        with self._lock:
            self._reset()
        if self.collector:
            self.on.value = bool(self.collector.settings["live"].get(self.device.value))

    def _apply(self, _=None) -> None:
        self.collector.set(live={self.device.value: self.on.value}, live_rates={self.device.value: self.rate.value})
        with self._lock:
            self._reset()

    def stop(self) -> None:
        self._stop.set()

    def take(self) -> None:
        """Move new events of the chosen sensor from the store into this view's buffers."""
        events = self.store.since(self._since, limit=20000)
        if events:
            self._since = events[-1]["id"]
        with self._lock:
            for e in events:
                if e["key"] != self.device.value or e["kind"] not in ("wave", "snap"):
                    continue
                x = np.asarray(e["samples"], dtype=float).T
                self._channels, self._unit = e["channels"], e.get("unit", "")
                if e["kind"] == "snap":
                    if self._roll is None or self._roll.count != self.snapshots.value:
                        self._roll = spectral.RollingSpectrum(self.snapshots.value)
                    self._roll.add(x, e["rate_hz"])
                    self._snap = (np.arange(len(x)) / e["rate_hz"], x, e["rate_hz"])
                    f, v = spectral.power_spectrum(x, e["rate_hz"], e["rate_hz"] / max(len(x), 1))
                    self._fall = (self._fall + [(e["t"], f, v[:, 0])])[-120:]
                    self._x = None
                else:
                    if self._x is None or self._rate != e["rate_hz"] or self._x.shape[1] != x.shape[1]:
                        self._t, self._x, self._rate = np.zeros(0), np.zeros((0, x.shape[1])), e["rate_hz"]
                    self._t = np.concatenate([self._t, e["t"] + np.arange(len(x)) / e["rate_hz"]])
                    self._x = np.concatenate([self._x, x])
                    keep = self._t >= self._t[-1] - self.window.value
                    self._t, self._x = self._t[keep], self._x[keep]
                    self._snap, self._roll, self._fall = None, None, []

    def figure(self):
        self.take()
        opts = {k: v.value for k, v in self.controls.items()}
        with self._lock:
            if self._snap is not None:
                t, x, rate = self._snap
                f, v = self._roll.result(opts["scale"])
                fall = None
                if len(self._fall) > 2 and all(len(row[1]) == len(self._fall[0][1]) for row in self._fall):
                    times = np.array([row[0] for row in self._fall])
                    fall = (self._fall[0][1], times - times[-1], spectral.to_scale(np.array([row[2] for row in self._fall]).T, "db"))
                title = f"{self.device.value}: newest snapshot, {len(x)} samples at {rate:,.0f} Hz"
                return plot_spectra(t, x, rate, self._channels, self._unit, title, spectrum=(f, v), waterfall=fall, **opts)
            if self._x is not None and len(self._x) > 32:
                t = self._t - self._t[-1]
                title = f"{self.device.value}: last {-t[0]:.1f} s of the live signal at {self._rate:.1f} Hz"
                return plot_spectra(t, self._x, self._rate, self._channels, self._unit, title, **opts)
        return None, []

    def redraw(self) -> None:
        try:
            fig, peaks = self.figure()
            if fig is None:
                self.info.value = ("<span style='font-size:12px;color:#666'>no live signal from this sensor yet: switch it on, "
                                   "and note that a logger gives it only while it records or previews</span>")
                return
            self.image.value = png(fig)
            self.table.value = _peaks_html(peaks, UNITS[self.controls["scale"].value].format(u=self._unit or "units"))
            self.info.value = ""
        except Exception as exc:
            self.info.value = f"<span style='color:#b00020'>{type(exc).__name__}: {exc}</span>"

    def _loop(self) -> None:
        while not self._stop.wait(self.period_s):
            if self.run.value:
                self.redraw()


def live_spectrum(session, device: str | None = None, window_s: float = 20.0, period_s: float = 1.0):
    """Controls and a self-redrawing picture of one sensor's live signal: ``live_spectrum(livesess).widget``.
    Works on a replay session too. Call ``.stop()`` to end the redrawing."""
    return LiveSpectrum(session, device, window_s, period_s)
