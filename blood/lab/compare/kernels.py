"""Times numpy on the kernels `lab.kernels.main` times: name, size, fastest and median nanoseconds a call.

Run with `OPENBLAS_NUM_THREADS=1` for one thread against one.
"""

import time
from collections.abc import Callable

import numpy as np


def per_call(name: str, n: int, runs: int, reps: int, call: Callable[[], object]) -> None:
    times = []
    for _ in range(runs):
        start = time.perf_counter_ns()
        for _ in range(reps):
            call()
        times.append((time.perf_counter_ns() - start) / reps)
    times.sort()
    print(f"{name}\t{n}\t{times[0]:.1f}\t{times[runs // 2]:.1f}")


def main() -> None:
    random = np.random.default_rng(1)
    for n, reps in ((1024, 2000), (1_000_000, 3)):
        a, b = random.uniform(-1, 1, (2, n))
        a32, b32 = a.astype(np.float32), b.astype(np.float32)
        words, at = np.arange(n, dtype=np.uint64), random.integers(0, n, n).astype(np.uint32)
        y = b.copy()
        per_call("np_dot", n, 21, reps, lambda a=a, b=b: a @ b)
        per_call("np_dot32", n, 21, reps, lambda a=a32, b=b32: a @ b)
        per_call("np_axpy", n, 21, reps, lambda a=a, y=y: np.add(y, 1e-9 * a, out=y))
        per_call("np_sum", n, 21, reps, lambda w=words: w.sum())
        per_call("np_gather", n, 21, reps, lambda a=a, at=at: a[at].sum())
    for n, reps in ((64, 50), (256, 3), (512, 1)):
        a, b = random.uniform(-1, 1, (2, n, n))
        c = np.empty((n, n))
        per_call("np_matmul", n, 5, reps, lambda a=a, b=b, c=c: np.matmul(a, b, out=c))


if __name__ == "__main__":
    main()
