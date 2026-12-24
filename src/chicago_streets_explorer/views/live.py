"""Live: what serving would see now, from Postgres."""

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import lru_cache
from itertools import groupby
from typing import Any

import psycopg
from fastapi import APIRouter, Request
from psycopg.rows import dict_row

from chicago_streets_explorer.database import read_only_url
from chicago_streets_explorer.settings import Settings

router = APIRouter(prefix="/api/live")

type Json = dict[str, Any]

# Every open tab shares one answer for this long.
REUSE_S = 5

# `positions` is only indexed on (vid, tmstmp), so this skips from one vehicle to the next instead of filtering on
# time. The trails count back from the newest ping stored and not from now: when the poller stops, the last picture is
# still here, and its age shows.
NEWEST = """
WITH RECURSIVE vehicle(vid) AS (
    (SELECT vid FROM positions ORDER BY vid LIMIT 1)
    UNION ALL
    SELECT (SELECT p.vid FROM positions p WHERE p.vid > v.vid ORDER BY p.vid LIMIT 1) FROM vehicle v
    WHERE v.vid IS NOT NULL
), last_ping AS MATERIALIZED (
    SELECT v.vid, l.tmstmp FROM vehicle v
    CROSS JOIN LATERAL (
        SELECT tmstmp FROM positions p
        WHERE p.vid = v.vid AND p.tmstmp < now() AT TIME ZONE 'utc' + interval '1 minute'
        ORDER BY tmstmp DESC LIMIT 1
    ) l
), feed AS (SELECT max(tmstmp) AS newest FROM last_ping)
SELECT p.vid, p.tmstmp, p.inserted_at, p.lat, p.lon, p.hdg, p.pid, p.rt, p.des, p.pdist, p.dly, p.stsd, p.stst
FROM feed
JOIN last_ping l ON l.tmstmp > feed.newest - interval '15 minutes'
CROSS JOIN LATERAL (
    SELECT * FROM positions p
    WHERE p.vid = l.vid AND p.tmstmp > l.tmstmp - interval '10 minutes' AND p.tmstmp <= l.tmstmp
) p
ORDER BY p.vid, p.tmstmp
"""


def epoch_ms(at: datetime) -> int:
    """A naive UTC time as epoch milliseconds."""
    return round(at.replace(tzinfo=UTC).timestamp() * 1000)


def picture_of(rows: list[Json]) -> Json:
    """Every bus's newest ping with its trail, oldest first, from rows by `vid` and `tmstmp`."""
    buses: list[Json] = []
    for _, group in groupby(rows, key=lambda row: row["vid"]):
        pings = list(group)
        last = pings[-1]
        trail = [[round(p["lon"], 5), round(p["lat"], 5), epoch_ms(p["tmstmp"]), p["pdist"], p["pid"]] for p in pings]
        times = {"tmstmp": epoch_ms(last["tmstmp"]), "inserted_at": epoch_ms(last["inserted_at"])}
        stsd = None if last["stsd"] is None else str(last["stsd"])
        buses.append({**last, **times, "stsd": stsd, "trail": trail})
    return {
        "newest_ping": max((bus["tmstmp"] for bus in buses), default=None),
        "newest_stored": max((bus["inserted_at"] for bus in buses), default=None),
        "buses": buses,
    }


def read_positions(database_url: str, timeout_s: int) -> list[Json]:
    """The newest pings of every bus heard from within 15 minutes of the newest ping there is."""
    url = read_only_url(database_url, timeout_s=timeout_s)
    with psycopg.connect(url, connect_timeout=timeout_s) as connection:
        return connection.cursor(row_factory=dict_row).execute(NEWEST).fetchall()


class Feed:
    """The last picture, read again when it is older than REUSE_S. A failed read keeps it and says why."""

    def __init__(
        self, read: Callable[[], list[Json]], *, timeout_s: int, clock: Callable[[], float] = time.time
    ) -> None:
        self._read = read
        self._timeout_s = timeout_s
        self._clock = clock
        self._lock = threading.Lock()
        self._tried_at = float("-inf")
        self._picture: Json | None = None
        self._read_at: int | None = None
        self._error: str | None = None

    def look(self) -> Json:
        """`{now, read_at, error, picture}`: `error` is null when `picture` is from the latest read."""
        with self._lock:
            if self._clock() - self._tried_at >= REUSE_S:
                self._refresh()
            now = round(self._clock() * 1000)
            return {"now": now, "read_at": self._read_at, "error": self._error, "picture": self._picture}

    def _refresh(self) -> None:
        try:
            self._picture = picture_of(self._read())
            self._read_at = round(self._clock() * 1000)
            self._error = None
        except psycopg.errors.QueryCanceled:
            self._error = f"The database took over {self._timeout_s} s to answer"
        except psycopg.Error:
            # Its own message can name the host and the user.
            self._error = "The database can’t be reached"
        self._tried_at = self._clock()


@lru_cache(maxsize=1)
def feed_of(database_url: str, timeout_s: int) -> Feed:
    """The one feed every tab shares."""
    return Feed(lambda: read_positions(database_url, timeout_s), timeout_s=timeout_s)


@router.get("/buses")
def buses(request: Request) -> Json:
    """The newest ping and 10-minute trail of every bus."""
    settings: Settings = request.app.state.settings
    if settings.database_url is None:
        now = round(time.time() * 1000)
        return {"now": now, "read_at": None, "error": "This explorer has no database set", "picture": None}
    return feed_of(settings.database_url, settings.query_timeout_s).look()
