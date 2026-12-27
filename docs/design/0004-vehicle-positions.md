# 0004: Vehicle positions into Postgres

## Context

[#4](https://github.com/joshuahaddad/chicago-streets/issues/4) polls Bus Tracker's `getvehicles` on a schedule and stores the positions in Postgres, in Docker Compose. A repeated observation must never add a row.

What it builds on:

- The client from note 0002. `CTABusAPI.get_vehicles` takes up to 10 routes and makes 1 to 4 requests. [#24](https://github.com/joshuahaddad/chicago-streets/issues/24) changes it so that each request carries its own record: its arguments, response body, `polled_at` and HTTP status. Every client error carries the records of the requests it sent.
- The GTFS schedule from note 0003. It owns the trip match and tells the poller when an empty route next runs.
- A bus reports about every 30 s. In recorded polls, every vehicle's latest `tmstmp` was 3 to 32 s old.
- `tmstmp` is local time with no offset. `to_utc` (in `fields.py`) turns it into naive UTC, using the request's `polled_at` to choose between the two readings of the repeated autumn hour.
- The key allows 100,000 requests a day. All bus routes, in groups of 10, are 13 requests a poll: about 37,000 a day at one poll per 30 s, before retries. Predictions share the key and aren't polled by #4.

## Decisions

**A position's key is `(vid, tmstmp)`, and `tmstmp` is a `timestamp` in naive UTC.** A bus has one position at a time. A poll between two reports gets the same record again, with the same `tmstmp`. Anything shown to a user is converted by the app. A surrogate ID would only be a hash of the same two fields.

**Every table a request writes has a key taken from the request, and every insert is `ON CONFLICT DO NOTHING`.** That makes any replay harmless: a second poll before a bus reports again, a retried write, a redelivered stream entry, or a rebuild from raw bodies.

- **A poll** is the scheduler dispatching one group of routes, one `get_vehicles` call. `poll_id` is a hash of the group's arguments and the time of dispatch. It exists before the first request is sent.
- **A request** is one HTTP attempt within a poll. `request_number` is its attempt number, 1 to 4. A restart mid-poll can't collide: the next dispatch has a new `poll_id`.
- **The request log** has one row per request, keyed `(poll_id, request_number)`. It holds no positions. A request that raised still gets a row. Positions and raw bodies reference it.
- No key is minted by Postgres. A sequence or an insert time is new on every insert, so a redelivered request would add a second log row and a second raw body that claim a request CTA saw once. `inserted_at` is kept as an ordinary column.

**A request is written as one transaction: its log row, its raw body and its positions.** A request is the smallest complete unit, and features are per bus, so no snapshot across routes is needed. A failed write rolls back all three.

**A Redis Stream sits between fetching and writing, in two processes.**

- The poller fetches and `XADD`s each request's record. It never writes to Postgres.
- The writer reads with a consumer group (`XREADGROUP`), commits each request, then `XACK`s it. An entry read but not acked stays pending, so a writer that dies mid-write reads it again on restart, and the keys make that harmless.
- Redis runs with `appendonly yes` and `appendfsync always`. At under one `XADD` a second, an fsync per write costs nothing measurable, and a Redis crash loses no `XADD` that Redis has confirmed.
- If Redis is down, the poller keeps records in a bounded in-memory buffer (`queue.Queue`) and retries the `XADD`. A poller restart during a Redis outage loses that buffer. This loss is accepted: it needs two failures at once.
- Two processes, so each fails and restarts on its own: a writer stuck on a slow Postgres can't delay a poll. They run as two Compose services built from one image, each with its own `command`, by Docker's one-process-per-container convention.

**A stream record is the request's record from #24, plus `poll_id` and `request_number`** (`PolledRequest` in `ingest/bus_tracker/writer.py`). The record carries the rows the client parsed from its body (`parsed`, note 0002), so the writer writes them without parsing. A rebuild from raw bodies still needs the body and that request's `polled_at`. A replay with the wrong `polled_at` reads a repeated-hour `tmstmp` an hour off, and `DO NOTHING` would then drop the bus's real report at that time without an error. A record never holds the API key, since the arguments are stored without it.

**A stream entry is JSON, and leaves the stream once written.** The entry holds the stream record in one field: the body as base64, times as ISO strings, and each vehicle as `Vehicle.to_json_stored` writes it, so the stored format lives with the record type. The writer acks and deletes an entry together, once its transaction commits, so the stream holds only entries not yet written. A `MAXLEN` cap was rejected: a writer down long enough would lose entries not yet written.

**The stream is bounded by memory, not by `MAXLEN`.** Redis runs with `maxmemory 4gb` and `noeviction` ([#50](https://github.com/joshuahaddad/chicago-streets/issues/50)). Without a cap, a long Postgres outage grows the stream until the host's OOM killer picks a process, and that may not be Redis.

- How long a Postgres outage the cap holds is `redis_headroom_days` in the `ingest_daily` view, worked out for each day from the bodies it received. An entry's memory is a fixed multiple of its raw body (base64, plus the parsed vehicles); the view's migration has the ratio and when it was measured. Measure it again if the entry's format changes.
- At the cap, Redis refuses `XADD` with an OOM error (`OutOfMemoryError` in redis-py, a `RedisError`). The sender retries every second, as it does when Redis is down, and its one log line names the error. The poller's daily count and `last_request` writes are refused too, and they fail open. The buffer fills in about an hour, then `poll` blocks and no group is dispatched. Positions from then until the writer drains the stream are never fetched: CTA has no replay.
- A full Redis still serves reads, acks and deletes, so the writer drains it as usual, and `XADD` succeeds again once a few entries are gone. Two of the writer's own writes would block that drain, and neither does. A full Redis refuses `XGROUP CREATE` even for a group that exists, so a writer started then looks for the group instead. It also refuses the move to `positions-dead`, so that entry stays pending and is moved on a later pass, once the entries behind it have made room.
- The append-only file is bounded by the same cap. Redis rewrites it once it has doubled since the last rewrite (and is at least 64 MB), so at the cap it is at most about twice the stream, plus a new copy while a rewrite runs. The disk has 300 GB free. The rewrite's fork copies only the pages written while it runs (1.3 MB at the last rewrite), and `vm.overcommit_memory` is 1 on the host, so the fork of a full Redis isn't refused.
- An alert on `XLEN positions`, normally 0, belongs with S4's observability work.

**An entry that can never be written is set aside after 5 deliveries.** Such an entry (one Postgres refuses, or JSON that doesn't decode) would otherwise stay pending and block every entry behind it. After its 5th delivery the writer moves it to `positions-dead` with its error's class name, then acks and deletes it.

- A delivery is counted on every read, whether or not Postgres answered. So the writer reads only after `SELECT 1` succeeds, and a lost connection (`OperationalError`) ends the pass and leaves the entry pending. Otherwise a Postgres outage would deliver every pending entry 5 times and set them all aside.
- Entries are read one at a time, so an outage mid-pass counts against one entry only.

**Each process recovers its own unfinished work on start.** Redis replays its append-only file itself.

- The writer reads its own pending entries first (from ID `0`), then new ones. There is one writer under a fixed consumer name, so a restarted writer finds its own pending entries and needs no `XAUTOCLAIM`.
- The poller reads `last_request` per group from a Redis hash, then polls as usual. If Redis is down at start, it waits a fixed `min_gap` before the first poll and uses the buffer.

**The poller decides when to request again from what it holds, not from a fixed timer.**

- Groups are fixed, up to 10 routes each, busy routes together.
- A group's next request is at `max(last_request + min_gap, max(tmstmp) + 30 s)`. A rule on `tmstmp` alone could fall behind the clock on a stopped route and loop.
- `last_request` lives in Redis, so a poller that crashes and restarts still keeps `min_gap`. `max(tmstmp)` is relearned from the first response.
- An empty group waits for its next first departure in the GTFS schedule in force (note 0003), or an hour if no schedule is loaded.
- Requests run concurrently in a thread pool over the sync client, so one stuck request doesn't stall the rest. They share little: the Redis counter and hash are atomic on the server, each group writes only its own field, and the buffer is a `queue.Queue`.

**The daily count lives in Redis.** Each call `INCRBY`s its request count after it returns. The day is assumed to end at Chicago midnight, and that is confirmed if `DailyLimitExceeded` is ever hit. The count fails open: if Redis is down, polling goes on, and the request log can rebuild the count.

**One poller.** It only feeds the database. More than one would need a use case.

**Raw bodies are stored in Postgres as `bytea` with `COMPRESSION lz4`, keyed `(poll_id, request_number)`.** They exist to rebuild positions if a parsing bug is found. They are the project's lake: data as the source sent it, which needs a parser to read, moved to cheap storage past some age.

**No indexes beyond the keys to start.** Indexes are added when the feature queries are known. Every index makes every insert pay for some reads.

**Plain Postgres 18.** TimescaleDB is a middle ground between an OLTP and an OLAP database. If that distinction matters, the two are separated entirely: a columnar store downstream for analytics, shaped like the warehouse an ML team would have. TimescaleDB also adds licensing considerations (compression, retention and continuous aggregates are under the Timescale License) and fixes the project at Postgres 18 or lower.

**Standard tools:** psycopg 3 (sync) for Postgres, redis-py for Redis, Alembic for migrations (plain SQL through `op.execute`, no ORM models), and testcontainers for a real Postgres and Redis in tests, locally and in CI.

## Alternatives

- **Deduplication in the app alone.** It is lost on restart and can't see a redelivered write. The app does keep what it needs to schedule, but uniqueness is the database's job.
- **An in-memory buffer as the only fallback.** A restart while Postgres is down loses everything buffered. Rejected: that gap isn't acceptable.
- **A write-ahead spool on disk.** It catches a kill mid-write that an error-only spool misses, but replay, ordering, fsync and a test per crash point would be a hand-rolled write-ahead log. A Redis Stream is the standard tool for that slot, and Redis is already in the stack.
- **One process with concurrency inside, or two processes in one container.** One process lets a slow write share a failure with polling. One container needs a supervisor to start and restart both.
- **IDs minted by Postgres** (`bigserial`, insert time). They aren't known while Postgres is down, and they make a redelivery look like a new request.
- **Seeding the scheduler from Postgres.** `max(tmstmp)` doesn't stop an immediate re-poll after a crash; only `last_request` does. It would also make a poller restart depend on Postgres.
- **An async port of the client.** It would need the client, retries and tests ported and verified live again. Async is easier to get wrong without experience: one blocking call freezes every task. It stays a candidate for S3, where FastAPI's async handlers are the subject.
- **`appendfsync everysec`.** It loses up to a second on a Redis crash, to save a cost #4 doesn't incur. At this rate fsync-per-write stays cheap well past every CTA route; it matters at around a thousand writes a second per node.
- **TimescaleDB.** See its decision above.

## Tradeoffs

The stream adds a service and a second process to buy a write path where neither a Postgres outage nor a kill mid-write loses data. In exchange, Redis is now on the write path, and losing it and restarting the poller together loses the buffer. Keys taken from the request make every replay harmless, at the cost of hashing at dispatch. Full raw bodies give a parser bug a way back, at the storage cost `ingest_daily` reports as `stored_body_gb`. Starting with no indexes keeps inserts cheap until the feature queries say what they read.

## Open questions

1. **The `poll_id` serialization**: how the arguments and dispatch time are written before hashing.
2. **`min_gap`**, and the buffer's `maxsize` with what happens when it fills: drop the oldest, drop the newest, or stop polling.
3. **Raw bodies offline**: the age at which they move, the format, and where they go.
4. **Growth**: about 1.9M positions a day on all routes (est.), and the compressed size of raw bodies. The day-long run replaces both estimates.
5. **httpx across threads**: whether one `httpx.Client` is shared by the pool or each thread gets its own. Checked against httpx's documentation at build time.
6. **Predictions**: their share of the daily budget, decided with S2's features. Decided for #54 (2026-12-18): a separate service, `ingest/bus_tracker/cta_predictions.py`, asks by vehicle for every bus in service every 3 minutes, about 36,000 requests a day measured on 2026-12-17 (every 2 minutes would be about 54,000). It stops for the day once the day's count, all services together, reaches 90,000, and also when Redis can't be read.

Settled in the build:

- **The #24 record.** Note 0002 has its fields; a timed-out request records no body and no status. Each record also carries its parsed rows (#32).
- **The schema** (#31). Tables `request_log`, `raw_body` and `positions` (not `position`, a SQL keyword). `poll_id` is a `uuid` made with `uuid5`, `params` is `jsonb`, and `positions` has a column for every `Vehicle` field.
- **The writer** (#33). `write_request` commits one request's three inserts in one transaction.
- **Stream retention** (#34). An entry is deleted once acked; no `MAXLEN`.
- **A full Redis** (#50). Capped at 4 GB with `noeviction`; see the stream's bound above.
