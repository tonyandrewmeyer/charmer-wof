"""The changes after the 2026-12-07 scheduled run (scoring-code version 8).

The two pi cells that failed in that run ended the same way: a last response
with no tool call, which pi recorded as ``completed``. One wrote its tool
calls as text in DeepSeek's own syntax; the other looped until it was cut
off at the output limit. The messages below have those shapes, made small.
"""

from __future__ import annotations

import collections
import json

from charmer_wof import ladder, store
from charmer_wof.adapters import _common, omp, pi
from charmer_wof.adapters.base import AdapterResult
from charmer_wof.config import PACKAGE_ROOT
from charmer_wof.scoring import SCORING_CODE_VERSION
from charmer_wof.scoring.process import process_outcome, response_tags

DSML = (
    "<\uff5cDSML\uff5ctool_calls>\n"
    '<\uff5cDSML\uff5cinvoke name="edit">\n'
    '<\uff5cDSML\uff5cparameter name="path" string="true">'
    "charmcraft.yaml</\uff5cDSML\uff5cparameter>\n"
    "</\uff5cDSML\uff5cinvoke>\n"
    "</\uff5cDSML\uff5ctool_calls>"
)


def assistant(content, stop, output=100):
    return {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "content": content,
            "stopReason": stop,
            "usage": {"output": output, "cost": {"total": 0.01, "totalFromProvider": True}},
        },
    }


def tool_call(name="read"):
    return {
        "type": "toolCall",
        "id": "call_1",
        "name": name,
        "arguments": {"path": "src/charm.py"},
    }


def text(s):
    return {"type": "text", "text": s}


def stream(*final, stop="stop"):
    """A run of two ordinary turns, then ``final`` as the last assistant message."""
    lines = [
        assistant([text("Let me look."), tool_call()], "toolUse"),
        {"type": "turn_end"},
        assistant([tool_call("bash")], "toolUse"),
        {"type": "turn_end"},
        assistant(list(final), stop),
        {"type": "turn_end"},
    ]
    return [json.dumps(r) for r in lines]


def test_the_final_message_keeps_its_start_and_end():
    plan = "Now I have a full plan. " * 200
    parsed = pi.parse_lines(stream(text(plan + DSML)))
    final = parsed.final
    assert final["stop_reason"] == "stop" and final["tool_calls"] == 0
    assert final["text_chars"] == len(plan + DSML)
    assert final["tool_call_markup"] == ["deepseek-dsml"]
    kept = final["text"]
    assert kept.startswith("Now I have a full plan.") and kept.endswith(DSML[-1000:])
    assert "characters left out" in kept
    assert len(kept) < _common.FINAL_TEXT_HEAD + _common.FINAL_TEXT_TAIL + 100


def test_a_short_final_message_is_kept_whole():
    final = _common.final_message({"content": [text("Done."), tool_call()], "stopReason": "stop"})
    assert final == {
        "stop_reason": "stop",
        "tool_calls": 1,
        "text_chars": 5,
        "tool_call_markup": [],
        "text": "Done.",
    }


def test_omp_keeps_the_final_message_too():
    parsed = omp.parse_lines(stream(text("All done; the tests pass.")))
    assert parsed.final["text"] == "All done; the tests pass."
    assert parsed.final["tool_call_markup"] == []


def details(lines):
    parsed = pi.parse_lines(lines)
    return {
        "stop_reasons": dict(collections.Counter(parsed.stop_reasons)),
        "final_message": parsed.final,
    }


def run(adapter_details):
    return AdapterResult(
        exit_reason="completed",
        cost_usd=0.24,
        turns=12,
        wall_seconds=609.0,
        provider="Wafer",
        events=[],
        details=adapter_details,
    )


def test_tool_calls_written_as_text_are_tagged(config):
    d = details(stream(text("I'll write the change now.\n" + DSML)))
    out = process_outcome(run(d), config.treatments["none"], config.plan.caps, changed=[])
    assert out.status == "pass" and out.exit_reason == "completed"
    assert out.failure_tags == ["no-edits", "tool-calls-as-text"]
    assert out.details["adapter"]["final_message"]["tool_call_markup"] == ["deepseek-dsml"]


def test_markup_beside_a_real_tool_call_is_not_tagged():
    d = details(stream(text("Writing <tool_call> by hand in a docstring."), tool_call("edit")))
    assert response_tags(d) == []


def test_a_response_cut_off_at_the_output_limit_is_tagged(config):
    d = details(stream(text("I'll write. End.\n" * 500), stop="length"))
    assert d["stop_reasons"] == {"toolUse": 2, "length": 1}
    out = process_outcome(
        run(d), config.treatments["none"], config.plan.caps, changed=["lib/x.py"]
    )
    assert out.failure_tags == ["output-truncated"]


def test_opencode_finish_reasons_count_too():
    assert response_tags({"finish_reasons": {"tool-calls": 9, "length": 1}}) == [
        "output-truncated"
    ]
    assert response_tags({"finish_reasons": {"tool-calls": 9, "stop": 1}}) == []


def test_records_without_the_new_fields_get_no_new_tags():
    assert response_tags({}) == []
    assert response_tags({"stop_reasons": {"toolUse": 12, "stop": 1}}) == []


def test_the_tags_are_in_the_vocabulary(config):
    process_tags = config.tags_for("process")
    assert {"output-truncated", "tool-calls-as-text"} <= set(process_tags)


def test_scoring_code_version():
    assert SCORING_CODE_VERSION == "8"


def test_rescore_adds_output_truncated_from_the_stop_reasons(config):
    invalid = (
        PACKAGE_ROOT / "results" / "invalid" / "2026-11-17-haproxy-salt-copied-upstream.jsonl"
    )
    (old,) = store.iter_records(invalid)
    data = old.model_dump(mode="python")
    adapter = data["tiers"]["process"]["details"].setdefault("adapter", {})
    adapter["stop_reasons"] = {"toolUse": 12, "length": 1}
    data["tiers"]["process"]["failure_tags"] = ["output-truncated"]
    record = type(old).model_validate(data)
    new = ladder.rescore(config, record)
    # Added once, not twice, and nothing else in the tier changes.
    assert new.tiers.process.failure_tags.count("output-truncated") == 1
    assert new.tiers.process.cost_usd == old.tiers.process.cost_usd
    unchanged = ladder.rescore(config, old)
    assert "output-truncated" not in unchanged.tiers.process.failure_tags
