# 0007: Point-in-time features for arrival prediction

## Context

[#53](https://github.com/joshuahaddad/chicago-streets/issues/53) builds the features for predicting when a bus departs a stop. Each feature must be correct as of the moment of prediction, so training sees only what serving would have seen. The label is note 0005's departure. [#54](https://github.com/joshuahaddad/chicago-streets/issues/54) trains on these features; S3's service serves them.

It builds on:

- `positions` (note 0004): one row per `(vid, tmstmp)`, with `inserted_at`. A repeated observation keeps the first row, so `inserted_at` is when we first knew the ping.
- The labels (notes 0005 and 0008): one row per departure, keyed `(vid, stsd, stst, stpid, visit)`, read from `departure_seen` by `datasets.labels.load`. `departure_seen` is rebuilt one service day at a time.
- Patterns versioned by fetch time (note 0006). First versions are backdated to the `pid`'s first position, since patterns weren't stored before Dec 15.
- `run_trip` (note 0008): each run's trip in each GTFS feed covering its day, with `known_at` = the feed's `fetched_at`.
- The `predictions` service ([#67](https://github.com/joshuahaddad/chicago-streets/pull/67)), since 2026-12-19: CTA's own predictions for every bus in service, every 3 minutes, as #54's benchmark.

Measured on 2026-12-18:

- **Data.** 23.2M positions from Dec 5. `arrivals` built for Dec 4–17: 11,240,147 departures, 34–73 s a day.
- **Lag, `tmstmp` → `inserted_at`.** 14 s median, 33–38 s at p99.9, every day since Dec 5. Nearly all of it is poll phase; request and write add under 0.1 s at the median. Outages are the worst cases: 742 s on Dec 16, about 8 minutes in a Redis restart on Dec 19.
- **Age of the newest known ping** (Dec 17), as a share of run time:

  | age over | share of run time |
  |---|---|
  | 60 s | 3.1% |
  | 90 s | 2.2% |
  | 300 s | 1.1% |
  | 600 s | 0.7% |

  The knee is between 60 and 90 s (about 30 s of ping spacing plus up to 33 s of poll phase). Past 90 s, a gap is a real silence.

- **Training rows** (Monday Dec 7): about 460,000 prediction times; expanded to every stop ahead, 4.7M rows at a 10-minute horizon, 11.4M at 30, 15.7M at 60.

## Decisions

**A row is "bus `vid` on run `(stsd, stst)` departs stop `(stpid, visit)`, asked at t"**, keyed `(vid, stsd, stst, stpid, visit, t)`. The target is `departed_at − t` in seconds.

**t falls on a 2-minute clock grid through each run, not at a ping's time.** A rider asks at any moment, when the newest known ping is 0–60 s old. With t at each ping, every row would see a ping of the same age, and the model would never learn what an older ping looks like. A clock grid reproduces serving's ping ages, and outages need no special handling.

**The horizon is 30 minutes.** It covers a rider waiting at a stop, and CTA's predictions reach about that far. 60 minutes adds about 40% more rows for the cases that matter least.

**The CTA benchmark uses CTA's request times as t**, per bus, through the same feature function. CTA's polls fall at arbitrary moments relative to a bus's pings, so their ping ages match the grid's.

**Every input is joined on when it became known, not when it happened.** The event time only goes into feature values, such as a ping's age.

| source | available time | the join at t |
|---|---|---|
| `positions` | `inserted_at` | pings with `inserted_at` ≤ t |
| GTFS | `fetched_at` | the newest `run_trip` row with `known_at` ≤ t |
| patterns | `first_seen` | the `pid`'s newest version with `first_seen` ≤ t |
| other buses' departures | when their pings were written | `label_run` over their pings with `inserted_at` ≤ t |
| batch features | `known_at`: when the rows were written to Postgres | the key's newest row with `known_at` ≤ t |

- **Patterns skip the `position_version` view**, which also requires `last_seen` ≥ t, something serving couldn't know. The backdated first versions (Dec 5–15) are flagged with note 0005's `pattern_backfilled`, not excluded.
- **Features never read `arrivals`.** It has no available time, and serving has none (it's rebuilt daily). Features about other buses' departures run `label_run` on their pings known at t, in training and serving alike. The labeller only looks back (except the start rule, which waits for the second stop). `arrivals` is the target only.

**Each per-bus feature is one hand-written Python function, shared by training and serving.** Its parameters name the tables it needs, such as `pings`, and it returns rows of its key, its values and `known_at`. A contract on the function says so once: the key, the columns and their types, and the oldest age a value is used at. A pipeline of blocks (note 0010) matches parameter names to the functions that give them, checks their contracts before it reads data, and runs only what its outputs need. First set:

- distance left (`pdist` difference on the same pattern version)
- recent speed, from `pdist` over the last few pings
- the newest ping's age
- deviation from schedule at the last departure
- the bus ahead: time since it departed our next stop, and its time over the stretches ahead
- time of day and day of week (Chicago time), route

Feast's batch path doesn't do rolling features, and its join compares a single timestamp. One function also means no second code path in SQL.

**Features read no data.** Each source is one function with a contract in `datasets/`, one module a source, and that definition is its entry in the catalog. Sources are found by their contracts, not listed. A feature names a source as a parameter and never imports it, though it may import a constant from the source's module that says what holds for its rows, such as how late a ping can land. Tests fail on any read or write in `features/` outside `features/batch/table.py`, on a feature that imports another step, and on a module with two sources or two features.

**Batch features are Postgres tables, one a feature, each built every morning by a Dagster asset and read with `as_of`.** `as_of` is the one join every feature goes through. A streaming feature is a module in `features/streaming/`, and a batch feature one in `features/batch/`: a function that makes a service day's rows, and `stored`, which gives the feature that reads them back. Its table's columns, its queries and its asset all come from that function's contract, so a new batch feature is a module and a migration.

- Planned: usual travel time per stop-to-stop stretch by hour of week, and the same hour and weekday over the last N weeks. "This time last year" waits for a year of history.
- **A service day is due at 07:30 Chicago time the next morning**, when the asset runs. Its rows use only inputs known by then, however late they are built, and a build before then is an error. 04:00 is too early: the day's pings still arrive until 06:00, or 07:00 the day the clocks go forward.
- **Rows are known from when they are written to Postgres**, a day's first build included. A build that lands at 09:00 can't answer an 08:00 question, in training as in serving. Stamping it 07:30 would let training use a value that serving didn't have, and make a backfill look like history.
- **A day built again adds rows.** Its earlier ones stay, so training on past dates sees what was known then.
- **The feature is the newest service day known at t, in that day's newest build.** Rebuilding an older day changes no ask made after a newer day was known. A build that lands more than 2 days after its day was due is left out, since its value is too old to use.
- **History is simulated only in an experiment.** `simulate(route_speed, DATA, days)` runs the feature's daily step over past service days and gives the table that on-time builds would have made, each day known at 07:30 the next morning. An experiment passes it to `run_asks` in `overrides`. Nothing is stored.
- **Daily, not hourly.** These figures move slowly, and bus-ahead features catch sudden disruptions. A route's delay so far today is the next step if #54 does badly on disrupted days.
- **Not Feast.** There is no online store to manage yet, and `as_of` does the join for a training set and a live request alike. Revisit when live requests need precomputed values from Redis, or when several models share features.

**Missing when too old.**

| source | rule |
|---|---|
| pings | Kept with their age as a feature. Past 10 minutes, no features and no row. |
| patterns | Rows inherit note 0005's cutoff: `pattern_gap_s` over 2 h is excluded in #54. |
| GTFS | If no feed covers the date, schedule features are missing. |
| batch features | `max_age` of 2 days: one failed daily run is tolerated. |

A stale ping is still a lower bound on the bus's position, and a tree model given its age can widen its estimate. Dropping at 90 s would remove 2% of run time, when riders most want an answer; 90 s becomes S4's alert threshold instead. Past 10 minutes (under 1% of run time) the service falls back to the schedule (S5). `as_of` applies the batch features' limit, so training and serving apply the same rule.

**Training and serving read the same inputs.**

- **S3 reads pings from Postgres at first.** A Redis cache fed from the stream could hold pings that never reach `positions`, which training never sees. A cache comes later, filled from the table.
- **Accepted by design:** backdated pattern versions, an experiment's simulated batch history, and CTA's request time as t in the benchmark.
- **S3 owns the check:** it logs every feature vector served with t, recomputes them nightly from the tables, and counts differences per feature.

**Only the (run, t) grain is stored; rows for the stops ahead are expanded on load.** The expensive work (pings known at t, the bus ahead's `label_run`, trip match, pattern version) depends on the bus and t, not the stop: about 460,000 rows a weekday. The per-stop part is a join with the pattern's stops and the labels, about 25 stops a grid point. Full rows would be about 2.9 GB a day.

**The (run, t) rows are Parquet, one file per service day, as Dagster asset partitions** in S3-compatible object storage, set through a Dagster storage setting.

- A day is recomputed only when a feature or labelling rule changes, which Dagster's staleness shows.
- A training set is a window of days, partitioned by end date with the window size in its identity, plus the batch features.
- Every file is recomputable from Postgres.
- DuckDB can query the Parquet in place, and ClickHouse or Trino can read it if that's outgrown: the start of note 0004's analytics store.
- Postgres keeps what has to be live: positions, `departure_seen`, `run_trip`, patterns, GTFS and the batch features' small tables.
- **Access uses the standard AWS settings**, so boto3, DuckDB and PyArrow need no store-specific code. `.env` holds only `GARAGE_CREDENTIALS_FILE`, the host path of an AWS credentials file (unquoted values: quotes are sent as part of the key). Compose mounts it as a secret, like the Bus Tracker key, and sets:

  | variable | value |
  |---|---|
  | `AWS_SHARED_CREDENTIALS_FILE` | `/run/secrets/garage_credentials` |
  | `AWS_ENDPOINT_URL` | the store's S3 endpoint |
  | `AWS_REGION`, `AWS_DEFAULT_REGION` | `garage` (boto3 reads only the second, and signs for `us-east-1` without it) |
  | `FEATURES_BUCKET` | `chicago-streets` |

  Clients use path-style addressing, set in code.

**#54 splits train and test by service day, never by row.** Rows within a run are strongly correlated. To use fewer rows, sample runs.

**Geometry between stops is out.** Distance left needs no shape. A position check between stops is [#68](https://github.com/joshuahaddad/chicago-streets/issues/68), next if #54's errors cluster on long express stretches.

## How the features are checked

- **No future inputs.** For every feature, the rows known at t are the same when the inputs known after t are taken away. The test finds the features by their contracts, so a new one is covered without being listed.
- **No later GTFS feed.** A test with a feed fetched after t covering the same date.
- **`as_of`** has its own test: an ask gets the newest row known by t, and null when there is none or it is too old.
- **Sizing and time**, measured on a weekday: rows, Parquet bytes, and compute time, targeting under 10 minutes a day. If needed, label each run's pings once in order and read off what was known at each t.

## Alternatives

- **Feast for everything.** Per-bus features need a push source and rolling windows outside Feast, and its join can't apply `inserted_at` ≤ t to an event-time source.
- **Feast for the batch features.** On 100,000 asks its join gave the same values as `as_of`, and its online store has no use yet.
- **t at each ping.** Every row sees a ping of the same age.
- **Joining positions on `tmstmp`.** A ping that landed hours late would look known on time.
- **A `known_at` column on `arrivals`.** Serving has no `arrivals` until the nightly rebuild.
- **Dropping pings past 90 s.** Throws away a lower bound for 2% of run time.
- **Hourly batch features.** 24 restatements a day of figures that barely move.
- **Storing full training rows.** About 2.9 GB a weekday for a cheap join.

## Tradeoffs

- Every training load does the expansion, in exchange for about 25 times less storage.
- Stale pings lean on the model to learn what an old ping is worth; #54 can check its errors on that 2%.
- Backfilled batch rows can't answer questions from before they were written, so a new feature has no stored history. `simulate` gives an experiment one, and reads the days' pings again each time.
- `simulate` assumes that every build was on time, so it can use a value on a morning when serving's build was late or failed.
- Rebuilding a day doesn't correct the values that training on past dates sees. A changed rule reaches those only through `simulate`.
- A batch value's age counts from when it was written, so one that landed late, up to 2 days, is used for 2 days more.
- About ten days of rows sit on backdated pattern versions, flagged, not excluded.
- Running `label_run` over the bus ahead at each grid point costs compute, for one code path.

## Open questions

1. **Grid spacing:** 2 minutes, or 3 to match CTA (11.4M against 7.6M expanded rows a weekday).
2. **N weeks** for same hour and weekday, and when "this time last year" turns on.
3. **CTA's prediction type** (`typ`): arrival and departure differ only at a run's first stop, so #54 keeps first stops apart.
4. **If Feast is added, whether its online store enforces `ttl`** on read, tested in #19's toy repo.
5. **Stops with no label get no row:** the 5.8% unlabelled sit at a run's start and end.
6. **A position-check feature** from #68, once it exists.
