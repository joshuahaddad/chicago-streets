# 0003: GTFS schedule

## Context

CTA publishes its schedule as a GTFS feed at `https://www.transitchicago.com/downloads/sch_data/google_transit.zip` ([GTFS page](https://www.transitchicago.com/developers/gtfs/)). [#5](https://github.com/joshuahaddad/chicago-streets/issues/5) loads it into Postgres so that positions can be joined to the schedule in force when they were observed.

The schedule answers one question: which trips run on a given date, and at what planned time each reaches each stop. Every user asks a version of it:

- The poller ([#4](https://github.com/joshuahaddad/chicago-streets/issues/4)) asks when a route should be reporting, an aggregate of the planned stop times: first departure to last arrival, with padding.
- Features for the arrival model ask what the plan was for a bus's trip at a stop, as known when the position was observed.
- The service asks the same of today's schedule.

Facts about the feed (checked 2026-11-29):

- The zip is about 51 MB. The server sends `Last-Modified` and an ETag, and answers a conditional GET with 304. The ETag is built from the file's timestamp, so a re-upload of identical bytes looks new. The feed has no `feed_info.txt`, so no version or dates of its own.
- About 3.16M `stop_times` rows, 55,000 trips, 11,000 stops, 124 bus and 8 rail routes. About 0.5 GB a version in Postgres. `COPY` loads `stop_times` in about 5 s, plus about 6 s to build its key.
- Mobility Database archives every version ([mdb-389](https://mobilitydatabase.org/feeds/gtfs/mdb-389)). In 2026 a new feed came every 20 to 56 days, though CTA's page says every week or two. Each feed starts before it is published: the feed published on 10 November covers 29 October onwards, and rewrites dates the previous feed also covered.
- A schedule period ("pick") prefixes every trip, block and shape ID with its number. Between picks 681 and 682 every bus trip kept its `schd_trip_id` (a CTA column outside the standard: the trip ID without the prefix), 90.5% kept identical stops and times, and 14 of 124 routes changed.
- Times count from the start of the service day and can pass 24:00 (the latest is 25:30:00).
- MobilityData's validator reports 53,208 errors on the current feed, all one code (`equal_shape_distance_diff_coordinates`, a cosmetic flaw in shape points).
- CTA's terms limit use to "assisting mass transportation riders or promoting public transportation". An arrival service for riders fits.

How live data joins the schedule: Bus Tracker's `rt` is GTFS's `route_id` and `stpid` is `stop_id`. `pid` maps to `shape_id` as `682` plus the pid padded to five digits, so a six-digit pid has no shape. `tatripid` matches no `trip_id`. Route, service date (`stsd`), scheduled start (`stst`) and `pid` identify a trip uniquely across all 45,598 bus trips. These were checked on one route on one day; the build re-checks them on recorded polls.

## Decisions

**A version is a full copy of a feed.** Every row of every file is stored again with each feed, tagged with its `feed_id`. Feeds come about monthly, so this is about 5 to 6 GB a year. Storing each distinct row once would save most of that, but a row a later feed drops would need a tombstone, every load a diff, and every as-of query a merge of the two: type 2 slowly changing dimensions with extra steps. With full copies the as-of query filters on one `feed_id`, and a change log or a "schedule age" feature can still be derived later by diffing consecutive copies.

**A feed's ID is a hash of the files inside it.** Each file's bytes are hashed, and the hashes combined in filename order. Neither the zip's bytes nor its file order affects the ID, so a re-upload, a re-zip, a retried load, a backfilled copy of a feed already fetched and a manual reload all produce the same ID. The fetch job skips a feed whose ID is already in the versions table, before touching `stop_times`.

**Each feed keeps two times.** `published_at` is the server's `Last-Modified`. `fetched_at` is when the job fetched it. A feed backfilled from the archive takes the archive's date for that version as its `fetched_at`.

**The as-of query uses `fetched_at`.** For an observation at time T on service date D, the schedule is the newest feed fetched at or before T whose service dates cover D. `fetched_at`, not `published_at`, is when the project could have used the feed, so a feature rebuilt for training matches what the service had live. The other reading (the newest feed for date D, whenever fetched) is how CTA rewrote its plan, a question for analysis, not features.

**One load is one transaction.** The versions row and every table's rows commit together. If the load dies, everything rolls back, the ID with it, and the next run loads the feed again. Until it commits, other sessions don't see the new feed, so the poller never reads half a feed.

**Every file in the zip is loaded.** Rail rows included, as in the feed.

**Stop times are stored as integer seconds from the start of the service day.** A stop time has no date: a trip runs on every date its service lists, so real times at load would mean one row per trip per date (about 125M rows a feed). The as-of lookup knows the date, and converts: GTFS counts a service day from noon minus 12 hours, which is right across clock changes. The lookup returns naive UTC, the repo's rule (note 0002), so no reader sees 25:30:00.

**The fetch runs daily on the home server, as a scheduled job.** A conditional GET costs one small request when nothing has changed. CTA's terms and the repo's rule keep the data off GitHub, and GitHub's runners can't reach the database. Every fetched zip is kept, compressed, on the home server (about 0.5 GB a year), so a version can be reloaded without the archive.

**A bad feed is refused, and the last good one stays in force.** A feed is refused if:

- the validator reports errors outside a list of codes known to be harmless;
- it doesn't cover its own `fetched_at` onwards for some weeks, unless it starts later and the feed in force covers the gap;
- its row counts fall outside some range of the previous feed's.

A bus route in the previous feed and missing from the new one is a warning to review, not a refusal: CTA retires routes. When a feed is refused, the as-of query keeps finding the newest feed that loaded.

**A refused feed is recorded, so it isn't downloaded again** ([#49](https://github.com/joshuahaddad/chicago-streets/issues/49)). A load that fails rolls back its `gtfs_feed` row, so If-Modified-Since would still name the newest loaded feed, and CTA would serve the same 51 MB broken zip every day until it published a new one. So when `load_feed` raises `GtfsFeedError`, the fetch writes a row to `gtfs_feed_refused` after the rollback: the feed ID, CTA's `published_at`, `fetched_at`, and the error's class and message. If-Modified-Since becomes the newest `published_at` across both tables. It is CTA's time, not ours, because CTA compares it with its own Last-Modified. The run exits 1 and logs that the feed is skipped until CTA publishes a newer one.

- Only a refusal is recorded. A failed download, a body that isn't a zip (likely a maintenance page) and a Postgres failure record nothing, because a retry the next day could fix them.
- The refusals have their own table, not a status column on `gtfs_feed`, so the as-of queries stay unchanged and can't pick a refused feed. A row is one refusal, keyed by feed and `fetched_at`.
- A feed sent with no Last-Modified is recorded with a null `published_at`, which doesn't move If-Modified-Since, so it is fetched and refused again each day. `fetched_at` is our clock and isn't used instead: if it ran ahead of CTA's, a newer feed would get a 304. CTA has sent Last-Modified on every fetch so far.
- To load a refused feed on purpose, for example after `TABLES` accepts a new column, call `load_feed` on its kept zip, or delete its `gtfs_feed_refused` row so the next run fetches it again.

**#5 owns the trip match, as a lookup computed when it's needed.** The lookup takes route, service date, scheduled start and `pid`, and returns the trip as of time T. Positions store its inputs, which `Vehicle` already carries. The match is not written onto positions at insert: a feed loaded later, backfilled or reloaded, would leave those matches wrong. Note 0008 replaced the lookup with a table: `run_trip` stores each run's trip in each feed covering its day, with the feed's `fetched_at`. The pick is still `pick_trip` in `ingest/gtfs/schedule.py`.

**The poller schedules a route's first poll of the day from the schedule.** An empty route waits for its next first departure in the schedule in force, or an hour if no schedule is loaded. This is #4's decision; it is here because it makes the schedule a dependency of the poller.

## Alternatives

- **Storing only changed rows** (type 2 slowly changing dimensions, or insert-only with tombstones). Saves most of 5 to 6 GB a year, at the cost of a diff per load and a harder as-of query. Rejected for now; full copies can be converted later, since nothing is lost.
- **A sequence or `fetched_at` as the feed's ID.** A repeat would get a new ID, nothing would conflict, and the copy would be stored twice.
- **Hashing the zip's bytes.** A re-zip of identical files changes them.
- **The trip match written at insert.** Simpler to query, but wrong for any feed loaded after the position.
- **Refusing a feed on any validator error.** Every current CTA feed would be refused.

## Tradeoffs

Full copies trade about 5 to 6 GB a year for an as-of query that filters on one ID and a load with no diff. Taking `fetched_at` as when a feed became known makes training match serving, at the cost of an assumption for backfilled feeds. Computing the trip match when it's needed keeps it right when feeds arrive late, at the cost of a join each time features are built.

## Open questions

1. **Point-in-time features in practice.** The owner wants to build them through a feature store (Feast or similar) in the arrival-model and service sprints, rather than by hand. How the as-of query becomes a feature store's point-in-time join is for that design.
2. **GTFS-realtime.** CTA runs a [beta GTFS-realtime service](https://transitdata.transitchicago.com/) (vehicle positions, trip updates, alerts) for bus and rail in one feed. A request without a key gets HTTP 200 with an error body. Public projects that use it report `trip_id`s in the static feed's format, joining about 90% of live trip IDs straight to static trips, with the unmatched ones looking like rail ([an analysis](https://github.com/zackroder/gtfs-rt-bus-dispatch/blob/main/.agents/FEED_ANALYSIS.md)). That would replace the trip match with a join on ID. Against it: it needs its own key (one report says a Bus Tracker key is rejected), states no update rate, quota or uptime, and would need a second poller. Unknown: whether it fills `start_date` and `start_time`, whether its vehicle ID is Bus Tracker's `vid`, and whether its trip IDs switch picks on the same day as the static feed. One keyed request would settle all three.
3. **`origtatripno` and `schd_trip_id`.** Whether a live field equals `schd_trip_id`, which would make the match one join. One recorded poll answers it.
4. **Refusal thresholds.** The validator codes known to be harmless, how many weeks a feed must cover, and the row-count range.
5. **Six-digit pids.** They have no shape, so the match's tie-break on `pid` doesn't apply to them. How often they occur and what breaks their ties.
6. **The scheduled job.** Its form on the home server (cron, a systemd timer, a container) is a change to the host's own configuration, outside this repo.
