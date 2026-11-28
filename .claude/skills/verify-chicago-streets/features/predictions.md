# Predictions by stop or by vehicle

`get_predictions_by_stop` and `get_predictions_by_vehicle` ask `getpredictions` for up to 10 stop IDs
or up to 10 vehicle IDs, with `unixTime=true`. CTA answers in one body with a prediction per bus per
stop, and a `No data found for parameter` error for each ID with none, including IDs that don't exist.
The client returns the predictions and lists those IDs in `empty`: an empty ID is a result, not a
failure, and is not retried. Times come back as naive UTC, read exactly from CTA's milliseconds.

## Sub-features

- `prd-by-stop` returns predictions for the stops in service, asked by `stpid`.
- `prd-by-vehicle` returns a prediction for each stop a vehicle has still to reach, asked by `vid`.
- `prd-unknown-id` puts a stop (`999999`) or vehicle (`99999`) that doesn't exist in `empty`.
- `prd-unix-time` sends `unixTime=true`; `tmstmp` and `prdtm` equal CTA's milliseconds as naive UTC.
- `prd-no-retry` answers in one request: no data is not a reason to retry.

## How to get to it (user POV)

- Call `get_predictions_by_stop(("<stop>", .., "999999"))` and read `predictions`, `empty` and `failed`.
- Call `get_predictions_by_vehicle(("<vid>", .., "99999"))` the same way.

## Driving it with verify.py

Preconditions:

- Doctor passed in this run.
- `verify.py pick-routes` run today. Call the first of `busiest_routes` `BUSY`.
- `verify.py pick-stops --route BUSY` run today: `stops` is filled and `never_a_stop` is `999999`.
- At least 2 requests (up to 8) are left in the run's budget.

- **By stop.** Run `verify.py predictions --by stpid --expect-predictions S1,S2,S3 --expect-empty 999999`,
  with three of `pick-stops`' `stops`. Exit code 0, `ok: true`.
- **Stops with buses.** `checks.stpid_S_has_predictions` is `true` for each; `predictions_per_id` counts them.
- **Unknown stop.** `checks.stpid_999999_empty` is `true` and `empty` is `["999999"]`.
- **Unix time.** `checks.sent_unix_time` is `true`; `query_sent_without_key` shows `unixTime: "true"`.
  `checks.times_equal_unix_ms_sent`, `times_naive`, `tmstmp_recent`, `tmstmp_not_in_future` and
  `prdtm_not_before_tmstmp` are `true`.
- **No retry.** `http_requests` is `1`; `failed` is `[]`; `records_sent_equal_kept_plus_dropped` is `true`.
- **By vehicle.** Take two of the first run's `vids_seen` and run
  `verify.py predictions --by vid --expect-predictions V1,V2 --expect-empty 99999`. The same checks
  hold with `vid_` in their names, and each vehicle has many predictions, one per stop ahead.
- **Proof.** Cross-check the sample against the raw body. From the run directory:

  ```bash
  jq '.sample' summary.json
  jq --arg vid "$(jq -r '.sample.vid' summary.json)" --arg stpid "$(jq -r '.sample.stpid' summary.json)" \
    '."bustime-response".prd[] | select(.vid == $vid and .stpid == $stpid) | {tmstmp, prdtm, prdctdn}' raw-1-http200.json
  ```

  `tmstmp` and `prdtm` there are milliseconds since 1970-01-01 UTC: the sample's `tmstmp_utc` and
  `prdtm_utc` must be exactly those instants, with no Chicago offset. `raw-1-http200.json` holds a `prd`
  list and one `{"stpid": "999999", "msg": "No data found for parameter"}` error (`vid` for the second run).

## Gotchas

- At night a stop on a busy route can have no predictions and come back empty, failing
  `has_predictions`. Use `BUSY` from today's `pick-routes`, and if a stop is empty, report it rather than
  dropping it from the expectations.
- `99999` is a vehicle ID that doesn't exist today, not one checked against a list: CTA publishes no
  vehicle roster. If it ever has predictions, pick another five-digit number.
- `prdctdn` is text: minutes, or `DUE`. `prdctdn_values` lists what came back.
- One vehicle returns a prediction for each stop it has still to reach, so a by-vehicle run returns far
  more records per ID than a by-stop run. That is CTA's answer, not duplication.
