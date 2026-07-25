"""The 8-attempt loop: explore, edit, test, read the failures, try again.

The model drives. `run_tests` is a tool like any other, which makes an "attempt" a
concrete thing — one full run of the suite — rather than a turn counter. Everything
else the loop does is bookkeeping around that: stop when the suite is green, stop when
the attempts are gone, notice when the agent is going in circles, and hand back the
best diff it produced rather than whatever happened to be on disk at the end.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Sequence

from codeagent.config import AgentConfig
from codeagent.errors import ModelError
from codeagent.model import ModelClient, ModelResponse, ToolCall, Usage
from codeagent.prompts import (
    NO_ACTION_NOTICE,
    STAGNATION_NOTICE,
    TOOL_BUDGET_NOTICE,
    build_initial_message,
    build_system_prompt,
)
from codeagent.runlog import NullLogger
from codeagent.sandbox.base import Sandbox
from codeagent.testing import PytestRunner, TestReport
from codeagent.tools.base import ToolRegistry
from codeagent.workspace import Workspace

RUN_TESTS_TOOL = {
    "name": "run_tests",
    "description": (
        "Run the test suite in the sandbox and return the failures. Called with no "
        "arguments it runs everything and counts as one attempt. Called with node_ids "
        "it runs only those tests, which is faster while narrowing something down and "
        "does not consume an attempt — but only a full run can confirm a fix."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "node_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional pytest node ids, e.g. "
                    '["tests/test_core.py::test_mean"]. Omit to run the whole suite.'
                ),
            }
        },
        "required": [],
    },
}

#: How many consecutive sandbox failures before we stop blaming the agent. If the
#: sandbox is broken, more attempts produce more noise, not more information.
MAX_CONSECUTIVE_SANDBOX_ERRORS = 2

#: Identical diff *and* identical failures this many times running means the loop is
#: not going anywhere; one notice is sent first, then the run ends.
STAGNATION_LIMIT = 3


class StopReason(str, Enum):
    RESOLVED = "resolved"
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    STAGNATED = "stagnated"
    TOOL_BUDGET_EXHAUSTED = "tool_budget_exhausted"
    MODEL_FINISHED = "model_finished"
    SANDBOX_FAILURE = "sandbox_failure"
    MODEL_ERROR = "model_error"


@dataclass
class Attempt:
    """One full run of the suite, and the state of the repo when it happened."""

    index: int
    diff: str
    report: TestReport
    tool_calls: int = 0

    @property
    def green(self) -> bool:
        return self.report.green

    @property
    def failure_count(self) -> int:
        return len(self.report.failed) + len(self.report.collection_errors)

    def fingerprint(self) -> tuple[str, frozenset[str]]:
        """What makes two attempts "the same attempt" for stagnation purposes."""
        return (self.diff, frozenset(self.report.failed) | frozenset(self.report.collection_errors))


@dataclass
class AgentResult:
    """Everything one run produced."""

    status: StopReason
    patch: str = ""
    attempts: list[Attempt] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model_calls: int = 0
    elapsed_seconds: float = 0.0
    message: str = ""

    @property
    def resolved(self) -> bool:
        return self.status is StopReason.RESOLVED

    @property
    def attempts_used(self) -> int:
        return len(self.attempts)

    @property
    def best_attempt(self) -> Attempt | None:
        return _best(self.attempts)

    def summary(self) -> str:
        verdict = "resolved" if self.resolved else f"unresolved ({self.status.value})"
        return (
            f"{verdict} after {self.attempts_used} attempt(s), "
            f"{self.model_calls} model call(s), {self.elapsed_seconds:.0f}s"
        )


def _best(attempts: Sequence[Attempt]) -> Attempt | None:
    """The attempt whose diff we would actually ship.

    Green wins; then a usable run over an unusable one; then fewer failures; then
    earlier, because a later attempt that ties an earlier one has added change without
    adding value.
    """
    if not attempts:
        return None
    return min(
        attempts,
        key=lambda attempt: (
            not attempt.green,
            not attempt.report.usable,
            attempt.failure_count,
            attempt.index,
        ),
    )


class CodingAgent:
    """Runs one issue to completion, or to the attempt limit."""

    def __init__(
        self,
        workspace: Workspace,
        sandbox: Sandbox,
        model: ModelClient,
        config: AgentConfig | None = None,
        *,
        logger: Any = None,
    ) -> None:
        self.workspace = workspace
        self.sandbox = sandbox
        self.model = model
        self.config = config or AgentConfig()
        self.logger = logger if logger is not None else NullLogger()
        self.registry = ToolRegistry.default(workspace, self.config.tools)
        self.runner = PytestRunner(sandbox)

    # ------------------------------------------------------------------------- run

    def run(self, issue: str, *, test_node_ids: Sequence[str] | None = None) -> AgentResult:
        started = time.monotonic()
        state = _LoopState(config=self.config)
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": self._opening_message(issue)}
        ]
        tools = [*self.registry.schemas(), RUN_TESTS_TOOL]
        system = build_system_prompt(self.config.max_attempts)

        self._log("run_started", issue=issue, model=getattr(self.model, "model", "unknown"))

        while state.stop is None:
            try:
                response = self.model.complete(system=system, messages=messages, tools=tools)
            except ModelError as exc:
                state.finish(StopReason.MODEL_ERROR, str(exc))
                break

            state.record_call(response)
            self._log(
                "model_turn",
                text=response.text,
                stop_reason=response.stop_reason,
                tool_calls=[call.name for call in response.tool_calls],
                usage=response.usage.as_dict(),
            )
            messages.append({"role": "assistant", "content": response.content})

            if not response.wants_tools:
                follow_up = state.on_idle_turn()
                if follow_up is None:
                    break
                messages.append({"role": "user", "content": follow_up})
                continue

            results, notices = self._handle_tool_calls(response.tool_calls, state, test_node_ids)
            messages.append({"role": "user", "content": results})
            for notice in notices:
                messages.append({"role": "user", "content": notice})

        result = AgentResult(
            status=state.stop or StopReason.ATTEMPTS_EXHAUSTED,
            attempts=state.attempts,
            usage=state.usage,
            model_calls=state.model_calls,
            elapsed_seconds=time.monotonic() - started,
            message=state.message,
        )
        result.patch = self._settle(result)
        self._log("run_finished", status=result.status.value, summary=result.summary())
        return result

    # --------------------------------------------------------------------- helpers

    def _opening_message(self, issue: str) -> str:
        listing = self.registry.invoke("list_dir", {"path": ".", "depth": 1})
        return build_initial_message(
            issue=issue,
            repo_name=self.workspace.root.name,
            repo_path=self.sandbox.workdir,
            tree=listing.text,
        )

    def _handle_tool_calls(
        self,
        calls: Sequence[ToolCall],
        state: _LoopState,
        test_node_ids: Sequence[str] | None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Execute a batch of tool calls, returning tool_result blocks and any notices.

        All results go back in a single user message — splitting them teaches the model
        to stop issuing parallel calls.
        """
        results: list[dict[str, Any]] = []
        notices: list[str] = []

        for call in calls:
            if call.name == RUN_TESTS_TOOL["name"]:
                text, is_error, notice = self._run_tests(call, state, test_node_ids)
                if notice:
                    notices.append(notice)
            else:
                outcome = self.registry.invoke(call.name, call.arguments)
                text, is_error = outcome.text, outcome.is_error
                state.tool_calls_this_attempt += 1
                self._log(
                    "tool_call",
                    tool=call.name,
                    arguments=call.arguments,
                    is_error=is_error,
                    result=text,
                )

            results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": text,
                    **({"is_error": True} if is_error else {}),
                }
            )

            if state.stop is not None:
                break

        budget_notice = state.check_tool_budget()
        if budget_notice:
            notices.append(budget_notice)
        return results, notices

    def _run_tests(
        self,
        call: ToolCall,
        state: _LoopState,
        test_node_ids: Sequence[str] | None,
    ) -> tuple[str, bool, str | None]:
        """Handle a `run_tests` call. Only a full run consumes an attempt."""
        requested = call.arguments.get("node_ids") or None
        if requested is not None and not isinstance(requested, list):
            return "Error: node_ids must be an array of strings.", True, None

        if requested:
            report = self.runner.run(requested)
            self._log("partial_test_run", node_ids=list(requested), headline=report.headline())
            return (
                f"Partial run of {len(requested)} test(s) — this did not use an attempt.\n"
                f"{report.render_for_model()}",
                False,
                None,
            )

        if state.attempts_remaining <= 0:
            return (
                "You have used all of your attempts. No further test runs are available.",
                True,
                None,
            )

        report = self.runner.run(test_node_ids)
        attempt = Attempt(
            index=len(state.attempts) + 1,
            diff=self.workspace.diff(),
            report=report,
            tool_calls=state.tool_calls_this_attempt,
        )
        notice = state.record_attempt(attempt)
        self._log(
            "attempt",
            index=attempt.index,
            headline=report.headline(),
            category=report.category.value,
            failed=list(report.failed),
            green=attempt.green,
            diff_lines=len(attempt.diff.splitlines()),
        )

        header = (
            f"Attempt {attempt.index} of {self.config.max_attempts} "
            f"({state.attempts_remaining} remaining after this one).\n"
        )
        return header + report.render_for_model(), False, notice

    def _settle(self, result: AgentResult) -> str:
        """Leave the workspace holding the best diff, and return it.

        A run that ends after a worse final attempt should still hand back the version
        that came closest — the last thing the agent typed is not necessarily the best
        thing it produced.
        """
        best = result.best_attempt
        if best is None:
            return self.workspace.diff()

        current = self.workspace.diff()
        if current == best.diff:
            return current

        self.workspace.revert()
        if best.diff.strip():
            self.workspace.apply_patch(best.diff)
        self._log("restored_best_attempt", index=best.index)
        return self.workspace.diff()

    def _log(self, event: str, **payload: Any) -> None:
        self.logger.log(event, **payload)


@dataclass
class _LoopState:
    """Bookkeeping for one run: attempts, budgets, and why we stopped."""

    config: AgentConfig
    attempts: list[Attempt] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model_calls: int = 0
    tool_calls_this_attempt: int = 0
    stop: StopReason | None = None
    message: str = ""
    _repeat_count: int = 0
    _last_fingerprint: tuple[str, frozenset[str]] | None = None
    _consecutive_sandbox_errors: int = 0
    _budget_warned: bool = False
    _idle_turns: int = 0

    @property
    def attempts_remaining(self) -> int:
        return self.config.max_attempts - len(self.attempts)

    def record_call(self, response: ModelResponse) -> None:
        self.model_calls += 1
        self.usage = self.usage + response.usage

    def finish(self, reason: StopReason, message: str = "") -> None:
        self.stop = reason
        self.message = message

    def record_attempt(self, attempt: Attempt) -> str | None:
        """File an attempt and decide whether the run should continue."""
        self.attempts.append(attempt)
        self.tool_calls_this_attempt = 0
        self._budget_warned = False
        self._idle_turns = 0

        if attempt.green:
            self.finish(StopReason.RESOLVED, "the test suite passed")
            return None

        if not attempt.report.usable:
            self._consecutive_sandbox_errors += 1
            if self._consecutive_sandbox_errors >= MAX_CONSECUTIVE_SANDBOX_ERRORS:
                self.finish(
                    StopReason.SANDBOX_FAILURE,
                    f"the sandbox failed {self._consecutive_sandbox_errors} times in a row: "
                    f"{attempt.report.infrastructure_error or attempt.report.headline()}",
                )
                return None
        else:
            self._consecutive_sandbox_errors = 0

        fingerprint = attempt.fingerprint()
        if fingerprint == self._last_fingerprint:
            self._repeat_count += 1
        else:
            self._repeat_count = 1
            self._last_fingerprint = fingerprint

        if self._repeat_count >= STAGNATION_LIMIT:
            self.finish(
                StopReason.STAGNATED,
                f"the same diff produced the same failures {self._repeat_count} times",
            )
            return None

        if self.attempts_remaining <= 0:
            self.finish(StopReason.ATTEMPTS_EXHAUSTED, "no attempts left")
            return None

        return STAGNATION_NOTICE if self._repeat_count > 1 else None

    def check_tool_budget(self) -> str | None:
        """Nudge once when exploration runs long, then stop the run if it keeps going."""
        cap = self.config.max_tool_calls_per_attempt
        if self.tool_calls_this_attempt >= cap * 2:
            self.finish(
                StopReason.TOOL_BUDGET_EXHAUSTED,
                f"{self.tool_calls_this_attempt} tool calls without a full test run",
            )
            return None
        if self.tool_calls_this_attempt >= cap and not self._budget_warned:
            self._budget_warned = True
            return TOOL_BUDGET_NOTICE.format(calls=self.tool_calls_this_attempt)
        return None

    def on_idle_turn(self) -> str | None:
        """The model ended its turn without calling anything.

        Prodded once — a turn spent thinking is legitimate — but a second idle turn
        means it has stopped working, and the run ends there.
        """
        self._idle_turns += 1
        if self._idle_turns > 1 or self.attempts_remaining <= 0:
            self.finish(
                StopReason.MODEL_FINISHED,
                "the model ended its turn without running the tests",
            )
            return None
        return NO_ACTION_NOTICE
