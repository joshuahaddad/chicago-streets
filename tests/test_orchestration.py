"""Tests for chicago_streets.orchestration.definitions: the `gtfs_feed`, `departure_seen` and `run_trip` assets, their
schedules and the Postgres resource. The assets run against a real Postgres, and `gtfs_feed` against a made-up CTA."""

import zipfile
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import dagster as dg
import httpx
import polars as pl
import psycopg
import pytest
from conftest import gtfs_zip
from test_gtfs_fetch import LAST_MODIFIED, FakeCTA, serve, zip_response
from test_gtfs_schedule import load_tied
from test_labeller import DAY, PID, fetch, run_positions
from test_run_trip import ping

from chicago_streets.features import route_speed as speeds
from chicago_streets.ingest.gtfs import fetch as gtfs_fetch
from chicago_streets.ingest.gtfs.load import feed_id
from chicago_streets.join import with_features
from chicago_streets.orchestration import definitions
from chicago_streets.orchestration.definitions import (
    GtfsArchive,
    Postgres,
    defs,
    departure_seen,
    gtfs_feed,
    route_speed,
    run_trip,
    service_days,
)

CHICAGO = ZoneInfo("America/Chicago")


def materialize(database, day=DAY, asset=departure_seen):
    return dg.materialize([asset], partition_key=day.isoformat(), resources={"postgres": Postgres(url=database)})


def one_run(database):
    """One run on DAY at 15:00 UTC, on a pattern fetched before it and confirmed after."""
    first = {PID: datetime(2026, 12, 15, 19)}
    fetch(database, datetime(2026, 12, 15, 20), asked=[PID], held=[PID], first_positions=first)
    run_positions(database, vid="8002", stst=32400, start="09:00:00")
    fetch(database, datetime(2026, 12, 16, 16), asked=[PID], held=[PID])


def test_the_definitions_load():
    dg.Definitions.validate_loadable(defs)


def test_materializing_departure_seen_twice_leaves_one_copy_of_the_day_and_reports_its_runs_and_rows(database):
    one_run(database)
    materialize(database)

    result = materialize(database)

    assert result.success
    with psycopg.connect(database) as conn:
        days = conn.execute("SELECT stsd, count(*) FROM departure_seen GROUP BY stsd").fetchall()
    metadata = result.asset_materializations_for_node("departure_seen")[0].metadata
    assert days == [(DAY, metadata["rows"].value)] and metadata["rows"].value >= 4
    assert metadata["runs"].value == 1


def test_materializing_run_trip_twice_leaves_one_copy_of_the_day_and_reports_its_runs_and_rows(database, tmp_path):
    with psycopg.connect(database, autocommit=True) as conn:
        load_tied(conn, tmp_path / "a.zip")
        ping(conn, stst=29700, pid=5432, day=DAY)
        ping(conn, stst=29700, pid=5433, day=DAY, vid="8124")  # The same run on a second pattern: a second row.
    materialize(database, asset=run_trip)

    result = materialize(database, asset=run_trip)

    assert result.success
    with psycopg.connect(database) as conn:
        days = conn.execute("SELECT stsd, count(*) FROM run_trip GROUP BY stsd").fetchall()
    metadata = result.asset_materializations_for_node("run_trip")[0].metadata
    assert days == [(DAY, 2)] and (metadata["runs"].value, metadata["rows"].value) == (1, 2)


def test_materializing_route_speed_twice_adds_rows_known_from_then_and_with_features_reads_both(database, monkeypatch):
    run_positions(database, vid="8002", stst=32400, start="09:00:00")
    with psycopg.connect(database) as conn:
        conn.execute("UPDATE positions SET inserted_at = tmstmp")
    # 07:30 in Chicago the next morning, when the schedule builds it.
    first = datetime.combine(DAY + timedelta(days=1), time(7, 30), tzinfo=CHICAGO).astimezone(UTC).replace(tzinfo=None)
    again = first + timedelta(hours=3)
    monkeypatch.setattr(definitions, "utc_now", lambda: again)
    materialize(database, asset=route_speed)

    result = materialize(database, asset=route_speed)

    assert result.success
    assert result.asset_materializations_for_node("route_speed")[0].metadata["rows"].value == 1
    with psycopg.connect(database) as conn:
        rows = conn.execute("SELECT stsd, rt, route_fps, known_at FROM route_speed ORDER BY known_at").fetchall()
    [(_, rt, fps, _), _] = rows
    # The same pings, so the same speed: only when it is known differs.
    assert rows == [(DAY, rt, fps, first), (DAY, rt, fps, again)] and fps > 0
    asks = pl.DataFrame({"rt": rt, "made_at": [first - timedelta(seconds=1), first, again]})
    assert with_features(database, asks, [speeds.route_speed])["route_fps"].to_list() == [None, fps, fps]


@pytest.mark.parametrize(
    "name", ["departure_seen_daily_schedule", "run_trip_daily_schedule", "route_speed_daily_schedule"]
)
def test_each_schedule_builds_the_service_day_that_ended_at_the_last_midnight_once_its_positions_are_in(name):
    tick = datetime(2026, 12, 20, 7, 30, tzinfo=CHICAGO)
    context = dg.build_schedule_context(scheduled_execution_time=tick)
    schedule = defs.resolve_schedule_def(name)

    requests = schedule.evaluate_tick(context).run_requests

    assert schedule.default_status == dg.DefaultScheduleStatus.RUNNING
    assert schedule.cron_schedule == "30 7 * * *"
    assert schedule.execution_timezone == "America/Chicago"
    assert requests is not None and [request.partition_key for request in requests] == ["2026-12-19"]


def fetch_feed(database, archive, monkeypatch, response):
    """Materialize `gtfs_feed` with CTA answering `response`. Returns the run and the requests CTA got."""
    cta = FakeCTA(response)
    monkeypatch.setattr(gtfs_fetch, "client", lambda: httpx.Client(transport=httpx.MockTransport(cta)))
    resources = {"postgres": Postgres(url=database), "gtfs_archive": GtfsArchive(directory=str(archive))}
    return dg.materialize([gtfs_feed], resources=resources, raise_on_error=False), cta.requests


def outcome(result):
    metadata = result.asset_materializations_for_node("gtfs_feed")[0].metadata
    return {key: entry.value for key, entry in metadata.items()}


def test_materializing_gtfs_feed_loads_a_new_feed_keeps_its_zip_and_reports_its_id(database, tmp_path, monkeypatch):
    sent = gtfs_zip(tmp_path / "cta.zip")
    with zipfile.ZipFile(sent) as archive:
        expected = feed_id(archive)

    result, _ = fetch_feed(database, tmp_path, monkeypatch, zip_response(sent))

    assert result.success and outcome(result) == {"outcome": "loaded", "feed_id": expected}
    assert (tmp_path / f"{expected}.zip").exists()
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT feed_id FROM gtfs_feed").fetchall() == [(expected,)]


def test_materializing_gtfs_feed_again_with_nothing_newer_reports_not_modified(database, tmp_path, monkeypatch):
    fetch_feed(database, tmp_path, monkeypatch, zip_response(gtfs_zip(tmp_path / "cta.zip")))

    result, requests = fetch_feed(database, tmp_path, monkeypatch, httpx.Response(304))

    assert result.success and outcome(result) == {"outcome": "not modified"}
    assert requests[0].headers["if-modified-since"] == LAST_MODIFIED


def test_a_reupload_of_the_loaded_feed_reports_already_loaded(database, tmp_path, monkeypatch):
    sent = zip_response(gtfs_zip(tmp_path / "cta.zip"))
    fetch_feed(database, tmp_path, monkeypatch, sent)

    result, _ = fetch_feed(database, tmp_path, monkeypatch, sent)

    assert result.success and outcome(result)["outcome"] == "already loaded"


def test_a_refused_feed_fails_the_run_names_the_feed_and_is_not_fetched_again(database, tmp_path, monkeypatch):
    broken = gtfs_zip(tmp_path / "cta.zip", routes_txt="route_id\n22\n")
    with zipfile.ZipFile(broken) as archive:
        expected = feed_id(archive)

    result, requests = fetch_feed(database, tmp_path, monkeypatch, zip_response(broken))

    # One request: a retry would get a 304 for the feed just recorded, and pass.
    assert not result.success and len(requests) == 1
    failure = result.failure_data_for_node("gtfs_feed")
    assert failure is not None and failure.user_failure_data is not None
    description = failure.user_failure_data.description
    assert description is not None and description.startswith(f"GTFS: feed {expected} refused: routes.txt: columns")
    assert description.endswith("it is skipped from now on")
    with psycopg.connect(database) as conn:
        assert conn.execute("SELECT feed_id FROM gtfs_feed_refused").fetchall() == [(expected,)]


def test_a_failed_download_fails_with_the_status_and_not_the_database_url(database, tmp_path, monkeypatch):
    monkeypatch.setattr(gtfs_fetch, "client", lambda: serve(httpx.Response(503))[1])

    with pytest.raises(dg.Failure) as raised:
        gtfs_feed(postgres=Postgres(url=database), gtfs_archive=GtfsArchive(directory=str(tmp_path)))

    assert raised.value.description == f"GTFS: fetching failed: {gtfs_fetch.FEED_URL}: HTTPStatusError 503"
    assert raised.value.allow_retries and raised.value.__cause__ is None
    assert database not in str(raised.value)


def test_the_fetch_runs_each_morning_before_the_tables_are_built():
    schedule = defs.resolve_schedule_def("gtfs_feed_daily_schedule")

    assert schedule.default_status == dg.DefaultScheduleStatus.RUNNING
    assert (schedule.cron_schedule, schedule.execution_timezone) == ("0 4 * * *", "America/Chicago")
    assert schedule.job_name == "gtfs_feed_daily"


def test_the_partitions_are_chicago_days_from_the_first_with_positions():
    keys = service_days.get_partition_keys(current_time=datetime(2026, 12, 6, 0, 30, tzinfo=CHICAGO))

    assert keys == ["2026-12-04", "2026-12-05"]


def test_a_connection_that_fails_names_the_errors_type_and_not_the_url():
    postgres = Postgres(url="postgresql://chicago:hunter2@127.0.0.1:1/nowhere?connect_timeout=1")

    with pytest.raises(dg.Failure) as raised:
        postgres.connect()

    assert raised.value.description == "Postgres: connecting failed: OperationalError"
    assert "hunter2" not in str(raised.value) and raised.value.__cause__ is None
