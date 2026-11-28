# Recorded Bus Tracker responses

Raw `getvehicles` bodies from the live v3 API, recorded on 2026-11-28 (a Saturday) around 12:48 Chicago time,
with `format=json&tmres=s`. Only bodies are kept: never a URL, which carries the key. Every response was HTTP 200.

| File | `rt` | What it shows |
|---|---|---|
| `vehicles_22.json` | `22` | A busy route: 20 vehicles. No vehicle has `spd`, although the guide's schema requires it |
| `vehicles_22_1_888.json` | `22,1,888` | Vehicles and per-route errors in one response |
| `vehicles_1.json` | `1` | A real route with no Saturday service: `No data found for parameter` |
| `vehicles_888.json` | `888` | A route that doesn't exist: the same message as route 1 |
| `vehicles_bad_key.json` | `22` | A made-up key: `Invalid API access key supplied`, inside a 200 |

The no-data message is `No data found for parameter`, not the guide's `No data found for parameter(s)`.
