# 0006: Patterns stored and versioned

## Context

[#51](https://github.com/joshuahaddad/chicago-streets/issues/51) stores CTA's patterns, so that [#52](https://github.com/joshuahaddad/chicago-streets/issues/52) (note 0005) can find the `pdist` of every stop on the pattern a bus is on.

What it builds on:

- `positions` has each bus's `pid` and `pdist`. The client's `get_patterns` (note 0002) returns `Pattern(pid, ln, rtdir, dtrid, points, detour_points)`. Each `PatternPoint` has `seq`, `typ`, `lat`, `lon`, `stpid`, `stpnm` and `pdist`. Stops (`S`) have a `pdist` in feet. Waypoints (`W`) only shape the line, and the parser gives them `pdist` `None`.
- A detour pattern is a whole pattern with its own `pid`, and buses on a detour report it. Its `dtrid` points to an entry in `getdetours`. Its `dtrpt` copies the original path's points without naming the original `pid`.

Measured on 2026-12-13:

- 743 distinct `pid`s in `positions` since Dec 5. New ones a day after the first weekday: 14, 7, 0, 4, 0, 1.
- `getvehicles` uses about 32,000 calls a weekday of the 100,000-a-day limit. `getpatterns` takes up to 10 `pid`s a call, so all 743 take 75 calls.
- `getpatterns` sends no `ETag` and no `Last-Modified` (only `Cache-Control: private`), and its body has no version and no modified time. Polling is the only way to see an ordinary pattern change.
- `getdetours` lists the active detours (15 at the time), each with `id`, `ver`, `st`, `startdt`, `enddt`, `rtdirs` and `desc`. Detours have a change signal. Ordinary patterns don't.
- No pattern has ever been stored: all 218,244 rows in `request_log` are `getvehicles`.

## Decisions

**Fetch on a new `pid`, and also sweep every `pid` on a schedule.** Fetching only on a new `pid` misses a `pid` whose stops change under the same ID: a moved stop would get the old `pdist`, and #52's departures for it would be wrong.

- **New `pid`s, every few minutes.** The S3 service sets this interval: a bus on a new detour `pid` gets no prediction until its stops are stored. #52's daily rebuild needs far less.
- **Every stored `pid`, every hour.** A change made between sweeps goes to the old version until the next one, so the sweep interval bounds how long labels can be wrong. Hourly is 75 calls a sweep, about 1,800 a day, under 2% of the limit.

**One watcher process does all pattern fetching.** It finds `pid`s in `positions` that have no stored version, and it runs the hourly sweep. The poller doesn't do this, because it would have to read Postgres, and positions reach Postgres later, through the stream and the writer. The watcher keeps no state of its own, so a restart loses nothing. As the only process writing patterns, it can't race with another writer, so checking before writing is safe.

**A version is a run of identical content, and it's timed by when it was seen.**

- `pattern_version`, keyed by (`pid`, `first_seen`): `last_seen`, the content hash, `rtdir`, `dtrid`, `ln`.
- `pattern_point`, keyed by (`pid`, `first_seen`, `seq`): `typ`, `stpid`, `stpnm`, `lat`, `lon`, `pdist`. Waypoints are stored too, with `pdist` null.
- A fetch whose hash matches the `pid`'s latest version only moves that version's `last_seen`. A different hash inserts a new version, even if it equals an older one: A, then B, then A again is three versions. The hash detects a change. It isn't the key.
- The fetch time is taken before the request.
- A version and its points are split into two tables. Otherwise every point row would carry `first_seen`, `last_seen`, the hash and `rtdir`, and each hourly sweep would update about 156,000 point rows to record one fact per `pid`. That count was measured on 2026-12-13: 742 versions hold 155,719 points.

**A position joins as of its time, and the gaps stay unknown.** A position on `pid` p at time t takes p's version with `first_seen` ≤ t ≤ `last_seen`. A position between one version's `last_seen` and the next one's `first_seen` gets no version: CTA changed the pattern somewhere in that window, and nothing says when. #52 stores that, the way it stores `bracket_s`, and doesn't guess. When sweeps fail, `last_seen` stops moving and the window grows, which shows in the data.

**The first fetch is backdated.** Positions from Dec 5 on came before any pattern was stored, and CTA serves only current patterns, so those versions can't be rebuilt. A `pid`'s first version takes `first_seen` from its first position. That's an assumption, and a sanity check guards it: a position whose `pdist` is past the end of its pattern shows a pattern that has since changed.

**`ln` is kept** on `pattern_version`. It's the end of the pattern, which the backdating check needs.

**The as-of lookup is a plain view in #51's migration, `position_version`.** It pairs each position with the `pattern_version` of its `pid` whose `first_seen` ≤ `tmstmp` ≤ `last_seen`, or with none when the position falls in a gap. Every consumer then shares one definition of "which version, or unknown". It's a plain view, so Postgres inlines it and a caller's filters still reach `positions`' indexes: not a function, and not materialized.

**Detours are stored as ordinary `pid`s**, with `dtrid` kept on the version. The `dtrpt` points and `getdetours` are left to their own tables later. #52 needs neither.

## Tests

- A repeated fetch with the same content only moves `last_seen`.
- A changed fetch adds a version.
- The fetch time is taken before the request.
- A race between two writers can't store bad data.
- Seed versions A, B, A of one `pid`. Each position joins to the right version, and positions in the gaps get none, through the view.

## Alternatives

- **Fetch only on a new `pid`.** That's the fewest calls, but a `pid` whose content changes keeps its first version forever.
- **The content hash as the key.** A pattern that goes A → B → A would put its second A period under the first A's window, so positions during B could join A.
- **Store every fetch and remove duplicates later.** A second job, the join reads copies until it runs, and a bug in the cleanup could delete a real A → B → A change. Comparing at write time needs only one writer.
- **The poller dispatches fetches.** The poller would need Postgres to know what's stored, and a new `pid` reaches Postgres only after the writer has stored it.
- **One table, a row per point.** Version fields repeat on every point, and each sweep rewrites every point.
- **A sweep once or twice a day.** That leaves up to 12 hours of positions on the wrong version after a change, to save about 1,600 calls a day.

## Tradeoffs

- An hourly sweep still leaves up to an hour after each change where the version is unknown. That costs labels, not wrong labels.
- Backdating the first version assumes no pattern changed from Dec 5 until the first fetch.
- The few minutes between a new `pid` first appearing and the watcher's next pass, plus the writer's lag, mean no prediction for a bus that has just started a detour.

## Open questions

1. **The fetch time for `first_seen`.** It's taken before the request, so a pattern that changes during a request gets a `first_seen` a few seconds early.
2. **Detour tables.** `dtrpt` and `getdetours` (`ver`, `startdt`, `enddt`) in a follow-up, if a later model needs them. `getdetours`' `ver` could also replace the sweep as the signal for detour `pid`s.
3. **Measured in the build:** the watcher's query on `positions` has an index or a time bound, and every `pid` seen so far gets a version (the issue's checks).
