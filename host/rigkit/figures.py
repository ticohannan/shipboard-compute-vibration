# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""The analysis results as pictures: each function takes a result table and returns a matplotlib figure
drawn off screen (``display(fig)`` in a notebook, ``fig.savefig(path)`` for a file).

One quantity per axis; where a result has two quantities of different units (gain and coherence, say)
they get a panel each on a shared frequency or time axis. The numbers behind every picture are the
table it was drawn from.
"""

from __future__ import annotations

import numpy as np

from .report import GRID, INK, INK2, MARK, SERIES, new_figure


def _label(ax, x: str | None = None, y: str | None = None, title: str | None = None) -> None:
    if x:
        ax.set_xlabel(x, color=INK2, fontsize=9)
    if y:
        ax.set_ylabel(y, color=INK2, fontsize=9)
    if title:
        ax.set_title(title, loc="left", fontsize=10, color=INK)


def levels(table, bands: bool = True, marks=None):
    """Vibration level per window (``analysis.level_table``): overall RMS and peak, and the bands."""
    unit = table.attrs.get("unit", "")
    fig, axes = new_figure(2 if bands else 1, height=2.4, sharex=True)
    ax = axes[0]
    ax.plot(table.t_s, table.rms, color=SERIES[0], lw=1.8, label="RMS")
    ax.plot(table.t_s, table.peak, color=SERIES[1], lw=1.2, label="peak")
    ax.set_yscale("log")
    ax.legend(loc="upper left", ncols=2, fontsize=8, frameon=False)
    _label(ax, y=f"{table.attrs.get('device', '')} ({unit})", title=f"level per {table.attrs.get('window_s', 0):g} s window")
    if bands:
        names = [c for c in table.columns if c.startswith("rms_") and "Hz" in c]
        for k, name in enumerate(names[:6]):
            axes[1].plot(table.t_s, table[name], color=SERIES[k], lw=1.5, label=name[4:].replace("_", " to ").replace("Hz to up", "Hz and up"))
        axes[1].set_yscale("log")
        axes[1].legend(loc="upper left", ncols=3, fontsize=8, frameon=False)
        _label(axes[1], y=f"RMS in band ({unit})")
    for ax in axes:
        for m in (marks.itertuples() if marks is not None else ()):
            if m.level in ("warning", "error"):
                ax.axvline(m.t_s, color=MARK[m.level], lw=0.8, alpha=0.6, zorder=1)
    _label(axes[-1], x="seconds from the first sample")
    return fig


def failure_rate(by_level):
    """Share of jobs that failed in each class of vibration level, with its interval
    (``analysis.failure_rate_by_level``)."""
    unit, metric = by_level.attrs.get("unit", ""), by_level.attrs.get("metric", "level")
    fig, (ax,) = new_figure(1, height=3.0, width=7.5)
    x = np.arange(len(by_level))
    share = 100 * by_level.failed_share.to_numpy(dtype=float)
    ax.bar(x, share, width=0.6, color=SERIES[0], edgecolor="white", linewidth=2)
    ax.errorbar(x, share, yerr=[np.nan_to_num(share - 100 * by_level.share_low), np.nan_to_num(100 * by_level.share_high - share)],
                fmt="none", ecolor=INK, elinewidth=1.2, capsize=4)
    ax.set_xticks(x, [f"{a:.3g} to {b:.3g}" for a, b in zip(by_level.level_from, by_level.level_to)])
    for xi, (v, n) in enumerate(zip(share, by_level.jobs)):
        ax.annotate(f"{v:.2f} %\nof {n}", (xi, v), textcoords="offset points", xytext=(22, 4), fontsize=8, color=INK)
    ax.grid(axis="x", visible=False)
    _label(ax, x=f"{metric} per window ({unit})", y="jobs not ok (%)",
           title=f"failed jobs by vibration level, {100 * by_level.attrs.get('confidence', 0.95):g} % intervals")
    return fig


def transmissibility(table, channel: str, resonances=None, f_max: float | None = None):
    """Gain and coherence against frequency for one axis (``analysis.transmissibility``), in two panels."""
    fig, (top, low) = new_figure(2, height=2.4, sharex=True)
    t = table[(table.frequency_hz > 0) & (table.frequency_hz <= (f_max or table.frequency_hz.max()))]
    top.loglog(t.frequency_hz, t[f"gain_{channel}"], color=SERIES[0], lw=1.5)
    top.axhline(1.0, color=GRID, lw=1.2)
    for r in resonances or ():
        top.annotate(f"{r['frequency_hz']:.4g} Hz\n\u00d7{r['gain']:.3g}", (r["frequency_hz"], r["gain"]), textcoords="offset points",
                     xytext=(8, -4), fontsize=8, color=INK)
    _label(top, y=f"gain, axis {channel}", title=f"{table.attrs.get('response', '')} against {table.attrs.get('reference', '')}: "
           f"{table.attrs.get('seconds', 0):.0f} s, {table.attrs.get('segments', 0)} segments")
    low.semilogx(t.frequency_hz, t[f"coherence_{channel}"], color=SERIES[2], lw=1.2)
    low.set_ylim(0, 1.05)
    _label(low, x="frequency (Hz)", y="coherence")
    return fig


def psd_profile(stats: dict, channel: int = 2, profile=None):
    """Mean and largest spectral density over the windows (``environment.psd_statistics``), and a test
    profile's breakpoints over them (``environment.envelope``)."""
    f = stats["frequency_hz"]
    fig, (ax,) = new_figure(1, height=3.4)
    ax.loglog(f[1:], stats["max"][1:, channel], color=SERIES[1], lw=1.0, label="largest of any window")
    ax.loglog(f[1:], stats["mean"][1:, channel], color=SERIES[0], lw=1.2, label="mean of the windows")
    if profile is not None:
        ax.loglog(profile.frequency_hz, profile.psd, color=INK, lw=1.8, marker="o", ms=5,
                  label=f"profile, {profile.attrs['grms']:.3g} {stats['unit']} RMS")
    ax.legend(loc="lower left", fontsize=8, frameon=False)
    _label(ax, x="frequency (Hz)", y=f"{stats['unit']}\u00b2/Hz",
           title=f"{stats['channels'][channel]}: {stats['windows']} windows of {stats['window_s']:g} s, {stats['resolution_hz']:.3g} Hz per line")
    return fig


def shock_response(freqs, response, unit: str = "g", q: float = 10.0):
    fig, (ax,) = new_figure(1, height=3.0, width=7.5)
    ax.loglog(freqs, response, color=SERIES[0], lw=1.8)
    k = int(np.argmax(response))
    ax.annotate(f"{response[k]:.3g} {unit} at {freqs[k]:.4g} Hz", (freqs[k], response[k]), textcoords="offset points", xytext=(8, 4),
                fontsize=8, color=INK)
    _label(ax, x="natural frequency (Hz)", y=f"largest response ({unit})", title=f"shock response spectrum, Q = {q:g}")
    return fig


def motion(table):
    """Roll and pitch (degrees) and heave (metres) per window (``motion.motion_table``), a panel per unit."""
    fig, (top, low) = new_figure(2, height=2.3, sharex=True)
    top.plot(table.t_s, table.roll_rms_deg, color=SERIES[0], lw=1.8, marker="o", ms=4, label="roll RMS")
    top.plot(table.t_s, table.pitch_rms_deg, color=SERIES[1], lw=1.8, marker="o", ms=4, label="pitch RMS")
    top.legend(loc="upper left", ncols=2, fontsize=8, frameon=False)
    _label(top, y="degrees", title=f"motion at {table.attrs.get('device', '')} per {table.attrs.get('window_s', 0):g} s window")
    low.plot(table.t_s, table.heave_significant_m, color=SERIES[2], lw=1.8, marker="o", ms=4)
    _label(low, x="seconds from the first sample", y="significant heave (m)")
    return fig
