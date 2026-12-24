# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""A made-up recorded session with known content, for trying the analysis tools and for their tests.

    truth = practice.make_session(folder, cfg, seconds=120)

writes run files for every sensor in the configuration (marked *simulated* in their headers, so every
display and report says so), a test PC job file, GPS fixes and a live record with marks. What is in it
is returned as ``truth`` and is the yardstick for the tools:

* slow motion: roll, pitch and heave with fixed periods and amplitudes that grow through the session;
* machinery lines at fixed frequencies and broadband vibration that grows the same way;
* the second accelerometer follows the first through a resonance of known frequency and Q;
* slams: short decaying bursts at known times;
* load jobs whose chance of a wrong result rises with the vibration level by a known rule;
* one sensor fault of each kind, if asked for (``faults=True``): a stuck stretch, clipping, a gap;
* GPS PPS edges on the loggers that have a PPS input in the configuration (``pps=False`` leaves them
  out): time marks that arrive late by a known amount with a known spread, and a logger clock that
  wanders off a straight line.

None of this is a model of any real vessel or computer; the numbers are chosen to be easy to find again.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .runfile import FLAG_LOST, RunWriter
from .simnode import _RAW

TRUTH = {   # every value made up
    "roll_period_s": 8.0, "roll_amplitude_deg": 4.0, "pitch_period_s": 6.0, "pitch_amplitude_deg": 1.5,
    "heave_period_s": 7.0, "heave_amplitude_m": 0.5, "lines_hz": [30.0, 120.0], "line_amplitude_g": [0.02, 0.01],
    "broadband_g_rms": 0.01, "resonance_hz": 85.0, "resonance_q": 12.0, "slam_hz": 200.0, "slam_peak_g": 0.8,
    "growth": (0.3, 1.0),           # the sea's strength at the start and at the end, as a factor
    "job_period_s": 0.25, "p_fail_calm": 0.002, "p_fail_rough": 0.10, "flash_period_s": 5.0, "flash_ms": 100,
    "course_deg": 90.0, "speed_kn": 5.0,
}
PPS_TRUTH = {   # every value made up; make_session takes a dict changing any of these as ``pps``
    "mark_delay_us": 350.0,        # every time mark reaches the logger this late
    "stamp_tick_us": 200.0,        # and is stamped up to this much later still (evenly spread)
    "edge_jitter_us": 1.0,         # standard deviation of the PPS edge's capture time
    "wander_us": 150.0,            # the logger's clock strays from a constant rate by this much, as a sine
    "wander_period_s": 90.0,
    "missing_s": None,             # (from, to) session seconds without PPS edges
    "noise_edges": 0,              # edges that are not PPS edges, at made-up times
}


def _nmea(body: str) -> str:
    check = 0
    for ch in body:
        check ^= ord(ch)
    return f"${body}*{check:02X}"


def _resonator(x, rate_hz: float, fn: float, q: float, state=None):
    """Absolute acceleration of a mass on a spring and damper whose base moves with ``x``. Returns the
    response and the filter's state, to carry into the next stretch."""
    from scipy.signal import lfilter

    zeta, dt = 1.0 / (2.0 * q), 1.0 / rate_hz
    wn = 2 * np.pi * fn
    wd = wn * np.sqrt(1 - zeta**2)
    e, k = np.exp(-zeta * wn * dt), wd * dt
    c, sp = e * np.cos(k), e * np.sin(k) / k
    if state is None:
        state = np.zeros((2, x.shape[1]))
    return lfilter([1 - sp, 2 * (sp - c), e * e - sp], [1.0, -2 * c, e * e], x, axis=0, zi=state)


def node_clock_us(truth: dict, node: str, t):
    """What ``node``'s own clock read (microseconds) at session time ``t`` (seconds from the session's
    start) in a practice session with the given ``truth``."""
    c = truth["clock"][node]
    t = np.asarray(t, dtype=np.float64)
    return c["offset_us"] + t * (1 + c["ppm"] * 1e-6) * 1e6 + c["wander_us"] * np.sin(2 * np.pi * t / c["wander_period_s"])


def sea(t, seconds: float, truth: dict = TRUTH):
    """The session's strength factor at time ``t`` (seconds from its start)."""
    lo, hi = truth["growth"]
    return lo + (hi - lo) * np.clip(np.asarray(t, dtype=float) / seconds, 0, 1)


def make_session(folder, cfg: dict, seconds: float = 60.0, start_utc: float | None = None, seed: int = 0,
                 faults: bool = False, slams: int = 3, lib=None, truth: dict | None = None,
                 clock_error_s: dict | None = None, video: bool = False, pps: bool | dict | None = None) -> dict:
    """Write the practice session into ``folder`` (see the module text). Returns the truth, with the slam
    and fault times added. ``clock_error_s`` ({logger: seconds}) makes a logger's time marks wrong by that
    much, for trying the sync check. ``video`` adds a short camera recording with a lamp flash at each slam
    (needs OpenCV). Every logger with a PPS input in the configuration gets its edges, late time marks and a
    wandering clock, with the values of ``PPS_TRUTH`` or those in a dict given as ``pps``; ``pps=False``
    leaves all that out, and a logger named in ``clock_error_s`` gets none either (edges would put its
    clock right). ``truth["pps"]`` holds the values, ``truth["clock"]`` what each logger's clock did, and
    ``node_clock_us`` computes it."""
    import time

    from . import config as cfgmod
    from .library import Library

    lib = lib or Library()
    truth = {**TRUTH, **(truth or {})}
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    t0 = float(start_utc if start_utc is not None else time.time() - seconds - 5)
    truth.update({"t0_utc": t0, "seconds": seconds,
                  "slam_times_s": [float(v) for v in np.linspace(0.25, 0.9, slams) * seconds] if slams else [],
                  "faults": {}})
    (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    two_pi = 2 * np.pi
    pps_nodes = {dev.get("node") for dev in cfg["devices"].values() if dev.get("part") == "pps_input"} \
        - {node for node, wrong in (clock_error_s or {}).items() if wrong}
    pps = bool(pps_nodes) if pps is None else pps
    pps_truth = {**PPS_TRUTH, **(pps if isinstance(pps, dict) else {})}
    pps_nodes = pps_nodes if pps else set()
    pps_rng = np.random.default_rng([seed, 11])      # its own draws, so the sensors' data does not depend on it
    if pps_nodes:
        truth["pps"] = {**pps_truth, "nodes": sorted(pps_nodes),
                        "mark_offset_us": -(pps_truth["mark_delay_us"] + pps_truth["stamp_tick_us"] / 2),
                        "mark_jitter_us": pps_truth["stamp_tick_us"] / np.sqrt(12.0)}
    truth["clock"] = {}

    def motion(t):
        s = sea(t, seconds, truth)
        roll = np.radians(truth["roll_amplitude_deg"]) * s * np.sin(two_pi * t / truth["roll_period_s"])
        pitch = np.radians(truth["pitch_amplitude_deg"]) * s * np.sin(two_pi * t / truth["pitch_period_s"] + 1.0)
        w = two_pi / truth["heave_period_s"]
        up = -truth["heave_amplitude_m"] * s * w * w * np.sin(w * t + 0.5) / 9.80665      # g, from z = A sin(wt)
        return roll, pitch, up

    def base_vibration(t, rate):
        # The structure's own vibration is the same for every sensor on it: drawn from the time alone.
        s = sea(t, seconds, truth)[:, None]
        shared = np.random.default_rng([seed, 7, int(round(t[0] * 1000))])
        x = truth["broadband_g_rms"] * s * shared.standard_normal((len(t), 3))
        for f, a in zip(truth["lines_hz"], truth["line_amplitude_g"]):
            x += a * np.sin(two_pi * f * t)[:, None] * np.array([1.0, 0.6, 0.8])
        for ts in truth["slam_times_s"]:
            after = t - ts
            hit = (after >= 0) & (after < 0.5)
            x[hit] += (truth["slam_peak_g"] * np.exp(-after[hit] / 0.05) * np.sin(two_pi * truth["slam_hz"] * after[hit]))[:, None] \
                * np.array([0.3, 0.3, 1.0])
        return x

    def gravity(roll, pitch, up):
        g = np.stack([-np.sin(pitch), np.sin(roll) * np.cos(pitch), np.cos(roll) * np.cos(pitch)], axis=1)
        return g * (1.0 + up)[:, None]

    nodes: dict[str, list[str]] = {}
    for d, dev in cfg["devices"].items():
        kind = lib.part(dev["part"])["kind"]
        if kind in _RAW:
            nodes.setdefault(cfgmod.device_node(cfg, d), []).append(d)
    accelerometers = [d for d in cfg["devices"] if lib.part(cfg["devices"][d]["part"])["kind"] == "accelerometer"]
    for n, (node, devices) in enumerate(sorted(nodes.items())):
        ppm, offset_us = 15.0 * n, 1_000_000 * (n + 1)
        has_pps = node in pps_nodes
        truth["clock"][node] = {"ppm": ppm, "offset_us": offset_us, "wander_us": pps_truth["wander_us"] if has_pps else 0.0,
                                "wander_period_s": pps_truth["wander_period_s"] if has_pps else 1.0}

        def local(t, node=node):          # the node's own clock at session time t
            return int(round(float(node_clock_us(truth, node, t))))

        streams = []
        for d in devices:
            part = lib.part(cfg["devices"][d]["part"])
            stream = {**part.get("stream", {}), **cfg["devices"][d].get("stream", {})}
            dtype, scale, unit = _RAW[part["kind"]]
            streams.append({"device": d, "dtype": dtype, "channels": stream["channels"], "rate_hz": stream["rate_hz"],
                            "scale": scale, "unit": unit, "kind": part["kind"]})
        path = folder / "cards" / node / "run_practice_p000.rkr"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            w = RunWriter(f, node, "practice", [{k: v for k, v in s.items() if k != "kind"} for s in streams], None,
                          int(t0 * 1e9), extra={"simulated": True, "part": 0, "resumed": 0})
            for k, led in enumerate(d for d, dev in cfg["devices"].items() if dev.get("part") == "led"
                                    and dev.get("settings", {}).get("role", "sync") == "sync" and cfgmod.device_node(cfg, d) == node):
                at, count = truth["flash_period_s"] * (1 + (n + k) % 4) / 4, 0      # each logger's LED at its own times
                while at < seconds - 1:
                    count += 1
                    w.event(local(at), json.dumps({"output": led, "flash_ms": truth["flash_ms"], "n": count}, separators=(",", ":")))
                    truth.setdefault("flash_times_s", {}).setdefault(led, []).append(float(at))
                    at += truth["flash_period_s"] + float(rng.uniform(0, 0.1))
            wrong = float((clock_error_s or {}).get(node, 0.0))
            for k in range(int(seconds) + 1):
                late = (pps_truth["mark_delay_us"] + pps_rng.uniform(0, pps_truth["stamp_tick_us"])) / 1e6 if has_pps else 0.0
                w.time_pair(local(k + late), int((t0 + k + wrong) * 1e9), k)
            if has_pps:       # an edge at every whole UTC second, whatever fraction of a second the session began at
                count, last = 0, None
                gone = pps_truth["missing_s"] or (0.0, 0.0)
                at = [float(u - t0) for u in range(int(np.ceil(t0)), int(np.floor(t0 + seconds)) + 1)]
                edges = [local(s) + int(round(pps_rng.normal(0, pps_truth["edge_jitter_us"]))) for s in at if not gone[0] <= s < gone[1]]
                edges += [local(float(s)) for s in pps_rng.uniform(1, seconds - 1, int(pps_truth["noise_edges"]))]
                for e in sorted(edges):
                    count += 1
                    w.pps(e, count, 0 if last is None else e - last)
                    last = e
            if node == "pi" or not any(s["kind"] == "accelerometer" for s in streams):
                for k in range(int(seconds)):
                    stamp = time.gmtime(t0 + k)
                    lon = 1.0 + k * truth["speed_kn"] * 0.514444 / (111320.0 * np.cos(np.radians(10.0)))   # degrees east at 10 N
                    body = (f"GPRMC,{time.strftime('%H%M%S', stamp)}.00,A,1000.0000,N,"
                            f"{int(lon):03d}{(lon - int(lon)) * 60:07.4f},E,{truth['speed_kn']:.1f},{truth['course_deg']:.1f},"
                            f"{time.strftime('%d%m%y', stamp)},,,A")
                    if node == "pi":
                        w.event(local(float(k)), _nmea(body))
            for i, s in enumerate(streams):
                rate, kind, d = float(s["rate_hz"]), s["kind"], s["device"]
                chunk_s = 2.0 if rate > 100 else seconds
                per_block = max(int(rate * 0.1), 1)
                carry = state = None
                for c0 in np.arange(0.0, seconds, chunk_s):
                    n_s = int(round(min(chunk_s, seconds - c0) * rate))
                    t = c0 + np.arange(n_s) / rate
                    noise = rng.standard_normal((n_s, len(s["channels"])))
                    if kind == "accelerometer":
                        roll, pitch, up = motion(t)
                        vib = base_vibration(t, rate)
                        which = accelerometers.index(d) if d in accelerometers else 0
                        if which == 1:           # follows the first through the resonance
                            vib, state = _resonator(vib, rate, truth["resonance_hz"], truth["resonance_q"], state)
                        elif which >= 2:
                            vib = 0.5 * vib
                        x = gravity(roll, pitch, up) + vib + 0.0005 * noise
                    elif kind == "imu":
                        roll, pitch, up = motion(t)
                        acc = (gravity(roll, pitch, up) + base_vibration(t, rate) + 0.002 * noise[:, :3]) / 0.000122
                        gyro = np.degrees(np.stack([np.gradient(roll, t), np.gradient(pitch, t), np.zeros(n_s)], axis=1)) / 0.0175
                        x = np.hstack([acc, gyro + 2 * noise[:, 3:6] if noise.shape[1] >= 6 else gyro])[:, : len(s["channels"])]
                    elif kind == "microphone":
                        x = 10 ** (-30 / 20) * np.sqrt(2) * sea(t, seconds, truth)[:, None] * np.sin(two_pi * 240 * t)[:, None] \
                            + 10 ** (-65 / 20) * noise
                    elif kind == "temperature":
                        x = 30.0 + 10.0 * (t / seconds)[:, None] + 0.05 * noise
                    else:                        # current
                        x = 3.0 + 1.5 * sea(t, seconds, truth)[:, None] + 0.02 * noise
                    if faults and kind == "accelerometer" and d == accelerometers[-1]:
                        stuck = (t >= 0.40 * seconds) & (t < 0.40 * seconds + 2.0)
                        if stuck.any():
                            x[stuck] = x[stuck][0] if carry is None else carry
                            carry = x[stuck][-1]
                        clip = (t >= 0.60 * seconds) & (t < 0.60 * seconds + 0.5)
                        x[clip, 2] += 6.0 * np.sin(two_pi * 15 * t[clip])
                        truth["faults"][d] = {"stuck_s": [0.40 * seconds, 0.40 * seconds + 2.0],
                                              "clipping_s": [0.60 * seconds, 0.60 * seconds + 0.5],
                                              "gap_s": [0.75 * seconds, 0.75 * seconds + 1.0]}
                    if s["dtype"].startswith("int"):
                        info = np.iinfo(s["dtype"])
                        raw = np.clip(np.round(x / s["scale"]), info.min, info.max).astype(s["dtype"])
                    else:
                        raw = x.astype(s["dtype"])
                    lost = False
                    for b0 in range(0, n_s, per_block):
                        tb = c0 + b0 / rate
                        if faults and kind == "accelerometer" and d == accelerometers[-1] and 0.75 * seconds <= tb < 0.75 * seconds + 1.0:
                            lost = True
                            continue
                        w.samples(i, local(tb), raw[b0:b0 + per_block], FLAG_LOST if lost else 0)
                        lost = False
            w.close(local(seconds), dropped_samples=0)
    # ---- test PC jobs: the chance of a wrong result rises with the sea's strength --------------------------
    lo, hi = truth["growth"]
    rows = [{"header": True, "spec": {"practice": True}, "reference": [], "utc_ns": int(t0 * 1e9), "python": "practice"}]
    job, failed = 0, []
    for t in np.arange(truth["job_period_s"], seconds, truth["job_period_s"]):
        share = (sea(t, seconds, truth) - lo) / (hi - lo)
        p = truth["p_fail_calm"] + (truth["p_fail_rough"] - truth["p_fail_calm"]) * share**2
        bad = bool(rng.random() < p)
        failed += [float(t)] if bad else []
        rows.append({"job": job, "kernel": "practice", "entry": 0, "start_utc_ns": int((t0 + t - 0.2) * 1e9),
                     "end_utc_ns": int((t0 + t) * 1e9), "wall_s": 0.2, "compute_s": 0.18, "returncode": 0, "exit": "0",
                     "detail": None, "stderr_tail": "", "outcome": "wrong_result" if bad else "ok"})
        job += 1
    (folder / "testpc").mkdir(exist_ok=True)
    (folder / "testpc" / "burst.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    truth.update({"jobs": job, "failed_times_s": failed})
    # ---- the live record: marks an operator might have made ---------------------------------------------------
    marks = [{"id": 1, "t": t0, "kind": "meta", "key": "", "simulated": True},
             {"id": 2, "t": t0 + 0.1 * seconds, "kind": "mark", "key": "operator", "level": "note", "text": "practice: leaving shelter"}]
    marks += [{"id": 3 + k, "t": t0 + ts, "kind": "mark", "key": "operator", "level": "note", "text": "practice: impact felt",
               "source": "button"} for k, ts in enumerate(truth["slam_times_s"])]
    (folder / "live.jsonl").write_text("\n".join(json.dumps(m) for m in marks) + "\n", encoding="utf-8")
    if video:
        from .camera import _cv2, practice_frame

        cv2 = _cv2()
        (folder / "video").mkdir(exist_ok=True)
        fps, length = 20.0, min(seconds, 30.0)
        for c, late in (("cam_0", 0.0), ("cam_1", 0.1)):          # the second camera's clock runs two frames late
            writer = cv2.VideoWriter(str(folder / "video" / f"{c}.avi"), cv2.VideoWriter_fourcc(*"MJPG"), fps, (640, 360), False)
            lines = ["frame,utc_ns"]
            for k in range(int(length * fps)):
                t = k / fps
                frame = practice_frame(t)
                if any(0 <= t - ts < 0.3 for ts in truth["slam_times_s"]):
                    frame = cv2.add(frame, 90)
                for row, led in enumerate(sorted(truth.get("flash_times_s", {}))):      # the loggers' sync LEDs, top right
                    if any(0 <= t - tf < truth["flash_ms"] / 1000.0 for tf in truth["flash_times_s"][led]):
                        frame[16 + 40 * row:32 + 40 * row, 600:616] = 255
                writer.write(frame)
                lines.append(f"{k},{int((t0 + t + late) * 1e9)}")
            writer.release()
            (folder / "video" / f"{c}_frames.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        truth["video"] = {"seconds": length, "fps": fps, "camera_late_s": {"cam_0": 0.0, "cam_1": 0.1},
                          "led_px": {led: [608, 24 + 40 * row] for row, led in enumerate(sorted(truth.get("flash_times_s", {})))}}
    (folder / "practice_truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return truth


def make_swing(folder, cfg: dict, radius_m: float = 0.15, amplitude_deg: float = 30.0, frequency_hz: float = 1.0,
               seconds: float = 20.0, plane: str = "vertical", imu: str = "imu_0", acc: str = "acc_0", follow: float = 0.9,
               lag_s: float = 0.03, camera_late_s: float = 0.06, acc_scale: float = 1.0, video: bool = True,
               start_utc: float | None = None, seed: int = 0, lib=None, lens: dict | None = None) -> dict:
    """A made-up swing-arm session (``rigkit.swingarm``): an inertial sensor and an accelerometer at
    ``radius_m`` on an arm that a servo swings, and a camera looking along the shaft at a tag on the arm.

    The arm reaches ``follow`` times the commanded amplitude and lags the command by ``lag_s`` (as a
    servo does); the accelerometer reads ``acc_scale`` times the truth; the camera's times are
    ``camera_late_s`` late. Sensor axes: x outward along the arm, y in the direction of swing, z along
    the shaft. Also written: ``servo_swing.csv``, the command as the servo sketch prints it. Returns the truth.

    The tag turns with the arm. With ``lens`` (a lens dict of 640 x 360, for example
    ``lenscal.practice_lens((640, 360))``) the video is what a camera with that lens would record: the
    arc is bent by the lens, and ``pivot_px`` and ``radius_px`` in the truth are those of the picture with
    the distortion taken out.
    """
    import time

    from . import config as cfgmod
    from .library import Library
    from .swingarm import expected

    lib = lib or Library()
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    t0 = float(start_utc if start_utc is not None else time.time() - seconds - 5)
    swing_deg, phase = follow * amplitude_deg, -2 * np.pi * frequency_hz * lag_s
    truth = {"radius_m": radius_m, "commanded_deg": amplitude_deg, "swing_deg": swing_deg, "frequency_hz": frequency_hz,
             "plane": plane, "lag_s": lag_s, "camera_late_s": camera_late_s, "acc_scale": acc_scale, "t0_utc": t0,
             "seconds": seconds, "imu": imu, "acc": acc, "pivot_px": [320.0, 40.0], "radius_px": 220.0}
    (folder / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    for k, device in enumerate([imu, acc]):
        node = cfgmod.device_node(cfg, device)
        part = lib.part(cfg["devices"][device]["part"])
        stream = {**part.get("stream", {}), **cfg["devices"][device].get("stream", {})}
        dtype, scale, unit = _RAW[part["kind"]]
        rate = float(stream["rate_hz"])
        t = np.arange(int(seconds * rate)) / rate
        m = expected(t, radius_m, swing_deg, frequency_hz, plane, phase)
        xyz = np.stack([m["radial_g"], m["tangential_g"], m["axial_g"]], axis=1)
        if part["kind"] == "imu":
            gyro = np.stack([np.zeros_like(t), np.zeros_like(t), m["rate_dps"]], axis=1)
            x = np.hstack([(xyz + 0.002 * rng.standard_normal(xyz.shape)) / 0.000122, (gyro + 0.05 * rng.standard_normal(gyro.shape)) / 0.0175])
            x = x[:, : len(stream["channels"])]
        else:
            x = acc_scale * xyz + 0.001 * rng.standard_normal(xyz.shape)
        info = np.iinfo(dtype) if dtype.startswith("int") else None
        raw = np.clip(np.round(x / scale), info.min, info.max).astype(dtype) if info else x.astype(dtype)
        path = folder / "cards" / node / "run_swing_p000.rkr"
        path.parent.mkdir(parents=True, exist_ok=True)
        offset_us, ppm = 2_000_000 * (k + 1), 12.0 * k
        local = lambda ts, o=offset_us, p=ppm: int(round(o + ts * (1 + p * 1e-6) * 1e6))        # noqa: E731
        with open(path, "wb") as f:
            w = RunWriter(f, node, "swing", [{"device": device, "dtype": dtype, "channels": stream["channels"], "rate_hz": rate,
                                              "scale": scale, "unit": unit}], None, int(t0 * 1e9),
                          extra={"simulated": True, "part": 0, "resumed": 0})
            for s in range(int(seconds) + 1):
                w.time_pair(local(float(s)), int((t0 + s) * 1e9), s)
            per_block = max(int(rate * 0.1), 1)
            for b0 in range(0, len(raw), per_block):
                w.samples(0, local(b0 / rate), raw[b0:b0 + per_block])
            w.close(local(seconds), dropped_samples=0)
    command_t = np.arange(0, seconds, 0.02)
    lines = ["t_us,commanded_deg,pulse_us"] + [f"{int(ts * 1e6)},{amplitude_deg * np.sin(2 * np.pi * frequency_hz * ts):.3f},"
                                               f"{1500 + 10.0 * amplitude_deg * np.sin(2 * np.pi * frequency_hz * ts):.0f}" for ts in command_t]
    (folder / "servo_swing.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if video:
        from .camera import _cv2, make_tag

        cv2 = _cv2()
        (folder / "video").mkdir(exist_ok=True)
        fps, size = 30.0, 64
        tag = np.where(make_tag(0, size) > 127, 215, 35).astype(np.uint8)
        writer = cv2.VideoWriter(str(folder / "video" / "cam_0.avi"), cv2.VideoWriter_fourcc(*"MJPG"), fps, (640, 360), False)
        rows = ["frame,utc_ns"]
        for k in range(int(seconds * fps)):
            ts = k / fps
            theta = np.radians(expected(np.array([ts]), radius_m, swing_deg, frequency_hz, plane, phase)["angle_deg"][0])
            cx = truth["pivot_px"][0] + truth["radius_px"] * np.sin(theta)
            cy = truth["pivot_px"][1] + truth["radius_px"] * np.cos(theta)
            frame = np.full((360, 640), 110, np.uint8)
            half = size / 2.0
            turn = np.array([[np.cos(theta), np.sin(theta)], [-np.sin(theta), np.cos(theta)]])      # the tag turns with the arm
            quad = np.array([cx, cy]) + np.array([[-half, -half], [half, -half], [half, half], [-half, half]]) @ turn.T
            if lens is not None:        # where this lens puts those points
                from . import lenscal

                rays = np.column_stack([(quad[:, 0] - lens["cx"]) / lens["fx"], (quad[:, 1] - lens["cy"]) / lens["fy"], np.ones(4)])
                quad = lenscal.project(lens, rays, np.zeros(3), np.zeros(3))
            flat = np.array([[0, 0], [size, 0], [size, size], [0, size]], dtype=np.float32)
            warp = cv2.getPerspectiveTransform(flat, quad.astype(np.float32))
            drawn = cv2.warpPerspective(tag, warp, (640, 360), flags=cv2.INTER_LINEAR, borderValue=0)
            cover = cv2.warpPerspective(np.full_like(tag, 255), warp, (640, 360), flags=cv2.INTER_LINEAR, borderValue=0)
            pad = cv2.dilate(cover, np.ones((9, 9), np.uint8))                                       # a light border round the tag
            frame[pad > 0] = 215
            frame[cover > 127] = drawn[cover > 127]
            cv2.putText(frame, "SIMULATED", (10, 348), cv2.FONT_HERSHEY_SIMPLEX, 0.6, 255, 2)
            writer.write(frame)
            rows.append(f"{k},{int((t0 + ts + camera_late_s) * 1e9)}")
        writer.release()
        (folder / "video" / "cam_0_frames.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    (folder / "practice_truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    return truth
