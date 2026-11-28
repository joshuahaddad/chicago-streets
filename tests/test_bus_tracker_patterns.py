"""Tests for chicago_streets.ingest.bus_tracker.patterns: getpatterns records."""

import json

import pytest
from conftest import FIXTURES, JSON_NULL

from chicago_streets.ingest.bus_tracker.patterns import Pattern, PatternPoint, parse_patterns


def stop(seq, stpid, pdist, **overrides):
    """A stop point as CTA sends it: `pdist` a float, `stpid` text."""
    point = {
        "seq": seq,
        "lat": 41.9,
        "lon": -87.7,
        "typ": "S",
        "stpid": stpid,
        "stpnm": f"Stop {stpid}",
        "pdist": pdist,
    }
    point.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in point.items() if v is not None}


def waypoint(seq, **overrides):
    """A waypoint as CTA sends it: `pdist` always 0.0, and no `stpid` or `stpnm`."""
    point = {"seq": seq, "lat": 41.9, "lon": -87.699, "typ": "W", "pdist": 0.0}
    point.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in point.items() if v is not None}


def pattern(*points, **overrides):
    record = {"pid": 9001, "ln": 1500.0, "rtdir": "Eastbound", "pt": list(points) or [stop(1, "9101", 0.0)]}
    record.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in record.items() if v is not None}


def pattern_body(*patterns, errors=()):
    response = {}
    if patterns:
        response["ptr"] = list(patterns)
    if errors:
        response["error"] = list(errors)
    return json.dumps({"bustime-response": response}).encode()


def test_a_well_formed_pattern_parses_into_our_types():
    record = pattern(stop(1, "9101", 0.0), waypoint(2), stop(3, "9102", 720.0))
    result = parse_patterns(pattern_body(record))

    assert result.records == (
        Pattern(
            pid=9001,
            ln=1500.0,
            rtdir="Eastbound",
            dtrid=None,
            points=(
                PatternPoint(seq=1, typ="S", lat=41.9, lon=-87.7, stpid="9101", stpnm="Stop 9101", pdist=0.0),
                PatternPoint(seq=2, typ="W", lat=41.9, lon=-87.699, stpid=None, stpnm=None, pdist=None),
                PatternPoint(seq=3, typ="S", lat=41.9, lon=-87.7, stpid="9102", stpnm="Stop 9102", pdist=720.0),
            ),
            detour_points=(),
        ),
    )
    assert result.ids == ("9001",)
    assert result.dropped_ids == ()


def test_a_waypoints_pdist_is_none_because_cta_sends_zero_for_every_waypoint():
    (parsed,) = parse_patterns(pattern_body(pattern(stop(1, "9101", 0.0), waypoint(2, pdist=0.0)))).records

    assert parsed.points[1].pdist is None


def test_fractional_lengths_and_distances_are_kept():
    (parsed,) = parse_patterns(pattern_body(pattern(stop(1, "9101", 461.7126), ln=89371.52))).records

    assert (parsed.ln, parsed.points[0].pdist) == (89371.52, 461.7126)


def test_a_detour_pattern_keeps_its_id_and_the_original_path():
    record = pattern(stop(1, "9201", 0.0), dtrid="D-1", dtrpt=[stop(1, "9101", 0.0), waypoint(2)])
    (parsed,) = parse_patterns(pattern_body(record)).records

    assert parsed.dtrid == "D-1"
    assert [(p.seq, p.typ, p.stpid) for p in parsed.detour_points] == [(1, "S", "9101"), (2, "W", None)]


@pytest.mark.parametrize(
    "bad_point",
    [
        pytest.param(stop(2, "9102", 720.0, lat=None), id="a point with no lat"),
        pytest.param({**stop(2, "9102", 720.0), "seq": "two"}, id="a seq that won't convert"),
        pytest.param(stop(2, "9102", None), id="a stop with no pdist"),
        pytest.param(stop(2, JSON_NULL, 720.0), id="a stop whose stpid is null"),
        pytest.param(stop(2, "9102", 720.0, typ="X"), id="a typ that is neither stop nor waypoint"),
    ],
)
def test_one_malformed_point_drops_the_whole_pattern_under_its_pid(bad_point):
    good = pattern(stop(1, "9101", 0.0), pid=9001)
    bad = pattern(stop(1, "9101", 0.0), bad_point, pid=9002)
    result = parse_patterns(pattern_body(good, bad))

    assert [p.pid for p in result.records] == [9001]
    assert result.dropped_ids == ("9002",)


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"ln": None}, id="no length"),
        pytest.param({"ln": "long"}, id="a length that won't convert"),
        pytest.param({"pt": []}, id="no points"),
        pytest.param({"dtrpt": [stop(1, "9101", None)]}, id="a malformed point on the original path"),
    ],
)
def test_a_malformed_pattern_is_dropped_under_its_pid(bad):
    result = parse_patterns(pattern_body(pattern(pid=9002, **bad)))

    assert (result.records, result.dropped_ids) == ((), ("9002",))


def recorded(name):
    return parse_patterns((FIXTURES / f"{name}.json").read_bytes())


def test_a_recorded_call_mixes_a_pattern_and_a_pid_that_doesnt_exist():
    result = recorded("patterns_9001_99999999")

    (parsed,) = result.records
    assert [(p.typ, p.pdist) for p in parsed.points] == [
        ("S", 0.0),
        ("W", None),
        ("W", None),
        ("S", 720.0),
        ("W", None),
        ("S", 1500.0),
    ]
    assert [(e.about, e.msg) for e in result.errors] == [("99999999", "No data found for parameter")]


def test_a_recorded_detour_pattern_has_fractional_distances_and_its_original_path():
    (parsed,) = recorded("patterns_900002").records

    assert (parsed.pid, parsed.ln, parsed.dtrid) == (900002, 2210.75, "00000000-0000-4000-8000-000000000001")
    assert parsed.points[2].pdist == 1105.3756
    assert [p.seq for p in parsed.detour_points] == [1, 2, 3, 4]


def test_a_recorded_missing_pid_has_only_its_error():
    result = recorded("patterns_99999999")

    assert (result.records, result.dropped_ids) == ((), ())
    assert [(e.about, e.msg) for e in result.errors] == [("99999999", "No data found for parameter")]
