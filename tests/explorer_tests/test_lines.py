"""Distances along a pattern's line, and how far a ping is from where its `pdist` says."""

import math

import numpy as np
import polars as pl
import pytest

from chicago_streets_explorer.lines import fill_pdist, fill_points, lines, place_errors
from explorer_tests.made_up import HOME, T0, V1, east

NAN = math.nan


def filled(pdists, feet, length=None):
    lon = np.array([east(f)[1] for f in feet])
    return fill_pdist(np.array(pdists), np.full(len(feet), HOME[0]), lon, length=length)


def test_a_waypoint_is_scaled_between_the_stops_beside_it():
    # The line is 1,000 ft where the stops say 1,100.
    assert filled([0, NAN, 1100], [0, 250, 1000]) == pytest.approx([0, 275, 1100])


def test_waypoints_outside_the_stops_run_from_zero_and_up_to_the_patterns_length():
    assert filled([NAN, NAN, 400, 900, NAN, NAN], [0, 100, 200, 700, 800, 900], 1300) == pytest.approx(
        [0, 200, 400, 900, 1100, 1300]
    )
    assert filled([0, 500, NAN], [0, 500, 620]) == pytest.approx([0, 500, 620])  # With no length, the line's own.


def points(*rows):
    schema = {"pid": pl.Int32, "version": pl.Datetime("us"), "seq": pl.Int32, "ln": pl.Float64, "pdist": pl.Float64}
    return pl.DataFrame(
        [
            {"pid": pid, "version": V1, "seq": n, "ln": 2000.0, "pdist": pdist, "lat": at[0], "lon": at[1]}
            for n, (pid, pdist, at) in enumerate(rows)
        ],
        schema={**schema, "lat": pl.Float64, "lon": pl.Float64},
    )


def test_place_error_is_the_distance_to_where_pdist_lies_on_the_pings_own_pattern():
    north = (HOME[0] + 300 / 364_000, HOME[1])
    by_version = lines(
        fill_points(points((1, 0.0, HOME), (1, 2000.0, east(2000)), (2, 0.0, north), (2, 2000.0, north)))
    )
    at = east(600)
    pings = pl.DataFrame(
        {
            "tmstmp": [T0] * 4,
            "pid": [1, 1, 2, 3],
            "version": [V1, V1, V1, None],
            "pdist": [600, 1000, 0, 0],
            "lat": [at[0], at[0], HOME[0], HOME[0]],
            "lon": [at[1], at[1], HOME[1], HOME[1]],
        },
        schema_overrides={"version": pl.Datetime("us")},
    )

    errors = place_errors(pings, by_version).to_list()

    assert errors[:3] == pytest.approx([0, 400, 300], abs=0.1)
    assert errors[3] is None
