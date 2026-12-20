"""Per-bus features at a prediction time t, from inputs known at t: one function for training and serving.

The rules are design note 0007's. Every input is joined on when it became known: a ping on its `inserted_at`, a
pattern version on its `first_seen`, a schedule on its feed's `fetched_at`. `run_state` reads a run's pings known at
t and labels them with note 0005's `label_run`; `bus_ahead` picks the run ahead on the same pattern version; and
`bus_features` turns those, and the trip's schedule, into one row of the (run, t) grain. Each row carries
`inputs_known_at`, the latest available time among the inputs it read, which is never after t.

Nothing here reads a table or the clock, so serving calls it on what it reads from Postgres at t, and training on
what `chicago_streets.features.day` reads for a service day.
"""

import bisect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from chicago_streets.ingest.utils import CHICAGO
from chicago_streets.labels.arrivals import PatternKey, Ping, Stop, StopEvent, label_run, placed

# Past this age, the newest known ping gives no features and no row (note 0007): the service falls back to the
# schedule.
MAX_PING_AGE = timedelta(minutes=10)
# Recent speed is over the kept pings this far back from the newest one.
SPEED_WINDOW = timedelta(seconds=120)

type StopVisit = tuple[str, int]  # (stpid, visit), as `arrivals` and GTFS stop times both count visits.


@dataclass(frozen=True, kw_only=True)
class KnownPing:
    """A ping and when it became known: when the writer committed it to `positions`."""

    ping: Ping
    inserted_at: datetime


@dataclass(frozen=True, kw_only=True)
class RunState:
    """What is known of one run at t: its newest kept ping, its departures so far, and its recent speed.

    `known_at` is the latest available time among the inputs read: the pings' `inserted_at` and their pattern
    versions' `first_seen`.
    """

    vid: str
    latest: Ping
    events: tuple[StopEvent, ...]
    speed_fps: float | None
    known_at: datetime


@dataclass(frozen=True, kw_only=True)
class TripSchedule:
    """A matched trip's scheduled departures, from the feed in force at t, and when that feed was fetched."""

    feed_id: str
    fetched_at: datetime
    departures: Mapping[StopVisit, datetime]


@dataclass(frozen=True, kw_only=True)
class AheadDeparture:
    """The bus ahead's departure from one stop of our pattern version: the stop's `seq`, and seconds before t."""

    seq: int
    since_s: float


@dataclass(frozen=True, kw_only=True)
class GrainRow:
    """One (run, t) row: the features of bus `vid` on run (`stsd`, `stst`), known at t.

    The per-stop features (distance left, the bus ahead's time over the stretch to a stop) and the target come from
    joining this row with the run's stops ahead, on load (`chicago_streets.features.training`).
    """

    stsd: date
    vid: str
    stst: int
    t: datetime
    rt: str
    pid: int
    version_first_seen: datetime
    pdist: float
    ping_age_s: float
    speed_fps: float | None
    next_seq: int | None
    last_departed_seq: int | None
    since_last_departure_s: float | None
    schedule_deviation_s: float | None
    feed_id: str | None
    ahead_vid: str | None
    ahead_gap_ft: float | None
    ahead_ping_age_s: float | None
    ahead_since_next_stop_s: float | None
    ahead_departures: tuple[AheadDeparture, ...]
    minute_of_day: int
    day_of_week: int
    inputs_known_at: datetime


def known_at(pings: Iterable[KnownPing], t: datetime) -> list[KnownPing]:
    """The pings committed at or before t, in the order given."""
    return [p for p in pings if p.inserted_at <= t]


def recent_speed(kept: Sequence[Ping]) -> float | None:
    """Feet a second over the kept pings on the newest one's pattern version within `SPEED_WINDOW` of it.

    None when that leaves one ping, or no time between the first and the newest.
    """
    latest = kept[-1]
    first = latest
    for ping in reversed(kept):
        if ping.key != latest.key or latest.tmstmp - ping.tmstmp > SPEED_WINDOW:
            break
        first = ping
    seconds = (latest.tmstmp - first.tmstmp).total_seconds()
    return None if seconds <= 0 else (latest.pdist - first.pdist) / seconds


def run_state(
    vid: str, pings: Sequence[KnownPing], patterns: Mapping[PatternKey, Sequence[Stop]], t: datetime
) -> RunState | None:
    """The state of one run at t, from its pings known at t, in time order; None when there is none to give.

    That is when no ping is known, none is where its `pdist` says (`placed`), or the newest kept ping is more than
    `MAX_PING_AGE` old.
    """
    known = known_at(pings, t)
    kept = placed((k.ping for k in known), patterns)
    if not kept or t - kept[-1].tmstmp > MAX_PING_AGE:
        return None
    return RunState(
        vid=vid,
        latest=kept[-1],
        events=tuple(label_run((k.ping for k in known), patterns)),
        speed_fps=recent_speed(kept),
        known_at=max(max(k.inserted_at, k.ping.version) for k in known),
    )


def bus_ahead(own: RunState, others: Iterable[RunState]) -> RunState | None:
    """The run nearest ahead of `own` on its pattern version, by the newest kept ping's `pdist`; None if none is."""
    ahead = [s for s in others if s.latest.key == own.latest.key and s.latest.pdist > own.latest.pdist]
    return min(ahead, key=lambda s: s.latest.pdist, default=None)


def next_stop(stops: Sequence[Stop], pdist: float) -> Stop | None:
    """The first stop past `pdist` on a pattern version."""
    i = bisect.bisect_right([s.pdist for s in stops], pdist)
    return stops[i] if i < len(stops) else None


def seconds(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds()


def bus_features(
    *,
    stsd: date,
    stst: int,
    rt: str,
    t: datetime,
    own: RunState,
    ahead: RunState | None,
    stops: Sequence[Stop],
    schedule: TripSchedule | None,
) -> GrainRow:
    """The (run, t) row for `own`, given the bus ahead, its pattern version's stops and its trip's schedule."""
    latest = own.latest
    last = own.events[-1] if own.events else None
    upcoming = next_stop(stops, latest.pdist)
    deviation = None
    if last is not None and schedule is not None:
        scheduled = schedule.departures.get((last.stpid, last.visit))
        deviation = None if scheduled is None else seconds(last.departed_at, scheduled)
    ahead_departures = ()
    ahead_since_next = None
    known = [own.known_at]
    if ahead is not None:
        known.append(ahead.known_at)
        ahead_departures = tuple(
            AheadDeparture(seq=e.seq, since_s=seconds(t, e.departed_at))
            for e in ahead.events
            if (e.pid, e.version) == latest.key
        )
        if upcoming is not None:
            ahead_since_next = next((d.since_s for d in ahead_departures if d.seq == upcoming.seq), None)
    if schedule is not None:
        known.append(schedule.fetched_at)
    local = t.replace(tzinfo=UTC).astimezone(CHICAGO)
    return GrainRow(
        stsd=stsd,
        vid=own.vid,
        stst=stst,
        t=t,
        rt=rt,
        pid=latest.pid,
        version_first_seen=latest.version,
        pdist=latest.pdist,
        ping_age_s=seconds(t, latest.tmstmp),
        speed_fps=own.speed_fps,
        next_seq=None if upcoming is None else upcoming.seq,
        last_departed_seq=None if last is None else last.seq,
        since_last_departure_s=None if last is None else seconds(t, last.departed_at),
        schedule_deviation_s=deviation,
        feed_id=None if schedule is None else schedule.feed_id,
        ahead_vid=None if ahead is None else ahead.vid,
        ahead_gap_ft=None if ahead is None else ahead.latest.pdist - latest.pdist,
        ahead_ping_age_s=None if ahead is None else seconds(t, ahead.latest.tmstmp),
        ahead_since_next_stop_s=ahead_since_next,
        ahead_departures=ahead_departures,
        minute_of_day=local.hour * 60 + local.minute,
        day_of_week=local.weekday(),
        inputs_known_at=max(known),
    )
