"""What the labeller did with each ping of a run, found by calling its own functions.

`judge_run` takes a run through the steps of `labels.labeller.label_run`, one at a time, and gives each ping the
verdict of the step that removed it. Where one step has two reasons, the same function is called again on an input
that leaves only one of them possible. No rule or threshold is written here.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from chicago_streets.labels.labeller import (
    PatternKey,
    Ping,
    Stop,
    StopEvent,
    clean,
    first_stop_start,
    label_run,
    placed,
    trip_start,
)
from chicago_streets.labels.replay import Committed, Version, version_at

KEPT = "kept"
NO_PATTERN = "no_pattern"
OFF_START = "off_start"
STALE = "stale"
BEFORE_START = "before_start"
BACKWARD = "backward"
TOO_FAST = "too_fast"
VERDICTS = (KEPT, NO_PATTERN, OFF_START, STALE, BEFORE_START, BACKWARD, TOO_FAST)

# Long enough after a ping that no distance on a pattern is too fast.
MUCH_LATER = timedelta(days=365)
MPH = 3600 / 5280  # Feet a second to miles an hour.


@dataclass(frozen=True, kw_only=True)
class JudgedRun:
    """A run's pings judged, each list in the pings' order, and the departures the same input gives.

    `speeds` are in mph from the last kept ping, null for a ping that isn't kept or starts a track.
    `stops_expected` counts the stops of the pattern stretches the run was cleaned onto. A run with no kept ping
    has those of its last ping with a stored pattern, or None.
    """

    versions: list[datetime | None]
    verdicts: list[str]
    speeds: list[float | None]
    stops_expected: int | None
    events: list[StopEvent]


def judge_run(
    positions: Sequence[Committed],
    versions: Mapping[int, Sequence[Version]],
    patterns: Mapping[PatternKey, Sequence[Stop]],
) -> JudgedRun:
    """Every ping's version, verdict and speed, for one run's positions in time order.

    A ping's version is the one known once every version is: what the last step of the labels' replay used.
    """
    on_version = [version_at(p.tmstmp, versions.get(p.pid, ()), datetime.max) for p in positions]
    pings = [
        Ping(tmstmp=p.tmstmp, pid=p.pid, version=version, pdist=p.pdist, lat=p.lat, lon=p.lon)
        for p, version in zip(positions, on_version, strict=True)
        if version is not None
    ]
    verdicts = {p.tmstmp: NO_PATTERN for p in positions}
    speeds: dict[datetime, float] = {}

    in_place = placed(pings, patterns)
    in_place_times = {p.tmstmp for p in in_place}
    on_pattern = [p for p in pings if p.key in patterns]
    for ping in on_pattern:
        if ping.tmstmp not in in_place_times:
            # Alone, a ping has no earlier one to be stale against.
            verdicts[ping.tmstmp] = STALE if placed([ping], patterns) else OFF_START

    start = max(trip_start(in_place, patterns), first_stop_start(in_place, patterns))
    for ping in in_place[:start]:
        verdicts[ping.tmstmp] = BEFORE_START

    walked = in_place[start:]
    tracks = clean(walked, patterns)
    for track in tracks:
        verdicts[track.kept[0].tmstmp] = KEPT
        for last, kept in zip(track.kept, track.kept[1:], strict=False):
            verdicts[kept.tmstmp] = KEPT
            speeds[kept.tmstmp] = (kept.along - last.along) / (kept.tmstmp - last.tmstmp).total_seconds() * MPH

    kept_times = {kept.tmstmp for track in tracks for kept in track.kept}
    before: list[Ping] = []
    for ping in walked:
        if ping.tmstmp in kept_times:
            before.append(ping)
        else:
            verdicts[ping.tmstmp] = TOO_FAST if kept_if_later(before, ping, patterns) else BACKWARD

    if tracks:
        expected = sum(segment.end - segment.first for track in tracks for segment in track.segments)
    else:
        expected = len(patterns[on_pattern[-1].key]) if on_pattern else None
    return JudgedRun(
        versions=on_version,
        verdicts=[verdicts[p.tmstmp] for p in positions],
        speeds=[speeds.get(p.tmstmp) for p in positions],
        stops_expected=expected,
        events=label_run(pings, patterns),
    )


def kept_if_later(before: Sequence[Ping], ping: Ping, patterns: Mapping[PatternKey, Sequence[Stop]]) -> bool:
    """True when cleaning drops `ping` after the kept pings `before` only for its time: much later, it is kept."""
    later = replace(ping, tmstmp=ping.tmstmp + MUCH_LATER)
    return clean([*before, later], patterns)[-1].kept[-1].tmstmp == later.tmstmp
