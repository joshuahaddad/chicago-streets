"""Tests for chicago_streets.ingest.bus_tracker.parse: Bus Tracker JSON into typed records."""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from chicago_streets.errors import ChicagoStreetsError
from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.parse import ErrorEntry, Vehicle, VehicleParse

# Our own clock at the poll, in UTC. 20 November 2026 is CST, UTC-6.
POLLED_AT = datetime(2026, 11, 20, 14, 16, 0)

# An override of None removes a field; JSON_NULL sends it as a JSON null.
JSON_NULL = object()


def vehicle(**overrides):
    """One vehicle as the v3 JSON sends it (types as in the guide's example, p.12), with fields overridden."""
    record = {
        "vid": "8123",
        "tmstmp": "20261120 08:15:30",
        "lat": "41.88",
        "lon": "-87.63",
        "hdg": "358",
        "pid": 5432,
        "rt": "22",
        "des": "Howard",
        "pdist": 12400,
        "dly": False,
        "spd": 14,
        "tatripid": "1001",
        "tablockid": "22 -701",
        "origtatripno": "260001",
        "zone": "",
        "mode": 1,
        "psgld": "HALF_EMPTY",
        "stst": 29700,
        "stsd": "2026-11-20",
    }
    record.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in record.items() if v is not None}


def body(*vehicles, errors=()):
    response = {}
    if vehicles:
        response["vehicle"] = list(vehicles)
    if errors:
        response["error"] = list(errors)
    return json.dumps({"bustime-response": response}).encode()


def test_a_well_formed_vehicle_parses_into_our_types():
    result = VehicleParse.from_body(body(vehicle()), polled_at=POLLED_AT)

    assert result.vehicles == (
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
    assert result.dropped_routes == ()


def tmstmp_at(local, polled_at):
    (parsed,) = VehicleParse.from_body(body(vehicle(tmstmp=local)), polled_at=polled_at).vehicles
    return parsed.tmstmp


# 1 November 2026: clocks go back at 2:00 CDT, so 1:00-1:59 local happens twice.
# 01:30:15 is 06:30:15 UTC the first time (CDT) and 07:30:15 UTC the second (CST).


def test_a_repeated_hour_takes_the_later_reading_not_after_the_poll():
    assert tmstmp_at("20261101 01:30:15", datetime(2026, 11, 1, 7, 30, 40)) == datetime(2026, 11, 1, 7, 30, 15)


def test_a_repeated_hour_takes_the_first_reading_when_the_second_is_after_the_poll():
    assert tmstmp_at("20261101 01:30:15", datetime(2026, 11, 1, 7, 0, 0)) == datetime(2026, 11, 1, 6, 30, 15)


def test_a_repeated_hour_takes_the_first_reading_when_both_are_after_the_poll():
    assert tmstmp_at("20261101 01:30:15", datetime(2026, 11, 1, 6, 0, 0)) == datetime(2026, 11, 1, 6, 30, 15)


def test_a_time_skipped_in_march_is_read_as_standard_time():
    # 14 March 2027: clocks jump from 2:00 CST to 3:00 CDT, so 02:30 local never happens.
    # Read as CST (a clock that hadn't switched yet), it is 08:30 UTC.
    assert tmstmp_at("20270314 02:30:00", datetime(2027, 3, 14, 8, 31, 0)) == datetime(2027, 3, 14, 8, 30, 0)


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
    result = VehicleParse.from_body(records, polled_at=POLLED_AT)

    assert [v.vid for v in result.vehicles] == ["1", "3"]
    assert result.dropped_routes == ("36",)


def test_every_vehicle_dropped_is_told_apart_from_none_sent():
    # A format change drops everything; at 2am nothing is sent. Only `dropped_routes` tells them apart.
    all_bad = VehicleParse.from_body(body(vehicle(tmstmp="bad"), vehicle(tmstmp="bad")), polled_at=POLLED_AT)
    none_sent = VehicleParse.from_body(body(), polled_at=POLLED_AT)

    assert (all_bad.vehicles, all_bad.dropped_routes) == ((), ("22", "22"))
    assert (none_sent.vehicles, none_sent.dropped_routes) == ((), ())


def test_a_dropped_record_whose_route_cant_be_read_names_no_route():
    result = VehicleParse.from_body(body(vehicle(rt=JSON_NULL)), polled_at=POLLED_AT)

    assert result.dropped_routes == (None,)


def test_intentional_nulls_and_a_missing_dly():
    result = VehicleParse.from_body(body(vehicle(psgld="N/A", dly=None)), polled_at=POLLED_AT)

    (parsed,) = result.vehicles
    assert parsed.psgld is None
    assert parsed.dly is False


def test_error_entries_come_back_beside_the_vehicles():
    no_data = {"rt": "8", "msg": "No data found for parameter(s)"}
    result = VehicleParse.from_body(body(vehicle(rt="22"), errors=[no_data]), polled_at=POLLED_AT)

    assert [v.rt for v in result.vehicles] == ["22"]
    assert result.errors == (ErrorEntry(msg="No data found for parameter(s)", rt="8", vid=None),)


def test_an_error_about_the_whole_request_names_no_route():
    result = VehicleParse.from_body(body(errors=[{"msg": "Invalid API access key supplied"}]), polled_at=POLLED_AT)

    assert result.errors == (ErrorEntry(msg="Invalid API access key supplied", rt=None, vid=None),)
    assert result.vehicles == ()


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"<html>502 Bad Gateway</html>", id="not JSON"),
        pytest.param(b'{"something-else": {}}', id="no bustime-response"),
        pytest.param(b'{"bustime-response": []}', id="a bustime-response that isn't an object"),
        pytest.param(body(errors=[{"rt": "8"}]), id="an error entry with no msg"),
    ],
)
def test_a_body_that_isnt_a_bus_tracker_response_is_malformed(raw):
    with pytest.raises(MalformedResponse):
        VehicleParse.from_body(raw, polled_at=POLLED_AT)


def test_malformed_response_shares_the_package_base_class():
    assert issubclass(MalformedResponse, ChicagoStreetsError)


def test_a_vehicle_entry_that_isnt_an_object_is_dropped_with_no_route():
    raw = json.dumps({"bustime-response": {"vehicle": ["not a vehicle"]}}).encode()

    assert VehicleParse.from_body(raw, polled_at=POLLED_AT).dropped_routes == (None,)


# --- Recorded responses (tests/fixtures/bus_tracker/README.md) ---

FIXTURES = Path(__file__).parent / "fixtures" / "bus_tracker"
RECORDED_AT = datetime(2026, 11, 28, 18, 50, 0)  # Just after the recording, in UTC.


def recorded(name):
    return VehicleParse.from_body((FIXTURES / f"{name}.json").read_bytes(), polled_at=RECORDED_AT)


def test_a_recorded_route_parses_every_vehicle_although_cta_sends_no_spd():
    result = recorded("vehicles_22")

    assert len(result.vehicles) == 20
    assert result.dropped_routes == ()
    assert {v.spd for v in result.vehicles} == {None}
    assert {v.rt for v in result.vehicles} == {"22"}


def test_recorded_intentional_nulls_become_none():
    result = recorded("vehicles_22")

    assert {(v.psgld, v.zone) for v in result.vehicles} == {(None, None)}


def test_a_recorded_multi_route_call_mixes_vehicles_and_route_errors():
    result = recorded("vehicles_22_1_888")

    assert len(result.vehicles) == 20
    assert {(e.rt, e.msg) for e in result.errors} == {
        ("1", "No data found for parameter"),
        ("888", "No data found for parameter"),
    }
