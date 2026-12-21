"""A run's departures as each new piece of data revealed them: note 0008's replay, as pure functions.

`labels.arrivals.label_run` gives a run's departures from all of its pings. Here the same labeller is given only
what was known at a time: the pings committed by then (`Committed.known_at`, the row's `inserted_at`), each on
the pattern version known by then (`version_at`). `known_events` is that for one time. `replay` steps through
every time an input of the run changed and gives a `Seen` for each departure that appeared, changed or
disappeared, so reading the newest `Seen` of each departure with `known_at` at or before t gives `known_events`
at t. Nothing here reads or writes a table.
"""

import bisect
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from chicago_streets.labels.arrivals import PatternKey, Ping, Stop, StopEvent, label_run


@dataclass(frozen=True, kw_only=True)
class Committed:
    """One position of a run, and when its row was committed: when we first knew it."""

    known_at: datetime
    tmstmp: datetime
    pid: int
    pdist: float
    lat: float
    lon: float


@dataclass(frozen=True, kw_only=True)
class Version:
    """One version of a pid's pattern: its first fetch, and the last fetch that still gave the same pattern."""

    first_seen: datetime
    last_seen: datetime


@dataclass(frozen=True, kw_only=True)
class Seen:
    """What became known at `known_at` about a run's departure from `stpid` on its `visit`: the departure, new or
    changed, or None when the run no longer has it."""

    known_at: datetime
    stpid: str
    visit: int
    event: StopEvent | None


def version_at(tmstmp: datetime, versions: Sequence[Version], at: datetime) -> datetime | None:
    """The `first_seen` of the version a ping at `tmstmp` is on, as known at `at`, or None when it has none.

    `versions` are one pid's, in `first_seen` order. Only those fetched by `at` are read. The ping is on the
    newest of them fetched at or before `tmstmp`. If a later one was also fetched by `at` and the ping is after
    this one's `last_seen`, the pattern changed somewhere between the two fetches and the ping has no version
    (note 0006's gap). Until that later fetch nothing shows a change, so `last_seen` isn't read: at `at` it was
    still moving.
    """
    known = versions[: bisect.bisect_right(versions, at, key=lambda v: v.first_seen)]
    i = bisect.bisect_right(known, tmstmp, key=lambda v: v.first_seen) - 1
    if i < 0 or (i + 1 < len(known) and tmstmp > known[i].last_seen):
        return None
    return known[i].first_seen


def known_events(
    pings: Iterable[Committed],
    versions: Mapping[int, Sequence[Version]],
    patterns: Mapping[PatternKey, Sequence[Stop]],
    *,
    at: datetime,
) -> list[StopEvent]:
    """One run's stop events as `label_run` gives them from what was known at `at`.

    `pings` are the run's, in any order. `versions` gives each pid's versions in `first_seen` order, and
    `patterns` each version's stops.
    """
    known = sorted((p for p in pings if p.known_at <= at), key=lambda p: p.tmstmp)
    placed = [
        Ping(tmstmp=p.tmstmp, pid=p.pid, version=version, pdist=p.pdist, lat=p.lat, lon=p.lon)
        for p in known
        if (version := version_at(p.tmstmp, versions.get(p.pid, ()), at)) is not None
    ]
    return label_run(placed, patterns)


def replay(
    pings: Iterable[Committed],
    versions: Mapping[int, Sequence[Version]],
    patterns: Mapping[PatternKey, Sequence[Stop]],
) -> list[Seen]:
    """Every change to one run's departures, in the order it became known.

    The run is labelled (`known_events`) at each time one of its inputs changed: a ping's commit, or a fetch of a
    new version of a pid it reported. A departure that is new or differs from the step before is a `Seen` at
    that time, one that is gone a `Seen` with no event, and one that is unchanged is nothing.
    """
    pings = list(pings)
    if not pings:
        return []
    commits = {p.known_at for p in pings}
    fetches = {v.first_seen for pid in {p.pid for p in pings} for v in versions.get(pid, ())}
    seen: list[Seen] = []
    previous: dict[tuple[str, int], StopEvent] = {}
    for at in sorted(commits | {f for f in fetches if f > min(commits)}):
        current = {(e.stpid, e.visit): e for e in known_events(pings, versions, patterns, at=at)}
        seen += [
            Seen(known_at=at, stpid=stpid, visit=visit, event=event)
            for (stpid, visit), event in current.items()
            if previous.get((stpid, visit)) != event
        ]
        seen += [
            Seen(known_at=at, stpid=stpid, visit=visit, event=None)
            for stpid, visit in sorted(previous.keys() - current.keys())
        ]
        previous = current
    return seen
