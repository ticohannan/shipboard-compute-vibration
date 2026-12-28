# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Time: NTP query, clock fits from sync pairs, and setup text for the time server and its clients."""

from __future__ import annotations

import socket
import struct

import numpy as np

from . import clocks

NTP_EPOCH_OFFSET = 2208988800  # seconds from 1900-01-01 to 1970-01-01


def _ntp_to_unix(seconds: int, fraction: int) -> float:
    return seconds - NTP_EPOCH_OFFSET + fraction / 2**32


def parse_sntp(reply: bytes, t1: float, t4: float) -> dict:
    """Offset and delay from a 48-byte NTP reply; t1 and t4 are this computer's send and receive times."""
    if len(reply) < 48:
        raise ValueError("NTP reply too short")
    first, stratum = reply[0], reply[1]
    t2 = _ntp_to_unix(*struct.unpack("!II", reply[32:40]))
    t3 = _ntp_to_unix(*struct.unpack("!II", reply[40:48]))
    return {"offset_s": ((t2 - t1) + (t3 - t4)) / 2, "delay_s": (t4 - t1) - (t3 - t2),
            "stratum": stratum, "leap": first >> 6, "server_time_unix": t3,
            "reference_id": reply[12:16].decode("ascii", "replace").strip("\x00")}


def sntp_query(host: str, port: int = 123, timeout: float = 2.0) -> dict:
    """Ask an NTP server for the time. ``offset_s`` is server clock minus this computer's clock."""
    request = b"\x23" + 47 * b"\x00"  # LI 0, version 4, mode 3 (client)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        t1 = clocks.time_s()
        s.sendto(request, (host, port))
        reply, _ = s.recvfrom(512)
        t4 = clocks.time_s()
    return parse_sntp(reply, t1, t4)


def fit_clock(pairs) -> dict:
    """Fit UTC against a node's local clock from (local_us, utc_ns) pairs.

    Returns the node clock's rate error in ppm, the residual scatter, and a function
    that converts local microseconds to UTC nanoseconds.
    """
    local = np.array([p[0] for p in pairs], dtype=np.float64)
    utc = np.array([p[1] for p in pairs], dtype=np.float64)
    if len(local) < 2:
        raise ValueError("need at least two sync pairs")
    l0, u0 = local[0], utc[0]
    slope, intercept = np.polyfit(local - l0, utc - u0, 1)  # ns per local us
    residual_us = ((utc - u0) - (slope * (local - l0) + intercept)) / 1000
    return {"source": "marks", "pairs": len(local), "rate_error_ppm": (1000 / slope - 1) * 1e6,
            "residual_rms_us": float(np.sqrt(np.mean(residual_us**2))),
            "residual_max_us": float(np.max(np.abs(residual_us))),
            "span_s": float((local[-1] - l0) / 1e6),
            "to_utc_ns": lambda local_us: u0 + intercept + slope * (np.asarray(local_us, dtype=np.float64) - l0)}


PPS_REJECT_US = 200.0     # assumed: an edge this far from its neighbours' trend is not a PPS edge
PPS_MIN_EDGES = 3         # fewer usable edges than this, and the time marks alone are used


def _running_median(x: np.ndarray, width: int = 11) -> np.ndarray:
    if len(x) < 3:
        return np.full(len(x), np.median(x) if len(x) else 0.0)
    half = min(width, len(x) | 1) // 2
    padded = np.concatenate([np.full(half, x[0]), x, np.full(half, x[-1])])
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1), axis=1)


def fit_clock_pps(pairs, edges_us, reject_us: float = PPS_REJECT_US) -> dict | None:
    """UTC against a node's clock from GPS PPS edges, with the time marks saying which second each edge is.

    A PPS edge falls on a whole UTC second, to far better than a time mark can say, but carries no
    number. A time mark carries the time of day, late by the sender's and the receiver's delays. So:

    1. Each edge (the node clock at a rising PPS edge) gets its second from the nearest time mark: the
       mark's UTC plus the node time between mark and edge, rounded to a whole second. This needs the
       marks to be right within half a second, nothing more.
    2. Edges that do not lie on the trend of their neighbours within ``reject_us`` are left out (noise
       on the wire), as is the worse of two edges that claim the same second.
    3. The clock is the straight line from each edge to the next: it follows the oscillator as it
       drifts, which one line over a whole run cannot. Before the first and after the last edge it
       continues with the marks' rate.
    4. Every time mark inside the edges' span is compared with that clock: ``mark_offset_us`` is the
       median of (UTC the mark claims - UTC at the node time it was stamped), negative when marks
       are stamped late or sent late, and ``mark_jitter_us`` the standard deviation.

    Returns None when there is no time mark or fewer than ``PPS_MIN_EDGES`` usable edges. Otherwise a
    dict like ``fit_clock``'s with ``source`` "pps" and, beside the mark figures, ``edges``,
    ``edges_used``, ``edges_rejected`` and ``seconds_missing`` (whole seconds inside the span without a
    usable edge). ``residual_rms_us`` and ``residual_max_us`` are the scatter of the used edges about
    their neighbours' trend (capture jitter); ``wander_rms_us`` and ``wander_max_us`` are how far the
    edges stray from one straight line, which is the error a single line over the span would make.
    """
    pairs = sorted(set((int(a), int(b)) for a, b in pairs))
    edges = np.array(sorted(set(int(e) for e in edges_us)), dtype=np.float64)
    if not pairs or len(edges) < PPS_MIN_EDGES:
        return None
    mark_l = np.array([p[0] for p in pairs], dtype=np.float64)
    mark_u = np.array([p[1] for p in pairs], dtype=np.float64)
    base = fit_clock(pairs) if len(pairs) >= 2 else None
    slope = 1000.0 / (1.0 + base["rate_error_ppm"] * 1e-6) if base else 1000.0        # ns of UTC per node microsecond
    l0, u0 = mark_l[0], mark_u[0]
    # 1. the second of every edge, from the nearest mark
    nearest = np.clip(np.searchsorted(mark_l, edges), 1, len(mark_l) - 1) if len(mark_l) > 1 else np.zeros(len(edges), dtype=int)
    if len(mark_l) > 1:
        nearest = np.where(np.abs(edges - mark_l[nearest - 1]) <= np.abs(edges - mark_l[nearest]), nearest - 1, nearest)
    estimate = (mark_u[nearest] - u0) + (edges - mark_l[nearest]) * slope             # ns from u0
    second = np.round((estimate + u0) / 1e9)                                          # whole UTC seconds
    truth = second * 1e9 - u0                                                         # ns from u0
    # 2. edges off their neighbours' trend, and doubles
    line = (edges - l0) * slope
    stray = (truth - line) / 1000.0                                                   # µs: PPS time against the marks' rate
    off_trend = np.abs(stray - _running_median(stray))
    keep = off_trend <= reject_us
    for s in np.unique(second[keep]):
        same = np.nonzero(keep & (second == s))[0]
        if len(same) > 1:
            keep[same] = False
            keep[same[np.argmin(off_trend[same])]] = True
    if keep.sum() < PPS_MIN_EDGES:
        return None
    el, eu, es = edges[keep], truth[keep], second[keep]
    first_slope = last_slope = slope

    def to_utc_ns(local_us):
        x = np.asarray(local_us, dtype=np.float64)
        inside = np.interp(x, el, eu)
        out = np.where(x < el[0], eu[0] + (x - el[0]) * first_slope, np.where(x > el[-1], eu[-1] + (x - el[-1]) * last_slope, inside))
        return u0 + out

    span_us = el[-1] - el[0]
    whole = np.polyfit(el - el[0], eu - eu[0], 1)
    about_line = ((eu - eu[0]) - np.polyval(whole, el - el[0])) / 1000.0
    about_trend = stray[keep] - _running_median(stray[keep])
    out = {"source": "pps", "pairs": len(pairs), "edges": int(len(edges)), "edges_used": int(keep.sum()),
           "edges_rejected": int(len(edges) - keep.sum()),
           "seconds_missing": int(es[-1] - es[0] + 1 - len(np.unique(es))),
           "rate_error_ppm": float((1000.0 / whole[0] - 1) * 1e6), "residual_rms_us": float(np.sqrt(np.mean(about_trend**2))),
           "residual_max_us": float(np.max(np.abs(about_trend))), "span_s": float(span_us / 1e6),
           "wander_rms_us": float(np.sqrt(np.mean(about_line**2))), "wander_max_us": float(np.max(np.abs(about_line))),
           "marks_compared": 0, "mark_offset_us": None, "mark_jitter_us": None, "mark_offset_min_us": None,
           "mark_offset_max_us": None, "to_utc_ns": to_utc_ns}
    # 4. the time marks against the PPS clock
    within = (mark_l >= el[0]) & (mark_l <= el[-1])
    if within.any():
        offsets = (mark_u[within] - to_utc_ns(mark_l[within])) / 1000.0
        out.update({"marks_compared": int(within.sum()), "mark_offset_us": float(np.median(offsets)),
                    "mark_jitter_us": float(np.std(offsets)), "mark_offset_min_us": float(offsets.min()),
                    "mark_offset_max_us": float(offsets.max()), "mark_offsets_us": offsets})
    return out


def best_clock(pairs, edges_us=()) -> dict | None:
    """The best conversion from a node's clock to UTC that its record allows: from PPS edges where at
    least ``PPS_MIN_EDGES`` usable ones exist (``fit_clock_pps``), otherwise the straight line through
    the time marks (``fit_clock``), or None with fewer than two marks. ``source`` in the result says which."""
    if len(edges_us):
        fit = fit_clock_pps(pairs, edges_us)
        if fit:
            return fit
    return fit_clock(pairs) if len(pairs) >= 2 else None


def describe_clock(fit: dict | None) -> str:
    """One line on a clock fit (``fit_clock``, ``fit_clock_pps`` or ``best_clock``), for a printout."""
    if not fit:
        return "fewer than two time marks: the node clock could not be tied to UTC"
    if fit.get("source") == "pps":
        text = (f"clock from {fit['edges_used']} PPS edges over {fit['span_s']:.1f} s ({fit['edges_rejected']} rejected, "
                f"{fit['seconds_missing']} seconds without one): rate error {fit['rate_error_ppm']:+.1f} ppm, edges scatter "
                f"{fit['residual_rms_us']:.1f} µs rms, clock off a straight line by {fit['wander_rms_us']:.1f} µs rms")
        if fit.get("mark_offset_us") is not None:
            text += (f"; the {fit['marks_compared']} time marks are {fit['mark_offset_us']:+.0f} µs from the PPS seconds "
                     f"with {fit['mark_jitter_us']:.0f} µs of jitter")
        return text
    return (f"clock from {fit['pairs']} time marks over {fit['span_s']:.1f} s (no PPS edges): rate error {fit['rate_error_ppm']:+.1f} ppm, "
            f"marks scatter {fit['residual_rms_us']:.1f} µs rms about the line")


def live_mark_offset_us(pairs, edges_us) -> float | None:
    """From a node's latest few time marks and PPS edges (TIME_REPORT): how far the marks say UTC is from
    the PPS edges' whole seconds, in microseconds (negative: marks late). The median over the edges,
    each measured from its nearest mark with the marks' rate; None without both."""
    if not len(pairs) or not len(edges_us):
        return None
    mark_l = np.array([p[0] for p in pairs], dtype=np.float64)
    mark_u = np.array([p[1] for p in pairs], dtype=np.float64)
    slope = 1000.0 / (1.0 + fit_clock(pairs)["rate_error_ppm"] * 1e-6) if len(set(mark_l)) >= 2 else 1000.0
    out = []
    for e in edges_us:
        j = int(np.argmin(np.abs(mark_l - e)))
        estimate = mark_u[j] + (e - mark_l[j]) * slope
        out.append((estimate - round(estimate / 1e9) * 1e9) / 1000.0)
    return float(np.median(out))


def chrony_conf(lan_cidr: str = "192.168.50.0/24", pps_device: str = "/dev/pps0") -> str:
    """chrony settings for a Pi that takes time from GPS (gpsd + PPS) and serves the LAN.

    Not yet run on the Pi: treat as a starting point and check ``chronyc sources`` there.
    """
    return "\n".join([
        "# GPS time of day from gpsd (coarse), locked to the PPS edge (fine)",
        "refclock SHM 0 refid NMEA offset 0.0 delay 0.2 noselect",
        f"refclock PPS {pps_device} refid PPS lock NMEA prefer",
        "# Serve the test LAN; keep serving from the local clock when GPS is lost",
        f"allow {lan_cidr}",
        "local stratum 10",
        "makestep 1.0 3",
        "rtcsync",
        ""])


def windows_ntp_client_commands(server_ip: str, poll_s: int = 64) -> list[str]:
    """Commands for an elevated PowerShell on a Windows 10 or 11 client of the LAN time server.

    0x9 = use the special poll interval (0x1) in client mode (0x8). Not yet run on the test PC.
    """
    key = r"HKLM\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpClient"
    return [
        "sc.exe config w32time start= auto",
        f'reg add "{key}" /v SpecialPollInterval /t REG_DWORD /d {poll_s} /f',
        f'w32tm /config /manualpeerlist:"{server_ip},0x9" /syncfromflags:manual /reliable:no /update',
        "Restart-Service w32time",
        "w32tm /resync /force",
        "w32tm /query /status",
        f"w32tm /stripchart /computer:{server_ip} /samples:5 /dataonly",
    ]
