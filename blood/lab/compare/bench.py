"""Runs the lab's programs in turn, round after round, and prints each measurement's best, median and worst.

    uv run --frozen --with numpy python blood/lab/compare/bench.py DIR [ROUNDS]

`DIR` holds `kernels`, `train` and `scale`, built from `lab.timing.main`, `lab.train.main` and
`lab.train.scale.main`; `kernels_c` and `kernels_c_fast`, built from `kernels.c` without and with
`-ffast-math`; and `legs.arrow`, from `legs.py`.
"""

import os
import re
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent


def output(*command: object, **extra: str) -> str:
    environment = {**os.environ, "OPENBLAS_NUM_THREADS": "1", **extra}
    return subprocess.run([str(c) for c in command], env=environment, capture_output=True, text=True, check=True).stdout


def milliseconds(text: str) -> float:
    found = re.findall(r"steps.* in (\d+) ms", text)
    return float(found[0])


def main() -> None:
    lab, rounds = Path(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 5
    times: dict[str, list[float]] = defaultdict(list)
    for name in ("ref", "fused"):
        (lab / name).mkdir(exist_ok=True)
    for _ in range(rounds):
        for program in ([lab / "kernels"], [sys.executable, HERE / "kernels.py"], [lab / "kernels_c"]):
            for line in output(*program).splitlines():
                name, size, fastest, *_ = line.split("\t")
                times[f"{name} {size} (us)"].append(float(fastest) / 1000)
        for line in output(lab / "kernels_c_fast").splitlines():
            name, size, fastest = line.split("\t")
            times[f"{name} -ffast-math {size} (us)"].append(float(fastest) / 1000)
        legs = lab / "legs.arrow"
        times["train, blas.Ref (ms)"].append(milliseconds(output(lab / "train", legs, lab / "ref")))
        times["train, Fused (ms)"].append(milliseconds(output(lab / "train", legs, lab / "fused", "fused")))
        times["train, numpy (ms)"].append(milliseconds(output(sys.executable, HERE / "network.py", lab / "fused")))
        for threads in (1, 2, 3, 4, 6):
            line = output(lab / "scale", 12, "in-order", BLOOD_THREADS=str(threads))
            fastest = re.findall(r"fastest (\d+) us", line)[0]
            times[f"parallel step, {threads} threads (ms)"].append(float(fastest) / 1000)
    for name, taken in times.items():
        print(f"{name:45} {min(taken):10.3f} {statistics.median(taken):10.3f} {max(taken):10.3f}")
    print("load average", os.getloadavg())


if __name__ == "__main__":
    main()
