"""Point-in-time features for arrival prediction (note 0007), one module a feature.

A feature is a pure function with a contract (`contracts`). Its parameters name the tables it needs, and it returns
rows of its key, its values and `known_at`, when that row could first be used (note 0008). A row uses only inputs
known by its own `known_at`.

Nothing here reads or writes data: `datasets` reads it, and `join.with_features` brings the two together for the
features a model names. A feature may import what holds for a source's rows, such as `MAX_LAG`, but not the source.
"""
