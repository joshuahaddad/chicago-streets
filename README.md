# chicago-streets

Getting around Chicago safely and reliably, built from public data.

This is an ML project focused on CTA bus arrival predictions.

## What's in the code

- **Ingest** stores bus positions, route patterns, and CTA's own predictions from the Bus Tracker API, and the published GTFS schedule. Everything goes into Postgres.
- **Labels** work out when each bus left each stop.
- **Features** turn the stored data into model inputs, such as each route's speed for a day.
- **Evaluation** scores arrival predictions, starting with CTA's own as the benchmark.

Dagster fetches the schedule and builds the labels and daily features.

## Set up for development

You need [uv](https://docs.astral.sh/uv/) and Docker, which the database tests use.

```bash
uv sync
uv run pre-commit install
uv run pytest
```

## Run the services

The services run in Docker Compose and need a CTA Bus Tracker API key. [Ingest services](docs/ingest-services.md) covers the settings and the start order. Start those first, then follow [Orchestration](docs/orchestration.md) for Dagster.

## Documentation

- [Ingest services](docs/ingest-services.md): what each service does, and how to run it.
- [Orchestration](docs/orchestration.md): the Dagster assets and their schedules.
- [Bike-lane data](docs/bike-lane-data.md): the public data that could support a bike-lane study.

## License

[MIT](LICENSE)
