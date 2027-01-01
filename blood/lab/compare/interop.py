"""Calls Blood kernels from Python on numpy's own memory, and times them against numpy.

cd blood/lab/ffi && blood build lab.ffi --emit cdylib -o liblab.so
OPENBLAS_NUM_THREADS=1 uv run --frozen --with numpy python blood/lab/compare/interop.py liblab.so
"""

import ctypes
import sys
import time
from collections.abc import Callable

import numpy as np

F64 = np.ctypeslib.ndpointer(np.float64, flags="C_CONTIGUOUS")
I64 = np.ctypeslib.ndpointer(np.int64, flags="C_CONTIGUOUS")
SIZE, U64, DOUBLE = ctypes.c_size_t, ctypes.c_uint64, ctypes.c_double


def load(path: str) -> ctypes.CDLL:
    lab = ctypes.CDLL(path)
    lab.lab_dot.argtypes, lab.lab_dot.restype = [F64, SIZE, F64, SIZE], DOUBLE
    lab.lab_matmul.argtypes = [F64, SIZE, F64, SIZE, F64, SIZE, U64, U64, U64]
    lab.lab_decayed_mean.argtypes = [I64, SIZE, F64, SIZE, DOUBLE, F64, SIZE]
    lab.blood_last_trap_msg.restype = ctypes.c_char_p
    return lab


def decayed_mean(at: np.ndarray, x: np.ndarray, half_life: float) -> np.ndarray:
    """`lab_decayed_mean` as a Python loop."""
    out, total, weight, before = np.empty_like(x), 0.0, 0.0, 0
    for i, (now, value) in enumerate(zip(at.tolist(), x.tolist(), strict=True)):
        keep = 2.0 ** ((before - now) / half_life) if i else 0.0
        total = total * keep + value
        weight = weight * keep + 1.0
        out[i] = total / weight
        before = now
    return out


def median_ms(call: Callable[[], object], runs: int) -> float:
    times = []
    for _ in range(runs):
        start = time.perf_counter()
        call()
        times.append(time.perf_counter() - start)
    return sorted(times)[runs // 2] * 1000


def main() -> None:
    lab = load(sys.argv[1])
    random = np.random.default_rng(1)

    small = np.ones(8)
    checked = median_ms(lambda: [lab.lab_dot(small, 8, small, 8) for _ in range(10_000)], 21) * 100
    bare = ctypes.CDLL(sys.argv[1]).lab_dot
    bare.argtypes, bare.restype = [ctypes.c_void_p, SIZE, ctypes.c_void_p, SIZE], DOUBLE
    at = small.ctypes.data
    plain = median_ms(lambda: [bare(at, 8, at, 8) for _ in range(10_000)], 21) * 100
    print(f"a dot product of 8 numbers: {checked:.0f} ns with ctypes checking the arrays, {plain:.0f} ns without")

    for n in (64, 256, 512):
        a, b = random.uniform(-1, 1, (2, n, n))
        out = np.empty((n, n))

        def blood(a: np.ndarray = a, b: np.ndarray = b, out: np.ndarray = out, n: int = n) -> None:
            assert lab.lab_matmul(a, a.size, b, b.size, out, out.size, n, n, n) == 0

        blood()
        print(f"matmul {n}: largest difference from numpy {np.abs(out - a @ b).max():.1e}", end=", ")
        print(f"numpy {median_ms(lambda a=a, b=b: a @ b, 21):.3f} ms, Blood {median_ms(blood, 21):.3f} ms")

    n = 1_000_000
    at = np.cumsum(random.integers(1, 60, n))
    x = random.uniform(0, 1, n)
    out = np.empty(n)
    assert lab.lab_decayed_mean(at, n, x, n, 300.0, out, n) == 0
    print(
        f"decayed mean: largest difference from Python {np.abs(out - decayed_mean(at, x, 300.0)).max():.1e}", end=", "
    )
    python = median_ms(lambda: decayed_mean(at, x, 300.0), 5)
    blood_ms = median_ms(lambda: lab.lab_decayed_mean(at, n, x, n, 300.0, out, n), 21)
    print(f"Python {python:.0f} ms, Blood {blood_ms:.1f} ms")

    print("a dot product of 3 numbers with 4:", lab.lab_dot(np.ones(3), 3, np.ones(4), 4), end=", ")
    print("trap code", lab.blood_last_trap_code(), lab.blood_last_trap_msg())


if __name__ == "__main__":
    main()
