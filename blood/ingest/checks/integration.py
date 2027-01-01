"""Run the Python and the Blood services against the same made-up Bus Tracker, and compare the rows they leave.

From the repo root, with a scratch Postgres and Redis of your own in `DATABASE_URL` and `REDIS_URL`, never
the live ones: `uv run --frozen python blood/ingest/checks/integration.py build/rehearsal [--cut]`, the
argument being the binary of
`cs.ingest.rehearsal.main`. It makes the databases it needs beside the one named, from the migrations.

Four pipelines run at once, each a poller and a writer in Python or Blood, so each language's writer also reads the
other's poller. With `--cut` every connection to Redis and Postgres is cut every 7 s, and Redis is paused for 12 s,
while they run. Then each language's watcher and predictions poller runs on the positions its pipeline left.
"""

import json
import os
import random
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit
from zoneinfo import ZoneInfo

import psycopg
from redis import Redis

KEY = "A-made+up/key&with=odd characters"
ROUTES = [f"{n}" for n in range(1, 26)]
ANSWERS = 4  # How many requests for the same routes get vehicles. Later ones find none, and the group sleeps.
PIPELINES = {"pp": ("python", "python"), "bb": ("blood", "blood"), "pb": ("python", "blood"), "bp": ("blood", "python")}
CHICAGO = ZoneInfo("America/Chicago")
MODULES = {"poller": "poller", "writer": "stream", "watcher": "watcher", "predictions": "cta_predictions"}
RUN_PYTHON = """
import os, sys
from importlib import import_module
from chicago_streets.ingest.bus_tracker import client
client.BASE_URL = os.environ["CTA_BUS_TRACKER_URL"]
sys.exit(import_module(f"chicago_streets.ingest.bus_tracker.{sys.argv[1]}").main())
"""


def vehicles_body(routes, n):
    """The `n`th answer for `routes`, the same whoever asks: a status and a body."""
    rng = random.Random(f"{routes} {n}")  # noqa: S311
    asked = routes.split(",")
    nothing = [{"rt": route, "msg": "No data found for parameter"} for route in asked]
    if n > ANSWERS:
        return 200, {"error": nothing}
    fate = rng.random()
    if fate < 0.12:
        return 503, None
    if fate < 0.2:
        return 200, None
    vehicles, errors = [], []
    for route in asked:
        kind = rng.random()
        if kind < 0.1:
            errors.append({"rt": route, "msg": "No data found for parameter"})
            continue
        if kind < 0.15:
            errors.append({"rt": route, "msg": "Internal server error - Unable to complete request at this time"})
            continue
        for bus in range(rng.randrange(1, 6)):
            at = datetime(2026, 11, 20, 8, 16) + timedelta(seconds=30 * rng.randrange(n + 1) + bus)
            vehicle = {
                "vid": f"{1000 + 10 * int(route) + bus}", "tmstmp": at.strftime("%Y%m%d %H:%M:%S"),
                "lat": f"{rng.uniform(41.6, 42.1):.15f}", "lon": rng.uniform(-87.9, -87.5),
                "hdg": str(rng.randrange(360)),
                "pid": 950 + int(route), "rt": route, "des": rng.choice(["Loop", "Harrison & Dévon", 'Quote "x"']),
                "pdist": rng.randrange(90000), "dly": rng.random() < 0.1, "tatripid": str(rng.randrange(10**8)),
                "tablockid": f"{route} -701", "origtatripno": str(rng.randrange(10**9)),
                "zone": rng.choice(["", "Zone 1"]),
                "mode": 1, "psgld": rng.choice(["N/A", "EMPTY", "FULL", ""]),
            }  # fmt: skip
            if rng.random() < 0.5:
                vehicle |= {
                    "stst": rng.randrange(100000),
                    "stsd": "2026-11-20",
                    "stopid": "1106",
                    "stopstatus": 1,
                    "blk": 77,
                }
            if rng.random() < 0.03:
                del vehicle["pid"]
            vehicles.append(vehicle)
    return 200, {"vehicle": vehicles} | ({"error": errors} if errors else {})


def patterns_body(pids, sweep):
    """The patterns of `pids`; one in three has changed by the second sweep."""
    found, errors = [], []
    for pid in pids.split(","):
        rng = random.Random(f"{pid} {sweep if int(pid) % 3 == 0 else 1}")  # noqa: S311
        if int(pid) % 11 == 0:
            errors.append({"pid": pid, "msg": "No data found for parameter"})
            continue
        points = []
        for seq in range(1, rng.randrange(5, 40)):
            point = {"seq": seq, "lat": rng.uniform(41.6, 42.1), "lon": rng.uniform(-87.9, -87.5)}
            stop = {"typ": "S", "stpid": str(1000 + seq), "stpnm": "Clark & Lake", "pdist": seq * 330.5}
            points.append(point | (stop if rng.random() < 0.5 else {"typ": "W"}))
        pattern = {"pid": int(pid), "ln": 9000.0, "rtdir": "Northbound", "pt": points}
        found.append(pattern | ({"dtrid": "d-1", "dtrpt": points[:2]} if int(pid) % 5 == 0 else {}))
    return 200, {"ptr": found} | ({"error": errors} if errors else {})


class Bus(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    asked = Counter()
    sweep = 1
    wrong = []
    lock = threading.Lock()

    def do_GET(self):
        url = urlsplit(self.path)
        _, pipeline, call = url.path.split("/")
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        if query.pop("key", None) != KEY:
            self.wrong.append(self.path)
        if call == "getvehicles":
            with self.lock:
                self.asked[pipeline, query["rt"]] += 1
                n = self.asked[pipeline, query["rt"]]
            status, response = vehicles_body(query["rt"], n)
        elif call == "getpatterns":
            status, response = patterns_body(query["pid"], self.sweep)
        else:
            vids = query["vid"].split(",")
            status, response = 200, {"error": [{"vid": vid, "msg": "No arrival times"} for vid in vids]}
        body = b"<html>oops</html>" if response is None else json.dumps({"bustime-response": response}).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class Services:
    """Processes of either language, on one pipeline's database and Redis, with their logs."""

    def __init__(self, binary, base_url, database_url, redis_url, scratch):
        self.binary, self.base_url, self.scratch = binary, base_url, Path(scratch)
        self.database_url, self.redis_url = database_url, redis_url
        self.started = []
        (self.scratch / "key").write_text(KEY + "\n")

    def database(self, pipeline):
        return re.sub(r"/[^/]*$", f"/ingest_{pipeline}", self.database_url)

    def redis(self, pipeline):
        return re.sub(r"/\d*$", f"/{1 + list(PIPELINES).index(pipeline)}", self.redis_url)

    def start(self, pipeline, service, language):
        env = os.environ | {
            "DATABASE_URL": self.database(pipeline), "REDIS_URL": self.redis(pipeline),
            "CTA_BUS_TRACKER_KEY_FILE": str(self.scratch / "key"), "CTA_BUS_TRACKER_URL": f"{self.base_url}/{pipeline}",
        }  # fmt: skip
        command = (
            [self.binary, service] if language == "blood" else [sys.executable, "-c", RUN_PYTHON, MODULES[service]]
        )
        log = (self.scratch / f"{pipeline}-{service}-{language}.log").open("ab")
        self.started.append(subprocess.Popen(command, env=env, stdout=log, stderr=log))
        return self.started[-1]

    def logs(self):
        return {path.stem: path.read_text() for path in sorted(self.scratch.glob("*.log"))}


def make_databases(services):
    today = datetime.now(CHICAGO).date()
    for pipeline in PIPELINES:
        url = services.database(pipeline)
        with psycopg.connect(services.database_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS ingest_{pipeline} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE ingest_{pipeline}")
        env = os.environ | {"DATABASE_URL": url}
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True, capture_output=True)
        Redis.from_url(services.redis(pipeline)).flushdb()
        with psycopg.connect(url) as conn:
            first, last = today - timedelta(days=30), today + timedelta(days=30)
            conn.execute(
                "INSERT INTO gtfs_feed (feed_id, fetched_at, first_service_date, last_service_date)"
                " VALUES (repeat('f', 64), now() AT TIME ZONE 'utc' - interval '1 day', %s, %s)",
                (first, last),
            )
            conn.execute(
                "INSERT INTO gtfs_calendar VALUES (repeat('f', 64), 's', 1, 1, 1, 1, 1, 1, 1, %s, %s)", (first, last)
            )
            for n, route in enumerate(ROUTES):
                conn.execute(
                    "INSERT INTO gtfs_routes (feed_id, route_id, route_type) VALUES (repeat('f', 64), %s, 3)", (route,)
                )
                for trip in range(n % 7):
                    conn.execute(
                        "INSERT INTO gtfs_trips (feed_id, route_id, service_id, trip_id)"
                        " VALUES (repeat('f', 64), %s, 's', %s)",
                        (route, f"{route}-{trip}"),
                    )


def rows(url, query):
    with psycopg.connect(url) as conn:
        return Counter(conn.execute(query).fetchall())


REQUESTS = """
    SELECT call, params::text, request_number, http_status, error, md5(body), request_end_time >= request_start_time
    FROM request_log LEFT JOIN raw_body USING (poll_id, request_number) WHERE call = '{call}'
"""
POSITIONS = "SELECT (to_jsonb(p) - 'poll_id' - 'inserted_at')::text FROM positions p"
VERSIONS = """
    SELECT v.pid, v.content_hash, v.rtdir, v.dtrid, v.ln, v.first_seen = min(v.first_seen) OVER (PARTITION BY v.pid),
           v.last_seen > v.first_seen, string_agg((to_jsonb(p) - 'first_seen')::text, '|' ORDER BY p.seq)
    FROM pattern_version v JOIN pattern_point p USING (pid, first_seen) GROUP BY v.pid, v.first_seen
"""


def compare(services, name, query, left, right):
    a, b = rows(services.database(left), query), rows(services.database(right), query)
    if a == b:
        print(f"equal   {name}: {left} = {right}, {a.total()} rows")
        return True
    print(f"DIFFERS {name}: {left} has {a.total()} rows, {right} {b.total()}")
    for label, extra in ((left, a - b), (right, b - a)):
        for row in list(extra)[:3]:
            print(f"   only {label}: {str(row)[:300]}")
    return False


def stop(processes):
    """SIGTERM to each, and its exit status."""
    for process in processes:
        process.send_signal(signal.SIGTERM)
    return [process.wait(timeout=60) for process in processes]


def cut_connections(services, done):
    """Cut every connection to Redis and Postgres every 7 s, and stall Redis for 12 s once, until `done`."""
    admin, cuts = Redis.from_url(services.redis_url, socket_timeout=60), 0
    while not done.wait(7):
        cuts += 1
        if cuts == 5:
            admin.execute_command("CLIENT", "PAUSE", 12000, "ALL")
        else:
            admin.execute_command("CLIENT", "KILL", "TYPE", "normal")
            with psycopg.connect(services.database_url) as conn:
                conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname LIKE 'ingest\\_%'")
    print(f"cut every connection to Redis and Postgres {cuts - 1} times, and stalled Redis once")


def run_pipelines(services, cut):
    done = threading.Event()
    processes = {}
    for pipeline, (poller, writer) in PIPELINES.items():
        processes[pipeline, "writer"] = services.start(pipeline, "writer", writer)
        processes[pipeline, "poller"] = services.start(pipeline, "poller", poller)
    if cut:
        threading.Thread(target=cut_connections, args=(services, done), daemon=True).start()
    groups = [(p, ",".join(g)) for p in PIPELINES for g in python_groups(services.database(p))]
    end = time.monotonic() + 420
    while any(Bus.asked[pair] <= ANSWERS for pair in groups):
        assert time.monotonic() < end, "the pollers never finished"
        dead = {pair: process.returncode for pair, process in processes.items() if process.poll() is not None}
        assert not dead, dead
        time.sleep(1)
    done.set()
    time.sleep(3)
    statuses = stop([processes[p, "poller"] for p in PIPELINES])
    for pipeline in PIPELINES:
        stream = Redis.from_url(services.redis(pipeline))
        while stream.xlen("positions"):
            assert time.monotonic() < end, f"{pipeline}: the writer never finished"
            time.sleep(0.2)
        assert stream.xlen("positions-dead") == 0
    statuses += stop([processes[p, "writer"] for p in PIPELINES])
    assert statuses == [0] * 8, statuses


def python_groups(url):
    from chicago_streets.ingest.bus_tracker.poller import groups
    from chicago_streets.ingest.gtfs.schedule import bus_routes

    now = datetime.now(UTC)
    with psycopg.connect(url) as conn:
        found = bus_routes(conn, service_date=now.astimezone(CHICAGO).date(), observed_at=now.replace(tzinfo=None))
    return groups(found)


def run_to_log(services, service, line, times):
    """Run `service` in each language on its own pipeline until its log has had `line` `times` times."""
    runs = {p: services.start(p, service, language) for p, language in (("pp", "python"), ("bb", "blood"))}
    end = time.monotonic() + 60
    for pipeline, language in (("pp", "python"), ("bb", "blood")):
        while services.logs()[f"{pipeline}-{service}-{language}"].count(line) < times:
            assert time.monotonic() < end, f"{service} in {language}: no {line!r}"
            time.sleep(0.2)
    assert stop(runs.values()) == [0, 0]


def main():
    binary, cut = sys.argv[1], "--cut" in sys.argv
    database_url, redis_url = os.environ["DATABASE_URL"], os.environ["REDIS_URL"]
    assert ":5433" not in database_url, "that is the live database"
    server = ThreadingHTTPServer(("127.0.0.1", 0), Bus)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as scratch:
        services = Services(binary, f"http://127.0.0.1:{server.server_port}", database_url, redis_url, scratch)
        make_databases(services)
        try:
            run_pipelines(services, cut)
            good = []
            for other in ("bb", "pb", "bp"):
                good.append(compare(services, "requests and bodies", REQUESTS.format(call="getvehicles"), "pp", other))
                good.append(compare(services, "positions", POSITIONS, "pp", other))
            run_to_log(services, "watcher", "sweep:", 1)
            Bus.sweep = 2
            run_to_log(services, "watcher", "sweep:", 2)
            good.append(compare(services, "pattern requests", REQUESTS.format(call="getpatterns"), "pp", "bb"))
            good.append(compare(services, "pattern versions and points", VERSIONS, "pp", "bb"))
            recent = (
                "UPDATE positions SET tmstmp = tmstmp + (now() AT TIME ZONE 'utc' - timestamp '2026-11-20 14:18:00')"
            )
            for pipeline in ("pp", "bb"):
                with psycopg.connect(services.database(pipeline)) as conn:
                    conn.execute(recent)
            run_to_log(services, "predictions", "pass:", 1)
            good.append(compare(services, "prediction requests", REQUESTS.format(call="getpredictions"), "pp", "bb"))
        finally:
            for process in services.started:
                process.kill()
            logs = services.logs()
            if "--logs" in sys.argv:
                for name, log in logs.items():
                    print(f"--- {name}\n{log}")
        leaks = [
            name for name, log in logs.items() if any(part in log for part in (KEY, "made+up", "made%2Bup", "key="))
        ]
        print(f"logs holding the key: {leaks or 'none'}; requests with a wrong key: {len(Bus.wrong)}")
        return 0 if all(good) and not leaks and not Bus.wrong else 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    sys.exit(main())
