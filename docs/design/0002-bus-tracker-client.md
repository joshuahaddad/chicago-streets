# 0002: Bus Tracker client

## Context

The service polls CTA's Bus Tracker API for vehicle positions and CTA's own arrival predictions. The client's one job is to take a request that is ready to send and return typed data reliably. It doesn't decide what to poll, when, or how often: the poller ([#4](https://github.com/joshuahaddad/chicago-streets/issues/4)) owns the schedule and the request budget, and storage.

Two kinds of data are in play. GTFS ([#5](https://github.com/joshuahaddad/chicago-streets/issues/5)) is the plan: routes, trips, stops and stop times, versioned by feed date. Bus Tracker is the actuals: where buses are now. When the two disagree, live data is the actuals and stored data is only the plan.

The API's limits and terms are noted on [#3](https://github.com/joshuahaddad/chicago-streets/issues/3): 100,000 calls a day per key, with no stated burst limit. The facts below come from the [v3 developer guide](https://www.transitchicago.com/assets/1/6/cta_Bus_Tracker_API_Developer_Guide_and_Documentation_2025-04-21.pdf) (rev. 2025-04-21) unless stated otherwise:

- Calls are HTTP GET to `https://www.ctabustracker.com/bustime/api/v3/<call>`, with `key` on every call. XML is the default, so every call passes `format=json` (p.4, p.6).
- `getvehicles` takes up to 10 routes (`rt`) or up to 10 vehicles (`vid`) per call, not both (p.8). `getpredictions` takes up to 10 stops or 10 vehicles (p.25).
- Errors come back as `error` entries inside the normal `bustime-response`, each with a `msg` and the `rt`, `stpid` or `vid` it is about. The guide documents no HTTP status codes. The messages are listed on pp.48–49.
- Route and stop IDs are the same as in CTA's GTFS feed ([Train Tracker guide](https://www.transitchicago.com/developers/ttdocs/), which covers both systems). A GTFS update can reassign a stop ID ([GTFS page](https://www.transitchicago.com/developers/gtfs/)). Route IDs are text: 18 of the 124 bus routes, such as `X9` and `55N`, aren't numbers.
- Detours appear in `getpatterns` as extra patterns with a `dtrid`, and in `getstops` as stops with `dtradd` or `dtrrem`. The guide expects clients that follow detours to refetch stops and patterns repeatedly (p.3).

## Decisions

**No general HTTP client of our own.** `httpx` builds URLs from a base URL, path and parameters, and sends requests. `tenacity` retries a call on a condition we pass it, with backoff. A client class of ours would only repeat them. Both are new dependencies.

**`CTABusAPI` holds everything specific to Bus Tracker.** It knows the endpoints, their arguments, and the frozen dataclasses each one returns. It takes an `httpx.Client` as an argument, so tests pass one backed by `httpx.MockTransport` and recorded responses.

**`CTABusAPI` classifies each response.** Bus Tracker reports errors inside the response body, so the status code alone can't say whether a call failed. `CTABusAPI` reads the body, decides whether it is an error and whether that error is worth retrying, and hands that decision to `tenacity`. A call for several routes can return data for some and an error for others. Only the routes with a retryable error are retried, and `CTABusAPI` merges the retried results into the first ones.

**Error handling:**

| What came back | What the client does |
|---|---|
| A timeout, or HTTP 5xx | Retry with exponential backoff and a few attempts, then raise |
| Daily limit exceeded | Stop making requests at once, and raise its own exception |
| Invalid API key | Stop making requests at once, and raise its own exception |
| `No data found` for a route | An empty result for that route, not an error: at 2am a route can have no buses |
| `No arrival times` for a vehicle (not in the guide; seen by the predictions poller, #54) | An empty result for that vehicle, as for `No data found` |
| A record that is malformed (for example, missing `lat`, or a `tmstmp` in a format we don't expect) | Retry within the same limits. Then keep the valid records and drop the malformed ones. Malformed data is never stored |
| An exception the client doesn't expect (a bug) | Stop, and raise `UnhandledError` |

The exceptions share the package's one base class. Every exception that leaves a call carries the records of the requests it sent (below: each request carries its own record).

**The parser converts the API's JSON to our types.** The JSON's types are inconsistent: for example, `lat`, `lon` and `hdg` arrive as strings (p.12). Sentinel values such as `psgld` `"N/A"` become real nulls. A field the guide marks optional, such as `dly`, which appears only when a bus is delayed, isn't malformed when it is missing. The exact rules are the parser's design.

**Timestamps are to the second and stored in UTC.** Every call passes `tmres=s`, so `tmstmp` reads `YYYYMMDD HH:MM:SS` instead of to the minute (p.8). The API sends Chicago local time with no offset, and `getvehicles` has no `unixTime` option. The parser converts to UTC and stores timezone-naive UTC. When clocks go back, one local hour happens twice. A timestamp in that hour is resolved against our own poll time, the end of the request that returned it: take the later of its two UTC readings that isn't after the poll. This is wrong only for a bus whose last report is more than about an hour old during that hour.

**Retries end before the next poll.** The worst case is every attempt timing out: N·T plus the sum of the waits between attempts, for N attempts with timeout T. That total must stay under the poll interval, or two polls for the same data overlap. The numbers are configuration (`RetrySettings`). The defaults, for a 30-second poll, are T = 5 s, 4 attempts, waits of 1, 2 and 4 s, and a 25 s deadline: no attempt starts once the next wait would pass it, and each request's timeout is cut to the time left, so a call ends within 25 s.

**The raw response is kept as well as the parsed data.** If the response format changes, every record could be dropped as malformed, and the poller would store nothing, just as at 2am when no buses run. Keeping the raw body is what lets us tell "CTA sent 300 and we dropped 300" from "CTA sent nothing", and lets us reparse later. The client returns each request's raw body in that request's record, alongside the parsed data, and #4 stores it.

**No response cache in the client.** The poller always wants positions newer than the last ones, so a cached position is never the right answer.

**Patterns are fetched by `pid`.** Each vehicle carries a `pid` (a pattern: one specific path, including detours) and a `pdist` (distance along it, in feet). GTFS doesn't have Bus Tracker's patterns, so `pdist` means nothing without `getpatterns`. The client provides `get_patterns(pids)`. An unseen `pid` is expected data, not a malformed record: it means a pattern to look up. When to fetch, and how patterns are stored and versioned, belong to #4.

**Each request carries its own record ([#24](https://github.com/joshuahaddad/chicago-streets/issues/24)).** A call sends 1 to 4 requests. The poller must log, store and count every one, whether or not the call returns. Every request sent gets a `RequestRecord[R]`, a frozen dataclass, where `R` is the call's record type (`Vehicle`, `Prediction` or `Pattern`):

| Field | Type | Holds |
|---|---|---|
| `request` | the request's arguments | What was asked. Never the URL, which holds the key |
| `raw` | `bytes \| None` | The body as received. `None` means no response: a timeout or a transport error |
| `http_status` | `int \| None` | The HTTP status. `None` means no response |
| `error` | `str \| None` | The class name of the request's error, such as `Transient` or `DailyLimitExceeded`. It can be rebuilt from `raw` and `http_status` |
| `request_start_time` | `datetime`, naive UTC | When the request was sent |
| `request_end_time` | `datetime`, naive UTC | When it ended. This is the `polled_at` the parser reads `tmstmp` against |
| `parsed` | `tuple[R, ...]` | Every record the body parsed into, whatever the client then decided about its ID. Malformed records are dropped. Empty when no response came back, when the HTTP status stopped the call before the body was read, or when the body wasn't a Bus Tracker response |

For example, a timeout records `raw=None`, `http_status=None` and `error="Transient"`. A 503 records its body, 503 and `Transient`. A 200 carrying the daily-limit message records its body, 200 and `DailyLimitExceeded`.

- **A failed request gets a record too.** Whether failed requests count against CTA's daily limit is unknown (open questions), so the client assumes they do. N requests sent means N records.
- **`polled_at` is the request's end time, not its start.** A bus can report while a request is in flight. In the repeated autumn hour, with the start time, the rule above would read that report's `tmstmp` as the earlier of its two readings, an hour early.
- **A call that returns** puts its records on its result. `VehiclesResult`, `PredictionsResult` and `PatternsResult` hold `records: tuple[RequestRecord[R], ...]`, and the count of requests is its length.
- **The client parses once, and each record keeps its own rows** ([#4](https://github.com/joshuahaddad/chicago-streets/issues/4)). The poller puts each record on the stream with its `parsed` rows, so the writer never parses. A call that stops on a later request keeps only its records, so rows parsed by earlier requests reach the poller through `err.records`. A route asked twice can appear on two records, while the result keeps the later answer; the positions key makes the overlap harmless.
- **A call that stops** raises a `CallError`, which carries the same `records`, typed `RequestRecord[Any]`: an exception is caught by its class, which doesn't say which call raised it. The poller catches the one class and reads `err.records`. An exception, not a status on a result, because a caller that doesn't handle it stops, and ignoring it takes a deliberate `except`.
- **Poll-level data belongs to the poller.** The client knows nothing of polls: `poll_id` and the poll's times are #4's.

The exceptions:

```
ChicagoStreetsError
├─ ConfigurationError            read_key: the key-file variable isn't set. Raised at start-up, before any request
└─ BusTrackerError
   ├─ Transient                  inside the client only: retried, and kept as a record's error
   ├─ MalformedResponse          inside the client only: retried, and kept as a record's error
   └─ CallError(records)         every exception that leaves a call
      ├─ DailyLimitExceeded
      ├─ KeyRejected
      ├─ RequestRejected
      ├─ BusTrackerUnavailable   no ID got an answer within the attempts and the deadline
      └─ UnhandledError          any other exception: a bug
```

**A message is kept only if we wrote it.** The client's own exceptions keep their messages, since we choose what goes in them. `UnhandledError` wraps a foreign exception, such as a `KeyError` from a parser or an httpx error, and keeps its type name and stack frames, but not its message. It is raised `from None`, so the original isn't chained. httpx puts the URL in its messages, and the URL holds the key. A frame holds code, not values, so the frames can't leak it. To debug, pass the record's `raw` and `request_end_time` to the parser locally, which raises the full error away from the key.

## Alternatives

- **A general client for any API, with the response classifier injected.** It keeps the client free of CTA rules. But merging partial results needs to know the shape of `bustime-response`, so the client would either hold CTA knowledge or return every attempt for the caller to combine. Once the classifier and the merge are CTA-specific, what remains is what `httpx` and `tenacity` already do.
- **An injected cache in the client.** It would only help slow-moving reference data, and that comes from GTFS in Postgres, or for patterns, from #4's store.
- **Return a status on the result instead of raising** when the daily limit or a rejected key stops a call. It carries the records too, but a caller that never checks the status goes on requesting. An exception carrying `records` gives the same data, and can't be missed silently.
- **Chain the foreign exception (`from err`) and scrub the key from it.** The key can sit in the message of any exception in the chain, and a scrub that misses one leaks the key while looking safe.
- **Drop every message, ours included.** Ours are safe and say what failed, such as the route and the CTA message.
- **`error` as the exception's message.** Messages vary, so counting an error over time would match on free text. The class name is a fixed vocabulary. A renamed class leaves the old name in rows already stored; they are history, and a replay can rewrite them.
- **Times as Unix floats.** The rest of the package uses naive UTC `datetime`.
- **Treat a `No data found` route as invalid.** At 2am that's the correct answer for a route with no buses. A mistyped route is caught instead by checking the poller's config against a route list (#4).

## Tradeoffs

Retrying a whole call because one record is malformed spends requests from the budget, and may get the same record back if CTA's own data is wrong. The attempts are capped, so the cost is bounded. Keeping raw responses costs storage in #4. Recording every request, failures included, may count requests CTA doesn't, and so stop the poller early; the record makes that measurable.

## Open questions

Still open:

- What a server failure looks like: an HTTP 5xx, or `Internal server error` inside a 200. None was seen while recording.
- Whether failed requests count against the daily limit. To measure, or to ask CTA. Until then the client assumes they do.
- Whether a `pid` ever changes its path over time. Assume it can until our own history says otherwise.
- How long Bus Tracker keeps returning a vehicle that has stopped reporting. In every recorded poll, every vehicle's last report was at most 32 s old, which suggests stale vehicles drop out quickly, but that wasn't measured directly.

Answered by responses recorded on 2026-11-28 (`tests/fixtures/bus_tracker/README.md`):

- A route that doesn't exist gets the same message as a route with no buses: `No data found for parameter`, without the guide's "(s)". So do a stop, a vehicle and a pattern that don't exist. `Invalid parameter provided` was never seen.
- One call mixes records and per-ID errors in one body, for vehicles, predictions and patterns.
- A rejected key comes back as an error inside an HTTP 200.
- Where CTA differs from the guide, the parser follows CTA:
  - `spd`, `gtfsseq` and `nbus` are never sent.
  - A prediction's `psgld` is blank, not "N/A".
  - `prdctdn` is text, such as "DUE".
  - A pattern's `ln` and a stop's `pdist` are floats, fractional on newer patterns.
  - A waypoint's `pdist` is always 0.0, and is read as `None`.

Settled in the build:

- **What a call returns.** `VehiclesResult(records, vehicles, dropped, empty_routes, failed_routes)`, and `PredictionsResult` and `PatternsResult` with `empty` and `failed`. `records` holds one `RequestRecord` for every request sent, a timeout included (#24). If any ID got an answer, the call returns what it has, and an ID still dropping a record returns its valid records and is listed as failed. If no ID got an answer, it raises `BusTrackerUnavailable` with the records (#13, #19, #20).
- **What isn't retried.** A message the client doesn't know, or an HTTP 4xx other than 429, raises `RequestRejected` and isn't retried. A new message is added to the client (#13).
- **Predictions.** Predictions are fetched by stop or by vehicle (`get_predictions_by_stop`, `get_predictions_by_vehicle`), whichever needs fewer calls, with `unixTime=true`, so a future `prdtm` needs no repeated-hour rule (#16).
- **Patterns.** A pattern is `Pattern(pid, ln, rtdir, dtrid, points, detour_points)`. One malformed point drops the whole pattern, and its `pid` is retried (#18).
- **The retry loop.** It is tenacity's own retry, wait and stop rules, with the deadline read from our own clock (#21).
- **Rows on the record.** `RequestRecord[R].parsed` holds each request's parsed rows, for the poller to stream (#32).

For #4:

- The request budget: routes per call (at most 10) × poll interval against 100,000 a day, with retries counted. Predictions grow with the buses on the road, not with routes: about 25 calls a poll by vehicle for 10 busy routes, about 72,000 a day at 30 s. Buses report about every 30 s. A running daily count, with a cap on retries, is to live in Redis and spend one per request record.
- Skipping routes that keep returning `No data found`, and validating the configured routes against GTFS or `getroutes` at start-up.
- Versioned patterns keyed by (`pid`, `updated_at`), and the as-of join from a position to its pattern. `updated_at` is when we noticed a change, not when CTA made it, so positions observed in between join to the old path.
- `route_id` is text, and a stop ID can be reassigned between GTFS feeds.
