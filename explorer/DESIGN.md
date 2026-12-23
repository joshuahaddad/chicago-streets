# Explorer: design

A local web app for looking at the positions, patterns and labels as what they are: buses moving along routes in time. It exists to check the L0 and L1 data and to find patterns and flaws before features and models are built. It is a proof of concept on the `data-viz` branch. `src/chicago_streets` isn't changed by it.

## Parts

| part | where | job |
|---|---|---|
| Exporter | `explorer/server/export/` | Copies one finished service day from Postgres, read-only, into Parquet files, and adds each ping's verdict and derived columns |
| API | `explorer/server/` | FastAPI. Reads the Parquet files for finished days, and Postgres only for Live |
| Web app | `explorer/web/` | Vite, React, TypeScript, MapLibre and deck.gl. The API serves its build, so the app is one process on one port |

Settings come from the environment, with nothing about any one host in the code: `EXPLORER_DATA_DIR`, `DATABASE_URL`, `EXPLORER_HOST` (default 127.0.0.1), `EXPLORER_PORT` (default 8000).

## Words

- **Run**: one vehicle on one scheduled trip, `(stsd, vid, stst)`, as in note 0005. Its id in URLs is `2026-12-17/8270/56430`.
- **Pattern version**: `(pid, first_seen)`, as in note 0006.
- **Label**: a visit's newest row in `departure_seen`. A withdrawn one is kept and marked.
- **Verdict**: what the labeller did with a ping, exactly one of:
  `kept`, `no_pattern` (no stored version), `off_start` (at or before the first stop but over 1,500 ft from it), `stale` (frozen `pdist` after a silence), `before_start` (set aside by the trip-start rule), `backward`, `too_fast` (over 70 mph).

Verdicts come from calling the labeller's own functions and seeing what each step removed. The rules are never written a second time.

## Files, one folder a service day (`day=2026-12-17/`)

Times are UTC. Parquet holds `Datetime("ms")`. The API sends epoch milliseconds, and the web app shows Chicago time.

- `pings.parquet`, sorted by `rt, vid, stst, tmstmp`: `vid, stst, rt, pid, version, tmstmp, inserted_at, lat, lon, hdg, pdist, dly, des, tablockid, verdict, speed_mph` (from the last kept ping, null when not kept), `gap_s` (since the run's last ping), `place_error_ft` (from the ping to where its `pdist` lies on the pattern's line).
- `labels.parquet`: `rt, vid, stst, stpid, visit, seq, pid, version, arrived_at, departed_at, bracket_s, pattern_gap_s, pattern_backfilled, known_at, withdrawn, scheduled_at, delay_s` (departure less schedule).
- `runs.parquet`, one row a run: `rt, vid, stst, pids, des, tablockid, trip_id, feed_id, first_ping, last_ping, pings`, one count for each verdict other than `kept`, `stops_expected, stops_labelled, withdrawn, max_bracket_s, max_gap_s, max_place_error_ft, median_delay_s`.
- `missing_trips.parquet`: scheduled trips no run was matched to.
- `manifest.json`: row counts, the checks' results and when the day was exported. It is written last, so a day without one isn't finished.

Once, not per day: `pattern_versions.parquet` and `pattern_points.parquet`, with `pdist` filled in for the waypoints by distance between the stops on either side.

An export writes to a temporary folder and renames it, so running it again is safe.

## Views

Every view's whole state is in its URL, so any view can be linked, flagged and shared.

| view | path | question it answers |
|---|---|---|
| Replay | `/replay` | What did the buses do? A map with play, speed and scrub |
| Run | `/run/:stsd/:vid/:stst` | Is this run's label right? Pings, verdicts, stop times, speed |
| Time-space | `/timespace` | How do buses on a pattern move together? Distance against time |
| Compare | `/compare` | How does the same bus, trip, stop or pattern behave across days? |
| Health | `/health` | Where is the data weak? Day, hour and route heatmaps that open the runs behind a cell |
| Live | `/live` | What would serving see now? Newest positions and short trails, with no labels |
| Flags | `/flags` | What have I marked? |

Clicking a bus, stop or pattern anywhere opens the same details panel on the right. It links to that thing in the other views.

### CTA's predictions

The Run view has a "Show CTA preds" button. It draws each of CTA's forecasts as a line over the bus's real path on the distance and time chart, with one forecast selected. `GET /api/run/{stsd}/{vid}/{stst}/cta` reads them from Postgres when asked, the only read of it outside Live. It gives `{asks: [{made_at, cta_at, delayed, stops: [{stpid, at, kind, feet_away}]}]}`, and a 404 for a day before 2026-12-19.

The chart's caption says what the lines can't show: they end at 30 minutes or at the second-last stop because CTA's forecast does, CTA's times are arrivals where a label is a departure, and before a trip starts the first stop's time is usually the timetable's.

A second bus on the map for CTA's forecast was tried and left out. Drawn from the newest forecast it is never more than about 3 minutes old, so CTA nearly always looks right.

## Who owns what

Each view owns `explorer/server/views/<view>.py` and `explorer/web/src/views/<view>/`, and edits nothing else. The shell registers all of them from the start, so no view has to touch a shared file.

Flags are one JSON object a line in `EXPLORER_DATA_DIR/flags.jsonl`: `id, created_at, kind, note, url, target`. Nothing is ever written to Postgres.

## Look

Light and neutral, dense but calm, near GitHub's Primer and Buildkite. A slim global nav, a context bar, and a details panel on the right. Colour is used sparingly and always means something: blues, purples and earth tones. No dark neon, gradients or rainbow palettes. It works on a desktop and an iPad.

## Shared endpoints

The data layer owns these, and the shell and every view may use them. A view's own endpoints live under `/api/<view>/`. Small answers are JSON. Anything over about 5,000 rows is an Arrow IPC stream. A missing thing is a 404 with `{"detail": "..."}`.

| endpoint | gives |
|---|---|
| `GET /api/days` | `[{day, runs, pings, labels, routes, checks_ok, exported_at}]`, newest first |
| `GET /api/days/{day}/routes` | `[{rt, runs, pids}]` |
| `GET /api/days/{day}/runs?rt=&pid=&vid=` | rows of `runs.parquet`, at least one filter needed |
| `GET /api/patterns/{pid}?version=` | `{pid, version, versions, rtdir, ln, points: [{seq, typ, stpid, stpnm, lat, lon, pdist}]}`, the newest version by default |
| `GET /api/details/run/{day}/{vid}/{stst}` | the run's row, its route and first and last stop names |
| `GET /api/details/stop/{stpid}?day=` | name, place, the patterns and routes through it, labels that day, median delay, the share with a bracket over 120 s |
| `GET /api/details/pattern/{pid}?day=` | route, direction, stops, length, runs that day, median run time, coverage |
| `GET /api/flags`, `POST /api/flags`, `DELETE /api/flags/{id}` | the flags file. `target` is `{type: run, stop, pattern, ping or other, id}` |
