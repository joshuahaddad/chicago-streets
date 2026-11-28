# chicago-streets verification map

This directory is the maintained source for verifying the user-facing behaviour of chicago-streets
against the live CTA Bus Tracker API. The user is the poller's author (issue #4): code that calls
`CTABusAPI.get_vehicles`, the prediction calls or `get_patterns` and relies on what they return or raise. Read this index, then use the matching
feature file as the recipe.

## Baseline preconditions

These apply to every feature unless its own `Preconditions:` say otherwise. A feature that names a
baseline step as not needed (as `key-rejected` does for the doctor) overrides it: skip that step and
save its requests.

- Work from the repo root of the checkout you are proving, after `uv sync --locked` (see the skill's Launch).
- `CTA_BUS_TRACKER_KEY_FILE` is exported in your shell and names the key file (see the skill's Launch). Never print the key, a request URL or an httpx message.
- `uv run --no-sync .claude/skills/verify-chicago-streets/scripts/verify.py doctor` exits 0 with `ok: true`.
- Today's routes come from `verify.py pick-routes`, run the same day, never from memory.

## Driving conventions

- `verify.py` below means `uv run --no-sync .claude/skills/verify-chicago-streets/scripts/verify.py`.
- Treat every command as literal. Route IDs are text (`X9`, `55N`): pass them as CTA writes them.
- Add up `http_requests` from every summary in the run, doctor included. Stop at 10 on the real key.
- Name every route you expect something of: `vehicles` checks only what `--expect-vehicles` and
  `--expect-empty` say.

## Proof and skip reporting

- A proof is the evidence directory: `command.json`, the raw bodies and `summary.json`, with `ok: true`.
- Cross-check the sample vehicle in `summary.json` against the raw body.
- Record the feature ID and the evidence directory with every result.
- When a precondition fails (CTA down, no route without service today, budget spent), report the command,
  the summary's `outcome` and the unmet precondition. Do not weaken the expectations to make it pass.
- Do not report a feature as verified through another feature's run, except where a feature file says
  its proof is in that run.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behaviour. It
then uses exactly four H2 sections in this order.

1. `Sub-features` lists short IDs with one line for each behaviour.
2. `How to get to it (user POV)` lists every user entry point.
3. `Driving it with verify.py` starts with `Preconditions:` and pairs each action with an exact command
   and observable result.
4. `Gotchas` lists traps that can waste or invalidate a run.

## Features

- [Vehicles on a busy route](./busy-route.md): one route in service returns vehicles, with every record accounted for.
- [Routes with no data, mixed with vehicles](./mixed-routes.md): one call returns vehicles for some routes and an empty result for routes with no buses or that don't exist.
- [Timestamps in UTC](./timestamps-utc.md): CTA's Chicago local `tmstmp` comes back as naive UTC to the second.
- [A rejected key](./key-rejected.md): a bad key raises `KeyRejected` at once, without retrying.
- [Predictions by stop or by vehicle](./predictions.md): one call returns predictions for the stops or vehicles that have them, and an empty result for IDs that don't exist, with times in UTC from CTA's unix milliseconds.
- [Patterns by ID](./patterns.md): one call returns the path of each pattern a bus is running, stop by stop and waypoint by waypoint, detours included, and an empty result for IDs that don't exist.

Not drivable live: malformed records and server errors. CTA's live data is well formed, so `dropped` is
0 and `failed_routes` and `failed` are empty on a healthy day; their handling is proven by the unit
tests in `tests/test_bus_tracker_client.py`, `tests/test_bus_tracker_retry.py` and
`tests/test_bus_tracker_response.py`. A live run proves only that nothing is dropped or failed on real data.
