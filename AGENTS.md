# Agent Instructions

## Package Manager
Use **uv**: `uv sync`, `uv run wof --help`. Commit `uv.lock` with any dependency change.

## File-Scoped Commands
| Task | Command |
|------|---------|
| Lint | `uv run ruff check path/to/file.py` |
| Format | `uv run ruff format path/to/file.py` |
| Test | `uv run pytest tests/test_file.py` |
| Workflows | `uv run --group workflows actionlint` and `uv run --group workflows zizmor .github` |

The full set that CI runs is in `.github/workflows/ci.yml`.

## Versions to Bump
- `version` of a task in `config/tasks.toml`: any change to what its agent sees or its oracle checks.
- `version` of a treatment in `config/treatments.toml`: any change to what it gives the agent.
- `SCORING_CODE_VERSION` in `src/charmer_wof/scoring/__init__.py`: any change that could move a score, tag, or metric for the same agent output. Add a line to its history. Don't bump it for refactors, because a bump starts a new series.
- `uv run wof schema --write` after changing `src/charmer_wof/schema.py`.

## Key Conventions
- Real runs cost money. Use `wof run --dry-run` unless asked for a real one, and don't trigger `eval.yml` or `egress-audit.yml`.
- Never put a run's workspace inside this checkout. The adapters refuse it, because the agent would read this file.
- `tasks/` and `treatments/` are experiment inputs, not project code or docs. Ruff skips them. Don't tidy them.
- `tasks/*/starter/CLAUDE.md` is for the agents under test, not for you.
- Never edit or delete stored records. Move an invalid one to `results/invalid/` and explain it in the README there.
- Scheduled results are on the `results` branch, which only `eval.yml` writes to.
- New failure tags go in `config/failure_tags.toml`.
- Harness versions are pinned in `config/harnesses.toml`. Check `ci/install-harness.sh` for matching pins when bumping one.

## Commits
Use conventional commit prefixes with a scope, such as `fix(scoring): ...`.

AI commits MUST include:
```
Co-Authored-By: (the agent's name and attribution byline)
```
