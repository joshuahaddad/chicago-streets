# chicago-streets in Blood

An exploration: the Python in `src/` rewritten in [Blood](https://github.com/anomalyco/blood) 0.0.30, a pre-alpha compiled language. The Python stays the one that runs. It is also the oracle: each part here was checked against its output.

## Read the two side by side

`blood/src/chicago_streets/` follows `src/chicago_streets/` file for file, so a file's twin has the same path with another extension:

```bash
code -d src/chicago_streets/labels/replay.py blood/src/chicago_streets/labels/replay.blood
```

| Folder | What it holds |
|---|---|
| `src/chicago_streets/` | The twins of the Python files |
| `src/lib/` | What Python gets from libraries: columns and as-of joins (polars), COPY (psycopg), Redis, time zones, `uuid5`, `json.dumps` |
| `tests/` | The tests, named as Python's: `tests/test_replay.py` is `tests/replay_tests.blood`. Helpers are in `support/`, and the tests of `src/lib/` in `lib/` |
| `parity/` | Programs and scripts that compare the two languages' output, and time them |
| `lab/` | Blood for ML: kernels, a small network with autodiff, C exports. A language demo, not this project's model |

Where the two differ:

- **`errors.py`** has no twin. An error is part of a function's type (`fails { ... }`), so there is no base class.
- **`datasets/source.blood`** has no Python twin. It holds the ID types and what the datasets share.
- **`pipeline.py`** is mostly gone. Services and layers wire the steps, and the compiler does `Block.compile`'s checks. Blocks that compose with `+` have no equivalent: a pipeline isn't a value.
- **`orchestration/definitions.blood`** is one command that builds a day of a table. Dagster's scheduling, partitions and backfills aren't rewritten, and nor are the Alembic migrations.
- **A name is unique in its namespace**, not its file, so the two `rebuild_day`s are `rebuild_departure_seen` and `rebuild_run_trip`. The namespaces are shorter than the paths: `cs.gtfs` is `ingest/gtfs/`, `cs.bus_tracker` the Bus Tracker client and `cs.ingest` the services built on it.

Not tried: a request to CTA's server. Blood's HTTP client speaks only TLS 1.3.

## Run it

Blood 0.0.30 and Clang 16 or newer.

```bash
cd blood
blood check
eval "$(parity/gtfs/postgres.sh)"   # a throwaway Postgres
blood test cs
parity/gtfs/postgres.sh stop
blood test --release lab.kernels lab.train lab.types lab.accel lab.ffi
blood build cs.jobs.main --release -o jobs   # jobs (departure_seen|run_trip|route_speed) YYYY-MM-DD
```

`jobs` exits with 0 when the day is stored, 1 for a failure worth a retry and 2 for one that isn't.

`blood lint` warns of 13 public functions that only tests and `parity/` call, such as `join_features`: nothing trains a model here yet.

Each script in `parity/` says at its top how to run it.
