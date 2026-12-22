# Copyright (c) 2026, Tico Hannan. BSD 3-Clause License, see LICENSE.
"""One short compute job with a checkable answer. Run as a separate process:

    python -m rigkit.burstjob '{"kernel": "cpu_int_matmul", "n": 256, "rounds": 4, "seed": 1}'

It prints one JSON line: {"ok", "digest", "seconds", "metrics"} and exits with code 0.
``digest`` is the same for every correct run of the same parameters, so the parent process
compares it with a reference; ``ok`` is the job's own check where it has one.
Anything else (no output, another exit code, a crash) is itself a result the parent records.

Kernels:
  cpu_hash          SHA-256 chained over a block of generated data            (CPU, digest)
  cpu_int_matmul    64-bit integer matrix products with wrap-around            (CPU, digest)
  cpu_float_matmul  float64 matrix product, checked by a row-sum identity      (CPU and BLAS, own check)
  ram_pattern       fill a block of memory with a pattern, wait, read it back  (RAM, own check + digest)
  gpu_int_matmul    the integer products on the GPU; same digest as on the CPU (GPU, digest)
  gpu_float_matmul  float32 matrix product on the GPU, row-sum identity        (GPU, own check)
  gpu_vram_pattern  the memory pattern in GPU memory                           (GPU memory, own check + digest)
  fault             misbehaves on purpose, to test the parent: mode crash, abort, wrong, hang, garbage
The GPU kernels need CuPy (pip install cupy-cuda12x, or the build matching the installed CUDA).
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time

MASK = 0xFFFFFFFFFFFFFFFF


def _modules(device: str):
    import numpy as np

    if device == "gpu":
        import cupy as cp

        return np, cp
    return np, np


def _to_host(xp, array):
    return xp.asnumpy(array) if hasattr(xp, "asnumpy") else array


def _int_matrix(np, n: int, seed: int):
    """Deterministic n x n uint64 matrix (the same on every computer and library version)."""
    i = np.arange(n * n, dtype=np.uint64)
    x = (i + np.uint64(seed)) * np.uint64(0x9E3779B97F4A7C15)
    x ^= x >> np.uint64(29)
    x *= np.uint64(0xBF58476D1CE4E5B9)
    x ^= x >> np.uint64(32)
    return x.reshape(n, n)


def hash_kernel(p: dict) -> dict:
    import numpy as np

    data = _int_matrix(np, int((p.get("size_mb", 4) * 131072) ** 0.5) + 1, p.get("seed", 1)).tobytes()
    digest = b""
    for _ in range(int(p.get("rounds", 8))):
        digest = hashlib.sha256(digest + data).digest()
    return {"ok": True, "digest": digest.hex(), "metrics": {"bytes": len(data)}}


def int_matmul_kernel(p: dict, device: str) -> dict:
    np, xp = _modules(device)
    n = int(p.get("n", 256))
    a = xp.asarray(_int_matrix(np, n, p.get("seed", 1)))
    b = xp.asarray(_int_matrix(np, n, p.get("seed", 1) + 7))
    c = a
    for _ in range(int(p.get("rounds", 3))):
        c = xp.matmul(c, b)          # unsigned 64-bit arithmetic wraps around: exact, the same on CPU and GPU
    return {"ok": True, "digest": hashlib.sha256(_to_host(xp, c).tobytes()).hexdigest(), "metrics": {"n": n}}


def row_sum_residual(xp, a, b, c) -> float:
    """Relative error of the identity (A B) 1 = A (B 1). A wrong element anywhere in C = A B breaks it."""
    ones = xp.ones(a.shape[1], dtype=a.dtype)
    lhs, rhs = c @ ones, a @ (b @ ones)
    scale = float(xp.max(xp.abs(a) @ (xp.abs(b) @ ones)))
    return float(xp.max(xp.abs(lhs - rhs))) / max(scale, 1e-30)


def float_matmul_kernel(p: dict, device: str) -> dict:
    np, xp = _modules(device)
    n = int(p.get("n", 512))
    dtype = xp.float32 if device == "gpu" else xp.float64
    base = _int_matrix(np, n, p.get("seed", 1))
    a = xp.asarray((base % np.uint64(2001)).astype(np.float64) / 1000.0 - 1.0, dtype=dtype)
    b = xp.asarray((base.T % np.uint64(1999)).astype(np.float64) / 1000.0 - 1.0, dtype=dtype)
    worst = 0.0
    for _ in range(int(p.get("rounds", 3))):
        worst = max(worst, row_sum_residual(xp, a, b, a @ b))
    tolerance = 1e-4 if device == "gpu" else 1e-11
    return {"ok": worst < tolerance, "digest": None, "metrics": {"n": n, "relative_residual": worst,
                                                                "tolerance": tolerance}}


def pattern_kernel(p: dict, device: str) -> dict:
    """Fill, wait, read back; then the same with every bit inverted. Checked in slices, so the job
    needs little more memory than the block itself."""
    np, xp = _modules(device)
    words = int(p.get("size_mb", 64) * 131072)
    seed, mult, step = xp.uint64(p.get("seed", 1)), xp.uint64(0x9E3779B97F4A7C15), 1 << 20
    hold = float(p.get("hold_s", 0.2))
    block = xp.empty(words, dtype=xp.uint64)

    def expected(lo, hi, invert):
        e = (xp.arange(lo, hi, dtype=xp.uint64) * mult) ^ seed
        return e ^ xp.uint64(MASK) if invert else e

    bad, first_bad = 0, None
    for invert in (False, True):
        for lo in range(0, words, step):
            block[lo:lo + step] = expected(lo, min(lo + step, words), invert)
        time.sleep(hold)
        for lo in range(0, words, step):
            wrong = block[lo:lo + step] != expected(lo, min(lo + step, words), invert)
            count = int(xp.count_nonzero(wrong))
            if count and first_bad is None:
                first_bad = lo + int(xp.argmax(wrong))
            bad += count
    sample = _to_host(xp, block[:: max(words // 4096, 1)])
    return {"ok": bad == 0, "digest": hashlib.sha256(sample.tobytes()).hexdigest()[:16],
            "metrics": {"mb": words / 131072, "mismatched_words": bad, "first_bad_word": first_bad}}


def fault_kernel(p: dict) -> dict:
    mode = p.get("mode", "crash")
    if mode == "crash":
        os._exit(13)
    if mode == "abort":
        os.abort()
    if mode == "hang":
        time.sleep(3600)
    if mode == "garbage":
        print("this is not JSON")
        sys.exit(0)
    return {"ok": True, "digest": "deliberately wrong", "metrics": {}}


def run(params: dict) -> dict:
    kernel = params["kernel"]
    t0 = time.perf_counter()
    if kernel == "cpu_hash":
        out = hash_kernel(params)
    elif kernel in ("cpu_int_matmul", "gpu_int_matmul"):
        out = int_matmul_kernel(params, kernel[:3])
    elif kernel in ("cpu_float_matmul", "gpu_float_matmul"):
        out = float_matmul_kernel(params, kernel[:3])
    elif kernel in ("ram_pattern", "gpu_vram_pattern"):
        out = pattern_kernel(params, "gpu" if kernel.startswith("gpu") else "cpu")
    elif kernel == "fault":
        out = fault_kernel(params)
    else:
        raise ValueError(f"unknown kernel '{kernel}'")
    out["seconds"] = time.perf_counter() - t0
    return out


KERNEL_CLASS = {"cpu_hash": "cpu", "cpu_int_matmul": "cpu", "cpu_float_matmul": "cpu", "ram_pattern": "ram",
                "gpu_int_matmul": "gpu", "gpu_float_matmul": "gpu", "gpu_vram_pattern": "gpu", "fault": "cpu"}

if __name__ == "__main__":
    print(json.dumps(run(json.loads(sys.argv[1]))), flush=True)
