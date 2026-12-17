"""Stop departures from positions: the `arrivals` table, rebuilt one service day at a time.

The rules are in docs/design/0005-stop-departures.md. A run is one vehicle on one scheduled trip, (`vid`,
`stsd`, `stst`). `label_run` turns a run's pings into its stop events:

- A ping is placed on its pattern version, which `position_version` joins as of the ping's time. A ping with
  no version is set aside: without a pattern its `pdist` can't be placed against any stop.
- A ping that isn't where its `pdist` says is set aside, before anything below looks at it:
  - At or before the pattern's first stop, a ping farther than `START_RADIUS` from that stop isn't at the start
    of the trip: CTA holds `pdist` at 0 while a bus is anywhere before its route.
  - Past the first stop, a stale ping: it comes `STALE_GAP` or more after the run's last ping on the same
    pattern version, its `pdist` is within `STALE_PDIST` of that ping's, and it has moved more than
    `STALE_DISTANCE` from it. The pings after it are set aside too while their `pdist` stays within
    `STALE_PDIST` of that ping's and they're still more than `STALE_DISTANCE` from it.
- The trip starts at the later of two pings, and the pings before it are set aside:
  - the ping before the run's first `TRIP_START_STOPS` stop departures in a row. A departure is a stop between
    two pings on one pattern version, at or past the first and before the second. "In a row" is a running max:
    a ping below the last one starts the count again from it, and a ping more than 70 mph on is skipped. A bus
    that reports the trip while it drives to the trip's first stop, its `pdist` falling, so starts at its last
    ping there.
  - the last ping at or before the first stop, before the run first goes past its second stop, on the run's
    first pattern version: a bus that creeps forward at the terminal and goes back to the stop hasn't left.
  A run with neither starts at its first ping.
- Pings are cleaned in time order. A ping is dropped when its distance is below the last kept ping's (the
  running max), or when it implies more than 70 mph from the last kept ping.
- When the run changes pattern between the last kept ping and the next, the stop on both patterns joins
  them: the first stop on the old pattern at or past the last kept ping that is also on the new pattern at or
  before the next ping. Distance then runs on across the join, so cleaning and interpolation count it in
  two parts, up to the stop on the old pattern and on from it on the new one. With no such stop, the run
  starts again from that ping, and no stop gets a time from the two pings either side of the change.
- A stop's departure is interpolated on distance between the last kept ping at or before the stop and the
  kept ping after it; its arrival between the first kept ping at or past the stop and the kept ping before
  it. A stop with no departure gets no row. `bracket_s` is the departure's two pings' spacing.
- `visit` counts a stop's visits in the order the run walks its patterns' stops, so route 43's twice-visited
  stop gets visits 1 and 2. A stop where the run changes pattern is walked once, on the new pattern.

`rebuild_day` writes one service day: it reads positions by a `tmstmp` window (the day's start plus
`WINDOW`), filters them on `stsd`, labels every run, adds `pattern_gap_s` and `pattern_backfilled` from
the pattern fetches in `request_log`, and deletes and inserts the day in one transaction.

`main` rebuilds the service days it is given (`python -m chicago_streets.labels.arrivals 2026-12-10`).
"""

import argparse
import bisect
import itertools
import logging
import math
import os
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

import psycopg

from chicago_streets.errors import ConfigurationError
from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.patterns import parse_patterns
from chicago_streets.ingest.gtfs.schedule import stop_time_utc
from chicago_streets.ingest.utils import DATABASE_URL_VARIABLE, configure_logging

logger = logging.getLogger(__name__)

# A ping that implies more than this from the last kept ping is dropped: 70 mph in feet a second.
MAX_SPEED = 70 * 5280 / 3600
# A run's trip starts at its first this many stop departures in a row. Measured on 2026-12-10 and 12-14 (note 0005).
TRIP_START_STOPS = 1
# Feet in a degree of latitude.
FEET_PER_DEGREE = 364_000
# A ping at or before a pattern's first stop and farther than this from it, in feet, isn't at the trip's start.
START_RADIUS = 1500
# A ping after a silence this long whose pdist is within STALE_PDIST feet of the last ping's, while it has moved
# more than STALE_DISTANCE feet, is stale. Measured on 2026-12-10 and 12-14 (note 0005).
STALE_GAP = timedelta(seconds=120)
STALE_PDIST = 50
STALE_DISTANCE = 1500
# How far past a service day's start its runs' positions are read: trips start up to about 26.6 h in.
WINDOW = timedelta(hours=30)
# The watcher's first sweep. A stop event before it, or before its pid's first successful fetch, is backfilled.
WATCHER_FIRST_SWEEP = datetime(2026, 12, 15, 2, 20)

type PatternKey = tuple[int, datetime]  # (pid, version first_seen)

POSITIONS = """
    SELECT vid, stst, tmstmp, pid, pdist, version_first_seen, lat, lon FROM position_version
    WHERE tmstmp >= %s AND tmstmp < %s AND stsd = %s AND stst IS NOT NULL
    ORDER BY vid, stst, tmstmp
"""
STOPS = (
    "SELECT pid, first_seen, seq, stpid, pdist, lat, lon FROM pattern_point WHERE typ = 'S' "
    "ORDER BY pid, first_seen, seq"
)
# Every getpatterns request that got no error, with the pids it asked for. Its body says which it holds.
FETCHES = """
    SELECT request_start_time, poll_id, request_number, params->>'pid' FROM request_log
    WHERE call = 'getpatterns' AND error IS NULL ORDER BY request_start_time
"""
BODY = "SELECT body FROM raw_body WHERE poll_id = %s AND request_number = %s"
BODIES_BETWEEN = """
    SELECT r.poll_id, r.request_number, b.body FROM request_log r JOIN raw_body b USING (poll_id, request_number)
    WHERE r.call = 'getpatterns' AND r.error IS NULL AND r.request_start_time BETWEEN %s AND %s
"""
DELETE_DAY = "DELETE FROM arrivals WHERE stsd = %s"
COPY_ROWS = """
    COPY arrivals (stsd, vid, stst, stpid, visit, pid, version_first_seen, seq, arrived_at, departed_at, bracket_s,
                   pattern_gap_s, pattern_backfilled) FROM STDIN
"""


@dataclass(frozen=True, kw_only=True)
class Ping:
    """One position of a run: when, on which pattern version (None in a gap between versions), how far along, where."""

    tmstmp: datetime
    pid: int
    version: datetime | None
    pdist: float
    lat: float
    lon: float


@dataclass(frozen=True, kw_only=True)
class Stop:
    """One stop of a pattern version, in `seq` order."""

    seq: int
    stpid: str
    pdist: float
    lat: float
    lon: float


@dataclass(frozen=True, kw_only=True)
class StopEvent:
    """One bus departing one stop on its run, from its pings alone."""

    pid: int
    version: datetime
    seq: int
    stpid: str
    visit: int
    arrived_at: datetime | None
    departed_at: datetime
    bracket_s: float


@dataclass(frozen=True, kw_only=True)
class Kept:
    """A ping cleaning kept: its time, and its distance along the run in feet."""

    tmstmp: datetime
    along: float


@dataclass(frozen=True, kw_only=True)
class Segment:
    """A stretch of a run on one pattern version: its stops `first` to `end` (exclusive), placed at `offset` + pdist."""

    key: PatternKey
    offset: float
    first: int
    end: int


@dataclass(frozen=True, kw_only=True)
class Track:
    """Kept pings whose distances run on from one to the next, and the pattern segments they cover, in order."""

    kept: tuple[Kept, ...]
    segments: tuple[Segment, ...]


def keeps(last: Kept, *, tmstmp: datetime, along: float) -> bool:
    """True when a ping at `along` feet, `tmstmp`, neither goes back past `last` nor implies more than 70 mph."""
    if along < last.along:
        return False
    return (along - last.along) / (tmstmp - last.tmstmp).total_seconds() <= MAX_SPEED


def find_join(
    old: Sequence[Stop], new: Sequence[Stop], *, from_index: int, after: float, before: float
) -> tuple[int, int] | None:
    """The stop on both patterns between two pings: (its index on `old`, its index on `new`), or None.

    It's the first stop on `old`, from `from_index`, at or past `after` (the last kept ping's pdist on `old`)
    that is also on `new` at or before `before` (the next ping's pdist on `new`).
    """
    for i in range(from_index, len(old)):
        if old[i].pdist < after:
            continue
        for j, stop in enumerate(new):
            if stop.stpid == old[i].stpid and stop.pdist <= before:
                return i, j
    return None


def feet_apart(a: Ping, lat: float, lon: float) -> float:
    """The distance in feet from a ping to a point, flat: the points are at most a few miles apart."""
    north = (lat - a.lat) * FEET_PER_DEGREE
    east = (lon - a.lon) * FEET_PER_DEGREE * math.cos(math.radians(a.lat))
    return math.hypot(north, east)


def placed(pings: Iterable[Ping], patterns: Mapping[PatternKey, Sequence[Stop]]) -> list[Ping]:
    """A run's pings that are where their `pdist` says: versionless and misplaced pings set aside (see the module
    docstring)."""
    kept: list[Ping] = []
    frozen: Ping | None = None  # The last ping before a stale one, while the pings after it stay stale.
    for ping in pings:
        if ping.version is None or (ping.pid, ping.version) not in patterns:
            continue
        first = patterns[(ping.pid, ping.version)][0]
        if ping.pdist <= first.pdist:
            frozen = None
            if feet_apart(ping, first.lat, first.lon) <= START_RADIUS:
                kept.append(ping)
            continue
        if frozen is not None and stale(frozen, ping):
            continue
        frozen = None
        last = kept[-1] if kept else None
        if last is not None and ping.tmstmp - last.tmstmp >= STALE_GAP and stale(last, ping):
            frozen = last
            continue
        kept.append(ping)
    return kept


def stale(last: Ping, ping: Ping) -> bool:
    """True when `ping`, on `last`'s pattern version, has `last`'s pdist but has moved away from it."""
    return (
        (ping.pid, ping.version) == (last.pid, last.version)
        and abs(ping.pdist - last.pdist) <= STALE_PDIST
        and feet_apart(ping, last.lat, last.lon) > STALE_DISTANCE
    )


def first_stop_start(pings: Sequence[Ping], patterns: Mapping[PatternKey, Sequence[Stop]]) -> int:
    """The index of the run's last ping at or before its first stop, before it first goes past its second stop,
    on its first pattern version; 0 when it has none."""
    if not pings or pings[0].version is None:
        return 0
    key = (pings[0].pid, pings[0].version)
    stops = patterns[key]
    if len(stops) < 2:
        return 0
    last = 0
    for i, ping in enumerate(pings):
        if (ping.pid, ping.version) != key:
            return 0
        if i and pings[i - 1].pdist <= stops[1].pdist < ping.pdist:
            return last
        if ping.pdist <= stops[0].pdist:
            last = i
    return 0


def trip_start(pings: Sequence[Ping], patterns: Mapping[PatternKey, Sequence[Stop]]) -> int:
    """The index of the ping the run's trip starts at, or 0 (see the module docstring)."""
    last: tuple[int, Ping] | None = None
    start, count = 0, 0
    for i, ping in enumerate(pings):
        if ping.version is None or (ping.pid, ping.version) not in patterns:
            continue
        key = (ping.pid, ping.version)
        if last is not None:
            j, previous = last
            if key != (previous.pid, previous.version) or ping.pdist < previous.pdist:
                count = 0
            elif not keeps(Kept(tmstmp=previous.tmstmp, along=previous.pdist), tmstmp=ping.tmstmp, along=ping.pdist):
                continue
            else:
                departed = sum(previous.pdist <= stop.pdist < ping.pdist for stop in patterns[key])
                if departed and count == 0:
                    start = j
                count += departed
                if count >= TRIP_START_STOPS:
                    return start
        last = (i, ping)
    return 0


def clean(pings: Iterable[Ping], patterns: Mapping[PatternKey, Sequence[Stop]]) -> list[Track]:
    """A run's pings, in time order, cleaned into tracks (see the module docstring)."""
    tracks: list[Track] = []
    kept: list[Kept] = []
    segments: list[Segment] = []
    for ping in pings:
        if ping.version is None or (ping.pid, ping.version) not in patterns:
            continue
        key = (ping.pid, ping.version)
        stops = patterns[key]
        if kept and key == segments[-1].key:
            along = segments[-1].offset + ping.pdist
            if keeps(kept[-1], tmstmp=ping.tmstmp, along=along):
                kept.append(Kept(tmstmp=ping.tmstmp, along=along))
            continue
        if kept:
            last = segments[-1]
            join = find_join(
                patterns[last.key], stops, from_index=last.first, after=kept[-1].along - last.offset, before=ping.pdist
            )
            if join is not None:
                old_index, new_index = join
                offset = last.offset + patterns[last.key][old_index].pdist - stops[new_index].pdist
                if keeps(kept[-1], tmstmp=ping.tmstmp, along=offset + ping.pdist):
                    segments[-1] = replace(last, end=old_index)
                    segments.append(Segment(key=key, offset=offset, first=new_index, end=len(stops)))
                    kept.append(Kept(tmstmp=ping.tmstmp, along=offset + ping.pdist))
                continue
            tracks.append(Track(kept=tuple(kept), segments=tuple(segments)))
        kept = [Kept(tmstmp=ping.tmstmp, along=ping.pdist)]
        segments = [Segment(key=key, offset=0.0, first=0, end=len(stops))]
    if kept:
        tracks.append(Track(kept=tuple(kept), segments=tuple(segments)))
    return tracks


def interpolate(before: Kept, after: Kept, along: float) -> datetime:
    """The time the bus was `along` feet, at constant speed between two kept pings with different distances."""
    share = (along - before.along) / (after.along - before.along)
    return before.tmstmp + share * (after.tmstmp - before.tmstmp)


def label_run(pings: Iterable[Ping], patterns: Mapping[PatternKey, Sequence[Stop]]) -> list[StopEvent]:
    """The stop events of one run, in the order the run walks its stops (see the module docstring)."""
    events: list[StopEvent] = []
    visits: Counter[str] = Counter()
    pings = placed(pings, patterns)
    start = max(trip_start(pings, patterns), first_stop_start(pings, patterns))
    for track in clean(pings[start:], patterns):
        alongs = [k.along for k in track.kept]
        for segment in track.segments:
            stops = patterns[segment.key]
            for stop in stops[segment.first : segment.end]:
                visits[stop.stpid] += 1
                along = segment.offset + stop.pdist
                d = bisect.bisect_right(alongs, along) - 1  # The last kept ping at or before the stop.
                if d < 0 or d + 1 >= len(alongs):
                    continue
                a = bisect.bisect_left(alongs, along)  # The first kept ping at or past the stop.
                departure = (track.kept[d], track.kept[d + 1])
                events.append(
                    StopEvent(
                        pid=segment.key[0],
                        version=segment.key[1],
                        seq=stop.seq,
                        stpid=stop.stpid,
                        visit=visits[stop.stpid],
                        arrived_at=interpolate(track.kept[a - 1], track.kept[a], along) if a >= 1 else None,
                        departed_at=interpolate(*departure, along),
                        bracket_s=(departure[1].tmstmp - departure[0].tmstmp).total_seconds(),
                    )
                )
    return events


class PatternFetches:
    """When each pid was fetched successfully: the request got no error and its body holds the pid's pattern.

    The requests come from `request_log`. A body is read and parsed the first time a lookup needs it.
    """

    def __init__(self, conn: psycopg.Connection) -> None:
        """Read every getpatterns request without an error, and which pids each asked for."""
        self.conn = conn
        self.holds: dict[tuple[object, int], frozenset[int]] = {}
        self.times: dict[int, list[datetime]] = {}
        self.keys: dict[int, list[tuple[object, int]]] = {}
        for started, poll_id, number, pids in conn.execute(FETCHES).fetchall():
            for pid in {int(p) for p in pids.split(",")}:
                self.times.setdefault(pid, []).append(started)
                self.keys.setdefault(pid, []).append((poll_id, number))

    def read_bodies(self, start: datetime, end: datetime) -> None:
        """Parse, in one query, every body a lookup between `start` and `end` is likely to need."""
        for poll_id, number, body in self.conn.execute(BODIES_BETWEEN, (start, end)).fetchall():
            self.holds[(poll_id, number)] = pids_held(body)

    def held(self, key: tuple[object, int]) -> frozenset[int]:
        """The pids whose pattern the request's body holds."""
        if key not in self.holds:
            row = self.conn.execute(BODY, key).fetchone()
            self.holds[key] = frozenset() if row is None else pids_held(row[0])
        return self.holds[key]

    def last_at_or_before(self, pid: int, at: datetime) -> datetime | None:
        """The pid's last successful fetch at or before `at`."""
        times, keys = self.times.get(pid, []), self.keys.get(pid, [])
        for i in range(bisect.bisect_right(times, at) - 1, -1, -1):
            if pid in self.held(keys[i]):
                return times[i]
        return None

    def first_after(self, pid: int, at: datetime) -> datetime | None:
        """The pid's first successful fetch after `at`."""
        times, keys = self.times.get(pid, []), self.keys.get(pid, [])
        for i in range(bisect.bisect_right(times, at), len(times)):
            if pid in self.held(keys[i]):
                return times[i]
        return None

    def first(self, pid: int) -> datetime | None:
        """The pid's first successful fetch."""
        return self.first_after(pid, datetime.min)

    def pattern_gap_s(self, pid: int, at: datetime) -> float | None:
        """The seconds between the fetches around `at`, or None when the pid has none before it or none after."""
        before, after = self.last_at_or_before(pid, at), self.first_after(pid, at)
        return None if before is None or after is None else (after - before).total_seconds()

    def backfilled(self, pid: int, at: datetime) -> bool:
        """True when `at` is before the later of the pid's first successful fetch and the watcher's first sweep."""
        first = self.first(pid)
        return first is None or at < max(first, WATCHER_FIRST_SWEEP)


def pids_held(body: bytes) -> frozenset[int]:
    """The pids of the patterns a getpatterns body holds, as the client parses them."""
    try:
        return frozenset(int(pid) for pid in parse_patterns(body).ids)
    except MalformedResponse:
        return frozenset()


def read_patterns(conn: psycopg.Connection) -> dict[PatternKey, tuple[Stop, ...]]:
    """Every stored pattern version's stops, in `seq` order."""
    rows = conn.execute(STOPS).fetchall()
    return {
        key: tuple(
            Stop(seq=seq, stpid=stpid, pdist=pdist, lat=lat, lon=lon) for _, _, seq, stpid, pdist, lat, lon in group
        )
        for key, group in itertools.groupby(rows, key=lambda row: (row[0], row[1]))
    }


@dataclass(frozen=True, kw_only=True)
class DayResult:
    """What one rebuild wrote: the runs read and the stop events stored."""

    runs: int
    rows: int


def rebuild_day(conn: psycopg.Connection, stsd: date) -> DayResult:
    """Label every run of service day `stsd` and replace that day in `arrivals`, in one transaction.

    The block commits only when no transaction is open on `conn`, so the connection is autocommit.
    """
    start = stop_time_utc(stsd, 0)
    positions = conn.execute(POSITIONS, (start, start + WINDOW, stsd)).fetchall()
    patterns = read_patterns(conn)
    fetches = PatternFetches(conn)
    fetches.read_bodies(start, start + WINDOW)
    rows = []
    runs = 0
    for (vid, stst), group in itertools.groupby(positions, key=lambda row: (row[0], row[1])):
        runs += 1
        pings = (
            Ping(tmstmp=t, pid=pid, version=version, pdist=pdist, lat=lat, lon=lon)
            for _, _, t, pid, pdist, version, lat, lon in group
        )
        rows += [
            (
                stsd,
                vid,
                stst,
                e.stpid,
                e.visit,
                e.pid,
                e.version,
                e.seq,
                e.arrived_at,
                e.departed_at,
                e.bracket_s,
                fetches.pattern_gap_s(e.pid, e.departed_at),
                fetches.backfilled(e.pid, e.departed_at),
            )
            for e in label_run(pings, patterns)
        ]
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute(DELETE_DAY, (stsd,))
        with cursor.copy(COPY_ROWS) as copy:
            for row in rows:
                copy.write_row(row)
    return DayResult(runs=runs, rows=len(rows))


def main(argv: Sequence[str] | None = None) -> int:
    """Rebuild each service day given, and return the exit status."""
    configure_logging()
    parser = argparse.ArgumentParser(description="Rebuild arrivals for service days (stsd).")
    parser.add_argument("days", nargs="+", type=date.fromisoformat, help="service days, YYYY-MM-DD")
    args = parser.parse_args(argv)
    try:
        if DATABASE_URL_VARIABLE not in os.environ:
            raise ConfigurationError(f"{DATABASE_URL_VARIABLE}: not set")
        with psycopg.connect(os.environ[DATABASE_URL_VARIABLE], autocommit=True) as conn:
            for day in args.days:
                started = time.monotonic()
                result = rebuild_day(conn, day)
                logger.info(
                    "arrivals %s: %d runs, %d rows, %.1f s", day, result.runs, result.rows, time.monotonic() - started
                )
    except ConfigurationError as error:
        logger.error("arrivals: configuration: %s", error)
        return 1
    except psycopg.Error as error:
        # The type only: a connection error's message can echo the connection string.
        logger.error("arrivals: Postgres failed: %s", type(error).__name__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
