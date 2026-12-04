#!/usr/bin/env -S uv run --no-sync python
"""Drive the real Bus Tracker client against the live CTA API and keep evidence of what came back.

Verification scaffolding for the verify-chicago-streets skill, not part of the package. Run it from
the repo root with `uv run --no-sync`. Subcommands:

- `doctor`: read-only checks of the env, the package and the key file, then one live call (`--offline` skips it).
- `vehicles`: one `CTABusAPI.get_vehicles` call, checked against the routes expected to have vehicles or none.
- `predictions`: one `get_predictions_by_stop` or `get_predictions_by_vehicle` call, checked the same way.
- `patterns`: one `get_patterns` call for pattern IDs a `vehicles` run saw, checked the same way.
- `bad-key`: one `get_vehicles` call with a made-up key, which CTA must refuse with `KeyRejected`.
- `pick-routes`: from CTA's GTFS feed, the busiest bus routes and the routes with no service on a service day.
- `pick-stops`: from the same feed, the stops of one of a route's trips on a service day, and a stop ID that isn't one.

Every subcommand writes `command.json` and `summary.json`, plus each raw body CTA sent, to a new
directory under the evidence root, and prints the summary. The key is never printed or written: a
body or summary that holds it is not written, and the run fails.
"""

import argparse
import csv
import io
import json
import os
import platform
import stat
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

import chicago_streets
from chicago_streets.ingest.bus_tracker.client import KEY_FILE_VARIABLE, CTABusAPI, read_key, utc_now
from chicago_streets.ingest.bus_tracker.errors import BusTrackerError
from chicago_streets.ingest.bus_tracker.fields import TIMESTAMP_FORMAT, from_unix_ms
from chicago_streets.ingest.bus_tracker.patterns import Pattern
from chicago_streets.ingest.bus_tracker.predictions import Prediction
from chicago_streets.ingest.bus_tracker.retry import RetrySettings
from chicago_streets.ingest.bus_tracker.vehicles import Vehicle

EVIDENCE_VARIABLE = "VERIFY_EVIDENCE_ROOT"
CHICAGO = ZoneInfo("America/Chicago")
FAKE_KEY = "verifyNotARealKey00000000"  # Obviously made up: CTA refuses it without touching the real key's budget.
DOCTOR_ROUTE = "22"  # Clark: an owl route, so the doctor's call answers at any hour.
GTFS_URL = "https://www.transitchicago.com/downloads/sch_data/google_transit.zip"
GTFS_MAX_AGE = timedelta(days=7)
BUS = "3"  # GTFS route_type for bus.
MAX_FUTURE_SECONDS = 120  # A vehicle's tmstmp may run a little ahead of our clock, not more.
MAX_AGE_SECONDS = 3600  # Older than this means a stale vehicle or a wrong UTC offset.
NEVER_A_STOP = "999999"  # Not in CTA's stops.txt; pick-stops checks it against the feed.
STOPS_PICKED = 5  # From the middle of the trip, where every bus on the route passes.


@dataclass
class Traffic:
    """Every request the client sent and every body it got back, counted by httpx event hooks."""

    requests: int = 0
    bodies: list[tuple[int, bytes]] = field(default_factory=list)
    params: list[dict[str, str]] = field(default_factory=list)

    def on_request(self, request: httpx.Request) -> None:
        # Never the URL, which holds the key: a count, and the query without the key.
        self.requests += 1
        self.params.append({k: v for k, v in request.url.params.items() if k != "key"})

    def on_response(self, response: httpx.Response) -> None:
        self.bodies.append((response.status_code, response.read()))


def evidence_root() -> Path:
    """`$VERIFY_EVIDENCE_ROOT`, or `verify-chicago-streets` in the system temp dir. Never inside the repo."""
    root = Path(os.environ.get(EVIDENCE_VARIABLE) or Path(tempfile.gettempdir()) / "verify-chicago-streets")
    root = root.resolve()
    if root.is_relative_to(Path.cwd().resolve()):
        raise SystemExit(f"{EVIDENCE_VARIABLE}: {root} is inside the repo; CTA data never goes in the repo")
    return root


def git_revision() -> str:
    """The checkout's commit, and whether it has uncommitted changes."""
    head = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True, check=False).stdout
    return f"{head}{' (uncommitted changes)' if dirty.strip() else ''}"


def new_run_dir(name: str) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = evidence_root() / f"{stamp}-{name}-{os.getpid()}"
    run_dir.mkdir(parents=True)
    command = {
        "argv": ["uv", "run", "--no-sync", *sys.argv],
        "started_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_revision": git_revision(),
        "python": platform.python_version(),
        "package_path": str(Path(chicago_streets.__file__).resolve()),
    }
    (run_dir / "command.json").write_text(json.dumps(command, indent=2) + "\n")
    return run_dir


def parsed_checks(records, rows):
    """Each record's `parsed` against the result: every row returned came from some request's parsed rows."""
    parsed = [row for record in records for row in record.parsed]
    return {
        "every_row_returned_is_on_a_record": all(row in parsed for row in rows),
        # The result groups rows by ID in the order asked; `parsed` keeps the body's order. Compare as multisets.
        "one_request_parsed_exactly_the_rows_returned": len(records) != 1
        or Counter(records[0].parsed) == Counter(rows),
    }


def write_evidence(run_dir: Path, summary: dict[str, Any], traffic: Traffic, keys: tuple[str, ...]) -> bool:
    """Write the raw bodies and the summary, unless one holds a key. Returns whether nothing held a key."""
    clean = True
    for n, (status, body) in enumerate(traffic.bodies, 1):
        if any(key.encode() in body for key in keys):
            clean = False
            (run_dir / f"raw-{n}.WITHHELD").write_text("withheld: the body held the API key\n")
            continue
        (run_dir / f"raw-{n}-http{status}.json").write_bytes(body)
    summary["checks"]["no_key_in_evidence"] = clean
    summary["ok"] = all(summary["checks"].values())
    text = json.dumps(summary, indent=2, default=str) + "\n"
    if any(key in text for key in keys):
        raise SystemExit("summary: held the API key; not written")
    (run_dir / "summary.json").write_text(text)
    print(text, end="")
    print(f"evidence: {run_dir}")
    return summary["ok"]


def client(key: str, traffic: Traffic) -> CTABusAPI:
    """The real client, with the retry settings a 30-second poll would use, over an httpx client that counts."""
    http = httpx.Client(event_hooks={"request": [traffic.on_request], "response": [traffic.on_response]})
    return CTABusAPI(http=http, key=key, settings=RetrySettings())


def call(request: Callable[[], Any]) -> tuple[Any, str]:
    """One client call's result, and the outcome's name: `returned`, or the client exception's class name.

    Any other exception is reported by its type only, since httpx's messages hold the URL and the key.
    """
    try:
        return request(), "returned"
    except BusTrackerError as error:
        return error, type(error).__name__
    except Exception as error:  # noqa: BLE001 - reported by type, never by message.
        return None, f"unexpected {type(error).__name__}"


def key_file_checks(environ: dict[str, str]) -> dict[str, bool]:
    """Whether the key file is set, readable, non-empty and private to us. Never reads its content."""
    checks = {"key_file_variable_set": KEY_FILE_VARIABLE in environ}
    if not checks["key_file_variable_set"]:
        return checks
    path = Path(environ[KEY_FILE_VARIABLE])
    info = path.stat() if path.is_file() else None
    checks["key_file_is_a_file"] = info is not None
    checks["key_file_readable"] = os.access(path, os.R_OK)
    checks["key_file_not_empty"] = info is not None and info.st_size > 0
    checks["key_file_owned_by_us"] = info is not None and info.st_uid == os.getuid()
    checks["key_file_owner_only"] = info is not None and stat.S_IMODE(info.st_mode) & 0o077 == 0
    return checks


def doctor(args: argparse.Namespace) -> bool:
    run_dir = new_run_dir("doctor")
    environ = dict(os.environ)
    checks = {"package_from_this_checkout": Path(chicago_streets.__file__).resolve().is_relative_to(Path.cwd())}
    checks |= key_file_checks(environ)
    summary: dict[str, Any] = {"subcommand": "doctor", "checks": checks, "http_requests": 0}
    traffic = Traffic()
    keys: tuple[str, ...] = ()
    if all(checks.values()) and not args.offline:
        keys = (read_key(environ),)
        api = client(keys[0], traffic)
        result, outcome = call(lambda: api.get_vehicles((DOCTOR_ROUTE,)))
        summary |= {"route": DOCTOR_ROUTE, "outcome": outcome, "http_requests": traffic.requests}
        checks["live_call_answered"] = outcome == "returned"
        if isinstance(result, BusTrackerError):
            summary["message"] = str(result)
    return write_evidence(run_dir, summary, traffic, keys)


def raw_records(traffic: Traffic, entries: str = "vehicle") -> list[list[dict[str, Any]]]:
    """The `entries` records of each raw body, as CTA sent them; an empty list for a body that isn't JSON."""
    records: list[list[dict[str, Any]]] = []
    for _, body in traffic.bodies:
        try:
            records.append(json.loads(body)["bustime-response"].get(entries, []))
        except (ValueError, KeyError, TypeError, AttributeError):
            records.append([])
    return records


def timestamp_checks(
    vehicles: tuple[Vehicle, ...], raw: list[list[dict[str, Any]]], polled_at: datetime
) -> dict[str, bool]:
    """Whether each parsed `tmstmp` is naive UTC to the second, offset from CTA's local time by Chicago's offset."""
    sent = {r.get("vid"): r.get("tmstmp") for body in raw for r in body}
    offsets_ok = True
    for vehicle in vehicles:
        local = datetime.strptime(sent[vehicle.vid], TIMESTAMP_FORMAT)
        expected = local.replace(tzinfo=CHICAGO).astimezone(UTC).replace(tzinfo=None)
        offsets_ok = offsets_ok and vehicle.tmstmp == expected
    ages = [(polled_at - v.tmstmp).total_seconds() for v in vehicles]
    return {
        "timestamps_naive": all(v.tmstmp.tzinfo is None for v in vehicles),
        "timestamps_to_the_second": all(v.tmstmp.microsecond == 0 for v in vehicles),
        "timestamps_match_chicago_offset": offsets_ok,
        "timestamps_not_in_future": all(age >= -MAX_FUTURE_SECONDS for age in ages),
        "timestamps_recent": all(age <= MAX_AGE_SECONDS for age in ages),
    }


def vehicles_summary(result: Any, traffic: Traffic, polled_at: datetime) -> dict[str, Any]:
    """What one returned `get_vehicles` call holds, with no CTA record beyond route counts and one sample."""
    raw = raw_records(traffic)
    per_route = Counter(v.rt for v in result.vehicles)
    ages = [(polled_at - v.tmstmp).total_seconds() for v in result.vehicles]
    sample = result.vehicles[0] if result.vehicles else None
    sent = {r.get("vid"): r.get("tmstmp") for body in raw for r in body}
    return {
        "attempts_with_a_body": sum(r.raw is not None for r in result.records),
        "vehicles_per_route": dict(per_route),
        "pids_seen": sorted({str(v.pid) for v in result.vehicles}),
        "empty_routes": list(result.empty_routes),
        "failed_routes": list(result.failed_routes),
        "dropped": result.dropped,
        "raw_vehicle_records_per_attempt": [len(body) for body in raw],
        "polled_at_utc": polled_at.isoformat(),
        "tmstmp_age_seconds": {"min": min(ages), "max": max(ages)} if ages else None,
        "sample": None if sample is None else {"vid": sample.vid, "rt": sample.rt, "tmstmp_utc": sample.tmstmp},
        "sample_sent_tmstmp_chicago": None if sample is None else sent[sample.vid],
    }


def vehicles(args: argparse.Namespace) -> bool:
    routes = tuple(dict.fromkeys(args.expect_vehicles + args.expect_empty))
    run_dir = new_run_dir("vehicles")
    key = read_key(dict(os.environ))
    traffic = Traffic()
    polled_at = utc_now()
    api = client(key, traffic)
    result, outcome = call(lambda: api.get_vehicles(routes))
    summary: dict[str, Any] = {"subcommand": "vehicles", "routes": list(routes), "outcome": outcome}
    checks = {"returned": outcome == "returned"}
    if outcome == "returned":
        summary |= vehicles_summary(result, traffic, polled_at)
        for rt in args.expect_vehicles:
            checks[f"route_{rt}_has_vehicles"] = rt in summary["vehicles_per_route"]
        for rt in args.expect_empty:
            checks[f"route_{rt}_empty"] = rt in result.empty_routes
        checks["no_failed_routes"] = not result.failed_routes
        # Only the routes named --expect-empty may come back empty: a busy route coming back empty is a failure.
        checks["empty_routes_as_expected"] = set(result.empty_routes) == set(args.expect_empty)
        if len(traffic.bodies) == 1:
            checks["records_sent_equal_kept_plus_dropped"] = (
                len(raw_records(traffic)[0]) == len(result.vehicles) + result.dropped
            )
        checks |= timestamp_checks(result.vehicles, raw_records(traffic), polled_at)
    elif isinstance(result, BusTrackerError):
        summary["message"] = str(result)
    if outcome == "returned":
        # The client's records, one per request, which the poller will spend from the budget, against the hook's count.
        checks["requests_counted_by_client_match_sent"] = len(result.records) == traffic.requests
        checks |= parsed_checks(result.records, result.vehicles)
    summary |= {"http_requests": traffic.requests, "checks": checks}
    return write_evidence(run_dir, summary, traffic, (key,))


def prediction_time_checks(
    predictions: tuple[Prediction, ...], raw: list[list[dict[str, Any]]], polled_at: datetime
) -> dict[str, bool]:
    """Whether each parsed time is naive UTC equal to CTA's unix milliseconds, generated recently, and in order."""
    # A vehicle has one prediction per stop, so (stpid, vid) finds the record CTA sent for each prediction.
    sent = {(r.get("stpid"), r.get("vid")): r for body in raw for r in body}
    matched = True
    for p in predictions:
        record = sent.get((p.stpid, p.vid))
        times = None if record is None else (from_unix_ms(record["tmstmp"]), from_unix_ms(record["prdtm"]))
        matched = matched and times == (p.tmstmp, p.prdtm)
    ages = [(polled_at - p.tmstmp).total_seconds() for p in predictions]
    return {
        "times_naive": all(p.tmstmp.tzinfo is None and p.prdtm.tzinfo is None for p in predictions),
        "times_equal_unix_ms_sent": matched,
        "tmstmp_not_in_future": all(age >= -MAX_FUTURE_SECONDS for age in ages),
        "tmstmp_recent": all(age <= MAX_AGE_SECONDS for age in ages),
        "prdtm_not_before_tmstmp": all(p.prdtm >= p.tmstmp for p in predictions),
    }


def predictions(args: argparse.Namespace) -> bool:
    ids = tuple(dict.fromkeys(args.expect_predictions + args.expect_empty))
    run_dir = new_run_dir(f"predictions-{args.by}")
    key = read_key(dict(os.environ))
    traffic = Traffic()
    polled_at = utc_now()
    api = client(key, traffic)
    by_stop = args.by == "stpid"
    result, outcome = call(lambda: api.get_predictions_by_stop(ids) if by_stop else api.get_predictions_by_vehicle(ids))
    summary: dict[str, Any] = {"subcommand": "predictions", "by": args.by, "ids": list(ids), "outcome": outcome}
    checks = {"returned": outcome == "returned"}
    if outcome == "returned":
        raw = raw_records(traffic, "prd")
        per_id = Counter(p.stpid if by_stop else p.vid for p in result.predictions)
        sample = result.predictions[0] if result.predictions else None
        summary |= {
            "query_sent_without_key": traffic.params,
            "attempts_with_a_body": sum(r.raw is not None for r in result.records),
            "predictions_per_id": dict(per_id),
            "empty": list(result.empty),
            "failed": list(result.failed),
            "dropped": result.dropped,
            "raw_prd_records_per_attempt": [len(body) for body in raw],
            "vids_seen": sorted({p.vid for p in result.predictions}),
            "prdctdn_values": sorted({p.prdctdn for p in result.predictions}),
            "polled_at_utc": polled_at.isoformat(),
            "sample": None
            if sample is None
            else {
                "stpid": sample.stpid,
                "vid": sample.vid,
                "tmstmp_utc": sample.tmstmp,
                "prdtm_utc": sample.prdtm,
                "prdctdn": sample.prdctdn,
            },
        }
        checks["sent_unix_time"] = all(q.get("unixTime") == "true" for q in traffic.params)
        for key_id in args.expect_predictions:
            checks[f"{args.by}_{key_id}_has_predictions"] = key_id in per_id
        for key_id in args.expect_empty:
            checks[f"{args.by}_{key_id}_empty"] = key_id in result.empty
        checks["no_failed"] = not result.failed
        checks["empty_as_expected"] = set(result.empty) == set(args.expect_empty)
        if len(traffic.bodies) == 1:
            checks["records_sent_equal_kept_plus_dropped"] = len(raw[0]) == len(result.predictions) + result.dropped
        checks |= prediction_time_checks(result.predictions, raw, polled_at)
    elif isinstance(result, BusTrackerError):
        summary["message"] = str(result)
    if outcome == "returned":
        # The client's records, one per request, which the poller will spend from the budget, against the hook's count.
        checks["requests_counted_by_client_match_sent"] = len(result.records) == traffic.requests
        checks |= parsed_checks(result.records, result.predictions)
    summary |= {"http_requests": traffic.requests, "checks": checks}
    return write_evidence(run_dir, summary, traffic, (key,))


def pattern_checks(patterns: tuple[Pattern, ...], raw: list[list[dict[str, Any]]]) -> dict[str, bool]:
    """Whether each pattern kept every point CTA sent, in order, with stops measured and waypoints not."""
    sent = {r.get("pid"): r for body in raw for r in body}
    paths = [path for p in patterns for path in (p.points, p.detour_points) if path]
    stop_distances = [[pt.pdist for pt in path if pt.typ == "S"] for path in paths]
    return {
        "every_point_kept": all(
            len(p.points) == len(sent[p.pid]["pt"]) and len(p.detour_points) == len(sent[p.pid].get("dtrpt", []))
            for p in patterns
        ),
        "points_in_seq_order": all([pt.seq for pt in path] == sorted(pt.seq for pt in path) for path in paths),
        "stops_have_id_name_and_distance": all(
            pt.stpid and pt.stpnm and isinstance(pt.pdist, float) for path in paths for pt in path if pt.typ == "S"
        ),
        "waypoints_have_no_distance": all(
            (pt.stpid, pt.stpnm, pt.pdist) == (None, None, None) for path in paths for pt in path if pt.typ == "W"
        ),
        "stop_distances_never_decrease": all(d == sorted(d) for d in stop_distances),
    }


def patterns(args: argparse.Namespace) -> bool:
    ids = tuple(dict.fromkeys(args.expect_patterns + args.expect_empty))
    run_dir = new_run_dir("patterns")
    key = read_key(dict(os.environ))
    traffic = Traffic()
    api = client(key, traffic)
    result, outcome = call(lambda: api.get_patterns(ids))
    summary: dict[str, Any] = {"subcommand": "patterns", "ids": list(ids), "outcome": outcome}
    checks = {"returned": outcome == "returned"}
    if outcome == "returned":
        raw = raw_records(traffic, "ptr")
        summary |= {
            "query_sent_without_key": traffic.params,
            "attempts_with_a_body": sum(r.raw is not None for r in result.records),
            "patterns": [
                {
                    "pid": p.pid,
                    "ln": p.ln,
                    "rtdir": p.rtdir,
                    "dtrid": p.dtrid,
                    "points": len(p.points),
                    "stops": sum(pt.typ == "S" for pt in p.points),
                    "detour_points": len(p.detour_points),
                }
                for p in result.patterns
            ],
            "empty": list(result.empty),
            "failed": list(result.failed),
            "dropped": result.dropped,
            "raw_ptr_records_per_attempt": [len(body) for body in raw],
        }
        returned = {str(p.pid) for p in result.patterns}
        for pid in args.expect_patterns:
            checks[f"pid_{pid}_has_pattern"] = pid in returned
        for pid in args.expect_empty:
            checks[f"pid_{pid}_empty"] = pid in result.empty
        checks["no_failed"] = not result.failed
        checks["empty_as_expected"] = set(result.empty) == set(args.expect_empty)
        if len(traffic.bodies) == 1:
            checks["records_sent_equal_kept_plus_dropped"] = len(raw[0]) == len(result.patterns) + result.dropped
            checks |= pattern_checks(result.patterns, raw)
    elif isinstance(result, BusTrackerError):
        summary["message"] = str(result)
    if outcome == "returned":
        # The client's records, one per request, which the poller will spend from the budget, against the hook's count.
        checks["requests_counted_by_client_match_sent"] = len(result.records) == traffic.requests
        checks |= parsed_checks(result.records, result.patterns)
    summary |= {"http_requests": traffic.requests, "checks": checks}
    return write_evidence(run_dir, summary, traffic, (key,))


def bad_key(args: argparse.Namespace) -> bool:
    run_dir = new_run_dir("bad-key")
    with tempfile.TemporaryDirectory() as scratch:
        # Read through read_key, as the poller will, from a file this run made and removes.
        key_file = Path(scratch) / "fake.key"
        key_file.write_text(FAKE_KEY + "\n")
        key = read_key({KEY_FILE_VARIABLE: str(key_file)})
    traffic = Traffic()
    api = client(key, traffic)
    result, outcome = call(lambda: api.get_vehicles((args.route,)))
    summary: dict[str, Any] = {"subcommand": "bad-key", "route": args.route, "outcome": outcome}
    if isinstance(result, BusTrackerError):
        summary["message"] = str(result)
    summary |= {
        "http_requests": traffic.requests,
        "checks": {"raised_key_rejected": outcome == "KeyRejected", "not_retried": traffic.requests == 1},
    }
    real = os.environ.get(KEY_FILE_VARIABLE)
    keys = (FAKE_KEY, read_key(dict(os.environ))) if real and Path(real).is_file() else (FAKE_KEY,)
    return write_evidence(run_dir, summary, traffic, keys)


def gtfs_zip() -> Path:
    """CTA's GTFS feed, downloaded to the evidence root's cache unless a copy under a week old is there."""
    path = evidence_root() / "gtfs-cache" / "google_transit.zip"
    fresh = path.is_file() and datetime.now(UTC).timestamp() - path.stat().st_mtime < GTFS_MAX_AGE.total_seconds()
    if not fresh:
        path.parent.mkdir(parents=True, exist_ok=True)
        with httpx.stream("GET", GTFS_URL, timeout=120, follow_redirects=True) as response:
            response.raise_for_status()
            with path.open("wb") as out:
                for chunk in response.iter_bytes():
                    out.write(chunk)
    return path


def rows(feed: zipfile.ZipFile, name: str) -> list[dict[str, str]]:
    with feed.open(name) as raw:
        return list(csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig")))


def services_on(day: date, calendar: list[dict[str, str]], exceptions: list[dict[str, str]]) -> set[str]:
    """The GTFS service_ids that run on a day: calendar.txt's weekday rule, then calendar_dates.txt's exceptions."""
    stamp = day.strftime("%Y%m%d")
    weekday = day.strftime("%A").lower()
    active = {c["service_id"] for c in calendar if c["start_date"] <= stamp <= c["end_date"] and c[weekday] == "1"}
    for e in exceptions:
        if e["date"] == stamp:
            if e["exception_type"] == "1":
                active.add(e["service_id"])
            else:
                active.discard(e["service_id"])
    return active


def pick_routes(args: argparse.Namespace) -> bool:
    day = args.date or datetime.now(CHICAGO).date()
    run_dir = new_run_dir("pick-routes")
    with zipfile.ZipFile(gtfs_zip()) as feed:
        bus_routes = {r["route_id"] for r in rows(feed, "routes.txt") if r["route_type"] == BUS}
        calendar, exceptions = rows(feed, "calendar.txt"), rows(feed, "calendar_dates.txt")
        trips = [(t["route_id"], t["service_id"]) for t in rows(feed, "trips.txt")]
    today = services_on(day, calendar, exceptions)
    yesterday = services_on(day - timedelta(days=1), calendar, exceptions)
    trips_today = Counter(rt for rt, service in trips if service in today and rt in bus_routes)
    ran_yesterday = {rt for rt, service in trips if service in yesterday}
    summary: dict[str, Any] = {
        "subcommand": "pick-routes",
        "service_day": day.isoformat(),
        "busiest_routes": [rt for rt, _ in trips_today.most_common(5)],
        "no_service_today": sorted(bus_routes - set(trips_today)),
        # Also no trips the day before, so no trip from last night can still be running after midnight.
        "no_service_today_or_yesterday": sorted(bus_routes - set(trips_today) - ran_yesterday),
        "never_a_route": "888" if "888" not in bus_routes else None,
        "http_requests": 0,
        "checks": {"feed_covers_day": bool(today)},
    }
    return write_evidence(run_dir, summary, Traffic(), ())


def trip_stops(feed: zipfile.ZipFile, trip_id: str) -> list[str]:
    """One trip's stop IDs in order. Filters stop_times.txt (about 200 MB) by line before parsing it."""
    prefix = f"{trip_id},"
    with feed.open("stop_times.txt") as raw:
        lines = io.TextIOWrapper(raw, encoding="utf-8-sig")
        header = next(lines)
        matching = [line for line in lines if line.startswith(prefix)]
    stops = list(csv.DictReader([header, *matching]))
    return [s["stop_id"] for s in sorted(stops, key=lambda s: int(s["stop_sequence"]))]


def pick_stops(args: argparse.Namespace) -> bool:
    day = args.date or datetime.now(CHICAGO).date()
    run_dir = new_run_dir("pick-stops")
    with zipfile.ZipFile(gtfs_zip()) as feed:
        calendar, exceptions = rows(feed, "calendar.txt"), rows(feed, "calendar_dates.txt")
        today = services_on(day, calendar, exceptions)
        trips = [
            t["trip_id"] for t in rows(feed, "trips.txt") if t["route_id"] == args.route and t["service_id"] in today
        ]
        stop_ids = {s["stop_id"] for s in rows(feed, "stops.txt")}
        stops = trip_stops(feed, trips[0]) if trips else []
    middle = len(stops) // 2
    picked = stops[max(0, middle - STOPS_PICKED // 2) :][:STOPS_PICKED]
    summary: dict[str, Any] = {
        "subcommand": "pick-stops",
        "service_day": day.isoformat(),
        "route": args.route,
        "trip_stops": len(stops),
        "stops": picked,
        "never_a_stop": NEVER_A_STOP if NEVER_A_STOP not in stop_ids else None,
        "http_requests": 0,
        "checks": {"route_runs_on_day": bool(trips), "stops_found": bool(picked)},
    }
    return write_evidence(run_dir, summary, Traffic(), ())


def routes_arg(value: str) -> list[str]:
    return [rt.strip() for rt in value.split(",") if rt.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(required=True)
    sub = commands.add_parser("doctor", help="read-only checks, then one live call")
    sub.add_argument("--offline", action="store_true", help="skip the live call")
    sub.set_defaults(run=doctor)
    sub = commands.add_parser("vehicles", help="one get_vehicles call, checked against expectations")
    sub.add_argument("--expect-vehicles", type=routes_arg, default=[], help="routes that must return vehicles")
    sub.add_argument("--expect-empty", type=routes_arg, default=[], help="routes that must come back No data found")
    sub.set_defaults(run=vehicles)
    sub = commands.add_parser("predictions", help="one get_predictions call by stop or vehicle, checked")
    sub.add_argument("--by", choices=["stpid", "vid"], required=True, help="ask by stop or by vehicle")
    sub.add_argument("--expect-predictions", type=routes_arg, default=[], help="IDs that must return predictions")
    sub.add_argument("--expect-empty", type=routes_arg, default=[], help="IDs that must come back No data found")
    sub.set_defaults(run=predictions)
    sub = commands.add_parser("patterns", help="one get_patterns call, checked against expectations")
    sub.add_argument("--expect-patterns", type=routes_arg, default=[], help="pids that must return a pattern")
    sub.add_argument("--expect-empty", type=routes_arg, default=[], help="pids that must come back No data found")
    sub.set_defaults(run=patterns)
    sub = commands.add_parser("bad-key", help="one call with a made-up key")
    sub.add_argument("--route", default=DOCTOR_ROUTE)
    sub.set_defaults(run=bad_key)
    sub = commands.add_parser("pick-routes", help="busiest and no-service bus routes for a service day, from GTFS")
    sub.add_argument("--date", type=date.fromisoformat, help="service day, YYYY-MM-DD; default today in Chicago")
    sub.set_defaults(run=pick_routes)
    sub = commands.add_parser("pick-stops", help="stops on one of a route's trips on a service day, from GTFS")
    sub.add_argument("--route", required=True, help="a route from pick-routes' busiest_routes")
    sub.add_argument("--date", type=date.fromisoformat, help="service day, YYYY-MM-DD; default today in Chicago")
    sub.set_defaults(run=pick_stops)
    args = parser.parse_args()
    if args.run is vehicles and not args.expect_vehicles + args.expect_empty:
        parser.error("vehicles: give --expect-vehicles, --expect-empty, or both")
    if args.run is predictions and not args.expect_predictions + args.expect_empty:
        parser.error("predictions: give --expect-predictions, --expect-empty, or both")
    if args.run is patterns and not args.expect_patterns + args.expect_empty:
        parser.error("patterns: give --expect-patterns, --expect-empty, or both")
    sys.exit(0 if args.run(args) else 1)


if __name__ == "__main__":
    main()
