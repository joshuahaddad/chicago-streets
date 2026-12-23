"""Turning DataFrames into answers: JSON rows for small ones, an Arrow IPC stream for large ones.

Times are epoch milliseconds in both. In Arrow they are Float64, so the browser gets a plain number and not a
BigInt; whole numbers are at most 32 bits for the same reason, and strings are dictionaries.
"""

from typing import Any

import polars as pl
import polars.selectors as cs
import pyarrow as pa
from fastapi import Response

ARROW_TYPE = "application/vnd.apache.arrow.stream"


def json_rows(frame: pl.DataFrame) -> list[dict[str, Any]]:
    """`frame`'s rows as JSON objects: times in epoch milliseconds, dates as 2026-12-17, NaN as null."""
    return frame.with_columns(
        cs.datetime().dt.epoch("ms"), cs.date().dt.to_string("%Y-%m-%d"), cs.float().fill_nan(None)
    ).to_dicts()


def arrow_response(frame: pl.DataFrame) -> Response:
    """`frame` as an Arrow IPC stream, in types every Arrow reader in a browser knows."""
    plain = frame.with_columns(
        cs.datetime().dt.epoch("ms").cast(pl.Float64),
        cs.date().dt.to_string("%Y-%m-%d"),
        (cs.integer() - cs.by_dtype(pl.Int32)).cast(pl.Int32),
    )
    table = plain.to_arrow(compat_level=pl.CompatLevel.oldest())
    text = pa.dictionary(pa.int32(), pa.string())
    fields = [pa.field(f.name, text if pa.types.is_large_string(f.type) else f.type) for f in table.schema]
    # One batch, so a column is one typed array in the browser and a dictionary is sent once.
    table = table.cast(pa.schema(fields)).unify_dictionaries().combine_chunks()
    sink = pa.BufferOutputStream()
    with pa.ipc.new_stream(sink, table.schema) as writer:
        writer.write_table(table)
    return Response(content=sink.getvalue().to_pybytes(), media_type=ARROW_TYPE)
