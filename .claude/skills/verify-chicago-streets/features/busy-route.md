# Vehicles on a busy route

The poller asks for a route in service and gets back typed vehicles, the raw body CTA sent, and a
count of the records it dropped, so it can tell "CTA sent 40 and we kept 40" from "CTA sent nothing".

## Sub-features

- `busy-vehicles` returns at least one `Vehicle` for a route in service.
- `busy-raw` returns the raw body beside the parsed vehicles, one per attempt.
- `busy-accounting` keeps every record CTA sent: records sent equal vehicles kept plus `dropped`.
- `busy-no-failures` leaves `failed_routes` and `empty_routes` empty for a route with buses.

## How to get to it (user POV)

- Call `CTABusAPI(http=..., key=read_key(os.environ), settings=RetrySettings()).get_vehicles(("<route>",))`.

## Driving it with verify.py

Preconditions:

- Doctor passed in this run.
- `verify.py pick-routes` for today lists routes in `busiest_routes`; call it `BUSY`.
- At least 1 request (up to 4) is left in the run's budget of 10.

- **Pick the route.** Run `verify.py pick-routes`. `busiest_routes` lists five routes; take the first as `BUSY`.
- **Call it.** Run `verify.py vehicles --expect-vehicles BUSY`. Exit code 0 and `ok: true`.
- **Vehicles.** `checks.route_BUSY_has_vehicles` is `true` and `vehicles_per_route` maps `BUSY` to a count above 0.
- **No failures.** `checks.no_failed_routes` and `checks.empty_routes_as_expected` are `true` (so `empty_routes` is `[]`).
- **Accounting.** `checks.records_sent_equal_kept_plus_dropped` is `true`, and `dropped` is `0` on real data.
  `raw_vehicle_records_per_attempt` has one entry equal to the count in `vehicles_per_route`.
- **Proof.** The evidence directory holds `raw-1-http200.json`. Its `bustime-response.vehicle` list has the
  same length as the count, and holds a record whose `vid` is `sample.vid`.

## Gotchas

- `busiest_routes` ranks by scheduled trips for the day, not buses now. Late at night (about 01:00 to
  04:00 Chicago time) a busy daytime route can have none: use an owl route such as `22`, or run later.
- `records_sent_equal_kept_plus_dropped` is only checked when the call took one attempt. With a retry,
  `records` holds several bodies and a route keeps its latest attempt; compare per attempt by hand.
- A `BusTrackerUnavailable` outcome is CTA or the network failing, not this feature failing. Rerun the doctor
  before spending more of the budget.
