"""The daily fetch: download CTA's feed when it is newer than the newest loaded, keep it, and load it.

The rules are in docs/design/0003-gtfs-schedule.md. `fetch_and_load` sends a GET with
If-Modified-Since set to the newest `published_at` in `gtfs_feed`, so an unchanged feed costs one
small request (a 304). A new zip is streamed to a temporary file in the archive directory, renamed
`<feed_id>.zip`, and loaded with `load_feed`, which skips a feed ID already loaded. A zip is kept
even when its load fails, so it can be loaded again without CTA. Nothing is retried: a failure ends
the run, the last good feed stays in force, and the next day's run tries again.

`main` is the scheduled job's command, `python -m chicago_streets.ingest.gtfs.fetch`. It reads its
settings from the environment (`read_settings`): `DATABASE_URL`, a libpq connection string, and
`GTFS_ARCHIVE_DIR`, the directory that keeps the zips. It exits 0 when the run succeeded, a 304
included, and 1 when it failed.
"""

import logging
import os
import sys
import tempfile
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from http import HTTPStatus
from pathlib import Path

import httpx
import psycopg

from chicago_streets.errors import ChicagoStreetsError, ConfigurationError
from chicago_streets.ingest.gtfs.errors import GtfsFeedError, GtfsFetchError
from chicago_streets.ingest.gtfs.load import LoadResult, feed_id, load_feed
from chicago_streets.ingest.utils import utc_now

logger = logging.getLogger(__name__)

FEED_URL = "https://www.transitchicago.com/downloads/sch_data/google_transit.zip"
# Seconds to connect, or to wait between chunks of the 51 MB body: not the whole download.
TIMEOUT = 60
DATABASE_URL_VARIABLE = "DATABASE_URL"
ARCHIVE_DIR_VARIABLE = "GTFS_ARCHIVE_DIR"

SELECT_NEWEST_PUBLISHED = "SELECT max(published_at) FROM gtfs_feed"


@dataclass(frozen=True, kw_only=True)
class Settings:
    """What the command needs from its host: where the database is and where the zips are kept."""

    database_url: str
    archive_dir: Path


def read_settings(environ: Mapping[str, str]) -> Settings:
    """The command's settings from `environ`.

    Raises:
        ConfigurationError: a variable isn't set. The message names the variable, never a value.
    """
    for variable in (DATABASE_URL_VARIABLE, ARCHIVE_DIR_VARIABLE):
        if variable not in environ:
            raise ConfigurationError(f"{variable}: not set")
    return Settings(database_url=environ[DATABASE_URL_VARIABLE], archive_dir=Path(environ[ARCHIVE_DIR_VARIABLE]))


def client() -> httpx.Client:
    """The HTTP client the command fetches with, following CTA's redirects."""
    return httpx.Client(timeout=TIMEOUT, follow_redirects=True)


def download(http: httpx.Client, *, since: datetime | None, archive_dir: Path) -> tuple[Path, datetime | None] | None:
    """Download the feed into `archive_dir` as `<feed_id>.zip`, unless it isn't newer than `since` (naive UTC).

    Returns the zip's path and the server's Last-Modified as naive UTC (None when it sent none), or None
    for a 304. A failed download leaves no file.

    Raises:
        GtfsFetchError: the request failed or got an error status.
        GtfsFeedError: the body isn't a zip.
    """
    headers = {} if since is None else {"If-Modified-Since": format_datetime(since.replace(tzinfo=UTC), usegmt=True)}
    with tempfile.NamedTemporaryFile(dir=archive_dir, suffix=".part", delete=False) as part:
        partial = Path(part.name)
    try:
        with http.stream("GET", FEED_URL, headers=headers) as response:
            if response.status_code == HTTPStatus.NOT_MODIFIED:
                return None
            response.raise_for_status()
            with partial.open("wb") as file:
                for chunk in response.iter_bytes():
                    file.write(chunk)
        modified = response.headers.get("Last-Modified")
        published_at = (
            None if modified is None else parsedate_to_datetime(modified).astimezone(UTC).replace(tzinfo=None)
        )
        try:
            with zipfile.ZipFile(partial) as archive:
                kept = archive_dir / f"{feed_id(archive)}.zip"
        except zipfile.BadZipFile as error:
            raise GtfsFeedError(f"{FEED_URL}: not a zip") from error
        partial.replace(kept)
        return kept, None if published_at is None else published_at.replace(tzinfo=None)
    except httpx.HTTPError as error:
        # The type and status, not the message, which can be long; the URL is public.
        status = f" {error.response.status_code}" if isinstance(error, httpx.HTTPStatusError) else ""
        raise GtfsFetchError(f"{FEED_URL}: {type(error).__name__}{status}") from error
    finally:
        partial.unlink(missing_ok=True)


def fetch_and_load(
    conn: psycopg.Connection, http: httpx.Client, *, archive_dir: Path, now: datetime
) -> LoadResult | None:
    """Fetch the feed if it is newer than the newest loaded, keep it, and load it with `now` as `fetched_at`.

    Returns what the load did, or None when the server said nothing is newer.

    Raises:
        GtfsFetchError: the download failed.
        GtfsFeedError: the body isn't a zip, or the feed can't be loaded. A zip is still kept.
        psycopg.Error: the load failed in Postgres.
    """
    row = conn.execute(SELECT_NEWEST_PUBLISHED).fetchone()
    fetched = download(http, since=None if row is None else row[0], archive_dir=archive_dir)
    if fetched is None:
        return None
    path, published_at = fetched
    return load_feed(conn, path, published_at=published_at, fetched_at=now)


def main() -> int:
    """Run one fetch, report it on stderr, and return the exit status."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        settings = read_settings(os.environ)
        with client() as http, psycopg.connect(settings.database_url, autocommit=True) as conn:
            result = fetch_and_load(conn, http, archive_dir=settings.archive_dir, now=utc_now())
    except ChicagoStreetsError as error:
        logger.error("gtfs fetch: %s", error)
        return 1
    except psycopg.Error as error:
        # The type only: a connection error's message can echo the connection string.
        logger.error("gtfs fetch: Postgres failed: %s", type(error).__name__)
        return 1
    if result is None:
        logger.info("gtfs fetch: not modified since the newest feed loaded")
    elif result.loaded:
        logger.info("gtfs fetch: loaded feed %s", result.feed_id)
    else:
        logger.info("gtfs fetch: feed %s was already loaded", result.feed_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
