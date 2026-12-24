# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Run files: what a logger node writes during a run, and how to read it back.

Layout (little-endian)::

    file header   "RKR1" | u16 version (1) | u16 N | N bytes JSON
    block         "BK" | u8 type | u8 stream | u32 payload bytes | u64 t_local_us | u32 seq
                  | u16 flags | u16 CRC16 of the 22 bytes before it | payload | u32 CRC32 of payload
    ...           blocks repeat to the end of the file

The JSON header names the node, the run, the configuration hash and the streams
(device, sample type, channels, nominal rate, scale, unit).

Block types:

1 samples    ``stream`` indexes the header's stream list; payload is raw samples, interleaved by
             channel; ``t_local_us`` is the node clock at the first sample; ``seq`` counts this
             stream's blocks from 0, so a gap shows lost data
2 time pair  payload u64 UTC ns, u16 sync number; ``t_local_us`` is the node clock at that sync mark
3 event      payload UTF-8 text (JSON where possible)
4 end        payload JSON totals; a file without it was cut short (power loss, card full)
5 PPS edge   ``t_local_us`` is the node clock at a rising edge of the GPS's pulse per second; payload
             u32 edge number since the input was set up, u32 microseconds since the edge before
             (0 for the first). The edge carries no time of day: the reader takes its second from the
             nearest time pair (``timesync.fit_clock_pps``)

Every block is self-checking, so a reader recovers everything up to a damaged or missing
tail and can resynchronise on the next "BK" with a valid header CRC.
Flags: bit 0 = samples were lost before this block (sensor or buffer overrun), bit 1 = sensor
read error inside this block.
"""

from __future__ import annotations

import json
import struct
import zlib

import numpy as np

from .protocol import crc16

MAGIC = b"RKR1"
VERSION = 1
BLOCK_MAGIC = b"BK"
HEAD = struct.Struct("<2sBBIQIH")   # 22 bytes, then u16 header CRC
SAMPLES, TIME_PAIR, EVENT, END, PPS = 1, 2, 3, 4, 5
FLAG_LOST, FLAG_READ_ERROR = 1, 2


def _block(btype: int, stream: int, t_local_us: int, seq: int, flags: int, payload: bytes) -> bytes:
    head = HEAD.pack(BLOCK_MAGIC, btype, stream, len(payload), int(t_local_us), seq & 0xFFFFFFFF, flags)
    return head + struct.pack("<H", crc16(head)) + payload + struct.pack("<I", zlib.crc32(payload))


class RunWriter:
    """Writes a run file to a binary file object."""

    def __init__(self, fileobj, node: str, run_id: str, streams: list[dict], config_sha256: str | None = None,
                 start_utc_ns: int | None = None, extra: dict | None = None):
        self.f = fileobj
        self.streams = streams
        self._seq = [0] * len(streams)
        self._samples = [0] * len(streams)
        self._blocks = 0
        header = {"node": node, "run_id": run_id, "config_sha256": config_sha256, "start_utc_ns": start_utc_ns,
                  "clock": "local_us", "streams": streams, **(extra or {})}
        head = json.dumps(header, separators=(",", ":")).encode("utf-8")
        self.f.write(MAGIC + struct.pack("<HH", VERSION, len(head)) + head)

    def samples(self, stream: int, t_local_us: int, data, flags: int = 0) -> None:
        s = self.streams[stream]
        raw = np.ascontiguousarray(data, dtype=np.dtype(s["dtype"]).newbyteorder("<"))
        self.f.write(_block(SAMPLES, stream, t_local_us, self._seq[stream], flags, raw.tobytes()))
        self._seq[stream] += 1
        self._samples[stream] += raw.size // len(s["channels"])
        self._blocks += 1

    def time_pair(self, t_local_us: int, utc_ns: int, sync_id: int = 0) -> None:
        self.f.write(_block(TIME_PAIR, 0, t_local_us, 0, 0, struct.pack("<QH", int(utc_ns), sync_id & 0xFFFF)))

    def pps(self, t_local_us: int, number: int = 0, since_last_us: int = 0) -> None:
        """A rising PPS edge at node time ``t_local_us``."""
        self.f.write(_block(PPS, 0, t_local_us, 0, 0, struct.pack("<II", number & 0xFFFFFFFF, min(int(since_last_us), 0xFFFFFFFF))))

    def event(self, t_local_us: int, text) -> None:
        if not isinstance(text, str):
            text = json.dumps(text, separators=(",", ":"))
        self.f.write(_block(EVENT, 0, t_local_us, 0, 0, text.encode("utf-8")))

    def close(self, t_local_us: int = 0, **totals) -> None:
        end = {"blocks": self._blocks, "samples": self._samples, **totals}
        self.f.write(_block(END, 0, t_local_us, 0, 0, json.dumps(end, separators=(",", ":")).encode("utf-8")))
        self.f.flush()


class Run:
    """A run file read into memory."""

    def __init__(self, header: dict):
        self.header = header
        self.streams = header["streams"]
        self._raw = [[] for _ in self.streams]
        self.blocks = [[] for _ in self.streams]      # per stream: (t_local_us, n_samples, seq, flags)
        self.time_pairs: list[tuple[int, int]] = []    # (local_us, utc_ns)
        self.pps_edges: list[int] = []                 # node clock at each rising PPS edge
        self.pps_info: list[tuple[int, int]] = []      # per edge: its number, microseconds since the edge before
        self.events: list[tuple[int, str]] = []
        self.end: dict | None = None
        self.problems: list[str] = []

    # ---- reading results ---------------------------------------------------------
    def stream_index(self, device: str) -> int:
        for i, s in enumerate(self.streams):
            if s["device"] == device:
                return i
        raise KeyError(f"no stream for device '{device}'; streams: {[s['device'] for s in self.streams]}")

    def raw(self, stream: int) -> np.ndarray:
        s = self.streams[stream]
        channels = len(s["channels"])
        if not self._raw[stream]:
            return np.zeros((0, channels), dtype=s["dtype"])
        return np.concatenate(self._raw[stream]).reshape(-1, channels)

    def sample_times_us(self, stream: int) -> np.ndarray:
        """Node-clock time of every sample.

        Inside a block, samples are spread evenly up to the next block's start, which follows
        the sensor's real rate; the last block (and a block before a gap) uses the nominal rate.
        """
        s = self.streams[stream]
        blocks = self.blocks[stream]
        out = []
        for k, (t0, n, seq, flags) in enumerate(blocks):
            step = 1e6 / s["rate_hz"]
            if k + 1 < len(blocks) and n:
                t1, _, seq1, flags1 = blocks[k + 1]
                if seq1 == seq + 1 and not flags1 & FLAG_LOST and 0.5 * step < (t1 - t0) / n < 2 * step:
                    step = (t1 - t0) / n
            out.append(t0 + step * np.arange(n))
        return np.concatenate(out) if out else np.zeros(0)

    def clock_fit(self, use_pps: bool = True) -> dict | None:
        """The conversion from this run's node clock to UTC: from its PPS edges where it has them
        (``source`` "pps", with the time marks' offset and jitter measured against them), otherwise the
        straight line through its time marks (``source`` "marks"). ``use_pps=False`` gives the marks' line
        whatever the file holds."""
        from .timesync import best_clock

        return best_clock(self.time_pairs, self.pps_edges if use_pps else ())

    def frame(self, device: str):
        """Samples of one device in physical units, with node time and, when time pairs exist, UTC."""
        import pandas as pd

        i = self.stream_index(device)
        s = self.streams[i]
        frame = pd.DataFrame(self.raw(i) * s.get("scale", 1.0), columns=s["channels"])
        t_us = self.sample_times_us(i)
        frame.insert(0, "t_s", (t_us - (t_us[0] if len(t_us) else 0)) / 1e6)
        frame.insert(1, "t_local_us", t_us)
        fit = self.clock_fit()
        if fit:
            frame.insert(2, "utc", pd.to_datetime(fit["to_utc_ns"](t_us).astype("int64"), unit="ns", utc=True))
        return frame

    def summary(self):
        import pandas as pd

        rows = []
        for i, s in enumerate(self.streams):
            b = self.blocks[i]
            n = sum(x[1] for x in b)
            span = (b[-1][0] - b[0][0]) / 1e6 if len(b) > 1 else 0.0
            n_span = n - b[-1][1] if b else 0
            rows.append({"device": s["device"], "blocks": len(b), "samples": n,
                         "nominal_rate_hz": s["rate_hz"],
                         "measured_rate_hz": n_span / span if span > 0 else None,
                         "seq_gaps": sum(1 for a, c in zip(b, b[1:]) if c[2] != a[2] + 1) + (1 if b and b[0][2] != 0 else 0),
                         "blocks_flagged_lost": sum(1 for x in b if x[3] & FLAG_LOST),
                         "blocks_flagged_read_error": sum(1 for x in b if x[3] & FLAG_READ_ERROR)})
        return pd.DataFrame(rows)


def read_run(source) -> Run:
    """Read a run file from a path, bytes, or a binary file object."""
    if isinstance(source, (bytes, bytearray)):
        blob = bytes(source)
    elif hasattr(source, "read"):
        blob = source.read()
    else:
        with open(source, "rb") as f:
            blob = f.read()
    if blob[:4] != MAGIC:
        raise ValueError("not a run file (magic bytes differ)")
    version, n = struct.unpack("<HH", blob[4:8])
    if version != VERSION:
        raise ValueError(f"run file version {version}; this reader handles version {VERSION}")
    run = Run(json.loads(blob[8:8 + n].decode("utf-8")))
    pos = 8 + n
    while pos < len(blob):
        head = blob[pos:pos + 24]
        ok = (len(head) == 24 and head[:2] == BLOCK_MAGIC
              and struct.unpack("<H", head[22:24])[0] == crc16(head[:22]))
        if not ok:
            nxt = blob.find(BLOCK_MAGIC, pos + 1)
            if len(head) < 24 or nxt < 0:
                run.problems.append(f"file ends inside a block at byte {pos}")
                break
            if not run.problems or not run.problems[-1].startswith("damaged"):
                run.problems.append(f"damaged block header at byte {pos}; searching for the next block")
            pos = nxt
            continue
        _, btype, stream, length, t_us, seq, flags = HEAD.unpack(head[:22])
        payload = blob[pos + 24:pos + 24 + length]
        tail = blob[pos + 24 + length:pos + 28 + length]
        if len(payload) < length or len(tail) < 4:
            run.problems.append(f"file ends inside a block at byte {pos}")
            break
        pos += 28 + length
        if struct.unpack("<I", tail)[0] != zlib.crc32(payload):
            run.problems.append(f"payload CRC mismatch in block type {btype} at local time {t_us} us; block skipped")
            continue
        if btype == SAMPLES and stream < len(run.streams):
            s = run.streams[stream]
            data = np.frombuffer(payload, dtype=np.dtype(s["dtype"]).newbyteorder("<"))
            run._raw[stream].append(data)
            run.blocks[stream].append((t_us, data.size // len(s["channels"]), seq, flags))
        elif btype == TIME_PAIR:
            utc_ns, _ = struct.unpack("<QH", payload[:10])
            run.time_pairs.append((t_us, utc_ns))
        elif btype == PPS:
            run.pps_edges.append(t_us)
            run.pps_info.append(struct.unpack_from("<II", payload) if len(payload) >= 8 else (0, 0))
        elif btype == EVENT:
            run.events.append((t_us, payload.decode("utf-8", "replace")))
        elif btype == END:
            run.end = json.loads(payload.decode("utf-8"))
    if run.end is None:
        run.problems.append("no end block: the file was cut short")
    return run


def scan_run(path, payload_types=(SAMPLES, TIME_PAIR, EVENT, END)):
    """Read a run file block by block without loading it whole: for files of any size.

    Yields the header dictionary first, then ``(type, stream, t_local_us, seq, flags, payload)`` for
    every sound block. Payloads of block types not in ``payload_types`` are skipped unread and come
    back as None, which makes a pass for the time marks alone fast. Reading stops at the first
    damaged block; ``read_run`` is the reader that searches on past damage.
    """
    with open(path, "rb") as f:
        start = f.read(8)
        if start[:4] != MAGIC:
            raise ValueError("not a run file (magic bytes differ)")
        version, n = struct.unpack("<HH", start[4:8])
        if version != VERSION:
            raise ValueError(f"run file version {version}; this reader handles version {VERSION}")
        yield json.loads(f.read(n).decode("utf-8"))
        while True:
            head = f.read(24)
            if len(head) < 24 or head[:2] != BLOCK_MAGIC or struct.unpack("<H", head[22:24])[0] != crc16(head[:22]):
                return
            _, btype, stream, length, t_us, seq, flags = HEAD.unpack(head[:22])
            if btype not in payload_types:
                f.seek(length + 4, 1)
                yield btype, stream, t_us, seq, flags, None
                continue
            payload, tail = f.read(length), f.read(4)
            if len(payload) < length or len(tail) < 4:
                return
            if struct.unpack("<I", tail)[0] == zlib.crc32(payload):
                yield btype, stream, t_us, seq, flags, payload


def index_run(path, cache: bool = True) -> tuple[dict, dict]:
    """Header and block index of a run file, for reading any part of it without reading the rest.

    The index holds, per block, its type, stream, node time, sequence number, flags, and the offset and
    length of its payload. Building it reads only the 24-byte block headers. With ``cache`` it is kept
    beside the file as ``<name>.idx.npz`` and reused while the file's size and time are unchanged.
    """
    import os
    from pathlib import Path

    path = Path(path)
    stat = os.stat(path)
    side = path.with_name(path.name + ".idx.npz")
    if cache and side.exists():
        try:
            z = np.load(side, allow_pickle=False)
            if int(z["size"]) == stat.st_size and int(z["mtime_ns"]) == stat.st_mtime_ns:
                return json.loads(str(z["header"])), {k: z[k] for k in ("type", "stream", "t_us", "seq", "flags",
                                                                       "offset", "length")}
        except (OSError, ValueError, KeyError):
            pass
    rows = []
    with open(path, "rb") as f:
        start = f.read(8)
        if start[:4] != MAGIC:
            raise ValueError("not a run file (magic bytes differ)")
        version, n = struct.unpack("<HH", start[4:8])
        if version != VERSION:
            raise ValueError(f"run file version {version}; this reader handles version {VERSION}")
        header = json.loads(f.read(n).decode("utf-8"))
        pos = 8 + n
        while True:
            head = f.read(24)
            if len(head) < 24 or head[:2] != BLOCK_MAGIC or struct.unpack("<H", head[22:24])[0] != crc16(head[:22]):
                break
            _, btype, stream, length, t_us, seq, flags = HEAD.unpack(head[:22])
            if pos + 28 + length > stat.st_size:
                break
            rows.append((btype, stream, t_us, seq, flags, pos + 24, length))
            pos += 28 + length
            f.seek(pos)
    a = np.array(rows, dtype=np.int64).reshape(-1, 7)
    index = {"type": a[:, 0].astype(np.uint8), "stream": a[:, 1].astype(np.uint8), "t_us": a[:, 2], "seq": a[:, 3],
             "flags": a[:, 4].astype(np.uint16), "offset": a[:, 5], "length": a[:, 6]}
    if cache:
        try:
            np.savez(side, header=json.dumps(header), size=stat.st_size, mtime_ns=stat.st_mtime_ns, **index)
        except OSError:
            pass                      # a read-only folder: the index is simply rebuilt next time
    return header, index
