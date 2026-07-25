"""Logging and cost: the machine record, the readable one, and the money."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codeagent.agent import CodingAgent
from codeagent.model import ScriptedClient, ScriptedResponse, Usage
from codeagent.pricing import (
    CACHE_READ_MULTIPLIER,
    CACHE_WRITE_MULTIPLIER,
    estimate_cost,
    format_cost,
    pricing_for,
)
from codeagent.runlog import NullLogger, RunLogger, redact
from codeagent.sandbox import LocalSandbox
from codeagent.workspace import Workspace

from tests.test_agent import FIX, ISSUE, RUN


# ---------------------------------------------------------------------------- pricing


def test_cost_counts_cache_tokens_at_their_own_rates():
    usage = Usage(
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_creation_input_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
    )

    cost = estimate_cost(usage, "claude-opus-5")

    # $5/MTok in, $25/MTok out, writes at 1.25x input, reads at 0.1x input.
    expected = 5.0 + 5.0 * CACHE_WRITE_MULTIPLIER + 5.0 * CACHE_READ_MULTIPLIER + 25.0
    assert cost == pytest.approx(expected)


def test_a_cached_run_is_far_cheaper_than_counting_every_token_at_full_price():
    """The whole reason cache tokens are tracked separately."""
    cached = Usage(input_tokens=2_000, cache_read_input_tokens=998_000, output_tokens=0)
    uncached = Usage(input_tokens=1_000_000, output_tokens=0)

    assert estimate_cost(cached, "claude-opus-5") < estimate_cost(uncached, "claude-opus-5") / 5


def test_an_unknown_model_costs_an_honest_unknown():
    assert estimate_cost(Usage(input_tokens=1000), "some-other-model") is None
    assert pricing_for("some-other-model") is None
    assert format_cost(None) == "unknown"


def test_small_costs_keep_their_significant_digits():
    assert format_cost(0.0035) == "$0.0035"
    assert format_cost(12.5) == "$12.50"


# -------------------------------------------------------------------------- redaction


@pytest.mark.parametrize(
    "value, expected_absent",
    [
        ("key is sk-ant-api03-SECRETVALUE123456", "SECRETVALUE123456"),
        ("ANTHROPIC_API_KEY=sk-ant-abcdefghijkl", "sk-ant-abcdefghijkl"),
        ("GITHUB_TOKEN: ghp_realtokenvalue", "ghp_realtokenvalue"),
    ],
)
def test_secrets_are_scrubbed_before_anything_is_written(value: str, expected_absent: str):
    assert expected_absent not in str(redact(value))


def test_redaction_reaches_into_nested_payloads():
    payload = {"env": [{"line": "MY_SECRET=hunter2"}], "safe": "ordinary text"}

    scrubbed = redact(payload)

    assert "hunter2" not in json.dumps(scrubbed)
    assert scrubbed["safe"] == "ordinary text"


# ------------------------------------------------------------------------ null logger


def test_the_null_logger_accepts_everything_and_writes_nothing(tmp_path: Path):
    logger = NullLogger()

    logger.log("anything", value=1)

    assert logger.finish(object()) == {}
    assert list(tmp_path.iterdir()) == []


# ----------------------------------------------------------------------- run logger


def test_events_are_ordered_timestamped_and_one_per_line(tmp_path: Path):
    logger = RunLogger(tmp_path / "run", model="claude-opus-5")

    logger.log("run_started", issue="something is broken")
    logger.log("tool_call", tool="grep", arguments={"pattern": "x"}, result="1 match")

    lines = (tmp_path / "run" / "events.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [record["step"] for record in records] == [1, 2]
    assert [record["event"] for record in records] == ["run_started", "tool_call"]
    assert records[0]["timestamp"].endswith("+00:00")
    assert records[1]["elapsed_seconds"] >= records[0]["elapsed_seconds"]


def test_a_rerun_replaces_the_previous_record(tmp_path: Path):
    run_dir = tmp_path / "run"
    RunLogger(run_dir).log("first", value=1)
    RunLogger(run_dir).log("second", value=2)

    lines = (run_dir / "events.jsonl").read_text().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "second"


# --------------------------------------------------------------- end-to-end with the agent


@pytest.fixture
def logged_run(workspace: Workspace, tmp_path: Path):
    logger = RunLogger(tmp_path / "runs" / "demo", model="claude-opus-5", instance_id="calc-1")
    with LocalSandbox(workspace) as sandbox:
        agent = CodingAgent(workspace, sandbox, ScriptedClient([RUN, FIX, RUN]), logger=logger)
        result = agent.run(ISSUE)
    summary = logger.finish(result)
    return logger, result, summary


def test_a_whole_run_is_reconstructable_from_the_event_log(logged_run):
    logger, result, _ = logged_run

    records = [
        json.loads(line)
        for line in (logger.run_dir / "events.jsonl").read_text().splitlines()
    ]
    events = [record["event"] for record in records]

    assert events[0] == "run_started"
    assert events[-1] == "run_finished"
    assert events.count("attempt") == result.attempts_used
    assert "model_turn" in events
    assert "tool_call" in events
    # Steps are contiguous, so a gap means a lost event rather than a quiet one.
    assert [record["step"] for record in records] == list(range(1, len(records) + 1))


def test_the_summary_is_the_row_that_ends_up_in_the_results_table(logged_run):
    logger, result, summary = logged_run

    assert summary["resolved"] is True
    assert summary["status"] == "resolved"
    assert summary["instance_id"] == "calc-1"
    assert summary["model"] == "claude-opus-5"
    assert summary["attempts_used"] == 2
    assert summary["model_calls"] == result.model_calls
    assert summary["cost_usd"] > 0
    assert summary["usage"]["total_input_tokens"] > 0

    assert summary["attempts"][0]["green"] is False
    assert summary["attempts"][0]["category"] == "assertion"
    assert summary["attempts"][1]["green"] is True

    on_disk = json.loads((logger.run_dir / "summary.json").read_text())
    assert on_disk == summary


def test_the_patch_is_written_next_to_the_summary(logged_run):
    logger, result, _ = logged_run

    patch = (logger.run_dir / "patch.diff").read_text()

    assert patch == result.patch
    assert "sum(values) / len(values)" in patch


def test_the_transcript_reads_like_an_account_of_the_run(logged_run):
    logger, _, _ = logged_run

    transcript = (logger.run_dir / "transcript.md").read_text()

    assert "# Run `demo`" in transcript
    assert "**Outcome**: resolved" in transcript
    assert "**Attempt 1 — FAIL**" in transcript
    assert "**Attempt 2 — PASS**" in transcript
    assert "tests/test_core.py::test_mean_of_integers" in transcript
    assert "Integer division in mean()" in transcript  # the model's own words
    assert "**Cost**: $" in transcript


def test_an_unresolved_run_is_summarised_honestly(workspace: Workspace, tmp_path: Path):
    logger = RunLogger(tmp_path / "run", model="claude-opus-5")
    script = [RUN, ScriptedResponse(text="I cannot fix this."), ScriptedResponse(text="Done.")]
    with LocalSandbox(workspace) as sandbox:
        result = CodingAgent(workspace, sandbox, ScriptedClient(script), logger=logger).run(ISSUE)

    summary = logger.finish(result)

    assert summary["resolved"] is False
    assert summary["status"] == "model_finished"
    assert summary["attempts"][0]["failed"] == ["tests/test_core.py::test_mean_of_integers"]
    assert "**Outcome**: model_finished" in (logger.run_dir / "transcript.md").read_text()


def test_long_tool_output_is_kept_in_full_in_jsonl_and_trimmed_in_the_transcript(
    tmp_path: Path,
):
    logger = RunLogger(tmp_path / "run")
    big = "x" * 5_000

    logger.log("tool_call", tool="grep", arguments={}, result=big)
    logger.finish(_FakeResult())

    record = json.loads((logger.run_dir / "events.jsonl").read_text().splitlines()[0])
    assert len(record["result"]) == 5_000
    assert "see events.jsonl" in (logger.run_dir / "transcript.md").read_text()


class _FakeResult:
    """Enough of an AgentResult to render a summary."""

    from codeagent.agent import StopReason as _StopReason

    status = _StopReason.MODEL_FINISHED
    resolved = False
    message = ""
    attempts: list = []
    attempts_used = 0
    model_calls = 0
    elapsed_seconds = 1.0
    usage = Usage()
    patch = ""
