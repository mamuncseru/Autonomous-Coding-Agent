"""The agent loop: attempts, budgets, stagnation, and which diff comes out the end."""

from __future__ import annotations

from typing import Any, Callable

import pytest

from codeagent.agent import CodingAgent, StopReason
from codeagent.config import AgentConfig, SandboxConfig, SandboxKind, ToolLimits
from codeagent.model import ScriptedClient, ScriptedResponse
from codeagent.sandbox import LocalSandbox
from codeagent.workspace import Workspace

ISSUE = "mean([1, 2, 3, 4]) returns 2 instead of 2.5 — integer division is being used."

FIX = ScriptedResponse.calling(
    "edit_file",
    text="Integer division in mean(); switching to true division.",
    path="calc/core.py",
    old_string="return sum(values) // len(values)",
    new_string="return sum(values) / len(values)",
)
RUN = ScriptedResponse.calling("run_tests")
IDLE = ScriptedResponse(text="Nothing further from me.")


class Recorder:
    """Minimal logger stand-in, to check the agent reports its own steps."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def log(self, event: str, **payload: Any) -> None:
        self.events.append((event, payload))

    def names(self) -> list[str]:
        return [name for name, _ in self.events]


@pytest.fixture
def sandbox(workspace: Workspace):
    config = SandboxConfig(kind=SandboxKind.LOCAL, timeout_seconds=120)
    with LocalSandbox(workspace, config) as active:
        yield active


def build_agent(
    workspace: Workspace,
    sandbox: LocalSandbox,
    script,
    *,
    config: AgentConfig | None = None,
    logger: Any = None,
) -> tuple[CodingAgent, ScriptedClient]:
    client = ScriptedClient(script)
    agent = CodingAgent(workspace, sandbox, client, config or AgentConfig(), logger=logger)
    return agent, client


def cycling(*makers: Callable[[int], ScriptedResponse]):
    """A callable script that walks a repeating sequence of turn factories."""
    state = {"turn": 0}

    def script(_messages: list[dict[str, Any]]) -> ScriptedResponse:
        maker = makers[state["turn"] % len(makers)]
        response = maker(state["turn"])
        state["turn"] += 1
        return response

    return script


# ------------------------------------------------------------------------ happy path


def test_a_fix_that_works_resolves_on_the_first_attempt(workspace: Workspace, sandbox):
    agent, client = build_agent(workspace, sandbox, [FIX, RUN])

    result = agent.run(ISSUE)

    assert result.status is StopReason.RESOLVED
    assert result.resolved is True
    assert result.attempts_used == 1
    assert result.attempts[0].green is True
    assert "sum(values) / len(values)" in result.patch
    assert "calc/core.py" in result.patch
    assert client.calls == 2
    assert "resolved after 1 attempt" in result.summary()


def test_the_agent_reads_the_failure_and_fixes_it_on_the_second_attempt(
    workspace: Workspace, sandbox
):
    agent, client = build_agent(workspace, sandbox, [RUN, FIX, RUN])

    result = agent.run(ISSUE)

    assert result.status is StopReason.RESOLVED
    assert result.attempts_used == 2
    assert result.attempts[0].green is False
    assert result.attempts[0].report.failed == ("tests/test_core.py::test_mean_of_integers",)
    assert result.attempts[1].green is True

    # The failure the model saw is the parsed report, not a raw dump.
    failure_message = str(client.requests[-1]["messages"])
    assert "test_mean_of_integers" in failure_message
    assert "AssertionError" in failure_message


def test_the_issue_and_repo_layout_are_in_the_opening_message(workspace: Workspace, sandbox):
    agent, client = build_agent(workspace, sandbox, [FIX, RUN])

    agent.run(ISSUE)

    opening = client.requests[0]["messages"][0]["content"]
    assert ISSUE in opening
    assert "calc/" in opening
    assert "run_tests" in client.requests[0]["system"]
    assert "Never edit tests to make them pass" in client.requests[0]["system"]


def test_run_tests_is_offered_as_a_tool_alongside_the_editing_tools(
    workspace: Workspace, sandbox
):
    agent, client = build_agent(workspace, sandbox, [FIX, RUN])

    agent.run(ISSUE)

    names = {tool["name"] for tool in client.requests[0]["tools"]}
    assert "run_tests" in names
    assert {"grep", "read_file", "edit_file"} <= names


# --------------------------------------------------------------------------- budgets


def test_attempts_are_capped_at_the_configured_limit(workspace: Workspace, sandbox):
    """Every attempt differs, so nothing stops the run early except the cap itself."""
    script = cycling(
        lambda turn: ScriptedResponse.calling(
            "create_file", path=f"notes/step{turn}.txt", content="probing\n"
        ),
        lambda _turn: RUN,
    )
    config = AgentConfig(max_attempts=4)
    agent, _ = build_agent(workspace, sandbox, script, config=config)

    result = agent.run(ISSUE)

    assert result.status is StopReason.ATTEMPTS_EXHAUSTED
    assert result.attempts_used == 4
    assert result.resolved is False


def test_running_out_of_attempts_is_reported_to_the_model_not_hidden(
    workspace: Workspace, sandbox
):
    config = AgentConfig(max_attempts=1)
    agent, client = build_agent(workspace, sandbox, cycling(lambda _turn: RUN), config=config)

    agent.run(ISSUE)

    assert client.calls == 1  # the loop stops rather than asking for another turn


def test_a_partial_run_does_not_consume_an_attempt(workspace: Workspace, sandbox):
    partial = ScriptedResponse.calling(
        "run_tests", node_ids=["tests/test_core.py::test_median_of_odd_length"]
    )
    agent, client = build_agent(workspace, sandbox, [partial, FIX, RUN])

    result = agent.run(ISSUE)

    assert result.status is StopReason.RESOLVED
    assert result.attempts_used == 1
    assert "did not use an attempt" in str(client.requests[1]["messages"])


def test_endless_exploration_is_stopped(workspace: Workspace, sandbox):
    config = AgentConfig(max_tool_calls_per_attempt=2)
    script = cycling(lambda _turn: ScriptedResponse.calling("list_dir", path="."))
    agent, client = build_agent(workspace, sandbox, script, config=config)

    result = agent.run(ISSUE)

    assert result.status is StopReason.TOOL_BUDGET_EXHAUSTED
    assert result.attempts_used == 0
    # It is warned before it is cut off.
    assert "without running the full test suite" in str(client.requests[-1]["messages"])


# ------------------------------------------------------------------------ stagnation


def test_repeating_the_same_attempt_ends_the_run(workspace: Workspace, sandbox):
    agent, client = build_agent(workspace, sandbox, cycling(lambda _turn: RUN))

    result = agent.run(ISSUE)

    assert result.status is StopReason.STAGNATED
    assert result.attempts_used == 3
    assert "same diff produced the same failures" in result.message
    assert "your current hypothesis" in str(client.requests[-1]["messages"]).lower()


def test_stagnation_resets_when_something_actually_changes(workspace: Workspace, sandbox):
    """Two identical attempts, then a real fix — the run must not be cut off early."""
    agent, _ = build_agent(workspace, sandbox, [RUN, RUN, FIX, RUN])

    result = agent.run(ISSUE)

    assert result.status is StopReason.RESOLVED
    assert result.attempts_used == 3


# ---------------------------------------------------------------- choosing the patch


def test_the_best_attempt_is_returned_not_the_last_one(workspace: Workspace, sandbox):
    """A later attempt that makes things worse must not be what we hand back."""
    harmless = ScriptedResponse.calling("create_file", path="notes.txt", content="probing\n")
    breaking = ScriptedResponse.calling(
        "create_file", path="calc/core.py", content="def mean(values:\n    pass\n"
    )
    agent, _ = build_agent(workspace, sandbox, [harmless, RUN, breaking, RUN, IDLE, IDLE])

    result = agent.run(ISSUE)

    assert result.status is StopReason.MODEL_FINISHED
    assert result.attempts_used == 2
    assert result.attempts[1].failure_count > result.attempts[0].failure_count
    assert result.best_attempt is result.attempts[0]

    # Both the returned patch and the workspace on disk hold the better attempt.
    assert "notes.txt" in result.patch
    assert "def mean(values:" not in result.patch
    assert (workspace.root / "notes.txt").exists()
    assert "sum(values) // len(values)" in (workspace.root / "calc" / "core.py").read_text()


def test_a_green_attempt_always_wins_over_a_smaller_diff(workspace: Workspace, sandbox):
    agent, _ = build_agent(workspace, sandbox, [FIX, RUN])

    result = agent.run(ISSUE)

    assert result.best_attempt is result.attempts[0]
    assert result.best_attempt.green is True


def test_a_run_with_no_attempts_still_returns_the_current_diff(workspace: Workspace, sandbox):
    edit_only = ScriptedResponse.calling("create_file", path="notes.txt", content="hello\n")
    agent, _ = build_agent(workspace, sandbox, [edit_only, IDLE, IDLE])

    result = agent.run(ISSUE)

    assert result.status is StopReason.MODEL_FINISHED
    assert result.attempts_used == 0
    assert "notes.txt" in result.patch


# ------------------------------------------------------------------------- giving up


def test_an_idle_turn_is_prodded_once_then_ends_the_run(workspace: Workspace, sandbox):
    agent, client = build_agent(workspace, sandbox, [IDLE, IDLE])

    result = agent.run(ISSUE)

    assert result.status is StopReason.MODEL_FINISHED
    assert client.calls == 2
    assert "ended your turn without calling a tool" in str(client.requests[-1]["messages"])


def test_a_model_failure_ends_the_run_cleanly(workspace: Workspace, sandbox):
    agent, _ = build_agent(workspace, sandbox, [])

    result = agent.run(ISSUE)

    assert result.status is StopReason.MODEL_ERROR
    assert "ran out of responses" in result.message
    assert result.attempts_used == 0


def test_a_broken_sandbox_stops_the_run_instead_of_blaming_the_agent(workspace: Workspace):
    broken = LocalSandbox(workspace, python_executable="/nonexistent/python")
    with broken:
        agent, _ = build_agent(workspace, broken, cycling(lambda _turn: RUN))
        result = agent.run(ISSUE)

    assert result.status is StopReason.SANDBOX_FAILURE
    assert result.attempts_used == 2
    assert "sandbox failed" in result.message


# ---------------------------------------------------------------- tool result wiring


def test_a_failed_tool_call_comes_back_as_an_error_the_model_can_act_on(
    workspace: Workspace, sandbox
):
    bad = ScriptedResponse.calling("read_file", path="does/not/exist.py")
    agent, client = build_agent(workspace, sandbox, [bad, IDLE, IDLE])

    agent.run(ISSUE)

    results = client.requests[1]["messages"][-1]["content"]
    assert results[0]["type"] == "tool_result"
    assert results[0]["is_error"] is True
    assert "no such file" in results[0]["content"]


def test_parallel_tool_calls_return_in_a_single_user_message(workspace: Workspace, sandbox):
    both = ScriptedResponse(
        text="checking two things",
        tool_calls=(
            ScriptedResponse.calling("list_dir", path=".").tool_calls[0],
            ScriptedResponse.calling("read_file", path="README.md").tool_calls[0],
        ),
    )
    agent, client = build_agent(workspace, sandbox, [both, IDLE, IDLE])

    agent.run(ISSUE)

    results = client.requests[1]["messages"][-1]["content"]
    assert len(results) == 2
    assert {block["type"] for block in results} == {"tool_result"}


def test_the_assistant_turn_is_echoed_back_verbatim(workspace: Workspace, sandbox):
    agent, client = build_agent(workspace, sandbox, [FIX, RUN])

    agent.run(ISSUE)

    assistant = client.requests[1]["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0]["type"] == "text"
    assert assistant["content"][1]["type"] == "tool_use"


# ---------------------------------------------------------------------------- logging


def test_every_step_is_logged(workspace: Workspace, sandbox):
    recorder = Recorder()
    agent, _ = build_agent(workspace, sandbox, [RUN, FIX, RUN], logger=recorder)

    agent.run(ISSUE)

    names = recorder.names()
    assert names[0] == "run_started"
    assert names[-1] == "run_finished"
    assert names.count("attempt") == 2
    assert "tool_call" in names
    assert "model_turn" in names

    attempt_events = [payload for name, payload in recorder.events if name == "attempt"]
    assert attempt_events[0]["green"] is False
    assert attempt_events[1]["green"] is True
    assert attempt_events[0]["category"] == "assertion"


def test_usage_is_accumulated_across_the_run(workspace: Workspace, sandbox):
    agent, _ = build_agent(workspace, sandbox, [RUN, FIX, RUN])

    result = agent.run(ISSUE)

    assert result.model_calls == 3
    assert result.usage.output_tokens == 3 * 180
    assert result.usage.total_input_tokens > 0
    assert result.elapsed_seconds > 0
