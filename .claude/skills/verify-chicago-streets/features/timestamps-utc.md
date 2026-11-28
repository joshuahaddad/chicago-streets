# Timestamps in UTC

CTA sends each vehicle's `tmstmp` as Chicago local time with no offset, to the second because the
client passes `tmres=s`. The poller gets it as a timezone-naive UTC `datetime` with no microseconds,
so it can compare it with its own UTC clock and store it as is.

## Sub-features

- `ts-naive` returns `tmstmp` with no `tzinfo`.
- `ts-seconds` returns `tmstmp` to the second: `YYYYMMDD HH:MM:SS` from CTA, microsecond `0`.
- `ts-offset` shifts CTA's local time by Chicago's UTC offset for that instant (6 hours in CST, 5 in CDT).
- `ts-recent` gives times close to our own poll time: not ahead of it, and not hours old.

## How to get to it (user POV)

- Read `vehicle.tmstmp` from any `get_vehicles` result.

## Driving it with verify.py

Preconditions:

- A `vehicles` run that returned at least one vehicle. The proof is in that run: a
  [busy route](./busy-route.md) or [mixed routes](./mixed-routes.md) run is enough, at no extra cost.

- **Run or reuse a call.** Run `verify.py vehicles --expect-vehicles BUSY`, or open a run from this session.
- **Naive and to the second.** `checks.timestamps_naive` and `checks.timestamps_to_the_second` are `true`.
- **Offset.** `checks.timestamps_match_chicago_offset` is `true`. By hand: `sample_sent_tmstmp_chicago`
  (CTA's local time) plus the Chicago offset equals `sample.tmstmp_utc`, and the same `tmstmp` string is
  in `raw-1-http200.json` for `sample.vid`.
- **Recent.** `checks.timestamps_not_in_future` (no more than 120 s ahead) and `checks.timestamps_recent`
  (no more than an hour old) are `true`; `tmstmp_age_seconds` gives the range, against `polled_at_utc`.

## Gotchas

- The helper's offset check uses `zoneinfo` directly, the first reading of a local time. In the hour that
  repeats when clocks go back (first Sunday of November, 01:00 to 02:00 Chicago time), the client is
  designed to pick the other reading, so the check can fail there correctly. Don't prove this feature in that hour.
- A wrong offset by a whole hour shows up as `timestamps_recent` or `timestamps_not_in_future` failing too.
- `tmstmp_age_seconds.max` of several minutes is normal: a bus can report less often than every poll.
