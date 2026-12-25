"""Dagster's definitions (`defs`): the assets, the jobs and schedules that build them, and their resources.

`departure_seen` and `run_trip` are note 0008's tables, each an asset with one partition per service day
(`stsd`). Materializing a partition is the table's `rebuild_day`: it replaces that day in one transaction, so a
retry or a second run is safe. Each has its own job and schedule, which builds a day once its positions are all
in. Labels are read from `departure_seen` (`datasets.labels`), so they are built with it.

`gtfs_feed` is note 0003's daily fetch of CTA's schedule, as an asset with no partitions. Materializing it is
`fetch.fetch_and_load`: one conditional GET, and a load when CTA has published a newer feed. Its job and
schedule run it each morning before the tables are built, so `run_trip` matches against the newest feed.

The code server is started with `-m chicago_streets.orchestration.definitions`.
"""

from collections.abc import Callable
from datetime import date
from inspect import signature
from pathlib import Path
from typing import Any

import dagster as dg
import polars as pl
import psycopg

from chicago_streets import datasets
from chicago_streets.contracts import contract_of, contracted
from chicago_streets.database.connection import DATABASE_URL_VARIABLE, connect
from chicago_streets.features import batch
from chicago_streets.features.batch.table import BUILT_AT, CHICAGO, add_day, span
from chicago_streets.ingest.gtfs import fetch
from chicago_streets.ingest.gtfs.errors import GtfsFeedError, GtfsFeedRefused, GtfsFetchError
from chicago_streets.ingest.utils import utc_now
from chicago_streets.labels import departure_seen as departures
from chicago_streets.labels import run_trip as trips

# The first service day with positions.
FIRST_SERVICE_DAY = "2026-12-04"
# When the schedule is fetched, Chicago time: early enough that a new feed is loaded, retries included, before
# the day's tables are built, and an hour no clock change skips or repeats.
FETCH_CRON = "0 4 * * *"
# A rebuild that fails is tried again: Postgres restarting is the likely cause. So is a fetch: CTA's server
# failing is the likely cause there.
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


class GtfsArchive(dg.ConfigurableResource["GtfsArchive"]):
    """The directory that keeps every fetched GTFS zip, named by its feed ID."""

    directory: str


@dg.asset(retry_policy=RETRIES, group_name="schedule", kinds={"postgres"})
def gtfs_feed(postgres: Postgres, gtfs_archive: GtfsArchive) -> dg.MaterializeResult[Any]:
    """CTA's GTFS schedule (note 0003): fetched when CTA has published a newer feed, kept and loaded.

    `outcome` is `loaded`, `already loaded` (CTA sent the files of a feed that is loaded) or `not modified`
    (a 304). A failed download, or a failure in Postgres, records nothing, so it is tried again. A refused
    feed is not: it is recorded, so a retry would get a 304 and report the run as a success.
    """
    try:
        with fetch.client() as http, postgres.connect() as conn:
            result = fetch.fetch_and_load(conn, http, archive_dir=Path(gtfs_archive.directory), now=utc_now())
    except GtfsFeedRefused as error:
        skipped = "it is fetched again tomorrow" if error.published_at is None else "it is skipped from now on"
        raise dg.Failure(
            description=f"GTFS: feed {error.feed_id} refused: {error}; {skipped}", allow_retries=False
        ) from None
    except (GtfsFetchError, GtfsFeedError) as error:
        raise dg.Failure(description=f"GTFS: fetching failed: {error}") from None
    except psycopg.Error as error:
        # The type only, as in `Postgres.connect`.
        raise dg.Failure(description=f"GTFS: Postgres failed: {type(error).__name__}") from None
    if result is None:
        return dg.MaterializeResult(metadata={"outcome": "not modified"})
    outcome = "loaded" if result.loaded else "already loaded"
    return dg.MaterializeResult(metadata={"outcome": outcome, "feed_id": result.feed_id})


@dg.asset(partitions_def=service_days, retry_policy=RETRIES, group_name="labels", kinds={"postgres"})
def departure_seen(context: dg.AssetExecutionContext, postgres: Postgres) -> dg.MaterializeResult[Any]:
    """Each departure as each ping and pattern fetch revealed it (note 0008): one service day a partition."""
    with postgres.connect() as conn:
        result = departures.rebuild_day(conn, date.fromisoformat(context.partition_key))
    return dg.MaterializeResult(metadata={"runs": result.runs, "rows": result.rows})


@dg.asset(partitions_def=service_days, retry_policy=RETRIES, group_name="labels", kinds={"postgres"})
def run_trip(context: dg.AssetExecutionContext, postgres: Postgres) -> dg.MaterializeResult[Any]:
    """Each run's trip in each feed covering its day (note 0008): one service day a partition."""
    with postgres.connect() as conn:
        result = trips.rebuild_day(conn, date.fromisoformat(context.partition_key))
    return dg.MaterializeResult(metadata={"runs": result.runs, "rows": result.rows})


def feature_asset(feature: Callable[..., object], build: Callable[..., pl.LazyFrame]) -> dg.AssetsDefinition:
    @dg.asset(
        name=feature.__name__,
        description=feature.__doc__,
        partitions_def=service_days,
        retry_policy=RETRIES,
        group_name="features",
        kinds={"postgres", "polars"},
    )
    def table(context: dg.AssetExecutionContext, postgres: Postgres) -> dg.MaterializeResult[Any]:
        stsd = date.fromisoformat(context.partition_key)
        found = {source.__name__: source for source in datasets.sources()}
        with postgres.connect() as conn:
            inputs = {
                name: found[name](postgres.url, *span(stsd)) for name in signature(build).parameters if name != "stsd"
            }
            rows = add_day(conn, feature.__name__, stsd, build(**inputs, stsd=stsd).collect(), built_at=utc_now())
        return dg.MaterializeResult(metadata={"rows": rows})

    return table


FEATURES = [
    feature_asset(feature, promised.build)
    for feature in contracted(batch)
    if (promised := contract_of(feature)) and promised.build
]
ASSETS = [asset for asset in dg.load_assets_from_current_module() if isinstance(asset, dg.AssetsDefinition)]
TABLES = [asset for asset in ASSETS if asset.partitions_def == service_days]
# One job a table, named `<asset>_daily`, so a day of one table is built without the other.
TABLE_JOBS = [dg.define_asset_job(f"{asset.key.to_user_string()}_daily", selection=[asset]) for asset in TABLES]
FETCH_JOB = dg.define_asset_job("gtfs_feed_daily", selection=[gtfs_feed])
# On from the first deploy, not by hand. Each table's tick builds the service day that ended at the last midnight.
SCHEDULES = [
    dg.ScheduleDefinition(
        job=FETCH_JOB,
        cron_schedule=FETCH_CRON,
        execution_timezone=CHICAGO,
        default_status=dg.DefaultScheduleStatus.RUNNING,
    ),
    *(
        dg.build_schedule_from_partitioned_job(
            job,
            hour_of_day=BUILT_AT.hour,
            minute_of_hour=BUILT_AT.minute,
            default_status=dg.DefaultScheduleStatus.RUNNING,
        )
        for job in TABLE_JOBS
    ),
]

defs = dg.Definitions(
    assets=ASSETS,
    jobs=[FETCH_JOB, *TABLE_JOBS],
    schedules=SCHEDULES,
    resources={
        "postgres": Postgres(url=dg.EnvVar(DATABASE_URL_VARIABLE)),
        "gtfs_archive": GtfsArchive(directory=dg.EnvVar(fetch.ARCHIVE_DIR_VARIABLE)),
    },
)
