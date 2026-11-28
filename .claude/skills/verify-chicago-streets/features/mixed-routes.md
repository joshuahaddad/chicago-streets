# Routes with no data, mixed with vehicles

One call can ask for up to 10 routes. CTA answers in one body with vehicles for the routes that have
buses and a `No data found for parameter` error for each route that has none, whether the route has no
service now or does not exist. The client returns the vehicles and lists the other routes in
`empty_routes`: an empty route is a result, not a failure, and is not retried.

## Sub-features

- `mixed-vehicles` returns vehicles for the routes in service.
- `mixed-no-service` puts a real route with no service today in `empty_routes`.
- `mixed-unknown-route` puts a route that does not exist (`888`) in `empty_routes` as well.
- `mixed-no-retry` answers in one request: no data is not a reason to retry.

## How to get to it (user POV)

- Call `get_vehicles(("<busy>", "<no service>", "888"))` and read `vehicles`, `empty_routes` and `failed_routes`.

## Driving it with verify.py

Preconditions:

- Doctor passed in this run.
- `verify.py pick-routes` run today. Call the first of `busiest_routes` `BUSY` and a route from
  `no_service_today` `QUIET`. Before 04:00 Chicago time, take `QUIET` from `no_service_today_or_yesterday`.
- `never_a_route` is `888` (it is `null` if CTA ever adds a route 888; pick another unused number then).
- At least 1 request (up to 4) is left in the run's budget.

- **Pick the routes.** Run `verify.py pick-routes`. `busiest_routes`, `no_service_today` and `never_a_route` are filled.
- **Call them together.** Run `verify.py vehicles --expect-vehicles BUSY --expect-empty QUIET,888`. Exit code 0, `ok: true`.
- **Vehicles.** `checks.route_BUSY_has_vehicles` is `true`; `vehicles_per_route` has `BUSY` and only `BUSY`.
- **Empty routes.** `checks.route_QUIET_empty` and `checks.route_888_empty` are `true`; `empty_routes`
  holds `QUIET` and `888`.
- **No retry.** `http_requests` is `1` and `attempts_with_a_body` is `1`; `failed_routes` is `[]`.
- **Proof.** `raw-1-http200.json` holds both a `vehicle` list and an `error` list, with one
  `{"rt": QUIET, "msg": "No data found for parameter"}` entry and one for `888`.

## Gotchas

- If no route has `no_service_today` (a weekday with every route running), drive `mixed-unknown-route`
  with `888` alone and report `mixed-no-service` as skipped with that reason.
- A route with service today can still come back empty at night. Use `pick-routes`' lists, not a guess,
  so an empty result means what the check says.
- If CTA sends a different no-data message, the client raises `RequestRejected` with it: that is a real
  finding about CTA, to report, not a flaky run.
- `vehicles` dedupes the routes you name; naming a route twice does not test anything more.
