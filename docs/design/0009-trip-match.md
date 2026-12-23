# 0009: Which trip a run is

## Context

`run_trip` ([note 0008](0008-known-facts.md)) gives each run its GTFS trip in each feed covering its day. A run is a route (`rt`), a service day (`stsd`) and a scheduled start (`stst`), as Bus Tracker sends them. The rule ([note 0003](0003-gtfs-schedule.md)) is an exact one: the trips of the route whose first stop's departure on `stsd` equals `stst`, and `pick_trip` takes the only one, or the only one whose shape ends in the run's `pid`.

On every full day about 8% of runs get no trip. From 2026-12-20 it was 31%. The measurements below are on production, for Thursday 2026-12-17 (17,923 runs, the feed fetched 2026-12-05) and Sunday 2026-12-20 (11,239 runs, the feed fetched 2026-12-23).

There are four causes:

| cause | 12-17 | 12-20 |
|---|---|---|
| The feed is stale | none | 22.2% of runs |
| The trip starts after midnight | 2.0% | 3.0% |
| The pattern starts before the trip's first stop | 4.9% | 6.8% |
| A tie the `pid` doesn't break, or no trip near | 1.5% | 0.7% |

- **A stale feed.** A schedule period began on 2026-12-20. CTA published its feed on 2026-12-16, and the fetch only ran by hand, so production still had the old one. With the new feed 2026-12-20 goes from 32.7% to 10.5%. The fetch is now a daily Dagster asset. That is not this note's subject.
- **After midnight.** Bus Tracker keeps a trip that starts after midnight on the day before, with `stst` up to 99,600 (27:40). CTA's feed files that trip under the next date, at `stst` − 86,400. No trip in either feed starts at or past 24:00, though stop times inside a trip do pass it.
- **A pattern that starts early.** Bus Tracker's `stst` is the time at the start of the pattern. On some patterns the first stop is a few hundred feet in, after waypoints, or the pattern has a terminal stop the GTFS trip leaves out. The trip's first departure is then 10 to 120 seconds after `stst`. It is never before it: of 879 such runs on 12-17, 879 have the later trip. The offset changes through the day, so it is not a constant per pattern.

**A check that doesn't use the start time.** Bus Tracker's `tablockid` and GTFS's `block_id` name the same thing, a vehicle's work for the day, in different forms (`1 -702` and `682000003896`). The runs matched exactly give the mapping between them. A new match can then be checked: its run's `tablockid` must map to its trip's `block_id`. Exact matches agree on 99.3% (12-17) and 99.4% (12-20) of rows.

## Decisions

**`stst` stays the key, and two rules are added after the exact one.** For a run in one feed, in order:

1. **Exact, as now.** The route's trips on `stsd` that start at `stst`, through `pick_trip`.
2. **After midnight.** If none starts at `stst` on `stsd`, the route's trips on the next date that start at `stst` − 86,400, through `pick_trip`. A feed that does file a trip past 24:00 on its own day is matched by rule 1, so the day's own trips win.
3. **Near.** If rules 1 and 2 find no trip at that start, the trips of the route that start more than 0 and at most 120 seconds after `stst`, whose shape ends in the run's `pid`, and that no run of the day names by an exact start. The run gets the trip only when it is the one such trip and no other run would get it too.

A tie that `pick_trip` can't break stays null: rule 3 is not tried for it.

| | 12-17 no trip | 12-20 no trip | new rows | block agrees |
|---|---|---|---|---|
| rule 1 | 8.4% | 10.5% | | |
| + rule 2 | 6.4% | 7.5% | 376, 345 | 342 of 342, 308 of 309 |
| + rule 3 | 1.5% | 0.7% | 879, 767 | 873 of 877, 754 of 763 |

Rows whose block is unknown (34, 36 for rule 2; 2, 4 for rule 3) are left out of the last column.

**The rules are one pure function over a day's runs.** Rule 3 needs every run of the day, to know which trips are named exactly and which trip two runs would share. So the pick is a function of the day's runs and the feed's trip starts, in `ingest/gtfs/schedule.py` beside `pick_trip`. `labels.run_trip.rebuild_day` calls it once for each feed.

**`run_trip` keeps its shape.** No column says which rule matched. A feature that needs it can compare `stst` with the trip's first departure.

**After the change, every built day is rebuilt.** A rule change takes effect by rebuilding the history (note 0008).

## How it's checked

- Tests for each rule on made-up feeds: a trip filed under the next date, a trip 60 seconds late on the run's `pid`, one on another `pid`, one named exactly by another run, two runs that would share a trip, a trip 121 seconds late, and a trip that starts before `stst`.
- **The block check, on two production days after the rebuild.** The numbers in the table above must hold.
- **A wrong window must fail the block check.** The same rule with the window moved 600 seconds later still finds 238 and 296 rows, because the next unmatched trip on the pattern is often free. None of them agrees on block.

## Alternatives

- **A wider window.** 180 seconds adds 30 rows on 12-17 and 11 on 12-20, and 3 more disagreements. 60 seconds loses 250 and 148 correct rows.
- **Rule 3 without the `pid`.** It adds 179 rows on 12-17 under the old feed and loses 13 on 12-20. The `pid` is the only tie to the pattern, and without it the next trip of a different pattern can be the only one in the window.
- **A window on both sides.** No near trip starts before `stst`, so the earlier side would only add wrong matches.
- **Matching on block.** `tablockid` maps to `block_id` only through the exact matches, so it can check a match but can't make the first one. A block also holds many trips, so the start time is still needed.
- **A fixed offset per pattern.** The offset is a travel time and changes through the day.

## Tradeoffs

- Rule 3 is not certain. 0.5% and 1.2% of its rows disagree on block (4 of 877, 9 of 763), against 0.7% and 0.6% for the exact rule.
- Six-digit `pid`s have no shape, so rule 3 never matches them. They are detours, about 250 runs a weekday.
- The 120 seconds is measured on two days of two schedule periods. A new period could move it.

## Open questions

1. **The exact rows that disagree on block** (118 on 12-17, 62 on 12-20). They may be vehicles that changed block, or wrong matches. Not looked at.
2. **Whether the block check should run every day**, as a count in the asset's metadata, so a drift in the rule shows.
