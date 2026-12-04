---
name: verify-chicago-streets
description: Prove chicago-streets' CTA Bus Tracker client works against the live CTA Bus Tracker v3 API, the way its caller (the poller) uses it. The surface today is a Python library, `CTABusAPI.get_vehicles`, `get_predictions_by_stop`, `get_predictions_by_vehicle` and `get_patterns`; there is no server yet. Use to confirm a change to the client or parser behaves on real CTA responses (not only on the made-up fixtures), to check the API key and network before a live run, or when a live call fails and you need evidence of what CTA sent.
---

# Verify chicago-streets

chicago-streets (this repo) is a CTA (Chicago Transit Authority) bus-arrival service in the making. The
only user-facing surface at this commit is a library, `CTABusAPI` in
`src/chicago_streets/ingest/bus_tracker/client.py` (its records and result types are in `vehicles.py`,
`predictions.py`, `patterns.py` and `records.py` beside it), with four calls to the live Bus Tracker v3 API:

- `get_vehicles(routes)` returns `VehiclesResult(records, vehicles, dropped, empty_routes, failed_routes)`.
- `get_predictions_by_stop(stops)` and `get_predictions_by_vehicle(vids)` return
  `PredictionsResult(records, predictions, dropped, empty, failed)`.
- `get_patterns(pids)` returns `PatternsResult(records, patterns, dropped, empty, failed)`.

Each takes up to 10 IDs and shares one retry loop. `records` holds one `RequestRecord` per request sent.
Each raises `DailyLimitExceeded`, `KeyRejected`, `RequestRejected`, `BusTrackerUnavailable` or
`UnhandledError`, all `CallError`s carrying the same `records`. Its rules are in
`docs/design/0002-bus-tracker-client.md` and the module docstrings.

You drive it with one helper, `scripts/verify.py`, which builds the real client (`read_key` plus
`CTABusAPI` with default `RetrySettings`, over a real `httpx.Client`) and calls the live API. It is not
a mock and not a test: the unit tests in `tests/` cover the made-up fixtures; this skill covers CTA.

The feature map is [`features/README.md`](features/README.md). Read it, then the feature file you are proving.

## Surfaces that do not exist yet

Add each to the map (with `/maintain-verification-skill`) when it lands, and change Launch, Doctor and
Drive to match:

- The poller (issue #4): the client's caller. It will own the schedule, the request budget and storage
  (Postgres, Redis). Once it exists, the poller becomes the user path and this helper a lower-level check.
- The FastAPI service (part S3): bus arrivals over HTTP. It will need a real Launch with a port,
  readiness and teardown.

## Hard rules

- **The key is never shown.** The API key is in a file whose path is in `CTA_BUS_TRACKER_KEY_FILE`. Never
  print, log, echo, `cat`, copy or save the key or the file's content. Never print a request URL or an
  httpx exception message: both carry the key. Refer to the key only by the variable's name. The helper
  keeps to this; if you write anything ad hoc, keep to it too, and report httpx errors by type only.
- **Do not turn on httpx logging.** httpx logs every request URL, key included, at `INFO`. Do not call
  `logging.basicConfig(level=logging.INFO)` or set `httpx`/`httpcore` loggers below `WARNING` in anything
  that drives the client.
- **CTA data never goes in the repo.** The repo is public and its fixtures are made up on purpose
  (`tests/fixtures/bus_tracker/README.md`). Evidence goes only to the evidence root below; the helper
  refuses an evidence root inside the checkout.
- **Use the real client.** Do not hand-roll httpx calls to CTA. A proof that skips `CTABusAPI` proves
  nothing about the code.
- **Budget: at most 10 requests on the real key per verification run.** The key allows 100,000 calls a
  day, shared with anything else that uses it. Each client call is normally 1 request, but the
  client retries up to 4 attempts, so one call can cost 4. Every summary reports `http_requests` (counted by an
  httpx hook): add them up and stop at 10. `bad-key`, `pick-routes` and `pick-stops` cost nothing on the
  real key. A call that returned also checks `requests_counted_by_client_match_sent`: the result's
  `records`, one per request, which the poller will spend from its budget, number what the hook counted. It
  also checks each record's `parsed` (the rows its body parsed into): every row the result returned is on a
  record, and a one-request call's record parsed exactly those rows, in any order.

## Launch

There is no server. Launch means a synced environment, once per checkout (worktrees have their own
`.venv`), and the key variable exported in the shell you drive from:

```bash
uv sync --locked
export CTA_BUS_TRACKER_KEY_FILE=<path to the key file>  # ask the owner for the path; never read the file
```

If `CTA_BUS_TRACKER_KEY_FILE` is not set, the doctor's `key_file_variable_set` check fails and nothing
that needs the real key will run. `bad-key`, `pick-routes` and `pick-stops` work without it.

Ready means `uv sync --locked --check` prints `Would make no changes`. Run everything below from the repo
root, with `uv run --no-sync`, so a drive never changes the environment it is proving. Each drive is a
separate short process; there is nothing to keep alive and nothing to tear down.

## Doctor

Run this first, and again whenever a drive surprises you:

```bash
uv sync --locked --check
uv run --no-sync .claude/skills/verify-chicago-streets/scripts/verify.py doctor
```

Every check in the printed summary must be `true` and `ok` must be `true` (exit code 0):

- `package_from_this_checkout`: `chicago_streets` imports from this checkout's `src/`, not another worktree's.
- `key_file_*`: `CTA_BUS_TRACKER_KEY_FILE` is set, and names a non-empty regular file you own and can
  read, with no group or other permission bits (mode `600` or `400`). The content is never read for this.
- `live_call_answered`: one `get_vehicles(("22",))` call returned. Route `22` (Clark) runs all night, so
  this answers at any hour. On failure, `outcome` and `message` name the client exception: `KeyRejected`
  means a wrong key, `DailyLimitExceeded` means stop for today, `BusTrackerUnavailable` means CTA or the
  network is down.

`doctor --offline` skips the live call and costs nothing. Doctor is read-only apart from its evidence directory.

## Drive

`scripts/verify.py` (executable; invoke as below). Each subcommand prints a JSON summary with a `checks`
map and an overall `ok`, prints `evidence: <dir>`, and exits 0 only when every check passed.

| Command | What it does | Real-key requests |
|---|---|---|
| `verify.py doctor [--offline]` | The checks above | 0 or 1 (up to 4) |
| `verify.py pick-routes [--date YYYY-MM-DD]` | From CTA's GTFS feed, the service day's five busiest bus routes, the routes with no service that day, and with no service that day or the day before | 0 |
| `verify.py vehicles --expect-vehicles R,.. --expect-empty R,..` | One `get_vehicles` call for all the routes named, checked against what each should return | 1 (up to 4) |
| `verify.py pick-stops --route R [--date YYYY-MM-DD]` | From the same feed, five stops from the middle of one of route R's trips that day, and `never_a_stop` (`999999`, checked against `stops.txt`) | 0 |
| `verify.py predictions --by stpid\|vid --expect-predictions ID,.. --expect-empty ID,..` | One `get_predictions_by_stop` or `get_predictions_by_vehicle` call for all the IDs named, checked against what each should return | 1 (up to 4) |
| `verify.py patterns --expect-patterns PID,.. --expect-empty PID,..` | One `get_patterns` call for all the pattern IDs named, checked against what each should return and point by point against the raw body | 1 (up to 4) |
| `verify.py bad-key [--route R]` | One `get_vehicles` call with an obviously made-up key, read through `read_key` | 0 |

Prefix each with `uv run --no-sync .claude/skills/verify-chicago-streets/scripts/`. Pick routes with
`pick-routes` for the day you run, never from memory: which routes run depends on the weekday and holidays.
The service day is the date in Chicago, not in UTC. `pick-routes` downloads the 50 MB GTFS zip once a
week into the evidence root's `gtfs-cache/`.

The recipes per feature are in [`features/`](features/README.md).

## Evidence

The evidence root is `$VERIFY_EVIDENCE_ROOT` if set, else `verify-chicago-streets/` in the system temp
directory (`${TMPDIR:-/tmp}/verify-chicago-streets/`). Each run of the helper makes a new directory
`<UTC time>-<subcommand>-<pid>/` there, holding:

- `command.json`: the command, the start time in UTC, the git commit, the Python version and the
  absolute path `chicago_streets` was imported from (`package_path`), which names the checkout proved.
  The commit is marked `(uncommitted changes)` when `git status` shows any change, untracked files
  included. That is expected while you are proving uncommitted work; it means the proof is of the
  commit plus those changes, so say so in your report.
- `summary.json`: what the call returned (counts per route, stop or vehicle, the empty and failed IDs,
  dropped count, timestamp checks, one sample record, the outcome or exception class and message) and
  the checks. A `predictions` summary also holds each query as sent, without the key.
- `raw-<n>-http<status>.json`: each body CTA sent, in order, one per attempt that got an answer. These
  are the `raw` of the result's records, captured by an httpx response hook as well.

The helper checks each body and the summary for the key before writing. A body that holds it is
replaced by `raw-<n>.WITHHELD` and the run fails `no_key_in_evidence`; a summary that holds it is not
written at all. Report the evidence directory path in your result.

Proof standards:

- Drive the client's calls through the helper, which are the calls the poller will make. Not `classify` or
  `parse_vehicles` on a saved body, which the unit tests already do.
- Keep the action and the result: `command.json` is the action, the raw bodies are what CTA sent, and
  `summary.json` is what the client made of them. A check passing without the raw body beside it is not proof.
- Cross-check the summary against the raw body for at least the sample vehicle (its `vid`, its
  `tmstmp` as CTA sent it, and the UTC value the client returned). With `jq`, from the run directory:

  ```bash
  jq '.sample' summary.json
  jq --arg vid "$(jq -r '.sample.vid' summary.json)" \
    '."bustime-response".vehicle[] | select(.vid == $vid) | {vid, tmstmp}' raw-1-http200.json
  ```

  The raw `tmstmp` is Chicago local time; the summary's UTC value must be it plus 6 hours in standard
  time (CST) or 5 in daylight time (CDT).
- Live CTA data changes by the second. Prove the shape of what came back (vehicles present, routes empty,
  no failed routes, offsets right), not exact counts.

## Cleanup

Nothing long-running is started, so there is nothing to stop. `bad-key` writes its made-up key to a
temporary directory and removes it before calling CTA. To free disk, remove only the GTFS cache, and
only when no other agent is using the same evidence root: the cache is shared, and removing it under a
running `pick-routes` breaks that run. When agents run side by side, give each its own
`VERIFY_EVIDENCE_ROOT` and the problem goes away.

```bash
rm -rf "${VERIFY_EVIDENCE_ROOT:-${TMPDIR:-/tmp}/verify-chicago-streets}/gtfs-cache"
```

Never remove the run directories: they are the proof. Keep `.venv`; it is the Launch, not scratch.
After cleanup, list the run directories you cite and confirm each still holds `summary.json`.

## Isolation

Runs are independent processes with their own evidence directories, so two agents can run side by side.
They share the GTFS cache under one evidence root: see Cleanup before removing it.
What they share is the key's daily budget: count every agent's requests against the 10 per run. Nothing is
written to CTA, the repo, or any database.

## Keeping it honest

When the client, the parser or the surfaces above change, run `/maintain-verification-skill` to update
the map and this page.
