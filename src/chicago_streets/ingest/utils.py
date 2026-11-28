"""Reading fields from a decoded JSON record, for any source in `ingest`.

Each function takes the record and a field name, and raises KeyError or ValueError when a required
field is missing or malformed, so a parser can drop and count the record.
"""

from typing import Any


def text(record: dict[str, Any], field: str) -> str:
    """A required field as text. A JSON null is malformed, not the string "None"."""
    value = record[field]
    if value is None:
        raise ValueError(f"{field}: null")
    return str(value)


def optional_int(record: dict[str, Any], field: str) -> int | None:
    """An optional integer field: `None` when absent."""
    return int(record[field]) if field in record else None
