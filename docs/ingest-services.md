# Ingest services

The ingest services poll Bus Tracker's vehicle positions and store them in Postgres, through a Redis Stream, and keep the patterns those positions run on, versioned. They run in Docker Compose ([`compose.yaml`](../compose.yaml)), from one image ([`Dockerfile`](../Dockerfile)).

| Service | Runs | Restart |
|---|---|---|
| `postgres` | Postgres 18 | unless stopped |
| `redis` | Redis 8, `appendonly yes`, `appendfsync always`, capped at 4 GB (`noeviction`) | unless stopped |
| `migrate` | `alembic upgrade head`, once, before the writer and the poller | none |
| `writer` | [`ingest/bus_tracker/stream.py`](../src/chicago_streets/ingest/bus_tracker/stream.py) `main`: the stream into Postgres | unless stopped |
| `poller` | [`ingest/bus_tracker/poller.py`](../src/chicago_streets/ingest/bus_tracker/poller.py) `main`: Bus Tracker onto the stream | unless stopped; 60 s to stop |
| `watcher` | [`ingest/bus_tracker/watcher.py`](../src/chicago_streets/ingest/bus_tracker/watcher.py) `main`: Bus Tracker's patterns into Postgres, versioned | unless stopped; 30 s to stop |
| `predictions` | [`ingest/bus_tracker/cta_predictions.py`](../src/chicago_streets/ingest/bus_tracker/cta_predictions.py) `main`: CTA's own predictions for every bus in service, every 3 minutes, into Postgres | unless stopped; 30 s to stop |
| `gtfs-fetch` | [`ingest/gtfs/fetch.py`](../src/chicago_streets/ingest/gtfs/fetch.py) `main`: one fetch and load of the schedule, by hand. Dagster's `gtfs_feed` asset runs the same fetch each day ([orchestration](orchestration.md)) | only when run |

## Setup

An untracked `.env` next to `compose.yaml` sets:

- `POSTGRES_PASSWORD`: the database password.
- `CTA_BUS_TRACKER_KEY_FILE`: the path, on the host, of the file holding the Bus Tracker key. The poller reads it as a Compose secret.
- `KEY_FILE_UID`: the uid that owns that file. The poller, the watcher and the predictions poller run as this uid, so they can read the file.

It may also set:

- `POSTGRES_PORT`: the port on the host's loopback where Postgres is published, 5433 unless set. The services don't use it: they reach `postgres:5432` on Compose's network.
- `DEV_DATABASE_URL`: the database's URL from the host, `postgresql://chicago:<password>@127.0.0.1:5433/chicago_streets`, for a notebook or psql. Compose doesn't read it.

## Running

```bash
docker compose build
docker compose up -d postgres redis migrate writer
docker compose run --rm gtfs-fetch   # The poller's route groups come from the schedule.
docker compose up -d poller watcher predictions
```

The poller reads its route groups once, at start; restart it to pick up a new schedule. `docker compose stop poller` lets the polls in flight finish and gives its buffer 30 s to reach the stream.

At start the poller logs each group's last request, so a gap shows in its own log. Every stop logs one line, `stop: <cause>; <drain outcome>; exit <status>`: the signal (SIGTERM, SIGINT), `key rejected`, or `unhandled <type>`.

A rejected key exits 1. Redis keeps a short hash of that key (`poller:key_rejected`), so when Compose starts the poller again with the same key, it logs when CTA rejected it and waits without polling. To recover, replace the key file and run `docker compose restart poller`.

The watcher sweeps at start, then every hour: every stored pattern, and every `pid` in `positions` with no version. Between sweeps, every 5 minutes, it fetches the `pid`s seen in the last hour with no version. Each pass logs one line: the `pid`s asked for, the calls and requests made, what was stored (`first`, `seen`, `changed`, `stale`), and the `pid`s CTA had no data for.

Logs never hold a request URL, because a Bus Tracker URL holds the key: `configure_logging` in [`ingest/utils.py`](../src/chicago_streets/ingest/utils.py) logs httpx only from WARNING.
