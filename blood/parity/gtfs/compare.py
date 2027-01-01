"""Load one zip with Python and with Blood into two databases, ask both the same questions, and compare the answers.

    uv run --frozen python blood/parity/gtfs/compare.py check FEED.zip DRIVER
    uv run --frozen python blood/parity/gtfs/compare.py fields - DRIVER
    uv run --frozen python blood/parity/gtfs/compare.py time FEED.zip DRIVER [--runs N]

Run it from the repo's root with `CS_TEST_POSTGRES` set (`postgres.sh`). DRIVER is the program built from
`cs.parity.gtfs.main`. It makes and drops its own databases, and exits 1 on a difference.
"""

import argparse
import hashlib
import os
import random
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import psycopg

from chicago_streets.ingest.gtfs.load import TABLES, feed_id, load_feed, read_rows
from chicago_streets.ingest.gtfs.schedule import bus_routes, next_departure, pick_trips, trip_starts
from chicago_streets.ingest.utils import parse_date, parse_float, parse_int, parse_time
from chicago_streets.labels.run_trip import rebuild_day

SERVER = os.environ["CS_TEST_POSTGRES"]
EPOCH = datetime(1970, 1, 1)
PUBLISHED_AT, FETCHED_AT = datetime(2026, 10, 20, 15, 4, 5), datetime(2026, 10, 21, 9, 0, 0, 123457)
# The days around both clock changes and a holiday, a weekend, and the calendar's ends.
DAYS = [
    date(2026, 10, 14), date(2026, 10, 15), date(2026, 10, 31), date(2026, 11, 1), date(2026, 11, 2),
    date(2026, 11, 25), date(2026, 11, 26), date(2026, 12, 25), date(2027, 3, 13), date(2027, 3, 14),
    date(2027, 3, 15), date(2027, 3, 31), date(2027, 4, 1), date(2027, 4, 2),
]  # fmt: skip


def micros(at: datetime) -> int:
    return (at - EPOCH) // timedelta(microseconds=1)


def days(day: date) -> int:
    return (day - EPOCH.date()).days


@contextmanager
def scratch(name):
    """A migrated database, by its URL."""
    with psycopg.connect(f"{SERVER}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {name} TEMPLATE template_cs")
        try:
            yield f"{SERVER}/{name}"
        finally:
            admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def blood(driver, url, *args) -> str:
    done = subprocess.run([driver, *map(str, args)], env={"DATABASE_URL": url}, capture_output=True, text=True)
    if done.returncode:
        sys.exit(f"{args[0]}: {done.stderr}")
    return done.stdout


def python_load(url, path):
    with psycopg.connect(url, autocommit=True) as conn:
        return load_feed(conn, path, published_at=PUBLISHED_AT, fetched_at=FETCHED_AT).feed_id


def digest(conn, table) -> tuple[int, str]:
    """A table's row count, and the md5 over its rows as text in order, but `loaded_at`, when the load ran."""
    row = "(to_jsonb(t) - 'loaded_at')::text" if table == "gtfs_feed" else "t::text"
    md5, count = hashlib.md5(usedforsecurity=False), 0
    with conn.cursor(name="rows") as cursor:
        cursor.itersize = 50_000
        for (line,) in cursor.execute(f'SELECT {row} FROM {table} t ORDER BY {row} COLLATE "C"'):  # noqa: S608 - our own tables
            md5.update(line.encode() + b"\n")
            count += 1
    return count, md5.hexdigest()


def make_runs(conn, feed, day, rng):
    """Runs on `day`: real starts, starts a little early, after midnight, off any trip, on a wrong or six-digit pid."""
    starts = [*trip_starts(conn, feed_id=feed, service_date=day).items()]
    later = [*trip_starts(conn, feed_id=feed, service_date=day + timedelta(days=1)).items()]
    keys = [(rt, s, trips) for (rt, s), trips in starts] + [(rt, s + 86_400, trips) for (rt, s), trips in later]
    rng.shuffle(keys)
    runs = {("999", 30_000, 5432), ("1", 7, 1)}
    for rt, start, trips in keys[:3000]:
        shape = rng.choice(trips)[1]
        pid = int(shape[-5:]) if shape and rng.random() < 0.8 else rng.choice([99_999, 123_456, 3, 10])
        runs.add((rt, max(0, start - rng.choice([0, 0, 0, 30, 60, 119, 120, 121, -60])), pid))
    return sorted(runs)


def add_positions(url, runs_by_day):
    """One position for each run, so that `rebuild_day` finds it. The requests they came from aren't there."""
    with psycopg.connect(url, autocommit=True) as conn, conn.cursor() as cursor:
        conn.execute("SET session_replication_role = replica")
        with cursor.copy(
            "COPY positions (vid, tmstmp, lat, lon, hdg, pid, rt, des, pdist, dly, tatripid, tablockid, origtatripno,"
            " mode, stst, stsd, poll_id, request_number) FROM STDIN"
        ) as copy:
            for day, runs in runs_by_day.items():
                at = datetime.combine(day, datetime.min.time()) + timedelta(hours=18)
                for n, (rt, stst, pid) in enumerate(runs):
                    poll = "00000000-0000-0000-0000-000000000000"
                    copy.write_row(
                        (f"v{n}", at, 41.9, -87.6, 0, pid, rt, "", 0, False, "", "", "", 1, stst, day, poll, 0)
                    )


def python_answers(conn, feed, runs_by_day, nexts, observed_at) -> str:
    out = []
    for day, runs in runs_by_day.items():
        d = days(day)
        starts = trip_starts(conn, feed_id=feed, service_date=day)
        for (rt, start), trips in starts.items():
            out += [f"start\t{d}\t{rt}\t{start}\t{trip}\t{shape or '-'}" for trip, shape in trips]
        following = trip_starts(conn, feed_id=feed, service_date=day + timedelta(days=1))
        picked = pick_trips(runs, starts=starts, next_starts=following)
        out += [f"pick\t{d}\t{rt}\t{stst}\t{pid}\t{trip or '-'}" for (rt, stst, pid), trip in picked.items()]
        out += [
            f"route\t{d}\t{r.route_id}\t{r.trips}" for r in bus_routes(conn, service_date=day, observed_at=observed_at)
        ]
        built = rebuild_day(conn, day)
        out.append(f"day\t{d}\t{built.runs}\t{built.rows}")
    for after, routes in nexts:
        found = next_departure(conn, route_ids=routes, after=after)
        out.append(f"next\t{micros(after)}\t{routes[0]}\t{-1 if found is None else micros(found)}")
    return "\n".join(out) + "\n"


def questions(feed, runs_by_day, nexts, observed_at) -> str:
    lines = []
    for day, runs in runs_by_day.items():
        lines.append(f"starts\t{feed}\t{days(day)}")
        lines.append("\t".join(["picks", feed, str(days(day)), *(str(v) for run in runs for v in run)]))
        lines.append(f"routes\t{days(day)}\t{micros(observed_at)}")
        lines.append(f"day\t{days(day)}")
    lines += ["\t".join(["next", str(micros(after)), *routes]) for after, routes in nexts]
    return "\n".join(lines)


def check(path, driver) -> bool:
    rng = random.Random(1)  # noqa: S311 - repeatable, not a secret
    same = True

    def report(what, python, ours, detail=""):
        nonlocal same
        same &= python == ours
        print(f"{'same' if python == ours else 'DIFFERENT'}\t{what}\t{detail}")

    with scratch("parity_python") as python_url, scratch("parity_blood") as blood_url:
        feed = python_load(python_url, path)
        loaded = blood(driver, blood_url, "load", path, micros(PUBLISHED_AT), micros(FETCHED_AT))
        report("feed ID", f"feed={feed} loaded=True", " ".join(loaded.split()[:2]).replace("true", "True"), feed)
        with psycopg.connect(python_url, autocommit=True) as conn:
            runs_by_day = {day: make_runs(conn, feed, day, rng) for day in DAYS}
            nexts = []
            for day in DAYS:
                for _ in range(4):
                    after = datetime.combine(day, datetime.min.time()) + timedelta(
                        microseconds=rng.randrange(86_400 * 10**6)
                    )
                    nexts.append((after, [str(rng.randint(1, 130)) for _ in range(rng.randint(1, 3))]))
            observed_at = FETCHED_AT + timedelta(days=1)
            add_positions(python_url, runs_by_day)
            add_positions(blood_url, runs_by_day)
            python = python_answers(conn, feed, runs_by_day, nexts, observed_at)
        with tempfile.NamedTemporaryFile("w", suffix=".tsv") as file:
            file.write(questions(feed, runs_by_day, nexts, observed_at))
            file.flush()
            ours = blood(driver, blood_url, "answer", file.name)
        for kind in ("start", "pick", "route", "day", "next"):
            # A feed's trips come in no order; every other answer's order is part of it.
            a, b = ([x for x in text.splitlines() if x.startswith(kind + "\t")] for text in (python, ours))
            answered = sum(not x.endswith(("\t-", "\t-1")) for x in a)
            report(
                kind,
                sorted(a) if kind == "start" else a,
                sorted(b) if kind == "start" else b,
                f"{len(a)} ({answered} not null)",
            )
        with psycopg.connect(python_url) as a, psycopg.connect(blood_url) as b:
            for table in ["gtfs_feed", *("gtfs_" + name[:-4] for name in TABLES), "run_trip"]:
                ours = digest(b, table)
                report(table, digest(a, table), ours, f"{ours[0]} rows, md5 {ours[1]}")
    return same


def python_field(kind, text) -> str:
    try:
        value = {"int": parse_int, "float": parse_float, "date": parse_date, "time": parse_time}[kind](text)
    except ValueError:
        return "refused"
    if isinstance(value, date):
        return str(days(value))
    return str(struct.unpack("<Q", struct.pack("<d", value))[0]) if isinstance(value, float) else str(value)


def fields(driver, count) -> bool:
    """Read made-up fields with both parsers, and print each kind of difference: how many, and a few of them."""
    rng = random.Random(2)  # noqa: S311 - repeatable, not a secret
    asked = []
    for _ in range(count):
        kind = rng.choice(["int", "float", "date", "time"])
        text = {
            "int": lambda: str(rng.randint(-(10 ** rng.randint(1, 12)), 10 ** rng.randint(1, 12))),
            "float": lambda: rng.choice(
                [repr(rng.uniform(-200, 200)), f"{rng.uniform(-90, 90):.8f}", repr(rng.random() * 1e-9)]
            ),
            "date": lambda: f"{rng.randint(1900, 2100)}{rng.randint(0, 13):02d}{rng.randint(0, 32):02d}",
            "time": lambda: f"{rng.randint(0, 30)}:{rng.randint(0, 60):02d}:{rng.randint(0, 60):02d}",
        }[kind]()
        for _ in range(rng.choice([0, 0, 1, 2])):  # Most of the faults are one or two characters off.
            at = rng.randrange(len(text) + 1)
            text = text[:at] + rng.choice([*"0123456789+-.:eE_ xnaif", ""]) + text[at + rng.randint(0, 1) :]
        if text:
            asked.append((kind, text))
    with tempfile.NamedTemporaryFile("w", suffix=".tsv") as file, scratch("parity_fields") as url:
        file.write("\n".join(f"field\t{kind}\t{text}" for kind, text in asked))
        file.flush()
        answers = [line.split("\t")[3] for line in blood(driver, url, "answer", file.name).splitlines()]
    different = {}
    for (kind, text), ours in zip(asked, answers, strict=True):
        python = python_field(kind, text)
        if python != ours:
            how = (
                "only Python reads"
                if ours == "refused"
                else "only Blood reads"
                if python == "refused"
                else "both read, unlike"
            )
            different.setdefault((kind, how), []).append((text, python, ours))
    print(f"{len(asked)} fields, {sum(a != 'refused' for a in answers)} read by Blood")
    for (kind, how), cases in sorted(different.items()):
        print(f"{kind}\t{how}\t{len(cases)}\t{cases[:6]}")
    return not any(how == "both read, unlike" for _, how in different)


def python_scan(path) -> str:
    """Where Python's own time goes: the feed's ID (unzip and hash), then every row (unzip, split and convert)."""
    with zipfile.ZipFile(path) as archive:
        started = time.monotonic()
        feed_id(archive)
        hashed = time.monotonic()
        rows = sum(sum(1 for _ in read_rows(archive, name)) for name in TABLES if name in archive.namelist())
        return f"rows={rows} id_ms={(hashed - started) * 1e3:.0f} rows_ms={(time.monotonic() - hashed) * 1e3:.0f}"


def measured(command, url) -> tuple[float, float, int, str]:
    """A command's wall seconds, its own CPU seconds (not Postgres's), its peak memory in MB, and what it printed."""
    started = time.monotonic()
    with subprocess.Popen(
        command, env={**os.environ, "DATABASE_URL": url}, stdout=subprocess.PIPE, text=True
    ) as process:
        assert process.stdout is not None
        out = process.stdout.read().strip()
        _, status, used = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    if process.returncode:
        sys.exit(f"{command}: exit {process.returncode}")
    return time.monotonic() - started, used.ru_utime + used.ru_stime, used.ru_maxrss // 1024, out


def timed(path, driver, runs) -> None:
    load = [str(path), str(micros(PUBLISHED_AT)), str(micros(FETCHED_AT))]
    commands = {
        "python load": [sys.executable, __file__, "python-load", str(path), "-"],
        "blood load": [driver, "load", *load],
        "python scan": [sys.executable, __file__, "python-scan", str(path), "-"],
        "blood scan": [driver, "scan", str(path)],
    }
    seen = {name: [] for name in commands}
    for n in range(runs):
        for name in [*commands] if n % 2 == 0 else [*reversed(commands)]:
            with scratch("parity_time") as url:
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
    parser.add_argument("command", choices=["check", "fields", "time", "python-load", "python-scan"])
    parser.add_argument("feed", type=Path)
    parser.add_argument("driver")
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    match args.command:
        case "check":
            sys.exit(0 if check(args.feed, args.driver) else 1)
        case "fields":
            sys.exit(0 if fields(args.driver, 200_000) else 1)
        case "time":
            timed(args.feed, args.driver, args.runs)
        case "python-load":
            print(f"feed={python_load(os.environ['DATABASE_URL'], args.feed)}")
        case "python-scan":
            print(python_scan(args.feed))


if __name__ == "__main__":
    main()
