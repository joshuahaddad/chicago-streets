# 0010: Pipelines from blocks

## Context

[#53](https://github.com/joshuahaddad/chicago-streets/issues/53)'s features are functions with contracts (note 0007). Hamilton matched a feature's parameters to the sources by name, and nothing compared the contracts. A misspelled column or a source with the wrong key was found by a query that had already run, or not at all.

Data, features and models should be blocks: `DATA + FEATURE + MODEL` is a pipeline, a second model is one more `+`, and a live source replaces a training one by swapping one block. A mistake in how they fit together should be found before any data is read, with an error that names it.

## Decisions

**A block is a group of functions with contracts, and knows only its own inputs and outputs.** `block(recent_speed)` takes function objects, so a typo in one is a type error. `+` puts two blocks in one, in any order, and the result is a block too.

```python
# A toy model: seconds to go `feet` at the bus's speed, or its route's.
@contract(
    key=("vid", "stpid", "made_at"),
    columns={"vid": pl.String, "stpid": pl.String, "made_at": TIME, "eta_s": pl.Float64},
    needs={
        "joined": Need(key=("vid", "stpid", "made_at"), columns={"recent_fps": pl.Float64, "route_fps": pl.Float64})
    },
)
def eta(joined: pl.LazyFrame, feet: float = 1200.0) -> pl.LazyFrame:
    speed = pl.coalesce("recent_fps", "route_fps")
    return joined.select("vid", "stpid", "made_at", eta_s=pl.lit(feet) / speed)


DATA = block(pings, database_url=url)
FEATURE = block(recent_speed) + block(route_speed, database_url=url)
MODELS = block(eta) + block(eta, feet=2400.0).rename({"eta": "eta_far"})

ASK = Contract(
    key=("vid", "stpid", "made_at"),
    columns=pl.Schema({"vid": pl.String, "rt": pl.String, "stpid": pl.String, "made_at": TIME}),
)

# One row a prediction asked for: this bus, at this stop, as known at this moment (naive UTC).
asks = pl.DataFrame(
    {
        "vid": ["1234", "5678"],
        "rt": ["22", "9"],
        "stpid": ["1001", "1002"],
        "made_at": [datetime(2026, 12, 21, 14, 5), datetime(2026, 12, 21, 14, 8)],
    },
    schema=ASK.columns,
)

pipeline = DATA + FEATURE + join_features(FEATURE, ASK) + MODELS
run_asks(pipeline, asks, ["eta", "eta_far"])
```

A parameter is wired to the step whose output has its name, and an output has its function's name unless `.rename` changes it. So the example wires up as:

| Output | Function | Wired by name | Already set |
|---|---|---|---|
| `pings` | `pings` | `start`, `end` | `database_url` |
| `route_speed` | `route_speed` | `start`, `end` | `database_url` |
| `recent_speed` | `recent_speed` | `pings` | |
| `joined` | made by `join_features` | `asks`, `recent_speed`, `route_speed` | the asks' columns, the features' contracts |
| `eta` | `eta` | `joined` | `feet`, 1200 by default |
| `eta_far` | `eta` | `joined` | `feet`, 2400 |

No step makes `asks`, `start` or `end`: `run_asks` gives them.

- **`+` merges steps that are alike**, so `DATA + DATA` is `DATA`, and two pipelines that share blocks add up to one that reads the data once. Alike is the same function, settings, contract and names. A setting that isn't given is the function's default, so `block(eta)` and `block(eta, feet=1200.0)` are alike. Two different steps with one output's name are an error.
- **An input is wired by name**, to the step or given value of that name. `.rename({"old": "new"})` renames a block's inputs and outputs, so two variants of it fit in one pipeline. Printing a block shows each step, the names it reads, and the names that no step in it makes.
- **A stored feature is its own source.** `route_speed` reads its table, so its block has the URL, and no other feature's does. Swapping `DATA` for a live source changes where pings come from, and not where batch features do.
- **An argument with a setting or a default is never wired.** In plain Hamilton, every step with a parameter `n` shares one `n`, which would couple blocks that know nothing of each other.
- **A setting isn't shown or logged.** Hamilton logs the inputs of a step that fails, so a database's URL is bound to its block and isn't given at run time.

**Compiling checks everything that can be known without data**, and gives a plan or raises `ContractError`. It checks the names, then what each step needs against the contracts it reads, then runs its body on empty tables.

- **`needs` declares what a step reads of each table**: columns, with a key if it needs one, or a whole contract. It is required, so two blocks are compared by their contracts alone, and what a new source must supply is written on the steps that read it.
- **A feature picks what it reads from its source's schema**, a constant in the source's module: `Need(columns=pick(SCHEMA, "vid", "tmstmp"))`. A name that the schema doesn't have is an error when the feature is imported. The types follow the source's, so changing one there changes what the feature needs.
- **A step is given only the columns that it needs**, when it compiles and when it runs. So a body that reads a column it doesn't declare is an error.
- **Polars works out columns and types** on the empty tables, which checks a body against its own contract. They are collected, not only resolved: some type errors, such as text > number, appear only then.
- **A step that reads no other step isn't run.** It is a data source, or a stored feature.
- **`trusted` marks a step whose body can't run on empty tables**, such as a call to a model, or one that reads data as well as other steps. Compiling takes its contract's word.

**A contract says what a table is, and nothing of how it is made.** `Contract` is a key and columns. `Feature` is one with a `max_age`, which is what lets it be joined to asks. What a step needs to make its table right (`reach`, `needs`, `trusted`) is in its `Declaration`, beside the contract. How a batch feature is stored is known only to `features/batch/table.py`. One decorator, `contract`, still declares it all.

**A part of a contract can be a function of the step's arguments**, by name: `columns=lambda n: {f"SPEED_{n}": pl.Float64, ...}`. A block's settings resolve it, so two copies with different `n` have two contracts.

**Every step of a run passes through one function.** It makes the table, checks its columns and types, checks that its key and `known_at` are unique, and calls one hook with the step, its output's name and the table. The uniqueness check can be turned off. Row counts and checkpoints are hooks.

**A run can be handed a step's table.** `plan.run(outputs, given, overrides={"pings": table})` uses the table in place of running the step, and doesn't run a step that only the replaced one needed. So one saved pull can feed many experiments. The table is checked against the step's contract before any step runs, and the hook isn't called for it.

**Nothing handed to a run is ignored.** An override that no step makes is an error, and so is one that the outputs don't need, or that only another override needs. So is a given name that no step reads. A function with a Hamilton decorator can't be a step, because Hamilton is handed a function made from it and never sees the decorator.

**A Dagster asset runs a plan.** A batch feature's asset is the step that makes a service day's rows and the sources it needs (`Block.only`), so those rows are checked before they are stored, and a source it doesn't read can't break it. They are stamped when they are stored (note 0007). `simulate` runs the same plan for past days, and gives a table for `overrides`. The asset is the table, not the steps: Dagster keeps schedules, retries and history.

**Hamilton owns the graph**: which steps an output needs, their order, and running a shared step once. `pipeline.py` is only the wiring and the checks. `contracts`, `pipeline`, `join` and `asks` each import only the ones before it, and none imports a source or a feature.

**The join to asks is a step.** `join_features(FEATURE, ASK)` gives a step whose table, `joined`, has one row an ask: a moment `made_at`, with each feature's values as known then. A model reads it like any other table.

- **The caller says what an ask is**, with a contract. Its key is the key of `joined`, and a feature's key only has to be among its columns. So a feature with a new key adds a column to the asks, and changes no key that a model declares.
- **The asks' other columns are left out**, so a training set that carries labels and a live request fit one pipeline.
- **Its values and their types are worked out from the features' contracts.** It reads the features from the block they are in, with their settings and names, so they are listed once. It needs the features it was made from, with the same functions and settings, so joining one variant of a feature in a pipeline that has another is an error, even when both have one contract.
- **A step in the block that isn't a feature, and that no other step there reads, is an error.** It is most likely a feature that forgot its `max_age`, whose column would be missing from a training set.
- **Two features that give the same column are an error**, before anything is run.

**`run_asks`, in `asks.py`, is the one way to run a pipeline for asks**, a training set's or a live request's. It checks that the asks have the columns the join needs, works out how far back each source must be read, compiles and runs.

- **Each source is pulled once.** From the outputs asked for, it follows the graph to the sources, and pulls each over the longest span that a feature reading it needs: `max_age`, plus `reach` for every step on the way. A feature that reads four days of one table doesn't lengthen another source's pull, and one that no output needs lengthens none.
- **A saved table can stand in for a step** (`overrides`), so an experiment can reuse a pull, a feature or `joined`. Nothing is read for the step it replaces, and that step lengthens no other source's pull. An override that the outputs don't need is an error. A saved table that doesn't cover the asks' times gives nulls, as a bus with no pings does. A saved `joined` whose rows aren't the asks', by key, is an error: an ask without a row would be missing from the outputs, not null.
- **It gives a run only the names that its steps read.** `asks`, `start` and `end` are its own, so leaving one out hides no mistake of the caller's.
- **It compiles on every call.** That takes about 5 ms, and a live request about 300 ms on 1,100 buses' pings, so there is no plan to keep and pass around.

## Alternatives

- **Hamilton alone.** It finds wrong Python types when it builds a graph and a missing input before it runs one, but knows nothing of columns or keys. Its schema validation checks real tables. Variants need `subdag` functions written for each.
- **Dagster alone.** Assets are named and wired where they are defined, so a second variant is another definition. Its checks run on data. It isn't for a live request.
- **Kedro.** It has pipelines that add and rename. Its datasets are named by strings in YAML, a misspelled one is found when it runs, and it doesn't compare columns between steps.
- **Our own engine.** A first sketch had one. Ordering, sharing and skipping steps are what Hamilton already does.

## Tradeoffs

- **A trusted step is only as good as its contract** until it runs: a column that its body reads and its `needs` don't name is found at run time.
- **The columns a step reads are written twice**, in its `needs` and its body. Compiling keeps the two the same, except that a column declared and never read isn't found.
- **A pull that also reads another step must be marked `trusted`**, or compiling would run it on an empty table. A test compiles every source and feature with a database that isn't there, so one that isn't marked fails it.
- **What is in the data is only known at run time**: rows, duplicates, nulls. Nulls aren't checked at all.
- **Each step's table is collected**, so polars doesn't optimise across steps. That is what makes one place to check and count.
- **A step that takes a value only known at run time** is compiled with the example given for it.

## Open questions

1. **Labels and CTA's predictions** have no contracts yet, so they can't be blocks.
