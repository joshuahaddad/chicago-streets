# Style

How code and prose in this repo should read: the judgment calls no check can make. A rule a tool checks lives in the tool's config, not here: `[tool.ruff]` and `[tool.pyright]` in `pyproject.toml`, and [`tests/test_design_rules.py`](../tests/test_design_rules.py) for the rules ruff can't express. CI ([`checks.yml`](../.github/workflows/checks.yml)) runs them all. To exempt a module from a check, add it to `[tool.ruff.lint.per-file-ignores]` with a one-line reason and say why in the PR; don't loosen the check.

## Find before you write

Before you write a helper, a class, an exception or a config loader, search the package for the one that exists (`grep -rn "def <verb>" src/`). If it exists only as a local copy inside another module, move it to the module it belongs in and update every caller in the same change. If the standard library or a dependency the design names already does it, use that.

## Code

The base is the [Google Python Style Guide](https://google.github.io/styleguide/pyguide.html).

- **One job per module and per class.** If you can't say what it is for in one sentence without "and", split it.
- **A function earns its name** when it names a domain idea or hides a conversion, such as `standardize_date(value: str | date) -> date`. A function that only renames or forwards another call does not.
- **Constants at the top of the module**, named, with a comment when the value isn't obvious. A value that differs per host is a config setting.
- **No work at import time.** Importing a module reads no files, opens no connections and builds no clients.
- **Pass dependencies in.** A function gets its config, clients and paths as arguments.
- **Keep decisions apart from effects.** Decide in plain functions; run network calls, queries and file I/O in a thin layer around them, so the decisions test without a fixture.
- **Make anything that may run twice idempotent.**
- **Structured data is a typed object.** Parse data from outside into a frozen dataclass at the boundary, not a `dict` passed between functions. A new schema, record or config object has its fields in the owner's design before anything is built on it.
- **Name the field in the message.** A refusal starts with the field or check that failed: `"route: 999 is not a CTA route"`.
- **Log levels say what the reader must do.** `error`: an operation failed. `warning`: something was ignored or worked around. `info`: progress a person watching a long run wants. `debug`: detail for a fault.
- **Raise or log, not both.** Library code that raises does not also log; the `main()` that catches it reports it once.
- **Never log a secret.** Name the key or file, never its value. Don't log a whole config, request or response. Log an exception from a client that holds a key by its type, not its message.
- **Docstrings:** a module's says what it is for, its public names, its limits and why; a function's (Google style) says what it returns or raises and any contract the signature can't show. **Comments say why**, at the line that needs it. No plan or step IDs in code: cite an issue (`#43`) or a docs page.
- **Tests:** one test file per module, named for the behaviour (`test_a_late_prediction_is_dropped`); shared setup is a fixture in `tests/conftest.py`; assert whole values so a failure prints them.

## Prose

Docs, docstrings, comments, commit messages, PR descriptions and issues. IDs are from [agent-style](https://github.com/yzhao062/agent-style), so a reviewer can cite one.

- **Say what a thing is before what it does (RULE-01)**, and expand an acronym on first use.
- **Cut needless words (RULE-04). Short sentences, one idea each (RULE-12).**
- **Keep the actor in the sentence (RULE-02):** "the poller writes the prediction".
- **One term per thing (RULE-F).**
- **Lists for parallel items, paragraphs for an argument (RULE-A, RULE-B). Sentence-case headings (RULE-G).**
