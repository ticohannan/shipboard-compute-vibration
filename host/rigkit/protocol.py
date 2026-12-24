# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""Control-bus frames: one format for RS485, a TCP bridge, or an in-process test bus.

Frame on the wire::

    COBS( dst | src | seq | type | payload (0..1024 bytes) | CRC16 low | CRC16 high ) 0x00

COBS removes every zero byte from the frame, so the single 0x00 marks the frame end
and a receiver that joins mid-frame resynchronises at the next zero. The CRC is
CRC-16/CCITT-FALSE over dst..payload.

A reply has the request's type with bit 7 set, the same seq, and a status byte as
the first payload byte (0 = OK). Address 0 is broadcast and is never answered.
Control payloads are small JSON objects; bulk data (file chunks) is binary.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass

BROADCAST = 0
MAX_PAYLOAD = 1024
REPLY = 0x80


class Msg:
    PING = 0x01          # payload echoed back; link and throughput test
    IDENT = 0x02         # -> JSON: name, firmware, board, config hash
    STATUS = 0x03        # -> JSON: state, run id, storage, error counters
    TIME_SYNC = 0x04     # broadcast: u16 sync id; receivers latch their local clock
    TIME_FOLLOWUP = 0x05  # broadcast: u16 sync id, u64 UTC ns at which that sync was sent
    TIME_REPORT = 0x06   # -> JSON: recent (local_us, utc_ns) pairs
    CONFIG_PUT = 0x10    # u32 offset, then a piece of the node's configuration JSON
    CONFIG_COMMIT = 0x11  # 32-byte SHA-256 of the whole text; node checks and stores it
    CONFIG_HASH = 0x12   # -> JSON: sha256 of the stored configuration
    ARM = 0x20           # JSON: run_id, start_utc_ns
    STOP = 0x21          # JSON: stop_utc_ns (0 = now)
    PREVIEW = 0x22       # JSON: on (1 or 0): sample without recording, for PEEK and LIVE before a run
    OUTPUT = 0x23        # JSON: device, and on (1 or 0), level (0 to 255) or flash_ms -> its state and the node time
    SELFTEST = 0x30      # JSON: test name and arguments -> JSON result
    CAPTURE = 0x31       # JSON: device, duration_ms -> JSON: file name and size
    PEEK = 0x32          # JSON: device -> JSON: statistics of the latest block
    LIVE = 0x33          # JSON: device, rate_hz (0 = off) -> binary: reduced samples gathered since the last call
    FILE_LIST = 0x40     # JSON: start index -> JSON: up to 8 entries, more flag
    FILE_INFO = 0x41     # file name -> JSON: size, crc32
    FILE_READ = 0x42     # u32 offset, u16 length, file name -> binary
    FILE_DELETE = 0x43   # file name


class Status:
    OK = 0
    UNKNOWN_COMMAND = 1
    BAD_ARGUMENT = 2
    BUSY = 3
    NOT_FOUND = 4
    IO_ERROR = 5
    names = {0: "OK", 1: "unknown command", 2: "bad argument", 3: "busy", 4: "not found", 5: "I/O error"}


class FrameError(ValueError):
    pass


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def cobs_encode(data: bytes) -> bytes:
    out = bytearray()
    block = bytearray()
    for b in data:
        if b == 0:
            out.append(len(block) + 1)
            out += block
            block.clear()
        else:
            block.append(b)
            if len(block) == 254:
                out.append(255)
                out += block
                block.clear()
    out.append(len(block) + 1)
    out += block
    return bytes(out)


def cobs_decode(data: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data):
        code = data[i]
        if code == 0:
            raise FrameError("zero inside a COBS frame")
        block = data[i + 1:i + code]
        if len(block) != code - 1:
            raise FrameError("truncated COBS block")
        out += block
        i += code
        if code < 255 and i < len(data):
            out.append(0)
    return bytes(out)


@dataclass
class Frame:
    dst: int
    src: int
    seq: int
    type: int
    payload: bytes = b""

    @property
    def is_reply(self) -> bool:
        return bool(self.type & REPLY)

    def encode(self) -> bytes:
        if len(self.payload) > MAX_PAYLOAD:
            raise FrameError(f"payload is {len(self.payload)} bytes; the limit is {MAX_PAYLOAD}")
        body = bytes([self.dst & 0xFF, self.src & 0xFF, self.seq & 0xFF, self.type & 0xFF]) + bytes(self.payload)
        body += struct.pack("<H", crc16(body))
        return cobs_encode(body) + b"\x00"

    @staticmethod
    def decode(raw: bytes) -> "Frame":
        """Decode one frame without its trailing zero."""
        body = cobs_decode(raw)
        if len(body) < 6:
            raise FrameError("frame too short")
        if struct.unpack("<H", body[-2:])[0] != crc16(body[:-2]):
            raise FrameError("CRC mismatch")
        return Frame(body[0], body[1], body[2], body[3], body[4:-2])


class FrameReader:
    """Splits a byte stream into frames. Damaged frames are counted and dropped."""

    def __init__(self):
        self._buf = bytearray()
        self.errors = 0

    def feed(self, data: bytes) -> list[Frame]:
        frames = []
        self._buf += data
        while True:
            end = self._buf.find(0)
            if end < 0:
                break
            raw = bytes(self._buf[:end])
            del self._buf[:end + 1]
            if not raw:
                continue
            try:
                frames.append(Frame.decode(raw))
            except FrameError:
                self.errors += 1
        return frames


def wire_bytes(payload_len: int) -> int:
    """Bytes on the wire for a frame with this payload length."""
    body = 4 + payload_len + 2
    return body + body // 254 + 1 + 1


def json_payload(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


LIVE_HEAD = struct.Struct("<QffHBBHH")   # t0_us, rate_hz, scale, n, channels, format, flags, every
LIVE_LOST, LIVE_IDLE, LIVE_PREVIEW = 1, 2, 4   # LIVE_IDLE: not recording (set in preview too)
LIVE_SLOTS, LIVE_RING, LIVE_STALE_US = 6, 192, 5_000_000
LIVE_REPLY_BYTES = 1000                   # header and samples of one reply; the nodes keep replies to this size


def pack_live(t0_us: int, rate_hz: float, scale: float, rows, channels: int, as_int: bool, flags: int, every: int) -> bytes:
    """Reply to LIVE. ``rows`` are samples in physical units, shape (n, channels)."""
    import numpy as np

    rows = np.asarray(rows, dtype=np.float64).reshape(-1, channels)
    room = (LIVE_REPLY_BYTES - LIVE_HEAD.size) // (channels * (2 if as_int else 4))
    rows = rows[:room]
    if as_int:
        raw = rows / scale
        body = np.clip(np.where(raw < 0, raw - 0.5, raw + 0.5), -32768, 32767).astype("<i2").tobytes()
    else:
        body = rows.astype("<f4").tobytes()
    return LIVE_HEAD.pack(int(t0_us), rate_hz, scale if as_int else 1.0, len(rows), channels, 0 if as_int else 1,
                          flags, every) + body


def unpack_live(payload: bytes) -> dict:
    """LIVE reply as a dictionary; ``samples`` has shape (n, channels) in physical units."""
    import numpy as np

    t0_us, rate_hz, scale, n, channels, fmt, flags, every = LIVE_HEAD.unpack(payload[:LIVE_HEAD.size])
    data = np.frombuffer(payload[LIVE_HEAD.size:], dtype="<f4" if fmt else "<i2")[:n * channels]
    samples = data.reshape(-1, channels).astype(np.float64) * (1.0 if fmt else scale)
    room = (LIVE_REPLY_BYTES - LIVE_HEAD.size) // (max(channels, 1) * (4 if fmt else 2))
    return {"t0_us": t0_us, "rate_hz": rate_hz, "n": n, "channels": channels, "every": every, "samples": samples,
            "lost": bool(flags & LIVE_LOST), "idle": bool(flags & LIVE_IDLE), "preview": bool(flags & LIVE_PREVIEW),
            "full": n >= room}


def pack_file_read(name: str, offset: int, length: int) -> bytes:
    return struct.pack("<IH", offset, length) + name.encode("utf-8")


def unpack_file_read(payload: bytes) -> tuple[str, int, int]:
    offset, length = struct.unpack("<IH", payload[:6])
    return payload[6:].decode("utf-8"), offset, length
