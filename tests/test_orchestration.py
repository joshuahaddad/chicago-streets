"""Tests for chicago_streets.orchestration.definitions: the `departure_seen` asset, its schedule and the Postgres
resource. The asset runs against a real Postgres."""

from datetime import datetime
from zoneinfo import ZoneInfo

import dagster as dg
import psycopg
import pytest
from test_arrivals import DAY, PID, fetch, run_positions

from chicago_streets.orchestration.definitions import Postgres, defs, departure_seen, service_days

CHICAGO = ZoneInfo("America/Chicago")


def materialize(database, day=DAY):
    return dg.materialize(
        [departure_seen], partition_key=day.isoformat(), resources={"postgres": Postgres(url=database)}
    )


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


def test_the_schedule_builds_the_service_day_that_ended_at_the_last_midnight_once_its_positions_are_in():
    tick = datetime(2026, 12, 20, 7, 30, tzinfo=CHICAGO)
    context = dg.build_schedule_context(scheduled_execution_time=tick)
    schedule = defs.resolve_schedule_def("departure_seen_daily_schedule")

    requests = schedule.evaluate_tick(context).run_requests

    assert schedule.default_status == dg.DefaultScheduleStatus.RUNNING
    assert schedule.cron_schedule == "30 7 * * *"
    assert schedule.execution_timezone == "America/Chicago"
    assert requests is not None and [request.partition_key for request in requests] == ["2026-12-19"]


def test_the_partitions_are_chicago_days_from_the_first_with_positions():
    keys = service_days.get_partition_keys(current_time=datetime(2026, 12, 6, 0, 30, tzinfo=CHICAGO))

    assert keys == ["2026-12-04", "2026-12-05"]


def test_a_connection_that_fails_names_the_errors_type_and_not_the_url():
    postgres = Postgres(url="postgresql://chicago:hunter2@127.0.0.1:1/nowhere?connect_timeout=1")

    with pytest.raises(dg.Failure) as raised:
        postgres.connect()

    assert raised.value.description == "Postgres: connecting failed: OperationalError"
    assert "hunter2" not in str(raised.value) and raised.value.__cause__ is None
