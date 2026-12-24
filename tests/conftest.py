"""Shared test setup: paths, the Bus Tracker records and bodies and the GTFS feeds tests build, Postgres and Redis."""

import importlib
import json
import pkgutil
import uuid
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from redis.exceptions import OutOfMemoryError
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.redis import RedisContainer

from chicago_streets.contracts import contract_of
from chicago_streets.ingest.bus_tracker import cta_predictions
from chicago_streets.ingest.bus_tracker.records import RequestArgs, RequestRecord
from chicago_streets.ingest.bus_tracker.vehicles import parse_vehicles
from chicago_streets.ingest.bus_tracker.writer import PolledRequest

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "bus_tracker"

# The Postgres the design names (note 0004). Tests run against a real one, never a mock (#4).
POSTGRES_IMAGE = "postgres:18"
REDIS_IMAGE = "redis:8"

# Our own clock at the poll, in UTC. 20 November 2026 is CST, UTC-6.
POLLED_AT = datetime(2026, 11, 20, 14, 16, 0)

# An override of None removes a field; JSON_NULL sends it as a JSON null.
JSON_NULL = object()

# CTA's messages as it sends them, pinned here rather than read from the client.
NO_DATA = "No data found for parameter"  # As CTA sends it; the guide prints "parameter(s)".
SERVER_ERROR = "Internal server error - Unable to complete request at this time"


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


# The optional vehicle fields the default leaves out, so a vehicle built with these has no field None.
EVERY_FIELD = {
    "srvtmstmp": "20261120 08:15:31",
    "zone": "Z1",
    "stopid": "1234",
    "stopstatus": 1,
    "timepointid": 5,
    "sequence": 7,
    "gtfsseq": 8,
    "blk": 9,
}


def body(*vehicles, errors=()):
    response = {}
    if vehicles:
        response["vehicle"] = list(vehicles)
    if errors:
        response["error"] = list(errors)
    return json.dumps({"bustime-response": response}).encode()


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


def store_cta(conn, raw, *, started, call="getpredictions", error=None):
    """Store a request for buses 9001 and 99999 that got `raw`, started at `started`, as the predictions poller does."""
    record = RequestRecord(
        request=RequestArgs(call=call, params={"vid": "9001,99999"}),
        raw=raw,
        http_status=200,
        error=error,
        request_start_time=started,
        request_end_time=started + timedelta(seconds=1),
        parsed=(),
    )
    cta_predictions.write_request(conn, poll_id=uuid.uuid4(), request_number=1, record=record)


# A poll and a request to it, for the tests that store or stream one.
POLL = uuid.UUID("00000000-0000-5000-8000-000000000001")
ARGS = RequestArgs(call="getvehicles", params={"rt": "22", "format": "json", "tmres": "s"})


def polled(*vehicles, poll_id=POLL, request_number=1):
    """A request that got a body holding `vehicles`, with its record's rows parsed as the client parses them."""
    raw = body(*vehicles)
    return PolledRequest(
        poll_id=poll_id,
        request_number=request_number,
        record=RequestRecord(
            request=ARGS,
            raw=raw,
            http_status=200,
            error=None,
            request_start_time=POLLED_AT - timedelta(seconds=1),
            request_end_time=POLLED_AT,
            parsed=parse_vehicles(raw, polled_at=POLLED_AT).records,
        ),
    )


# A small GTFS feed in CTA's layout: one route, two trips, one past midnight. Every .txt file of CTA's feed, and the
# licence page that comes with it.
GTFS_FILES = {
    "agency.txt": "agency_id,agency_name,agency_url,agency_timezone,agency_lang,agency_phone,agency_fare_url\n"
    "50066,Chicago Transit Authority,http://transitchicago.com,America/Chicago,en,1-888-YOURCTA,\n",
    "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
    "68201,1,1,1,1,1,0,0,20261029,20261231\n",
    "calendar_dates.txt": "service_id,date,exception_type\n68201,20261126,2\n68201,20270102,1\n",
    "frequencies.txt": "trip_id,start_time,end_time,headway_secs\n",
    "routes.txt": "agency_id,route_id,route_short_name,route_long_name,route_type,route_url,route_color,"
    "route_text_color\n"
    "50066,22,22,Clark,3,http://www.transitchicago.com/bus/22/,565a5c,ffffff\n",
    "shapes.txt": "shape_id,shape_pt_lat,shape_pt_lon,shape_pt_sequence,shape_dist_traveled\n"
    "68205432,41.88,-87.63,1,0\n68205432,41.89,-87.63,2,3650\n",
    "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign,pickup_type,"
    "shape_dist_traveled\n"
    "6820000001,08:15:00,08:15:00,1001,1,Howard,0,0\n"
    "6820000001,08:21:30,08:21:30,1002,2,Howard,0,3650\n"
    "6820000002,25:20:00,25:20:00,1001,1,,0,0\n"
    "6820000002,25:30:00,25:30:00,1002,2,,0,3650\n",
    "stops.txt": "stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,location_type,parent_station,"
    "wheelchair_boarding\n"
    "1001,1001,Clark & Example,,41.88,-87.63,0,,1\n1002,1002,Clark & Second,,41.89,-87.63,0,,1\n",
    "transfers.txt": "from_stop_id,to_stop_id,transfer_type\n1001,1002,0\n",
    "trips.txt": "route_id,service_id,trip_id,direction_id,block_id,shape_id,direction,wheelchair_accessible,"
    "schd_trip_id\n"
    "22,68201,6820000001,0,682000000701,68205432,North,1,1\n"
    "22,68201,6820000002,0,682000000701,68205432,North,1,2\n",
    "developers_license_agreement.htm": "<html><body>Licence</body></html>\n",
}


def gtfs_zip(path, files=GTFS_FILES, **replace):
    """Write a feed zip at `path` holding `files`, with any file replaced by keyword (`stops_txt="..."`)."""
    contents = {**files, **{name.replace("_txt", ".txt"): text for name, text in replace.items()}}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in contents.items():
            archive.writestr(name, text)
    return path


def modules_in(package):
    """Every module in `package`, imported."""
    return [
        importlib.import_module(info.name) for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}.")
    ]


def contracted(modules):
    """Every function with a contract defined in `modules`: found and not listed, so a new one is tested unasked."""
    return [
        function
        for module in modules
        for function in vars(module).values()
        if callable(function) and contract_of(function) and function.__module__ == module.__name__
    ]


@pytest.fixture(scope="session")
def postgres():
    """One Postgres container for the whole run, started by testcontainers."""
    with PostgresContainer(POSTGRES_IMAGE, driver="psycopg") as container:
        yield container


@pytest.fixture
def database(postgres):
    """A database migrated to the latest revision, as a psycopg connection string. Emptied after the test."""
    config = Config(toml_file=str(REPO / "pyproject.toml"))
    config.set_main_option("sqlalchemy.url", postgres.get_connection_url())
    command.upgrade(config, "head")
    yield postgres.get_connection_url(driver=None)
    command.downgrade(config, "base")


@pytest.fixture(scope="session")
def redis_server():
    """One Redis container for the whole run, started by testcontainers."""
    with RedisContainer(REDIS_IMAGE) as container:
        yield container


@pytest.fixture
def redis(redis_server):
    """A client on an empty Redis. Emptied again after the test."""
    client = redis_server.get_client()
    client.flushall()
    yield client
    client.config_set("maxmemory", 0)  # A test that filled Redis (`fill`) leaves it capped.
    client.flushall()
    client.close()


def fill(redis, add_one):
    """Cap `redis` a few MB above what it holds, as compose.yaml caps it, and call `add_one` until it is full.

    Redis refuses a write once its memory is over the cap (`noeviction`, Redis's default), with an OOM error.
    Once it does, the cap is lowered by `FULL_BY`, so the memory Redis frees on its own (client buffers it
    shrinks) doesn't make room: only taking entries out does. Fill it with entries the size of a real one
    (`busy_request`): Redis's own bookkeeping grows by a few hundred KB while it warms up, which would
    hide small ones.
    """
    redis.config_set("maxmemory", redis.info("memory")["used_memory"] + 2 * 1024 * 1024)
    while True:
        try:
            add_one()
        except OutOfMemoryError:
            redis.config_set("maxmemory", redis.info("memory")["used_memory"] - FULL_BY)
            return


def busy_request(first_vid=8000):
    """A request holding 100 vehicles: about 90 KB on the stream, as a request on busy routes is."""
    return polled(*(vehicle(vid=str(first_vid + n)) for n in range(100)))


FULL_BY = 1024 * 1024  # Bytes a filled Redis stays over its cap: more than the client buffers it frees.
