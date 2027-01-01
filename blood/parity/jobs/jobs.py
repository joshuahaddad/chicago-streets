"""Run the daily jobs and the dataset loads with Python and with Blood on two copies of one database, and compare.

    uv run --frozen python blood/parity/jobs/jobs.py fill DATA [--every N]
    uv run --frozen python blood/parity/jobs/jobs.py check JOBS DATASETS
    uv run --frozen python blood/parity/jobs/jobs.py time JOBS [--runs N] [--only blood|python]
    uv run --frozen python blood/parity/jobs/jobs.py drop

Run it from the repo's root with `CS_TEST_POSTGRES` set (`blood/parity/gtfs/postgres.sh`). DATA is the explorer's data
directory: `fill` puts one of its days in the database `jobs_source` (or `$JOBS_SOURCE`), one run in N,
and the others copy it. The requests, bodies and schedule aren't recorded there, so they are made up. JOBS and DATASETS
are the programs built from `cs.jobs.main` and `cs.parity.jobs.main`. `check` exits 1 on a difference.
"""

import argparse
import hashlib
import json
import os
import random
import statistics
import struct
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import psycopg
from psycopg.types.json import Jsonb

from chicago_streets import datasets
from chicago_streets.datasets import cta_predictions, labels
from chicago_streets.datasets.pings import pings
from chicago_streets.features.batch.route_speed import route_speed_day
from chicago_streets.features.batch.table import add_day, day_rows, span
from chicago_streets.labels import departure_seen, labeller, run_trip
from chicago_streets.pipeline import block

SERVER = os.environ["CS_TEST_POSTGRES"]
SOURCE = os.environ.get("JOBS_SOURCE", "jobs_source")
DAY = date(2026, 12, 15)
US = pl.Datetime("us")
NO_POLL = "00000000-0000-0000-0000-000000000000"
ROUTE_SPEED = "SELECT stsd, rt, route_fps, known_at FROM route_speed"
LAST_SWEEP = datetime(2026, 12, 17)
# A pattern version that ends and the next one that starts, mid-day: pings between have no version, so what was
# known of their departures is withdrawn.
GAP = datetime(2026, 12, 15, 17, 0, 0, 250_001), datetime(2026, 12, 15, 18, 0, 0, 750_003)
FEED = "ab" * 32
FETCHED_AT = datetime(2026, 12, 15, 10, 0, 1, 123_457)


@contextmanager
def scratch(name, template):
    """A copy of a database, by its URL."""
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {name} TEMPLATE {template} STRATEGY file_copy")
        try:
            yield f"{SERVER}/{name}"
        finally:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def drop():
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {SOURCE} WITH (FORCE)")


def copy_in(conn, table, columns, rows):
    with conn.cursor() as cursor, cursor.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as copy:
        for row in rows:
            copy.write_row(row)


# The made-up database.


def add_patterns(conn, data, rng) -> dict:
    """The recorded versions and points, some versions split in two around `GAP`. Gives each pid's (from, points)."""
    points = pl.read_parquet(data / "pattern_points.parquet").with_columns(pl.col("version").cast(US))
    by_key = {}
    for pid, version, seq, typ, stpid, stpnm, lat, lon, pdist in points.sort("pid", "version", "seq").iter_rows():
        by_key.setdefault((pid, version), []).append((seq, typ, stpid, stpnm, lat, lon, pdist if typ == "S" else None))
    versions = []
    recorded = pl.read_parquet(data / "pattern_versions.parquet").with_columns(pl.col("version", "last_seen").cast(US))
    for pid, first, last, rtdir, dtrid, ln in recorded.sort("pid", "version").iter_rows():
        if first < GAP[0] and last > GAP[1] and rng.random() < 0.05:
            versions += [(pid, first, GAP[0], rtdir, dtrid, ln), (pid, GAP[1], last, rtdir, dtrid, ln)]
            by_key[pid, GAP[1]] = by_key[pid, first]
        else:
            versions.append((pid, first, last, rtdir, dtrid, ln))
    columns = ("pid", "first_seen", "last_seen", "content_hash", "rtdir", "dtrid", "ln")
    rows = [(*v[:3], hashlib.sha256(f"{v[0]} {v[1]}".encode()).hexdigest(), *v[3:]) for v in versions]
    copy_in(conn, "pattern_version", columns, rows)
    columns = ("pid", "first_seen", "seq", "typ", "stpid", "stpnm", "lat", "lon", "pdist")
    copy_in(conn, "pattern_point", columns, ((*key, *point) for key, own in by_key.items() for point in own))
    patterns = {}
    for pid, first, _, rtdir, _, ln in versions:
        patterns.setdefault(pid, []).append((first, rtdir, ln, by_key[pid, first]))
    return patterns


def add_positions(conn, data, every) -> None:
    """One run in `every`. Commit times get microseconds, which the recording lost. A few pings the jobs must leave out:
    with no run, of other service days, and past the day's window."""
    recorded = (
        pl.read_parquet(data / f"day={DAY}" / "pings.parquet")
        .filter(pl.struct("vid", "stst").rank("dense") % every == 0)
        .with_columns(pl.col("tmstmp", "inserted_at").cast(US))
        .with_columns(pl.col("inserted_at") + pl.duration(microseconds=pl.int_range(pl.len()).hash(3) % 1000))
        .with_columns(stsd=pl.lit(DAY))
    )
    some = recorded.filter(pl.int_range(pl.len()).hash(5) % 200 == 0)
    odd = [
        some.with_columns(vid="a" + pl.col("vid"), stst=pl.lit(None, pl.Int32), stsd=pl.lit(None, pl.Date)),
        some.with_columns(vid="b" + pl.col("vid"), stsd=pl.lit(DAY - timedelta(days=1))),
        some.with_columns(vid="c" + pl.col("vid"), stsd=pl.lit(DAY + timedelta(days=1))),
        some.with_columns(vid="d" + pl.col("vid"), tmstmp=pl.col("tmstmp") + pl.duration(hours=30)),
    ]
    rows = pl.concat([recorded, *odd]).select(
        "vid", "tmstmp", "lat", "lon", "hdg", "pid", "rt", "des", "pdist", "dly", "tablockid", "stst", "stsd",
        "inserted_at", tatripid=pl.lit(""), origtatripno=pl.lit(""), mode=pl.lit(1), poll_id=pl.lit(NO_POLL),
        request_number=pl.lit(0),
    )  # fmt: skip
    copy_in(conn, "positions", rows.columns, rows.iter_rows())


def pattern_text(pid, rtdir, ln, points) -> str:
    """One pattern as CTA writes it, indented by tabs."""
    record = {
        "pid": pid,
        "ln": ln,
        "rtdir": rtdir,
        "pt": [
            {"seq": seq, "lat": lat, "lon": lon, "typ": typ}
            | ({"stpid": stpid, "stpnm": stpnm, "pdist": pdist} if typ == "S" else {"pdist": 0.0})
            for seq, typ, stpid, stpnm, lat, lon, pdist in points
        ],
    }
    return "\t\t\t" + json.dumps(record, indent="\t").replace("\n", "\n\t\t\t")


class Requests:
    """Rows of `request_log` and `raw_body`."""

    def __init__(self, conn, rng):
        self.conn, self.rng, self.bodies = conn, rng, 0

    def add(self, call, params, started, body, error=None):
        key = (uuid.UUID(int=self.rng.getrandbits(128)), self.rng.randint(1, 9))
        ended = started + timedelta(seconds=1)
        self.conn.execute(
            "INSERT INTO request_log (poll_id, request_number, call, params, http_status, error, request_start_time,"
            " request_end_time) VALUES (%s, %s, %s, %s, 200, %s, %s, %s)",
            (*key, call, Jsonb(params), error, started, ended),
        )
        if body is not None:
            self.conn.execute("INSERT INTO raw_body VALUES (%s, %s, %s)", (*key, body))
            self.bodies += len(body)


def fetched(rng, texts, patterns, asked, at, early) -> str:
    """The body of a request for the pids `asked`: some are missing, and some have a malformed point."""
    entries, errors = [], []
    for pid in asked:
        known = [v for v in patterns[pid] if v[0] <= at] or patterns[pid][:1]
        first, rtdir, ln, points = known[-1]
        fate = rng.random()
        if fate < 0.05 or (early and pid % 7 == 0):  # Some pids have no fetch until the day has begun.
            errors.append({"pid": str(pid), "msg": "No data found for parameter"})
            continue
        key = (pid, first, fate < 0.1)
        if key not in texts:
            last = (None, *points[-1][1:]) if key[2] else points[-1]
            texts[key] = pattern_text(pid, rtdir, ln, [*points[:-1], last])
        entries.append(texts[key])
    body = '{\n\t"bustime-response": {\n\t\t"ptr": [\n' + ",\n".join(entries) + "\n\t\t]"
    return body + (',\n\t\t"error": ' + json.dumps(errors) if errors else "") + "\n\t}\n}"


def add_fetches(requests, patterns, rng) -> int:
    """The watcher's hourly sweeps of every pid, ten a request. Some bodies aren't a response, or aren't there, though
    the request has no error."""
    texts = {}
    pids = sorted(patterns)
    sweeps = [datetime(2026, 12, 14, 3, 0, 0, 5)]
    while sweeps[-1] < LAST_SWEEP:
        last = max(sweeps[-1], labeller.WATCHER_FIRST_SWEEP - timedelta(hours=1))
        sweeps.append(last + timedelta(seconds=3600, microseconds=rng.randrange(10**7)))
    made = 0
    for n, sweep in enumerate(sweeps):
        for i in range(0, len(pids), 10):
            at, asked = sweep + timedelta(milliseconds=150 * i), pids[i : i + 10]
            body = fetched(rng, texts, patterns, asked, at, n < 8)
            fate, error = rng.random(), None
            if fate < 0.01:
                body = rng.choice(['{"bustime-response": ', "<html>502 Bad Gateway</html>", '{"bustime-response": []}'])
            elif fate < 0.02:
                body = '{"bustime-response": {"ptr": [], "error": [{"code": 1}]}}'
            elif fate < 0.03:
                body = None
            elif fate < 0.05:
                error = "Transient"
            params = {"pid": ",".join(map(str, asked)), "format": "json"}
            requests.add("getpatterns", params, at, None if body is None else body.encode(), error)
            made += 1
    return made


def prediction(rng, made_at, run) -> dict:
    vid, stst, rt = run
    at = made_at + timedelta(milliseconds=rng.randint(-60_000, 1_800_000))
    record = {
        "tmstmp": str(int(made_at.replace(tzinfo=UTC).timestamp() * 1000)), "typ": "A", "stpnm": "Example & Firśt",
        "stpid": str(rng.randint(1, 18_000)), "vid": vid, "dstp": rng.randint(0, 20_000), "rt": rt, "rtdd": rt,
        "rtdir": "Southbound", "des": "Example \"Terminal\"",
        "prdtm": str(int(at.replace(tzinfo=UTC).timestamp() * 1000)),
        "tablockid": "22 -901", "tatripid": "100001", "origtatripno": "200001", "dly": False, "dyn": 0,
        "prdctdn": "DUE", "zone": "", "psgld": "", "stst": stst, "stsd": DAY.isoformat(), "flagstop": 0,
    }  # fmt: skip
    if rng.random() < 0.02:  # A field missing, null, or of another type or day.
        field, value = rng.choice(
            [("vid", None), ("stpid", None), ("stst", "forty"), ("stst", None), ("stsd", "12/15/2026"),
             ("stsd", "2026-12-14"), ("prdtm", "99999999999999999999"), ("prdtm", "soon"), ("prdtm", None),
             ("stst", str(stst)), ("stpid", 17)]
        )  # fmt: skip
        record[field] = value
        if value is None and rng.random() < 0.5:
            del record[field]
    return record


def add_predictions(requests, conn, rng) -> None:
    """Requests for ten buses at a time through the day's window and an hour around it."""
    runs = conn.execute(
        "SELECT DISTINCT vid, stst, rt FROM positions WHERE stsd = %s ORDER BY 1, 2, 3", (DAY,)
    ).fetchall()
    runs = [run for run in runs if run[1] is not None]
    at, end = datetime(2026, 12, 15, 5), datetime(2026, 12, 16, 13)
    while at < end:
        at += timedelta(microseconds=rng.randrange(1, 10**8))
        body = {"prd": [prediction(rng, at, rng.choice(runs)) for _ in range(rng.randint(0, 100))]}
        if rng.random() < 0.3:
            body["error"] = [{"vid": "1", "msg": "No data found for parameter"}]
        raw, error = json.dumps({"bustime-response": body}, indent="\t").encode(), None
        fate = rng.random()
        if fate < 0.02:
            raw, error = b"<html>502 Bad Gateway</html>", "Transient"
        elif fate < 0.04:
            error = "RequestRejected"
        elif fate < 0.05:
            raw, error = None, "Transient"
        requests.add("getpredictions", {"vid": "9001", "unixTime": "true"}, at, raw, error)


def add_schedule(conn, rng) -> None:
    """A feed with a trip for most runs: on time or a little late, under the run's pid, and some tied or a day later."""
    conn.execute("INSERT INTO gtfs_feed VALUES (%s, NULL, %s, '2026-12-01', '2026-12-31', now())", (FEED, FETCHED_AT))
    conn.execute(
        "INSERT INTO gtfs_calendar VALUES (%s, 'all', 1, 1, 1, 1, 1, 1, 1, '2026-12-01', '2026-12-31')", (FEED,)
    )
    runs = conn.execute(
        "SELECT rt, stst, min(pid) FROM positions WHERE stsd = %s AND stst IS NOT NULL GROUP BY 1, 2 ORDER BY 1, 2",
        (DAY,),
    ).fetchall()
    routes = sorted({rt for rt, _, _ in runs})
    copy_in(conn, "gtfs_routes", ("feed_id", "route_id", "route_type"), ((FEED, rt, 3) for rt in routes))
    trips, times = [], []
    for rt, stst, pid in runs:
        for _ in range(rng.choice([0, 1, 1, 1, 1, 2])):
            trip = f"{len(trips):09}"
            start = (stst + rng.choice([0, 0, 0, 30, 90])) % (86_400 if rng.random() < 0.5 else 200_000)
            trips.append((FEED, rt, "all", trip, f"682{rng.choice([pid, pid, 99_999]):05}"))
            times += [(FEED, trip, start + 60 * n, start + 60 * n, str(n), n + 1) for n in range(2)]
    copy_in(conn, "gtfs_trips", ("feed_id", "route_id", "service_id", "trip_id", "shape_id"), trips)
    columns = ("feed_id", "trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence")
    copy_in(conn, "gtfs_stop_times", columns, times)


def fill(data, every) -> None:
    rng = random.Random(1)  # noqa: S311 - repeatable, not a secret
    drop()
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {SOURCE} TEMPLATE template_cs")
    with psycopg.connect(f"{SERVER}/{SOURCE}") as conn:
        conn.execute("SET session_replication_role = replica")  # The positions' requests aren't there.
        patterns = add_patterns(conn, data, rng)
        add_positions(conn, data, every)
        requests = Requests(conn, rng)
        fetches = add_fetches(requests, patterns, rng)
        size = requests.bodies
        add_predictions(requests, conn, rng)
        add_schedule(conn, rng)
        conn.commit()
        conn.autocommit = True
        conn.execute("VACUUM ANALYZE")
        runs, pings_ = conn.execute(
            "SELECT count(DISTINCT (vid, stst)), count(*) FROM positions WHERE stsd = %s", (DAY,)
        ).fetchone()
    print(f"{runs} runs, {pings_} pings, {fetches} getpatterns requests with {size / 1e6:.0f} MB of bodies")


# The comparison.


def python_job(name, url) -> str:
    """What Dagster's asset does for a day, less Dagster."""
    with psycopg.connect(url, autocommit=True) as conn:
        if name == "route_speed":
            sources = block(*datasets.sources(), database_url=url)
            return f"rows={add_day(conn, name, DAY, day_rows(route_speed_day, sources, DAY))}"
        module = {"departure_seen": departure_seen, "run_trip": run_trip}[name]
        result = module.rebuild_day(conn, DAY)
        return f"runs={result.runs} rows={result.rows}"


def blood(driver, url, *args) -> str:
    done = subprocess.run([driver, *map(str, args)], env={"DATABASE_URL": url}, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"{args}: exit {done.returncode}: {done.stderr}")
    return done.stdout + done.stderr


def digest(url, table) -> tuple[int, str]:
    """A table's row count, and the md5 over its rows as text in order, but `route_speed`'s `known_at`, when it was
    written."""
    row = "(to_jsonb(t) - 'known_at')::text" if table == "route_speed" else "t::text"
    md5, count = hashlib.md5(usedforsecurity=False), 0
    with psycopg.connect(url) as conn, conn.cursor(name="rows") as cursor:
        cursor.itersize = 50_000
        for (line,) in cursor.execute(f'SELECT {row} FROM {table} t ORDER BY {row} COLLATE "C"'):  # noqa: S608 - our own tables
            md5.update(line.encode() + b"\n")
            count += 1
    return count, md5.hexdigest()


def text_digest(lines) -> tuple[int, str]:
    lines = sorted(lines)
    return len(lines), hashlib.md5("\n".join(lines).encode(), usedforsecurity=False).hexdigest()


def python_load(name, url) -> list[str]:
    """A dataset's rows, a line each: times and dates as integers, floats as their bits."""
    start, end = span(DAY)
    frame = {
        "pings": lambda: pings(url, start, end).collect(),
        "labels": lambda: labels.load(url, DAY),
        "cta_predictions": lambda: cta_predictions.load(url, DAY),
        # The feature leaves out a build this late, so this reads the rows under it.
        "route_speed": lambda: pl.read_database_uri(ROUTE_SPEED, url, engine="adbc"),
    }[name]()
    frame = frame.with_columns(
        pl.col(pl.Datetime, pl.Date).to_physical(),
        pl.col(pl.Float64).map_elements(lambda x: struct.unpack("<Q", struct.pack("<d", x))[0], return_dtype=pl.UInt64),
    )
    return frame.select(pl.concat_str(pl.all().cast(pl.String).fill_null("-"), separator=" ")).to_series().to_list()


def check(jobs, datasets_) -> bool:
    same = True

    def report(what, python, ours):
        nonlocal same
        same &= python == ours
        print(f"{'same' if python == ours else 'DIFFERENT'}\t{what}\t{ours[0]} rows, md5 {ours[1]}\tPython {python[0]}")

    with scratch(f"{SOURCE}_python", SOURCE) as python_url, scratch(f"{SOURCE}_blood", SOURCE) as blood_url:
        for name in ("departure_seen", "run_trip", "route_speed"):
            # Twice: a rebuild replaces the day, and a feature's build is added beside the first.
            for _ in range(2):
                python = python_job(name, python_url)
                ours = blood(jobs, blood_url, name, DAY).strip()
                print(
                    f"{'same' if ours.endswith(python) else 'DIFFERENT'}\t{name} says\t{ours}\tPython {python}",
                    flush=True,
                )
                same &= ours.endswith(python)
            report(name, digest(python_url, name), digest(blood_url, name))
        # Both read one database, so `known_at` is compared too.
        for name in ("pings", "labels", "cta_predictions", "route_speed"):
            report(f"load {name}", text_digest(python_load(name, python_url)),
                   text_digest(blood(datasets_, python_url, "load", name, DAY).splitlines()))  # fmt: skip
    return same


def measured(command, url) -> tuple[float, float, int, str]:
    """A command's wall seconds, its own CPU seconds (not Postgres's), its peak memory in MB, and what it printed."""
    started = time.monotonic()
    env = {**os.environ, "DATABASE_URL": url}
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
        assert process.stdout is not None
        out = process.stdout.read().strip()
        _, status, used = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    if process.returncode:
        sys.exit(f"{command}: exit {process.returncode}: {out}")
    return time.monotonic() - started, used.ru_utime + used.ru_stime, used.ru_maxrss // 1024, out


def python_split() -> str:
    """`departure_seen.rebuild_day`, with the time spent in its parts."""
    spent = dict.fromkeys(("bodies", "replay"), 0.0)

    def timing(name, function):
        def timed(*args):
            started = time.perf_counter()
            try:
                return function(*args)
            finally:
                spent[name] += time.perf_counter() - started

        return timed

    departure_seen.replay = timing("replay", departure_seen.replay)
    labeller.PatternFetches.read_bodies = timing("bodies", labeller.PatternFetches.read_bodies)
    started = time.perf_counter()
    out = python_job("departure_seen", os.environ["DATABASE_URL"])
    rest = time.perf_counter() - started - sum(spent.values())
    return f"{out} bodies {spent['bodies']:.1f} s, replay {spent['replay']:.1f} s, the rest {rest:.1f} s"


def timed(driver, runs, only) -> None:
    commands = {
        "python": [sys.executable, __file__, "python-split"],
        "blood": [driver, "departure_seen", str(DAY)],
    }
    commands = {name: command for name, command in commands.items() if only in (None, name)}
    seen = {name: [] for name in commands}
    with scratch(f"{SOURCE}_time", SOURCE) as url:
        for n in range(runs):
            for name in [*commands] if n % 2 == 0 else [*reversed(commands)]:
                seen[name].append(measured(commands[name], url))
                wall, cpu, peak, out = seen[name][-1]
                print(
                    f"{n}\t{name}\t{wall:.2f} s\tcpu {cpu:.2f} s\t{peak} MB\tload {os.getloadavg()[0]:.1f}\t{out}",
                    flush=True,
                )
    for name, all_runs in seen.items():
        for what, values in (("wall", [r[0] for r in all_runs]), ("cpu", [r[1] for r in all_runs])):
            print(f"{name}\t{what}\tmedian {statistics.median(values):.2f} s\t{min(values):.2f} to {max(values):.2f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["fill", "check", "time", "drop", "python-split"])
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("datasets", nargs="?", type=Path)
    parser.add_argument("--every", type=int, default=19)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--only", choices=["blood", "python"])
    args = parser.parse_args()
    match args.command:
        case "fill":
            fill(args.path, args.every)
        case "check":
            sys.exit(0 if check(args.path, args.datasets) else 1)
        case "time":
            timed(args.path, args.runs, args.only)
        case "drop":
            drop()
        case "python-split":
            print(python_split())


if __name__ == "__main__":
    main()
