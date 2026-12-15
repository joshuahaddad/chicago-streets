# 0005: Stop departures from positions: the label

## Context

[#52](https://github.com/joshuahaddad/chicago-streets/issues/52) builds the label for the arrival model: the time each bus passed each stop, taken from the positions in note 0004 and the stored patterns of [#51](https://github.com/joshuahaddad/chicago-streets/issues/51).

What it builds on:

- `positions` has one row per `(vid, tmstmp)`, about every 30 s per bus. `pdist` is the distance along pattern `pid`, in feet.
- A pattern lists its points in `seq` order. A stop point has `stpid` and `pdist`, in the same feet as a position's `pdist`. #51 stores patterns, versioned.
- CTA leaves the v3 stop fields empty: `stopid`, `stopstatus`, `gtfsseq` and `spd` were null on every position over 2 days. The label has to come from `pdist`.
- At about 12 mph a bus covers about 530 ft between pings, and stops are about 1/8 mile (660 ft) apart. Most stops are passed between two pings, not at one.

Measured on Wednesday 2026-12-09 (2.08M positions):

- `tatripid` isn't a trip. It repeats on other days (10,005 of 10,091 over Dec 8–10), and within one day one value covered 316 trips on 79 routes.
- `stsd` and `stst` were filled on every row. `stst` passes 24 h for trips after midnight (up to 95,640 s, 26:34).
- `origtatripno` was empty on 7.2% of rows: every ping on routes 50, 35, 81, J14 and 15, and about half on 49 and X49, all on six-digit `pid`s.
- Neither `origtatripno` nor `tatripid` equals GTFS `schd_trip_id` (0 of 17,507). This answers note 0003's open question 3: matching stays with `match_trip` on (`rt`, `stsd`, `stst`, `pid`).
- 204 `origtatripno`s were reported by more than one vehicle on the same day.
- One trip in about 17,500 changed `pid` partway. A detoured trip usually runs on its detour `pid` from the start.
- In the latest GTFS feed, 106 trips visit the same stop twice, all on route 43.

## Decisions

**One model, and its label is the departure.** A rider has to be at the stop before the bus leaves, so departure is what matters at every stop. Arrival is stored as well but isn't a label. A rider who waits indoors and wants the arrival is a later product question, not a second model now.

**A run is one vehicle on one scheduled trip: `(vid, stsd, stst)`.** A stop event is a run plus the pattern's `seq`.

- `tatripid` is unusable (see Context).
- `origtatripno` is empty on whole routes, and one trip number can belong to two buses on a day.
- `vid` has to be in the key. Without it, a run would mix two buses' pings, and an interpolation between them gives a time neither bus was there.
- `seq`, not `stpid`, because a pattern can visit a stop twice (route 43).
- A run can contain more than one `pid`.
- A run keyed this way agreed with `origtatripno` wherever there was one (1 exception in 17,714). It needs no trip number, so the unnamed routes get labels too.
- A bus moved to another trip gets a new `stst`, so it starts a new run.

**Times are interpolated on `pdist`.**

- **Arrival:** interpolate between the first kept ping with `pdist` ≥ the stop's `pdist` and the kept ping before it.
- **Departure:** interpolate between the last kept ping with `pdist` ≤ the stop's `pdist` and the kept ping after it.
- **A ping exactly at the stop** returns its own time from the same formula, so there's no "at the stop" branch.
- **Mid-route with no ping at the stop**, both use the same two pings and give the same time: the bus passed somewhere during its dwell. With a ping at A (t 0 s, 800 ft) and B (t 40 s, 1,150 ft), a stop at 1,000 ft gets 22.9 s for both, against a true arrival at 10 s and departure at 30 s.
- **At the terminal**, the layover pings all sit at `pdist` 0. Departure comes from the last of them, so the bus actually left at most one interval after that ping.

**Pings are cleaned within a run before interpolating, in order:**

1. Drop a ping whose `pdist` is below the highest `pdist` kept so far.
2. Drop a ping that implies more than 70 mph from the last kept ping. A typical speed won't work as the threshold, because a bus at a red light moves 0 ft and an express bus moves far more than 500 ft a ping. A single ping that jumps ahead (5,000 ft in 30 s, about 114 mph) is dropped, and the next one is measured from the last good ping.
3. Interpolate over the pings that are left.

**Each stop event stores the length of its bracket**, the seconds between the two pings it was interpolated from. A 10-minute gap across three stops still gets times, but the bus could have passed the first of them up to about 8.5 minutes later than the interpolated time, if it sat in traffic without reporting. #54 chooses a cutoff or a weighting from the bracket length. Nothing is dropped here.

**Each stop event stores `pattern_gap_s`**, how long its pattern went unconfirmed around the event: the seconds between the last successful fetch of its `pid` at or before the event and the first successful fetch after it. A fetch with the same content moves a version's `last_seen` across any outage (note 0006), so a stop event's pattern can have gone unchecked for a long time around it. `pattern_gap_s` sits next to `bracket_s`, and nothing is dropped here either.

**Each stop event stores `pattern_backfilled`**, true when the event comes before the later of two times: its `pid`'s first successful fetch, and the watcher's first sweep at 2026-12-15 02:20 UTC. That covers the history from Dec 5 that note 0006 backdates, and the 23 h deployment gap from 2026-12-14 03:12 to 2026-12-15 02:20 UTC. We count that gap as backfilled too, because it's history from before the watcher ran, and it's allowed through while clean data is scarce.

**#54's baseline cutoff drops stop events with `pattern_gap_s` over 2 hours**, two hourly sweeps. Backfilled events are allowed through for now, because nearly all data so far comes before the watcher ran: 15,056,771 of 15,184,340 positions on 2026-12-15. Once there's enough clean data, backfilled events are excluded too.

**Detours.** A stop event is looked for only on the pattern the bus is on. Stops a detour skips get no row: predicting a skipped stop is out of scope. When a run changes `pid` between two pings, the stop on both patterns joins them. The distance is counted in two parts, from the first ping to the stop on the old pattern and from the stop to the second ping on the new one, and the time is interpolated over the total.

**Unmatched runs are labeled.** The label needs only the pings and the pattern, never GTFS.

**`arrivals` is a table, rebuilt one service day at a time.**

- A day is selected by `stsd`, not by the calendar date of `tmstmp`, so a run after midnight stays with its service day.
- The rebuild deletes that `stsd` and inserts it again in one transaction. It is idempotent, and readers never see half a day.
- `positions` is indexed on `(vid, tmstmp)`, so the rebuild reads a `tmstmp` window for the day (its start plus about 30 h) and then filters on `stsd`.

**Columns (draft):** `vid`, `stsd`, `stst`, `pid` and pattern version, `seq`, `stpid`, `arrived_at`, `departed_at`, `bracket_s`, `pattern_gap_s`, `pattern_backfilled`.

## How the labels are checked

- **Delay steps.** For each run, take delay = departure − scheduled time at each stop. When a bus is just running late, its delay drifts gradually up or down from stop to stop. A single wrong label shows up as a spike. Report the distribution of step sizes, and list runs with spikes past a threshold set from that distribution. The schedule serves as a ruler here; it doesn't need to be met.
- **Order.** Departures don't decrease in `seq` within a run. The cleaning guarantees this, so it's a test.
- **Coverage.** The share of a run's pattern stops with no label, by route. Skipped detour stops and gaps both show up here; the bracket length tells them apart.
- **Sizing** is measured on a recorded day in the build, once #51 has stored patterns.

## Alternatives

- **The nearest ping, not interpolation.** It reports the time of a ping that can be several hundred feet and up to about 15 s from the stop, since most stops have no ping near them. Interpolation matches the nearest ping whenever a ping is at the stop.
- **A radius around the stop.** It needs a ping near the stop, which most stops don't get at 30 s spacing. `pdist` measures along the route, so a stop on the far side of the street or on another branch can't be mistaken for this one.
- **Two models, arrival and departure.** Mid-route they're the same number for most stops (see above), so a second model would mostly learn the same target.
- **The schedule's time as the terminal departure.** That would label a bus that left 4 minutes late as on time, and the model would learn the timetable.
- **A boolean low-confidence flag on gaps.** It fixes a cutoff before #54 has measured anything. The bracket length keeps the choice open.
- **Dropping runs with no trip number or GTFS match.** That would remove routes 50, 35, 81, J14 and 15 entirely.
- **A gap rule in the pattern store.** A fetch more than 2 h after a version's `last_seen` would start a new version, so an outage would stay unknown, as a gap between versions. It would have dropped all 1,989,451 positions in a 23 h deployment gap with no pattern change behind it. And detours change the `pid`, not the content, so the rule would mostly catch outages, not changes. `pattern_gap_s` keeps the outage visible and leaves the cutoff to #54.

## Tradeoffs

- Interpolation assumes constant speed between two pings, so a mid-route departure lands somewhere inside the dwell, later than the arrival and earlier than the actual departure. The error is bounded by the bracket, which is stored.
- The 70 mph cap and the running max can drop a good ping that follows a bad one. The bracket then grows, and that's visible.
- A table means a rebuild after late pings, where a view would need none. In exchange, training reads are cheap and a day's labels don't change between two reads.
- `pattern_gap_s` and the 2 h cutoff assume patterns change slowly. A pattern changed in place inside an unchecked window would give its stops a silently wrong `pdist`, and so wrong departure times, with nothing in the row to show it but the gap's length.

## Open questions

1. **Storing the GTFS trip match.** Whether `arrivals` stores the matched `trip_id`, or computes it at check time as note 0003 chose, which keeps it right when a feed arrives late. Runs on six-digit `pid`s have no GTFS shape, so some runs never match. They can't take part in the delay-step check.
2. **The stop event's key when a run changes `pid`.** `seq` is per pattern. Which pattern's `seq` the stop at the switch takes, about 1 run a day.
3. **Inference with a dropped ping** (for #53/#54): use the last good ping, or extrapolate at the speed of the two before it. Both are options for a backtest.
4. **Speed limits.** Posted limits per segment could replace the flat 70 mph cap.
5. **GTFS-realtime.** If CTA's feed gives trip IDs in the static format, the trip match becomes a join (note 0003, open question 2).
6. **The 50 runs a day with a backwards jump over 2,000 ft.** What they are: a GPS fault, a reset, or a second trip under one `stst`. The cleaning handles them either way. The build should look at a few.
7. **Enough clean data.** When there's enough data after the watcher started to exclude backfilled events. And after a few weeks of sweeps, how to count `changed` outcomes, a `pid`'s versions after its first, to test the assumption that patterns change slowly.
8. **A successful fetch of a `pid`.** `pattern_gap_s` is computed from `request_log` (`call = 'getpatterns'`, the `pid`s in `params`, `request_start_time`, `error`, `raw_body`). A request can succeed while one `pid` in it fails or returns no data. The build should count a fetch as successful for a `pid` only when the request has no error and its body holds that `pid`'s pattern. The detail is left to the build.
