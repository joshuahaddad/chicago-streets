"""Compare the Blood parsers, `classify` and stream codec with the Python ones, on fixtures and made-up mutations.

From the repo root: `uv run python blood/ingest/checks/parity.py build/parity [cases]`, the first argument being the
binary of `cs.ingest.parity_tool.main`. Every answer must be equal. A difference that `known` explains is counted by
its reason; any other is printed, and the exit status is 1.
"""

import base64
import json
import random
import re
import subprocess
import sys
from collections import Counter
from dataclasses import fields
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID

from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.pattern_store import content_hash
from chicago_streets.ingest.bus_tracker.patterns import Pattern, parse_patterns
from chicago_streets.ingest.bus_tracker.poller import poll_id
from chicago_streets.ingest.bus_tracker.predictions import parse_predictions
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.retry import Stop, classify
from chicago_streets.ingest.bus_tracker.stream import encode
from chicago_streets.ingest.bus_tracker.vehicles import parse_vehicles
from chicago_streets.ingest.bus_tracker.writer import PolledRequest

FIXTURES = Path("tests/fixtures/bus_tracker")
EPOCH = datetime(1970, 1, 1)
CALLS = {"vehicles": ("vehicle", "rt"), "predictions": ("prd", "stpid"), "patterns": ("ptr", "pid")}
VALUES = [
    None, "", " ", "N/A", "0", "1", "-7", " 42 ", "+5", "1.5", "1e3", "abc", "1_000", 0, 1, -3, 2.0, 2.75, 1e-7, 1e17,
    12345678901234567,
    True, False, [], {}, [1], "Dévon é中😀", "a\"b\\c\n\x01", "20261101 01:30:00", "20261101 00:59:59",
    "20260308 02:30:00",
    "20261120 08:16:00", "2026-11-20", "2026-02-30", "2026-11-20T08:16:00", 1795184160000, "1795184160123", "EMPTY",
    "FULL", "S", "W",
    "60402", "99999999999", "nan", "inf", "true",
]  # fmt: skip
MESSAGES = [
    "No data found for parameter", "No arrival times",
    "Internal server error - Unable to complete request at this time",
    "Transaction limit for current day has been exceeded.", "Invalid API access key supplied", "Something new",
]  # fmt: skip


def micros(at):
    return (at - EPOCH) // timedelta(microseconds=1)


def stored(record):
    """A record as JSON, in field order."""
    if isinstance(record, Pattern):
        detour = Pattern(pid=0, ln=0.0, rtdir="", dtrid=None, points=record.detour_points, detour_points=())
        return [record.pid, content_hash(record), content_hash(detour)]
    values = {f.name: getattr(record, f.name) for f in fields(record)}
    return {name: value.isoformat() if hasattr(value, "isoformat") else value for name, value in values.items()}


def python_answer(kind, by, requested, at, body):
    try:
        if kind == "vehicles":
            parsed = parse_vehicles(body, polled_at=at)
        elif kind == "predictions":
            parsed = parse_predictions(body, by=by)
        else:
            parsed = parse_patterns(body)
    except MalformedResponse:
        return json.dumps("malformed")
    except Exception as error:
        return f"raised {type(error).__name__}"
    answer = {
        "records": [stored(record) for record in parsed.records],
        "ids": parsed.ids,
        "dropped_ids": parsed.dropped_ids,
        "errors": [[e.msg, e.about] for e in parsed.errors],
    }
    results = classify(parsed, requested=requested)
    if isinstance(results, Stop):
        answer["stop"] = results.error.__name__
    else:
        answer["results"] = [[key, r.status, len(r.records), r.dropped] for key, r in results.items()]
    try:
        return json.dumps(answer)
    except (TypeError, ValueError) as error:
        return f"raised {type(error).__name__}"


def mutated(rng, body, entries, by):  # noqa: C901
    """`body` with a few values changed, records dropped or copied, and error entries added."""
    response = json.loads(json.dumps(body))["bustime-response"]
    records = response.get(entries, [])
    for record in records:
        for target in [record, *record.get("pt", [])[:3]]:
            while rng.random() < 0.25:
                name = rng.choice(list(target))
                if rng.random() < 0.15:
                    del target[name]
                elif name != "pt" or rng.random() < 0.1:
                    target[name] = rng.choice(VALUES)
                if not target:
                    break
    if records and rng.random() < 0.2:
        records.append(rng.choice([records[0], None, 3, "x", []]))
    if rng.random() < 0.3:
        entry = {"msg": rng.choice(MESSAGES)}
        if rng.random() < 0.7:
            entry[by] = rng.choice(["22", "1", "888", 22, None, "99999999"])
        if rng.random() < 0.05:
            entry = rng.choice([{}, {"msg": None}, None, {"msg": 5}])
        response.setdefault("error", []).append(entry)
    if rng.random() < 0.03:
        response[entries] = rng.choice([None, {}, "x", 5])
    return {"bustime-response": response}


def cases(rng, count):
    bodies = {
        kind: [json.loads(path.read_bytes()) for path in sorted(FIXTURES.glob(f"{kind}_*.json"))] for kind in CALLS
    }
    for kind, recorded in bodies.items():
        for body in recorded:
            yield kind, CALLS[kind][1], ("22", "1", "888"), datetime(2026, 11, 20, 14, 16), json.dumps(body).encode()
    for _ in range(count):
        kind = rng.choice(list(CALLS))
        entries, by = CALLS[kind]
        if kind == "predictions" and rng.random() < 0.5:
            by = "vid"
        data = json.dumps(mutated(rng, rng.choice(bodies[kind]), entries, by), ensure_ascii=rng.random() < 0.5).encode()
        if rng.random() < 0.05:
            at = rng.randrange(len(data))
            data = data[:at] + bytes([rng.randrange(256)]) * rng.randrange(2) + data[at + 1 :]
        days = rng.choice([datetime(2026, 11, 1, 5, 30), datetime(2026, 3, 8, 7), datetime(2026, 11, 20, 14, 16)])
        polled_at = days + timedelta(microseconds=rng.randrange(4 * 3600 * 10**6))
        yield kind, by, tuple(rng.sample(["22", "1", "888", "9001", "900002"], 3)), polled_at, data


def message(rng, body, at):
    """A stream message as the Python poller writes it, of the vehicles in `body`."""
    parsed = parse_vehicles(body, polled_at=at)
    record = RequestRecord(
        request=RequestArgs(call="getvehicles", params={"rt": "22,1", "format": "json", "tmres": "s"}),
        raw=rng.choice([None, body, b""]),
        http_status=rng.choice([None, 200, 503]),
        error=rng.choice([None, "Transient"]),
        request_start_time=at,
        request_end_time=at + timedelta(microseconds=rng.randrange(10**7)),
        parsed=parsed.records,
    )
    return encode(
        PolledRequest(poll_id=UUID(int=rng.getrandbits(128)), request_number=rng.randrange(1, 5), record=record)
    )


def known(kind, body, python):  # noqa: C901
    """Why two answers may differ, one of the port's stated deviations, or None."""
    if python.startswith("raised"):
        return f"Python itself raises {python.split()[1]}"
    if "Infinity" in python or "NaN" in python:
        return "a number that isn't finite: dropped"
    entries = json.loads(body)["bustime-response"].get(CALLS[kind][0], [])
    if not isinstance(entries, list):
        return "the record list isn't a list: malformed"
    targets = [target for record in entries if isinstance(record, dict) for target in (record, *points(record))]
    for target in targets:
        scalars = {name: value for name, value in target.items() if name not in ("pt", "dtrpt")}
        if not isinstance(target.get("dtrpt", []), list):
            return "the record list isn't a list: malformed"
        if any(isinstance(value, (list, dict)) for value in scalars.values()):
            return "an object or array where text belongs: dropped, where Python keeps its repr"
        if any(value in ("nan", "inf") for value in scalars.values()):
            return "a number that isn't finite: dropped"
        if kind == "vehicles" and not re.fullmatch(r"\d{8} [\d:]{8}", str(target.get("tmstmp"))):
            return "a time without its leading zeros: dropped"
        if "1_000" in scalars.values():
            return "`1_000` is no number"
        if any(not isinstance(scalars.get(name, ""), str | None) for name in ("zone", "dtrid", "nbus", "stopid")):
            return "a number or bool in an optional text field: kept as text, not as it is"
    return None


def points(record):
    found = record.get("pt", [])
    return [point for point in found if isinstance(point, dict)] if isinstance(found, list) else []


def main():
    binary, count = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 20_000
    rng = random.Random(20261120)  # noqa: S311
    lines, answers, kinds, bodies = [], [], [], []
    for kind, by, requested, at, body in cases(rng, count):
        at_micros = micros(at)
        lines.append(f"{kind}\t{by}\t{','.join(requested)}\t{at_micros}\t{base64.b64encode(body).decode()}")
        answers.append(python_answer(kind, by, requested, at, body))
        kinds.append(kind)
        bodies.append(body)
        if kind == "vehicles" and answers[-1].startswith("{") and known(kind, body, answers[-1]) is None:
            text = message(rng, body, at)
            lines.append(f"message\t\t\t0\t{base64.b64encode(text.encode()).decode()}")
            answers.append(text)
            kinds.append("message")
            bodies.append(None)
        lines.append(f"poll_id\t\t{','.join(requested)}\t{at_micros}\t")
        answers.append(str(poll_id(requested, dispatched_at=at)))
        kinds.append("poll_id")
        bodies.append(None)
    run = subprocess.run([binary], input="\n".join(lines).encode() + b"\n", capture_output=True, check=True)
    found = run.stdout.decode().splitlines()
    assert len(found) == len(answers), (len(found), len(answers))
    compared, explained, unexplained = Counter(kinds), Counter(), 0
    for line, kind, body, python, blood in zip(lines, kinds, bodies, answers, found, strict=True):
        if python == blood:
            continue
        reason = known(kind, body, python) if kind in CALLS else None
        if reason is not None:
            explained[reason] += 1
            continue
        unexplained += 1
        if unexplained <= 5:
            at = next((i for i, (a, b) in enumerate(zip(python, blood, strict=False)) if a != b), 0)
            print("DIFFERS", line.split("\t")[:4], f"\n  python …{python[max(0, at - 80) : at + 120]}", end="")
            print(f"\n  blood  …{blood[max(0, at - 80) : at + 120]}")
    records = sum(python.count('"tmstmp"') for python, kind in zip(answers, kinds, strict=True) if kind != "message")
    print(f"compared {dict(compared)}, {records} vehicle and prediction records")
    print(f"equal {len(answers) - unexplained - sum(explained.values())}, explained {dict(explained)}")
    print(f"unexplained {unexplained}")
    return 1 if unexplained else 0


if __name__ == "__main__":
    sys.exit(main())
