# charmer-wof

[![CI](https://github.com/tonyandrewmeyer/charmer-wof/actions/workflows/ci.yml/badge.svg)](https://github.com/tonyandrewmeyer/charmer-wof/actions/workflows/ci.yml)
[![eval](https://github.com/tonyandrewmeyer/charmer-wof/actions/workflows/eval.yml/badge.svg)](https://github.com/tonyandrewmeyer/charmer-wof/actions/workflows/eval.yml)

A Warrant of Fitness for agents writing [Juju](https://canonical.com/juju) charms, run on a schedule.

Each run gives a coding agent a charming task, such as putting a removed feature back into a real charm, fixing a reported bug in one, making one run without root, or writing a new charm from a brief, and scores what it leaves behind. Repeating the same tasks over time shows how the choice of harness, model, and help (a how-to guide, a skill, visible acceptance tests) changes the result.

## Using `wof`

A run is one *cell*: `task/harness/model/treatment/rep`. List every cell in the configuration:

```shell
uv run wof plan --dry-run
```

Try the pipeline on one cell, without calling a model or spending anything:

```shell
uv run wof run --dry-run hedgedoc-ingress/pi/glm-5-3/none/0
```

Do a real run, with a lower spending cap than the default. This needs `OPENROUTER_API_KEY`, the harness installed at the version in `config/harnesses.toml`, and, for a task that changes an existing charm, a clone of that charm (the "gold"):

```shell
uv run wof run haproxy-get-configuration/pi/glm-5-3/none/0 --gold ../haproxy-operator --max-cost 1
```

Count the records in each series (records are only comparable within a series):

```shell
uv run wof show results/results.jsonl
```

## How a run is scored

Every tier runs, even when an earlier one fails:

* `static` checks the charm's metadata, libraries, and lint, and whether `charmcraft pack` builds it.
* `oracle` runs acceptance tests that are hidden from the agent (except in the `tests-target` treatment, which shows them to it).
* `process` looks at how the agent worked, such as its turns, cost, and whether it read the help it was given.
* `live` and `judge` are in the record format but aren't implemented yet, so they're always `not_run`.

The agent can't see the gold or this repository, and can't reach GitHub. Runs that copied the upstream implementation anyway are tagged.

## Installation

`wof` runs from a checkout, on Linux, with [uv](https://docs.astral.sh/uv/) and Python 3.11 or later:

```shell
git clone https://github.com/tonyandrewmeyer/charmer-wof
cd charmer-wof
uv sync
```

## Finding your way around

| Path | What's there |
|---|---|
| `config/` | Tasks, harnesses, models, treatments, scoring, and the schedule's limits |
| `tasks/` | Each task's prompt, removal diff, and hidden oracle |
| `treatments/` | The extra help given to the agent |
| `schema/` | JSON Schema for the run records |
| `src/charmer_wof/` | The `wof` command, the harness adapters, and the scoring |

`eval.yml` runs the scheduled evals and appends their records to the [`results` branch](https://github.com/tonyandrewmeyer/charmer-wof/tree/results). The `results/` directory on `main` only holds the earliest records.

## Contributing

Improvements are welcome as pull requests. CI runs these checks:

```shell
uv run ruff check .
uv run ruff format --check .
uv run wof schema --check
uv run pytest
uv run --group workflows actionlint
uv run --group workflows zizmor .github
```

## License

Apache 2.0. See [LICENSE](LICENSE).
