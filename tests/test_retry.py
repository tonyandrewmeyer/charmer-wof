"""A cell re-run once after a provider error (2026-12-03): what counts as one, the
retry itself, the linked records, and the readers that treat the first attempt as
superseded."""

from __future__ import annotations

import json
import pathlib

import pytest
import test_omp_adapter as omp_tests
import test_pi_adapter as pi_tests

from charmer_wof import cli, ladder, planner, store, workspace
from charmer_wof.adapters import omp, opencode
from charmer_wof.adapters.base import AdapterResult
from charmer_wof.config import Caps
from charmer_wof.record import current_series
from charmer_wof.retry import is_provider_error
from charmer_wof.schema import RunRecord

# The reason on the first monthly anchor run's errored record (results branch,
# run id c70fbb5f..., 2026-12-03), exactly as stored.
TOGETHER_STREAM = (
    "Upstream error from Together: Stream error: h2 protocol error: "
    "error reading a body from connection"
)

# --- what counts as a provider error ---------------------------------------------


def _pi_stream(error_message: str) -> list[bytes]:
    """pi's recorded session up to its first turn, then a request that fails."""
    lines = pi_tests.ONELINE.read_bytes().splitlines(keepends=True)
    first_turn = next(i for i, line in enumerate(lines) if json.loads(line)["type"] == "turn_end")
    failed = [
        {"type": "turn_start"},
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "error",
                "errorMessage": error_message,
                "usage": {"cost": {"total": 0, "totalFromProvider": True}},
            },
        },
        {"type": "turn_end"},
        {"type": "agent_end"},
        {"type": "agent_settled"},
    ]
    return lines[: first_turn + 1] + [json.dumps(r).encode() + b"\n" for r in failed]


def test_the_together_stream_error_through_the_pi_adapter(tmp_path, monkeypatch, config):
    adapter = pi_tests._adapter(monkeypatch, _pi_stream(TOGETHER_STREAM))
    result = adapter.run(
        pi_tests._ws(tmp_path), "p", config.models["glm-5-3"], Caps(), "WOF_TEST_KEY"
    )
    assert result.exit_reason == "error" and result.error == TOGETHER_STREAM
    assert result.details["retries"] == 0  # pi's own auto-retry didn't fire, as on the day
    assert is_provider_error("pi", result.exit_reason, result.error)


def test_a_credit_error_through_the_pi_adapter_is_not_one(tmp_path, monkeypatch, config):
    adapter = pi_tests._adapter(monkeypatch, _pi_stream("402 insufficient credits"))
    result = adapter.run(
        pi_tests._ws(tmp_path), "p", config.models["glm-5-3"], Caps(), "WOF_TEST_KEY"
    )
    assert result.exit_reason == "error"
    assert not is_provider_error("pi", result.exit_reason, result.error)


def test_omp_reports_provider_errors_the_way_pi_does():
    # omp's stream is pi's shape; its assistant message carries the same errorMessage.
    lines = [
        *omp_tests._lines()[:-1],
        json.dumps(
            {
                "type": "message_end",
                "message": {
                    "role": "assistant",
                    "stopReason": "error",
                    "errorMessage": "Provider returned error",
                    "usage": {"cost": {"total": 0}},
                },
            }
        ).encode(),
    ]
    parsed = omp.parse_lines(line.decode() for line in lines)
    reason, error = omp.outcome(parsed, "completed", 1, "", Caps(), wall=10.0)
    assert reason == "error" and error == "Provider returned error"
    assert is_provider_error("omp", reason, error)
    # omp's "Deadline exceeded" is its time cap, never a provider error.
    deadline = omp.parse_lines(
        [json.dumps({"type": "message_end", "message": {
            "role": "assistant", "stopReason": "aborted", "errorMessage": "Deadline exceeded"}})]
    )  # fmt: skip
    reason, error = omp.outcome(deadline, "completed", 1, "", Caps(), wall=10.0)
    assert reason == "time_cap" and not is_provider_error("omp", reason, error)


def _opencode_error(kind: str, message: str) -> tuple[str, str | None]:
    """An OpenCode 2.2.6 ``error`` event (its ``{type, message, status}`` shape), parsed
    and judged the way the adapter does."""
    event = {
        "type": "error",
        "timestamp": 1794578925146,
        "sessionID": "ses_x",
        "error": {"type": kind, "message": message, "status": 502},
    }
    parsed = opencode.parse_lines([json.dumps(event)])
    return opencode.outcome(parsed, "completed", 1, "")


@pytest.mark.parametrize(
    ("kind", "message", "expected"),
    [
        ("provider.internal", TOGETHER_STREAM, True),
        ("provider.internal", "Response ended unexpectedly.", True),
        (
            "provider.transport",
            "Can't reach openrouter.ai. Check the network connection. (socket hang up)",
            True,
        ),
        ("provider.error", "Provider returned error", True),
        ("provider.error", "Model does not support tools", False),
        ("provider.no-route", "Model unavailable", False),
        ("provider.rate-limit", "Rate limit exceeded", False),
        ("provider.quota", "Insufficient credits", False),
        ("provider.timeout", "Request timed out", False),
        ("provider.invalid-output", "The model exceeded its output limit", False),
        ("provider.internal", "429 Too Many Requests", False),
    ],
)
def test_opencode_error_types(kind, message, expected):
    reason, error = _opencode_error(kind, message)
    assert reason == "error" and error == f"{kind}: {message}"
    assert is_provider_error("opencode", reason, error) is expected


def test_opencode_step_finished_with_an_error_alongside_is_neutral():
    error = f"provider.internal: {TOGETHER_STREAM}; step finished with an error"
    assert is_provider_error("opencode", "error", error)
    assert not is_provider_error("opencode", "error", "step finished with an error")
    assert not is_provider_error(
        "opencode", "error", "provider.internal: x; provider.no-route: Model unavailable"
    )


@pytest.mark.parametrize(
    ("harness", "exit_reason", "error"),
    [
        # Caps: the adapter stopped the agent, whatever the text.
        ("pi", "turn_cap", None),
        ("pi", "cost_cap", None),
        ("omp", "time_cap", None),
        ("pi", "completed", None),
        # The harness exiting without a model error (also what a late isolation
        # failure looks like), even when its stderr mentions the provider.
        ("pi", "error", "pi exited 1: unshare: write failed /proc/self/uid_map"),
        ("pi", "error", "pi exited 1: Upstream error from Together: Stream error"),
        ("omp", "error", "omp exited 1: "),
        ("opencode", "error", "opencode exited 1: boom"),
        ("opencode", "error", "opencode made no model request"),
        # Errors a second attempt wouldn't fix, or that aren't the provider.
        ("pi", "error", "402 insufficient credits"),
        ("pi", "error", "429 Rate limit exceeded: upstream error from Together"),
        ("pi", "error", "Request timed out"),
        ("pi", "error", "assistant message ended in error"),
        ("omp", "error", "assistant message aborted"),
        ("pi", "error", "Context window exceeded: 1048576 tokens"),
    ],
)
def test_not_provider_errors(harness, exit_reason, error):
    assert not is_provider_error(harness, exit_reason, error)


@pytest.mark.parametrize(
    "error",
    [
        TOGETHER_STREAM,
        "Provider returned error",
        "502 Bad Gateway",
        "503 Service Unavailable",
        "terminated",
        "Connection error.",
        "other side closed",
    ],
)
def test_pi_provider_errors(error):
    assert is_provider_error("pi", "error", error)
    assert is_provider_error("omp", "error", error)


def test_the_agent_s_tool_errors_are_not_in_the_error():
    # pi counts a failed tool call in tool_errors and the run still completes.
    lines = [json.dumps({"type": "tool_execution_end", "isError": True})]
    lines += [json.dumps({"type": "agent_settled"})]
    from charmer_wof.adapters import pi

    parsed = pi.parse_lines(lines)
    assert parsed.tool_errors == 1 and parsed.errors == []


# --- the retry -----------------------------------------------------------------

CELL = "new-gotify-k8s/pi/glm-5-3/none/0"


class ScriptedAgent:
    """An adapter whose attempts end as scripted: (exit_reason, error) per run."""

    name = "pi"

    def __init__(self, *outcomes: tuple[str, str | None]):
        self.outcomes = list(outcomes)
        self.seen: list[tuple[pathlib.Path, Caps, list[str]]] = []

    def version(self) -> str:
        return "1.5.2"

    def context_file(self) -> str:
        return "CLAUDE.md"

    def run(self, ws, prompt, model, caps, key_env, *, env=None, hide=()):
        # Each attempt must start from the prepared base, not the last one's work.
        self.seen.append((ws, caps, sorted(p.name for p in ws.iterdir())))
        exit_reason, error = self.outcomes.pop(0)
        (ws / "src").mkdir(exist_ok=True)
        (ws / "src" / f"attempt{len(self.seen)}.py").write_text("import ops\n")
        return AdapterResult(
            exit_reason=exit_reason,
            cost_usd=0.25,
            turns=4,
            wall_seconds=12.0,
            provider="Together",
            events=[],
            error=error,
        )


@pytest.fixture
def prepared(config, tmp_path):
    planned = planner.resolve(config, CELL)
    task, treatment = config.tasks[planned.cell.task], config.treatments["none"]
    return planned, workspace.prepare(task, treatment, None, tmp_path / "ws" / "slug")


def test_a_provider_error_is_retried_once_on_a_fresh_copy(config, prepared, tmp_path):
    planned, ws = prepared
    agent = ScriptedAgent(("error", TOGETHER_STREAM), ("completed", None))
    dest = tmp_path / "ws-retry" / "slug"
    attempts = ladder.run_agent_with_retry(config, planned, ws, dest, adapter=agent, hide=[])
    assert [a.result.exit_reason for a in attempts] == ["error", "completed"]
    assert [a.provider_error for a in attempts] == [True, False]
    assert attempts[1].ws.path == dest and attempts[1].ws.base_sha == ws.base_sha
    # Same caps both times, and the second started from the prepared base.
    assert agent.seen[0][1] == agent.seen[1][1] == config.plan.caps
    assert agent.seen[0][2] == agent.seen[1][2]
    assert not (dest / "src" / "attempt1.py").exists()
    first = ladder.load_agent_result(ws, CELL)
    second = ladder.load_agent_result(attempts[1].ws, CELL)
    assert first.details["retry"] == {"attempt": 1, "retried": True, "reason": TOGETHER_STREAM}
    assert second.details["retry"]["attempt"] == 2


@pytest.mark.parametrize(
    "outcome",
    [
        ("turn_cap", None),
        ("time_cap", None),
        ("cost_cap", None),
        ("completed", None),
        ("error", "pi exited 1: unshare: write failed"),  # the harness or isolation failed
        ("error", "402 insufficient credits"),
    ],
)
def test_no_retry_otherwise(config, prepared, tmp_path, outcome):
    planned, ws = prepared
    agent = ScriptedAgent(outcome)
    dest = tmp_path / "ws-retry" / "slug"
    attempts = ladder.run_agent_with_retry(config, planned, ws, dest, adapter=agent, hide=[])
    assert len(attempts) == 1 and len(agent.seen) == 1
    assert not dest.exists()
    assert "retry" not in ladder.load_agent_result(ws, CELL).details


def test_never_a_third_attempt(config, prepared, tmp_path):
    planned, ws = prepared
    agent = ScriptedAgent(("error", TOGETHER_STREAM), ("error", "Provider returned error"))
    dest = tmp_path / "ws-retry" / "slug"
    attempts = ladder.run_agent_with_retry(config, planned, ws, dest, adapter=agent, hide=[])
    assert len(attempts) == 2 and len(agent.seen) == 2  # ScriptedAgent would raise on a third
    assert attempts[1].result.exit_reason == "error" and attempts[1].provider_error


def test_isolation_refusal_is_not_retried(config, prepared, tmp_path):
    planned, ws = prepared

    class Refuses(ScriptedAgent):
        def run(self, *a, **kw):
            raise RuntimeError("could not isolate the agent")

    dest = tmp_path / "ws-retry" / "slug"
    with pytest.raises(RuntimeError, match="isolate"):
        ladder.run_agent_with_retry(config, planned, ws, dest, adapter=Refuses(), hide=[])
    assert not dest.exists()


# --- the records -------------------------------------------------------------------


def _score(ws_path: pathlib.Path, results: pathlib.Path, capsys, *extra: str) -> dict:
    args = ["score", CELL, "--workspace", str(ws_path), "--tiers", "process"]
    code = cli.main([*args, "--results", str(results), *extra])
    out = capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out.splitlines()[-1])


@pytest.fixture
def retried_pair(config, prepared, tmp_path, capsys):
    planned, ws = prepared
    agent = ScriptedAgent(("error", TOGETHER_STREAM), ("completed", None))
    dest = tmp_path / "ws-retry" / "slug"
    ladder.run_agent_with_retry(config, planned, ws, dest, adapter=agent, hide=[])
    results = tmp_path / "records.jsonl"
    first = _score(ws.path, results, capsys)
    second = _score(dest, results, capsys, "--retry-of", first["run_id"])
    return results, first, second


def test_both_records_are_kept_and_linked(retried_pair):
    results, first, second = retried_pair
    a, b = store.read(results)
    assert (a.run_id, b.run_id) == (first["run_id"], second["run_id"])
    assert a.retried and a.retry_of is None and a.superseded
    assert a.tiers.process.status == "error" and a.tiers.process.reason == TOGETHER_STREAM
    assert b.retry_of == a.run_id and not b.retried and not b.superseded
    assert b.tiers.process.status == "pass"
    assert "attempt2.py" in b.artefacts.agent_diff and "attempt1.py" not in b.artefacts.agent_diff
    assert first["retried"] and second["retry_of"] == first["run_id"]


def test_a_retry_must_be_scored_with_retry_of(config, prepared, tmp_path, capsys):
    planned, ws = prepared
    agent = ScriptedAgent(("error", TOGETHER_STREAM), ("completed", None))
    dest = tmp_path / "ws-retry" / "slug"
    ladder.run_agent_with_retry(config, planned, ws, dest, adapter=agent, hide=[])
    args = ["score", CELL, "--tiers", "process", "--results", str(tmp_path / "r.jsonl")]
    assert cli.main([*args, "--workspace", str(dest)]) == 2
    assert "--retry-of" in capsys.readouterr().err
    assert cli.main([*args, "--workspace", str(ws.path), "--retry-of", "abc"]) == 2
    assert "first" in capsys.readouterr().err


def test_record_refuses_a_retried_retry(record):
    data = record.model_dump()
    with pytest.raises(ValueError, match="never retried"):
        RunRecord.model_validate({**data, "retried": True, "retry_of": "r0"})
    with pytest.raises(ValueError, match="itself"):
        RunRecord.model_validate({**data, "retry_of": data["run_id"]})


def test_stored_records_read_as_not_retried():
    from charmer_wof.config import PACKAGE_ROOT

    for r in store.iter_records(PACKAGE_ROOT / "results" / "results.jsonl"):
        assert not r.retried and r.retry_of is None


# --- the readers ---------------------------------------------------------------------


def test_planner_counts_the_retry_not_the_superseded_attempt(config, retried_pair):
    results, _, _ = retried_pair
    counts = planner.record_counts(store.iter_records(results), current_series(config))
    assert counts[planner.cell_key(planner.resolve(config, CELL).cell)] == 1


def test_show_counts_superseded(retried_pair, capsys):
    results, _, _ = retried_pair
    assert cli.main(["show", str(results)]) == 0
    assert "2 records (0 dry runs, 1 superseded by a retry)" in capsys.readouterr().out


def test_gold_check_skips_the_superseded_attempt(retried_pair, capsys):
    results, first, _second = retried_pair
    assert cli.main(["gold-check", str(results)]) == 0
    out = capsys.readouterr()
    rows = out.out.splitlines()[1:]
    assert len(rows) == 1 and rows[0].split("\t")[1] == CELL
    assert f"{first['run_id']} ({CELL}): superseded by a retry" in out.err


def test_rescore_keeps_the_pair_linked(config, retried_pair):
    results, _, _ = retried_pair
    a, b = store.read(results)
    # Static didn't run in these records, so re-score from a copy that has it.
    static = a.tiers.static.model_copy(
        update={
            "status": "pass",
            "reason": None,
            "details": {"checks": {"ruff": {"status": "pass"}}},
        }
    )
    a2 = a.model_copy(update={"tiers": a.tiers.model_copy(update={"static": static})})
    b2 = b.model_copy(update={"tiers": b.tiers.model_copy(update={"static": static})})
    new_a, new_b = ladder.rescore(config, a2), ladder.rescore(config, b2)
    assert new_a.retried and new_a.superseded
    assert new_b.retry_of == new_a.run_id


# --- eval.yml --------------------------------------------------------------------------


def test_eval_workflow_retries_and_scores_both_attempts():
    from charmer_wof.config import PACKAGE_ROOT

    text = (PACKAGE_ROOT / ".github" / "workflows" / "eval.yml").read_text()
    assert '--retry-workspace "$W/ws-retry/$SLUG"' in text
    assert "--retry-of" in text
    assert "retried once after a provider error" in text
