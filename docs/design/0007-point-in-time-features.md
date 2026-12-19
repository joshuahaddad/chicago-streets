# 0007: Point-in-time features for arrival prediction

## Context

[#53](https://github.com/joshuahaddad/chicago-streets/issues/53) builds the features for predicting when a bus departs a stop. Each feature has to be correct as of the moment of prediction, so that training sees only what serving would have seen. The label is note 0005's departure. [#54](https://github.com/joshuahaddad/chicago-streets/issues/54) trains on these features, and S3's service serves them.

What it builds on:

- `positions` (note 0004) has one row per `(vid, tmstmp)`, and `inserted_at`, the time its row was committed. A repeated observation keeps the first poll's row (`ON CONFLICT DO NOTHING`), so `inserted_at` is the time we first knew the ping.
- `arrivals` (note 0005) has one row per departure, keyed `(vid, stsd, stst, stpid, visit)`. It's rebuilt one service day at a time, by delete and insert.
- Patterns are versioned by fetch time (note 0006). A pattern's first version is backdated to its `pid`'s first position, because patterns weren't stored before Dec 15.
- `match_trip(observed_at=…)` (note 0003) matches against the newest GTFS feed fetched at or before `observed_at`.
- Since 2026-12-19, the `predictions` service ([#67](https://github.com/joshuahaddad/chicago-streets/pull/67)) records CTA's own predictions for every bus in service, every 3 minutes, as #54's benchmark. Only the raw bodies are stored.

Measured on 2026-12-18:

- **Data held.** 23.2M positions from Dec 5. `arrivals` was migrated and built in production for service days Dec 4 to Dec 17: 11,240,147 departures, 34–73 s a day. Dec 10 and Dec 14 match note 0005's scratch counts exactly.
- **Lag, from `tmstmp` to `inserted_at`** (Dec 17, 14:00–16:00 UTC). Nearly all of it is poll phase, not the writer:

  | stage | median | p90 | p99 |
  |---|---|---|---|
  | `tmstmp` → request start | 14.1 s | 27.8 s | 33.1 s |
  | request start → response | 0.04 s | 0.12 s | 1.2 s |
  | response → committed (stream and writer) | 0.03 s | 0.06 s | 0.07 s |

  Every day since Dec 5 has the same total lag: 14 s median, 33–38 s at the 99.9th percentile. The worst cases are outages: 742 s on Dec 16, and about 8 minutes during a Redis restart around 00:10 UTC on Dec 19, when pings landed late under their original `tmstmp`.

- **How old the newest known ping gets** (Dec 17): the share of all runs' time when the newest ping with `inserted_at` ≤ t is older than a threshold.

  | age over | share of run time | gaps that cross it |
  |---|---|---|
  | 45 s | 15.4% | 990,268 |
  | 60 s | 3.1% | 160,545 |
  | 90 s | 2.2% | 6,767 |
  | 120 s | 1.9% | 5,334 |
  | 300 s | 1.1% | 1,459 |
  | 600 s | 0.7% | 558 |

  The knee is between 60 and 90 s: normal ages reach about 30 s of ping spacing plus up to 33 s of poll phase. Past 90 s, a gap is a real silence.

- **Training rows** (Monday Dec 7): a prediction time every 4th ping of a run, and every labelled stop the bus departs after it, within a horizon. About 460,000 prediction times.

  | horizon | rows |
  |---|---|
  | 10 min | 4.7M |
  | 20 min | 8.5M |
  | 30 min | 11.4M |
  | 60 min | 15.7M |

- **Disk.** Postgres is 10 GB (`positions` 4.8 GB, `arrivals` 1.7 GB). The root disk, which holds Docker's volumes, has 49 GB free. `/mnt/data` has 298 GB. The NAS's `objects` share is mounted at `/mnt/nas/objects` for Garage.

## Decisions

**A prediction is "bus `vid` on run `(stsd, stst)` departs stop `(stpid, visit)`, asked at time t."** A training row is that, keyed `(vid, stsd, stst, stpid, visit, t)`. The target is `departed_at − t` in seconds.

**t falls on a 2-minute clock grid through each run, not at a ping's time.**

- A rider asks at any moment. The newest ping we know is then anywhere from about 0 to 60 s old (its poll lag plus the time since it was written), about 30 s on average.
- With t at each ping, every row would see a ping of the same age: 0 s at `tmstmp` (which also leaks, since the ping isn't written yet), or about 14 s at `inserted_at`. The model would never learn what an older ping looks like, and would predict as if the bus were further back than it is whenever a request lands just before the next ping.
- A clock grid with the inputs known at t reproduces the ages serving sees, and outages need no special handling. During the Dec 19 Redis restart, the grid kept producing times while no pings were written, so those rows show the age of the last one.

**The horizon is 30 minutes.** It covers a rider waiting at a stop, and CTA's own predictions reach about that far (8–29 minutes in #67's live call). 60 minutes adds about 40% more rows for the cases that matter least.

**The CTA benchmark uses CTA's request times as t.** #54 compares on rows where t is each `getpredictions` request's `request_start_time`, per bus, through the same feature function. The training grid doesn't follow CTA's 3-minute cadence: CTA's predictions exist only from Dec 19, and training uses history from Dec 5. CTA's polls fall at arbitrary moments relative to a bus's pings, so their ping ages look like the grid's.

**Every input is joined on when it became known, not when it happened.** Each input has an event time (when something happened) and an available time (when we knew it). The join compares the available time with t. The event time only goes into feature values, such as a ping's age.

| source | event time | available time | the join at t |
|---|---|---|---|
| `positions` | `tmstmp` | `inserted_at` | pings with `inserted_at` ≤ t |
| GTFS | service date | `fetched_at` | `match_trip(observed_at=t)` |
| patterns | — | `first_seen` | the `pid`'s newest version with `first_seen` ≤ t |
| other buses' departures | `departed_at` | when their pings were written | `label_run` over their pings with `inserted_at` ≤ t |
| batch features | the days they summarize | when the nightly job computed them | Feast's join on that time |
| time of day, day of week, route | t | t | — |

- **Patterns don't go through the `position_version` view.** That view also requires `last_seen` ≥ t, and later fetches move `last_seen` forward, which serving at t couldn't know. Serving uses the newest version fetched, and so does training. The backdated first versions (Dec 5–15) weren't known at the time. Excluding them would drop nearly all data before Dec 15, so rows carry note 0005's `pattern_backfilled` instead.
- **Features never read `arrivals`.** It has no available time, and serving has no `arrivals` at all: it's rebuilt once a day. A feature about another bus's recent departures (headway, how long the buses ahead just took over the next stretch) runs the labeller, `label_run`, on that bus's pings known at t, in training and in serving alike. The labeller's cleaning only looks back, except for the start rule, which waits for the second stop. So it gives what a live labeller would have known, with no `known_at` column.
- `arrivals` is used for the target only.

**Per-bus features are written by hand, as one Python function used by training and by serving.** It takes a run's pings known at t, the bus ahead's pings, the pattern version and the trip match, and returns the features with the available time of every input it read. The first set:

- distance left: the stop's `pdist` minus the bus's `pdist`, on the same pattern version
- recent speed, from `pdist` over the last few pings
- the newest ping's age at t
- deviation from schedule at the bus's last departure, through `match_trip`
- the bus ahead on the same pattern: the time since it departed the bus's next stop, and how long it took over the stretches ahead
- time of day and day of week in Chicago time, and route

These come from the last few pings, which at serving time are in the stream and Postgres, not in a batch table. Feast's batch path doesn't compute rolling features, and its point-in-time join compares a single timestamp. One function also means no second code path in SQL.

**Batch features go in Feast.** They're computed nightly from `arrivals` and stored as Feast feature views, with Postgres as the offline store and Redis as the online store.

- The first set: the usual travel time of each stop-to-stop stretch, by hour of the week, and the same hour and weekday over the last N weeks. N is small at first, while data is short.
- "This time last year" would be empty in every training row until December 2027, so it waits for a year of history.
- Each value's timestamp is when the nightly job computed it, which is when it became known. Feast's single-timestamp join is then the right one.
- **Results are only ever appended.** A recomputation, such as after a labelling rule changes, appends a corrected row with a new timestamp. Training on past dates then sees what was served, not the corrected value.
- **Before the service goes live, history is simulated.** The value for day D is computed from `arrivals` with `stsd` < D and stamped at D's nightly run (04:00 Chicago time). Nothing has been served yet, so history can be recomputed freely until launch. After launch, only appends.
- **Nightly, not hourly.** What these features summarize changes slowly, and recent conditions (snow, a crash) are covered sooner by the bus-ahead features. `arrivals` is complete only after a service day's last runs, around 03:00. An intraday aggregate across many buses, such as a route's delay so far today, is the next step if #54 does badly on disrupted days.
- **One Dagster job computes and materializes**, so the offline and online stores can't drift apart silently.

**Missing when too old.**

| source | rule |
|---|---|
| pings | Kept however stale, with their age as a feature. Past 10 minutes, the bus has no features, and that grid point gets no row. |
| patterns | No limit of its own. Rows inherit note 0005's cutoff: `pattern_gap_s` over 2 h is excluded in #54. |
| GTFS | No limit. If no feed covers the service date, `match_trip` gives None and the schedule features are missing. |
| batch features | Feast `ttl` of 2 days: one failed nightly run is tolerated, a second makes them missing. |

A stale ping is a lower bound on where the bus is, so it's still a strong signal, and a tree model given its age can widen its estimate. Dropping pings at the 90 s knee would remove 2% of run time, which is when riders most want an answer. The 90 s knee becomes S4's alert threshold for silent buses. Past 10 minutes the bus is usually laying over, finished or in an outage: under 1% of run time, where the service falls back to the schedule (S5). The service checks each batch value's age itself, so training and serving apply the same rule whether or not Feast's online store enforces `ttl`.

**Training and serving read the same inputs.**

- **S3 reads pings from Postgres at first.** A Redis feature cache fed from the stream would see pings about 30 ms earlier, which is harmless. But it could also hold pings that never reach `positions` (a failed write, a ping set aside), which training never sees. The cache comes later, filled from the same table.
- **Accepted by design:** the backdated pattern versions (Dec 5–15), simulated batch features before launch, and CTA's request start as t in the benchmark.
- **The check belongs to S3:** the service logs every feature vector it serves, with t. Each night the same function recomputes those rows from the tables, and any difference is counted per feature. It's also a first signal for the monitoring agent.

**Only the (run, t) grain is stored. Rows for the stops ahead are expanded when a training set is loaded.**

- The expensive work (the pings known at t, the bus ahead's `label_run`, the trip match, the pattern version) depends on the bus and t, not on the stop. That's about 460,000 rows a weekday.
- The stop-specific part (distance left, the stop's scheduled time, the target) is a join with the pattern's stops and `arrivals`, and a subtraction. It's done on load, about 25 stops a grid point.
- The full rows would be about 11.4M a weekday, about 2.9 GB a day in Postgres (estimated at about 250 bytes a row), which would fill the root disk in about two weeks.

**The (run, t) rows are Parquet, one file per service day, as Dagster asset partitions.**

- A day is computed once, and again only when a feature or labelling rule changes, which Dagster's staleness shows.
- A training set is a window of days, partitioned by end date with the window size as part of its identity (the stack decision of 2026-12-10), plus the Feast batch features joined on.
- The files go to Garage on the NAS through its S3 API. Until a bucket exists for this project (a gatornet change), they go to `/mnt/data`, through a Dagster storage setting, so the move is a configuration change. The NAS is one disk with no redundancy, but every file is recomputable from Postgres.
- This is the start of the analytics store note 0004 anticipated: DuckDB can query the Parquet where it is, and ClickHouse or Trino can read the same files if it's outgrown.
- Postgres keeps what has to be live: positions, arrivals, patterns, GTFS and Feast's offline tables, which are small (stretches × hours of the week).

**#54 splits train and test by service day, never by row.** Rows minutes apart within one run are strongly correlated. If it needs fewer rows, it samples runs.

**Geometry between stops is out of this build.** Distance left is a difference of `pdist`s and needs no shape, however far apart the stops are. A position check between stops is [#68](https://github.com/joshuahaddad/chicago-streets/issues/68), which comes next if #54's errors cluster on long express stretches such as route 147's.

## How the features are checked

- **No future inputs.** For every row of a built day, the latest available time among the inputs the function read is ≤ t. The function returns those times, so it's one assertion over a real day.
- **No later GTFS feed.** A schedule feature at t uses a feed fetched at or before t, with a test where a feed fetched after t covers the same date.
- **Feast's join.** Before Feast holds anything, its Postgres offline store's point-in-time join is checked against a hand-written as-of query on our data. Postgres is a contrib offline store, less used than BigQuery or Snowflake. If they disagree, the batch features use the hand-written join, with the same tables and timestamps.
- **Sizing and time**, measured in the build on a weekday: rows, Parquet bytes, and the time to compute a day. The target is under 10 minutes a day. Labelling each run's pings once, in order, and reading off what was known at each t avoids relabelling from scratch at every t, if that's needed.

## Alternatives

- **Feast for everything.** The per-bus features would need a push source, and their rolling windows would still be computed outside Feast. Feast's join compares one timestamp, so it can't apply `inserted_at` ≤ t to an event-time source.
- **Hand-written for everything.** It gives up Feast's online store and point-in-time join for the batch features, which is where they fit, and Feast is the tool an ML team would recognise there.
- **t at each ping.** Every row sees a ping of the same age. See the clock grid above.
- **Joining positions on `tmstmp`.** A ping that landed hours late in an outage would look known at its `tmstmp`, which the live system couldn't do.
- **A `known_at` column on `arrivals`.** It would make other buses' departures joinable in training, but serving has no `arrivals` table until the nightly rebuild. Running the labeller on the pings known at t serves both.
- **Dropping pings past 90 s.** It throws away a lower bound on the bus's position for 2% of run time.
- **Hourly batch features.** 24 restatements a day of figures that barely move, built on today's partial `arrivals`.
- **Storing the full training rows.** About 2.9 GB a weekday, for a join that's cheap to redo on load.

## Tradeoffs

- The (run, t) grain makes every training load do the expansion. In exchange, storage is about 25 times smaller, and the expensive part is computed once.
- Keeping stale pings with their age leans on the model to learn how much an old ping is worth. Too few stale rows, and it may learn that badly. The 2% share is measured, so #54 can check its errors there.
- Simulated batch history assumes the nightly job would have run at 04:00 every night. A real run that fails or runs late after launch differs, and the appended timestamps record it.
- The backdated pattern versions put about ten days of rows on patterns that weren't known at the time. They're flagged, not excluded.
- Running `label_run` over the bus ahead at each grid point costs compute that a stored departure table wouldn't. It keeps one code path for training and serving.

## Open questions

1. **Grid spacing.** 2 minutes, or 3 to match CTA's cadence: about 11.4M against 7.6M expanded rows a weekday, nearly the same information.
2. **N for the same hour and weekday,** and when "this time last year" is switched on.
3. **CTA's prediction type.** CTA predicts arrival or departure (`typ`). Mid-route they're the same number in our labels; at a run's first stop they differ. #54 keeps the first stops apart in the comparison.
4. **Feast's online `ttl`.** Whether its online store enforces `ttl` on read, tested in #19's toy repo.
5. **The Garage bucket** and its credentials for this project, through gatornet.
6. **Stops with no label get no row.** The 5.8% of stops without a departure sit at a run's start and end, so the model sees slightly fewer predictions for a run's last stops.
7. **A position-check feature** from #68, once it exists.
