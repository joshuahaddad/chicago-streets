"""`getpredictions`: the prediction record, the body asked by stop or vehicle, and what the client returns.

The call passes `unixTime=true`, so times are UTC milliseconds and a future `prdtm` needs no rule for
the repeated hour. Where CTA's predictions differ from the guide, the parser follows what CTA sends:
`psgld` is blank, not "N/A", `prdctdn` is text (minutes, or "DUE"), and `gtfsseq` and `nbus` are not
sent (tests/fixtures/bus_tracker/README.md).
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from chicago_streets.ingest.bus_tracker.fields import blank_or_na, delayed, from_unix_ms
from chicago_streets.ingest.bus_tracker.records import RequestRecord
from chicago_streets.ingest.bus_tracker.response import Parsed
from chicago_streets.ingest.utils import optional_int, text

PredictionKey = Literal["stpid", "vid"]


@dataclass(frozen=True, kw_only=True)
class Prediction:
    """One prediction from `getpredictions`. Fields are as in the v3 guide's prediction schema (p.28).

    `prdctdn` is kept although it is `prdtm` less `tmstmp` in minutes: it can rebuild either if one is lost.
    """

    tmstmp: datetime
    typ: str
    stpnm: str
    stpid: str
    vid: str
    dstp: int
    rt: str
    rtdd: str
    rtdir: str
    des: str
    prdtm: datetime
    tablockid: str
    tatripid: str
    origtatripno: str
    dly: bool
    dyn: int
    prdctdn: str
    zone: str | None
    psgld: str | None
    gtfsseq: int | None  # The schema requires it, but CTA sends none (tests/fixtures/bus_tracker).
    nbus: str | None
    stst: int | None
    stsd: date | None
    flagstop: int

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> "Prediction":
        """One prediction record, from a call made with `unixTime=true`.

        Raises:
            KeyError, ValueError or TypeError: a required field is missing or malformed.
        """
        return cls(
            tmstmp=from_unix_ms(record["tmstmp"]),
            typ=text(record, "typ"),
            stpnm=text(record, "stpnm"),
            stpid=text(record, "stpid"),
            vid=text(record, "vid"),
            dstp=int(record["dstp"]),
            rt=text(record, "rt"),
            rtdd=text(record, "rtdd"),
            rtdir=text(record, "rtdir"),
            des=text(record, "des"),
            prdtm=from_unix_ms(record["prdtm"]),
            tablockid=text(record, "tablockid"),
            tatripid=text(record, "tatripid"),
            origtatripno=text(record, "origtatripno"),
            dly=delayed(record),
            dyn=int(record["dyn"]),
            prdctdn=text(record, "prdctdn"),
            zone=record["zone"] or None,
            psgld=blank_or_na(text(record, "psgld")),
            gtfsseq=optional_int(record, "gtfsseq"),
            nbus=record.get("nbus"),
            stst=optional_int(record, "stst"),
            stsd=date.fromisoformat(record["stsd"]) if "stsd" in record else None,
            flagstop=int(record["flagstop"]),
        )


def parse_predictions(body: bytes, *, by: PredictionKey) -> Parsed[Prediction]:
    """A `getpredictions` body, asked by stop (`stpid`) or by vehicle (`vid`), fetched with `unixTime=true`.

    Raises:
        MalformedResponse: the body isn't a Bus Tracker response.
    """
    return Parsed.from_body(body, entries="prd", by=by, parse=Prediction.from_record)


@dataclass(frozen=True, kw_only=True)
class PredictionsResult:
    """What one `get_predictions_by_stop` or `get_predictions_by_vehicle` call returns.

    `empty` and `failed` are stop IDs or vehicle IDs, whichever the call asked by; otherwise as `VehiclesResult`.
    """

    records: tuple[RequestRecord[Prediction], ...]
    predictions: tuple[Prediction, ...]
    dropped: int
    empty: tuple[str, ...]
    failed: tuple[str, ...]
