# chicago-streets in Blood

An exploration: the Python in `src/` rewritten in [Blood](https://github.com/anomalyco/blood) 0.0.30, a pre-alpha compiled language. The Python stays the one that runs. It is also the oracle: each part here was checked against its output.

| Folder | What it is | Python it follows |
|---|---|---|
| `core/` | Service days, and the days clocks change | `ingest/gtfs/schedule.py`, `features/batch/table.py` |
| `ingest/` | Bus Tracker client, poller, writer, watcher, CTA's predictions | `ingest/bus_tracker/` |
| `gtfs/`, `gtfs_fetch/` | The schedule: fetch, load, questions, `run_trip` | `ingest/gtfs/`, `labels/run_trip.py` |
| `database/` | Postgres: connections, binary COPY, `add_day` | `database/`, `features/batch/table.py` |
| `labels/` | Labeller and replay | `labels/` |
| `ml/` | Typed tables, as-of joins, features, sources, metrics | `contracts.py`, `pipeline.py`, `join.py`, `asks.py`, `features/`, `datasets/`, `evaluation/` |
| `daily/`, `jobs/` | One program that builds a day of a table | the assets in `orchestration/` |
| `lab/` | Blood for ML: kernels, a small network with autodiff, C exports. A language demo, not this project's model | none |
| `parity/`, `labels_parity/` | Oracles, comparisons and timings | none |

Not rewritten: Dagster's scheduling, partitions and backfills, and the Alembic migrations. Blocks that compose with `+` have no equivalent: layers take their place, and a pipeline isn't a value.

Not tried: a request to CTA's server. Blood's HTTP client speaks only TLS 1.3.

## Run it

Blood 0.0.30 and Clang 16 or newer.

```bash
cd blood
blood check && blood lint
blood test cs.core cs.labels cs.frame cs.pipeline cs.datasets cs.features cs.evaluation cs.bus_tracker cs.ingest
blood test --release lab.kernels lab.train lab.types lab.accel lab.ffi
eval "$(parity/gtfs/postgres.sh)"   # a throwaway Postgres
blood test cs.database cs.gtfs cs.daily cs.sources
parity/gtfs/postgres.sh stop
blood build cs.jobs.main --release -o jobs   # jobs (departure_seen|run_trip|route_speed) YYYY-MM-DD
```

`jobs` exits with 0 when the day is stored, 1 for a failure worth a retry and 2 for one that isn't.

The comparisons with Python are the scripts in `parity/` and `ingest/checks/`; each says at its top how to run it.
