# Explorer

A local web app for looking at bus positions, patterns and labels. [DESIGN.md](DESIGN.md) says what is in it.

## Exporting days and running it

Both commands run from the repo's root and read the environment:

| variable | what it is |
|---|---|
| `EXPLORER_DATA_DIR` | The folder the exported days go in, outside the repo. A day is about 70 MB |
| `DATABASE_URL` | The project's Postgres, for the exporter and Live. Every session on it is read-only |
| `EXPLORER_HOST`, `EXPLORER_PORT` | Where to listen, 127.0.0.1 and 8000 by default. There is no login, so only listen where everyone may read |

```bash
uv run --group explorer python -m explorer.server.export 2026-12-17 2026-12-18   # or --all
uv run --group explorer python -m explorer.server
```

A day must have its `departure_seen` and `run_trip` rows first. An export takes one to two minutes and about 3 GB of
memory. Running it again replaces the day. Each export checks itself: it prints any check that failed, ends with exit
code 1, and keeps the results in the day's `manifest.json`.

The API serves the web app from `explorer/web/dist` once that is built. `/api/docs` lists the endpoints.

```bash
uv run --group explorer pytest explorer/tests   # made-up data, no database
```
