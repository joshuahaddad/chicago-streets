"""The shape every Bus Tracker response shares: a `bustime-response` with a list of records and `error` entries.

`Parsed.from_body` reads one body the same way for every call: it keeps the records that parse,
drops and counts the rest, and reads each record and error against the one ID the call asked by
(`rt`, `stpid` or `vid`). Each endpoint's module names its list, its ID and its record type.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from chicago_streets.ingest.bus_tracker.errors import MalformedResponse
from chicago_streets.ingest.bus_tracker.fields import field_id
from chicago_streets.ingest.utils import text


def bustime_response(body: bytes) -> dict[str, Any]:
    """The `bustime-response` object of a body. Raises MalformedResponse when there isn't one."""
    try:
        response = json.loads(body)["bustime-response"]
    except (ValueError, KeyError, TypeError) as error:
        raise MalformedResponse(f"body: not a bus tracker response ({type(error).__name__})") from error
    if not isinstance(response, dict):
        raise MalformedResponse("bustime-response: not an object")
    return response


@dataclass(frozen=True, kw_only=True)
class ErrorEntry:
    """One `error` entry in a response. `about` is the ID it names, `None` when it is about the whole request."""

    msg: str
    about: str | None

    @classmethod
    def from_record(cls, record: dict[str, Any], *, by: str) -> "ErrorEntry":
        """One error entry, about the ID in field `by`. Raises KeyError or ValueError when it has no message."""
        return cls(msg=text(record, "msg"), about=field_id(record, by))


@dataclass(frozen=True, kw_only=True)
class Parsed[R]:
    """What one response body holds once parsed: the records kept, the IDs they count under, the drops, the errors.

    Each call asks by one ID field (`by`): `ids[i]` is that field of `records[i]`, `dropped_ids` has it for
    each malformed record dropped, or `None` when even that couldn't be read, and each error's `about`
    is read from it. The errors are reported as sent: what each one means (empty, retry, raise) is the
    client's decision.
    """

    records: tuple[R, ...]
    ids: tuple[str, ...]
    dropped_ids: tuple[str | None, ...]
    errors: tuple[ErrorEntry, ...]

    @classmethod
    def from_body(cls, body: bytes, *, entries: str, by: str, parse: Callable[[dict[str, Any]], R]) -> "Parsed[R]":
        """The records in one response body, with malformed records dropped and counted.

        An error entry with no message makes the whole body malformed, not dropped: a dropped error
        could be the daily limit.

        Args:
            entries: the list of records in `bustime-response`, such as `vehicle` or `prd`.
            by: the ID field the call asked by.
            parse: one record's `from_record`.

        Raises:
            MalformedResponse: the body isn't a Bus Tracker response, or an error entry has no message.
        """
        response = bustime_response(body)
        records: list[R] = []
        ids: list[str] = []
        dropped_ids: list[str | None] = []
        for record in response.get(entries, []):
            try:
                records.append(parse(record))
            except (KeyError, ValueError, TypeError, AttributeError):
                # Malformed data is never stored; the drops are what tell "all dropped" from "none sent".
                dropped_ids.append(field_id(record, by))
            else:
                ids.append(str(record[by]))  # Present: every record type requires its call's ID field.
        try:
            errors = tuple(ErrorEntry.from_record(entry, by=by) for entry in response.get("error", []))
        except (KeyError, ValueError, TypeError, AttributeError) as error:
            raise MalformedResponse(f"error: an entry with no msg ({type(error).__name__})") from error
        return cls(records=tuple(records), ids=tuple(ids), dropped_ids=tuple(dropped_ids), errors=errors)
