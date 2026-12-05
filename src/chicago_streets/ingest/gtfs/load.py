"""Loading one GTFS feed into Postgres as a full copy, tagged with its feed ID.

The rules are in docs/design/0003-gtfs-schedule.md. `feed_id` hashes the files inside a zip, so the
same files zipped again get the same ID. `load_feed` loads a feed in one transaction: the `gtfs_feed`
row first, then every `.txt` file into its `gtfs_` table through `COPY`. A feed already loaded is
skipped before any file is read. A load that fails rolls back, its `gtfs_feed` row with it, so the
next run loads the feed again, and no other session ever sees half a feed.

Each file's columns must be the ones in `TABLES`, CTA's columns as of the 2026-11-29 feed. A changed
header or an unknown `.txt` file refuses the feed rather than loading part of it. A file in `TABLES`
that the zip lacks loads no rows, as GTFS makes most files optional. Other files (CTA's licence page)
count towards the feed ID and get no table.

`parse_time`, `parse_date`, `parse_int`, `parse_float` and `parse_text` convert CTA's text: an empty
field is null, times are seconds from the start of the service day and can pass 24:00.
"""

import csv
import hashlib
import io
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import psycopg
from psycopg import sql

from chicago_streets.ingest.gtfs.errors import GtfsFeedError

# GTFS writes a service date as YYYYMMDD.
DATE_FORMAT = "%Y%m%d"
# Bytes read at a time when hashing a file.
HASH_CHUNK = 1 << 20
# calendar_dates' exception_type for a date added to a service (2 removes one).
SERVICE_ADDED = 1


def parse_text(value: str) -> str | None:
    """A text field: an empty one is null."""
    return value or None


def parse_int(value: str) -> int | None:
    """An integer field: an empty one is null."""
    return int(value) if value else None


def parse_float(value: str) -> float | None:
    """A decimal field: an empty one is null."""
    return float(value) if value else None


def parse_date(value: str) -> date | None:
    """A service date, written YYYYMMDD: an empty one is null."""
    return datetime.strptime(value, DATE_FORMAT).date() if value else None


def parse_time(value: str) -> int | None:
    """A stop time, written H:MM:SS from the start of the service day, as seconds: an empty one is null.

    The hour can pass 24 (25:30:00 is 91800), so it is not a time of day.

    Raises:
        ValueError: not three numbers separated by colons.
    """
    if not value:
        return None
    hours, minutes, seconds = value.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


type Column = tuple[str, Callable[[str], object]]

# Each file's columns in the feed's order, and how each converts. The table is `gtfs_` plus the file's stem.
TABLES: dict[str, tuple[Column, ...]] = {
    "agency.txt": (
        ("agency_id", parse_text),
        ("agency_name", parse_text),
        ("agency_url", parse_text),
        ("agency_timezone", parse_text),
        ("agency_lang", parse_text),
        ("agency_phone", parse_text),
        ("agency_fare_url", parse_text),
    ),
    "calendar.txt": (
        ("service_id", parse_text),
        ("monday", parse_int),
        ("tuesday", parse_int),
        ("wednesday", parse_int),
        ("thursday", parse_int),
        ("friday", parse_int),
        ("saturday", parse_int),
        ("sunday", parse_int),
        ("start_date", parse_date),
        ("end_date", parse_date),
    ),
    "calendar_dates.txt": (
        ("service_id", parse_text),
        ("date", parse_date),
        ("exception_type", parse_int),
    ),
    "frequencies.txt": (
        ("trip_id", parse_text),
        ("start_time", parse_time),
        ("end_time", parse_time),
        ("headway_secs", parse_int),
    ),
    "routes.txt": (
        ("agency_id", parse_text),
        ("route_id", parse_text),
        ("route_short_name", parse_text),
        ("route_long_name", parse_text),
        ("route_type", parse_int),
        ("route_url", parse_text),
        ("route_color", parse_text),
        ("route_text_color", parse_text),
    ),
    "shapes.txt": (
        ("shape_id", parse_text),
        ("shape_pt_lat", parse_float),
        ("shape_pt_lon", parse_float),
        ("shape_pt_sequence", parse_int),
        ("shape_dist_traveled", parse_float),
    ),
    "stop_times.txt": (
        ("trip_id", parse_text),
        ("arrival_time", parse_time),
        ("departure_time", parse_time),
        ("stop_id", parse_text),
        ("stop_sequence", parse_int),
        ("stop_headsign", parse_text),
        ("pickup_type", parse_int),
        ("shape_dist_traveled", parse_float),
    ),
    "stops.txt": (
        ("stop_id", parse_text),
        ("stop_code", parse_text),
        ("stop_name", parse_text),
        ("stop_desc", parse_text),
        ("stop_lat", parse_float),
        ("stop_lon", parse_float),
        ("location_type", parse_int),
        ("parent_station", parse_text),
        ("wheelchair_boarding", parse_int),
    ),
    "transfers.txt": (
        ("from_stop_id", parse_text),
        ("to_stop_id", parse_text),
        ("transfer_type", parse_int),
    ),
    "trips.txt": (
        ("route_id", parse_text),
        ("service_id", parse_text),
        ("trip_id", parse_text),
        ("direction_id", parse_int),
        ("block_id", parse_text),
        ("shape_id", parse_text),
        ("direction", parse_text),
        ("wheelchair_accessible", parse_int),
        ("schd_trip_id", parse_text),
    ),
}

INSERT_FEED = """
    INSERT INTO gtfs_feed (feed_id, published_at, fetched_at, first_service_date, last_service_date)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT DO NOTHING
    RETURNING feed_id
"""


@dataclass(frozen=True, kw_only=True)
class LoadResult:
    """What `load_feed` did: the feed's ID, and whether it loaded (`False` when it was already loaded)."""

    feed_id: str
    loaded: bool


def feed_id(archive: zipfile.ZipFile) -> str:
    """The feed's ID: SHA-256 hex over each file's name and SHA-256, one line per file, in filename order.

    The zip's own bytes and the order of files in it don't count, so a re-zip of the same files keeps
    the ID. A file renamed, added, dropped or changed changes it.
    """
    lines = []
    for name in sorted(info.filename for info in archive.infolist() if not info.is_dir()):
        digest = hashlib.sha256()
        with archive.open(name) as file:
            # In chunks: stop_times.txt is about 195 MB unzipped.
            while chunk := file.read(HASH_CHUNK):
                digest.update(chunk)
        lines.append(f"{name} {digest.hexdigest()}\n")
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def read_rows(archive: zipfile.ZipFile, name: str) -> Iterator[tuple[object, ...]]:
    """A file's rows, each value converted by its column in `TABLES`.

    Raises:
        GtfsFeedError: the header isn't the table's columns, or a value doesn't convert.
    """
    columns = TABLES[name]
    with archive.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as text:
        reader = csv.reader(text)
        header = next(reader, [])
        expected = [column for column, _ in columns]
        if header != expected:
            raise GtfsFeedError(f"{name}: columns {header} differ from {expected}")
        for row in reader:
            if len(row) != len(columns):
                raise GtfsFeedError(f"{name} line {reader.line_num}: {len(row)} values for {len(columns)} columns")
            values = []
            for (column, convert), value in zip(columns, row, strict=True):
                try:
                    values.append(convert(value))
                except ValueError as error:
                    raise GtfsFeedError(f"{name} line {reader.line_num}: {column}: {error}") from error
            yield tuple(values)


def service_dates(archive: zipfile.ZipFile) -> tuple[date, date]:
    """The first and last service dates the feed covers: calendar's ranges and the dates calendar_dates adds.

    Raises:
        GtfsFeedError: the feed covers no date.
    """
    dates: list[date] = []
    if "calendar.txt" in archive.namelist():
        for row in read_rows(archive, "calendar.txt"):
            dates += [d for d in row[8:10] if isinstance(d, date)]
    if "calendar_dates.txt" in archive.namelist():
        for _, day, exception_type in read_rows(archive, "calendar_dates.txt"):
            if exception_type == SERVICE_ADDED and isinstance(day, date):
                dates.append(day)
    if not dates:
        raise GtfsFeedError("calendar.txt: the feed covers no service dates")
    return min(dates), max(dates)


def copy_file(cursor: psycopg.Cursor[tuple[object, ...]], archive: zipfile.ZipFile, name: str, feed: str) -> None:
    """COPY one file's rows into its `gtfs_` table, each tagged with `feed`."""
    table = "gtfs_" + Path(name).stem
    columns = ["feed_id", *(column for column, _ in TABLES[name])]
    statement = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns))
    )
    with cursor.copy(statement) as copy:
        for row in read_rows(archive, name):
            copy.write_row((feed, *row))


def load_feed(
    conn: psycopg.Connection, path: Path, *, published_at: datetime | None, fetched_at: datetime
) -> LoadResult:
    """Load the feed zipped at `path`, every table or none, unless a feed with its ID is already loaded.

    `published_at` (the server's Last-Modified) and `fetched_at` are naive UTC. Like the positions
    writer, the transaction commits only when none is open on `conn`, so open it with `autocommit=True`.
    Two loads of one feed at once don't both load: the second waits on the first's `gtfs_feed` row.

    Raises:
        GtfsFeedError: a file or a value doesn't match its table. Nothing was loaded.
        psycopg.Error: the load failed in Postgres and was rolled back.
    """
    with zipfile.ZipFile(path) as archive:
        unknown = sorted(n for n in archive.namelist() if n.endswith(".txt") and n not in TABLES)
        if unknown:
            raise GtfsFeedError(f"{unknown[0]}: no table for this file")
        feed = feed_id(archive)
        first, last = service_dates(archive)
        with conn.transaction(), conn.cursor() as cursor:
            cursor.execute(INSERT_FEED, (feed, published_at, fetched_at, first, last))
            if cursor.fetchone() is None:
                return LoadResult(feed_id=feed, loaded=False)
            for name in TABLES:
                if name in archive.namelist():
                    copy_file(cursor, archive, name, feed)
    return LoadResult(feed_id=feed, loaded=True)
