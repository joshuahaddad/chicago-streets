"""Tests for chicago_streets.ingest.bus_tracker.vehicles: getvehicles records."""

import dataclasses
import json
from datetime import date, datetime

import pytest
from conftest import EVERY_FIELD, FIXTURES, JSON_NULL, POLLED_AT, body, vehicle

from chicago_streets.ingest.bus_tracker.vehicles import Vehicle, parse_vehicles


def test_a_well_formed_vehicle_parses_into_our_types():
    result = parse_vehicles(body(vehicle()), polled_at=POLLED_AT)

    assert result.records == (
        Vehicle(
            vid="8123",
            tmstmp=datetime(2026, 11, 20, 14, 15, 30),
            lat=41.88,
            lon=-87.63,
            hdg=358,
            pid=5432,
            rt="22",
            des="Howard",
            pdist=12400,
            dly=False,
            spd=14,
            tatripid="1001",
            tablockid="22 -701",
            origtatripno="260001",
            zone=None,
            mode=1,
            psgld="HALF_EMPTY",
            stopid=None,
            stopstatus=None,
            timepointid=None,
            sequence=None,
            gtfsseq=None,
            srvtmstmp=None,
            blk=None,
            stst=29700,
            stsd=date(2026, 11, 20),
        ),
    )
    assert result.dropped_ids == ()


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"lat": None}, id="a required field missing"),
        pytest.param({"lat": "north"}, id="a number that won't convert"),
        pytest.param({"tmstmp": "2026-11-20T08:15:30"}, id="a timestamp in another format"),
        pytest.param({"dly": "false"}, id="a dly that isn't a boolean"),
        pytest.param({"des": JSON_NULL}, id="a JSON null in a text field"),
    ],
)
def test_a_malformed_vehicle_is_dropped_and_counted_and_the_rest_kept(bad):
    records = body(vehicle(vid="1"), vehicle(vid="2", rt="36", **bad), vehicle(vid="3"))
    result = parse_vehicles(records, polled_at=POLLED_AT)

    assert [v.vid for v in result.records] == ["1", "3"]
    assert result.dropped_ids == ("36",)


def test_intentional_nulls_and_a_missing_dly():
    result = parse_vehicles(body(vehicle(psgld="N/A", dly=None)), polled_at=POLLED_AT)

    (parsed,) = result.records
    assert parsed.psgld is None
    assert parsed.dly is False


RECORDED_AT = datetime(2026, 11, 28, 18, 50, 0)  # Just after the recording, in UTC.


def recorded(name):
    return parse_vehicles((FIXTURES / f"{name}.json").read_bytes(), polled_at=RECORDED_AT)


def test_a_recorded_route_parses_every_vehicle_although_cta_sends_no_spd():
    result = recorded("vehicles_22")

    assert len(result.records) == 3
    assert result.dropped_ids == ()
    assert {v.spd for v in result.records} == {None}
    assert {v.rt for v in result.records} == {"22"}


def test_recorded_intentional_nulls_become_none():
    result = recorded("vehicles_22")

    assert {(v.psgld, v.zone) for v in result.records} == {(None, None)}


def test_a_recorded_multi_route_call_mixes_vehicles_and_route_errors():
    result = recorded("vehicles_22_1_888")

    assert len(result.records) == 3
    assert {(e.about, e.msg) for e in result.errors} == {
        ("1", "No data found for parameter"),
        ("888", "No data found for parameter"),
    }


def test_a_vehicle_stored_as_json_reads_back_unchanged():
    (stored,) = parse_vehicles(body(vehicle(**EVERY_FIELD)), polled_at=POLLED_AT).records
    assert [f.name for f in dataclasses.fields(stored) if getattr(stored, f.name) is None] == []

    as_json = json.loads(json.dumps(stored.to_json_stored()))

    assert Vehicle.from_json_stored(as_json) == stored
