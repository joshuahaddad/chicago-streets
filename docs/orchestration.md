# Orchestration

Dagster builds what is derived from the ingested tables, and fetches the GTFS schedule each day. Each of these is an asset in [`orchestration/definitions.py`](../src/chicago_streets/orchestration/definitions.py), and Dagster records every build of it, retries a failed one and shows which service days are missing. [Note 0007](design/0007-point-in-time-features.md) chose it.

| Asset | Partition | Builds | When |
|---|---|---|---|
| `gtfs_feed` | none | [`ingest/gtfs/fetch.py`](../src/chicago_streets/ingest/gtfs/fetch.py) `fetch_and_load`: one conditional GET for CTA's schedule, and a load when CTA has published a newer feed ([note 0003](design/0003-gtfs-schedule.md)). | 04:00 Chicago time, every day |
| `departure_seen` | service day (`stsd`), from 2026-12-04 | [`labels/departure_seen.py`](../src/chicago_streets/labels/departure_seen.py) `rebuild_day`: the day's rows in `departure_seen`, replaced in one transaction. About 19 minutes for a weekday. | 07:30 Chicago time, for the day that ended at the last midnight |
| `run_trip` | the same | [`labels/run_trip.py`](../src/chicago_streets/labels/run_trip.py) `rebuild_day`: the day's rows in `run_trip`, replaced in one transaction. | the same |
| `route_speed` | the same | [`features/route_speed.py`](../src/chicago_streets/features/route_speed.py) `route_speed_day`: each route's speed that day, a batch feature. [`datasets/route_speed.py`](../src/chicago_streets/datasets/route_speed.py) adds the rows in one transaction. A day built again gets new rows, known from then, and keeps its first ones. | the same |

A departure's label is its newest row in `departure_seen`, unless that row withdraws it ([note 0008](design/0008-known-facts.md)). [`datasets/labels.py`](../src/chicago_streets/datasets/labels.py) reads it there, so building a day of the table builds its labels.

A service day's positions are read for 30 hours from its start, so the last are in by 06:00 the next day. A failed build is retried twice, a minute apart.

`gtfs_feed` is fetched before the tables are built, so `run_trip` matches a day against the newest feed. Each run reports its `outcome`: `loaded`, `already loaded` or `not modified`, and the feed's ID when CTA sent one. A failed download is retried like a build. A refused feed fails the run and is not retried: it is recorded in `gtfs_feed_refused`, so a retry would get a 304 and pass. The poller reads its route groups at start, so it still needs a restart to pick up a new schedule ([ingest services](ingest-services.md)).

## Services

They run in Docker Compose ([`compose.yaml`](../compose.yaml)) from the ingest [`Dockerfile`](../Dockerfile) built with the `orchestration` dependency group, as the image `chicago-streets-dagster`. The ingest image has no Dagster or Hamilton in it.

| Service | Runs | Restart |
|---|---|---|
| `dagster-db` | creates the `dagster` database on `postgres` if it isn't there, once | none |
| `dagster-code` | the code server: serves the definitions, and runs each run as a process. It sets `GTFS_ARCHIVE_DIR` to `/archive`, where the `gtfs-archive` volume is mounted, so the fetch keeps its zips beside those `gtfs-fetch` kept | unless stopped |
| `dagster-webserver` | the UI and GraphQL API, on port 3000 | unless stopped |
| `dagster-daemon` | schedules, the run queue and backfills | unless stopped |

The instance's settings are [`deploy/dagster/dagster.yaml`](../deploy/dagster/dagster.yaml): runs, events and schedules are kept in the `dagster` database, run logs on the `dagster` volume, at most two runs at a time, and telemetry off.

The UI has no login. It is published on `127.0.0.1` unless `.env` sets `DAGSTER_BIND` to another address of the host, which should be one only trusted machines reach.

## Running

```bash
docker compose build dagster-code
docker compose up -d dagster-db dagster-code dagster-webserver dagster-daemon
```

Each asset has its own job, `<asset>_daily`, and schedule, on from the first start. To fetch the schedule now, materialize `gtfs_feed` in the UI. To build one service day, or a range, open the asset in the UI and choose *Materialize*, or launch its job:

```bash
docker compose exec dagster-webserver dagster job launch -w /app/deploy/dagster/workspace.yaml \
  -j departure_seen_daily --tags '{"dagster/partition": "2026-12-19"}'
```

Dagster knows only the builds it ran. Days built before it was set up show as missing until they are built again or marked as materialized in the UI.
