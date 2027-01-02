"""Compare the Blood timetable's answers with Python's on made-up GTFS feeds.

From the repo root, with a scratch Postgres of your own in `DATABASE_URL`, never the live one:
`uv run --frozen python blood/parity/ingest/timetable.py build/timetable`, the argument being the binary of
`cs.ingest.timetable_tool.main`. It makes a database `ingest_timetable` beside the one named, from the migrations.
"""

import os
import random
import re
import subprocess
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg

from chicago_streets.ingest.gtfs.schedule import bus_routes, next_departure

QUESTIONS = 400
ROUTES = ["1", "4", "9", "22", "66", "X9", "N5", "Red"]
# Each feed covers 60 days from about here: both changes of the clocks, and a plain summer.
STARTS = [date(2026, 2, 20), date(2026, 3, 1), date(2026, 6, 1), date(2026, 10, 10), date(2026, 10, 25)]


def load(conn, rng):
    """Feeds that overlap, with services, exceptions, trips past 24:00, and trips with no time or a later first stop."""
    for n, start in enumerate(STARTS * 2):
        feed, end = f"{n:x}" * 64, start + timedelta(days=60)
        fetched = datetime(start.year, start.month, start.day) - timedelta(days=rng.randrange(-20, 10))
        conn.execute(
            "INSERT INTO gtfs_feed (feed_id, fetched_at, first_service_date, last_service_date)"
            " VALUES (%s, %s, %s, %s)",
            (feed, fetched, start, end),
        )
        for route in rng.sample(ROUTES, 6):
            conn.execute(
                "INSERT INTO gtfs_routes (feed_id, route_id, route_type) VALUES (%s, %s, %s)",
                (feed, route, 1 if route == "Red" else 3),
            )
        for service in "abcd":
            days = [int(rng.random() < 0.4) for _ in range(7)]
            first = start + timedelta(days=rng.randrange(20))
            conn.execute(
                "INSERT INTO gtfs_calendar VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (feed, service, *days, first, first + timedelta(days=rng.randrange(40))),
            )
            for offset in rng.sample(range(60), 8):
                conn.execute(
                    "INSERT INTO gtfs_calendar_dates VALUES (%s, %s, %s, %s)",
                    (feed, service, start + timedelta(days=offset), rng.choice([1, 2])),
                )
        for trip in range(60):
            conn.execute(
                "INSERT INTO gtfs_trips (feed_id, route_id, service_id, trip_id) VALUES (%s, %s, %s, %s)",
                (feed, rng.choice(ROUTES), rng.choice("abcd"), str(trip)),
            )
            leaves = None if rng.random() < 0.1 else rng.randrange(4 * 3600, 30 * 3600)
            for stop in range(rng.randrange(1, 3), 5):
                conn.execute(
                    "INSERT INTO gtfs_stop_times"
                    " (feed_id, trip_id, arrival_time, departure_time, stop_id, stop_sequence)"
                    " VALUES (%s, %s, %s, %s, 's', %s)",
                    (feed, str(trip), leaves, leaves and leaves + 60 * stop, stop),
                )


def questions(rng):
    for _ in range(QUESTIONS):
        at = datetime(2026, 2, 15, microsecond=rng.choice([0, 1, 999999])) + timedelta(
            seconds=rng.randrange(330 * 86400)
        )
        if rng.random() < 0.3:
            at = datetime(2026, *rng.choice([(3, 8), (11, 1)])) + timedelta(seconds=rng.randrange(36 * 3600))
        yield at, rng.sample(ROUTES, rng.randrange(1, 5))


def python_answer(conn, at, routes):
    day = at.replace(tzinfo=UTC).astimezone(ZoneInfo("America/Chicago")).date()
    found = [each.route_id for each in bus_routes(conn, service_date=day, observed_at=at)]
    departure = next_departure(conn, route_ids=routes, after=at)
    return f"{','.join(found)} {departure.isoformat() if departure else 'none'}"


def main():
    rng, admin = random.Random(20261120), os.environ["DATABASE_URL"]  # noqa: S311
    assert ":5433" not in admin, "that is the live database"
    url = re.sub(r"/[^/]*$", "/ingest_timetable", admin)
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute("DROP DATABASE IF EXISTS ingest_timetable WITH (FORCE)")
        conn.execute("CREATE DATABASE ingest_timetable")
    env = {"REDIS_URL": "redis://127.0.0.1:1/0", **os.environ, "DATABASE_URL": url}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True, capture_output=True)
    with psycopg.connect(url) as conn:
        load(conn, rng)
        conn.commit()
        asked = list(questions(rng))
        lines = "".join(f"{at.isoformat()} {','.join(routes)}\n" for at, routes in asked)
        out = subprocess.run([sys.argv[1]], input=lines, env=env, capture_output=True, check=True, text=True)
        expected = [python_answer(conn, at, routes) for at, routes in asked]
    answers = out.stdout.splitlines()
    assert len(answers) == len(asked)
    different = [(q, a, b) for q, a, b in zip(asked, expected, answers, strict=True) if a != b]
    for question, a, b in different[:5]:
        print(f"DIFFERS {question}\n  python {a}\n  blood  {b}")
    kinds = Counter(
        ("no routes" if a.startswith(" ") else "routes") + (", none" if a.endswith("none") else ", a departure")
        for a in expected
    )
    print(f"{len(asked)} questions, {len(different)} different; {dict(kinds)}")
    return 1 if different else 0


if __name__ == "__main__":
    sys.exit(main())
