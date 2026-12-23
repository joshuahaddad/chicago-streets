# 0008: Derived facts as they were known

## Context

Note 0007 builds point-in-time features for [#53](https://github.com/joshuahaddad/chicago-streets/issues/53): every input is joined on when it became known. Its first build ([#72](https://github.com/joshuahaddad/chicago-streets/pull/72), closed unmerged) did that by working everything out again inside the feature job. For every service day it loaded raw positions, put each ping on a pattern version, matched each run to a GTFS trip with a batched copy of `match_trip`, and re-ran note 0005's `label_run` on every run at every 2-minute grid point (about 630,000 times a day) to find the departures known at t. Ingestion-side work and feature work were one step, and trip matching had two code paths.

This note puts a layer between them. Features then only read tables and join them as of t.

| layer | what | examples |
|---|---|---|
| L0 | what was ingested, append-only | `positions`, `pattern_version`, `pattern_point`, `gtfs_*`, `request_log` |
| L1 | facts derived from L0 by a rule, with when each became known | `departure_seen`, `run_trip` (this note) |
| L2 | features at t: as-of joins over L0 and L1, then one function | note 0007 |
| L3 | training sets: L2 joined with the target | note 0007 |

Measured on Thursday 2026-12-17 (read only). Each of the day's runs was relabelled at every ping commit, on the pings committed by then, and compared with its final labels:

| | |
|---|---|
| runs / pings / departures | 18,629 / 2,089,180 / 1,066,394 |
| departures whose value never changed after first appearing | 1,066,157 (99.98%) |
| departures that appeared and later disappeared | 0 |
| times the labels known at T weren't a prefix of the final labels, in order | 0 |
| revisions | 237 |
| known exactly at the commit of the first ping after the departure | 99.6% |
| departure to known, p50 / p90 / p99 | 25 / 44 / 91 s |

The 237 revisions have two causes:

- **The start rule moving** (198). A bus creeping at its terminal moves `first_stop_start` later as pings arrive, and earlier pings drop out. 131 changed `arrived_at` only. 64 moved the first stop's departure, by 91 s to 23 min.
- **Late pings** (39, in 29 runs, all in one hour). A ping committed after a later one gets placed before it, and the departure beside it is re-interpolated. Most moved under 13 s.

That check used `position_version`, which knows each version's final `last_seen`. It tested the labeller alone, not the version gaps described below.

`positions` is 25.7M rows and 5.3 GB with its indexes (2026-12-20).

## Decisions

**Every table that features read has one shape: a key, values, and `known_at`. Rows are only appended, and a change is a new row with a later `known_at`.** An as-of read at t takes, for each key, the newest row with `known_at` ≤ t. This is the rule note 0007 already set for batch features, now applied to every input. A feature never needs to know how an input was built, only that one join rule applies.

L0 already has this shape. Nothing is copied:

| table | key | `known_at` |
|---|---|---|
| `positions` | `(vid, tmstmp)` | `inserted_at` |
| `pattern_version` | `(pid, first_seen)` | `first_seen` (the fetch time) |
| `gtfs_feed` and its rows | `feed_id` | `fetched_at` |

**L1 holds only what L0 can't answer through a join: `departure_seen` and `run_trip`.** Both are tables, each rebuilt one service day at a time by its own builder in the `labels` package.

- **No ping table.** Which version a ping is on is an as-of join of `positions` and `pattern_version` (below). Storing it would copy 5.3 GB to record nothing new.
- **No views in L1.** A departure needs the labeller, which is Python and stateful, so it can't be a view. `run_trip` could be one, but then a trip match would come from SQL and a departure from Python, two ways to build a fact. Python builders and one shape keep the derivation in one place.

**A ping's version, as known at T, is one rule shared by the builder and features.** It is the pid's newest version with `first_seen` ≤ `tmstmp`, unless a later version of that pid has `first_seen` ≤ T and `tmstmp` is after this version's `last_seen`. Then the ping falls in a gap and has no version, as in note 0006. Until the later version is fetched, nothing shows that the pattern changed, so the ping is placed on the old version. Once it is fetched, the departures it gave are withdrawn (below). A version's `last_seen` is final once a later version exists. So at T, this rule uses only what was known at T, and with everything known it gives exactly what `position_version` gives.

**`departure_seen`: every departure as each new piece of data revealed it.** It is keyed `(stsd, vid, stst, stpid, visit, known_at)`, with `pid`, `version_first_seen`, `seq`, `arrived_at`, `departed_at`, `bracket_s`, `pattern_gap_s` and `pattern_backfilled`.

- **How it's built.** For each run, the builder steps through every time T when an input changed: each ping's `inserted_at`, and each `first_seen` of a pid the run is on. At each T it labels the pings known at T, with the versions known at T, and compares the result with the previous step. A new or changed departure is a row with `known_at` = T. An unchanged one writes nothing.
- **A departure that disappears is written as a row with `departed_at` null.** None disappeared on Dec 17, but that check couldn't see version gaps, and a gap found later withdraws departures by design. One nullable column keeps the as-of read correct.
- **Revisions are rows, not special cases.** The start rule's 64 first-stop moves and the late pings' 39 become later rows, and an as-of read gets each value that was known at the time.
- **Labels are read from `departure_seen`, not from an `arrivals` table**: for each key, the newest row, if its `departed_at` isn't null. The last step of the replay has every input, so this read gives exactly what `label_run` gave in `arrivals`. There is then one labeller run and one table, and the target can't use a different version rule from the features. The read is a query in `datasets.labels.load`, its one reader, and not a view: changing the rule is then an edit and not a migration. The `arrivals` builder and its table are removed in the same change ([#85](https://github.com/joshuahaddad/chicago-streets/pull/85)), with their callers moved to that read.
- **`pattern_gap_s` and `pattern_backfilled` are for the target only.** They are computed from the full fetch history, as now, for #54 to decide which rows to exclude. Features never read them.

**`run_trip`: each run's trip in each feed covering its day.** It is keyed `(stsd, rt, stst, pid, feed_id)`, with `trip_id` (null when no single trip matches) and `known_at` = the feed's `fetched_at`. The pick is `pick_trip`, read from one batched query per feed, as #72's `trip_starts` did. There is one row for each pid a run reported, because the trip pick depends on the pid. `match_trip` has no callers outside its tests, so it is removed in the same change. The feed in force at t is then the newest `run_trip` row with `known_at` ≤ t: the same as-of read as everything else.

**One builder per table, rerun safely.** Dagster builds each table as its own daily asset, `departure_seen` and `run_trip` in `orchestration/definitions.py`. Each asset calls its table's `rebuild_day` (`labels/departure_seen.py`, `labels/run_trip.py`), which replaces that day's rows in one transaction, as `arrivals` did. There is no `known` package and no builder command. "Append-only" describes how data arriving changes the history. When a rule changes, the history is rebuilt as if that rule had always been in place, so rebuilding days is how a rule change takes effect. A day is built after its 30-hour position window closes.

**The replay is one function of the inputs known by T.** For a run, it takes the run's pings with `inserted_at`, and the versions, and gives the rows. The day builder calls it with history. Serving (S3) can call it each time a ping is committed, and get the same rows a day later. How S3 runs it is S3's design.

## What L2 gets

Features at t read four kinds of input, each with an as-of read: pings (`positions`, `inserted_at`), versions (the rule above), departures of this bus and the bus ahead (`departure_seen`), and the trip and its scheduled stop times (`run_trip`, then that feed's `gtfs_stop_times`). Nothing in L2 labels, matches or resolves anything. Per-stop features (distance left, the bus ahead's stretch time) go in the same function as per-bus ones, so serving doesn't need #72's SQL expansion. That is note 0007's revision, not this one.

## How it's checked

- **The final state equals today's labels.** For every built day, the labels read from `departure_seen` equal `label_run` over `position_version`, row for row. Built days were compared with the `arrivals` table before it was dropped.
- **An as-of read equals the replay at t.** Tests, and a sample of t on a production day: `departure_seen` as of t equals `label_run` on the pings and versions known at t. Breaking the version rule to use `last_seen` early, or the replay to use all pings, must fail it.
- **A version gap withdraws departures.** A test: a ping in a gap is placed on the old version until the new version's `first_seen`, and from then its departure is a null row.
- **`run_trip` agreed with `match_trip`** on every run of four production days, before `match_trip` was removed. Production has one feed, so a later feed is covered by a test.
- **Counts per day:** rows, revisions by cause (late ping, start rule, version gap), null rows, and build time. Dec 17's replay took 6 min with 5 workers, against 34–73 s for today's `arrivals` rebuild.

## Alternatives

- **Views for L1 where SQL can express it.** Two ways to build a fact, and the trip pick would be written once in Python for tests and once in SQL.
- **A `ping_resolved` table.** Copies `positions` (5.3 GB) for a join the version rule already does.
- **A `known_at` column on `arrivals`, one row per departure.** It can't hold a revision, and it puts a time on a value that was only final later.
- **Labelling at each grid point inside the feature job** (#72). Ingestion-side work mixed into features, about 630,000 relabels a day, and a feature job no one else can reuse.
- **Keeping `arrivals` as its own table next to `departure_seen`.** Two builders of one fact, which could drift apart.

## Tradeoffs

- A day's build goes from about a minute to about 6 minutes with 5 workers, because each run is relabelled at every ping commit. Labelling only from the first change onwards is the way to speed it up if needed.
- The backdated first versions (Dec 5–15, note 0006) have `first_seen` earlier than when they were really fetched, so their `known_at` is too early. They are flagged with `pattern_backfilled`, as in note 0007.
- `pattern_gap_s` and `pattern_backfilled` don't follow the `known_at` rule. They are kept for the target and must not become features.
- Revisions at the first stop are real: until the start rule settles, the first stop's departure can move by minutes. Note 0007 already keeps first stops apart (its open question 3).

## Open questions

1. **How often version gaps withdraw departures.** Dec 17's check couldn't see it. The first built days will count it.
2. **The 0.4% known later than the first following ping.** Probably the start rule waiting for the second stop. The builder's counts will show it.
3. **Whether `arrived_at`'s revisions are worth rows.** 131 of 237 revisions changed only `arrived_at`, which no feature reads yet.
