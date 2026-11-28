"""Tests for chicago_streets.ingest.bus_tracker.parse: Bus Tracker JSON into typed records."""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from chicago_streets.errors import ChicagoStreetsError
from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.parse import ErrorEntry, Prediction, Vehicle, parse_predictions, parse_vehicles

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


def tmstmp_at(local, polled_at):
    (parsed,) = parse_vehicles(body(vehicle(tmstmp=local)), polled_at=polled_at).records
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
    result = parse_vehicles(records, polled_at=POLLED_AT)

    assert [v.vid for v in result.records] == ["1", "3"]
    assert result.dropped_ids == ("36",)


def test_every_vehicle_dropped_is_told_apart_from_none_sent():
    # A format change drops everything; at 2am nothing is sent. Only `dropped_ids` tells them apart.
    all_bad = parse_vehicles(body(vehicle(tmstmp="bad"), vehicle(tmstmp="bad")), polled_at=POLLED_AT)
    none_sent = parse_vehicles(body(), polled_at=POLLED_AT)

    assert (all_bad.records, all_bad.dropped_ids) == ((), ("22", "22"))
    assert (none_sent.records, none_sent.dropped_ids) == ((), ())


def test_a_dropped_record_whose_route_cant_be_read_names_no_route():
    result = parse_vehicles(body(vehicle(rt=JSON_NULL)), polled_at=POLLED_AT)

    assert result.dropped_ids == (None,)


def test_intentional_nulls_and_a_missing_dly():
    result = parse_vehicles(body(vehicle(psgld="N/A", dly=None)), polled_at=POLLED_AT)

    (parsed,) = result.records
    assert parsed.psgld is None
    assert parsed.dly is False


def test_error_entries_come_back_beside_the_vehicles():
    no_data = {"rt": "8", "msg": "No data found for parameter(s)"}
    result = parse_vehicles(body(vehicle(rt="22"), errors=[no_data]), polled_at=POLLED_AT)

    assert [v.rt for v in result.records] == ["22"]
    assert result.errors == (ErrorEntry(msg="No data found for parameter(s)", about="8"),)


def test_an_error_about_the_whole_request_names_no_route():
    result = parse_vehicles(body(errors=[{"msg": "Invalid API access key supplied"}]), polled_at=POLLED_AT)

    assert result.errors == (ErrorEntry(msg="Invalid API access key supplied", about=None),)
    assert result.records == ()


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
        parse_vehicles(raw, polled_at=POLLED_AT)


def test_malformed_response_shares_the_package_base_class():
    assert issubclass(MalformedResponse, ChicagoStreetsError)


def test_a_vehicle_entry_that_isnt_an_object_is_dropped_with_no_route():
    raw = json.dumps({"bustime-response": {"vehicle": ["not a vehicle"]}}).encode()

    assert parse_vehicles(raw, polled_at=POLLED_AT).dropped_ids == (None,)


# --- Recorded responses (tests/fixtures/bus_tracker/README.md) ---

FIXTURES = Path(__file__).parent / "fixtures" / "bus_tracker"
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


# --- getpredictions ---


def prediction(**overrides):
    """One prediction as CTA sends it with unixTime=true: times as millisecond strings, as recorded 2026-11-28."""
    record = {
        "tmstmp": "1795891271000",  # 2026-11-28 18:41:11 UTC
        "typ": "A",
        "stpnm": "Example & First",
        "stpid": "9101",
        "vid": "9001",
        "dstp": 300,
        "rt": "22",
        "rtdd": "22",
        "rtdir": "Southbound",
        "des": "Example Terminal",
        "prdtm": "1795891310000",  # 2026-11-28 18:41:50 UTC
        "tablockid": "22 -901",
        "tatripid": "100001",
        "origtatripno": "200001",
        "dly": False,
        "dyn": 0,
        "prdctdn": "DUE",
        "zone": "",
        "psgld": "",
        "stst": 40001,
        "stsd": "2026-11-28",
        "flagstop": 0,
    }
    record.update(overrides)
    return {k: (None if v is JSON_NULL else v) for k, v in record.items() if v is not None}


def prediction_body(*predictions, errors=()):
    response = {}
    if predictions:
        response["prd"] = list(predictions)
    if errors:
        response["error"] = list(errors)
    return json.dumps({"bustime-response": response}).encode()


def test_a_well_formed_prediction_parses_into_our_types():
    result = parse_predictions(prediction_body(prediction()), by="stpid")

    assert result.records == (
        Prediction(
            tmstmp=datetime(2026, 11, 28, 18, 41, 11),
            typ="A",
            stpnm="Example & First",
            stpid="9101",
            vid="9001",
            dstp=300,
            rt="22",
            rtdd="22",
            rtdir="Southbound",
            des="Example Terminal",
            prdtm=datetime(2026, 11, 28, 18, 41, 50),
            tablockid="22 -901",
            tatripid="100001",
            origtatripno="200001",
            dly=False,
            dyn=0,
            prdctdn="DUE",
            zone=None,
            psgld=None,
            gtfsseq=None,
            nbus=None,
            stst=40001,
            stsd=date(2026, 11, 28),
            flagstop=0,
        ),
    )
    assert result.dropped_ids == ()
    assert result.errors == ()


def test_prediction_times_keep_their_milliseconds_as_naive_utc():
    (parsed,) = parse_predictions(prediction_body(prediction(prdtm="1795891310250")), by="stpid").records

    assert parsed.prdtm == datetime(2026, 11, 28, 18, 41, 50, 250000)
    assert parsed.prdtm.tzinfo is None


def test_a_passenger_load_of_n_a_is_none_as_for_vehicles():
    (parsed,) = parse_predictions(prediction_body(prediction(psgld="N/A")), by="stpid").records

    assert parsed.psgld is None


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param({"prdtm": None}, id="a required field missing"),
        pytest.param({"prdtm": "20261128 12:41:50"}, id="a local time, not unix milliseconds"),
        pytest.param({"dstp": "far"}, id="a number that won't convert"),
        pytest.param({"dly": "false"}, id="a dly that isn't a boolean"),
        pytest.param({"prdctdn": JSON_NULL}, id="a JSON null in a text field"),
    ],
)
@pytest.mark.parametrize("by", ["stpid", "vid"])
def test_a_malformed_prediction_is_dropped_under_the_id_the_call_asked_by(bad, by):
    records = prediction_body(prediction(), prediction(stpid="9102", vid="9002", **bad), prediction())
    result = parse_predictions(records, by=by)

    assert len(result.records) == 2
    assert result.dropped_ids == ({"stpid": "9102", "vid": "9002"}[by],)


def test_a_dropped_prediction_whose_id_cant_be_read_names_none():
    result = parse_predictions(prediction_body(prediction(stpid=JSON_NULL, prdtm=None)), by="stpid")

    assert result.dropped_ids == (None,)


@pytest.mark.parametrize(("by", "about"), [("stpid", "999999"), ("vid", None)])
def test_an_error_is_about_the_id_named_by_the_field_the_call_asked_by(by, about):
    errors = [{"stpid": "999999", "msg": "No data found for parameter"}]
    result = parse_predictions(prediction_body(errors=errors), by=by)

    assert result.errors == (ErrorEntry(msg="No data found for parameter", about=about),)


def test_each_record_is_counted_under_the_id_the_call_asked_by():
    two_stops = prediction_body(prediction(stpid="9101", vid="9001"), prediction(stpid="9102", vid="9001"))

    assert parse_predictions(two_stops, by="stpid").ids == ("9101", "9102")
    assert parse_predictions(two_stops, by="vid").ids == ("9001", "9001")
    assert parse_vehicles(body(vehicle(rt="22"), vehicle(rt="X9")), polled_at=POLLED_AT).ids == ("22", "X9")


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param(b"<html>502 Bad Gateway</html>", id="not JSON"),
        pytest.param(prediction_body(errors=[{"stpid": "9101"}]), id="an error entry with no msg"),
    ],
)
def test_a_predictions_body_that_isnt_a_bus_tracker_response_is_malformed(raw):
    with pytest.raises(MalformedResponse):
        parse_predictions(raw, by="stpid")


def recorded_predictions(name, by):
    return parse_predictions((FIXTURES / f"{name}.json").read_bytes(), by=by)


def test_a_recorded_stop_call_mixes_predictions_and_a_missing_stop():
    result = recorded_predictions("predictions_9101_999999", by="stpid")

    assert [(p.stpid, p.prdctdn) for p in result.records] == [("9101", "DUE"), ("9101", "11")]
    assert {(p.psgld, p.zone, p.gtfsseq, p.nbus) for p in result.records} == {(None, None, None, None)}
    assert [(e.about, e.msg) for e in result.errors] == [("999999", "No data found for parameter")]


def test_a_recorded_vehicle_call_has_a_prediction_for_each_coming_stop():
    result = recorded_predictions("predictions_vid_9001_99999", by="vid")

    assert [p.stpid for p in result.records] == ["9101", "9102", "9103"]
    assert [(e.about, e.msg) for e in result.errors] == [("99999", "No data found for parameter")]


def test_a_recorded_missing_stop_has_only_its_error():
    result = recorded_predictions("predictions_999999", by="stpid")

    assert (result.records, result.dropped_ids) == ((), ())
    assert [(e.about, e.msg) for e in result.errors] == [("999999", "No data found for parameter")]
