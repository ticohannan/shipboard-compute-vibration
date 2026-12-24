# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""From a recorded session to answers: vibration level over time, errors against vibration level,
and how vibration passes from one place on the structure to another.

    levels = analysis.level_table(ds, "acc_0", window_s=10)            # RMS, peak and band levels per window
    joined = analysis.join_jobs(levels, jobs)                          # the test PC's jobs counted into the windows
    by_level = analysis.failure_rate_by_level(joined, "rms", bins=4)   # error rate per level class, with intervals
    analysis.compare_extremes(by_level)                                # top class against bottom class
    near = analysis.flag_windows(joined, analysis.event_times(ds.marks()))   # windows near power events noted by a person
    analysis.split_by_flag(near)                                       # failures near those events and away from them
    analysis.before_events(ds, "acc_0", error_times)                   # level just before errors against any other time
    tr = analysis.transmissibility(ds, "acc_0", "acc_1", seconds=60)   # gain, phase and coherence against frequency
    analysis.resonances(tr, "x")

What the statistics can and cannot say is written with each function. A higher error rate in the
windows with more vibration is an association: load, temperature and time of day change along with
the sea, and only a controlled comparison (a shaker, or the same load at rest) separates them.
"""

from __future__ import annotations

import numpy as np

from .dataset import Dataset

BANDS_HZ = [(0.0, 2.0), (2.0, 20.0), (20.0, 200.0), (200.0, 2000.0), (2000.0, None)]     # assumed split


def band_name(lo: float, hi: float | None) -> str:
    return f"rms_{lo:g}_{hi:g}Hz" if hi else f"rms_{lo:g}Hz_up"


def band_rms(x, rate_hz: float, bands=BANDS_HZ) -> np.ndarray:
    """RMS of ``x`` (n, channels) about its mean inside each band, shape (bands, channels). The bands'
    squares add up to the overall mean square when they cover 0 to half the sample rate (Parseval)."""
    x = np.asarray(x, dtype=float)
    x = x[:, None] if x.ndim == 1 else x
    n = len(x)
    spec = np.fft.rfft(x - x.mean(axis=0), axis=0)
    power = 2.0 * np.abs(spec) ** 2 / n**2
    power[0] /= 2.0
    if n % 2 == 0:
        power[-1] /= 2.0
    freq = np.fft.rfftfreq(n, 1.0 / rate_hz)
    out = np.zeros((len(bands), x.shape[1]))
    for k, (lo, hi) in enumerate(bands):
        pick = (freq >= lo) & (freq < (hi if hi else np.inf))
        out[k] = np.sqrt(power[pick].sum(axis=0))
    return out


def level_table(ds: Dataset, device: str, window_s: float = 10.0, bands=BANDS_HZ, start=None, end=None,
                axes: str = "sensor", channels: int = 3, sample_s: float | None = None):
    """Vibration level of one sensor in consecutive windows.

    Columns: ``t_s`` and ``utc`` of the window's start, ``seconds`` analysed, ``covered_s`` (how much of
    the window holds data), ``rms`` (all channels
    together, about the mean), ``rms_<channel>``, ``peak`` (largest excursion from the mean on any
    channel), ``crest`` (peak / rms), one column per band (all channels together), and ``gaps``.
    ``channels`` limits the count to the first so many (3: the acceleration axes of a six-channel IMU).
    ``sample_s`` analyses only the first so many seconds of each window, for a quick pass over a long record.
    """
    import pandas as pd

    rows = []
    for part in ds.windows(device, window_s, start=start, end=end, axes=axes):
        x = part.data[:, :channels]
        covered = len(x) / part.rate_hz
        if sample_s:
            x = x[: max(int(sample_s * part.rate_hz), 2)]
        if len(x) < 16:
            continue
        centred = x - x.mean(axis=0)
        rms_ch = centred.std(axis=0)
        total = float(np.sqrt((rms_ch**2).sum()))
        peak = float(np.abs(centred).max())
        row = {"t_s": float(part.seconds[0]), "utc": pd.to_datetime(part.t[0], unit="s", utc=True),
               "seconds": len(x) / part.rate_hz, "covered_s": covered, "rms": total, "peak": peak, "crest": peak / total if total else np.nan}
        row.update({f"rms_{c}": float(v) for c, v in zip(part.channels, rms_ch)})
        levels = band_rms(x, part.rate_hz, bands)
        row.update({band_name(lo, hi): float(np.sqrt((levels[k] ** 2).sum())) for k, (lo, hi) in enumerate(bands)})
        row["gaps"] = part.gaps
        rows.append(row)
    table = pd.DataFrame(rows)
    table.attrs.update({"device": device, "unit": ds.streams[device].info.get("unit", ""), "window_s": window_s, "axes": axes,
                        "t0_utc": ds.t0})
    return table


# ---- errors against vibration level -------------------------------------------------------------------------
def wilson(k: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Wilson score interval for a share of ``k`` out of ``n``."""
    from scipy.stats import norm

    if n <= 0:
        return (np.nan, np.nan)
    z = float(norm.ppf(0.5 + confidence / 2))
    p = k / n
    centre, half = p + z * z / (2 * n), z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    lo, hi = (centre - half) / (1 + z * z / n), (centre + half) / (1 + z * z / n)
    return (0.0 if k == 0 else max(lo, 0.0), 1.0 if k == n else min(hi, 1.0))


def poisson_interval(k: int, exposure: float, confidence: float = 0.95) -> tuple[float, float]:
    """Exact (Garwood) interval for a rate of ``k`` events in ``exposure``."""
    from scipy.stats import chi2

    if exposure <= 0:
        return (np.nan, np.nan)
    a = 1 - confidence
    lo = chi2.ppf(a / 2, 2 * k) / 2 if k > 0 else 0.0
    return (float(lo) / exposure, float(chi2.ppf(1 - a / 2, 2 * k + 2) / 2) / exposure)


def join_jobs(levels, jobs, ok: str = "ok"):
    """Count the test PC's jobs into the level table's windows by the time each job ended.
    ``jobs`` is the table from ``rigkit.burst.read_results``. Adds ``jobs`` and ``failed``."""
    out = levels.copy()
    window = float(levels.attrs.get("window_s") or (np.median(np.diff(levels["t_s"])) if len(levels) > 1 else 1.0))
    starts = out["t_s"].to_numpy(dtype="float64") + float(levels.attrs["t0_utc"])
    done, bad = np.zeros(len(out), dtype=int), np.zeros(len(out), dtype=int)
    if len(jobs):
        ends = jobs["end_utc_ns"].to_numpy(dtype="float64") / 1e9
        k = np.searchsorted(starts, ends, side="right") - 1
        # A window runs to the next one's start where the two adjoin (their starts come from the sensor's
        # own time stamps, so neighbours can be microseconds apart), so that no job falls between them.
        until = starts + window
        adjoin = np.nonzero(np.abs(starts[1:] - until[:-1]) <= 0.01 * window)[0]
        until[adjoin] = starts[adjoin + 1]
        inside = (k >= 0) & (ends < until[np.clip(k, 0, len(starts) - 1)])
        np.add.at(done, k[inside], 1)
        np.add.at(bad, k[inside & (jobs["outcome"].to_numpy() != ok)], 1)
    out["jobs"], out["failed"] = done, bad
    out.attrs.update(levels.attrs)
    return out


POWER_WORDS = ("power", "ups", "generator", "breaker")     # words that make a note a power event


def event_times(notes, words=POWER_WORDS, source: str | None = "operator") -> np.ndarray:
    """UTC seconds of the notes whose text holds one of ``words`` as a whole word, any case.

    ``notes`` is a table with ``utc`` and ``text`` columns: ``Dataset.marks()`` or a conditions log's
    ``operations()``. With the default words it picks out what the people watching the supply entered
    (a dip, the UPS on battery, a generator switched). When the table has a ``source`` column, only
    rows whose source starts with ``source`` count, so that a Windows event or an alarm whose text
    happens to hold one of the words is not taken for a person's note; ``source=None`` takes all rows."""
    import re

    import pandas as pd

    if notes is None or not len(notes):
        return np.array([], dtype="float64")
    pattern = re.compile(r"\b(" + "|".join(re.escape(w) for w in words) + r")\b", re.IGNORECASE)
    hit = notes["text"].fillna("").map(lambda t: bool(pattern.search(str(t))))
    if source is not None and "source" in notes.columns:
        hit &= notes["source"].fillna("").astype(str).str.startswith(source)
    utc = pd.to_datetime(notes.loc[hit, "utc"], utc=True)
    return np.sort((utc - pd.Timestamp(0, tz="UTC")).dt.total_seconds().to_numpy(dtype="float64"))


def flag_windows(levels, times_utc, before_s: float = 5.0, after_s: float = 30.0, column: str = "near_event"):
    """Add a true/false column: the window overlaps the stretch from ``before_s`` before to ``after_s``
    after one of ``times_utc``. The stretch is *assumed*: a person's note comes some seconds after what
    it describes, and a supply disturbance can show in the computer for a while afterwards."""
    out = levels.copy()
    window = float(levels.attrs.get("window_s") or (np.median(np.diff(levels["t_s"])) if len(levels) > 1 else 1.0))
    starts = out["t_s"].to_numpy(dtype="float64") + float(levels.attrs["t0_utc"])
    flag = np.zeros(len(out), dtype=bool)
    for t in np.asarray(times_utc, dtype="float64"):
        flag |= (starts < t + after_s) & (starts + window > t - before_s)
    out[column] = flag
    out.attrs.update(levels.attrs)
    return out


def split_by_flag(joined, column: str = "near_event", confidence: float = 0.95) -> dict:
    """Jobs and failures inside and outside the flagged windows of a table from ``join_jobs``.

    Says how much of the failure count sits near the flagged events. It does not say the events caused
    them; with few flagged windows the interval is wide."""
    out = {}
    for name, part in (("flagged", joined[joined[column]]), ("other", joined[~joined[column]])):
        jobs, failed = int(part["jobs"].sum()), int(part["failed"].sum())
        lo, hi = wilson(failed, jobs, confidence) if jobs else (np.nan, np.nan)
        out[name] = {"windows": int(len(part)), "jobs": jobs, "failed": failed,
                     "failed_share": failed / jobs if jobs else np.nan, "share_low": lo, "share_high": hi}
    return out


def failure_rate_by_level(table, metric: str = "rms", bins=4, confidence: float = 0.95):
    """Error rate of the jobs in classes of vibration level.

    ``bins``: a number (classes holding equal numbers of windows) or a list of class edges in the
    metric's unit. Per class: windows, exposure time, jobs, failed, the failed share with its Wilson
    interval, and failures per hour with an exact Poisson interval. Intervals treat jobs as independent;
    errors that come in bursts make the true uncertainty larger than shown.
    """
    import pandas as pd

    t = table[np.isfinite(table[metric])]
    edges = np.unique(np.quantile(t[metric], np.linspace(0, 1, bins + 1))) if np.isscalar(bins) else np.asarray(bins, dtype=float)
    rows = []
    for k in range(len(edges) - 1):
        last = k == len(edges) - 2
        g = t[(t[metric] >= edges[k]) & ((t[metric] <= edges[k + 1]) if last else (t[metric] < edges[k + 1]))]
        jobs, failed = int(g["jobs"].sum()), int(g["failed"].sum())
        exposure = float(g["covered_s" if "covered_s" in g else "seconds"].sum())
        lo, hi = wilson(failed, jobs, confidence)
        rate_lo, rate_hi = poisson_interval(failed, exposure / 3600.0, confidence)
        rows.append({"level_from": float(edges[k]), "level_to": float(edges[k + 1]), "windows": len(g), "exposure_s": exposure,
                     "jobs": jobs, "failed": failed, "failed_share": failed / jobs if jobs else np.nan,
                     "share_low": lo, "share_high": hi,
                     "failures_per_hour": failed / (exposure / 3600.0) if exposure else np.nan,
                     "per_hour_low": rate_lo, "per_hour_high": rate_hi})
    out = pd.DataFrame(rows)
    out.attrs.update({"metric": metric, "confidence": confidence, "unit": table.attrs.get("unit", "")})
    return out


def compare_extremes(by_level) -> dict:
    """The top level class against the bottom one: ratio of the failed shares, and the probability of a
    split of the failures at least this uneven if the level made no difference (exact binomial test,
    given the jobs each class ran). A small p-value says the classes differ, not why."""
    from scipy.stats import binomtest

    low, high = by_level.iloc[0], by_level.iloc[-1]
    failures, jobs = int(low.failed + high.failed), int(low.jobs + high.jobs)
    if not failures or not low.jobs or not high.jobs:
        return {"ratio": np.nan, "p_value": np.nan, "failures": failures, "note": "too few jobs or no failures to compare"}
    test = binomtest(int(high.failed), failures, high.jobs / jobs)
    ratio = (high.failed / high.jobs) / (low.failed / low.jobs) if low.failed else np.inf
    return {"ratio": float(ratio), "p_value": float(test.pvalue), "failures": failures,
            "note": "top class against bottom class; failures in bursts make this p-value too small"}


def before_events(ds: Dataset, device: str, event_times, before_s: float = 10.0, band=None, baseline: int = 200,
                  exclude_s: float = 30.0, seed: int = 0, channels: int = 3) -> dict:
    """Was the vibration just before the events higher than at other times?

    For each event the RMS (in ``band`` = (lo, hi) Hz when given) of the ``before_s`` seconds before it,
    against the same measure in ``baseline`` windows drawn at random from the record, none within
    ``exclude_s`` of an event. Returns both sets of values, the ratio of their medians, and the
    one-sided Mann-Whitney p-value for "higher before events". Event times as ``Dataset.read`` takes them.
    """
    from scipy.stats import mannwhitneyu

    from .dataset import as_utc_seconds

    def level(t_end: float) -> float:
        x = ds.read(device, start=t_end - before_s, end=t_end).data[:, :channels]
        if len(x) < 16:
            return np.nan
        if band:
            return float(np.sqrt((band_rms(x, ds.streams[device].info["rate_hz"], [band]) ** 2).sum()))
        return float(np.sqrt(((x - x.mean(axis=0)).std(axis=0) ** 2).sum()))

    events = np.array(sorted(as_utc_seconds(t, ds.t0) for t in event_times))
    s = ds.streams[device]
    first, last = float(s.utc[0]) + before_s, ds._end(s)
    rng = np.random.default_rng(seed)
    picks = []
    for t in rng.uniform(first, last, size=baseline * 20):
        if not len(events) or np.abs(events - t).min() > exclude_s:
            picks.append(t)
        if len(picks) >= baseline:
            break
    at_events = np.array([level(t) for t in events])
    at_base = np.array([level(t) for t in picks])
    at_events, at_base = at_events[np.isfinite(at_events)], at_base[np.isfinite(at_base)]
    out = {"events": at_events, "baseline": at_base, "unit": s.info.get("unit", ""), "before_s": before_s, "band": band,
           "median_events": float(np.median(at_events)) if len(at_events) else np.nan,
           "median_baseline": float(np.median(at_base)) if len(at_base) else np.nan, "ratio": np.nan, "p_value": np.nan}
    if len(at_events) and len(at_base):
        out["ratio"] = out["median_events"] / out["median_baseline"] if out["median_baseline"] else np.nan
        out["p_value"] = float(mannwhitneyu(at_events, at_base, alternative="greater").pvalue)
    return out


# ---- from one sensor to another -----------------------------------------------------------------------------
def aligned(ds: Dataset, devices, start=None, seconds: float | None = None, rate_hz: float | None = None,
            axes: str = "sensor", channels: int = 3) -> dict:
    """Several sensors on one common time grid.

    Every sensor runs on its own oscillator, so their samples do not fall at the same instants. Each
    is interpolated (cubic) onto one grid at ``rate_hz`` (default: the lowest of their rates). The
    result is trustworthy up to about a quarter of the lowest sensor rate (``valid_to_hz``); above
    that, interpolation changes the amplitude. Returns ``{"t", "rate_hz", "valid_to_hz", "data": {device: array}}``.
    """
    from scipy.interpolate import CubicSpline

    parts = {d: ds.read(d, start=start, seconds=seconds, axes=axes) for d in devices}
    empty = [d for d, p in parts.items() if len(p) < 8]
    if empty:
        raise ValueError(f"no samples of {empty} in that stretch")
    rate = float(rate_hz or min(p.rate_hz for p in parts.values()))
    t0, t1 = max(p.t[0] for p in parts.values()), min(p.t[-1] for p in parts.values())
    if t1 - t0 < 16 / rate:
        raise ValueError("the sensors' records do not overlap in that stretch")
    grid = t0 + np.arange(int((t1 - t0) * rate)) / rate
    data = {}
    for d, p in parts.items():
        keep = np.concatenate([[True], np.diff(p.t) > 0])
        data[d] = CubicSpline(p.t[keep] - t0, p.data[keep][:, :channels], axis=0)(grid - t0)
    return {"t": grid, "t0": ds.t0, "rate_hz": rate, "valid_to_hz": min(p.rate_hz for p in parts.values()) / 4.0,
            "data": data, "channels": {d: p.channels[:channels] for d, p in parts.items()}, "gaps": sum(p.gaps for p in parts.values())}


def transmissibility(ds: Dataset, reference: str, response: str, start=None, seconds: float | None = None,
                     resolution_hz: float = 1.0, axes: str = "sensor", channels: int = 3):
    """How motion at ``reference`` appears at ``response``, axis by axis, against frequency.

    The H1 estimate (cross spectrum over the reference's own spectrum, averaged over segments), its
    phase, and the coherence: the share of the response that is linearly related to the reference.
    Where coherence is low the gain means little (other sources, noise, or a non-linear path). Axes are
    compared like with like, so use ``axes="case"`` (or "platform") when the sensors are mounted in
    different orientations. Columns: ``frequency_hz`` and per axis ``gain_``, ``phase_deg_``, ``coherence_``.
    """
    import pandas as pd
    from scipy import signal

    both = aligned(ds, [reference, response], start, seconds, axes=axes, channels=channels)
    x, y, rate = both["data"][reference], both["data"][response], both["rate_hz"]
    nper = int(min(max(rate / resolution_hz, 16), len(x)))
    table = {}
    for k, name in enumerate(both["channels"][reference]):
        f, pxx = signal.welch(x[:, k], rate, nperseg=nper, detrend="constant")
        _, pyy = signal.welch(y[:, k], rate, nperseg=nper, detrend="constant")
        _, pxy = signal.csd(x[:, k], y[:, k], rate, nperseg=nper, detrend="constant")
        with np.errstate(divide="ignore", invalid="ignore"):
            h = pxy / pxx
            table[f"gain_{name}"] = np.abs(h)
            table[f"phase_deg_{name}"] = np.degrees(np.angle(h))
            table[f"coherence_{name}"] = np.abs(pxy) ** 2 / (pxx * pyy)
    out = pd.DataFrame({"frequency_hz": f, **table})
    out = out[out.frequency_hz <= both["valid_to_hz"]].reset_index(drop=True)
    out.attrs.update({"reference": reference, "response": response, "segments": max(int(2 * len(x) / nper) - 1, 1),
                      "valid_to_hz": both["valid_to_hz"], "seconds": len(x) / rate, "axes": axes, "gaps": both["gaps"]})
    return out


def resonances(table, channel: str, min_coherence: float = 0.8, min_gain: float = 1.5, count: int = 5,
               f_min: float = 0.0, f_max: float | None = None) -> list[dict]:
    """Peaks of the gain where the coherence is at least ``min_coherence``: frequency, gain, coherence
    and Q from the width of the peak at 1/sqrt(2) of its height (None when the peak has no clear flanks).
    The frequency resolution must be finer than the peak is wide (f / Q), or gain and Q come out too low."""
    f = table["frequency_hz"].to_numpy()
    g, c = table[f"gain_{channel}"].to_numpy(), table[f"coherence_{channel}"].to_numpy()
    ok = (f >= f_min) & (f <= (f_max or f[-1])) & (c >= min_coherence) & np.isfinite(g)
    from scipy.signal import find_peaks

    found = []
    masked = np.where(ok, g, 0.0)
    tops, props = find_peaks(masked, height=min_gain, prominence=0.0)
    # a peak must stand clear of its surroundings by 30 % of its height: ripples on a flank do not count
    tops = [i for i, prom in zip(tops, props["prominences"]) if prom >= 0.3 * masked[i]]
    for i in sorted(tops, key=lambda i: -masked[i])[:count]:
        half, lo, hi = g[i] / np.sqrt(2), i, i
        while lo > 0 and g[lo] > half:
            lo -= 1
        while hi < len(f) - 1 and g[hi] > half:
            hi += 1
        q = None
        if g[lo] <= half and g[hi] <= half and hi > lo:
            f_lo = np.interp(half, [g[lo], g[lo + 1]], [f[lo], f[lo + 1]])
            f_hi = np.interp(half, [g[hi], g[hi - 1]], [f[hi], f[hi - 1]])
            q = float(f[i] / (f_hi - f_lo)) if f_hi > f_lo else None
        found.append({"frequency_hz": float(f[i]), "gain": float(g[i]), "coherence": float(c[i]), "q": q})
    return sorted(found, key=lambda r: r["frequency_hz"])
