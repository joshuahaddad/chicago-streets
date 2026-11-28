# Bus Tracker responses

`getvehicles` bodies in the shape the live v3 API sends with `format=json&tmres=s`: its field order,
JSON types and indentation, as recorded on 2026-11-28. Every response was HTTP 200.

The vehicle files are made up: three invented buses, so no CTA data is kept in the repo. The error-only
files are the bodies as recorded, since they hold only CTA's message and the route asked for.

| File | `rt` | What it shows |
|---|---|---|
| `vehicles_22.json` | `22` | Made up. Vehicles as CTA sends them: no `spd`, although the guide's schema requires it |
| `vehicles_22_1_888.json` | `22,1,888` | Made up. Vehicles and per-route errors in one response, as CTA mixes them |
| `vehicles_1.json` | `1` | Recorded. A real route with no Saturday service: `No data found for parameter` |
| `vehicles_888.json` | `888` | Recorded. A route that doesn't exist: the same message as route 1 |
| `vehicles_bad_key.json` | `22` | Recorded. A made-up key: `Invalid API access key supplied`, inside a 200 |

The no-data message is `No data found for parameter`, not the guide's `No data found for parameter(s)`.

The recorded files are normalised for the repo's JSON hooks: LF line endings, no trailing whitespace, one
final newline. CTA sent the bad-key body with CRLF line endings, a blank first line and blank lines
and a tab after it; `json.loads` ignores all of that, so the normalised file parses the same.
