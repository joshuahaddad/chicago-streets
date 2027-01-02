"""Time the getvehicles parsers, Blood's and Python's, on one made-up body, their processes taking turns.

From the repo root: `uv run python blood/parity/ingest/bench.py build/bench`, the argument being the binary of
`cs.ingest.bench_tool.main`. Each process parses the body several times and reports its median.
"""

import json
import os
import statistics
import subprocess
import sys
import time
from datetime import datetime

from chicago_streets.ingest.bus_tracker.vehicles import parse_vehicles

AT = datetime(2026, 11, 20, 14, 16)
RUNS = 7


def body(vehicles):
    """`vehicles` records as CTA sends them, each with its own values."""
    records = [
        {
            "vid": str(1000 + i), "tmstmp": f"20261120 08:{i % 60:02}:{i % 59:02}", "lat": str(41.6 + i % 9973 / 24931),
            "lon": str(-87.9 + i % 9949 / 24877), "hdg": str(i % 360), "pid": 900 + i % 300, "rt": str(i % 180),
            "des": f"Terminal {i % 97}", "pdist": i * 37 % 90000, "dly": i % 19 == 0, "tatripid": str(88000000 + i),
            "origtatripno": str(260000000 + i), "tablockid": f"{i % 180} -{700 + i % 99}", "zone": "", "mode": 1,
            "psgld": ["N/A", "EMPTY", "FULL", "HALF_EMPTY"][i % 4], "stst": i * 61 % 86400, "stsd": "2026-11-20",
        }
        for i in range(vehicles)
    ]  # fmt: skip
    return json.dumps({"bustime-response": {"vehicle": records}}).encode()


def python_side(data, rounds):
    times = []
    for _ in range(rounds):
        start = time.perf_counter_ns()
        parsed = parse_vehicles(data, polled_at=AT)
        times.append(time.perf_counter_ns() - start)
    print(sorted(times)[rounds // 2] // 1000, len(parsed.records))


def main():
    if sys.argv[1] == "--python":
        python_side(sys.stdin.buffer.read(), int(os.environ["ROUNDS"]))
        return
    sides = {"blood": [sys.argv[1]], "python": [sys.executable, __file__, "--python"]}
    for vehicles, rounds in ((200, 200), (20_000, 10)):
        data = body(vehicles)
        medians = {name: [] for name in sides}
        for _ in range(RUNS):
            for name, command in sides.items():
                out = subprocess.run(
                    command, input=data, capture_output=True, check=True, env={**os.environ, "ROUNDS": str(rounds)}
                )
                micros, records = map(int, out.stdout.split())
                assert records == vehicles
                medians[name].append(micros)
        print(f"{vehicles} vehicles, {len(data) / 1e6:.2f} MB, load {os.getloadavg()[0]:.1f}")
        for name, found in medians.items():
            middle = statistics.median(found)
            print(f"  {name:6} {middle:>8.0f} us ({min(found)}-{max(found)}), {len(data) / middle:.0f} MB/s")
        print(f"  ratio {statistics.median(medians['python']) / statistics.median(medians['blood']):.1f}")


if __name__ == "__main__":
    main()
