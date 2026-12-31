# Explorer: design

A local web app for looking at the positions, patterns and labels as what they are: buses moving along routes in time. It exists to check the L0 and L1 data and to find patterns and flaws before features and models are built. It is a proof of concept. `src/chicago_streets` isn't changed by it.

## Parts

| part | where | job |
|---|---|---|
| Exporter | `src/chicago_streets_explorer/export/` | Copies one finished service day from Postgres, read-only, into Parquet files, and adds each ping's verdict and derived columns |
| API | `src/chicago_streets_explorer/` | FastAPI. Reads the Parquet files for finished days, and Postgres only for Live |
| Web app | `explorer/web/` | Vite, React, TypeScript, MapLibre and deck.gl. The API serves its build, so the app is one process on one port |

Settings come from the environment, with nothing about any one host in the code. [README.md](README.md) lists the variables.

## Words

- **Run**: one vehicle on one scheduled trip, `(stsd, vid, stst)`, as in note 0005. Its id in URLs is `2026-12-17/8270/56430`.
- **Pattern version**: `(pid, first_seen)`, as in note 0006.
- **Label**: a visit's newest row in `departure_seen`. A withdrawn one is kept and marked.
- **Verdict**: what the labeller did with a ping, exactly one of:
  `kept`, `no_pattern` (no stored version), `off_start` (at or before the first stop but over 1,500 ft from it), `stale` (frozen `pdist` after a silence), `before_start` (set aside by the trip-start rule), `backward`, `too_fast` (over 70 mph).

Verdicts come from calling the labeller's own functions and seeing what each step removed. The rules are never written a second time.

## Files, one folder a service day (`day=2026-12-17/`)

Times are UTC. Parquet holds `Datetime("ms")`. The API sends epoch milliseconds, and the web app shows Chicago time.

- `pings.parquet`, sorted by `rt, vid, stst, tmstmp`: `vid, stst, rt, pid, version, tmstmp, inserted_at, lat, lon, hdg, pdist, dly, des, tablockid, verdict, speed_mph` (from the last kept ping, null when not kept or when a pid change starts a new track), `gap_s` (since the run's last ping), `place_error_ft` (from the ping to where its `pdist` lies on the pattern's line, null for `no_pattern`).
- `labels.parquet`: `rt, vid, stst, stpid, visit, seq, pid, version, arrived_at, departed_at, bracket_s, pattern_gap_s, pattern_backfilled, known_at, withdrawn, scheduled_at, delay_s` (departure less schedule). One row a visit, its newest. A `withdrawn` one keeps the values of its last departure, and its `known_at` is when it was withdrawn.
- `runs.parquet`, one row a run: `rt, vid, stst, rts, pids, des, tablockid, trip_id, feed_id, first_ping, last_ping, pings`, one count for each verdict other than `kept`, `stops_expected, stops_labelled, withdrawn, max_bracket_s, max_gap_s, max_place_error_ft, median_delay_s`. `rts` and `pids` are lists, in the order the run reported them. About one run in 30,000 reports two routes under one `stst`: `rt` is then the one with most pings, and its pings and labels are filed under their own route, so filter those on `rts`. `trip_id` is the trip of the pid it reported most that has one. A label's schedule is from its own pid's trip, or that one if its pid has none on the same route. `stops_expected` counts the stops on the stretches of pattern the run was cleaned onto, null with no stored pattern. `max_place_error_ft` is over the kept pings.
- `missing_trips.parquet`: bus trips scheduled that service day, in the newest feed, that no run was matched to: `rt, trip_id, feed_id, service_date, pid, block_id, stst, starts_at, ends_at, stops, maybe_run, route_pings`. The service day is Bus Tracker's, so a trip CTA files at 00:30 on the 18th is in the 17th's file, with `service_date` the 18th and `stst` 88200. Missing isn't the same as cancelled: `maybe_run` is true when a run without a trip starts where this one would, and `route_pings` counts the route's pings during the trip, 0 when nothing was heard.
- `manifest.json`: row counts, pings by verdict, the checks' results and when the day was exported (`src/chicago_streets_explorer/manifest.py`). It is written last, so a day without one isn't finished.

Once, not per day: `pattern_versions.parquet` and `pattern_points.parquet`, with `pdist` filled in for the waypoints by distance between the stops on either side. A version is its `first_seen`, in the `version` column, as in the other files. Every export writes them again.

An export writes to a temporary folder and renames it, so running it again is safe.

An export checks itself: the ping count against the database, one verdict a ping, the departures `label_run` gives from the same pings against the stored labels in every value, the label count against `datasets.labels.load`, one row a run and a label, and that `run_trip` has the newest feed. A day that fails a check is still written, with the counts and `checks_ok` false in its manifest.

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

### Run's endpoints

`/api/run/find?day=&rt=&pid=` lists runs with what makes each one suspicious. `/api/run/{day}/{vid}/{stst}` is a run laid out for drawing, with each ping's verdict and, as `against`, the ping it was judged by. `/near` after it gives the bus's other runs that day and the same trip on other days, and `/cta` CTA's forecasts.

### Data cards

A ping or a label is described by one card everywhere, with the same fields every time, no sentences, and `–` where there is nothing to say. They are in `explorer/web/src/ui/DataCard.tsx`.

- **Ping**: Ping Time, Status (the verdict), Current Position, Last Position, Dist Traveled, mph. Every number is `pdist`'s, against the last kept ping before it, since that is what the labeller judges by. So mph is the same as the file's `speed_mph` for a kept ping. After a change of pattern the two positions can't be compared, and only a speed the labeller has is shown.
- **Label**: headed by the stop's name, then Scheduled, Departed, Delay, Bracket. A stop without a label says `No label` for Departed, and a withdrawn departure is struck through and says so.

Under the Run chart, the speed strip's bars are that same `pdist` speed. Its black line is the speed by GPS position between every two pings in a row, kept or not. Where the two disagree, `pdist` froze or jumped.

### CTA's predictions

The Run view has a "Show CTA preds" button. It draws each of CTA's forecasts as a line over the bus's real path on the distance and time chart, with one forecast selected. `GET /api/run/{stsd}/{vid}/{stst}/cta` reads them from Postgres when asked, the only read of it outside Live. It gives `{asks: [{made_at, cta_at, delayed, stops: [{stpid, at, kind, feet_away}]}]}`, and a 404 for a day before 2026-12-19.

The chart's caption says what the lines can't show: they end at 30 minutes or at the second-last stop because CTA's forecast does, CTA’s times are arrivals and so are set against a label’s arrival, and before a trip starts the first stop's time is usually the timetable's.

A second bus on the map for CTA's forecast was tried and left out. Drawn from the newest forecast it is never more than about 3 minutes old, so CTA nearly always looks right.

### Health's summaries

Health reads a small summary of each day from `EXPLORER_DATA_DIR/health/`, keyed by the day's `exported_at`, so a new export replaces it. A missing summary is made on the first request. Making all of them at once takes 10 to 18 s. Its endpoints are under `/api/health/`.

### Time-space's and Compare's endpoints

`/api/timespace/{day}/holes` and `/patterns` are for a day. `/api/timespace/{day}/{pid}/` gives `stops`, `pings`, `departures` and `timetable` for a pattern. `/api/compare/` gives `days`, `patterns` and `buses` to choose from, then `pattern/{pid}` with its `runs` and `legs`, `trips/{pid}`, `trip/{pid}/{stst}`, `stop/{stpid}` with its `departures`, and `bus/{vid}`.

### Replay's and Live's endpoints

`/api/replay/{timeline,pings,lines,far}/{day}` give a day's bus counts every 20 seconds, its pings, its patterns' lines and the runs that kept a ping far off their line. `/api/live/buses` gives every bus's newest ping with a 10-minute trail, how old the read is, and an error in words when Postgres can't be read. Every open tab shares one read for 5 seconds.

## Who owns what

Each view owns `src/chicago_streets_explorer/views/<view>.py` and `explorer/web/src/views/<view>/`, and edits nothing else. The shell registers all of them from the start, so no view has to touch a shared file.

Flags are one JSON object a line in `EXPLORER_DATA_DIR/flags.jsonl`: `id, created_at, kind, note, url, target`. Nothing is ever written to Postgres.

## Look

Light and neutral, dense but calm, near GitHub's Primer and Buildkite. A slim global nav, a context bar, and a details panel on the right. Colour is used sparingly and always means something: blues, purples and earth tones. No dark neon, gradients or rainbow palettes. It works on a desktop and an iPad.

## For a view's own endpoints

`server/store.py` gives lazy scans of a day's files (`StoreDep`, then `store.scan(day, "pings").filter(...)`). `server/responses.py` turns a DataFrame into JSON rows (`json_rows`) or an Arrow stream (`arrow_response`). `server/database.py` makes a database URL read-only (`read_only_url`), for Live. Filter on `rt` first: `pings` and `labels` are sorted by it, so the rest of the file isn't read.

## Shared endpoints

The data layer owns these, and the shell and every view may use them. A view's own endpoints live under `/api/<view>/`. Small answers are JSON. Anything over about 5,000 rows is an Arrow IPC stream: times are Float64 epoch milliseconds, whole numbers Int32, strings dictionaries, all in one batch, so the browser never sees a BigInt. A missing thing is a 404 with `{"detail": "..."}`.

| endpoint | gives |
|---|---|
| `GET /api/days` | `[{day, runs, pings, labels, routes, checks_ok, exported_at}]`, newest first |
| `GET /api/days/{day}/routes` | `[{rt, runs, pids}]` |
| `GET /api/days/{day}/runs?rt=&pid=&vid=` | rows of `runs.parquet`, `rt` being any of its `rts`, at least one filter needed (422 without) |
| `GET /api/patterns/{pid}?version=` | `{pid, version, versions, rtdir, ln, points: [{seq, typ, stpid, stpnm, lat, lon, pdist}]}`, the newest version by default. `version` and `versions` are epoch milliseconds, oldest first. A run may be on an older version: pass its ping's or label's `version` |
| `GET /api/details/run/{day}/{vid}/{stst}` | the run's row, with `day, rtdir, first_stop, last_stop` |
| `GET /api/details/stop/{stpid}?day=` | `{stpid, stpnm, lat, lon, patterns: [pid], routes, day, labels, median_delay_s, long_bracket_share}`. The last three are null without `day`. A long bracket is over 120 s |
| `GET /api/details/pattern/{pid}?day=` | `{pid, version, rt, routes, rtdir, stops, first_stop, last_stop, ln, day, runs, median_run_time_s, coverage}`. The last three are null without `day`. The run time is from first to last labelled departure, over runs with 90% of their stops labelled. Coverage is labelled over expected stops |
| `GET /api/flags`, `POST /api/flags`, `DELETE /api/flags/{id}` | the flags file. `POST` takes `{kind, note, url, target}` and answers 201 with the stored flag. `target` is `{type: run, stop, pattern, ping or other, id}`. `url` is stored as a path, without the host |
