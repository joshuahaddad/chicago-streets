# Patterns by ID

Each vehicle carries a `pid`: the pattern, one exact path, that it is running. `get_patterns` asks
`getpatterns` for up to 10 of them. CTA sends each pattern's points in `seq` order: stops, with an ID,
a name and a distance in feet from the start (`pdist`), and waypoints between them. A pattern a detour
created also has a `dtrid` and the original path's points. The client returns every pattern whose
points all parse, and lists in `empty` the IDs that don't exist. A waypoint's `pdist` comes back as
`None`, because CTA sends `0.0` for every waypoint.

## Sub-features

- `pat-by-pid` returns the pattern for each `pid` a `vehicles` run saw.
- `pat-points` keeps every point CTA sent, in `seq` order: stops with `stpid`, `stpnm` and a float
  `pdist` that never decreases, and waypoints with none of the three.
- `pat-detour` keeps a detour pattern's `dtrid` and its original path (`detour_points`).
- `pat-unknown-pid` puts a pattern that does not exist (`99999999`) in `empty`.
- `pat-no-retry` answers in one request.

## How to get to it (user POV)

- Read `pid` from the vehicles of a `get_vehicles` result, then call `get_patterns((str(pid), ..))` and
  read `patterns`, `empty` and `failed`.

## Driving it with verify.py

Preconditions:

- Doctor passed in this run.
- A `vehicles` run today whose summary lists `pids_seen`. For `pat-detour`, run it on a route with an
  active detour (see Gotchas), so that `pids_seen` includes a detour pattern.
- At least 1 request (up to 4) is left in the run's budget.

- **Get pattern IDs.** Run `verify.py vehicles --expect-vehicles R` and read `pids_seen`.
- **Call them.** Run `verify.py patterns --expect-patterns P1,P2 --expect-empty 99999999` with those IDs
  (at most 9, leaving room for the unknown one). Exit code 0, `ok: true`.
- **Patterns.** `checks.pid_P_has_pattern` is `true` for each; `patterns` lists each one's `ln`, point
  and stop counts and `dtrid`.
- **Points.** `checks.every_point_kept`, `points_in_seq_order`, `stops_have_id_name_and_distance`,
  `waypoints_have_no_distance` and `stop_distances_never_decrease` are `true`.
- **Detour.** A pattern with a `dtrid` has `detour_points` above 0, and `every_point_kept` covers them.
- **Unknown pattern.** `checks.pid_99999999_empty` is `true`; `empty` is `["99999999"]`.
- **No retry.** `http_requests` is `1`; `failed` is `[]`.
- **Proof.** From the run directory, compare the summary with what CTA sent:

  ```bash
  jq -c '.patterns[]' summary.json
  jq -c '."bustime-response".ptr[] | {pid, ln, dtrid, pt: (.pt | length), dtrpt: (.dtrpt | length? // 0),
    waypoint_pdist: ([.pt[] | select(.typ == "W") | .pdist] | unique)}' raw-1-http200.json
  ```

  The counts match, and `waypoint_pdist` is `[0.0]`: the value the client turns into `None`.

## Gotchas

- Detours come and go. CTA's `getdetours` lists the active ones and their routes, but the client does not
  call it; ask the owner, or take a route from CTA's service alerts. Without a detour today, prove
  `pat-detour` from the unit tests only, and report it skipped with that reason.
- `ln` and stop `pdist` are fractional on newer patterns (six-digit `pid`s, such as `89371.52`) and whole
  on older ones. Both are right.
- Patterns are large: a route's two patterns can be 100 KB. That is what the raw evidence holds.
