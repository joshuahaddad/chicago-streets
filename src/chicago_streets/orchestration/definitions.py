"""Dagster's definitions (`defs`): the assets, the jobs and schedules that build them, and their resources.

`departure_seen` is note 0008's table as an asset with one partition per service day (`stsd`). Materializing a
partition is `rebuild_day`: it replaces that day in one transaction, so a retry or a second run is safe. The
schedule builds each day once its positions are all in. Labels are read from the table (`datasets.labels`), so
they are built with it.

The code server is started with `-m chicago_streets.orchestration.definitions`.
"""

from datetime import date
from typing import Any

import dagster as dg
import psycopg

from chicago_streets.database.connection import DATABASE_URL_VARIABLE, connect
from chicago_streets.labels import departure_seen as departures

CHICAGO = "America/Chicago"
# The first service day with positions.
FIRST_SERVICE_DAY = "2026-12-04"
# When a service day is built, Chicago time on the day after. Its positions are read for 30 hours from its
# start (`labels.arrivals.WINDOW`), so the last are in by 06:00, or 07:00 the day the clocks go back.
BUILD_HOUR = 7
BUILD_MINUTE = 30
# A rebuild that fails is tried again: Postgres restarting is the likely cause.
RETRIES = dg.RetryPolicy(max_retries=2, delay=60)

service_days = dg.DailyPartitionsDefinition(start_date=FIRST_SERVICE_DAY, timezone=CHICAGO)


class Postgres(dg.ConfigurableResource["Postgres"]):
    """The project's Postgres, by its URL."""

    url: str

    def connect(self) -> psycopg.Connection:
        """An autocommit connection. A failure names the error's type only: its message can echo the URL."""
        try:
            return connect(self.url)
        except psycopg.Error as error:
            raise dg.Failure(description=f"Postgres: connecting failed: {type(error).__name__}") from None


@dg.asset(partitions_def=service_days, retry_policy=RETRIES, group_name="labels", kinds={"postgres"})
def departure_seen(context: dg.AssetExecutionContext, postgres: Postgres) -> dg.MaterializeResult[Any]:
    """Each departure as each ping and pattern fetch revealed it (note 0008): one service day a partition."""
    with postgres.connect() as conn:
        result = departures.rebuild_day(conn, date.fromisoformat(context.partition_key))
    return dg.MaterializeResult(metadata={"runs": result.runs, "rows": result.rows})


departure_seen_job = dg.define_asset_job("departure_seen_daily", selection=[departure_seen])
# Each tick builds the service day that ended at the last midnight. On from the first deploy, not by hand.
departure_seen_schedule = dg.build_schedule_from_partitioned_job(
    departure_seen_job,
    hour_of_day=BUILD_HOUR,
    minute_of_hour=BUILD_MINUTE,
    default_status=dg.DefaultScheduleStatus.RUNNING,
)

defs = dg.Definitions(
    assets=[departure_seen],
    jobs=[departure_seen_job],
    schedules=[departure_seen_schedule],
    resources={"postgres": Postgres(url=dg.EnvVar(DATABASE_URL_VARIABLE))},
)
