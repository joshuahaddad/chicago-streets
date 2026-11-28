"""Tests for chicago_streets.ingest.bus_tracker.predictions: getpredictions records."""

from datetime import date, datetime

import pytest
from conftest import FIXTURES, JSON_NULL, prediction, prediction_body

from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.predictions import Prediction, parse_predictions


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
