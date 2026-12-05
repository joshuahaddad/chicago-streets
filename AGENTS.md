# AGENTS.md

Guidance for agents working in this repository. `CLAUDE.md` is a symlink to this file. A rule a tool can check is a check, not a line here: see [Style](docs/Style.md) for where they live.

## What this repo is

chicago-streets is a project built on public Chicago data. Its first part is a live CTA (Chicago Transit Authority) bus-arrival service: FastAPI, Postgres, Redis and OpenTelemetry. Later parts are an evaluated LLM analyst and a causal study.

The project is design-first. The owner designs each part, in the notes in `docs/design/`, and must understand every line that lands. Agents write code to the owner's designs; they do not choose the design. The repo is public: nothing secret and nothing personal goes in it.

## How work is done here

The owner checks their understanding of every step before it lands, so work in small steps they can follow. Subagents may help, but you report what they did.

1. **Design.** Don't write or change a design note unless the owner asks.
2. **Sketch the shape first.** When a change adds requests, data flows or steps, draw a mermaid `flowchart` or `sequenceDiagram` in chat before writing code.
3. **Build in steps.** A failing test that states the behaviour, then the code. Say what each step does and why. Stop when the design doesn't cover something.
4. **Pull request.** One task per branch, off `main`; open it with `gh pr create` and fix failures `gh pr checks` shows. Never push to `main`, and never merge: the owner does.

## Principles

1. **The owner designs.** A schema, an interface, a dependency, a module boundary or a new service is the owner's decision. When the design doesn't cover something, ask or write the options down. Don't pick one and build on it.
2. **Code the owner can read.** The plain version over the clever one, small PRs over large ones, a standard library or named dependency over a hand-rolled helper. A PR explains anything a reader couldn't work out from the diff.
3. **No aliases for moved code.** When code moves or is renamed, update every caller, test and doc in the same change and delete the old one. No shims, re-exports or old names kept "so X keeps working".
4. **Nothing secret.** Name an environment variable or a file, never its value.

## Checks

```bash
uv sync                      # add dependencies with `uv add`, only those the design names
uv run pytest                # tests; Postgres and Redis run in Docker
uv run ruff check && uv run ruff format --check && uv run pyright
uv run pre-commit install    # once per clone
```

The pre-commit hooks fix staged files, so a commit can fail because a hook changed one: read the diff, stage it, commit again.

## Documentation

One page per component in `docs/`, summary first; a module's rules are its docstring, which the page links. A behaviour change updates its page or docstring in the same PR. Cite code by file and function, never line numbers. State what is true at this commit: plans go in GitHub issues.
