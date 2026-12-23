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
- Neither `origtatripno` nor `tatripid` equals GTFS `schd_trip_id` (0 of 17,507). This answers note 0003's open question 3: matching stays on (`rt`, `stsd`, `stst`, `pid`), and note 0008 stores it in `run_trip`.
- 204 `origtatripno`s were reported by more than one vehicle on the same day.
- One trip in about 17,500 changed `pid` partway. A detoured trip usually runs on its detour `pid` from the start.
- In the latest GTFS feed, 106 trips visit the same stop twice, all on route 43.

## Decisions

**One model, and its label is the departure.** A rider has to be at the stop before the bus leaves, so departure is what matters at every stop. Arrival is stored as well but isn't a label. A rider who waits indoors and wants the arrival is a later product question, not a second model now.

**A run is one vehicle on one scheduled trip: `(vid, stsd, stst)`.** A stop event is a run plus the stop's `stpid` and its `visit`: one row per physical departure.

- `tatripid` is unusable (see Context).
- `origtatripno` is empty on whole routes, and one trip number can belong to two buses on a day.
- `vid` has to be in the key. Without it, a run would mix two buses' pings, and an interpolation between them gives a time neither bus was there.
- `visit` is the 1-based count of that `stpid`'s visits within the run, counted in pattern order while walking the run. Route 43 visits a stop twice, so `stpid` alone isn't enough.
- `seq` isn't in the key, because it's per pattern. A run that changes `pid` would give the stop at the switch a `seq` on each pattern, and so two rows for one departure. With `stpid` and `visit` it gets one, and no reader has to remove duplicates. `seq` and `pid` stay as columns.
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

**Detours.** A stop event is looked for only on the pattern the bus is on. Stops a detour skips get no row: predicting a skipped stop is out of scope. When a run changes `pid` between two pings, the stop on both patterns joins them. The distance is counted in two parts, from the first ping to the stop on the old pattern and from the stop to the second ping on the new one, and the time is interpolated over the total. That stop's row stores the new `pid`, its pattern version and its `seq` on the new pattern, and `pattern_gap_s` and `pattern_backfilled` come from the new `pid`. The label is the departure, and the bus departs on the new pattern.

**Unmatched runs are labeled.** The label needs only the pings and the pattern, never GTFS.

**The labels are a table, rebuilt one service day at a time.** The table was `arrivals`. Note 0008 replaced it with `departure_seen`, and `datasets.labels.load` reads the labels from it. The rebuild is the same.

- A day is selected by `stsd`, not by the calendar date of `tmstmp`, so a run after midnight stays with its service day.
- The rebuild deletes that `stsd` and inserts it again in one transaction. It is idempotent, and readers never see half a day.
- `positions` is indexed on `(vid, tmstmp)`, so the rebuild reads a `tmstmp` window for the day (its start plus about 30 h) and then filters on `stsd`.

**Columns:** `vid`, `stsd`, `stst`, `stpid`, `visit` (the key), `pid` and pattern version (`pattern_version`'s `first_seen`), `seq`, `arrived_at`, `departed_at`, `bracket_s`, `pattern_gap_s`, `pattern_backfilled`.

## How the labels are checked

- **Delay steps.** For each run, take delay = departure − scheduled time at each stop. When a bus is just running late, its delay drifts gradually up or down from stop to stop. A single wrong label shows up as a spike. Report the distribution of step sizes, and list runs with spikes past a threshold set from that distribution. The schedule serves as a ruler here; it doesn't need to be met.
- **Order.** Departures don't decrease in `seq` within a run. The cleaning guarantees this, so it's a test.
- **Coverage.** The share of a run's pattern stops with no label, by route. Skipped detour stops and gaps both show up here; the bracket length tells them apart.
- **Sizing** is measured on a recorded day in the build, once #51 has stored patterns.

Measured in the build, on Thursday 2026-12-10 (2.11M positions, 18,809 runs), on a copy of the day in a scratch database:

- **Sizing.** 1,081,844 stop events, about 57 a run. Monday 2026-12-14 gave 1,074,106. The two days take 607 MB with the key, about 300 MB a day.
- **Rebuild time.** 37–53 s for one day: about 9 s to read the positions, 11 s to label the runs, 3 s for `pattern_gap_s` and `pattern_backfilled`, and the rest to delete and insert.
- **Coverage.** 5.8% of the runs' pattern stops have no label (66,825 of 1,148,669). Every one is at the edge of a run, none between two labels: 19,097 before a run's first label, 17,319 at the last stop, 15,328 after the last label, and 15,081 on the 288 runs with no label at all. 40 of those runs are on `502458` (X49), which has no stored pattern. By route, from 1.4% (35) to 32% (192). The loss is at a run's edges, so routes with few stops a run lose the largest share.
- **Brackets.** Median 32 s, 99th percentile 209 s. 5,770 events (0.5%) come from a bracket over 10 minutes, most of them stops in a silence that a stale ping used to squeeze into a short bracket.
- **Delay steps.** `match_trip` matched 17,234 of the 18,809 runs. Joined to the trip's stop times by `stpid` and `visit`, the step between neighbouring stops' delays is 14 s at the median, 44 s at the 90th percentile, 138 s at the 99th and 437 s at the 99.9th. A spike, a step one way and the next step back, both over 2 minutes, happens 85 times in 74 runs, and twice over 5 minutes. They repeat at the same few stops (316 and 17646 on route 192, 15369 on route 8, 4847 on route 147), which points at those stops' schedule times or `pdist`, not at single bad pings.
- **Backwards jumps over 2,000 ft** (open question 6): 24 in 23 runs on Dec 10, 38 in 36 runs on Dec 14.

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

1. **Storing the GTFS trip match.** Whether `arrivals` stores the matched `trip_id`, or computes it at check time as note 0003 chose, which keeps it right when a feed arrives late. Answered by note 0008: `arrivals` is gone, and `run_trip` stores each run's trip in each feed covering its day. Runs on six-digit `pid`s have no GTFS shape, so some runs never match. They can't take part in the delay-step check.
2. **The stop event's key when a run changes `pid`.** `seq` is per pattern. Which pattern's `seq` the stop at the switch takes, about 1 run a day. Answered: the key is `(vid, stsd, stst, stpid, visit)`, and the stop at the switch takes the new pattern's `pid`, version and `seq` (see Decisions).
3. **Inference with a dropped ping** (for #53/#54): use the last good ping, or extrapolate at the speed of the two before it. Both are options for a backtest.
4. **Speed limits.** Posted limits per segment could replace the flat 70 mph cap.
5. **GTFS-realtime.** If CTA's feed gives trip IDs in the static format, the trip match becomes a join (note 0003, open question 2).
6. **The 50 runs a day with a backwards jump over 2,000 ft.** What they are: a GPS fault, a reset, or a second trip under one `stst`. The cleaning handles them either way. The build should look at a few. Looked at on Dec 10: none was a single bad ping. Two kinds:
   - **The bus reports the trip while it drives to the trip's start.** `pdist` falls steadily, then sits at 0 at the terminal, and the trip starts. Bus 4364's run at 18:58 started at 30,403 ft and fell to 12,317 ft in 6 minutes, then sat at 0. Kept as the first ping, it dropped the trip's real pings until they passed it: no label before `seq` 127, and a 2,315 s bracket on the first. 33 runs on Dec 10 start at least 2,000 ft ahead of where they later are.

     Decided 2026-12-16 (gate #52): **the trip starts where the run first departs a stop with `pdist` rising.** Before cleaning, find the first time the run departs N stops in a row: a stop is departed between two pings on one pattern version when it's at or past the first ping and before the second. A ping that goes back starts the count again, and one more than 70 mph on is skipped, as in cleaning. The trip starts at the ping before the first of those departures, so no stop is lost, and the pings before it are set aside. When that ping sits exactly at the stop, as CTA reports a bus waiting there, the trip starts at the ping before the bus got there (below the stop, on the same version, within 70 mph), so the stop keeps its arrival. Added 2026-12-17: it gives back 805 / 698 first-stop arrivals on Dec 10 / Dec 14 and changes no departure. A run that never departs that many stops starts at its first ping, as before. This is done once, at the start of the run, not again after a `pid` change.

     Why this and not "the last ping at `pdist` ≈ 0": that needs a ping at the first stop, and a run first seen mid-trip has none. This rule needs none. A deadhead whose `pdist` rises past stops would fool it.

     N is 1, measured on Dec 10 and Dec 14 (deadheads: 33 and 39 runs; 5 and 9 of them never depart a stop at all, so no N can fix them, and they keep today's behaviour):

     | N | runs whose start moves | deadheads fixed | other runs whose labels change | of those, runs that lose labels (labels) | runs with no N departures | stop events | unlabeled | brackets > 10 min |
     |---|---|---|---|---|---|---|---|---|
     | before | | | | | | 1,081,078 / 1,072,834 | 5.88% / 6.70% | 3,145 / 3,580 |
     | 1 | 14,547 / 14,732 | 28 / 30 | 310 / 332 | 0 / 0 | 289 / 327 | +407 / +517 | 5.85% / 6.65% | 3,140 / 3,506 |
     | 2 | 14,549 / 14,731 | 28 / 30 | 491 / 507 | 88 / 92 (88 / 92) | 339 / 379 | +317 / +424 | 5.86% / 6.66% | 3,125 / 3,499 |
     | 3 | 14,547 / 14,724 | 27 / 29 | 511 / 526 | 107 / 111 (118 / 124) | 359 / 400 | +286 / +391 | 5.86% / 6.66% | 3,125 / 3,499 |
     | 4 | 14,530 / 14,694 | 27 / 29 | 514 / 528 | 110 / 114 (126 / 132) | 381 / 438 | +278 / +382 | 5.86% / 6.66% | 3,125 / 3,499 |
     | 5 | 14,495 / 14,665 | 27 / 29 | 515 / 528 | 113 / 114 (137 / 137) | 423 / 470 | +266 / +377 | 5.86% / 6.66% | 3,125 / 3,499 |

     Most moved starts only set aside layover pings at the terminal before the last one there, which changes no label.

     N = 1 fixes every deadhead that goes on to run its trip and loses no label anywhere. It also gains 231 and 256 labels on other runs, mostly the pattern's first stop, where the first pings sat a few hundred feet ahead of the next ones, and gives 257 and 255 other departures a shorter bracket (median 293 s to 50 s on Dec 10), where the run's first ping was set ahead of the next ones. From N = 2, a single ping going back a few feet between two departures restarts the count, and the run loses its real first labels. Bus 4364's run now has labels from `seq` 1. Their bracket is 1,090 s, a gap in that bus's own pings after it left.

     **Pings that aren't where their `pdist` says.** Decided 2026-12-17, after comparing with the best monotone path (below). With lat/lon next to `pdist`, two faults show that the running max can't see:

     - **A stale ping after a silence.** The first ping after a gap repeats the last `pdist` while the bus has moved miles. Kept, it anchors the running max, and every stop in the gap gets a time just after it, when the bus had long passed. It changes the labels of about 250 runs a day. A ping 2 minutes or more after the run's last ping on the same pattern version, with `pdist` within 50 ft of it and more than 1,500 ft away from it, is set aside. So are the pings after it while `pdist` stays frozen and the bus is still more than 1,500 ft away. Setting aside only the first one isn't enough: the next frozen ping anchors the running max instead (42 and 18 labels lost on Dec 10 and 14).
     - **`pdist` 0 away from the start.** CTA holds `pdist` at 0 while a bus is anywhere before its route, so "unchanged and moved" can't tell a stale 0 from a bus that waited somewhere else and then drove to the terminal. At or before the first stop, a ping more than 1,500 ft from the first stop's location is set aside, whatever the gap.

     Then the start: the trip starts at the later of the first stop departure and the last ping at or before the first stop before the run first passes its second stop, on its first pattern version. A bus that creeps forward a few feet at the terminal and goes back hasn't left. That's about 85 runs a day. 15 of 16 I looked at were right. The wrong one was a 0 ft ping mid-route (bus 8270), which the rule above now sets aside, so no speed check is added.

     Measured on Dec 10 and Dec 14. With `pdist` unchanged across a gap of 2 minutes or more, the distance moved is under 1,000 ft (drift, a dwell) or over 2,000 ft (stale), with little between. The labels barely change for distances from 1,000 to 2,000 ft, or for gaps of 1 or 2 minutes; 5 minutes misses some. A 250 ft `pdist` tolerance starts losing labels. The distance from the first stop:

     | from the first stop | labels lost against N = 1 (Dec 10 / Dec 14) |
     |---|---|
     | 300 ft | 490 / 360 |
     | 500 ft | 320 / 198 |
     | 1,000 ft | 241 / 118 |
     | **1,500 ft** | 223 / 94 |
     | 2,500 ft | 209 / 82 |

     Under 1,500 ft, terminals where buses lay over around the block lose real first stops. At 1,500 ft the losses are 24 runs over the two days, and nearly all are labels made from a ping that wasn't there: 0 ft at a garage miles away, or 0 ft mid-route. About one a day is a real layover 2,100 ft from the first stop (route 67, `pid` 1464).

     Against N = 1 (Dec 10 / Dec 14), 354 and 335 runs change: 582 and 849 labels gained, 223 and 94 lost. Brackets over 10 minutes go from 3,140 to 5,770 and from 3,506 to 6,390: short brackets with wrong times become long, honest ones. The known miss is bus 8532 at 87660 on Dec 10, whose `pdist` moved 229 ft over a 30-minute gap while the bus moved three and a half miles.

     **The best monotone path, not chosen.** Per run, keep the pings that never go down, at 70 mph or less, covering the most `pdist`. On 22 runs where it disagreed with N = 1, it was right in 14, N = 1 in 5, and 3 were unclear. Nearly all of its wins were stale pings, which the rule above handles. It loses where it bridges a jump in `pdist` (route 30's loop, the end of a pattern) by dropping pings it saw, to get under 70 mph, and so gives times to stops the bus didn't run. And it searches the whole run, so it can't clean pings as they arrive, which inference will need. These rules look back at earlier pings, apart from the start, which waits for the second stop.

   - **The bus finishes and reappears later under the same `stst`.** It reaches the end of the pattern, goes quiet for 30 to 60 minutes, and sends a few pings mid-pattern, probably on its next trip. The cleaning drops them, and the run's labels are already complete.
7. **Enough clean data.** When there's enough data after the watcher started to exclude backfilled events. And after a few weeks of sweeps, how to count `changed` outcomes, a `pid`'s versions after its first, to test the assumption that patterns change slowly.
8. **A successful fetch of a `pid`.** `pattern_gap_s` is computed from `request_log` (`call = 'getpatterns'`, the `pid`s in `params`, `request_start_time`, `error`, `raw_body`). A request can succeed while one `pid` in it fails or returns no data. The build should count a fetch as successful for a `pid` only when the request has no error and its body holds that `pid`'s pattern. The detail is left to the build.
9. **Position against `pdist` between stops.** Only stops store `pdist`, so a ping's position is checked against its `pdist` only at the first stop, and otherwise only against the last ping. A full check would need the pattern's geometry between stops. Bus 8532's 229 ft drift over 30 minutes is the known miss.
