"""Point-in-time features for arrival prediction (note 0007), one module a feature.

A feature is rows of one shape (note 0008): its key, its values and `known_at`, when that row could first be used.
Its module has three parts:

- `rows`, a pure function from input frames to those rows. A row uses only inputs known by its own `known_at`.
- `load`, which gets the rows known in a span of time. A batch feature reads the table its Dagster asset builds
  each day. A streaming feature reads the pings of the span and calls `rows` on them, so it stores nothing.
- `FEATURE`, its definition: the name, key, values, oldest usable age and `load`.

`join.FEATURES` lists the definitions, and `join.with_features` joins them all to a frame of asks, for a training
set and for one live request alike.
"""
