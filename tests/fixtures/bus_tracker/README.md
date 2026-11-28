# Bus Tracker responses

`getvehicles` and `getpredictions` bodies in the shape the live v3 API sends with `format=json&tmres=s`
(and `unixTime=true` for predictions): its field order, JSON types and indentation, as recorded on
2026-11-28. Every response was HTTP 200.

The vehicle and prediction files are made up: invented buses and stops, so no CTA data is kept in the
repo. The error-only files are the bodies as recorded, since they hold only CTA's message and the route,
stop or vehicle asked for.

| File | `rt` | What it shows |
|---|---|---|
| `vehicles_22.json` | `22` | Made up. Vehicles as CTA sends them: no `spd`, although the guide's schema requires it |
| `vehicles_22_1_888.json` | `22,1,888` | Made up. Vehicles and per-route errors in one response, as CTA mixes them |
| `vehicles_1.json` | `1` | Recorded. A real route with no Saturday service: `No data found for parameter` |
| `vehicles_888.json` | `888` | Recorded. A route that doesn't exist: the same message as route 1 |
| `vehicles_bad_key.json` | `22` | Recorded. A made-up key: `Invalid API access key supplied`, inside a 200 |

| File | Asked by | What it shows |
|---|---|---|
| `predictions_9101_999999.json` | `stpid=9101,999999` | Made up. Predictions for one stop and an error for a stop that doesn't exist, in one response |
| `predictions_vid_9001_99999.json` | `vid=9001,99999` | Made up. One bus's prediction for each stop it has still to reach, and an error for a made-up vehicle |
| `predictions_999999.json` | `stpid=999999` | Recorded. A stop that doesn't exist: `No data found for parameter`, as for a route |

With `unixTime=true`, `tmstmp` and `prdtm` are UTC milliseconds sent as JSON strings. Prediction bodies
differ from the guide's schema: `psgld` is blank rather than `N/A`, `prdctdn` is a string (minutes, or
`DUE`), and `gtfsseq` and `nbus` are never sent.

The no-data message is `No data found for parameter`, not the guide's `No data found for parameter(s)`.

The recorded files are normalised for the repo's JSON hooks: LF line endings, no trailing whitespace, one
final newline. CTA sent the bad-key body with CRLF line endings, a blank first line and blank lines
and a tab after it; `json.loads` ignores all of that, so the normalised file parses the same.
