"""The endpoints every view may use: days, routes, runs, patterns, the details panel and flags (DESIGN.md)."""

import time
from datetime import UTC, date, datetime
from typing import Annotated, Any

import polars as pl
from fastapi import APIRouter, Depends, HTTPException, Request

from chicago_streets_explorer.flags import Flag, FlagFile, NewFlag
from chicago_streets_explorer.responses import json_rows
from chicago_streets_explorer.store import NotExported, Store, StoreDep

router = APIRouter(prefix="/api")

# A departure interpolated across more than this is a weak label: two missed pings or more.
LONG_BRACKET_S = 120
# A pattern's median run time is over runs with at least this share of their stops labelled: a run seen for half of
# its trip would pull it down.
WHOLE_RUN = 0.9

type Json = dict[str, Any]


def route_order() -> tuple[pl.Expr, pl.Expr]:
    """Sorts routes as people read them: 9 before 10, X9 beside 9."""
    return pl.col("rt").str.extract(r"(\d+)").cast(pl.Int32), pl.col("rt")


def one(rows: list[Json], missing: str) -> Json:
    """The first row. Raises NotExported with `missing` when there is none."""
    if not rows:
        raise NotExported(missing)
    return rows[0]


def routes_by_pid(store: Store, day: date | None) -> pl.LazyFrame:
    """Each (`pid`, `rt`) that ran on `day`, or on any exported day, with its `runs`.

    A run on two routes doesn't say which is which, so it isn't counted.
    """
    return (
        store.scan_days("runs", None if day is None else [day])
        .filter(pl.col("rts").list.len() == 1)
        .select("rt", pl.col("pids").alias("pid"))
        .explode("pid")
        .group_by("rt", "pid")
        .agg(pl.len().alias("runs"))
    )


@router.get("/days")
def days(store: StoreDep) -> list[Json]:
    """Every finished day, newest first."""
    manifests = [store.manifest(day) for day in store.days()]
    return [
        {
            "day": m["day"],
            "runs": m["rows"]["runs"],
            "pings": m["rows"]["pings"],
            "labels": m["rows"]["labels"],
            "routes": m["routes"],
            "checks_ok": m["checks_ok"],
            "exported_at": m["exported_at"],
        }
        for m in manifests
    ]


@router.get("/days/{day}/routes")
def routes(day: date, store: StoreDep) -> list[Json]:
    """The day's routes, with their runs and the patterns they reported, busiest first."""
    by_pid = routes_by_pid(store, day).sort(pl.col("runs") * -1, "pid")
    found = (
        store.scan(day, "runs")
        .group_by("rt")
        .agg(pl.len().alias("runs"))
        .join(by_pid.group_by("rt", maintain_order=True).agg(pl.col("pid").alias("pids")), on="rt", how="left")
        .with_columns(pl.col("pids").fill_null([]))
        .sort(route_order())
    )
    return json_rows(found.collect())


@router.get("/days/{day}/runs")
def runs(
    day: date, store: StoreDep, rt: str | None = None, pid: int | None = None, vid: str | None = None
) -> list[Json]:
    """The day's runs on a route, a pattern, a vehicle, or all of those together."""
    wanted: list[pl.Expr] = []
    if rt is not None:
        wanted.append(pl.col("rts").list.contains(rt))
    if pid is not None:
        wanted.append(pl.col("pids").list.contains(pid))
    if vid is not None:
        wanted.append(pl.col("vid") == vid)
    if not wanted:
        raise HTTPException(422, "give at least one of rt, pid and vid")
    return json_rows(store.scan(day, "runs").filter(*wanted).collect())


@router.get("/patterns/{pid}")
def pattern(pid: int, store: StoreDep, version: int | None = None) -> Json:
    """A pattern version's points, `pdist` on every one. `version` is its epoch milliseconds, the newest by default."""
    versions = store.shared("pattern_versions").filter(pl.col("pid") == pid).sort("version").collect()
    if versions.is_empty():
        raise NotExported(f"pattern {pid} isn't stored")
    known = json_rows(versions)
    found = one([v for v in reversed(known) if version in (None, v["version"])], f"pattern {pid} has no such version")
    at = datetime.fromtimestamp(found["version"] / 1000, UTC).replace(tzinfo=None)
    points = (
        store.shared("pattern_points")
        .filter(pl.col("pid") == pid, pl.col("version") == pl.lit(at, dtype=pl.Datetime("ms")))
        .sort("seq")
        .select("seq", "typ", "stpid", "stpnm", "lat", "lon", "pdist")
    )
    return {
        "pid": pid,
        "version": found["version"],
        "versions": [v["version"] for v in known],
        "rtdir": found["rtdir"],
        "ln": found["ln"],
        "points": json_rows(points.collect()),
    }


@router.get("/details/run/{day}/{vid}/{stst}")
def run_details(day: date, vid: str, stst: int, store: StoreDep) -> Json:
    """The run's row, and the direction and end stops of the pattern versions it started and ended on."""
    this = (pl.col("vid") == vid, pl.col("stst") == stst)
    row = one(json_rows(store.scan(day, "runs").filter(*this).collect()), f"no run {day}/{vid}/{stst}")
    on = store.scan(day, "pings").filter(pl.col("rt").is_in(row["rts"]), *this).drop_nulls("version")
    ends = json_rows(on.sort("tmstmp").select("pid", "version").collect())
    if not ends:
        return {"day": str(day), **row, "rtdir": None, "first_stop": None, "last_stop": None}
    first, last = pattern(**ends[0], store=store), pattern(**ends[-1], store=store)
    return {
        "day": str(day),
        **row,
        "rtdir": first["rtdir"],
        "first_stop": [p["stpnm"] for p in first["points"] if p["typ"] == "S"][0],
        "last_stop": [p["stpnm"] for p in last["points"] if p["typ"] == "S"][-1],
    }


@router.get("/details/stop/{stpid}")
def stop_details(stpid: str, store: StoreDep, day: date | None = None) -> Json:
    """The stop, the patterns and routes through it, and its labels on `day` when one is given.

    Its patterns are those whose newest version has the stop, on the routes that ran them that day, or any day.
    """
    points = store.shared("pattern_points").filter(pl.col("stpid") == stpid)
    newest = store.shared("pattern_versions").sort("version").unique("pid", keep="last").select("pid", "version")
    place = one(
        json_rows(points.sort("version").select("stpid", "stpnm", "lat", "lon").tail(1).collect()), f"no stop {stpid}"
    )
    through = (
        newest.join(points.select("pid", "version").unique(), on=["pid", "version"])
        .join(routes_by_pid(store, day), on="pid")
        .select("pid", "rt")
        .sort(*route_order(), "pid")
        .collect()
    )
    figures: Json = {"labels": None, "median_delay_s": None, "long_bracket_share": None}
    if day is not None:
        labels = store.scan(day, "labels").filter(pl.col("stpid") == stpid, ~pl.col("withdrawn"))
        figures = json_rows(
            labels.select(
                pl.len().alias("labels"),
                pl.col("delay_s").median().alias("median_delay_s"),
                (pl.col("bracket_s") > LONG_BRACKET_S).mean().alias("long_bracket_share"),
            ).collect()
        )[0]
    return {
        **place,
        "patterns": through["pid"].unique(maintain_order=True).to_list(),
        "routes": through["rt"].unique(maintain_order=True).to_list(),
        "day": None if day is None else str(day),
        **figures,
    }


@router.get("/details/pattern/{pid}")
def pattern_details(pid: int, store: StoreDep, day: date | None = None) -> Json:
    """The pattern, the routes that ran it, and its runs on `day` when one is given.

    The version is the one most of that day's labels are on, or else the newest.
    """
    version = None
    if day is not None:
        on = store.scan(day, "labels").filter(pl.col("pid") == pid).group_by("version").len().sort("len", "version")
        version = on.select(pl.col("version").last().dt.epoch("ms")).collect().item()
    found = pattern(pid, store, version)
    stops = [p for p in found["points"] if p["typ"] == "S"]
    ran_on = routes_by_pid(store, day).filter(pl.col("pid") == pid).sort(route_order()).collect()
    figures: Json = {"runs": None, "median_run_time_s": None, "coverage": None}
    if day is not None:
        of_pattern = store.scan(day, "runs").filter(pl.col("pids").list.contains(pid)).collect()
        whole = of_pattern.filter(pl.col("stops_labelled") >= WHOLE_RUN * pl.col("stops_expected"))
        lengths = (
            store.scan(day, "labels")
            .filter(pl.col("rt").is_in(ran_on["rt"].implode()), ~pl.col("withdrawn"))
            .join(whole.lazy().select("vid", "stst"), on=["vid", "stst"], how="semi")
            .group_by("vid", "stst")
            .agg((pl.col("departed_at").max() - pl.col("departed_at").min()).dt.total_milliseconds().alias("ms"))
            .select(pl.col("ms").median() / 1000)
        )
        figures = {
            "runs": of_pattern.height,
            "median_run_time_s": lengths.collect().item(),
            "coverage": of_pattern.select(pl.col("stops_labelled").sum() / pl.col("stops_expected").sum())
            .fill_nan(None)
            .item(),
        }
    return {
        "pid": pid,
        "version": found["version"],
        "rt": ran_on["rt"].first() if ran_on.height else None,
        "routes": ran_on["rt"].to_list(),
        "rtdir": found["rtdir"],
        "stops": len(stops),
        "first_stop": stops[0]["stpnm"] if stops else None,
        "last_stop": stops[-1]["stpnm"] if stops else None,
        "ln": found["ln"],
        "day": None if day is None else str(day),
        **figures,
    }


def flag_file(request: Request) -> FlagFile:
    """The app's flags."""
    return request.app.state.flags


FlagsDep = Annotated[FlagFile, Depends(flag_file)]


@router.get("/flags")
def flags(stored: FlagsDep) -> list[Flag]:
    """Every flag, newest first."""
    return stored.all()


@router.post("/flags", status_code=201)
def add_flag(flag: NewFlag, stored: FlagsDep) -> Flag:
    """Store a flag."""
    return stored.add(flag, created_at=time.time_ns() // 1_000_000)


@router.delete("/flags/{flag_id}", status_code=204)
def delete_flag(flag_id: str, stored: FlagsDep) -> None:
    """Remove a flag."""
    if not stored.delete(flag_id):
        raise HTTPException(404, f"no flag {flag_id}")
