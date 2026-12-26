"""Running one SWE-bench instance end to end.

prepare → hand the issue to the agent → apply the official tests → grade. Every failure
mode is a reported outcome rather than an exception, because an evaluation that stops on
the first unresolvable dependency is not an evaluation.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from codeagent.agent import AgentResult, CodingAgent, StopReason
from codeagent.bench.dataset import Instance
from codeagent.bench.grading import GradeReport, apply_gold_patch, grade
from codeagent.bench.prepare import DEFAULT_BASE_PYTHON, prepare_instance
from codeagent.bench.specs import is_supported
from codeagent.config import AgentConfig, SandboxConfig
from codeagent.errors import BenchmarkError, CodeAgentError
from codeagent.model import ModelClient, Usage
from codeagent.pricing import estimate_cost
from codeagent.runlog import RunLogger
from codeagent.sandbox import create_sandbox
from codeagent.testing import PytestRunner
from codeagent.workspace import Workspace

#: Why an instance produced no verdict. Kept apart from the agent's own StopReason so
#: the failure analysis never blames the agent for a broken environment.
ENVIRONMENT_ERROR = "environment_error"
UNSUPPORTED = "unsupported"


@dataclass
class InstanceOutcome:
    """One row of the results table."""

    instance_id: str
    repo: str
    resolved: bool = False
    status: str = ""
    error: str = ""
    attempts_used: int = 0
    model_calls: int = 0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float | None = None
    elapsed_seconds: float = 0.0
    setup_seconds: float = 0.0
    patch: str = field(default="", repr=False)
    grade: GradeReport | None = field(default=None, repr=False)
    agent_result: AgentResult | None = field(default=None, repr=False)

    @property
    def graded(self) -> bool:
        return self.grade is not None and not self.grade.error

    def as_row(self) -> dict[str, Any]:
        row: dict[str, Any] = {
            "instance_id": self.instance_id,
            "repo": self.repo,
            "resolved": self.resolved,
            "status": self.status,
            "error": self.error,
            "attempts_used": self.attempts_used,
            "model_calls": self.model_calls,
            "usage": self.usage.as_dict(),
            "cost_usd": self.cost_usd,
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "setup_seconds": round(self.setup_seconds, 1),
            "patch_lines": len(self.patch.splitlines()),
        }
        if self.grade is not None:
            row["grade"] = self.grade.as_dict()
        return row


def run_instance(
    instance: Instance,
    *,
    model_factory: Callable[[], ModelClient],
    work_root: Path | str,
    runs_root: Path | str,
    config: AgentConfig | None = None,
    sandbox_config: SandboxConfig | None = None,
    base_python: str = DEFAULT_BASE_PYTHON,
    gold: bool = False,
) -> InstanceOutcome:
    """Prepare, solve, and grade one instance.

    `gold=True` applies the maintainer's own patch instead of running the agent. That is
    the harness's self-check: if the real fix does not resolve an instance, the
    environment is wrong and any agent result for it means nothing.
    """
    started = time.monotonic()
    config = config or AgentConfig()
    outcome = InstanceOutcome(instance_id=instance.instance_id, repo=instance.repo)

    if not is_supported(instance):
        outcome.status = UNSUPPORTED
        outcome.error = (
            "test identifiers are not pytest node ids "
            "(django and sympy use their own runners)"
        )
        outcome.elapsed_seconds = time.monotonic() - started
        return outcome

    work_dir = Path(work_root) / instance.instance_id
    prepared = prepare_instance(instance, work_dir, base_python=base_python)
    outcome.setup_seconds = prepared.seconds

    if not prepared.ok:
        outcome.status = ENVIRONMENT_ERROR
        outcome.error = prepared.error
        outcome.elapsed_seconds = time.monotonic() - started
        _write_setup_log(Path(runs_root) / instance.instance_id, prepared.log)
        return outcome

    logger = RunLogger(
        Path(runs_root) / instance.instance_id,
        run_id=instance.instance_id,
        instance_id=instance.instance_id,
    )
    _write_setup_log(logger.run_dir, prepared.log)

    try:
        workspace = Workspace(prepared.repo_dir)
        sandbox = create_sandbox(
            workspace,
            sandbox_config or config.sandbox,
            python_executable=prepared.python_executable,
        )
        with sandbox:
            runner = PytestRunner(sandbox)
            if not runner.is_available():
                raise BenchmarkError("pytest is not importable in the prepared environment")

            # Measured first, and reverted before the agent starts, so the agent still
            # cannot see the tests it will be judged on.
            baseline = measure_baseline(instance, workspace, runner)
            outcome.baseline = baseline
            logger.log(
                "baseline",
                already_failing=list(baseline.already_failing),
                unexpectedly_passing=list(baseline.unexpectedly_passing),
                error=baseline.error,
            )

            if gold:
                apply_gold_patch(workspace, instance)
                outcome.status = "gold"
                outcome.patch = workspace.diff()
            else:
                model = model_factory()
                logger.model = getattr(model, "model", "unknown")
                agent = CodingAgent(workspace, sandbox, model, config, logger=logger)
                result = agent.run(
                    instance.problem_statement,
                    test_node_ids=_runnable_test_files(instance, prepared.repo_dir),
                )
                outcome.agent_result = result
                outcome.status = result.status.value
                outcome.attempts_used = result.attempts_used
                outcome.model_calls = result.model_calls
                outcome.usage = result.usage
                outcome.cost_usd = estimate_cost(result.usage, logger.model)
                outcome.patch = result.patch

            report = grade(instance, workspace, runner)
            outcome.grade = report
            outcome.resolved = report.resolved
            logger.log("graded", **report.as_dict())

    except CodeAgentError as exc:
        outcome.status = outcome.status or ENVIRONMENT_ERROR
        outcome.error = str(exc)
    finally:
        outcome.elapsed_seconds = time.monotonic() - started
        if outcome.agent_result is not None:
            logger.finish(
                outcome.agent_result,
                patch=outcome.patch,
                resolved=outcome.resolved,
                grade=None if outcome.grade is None else outcome.grade.as_dict(),
            )

    return outcome


def _runnable_test_files(instance: Instance, repo_dir: Path) -> list[str]:
    """Test files the agent can actually run before the official patch lands.

    A FAIL_TO_PASS test usually lives in a file that `test_patch` creates, so pointing
    pytest at it during the loop would just be a usage error every attempt.
    """
    return [name for name in instance.test_files() if (repo_dir / name).is_file()]


def _write_setup_log(run_dir: Path, log: list[str]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "setup.log").write_text("\n\n".join(log), encoding="utf-8")


def stop_reason_label(outcome: InstanceOutcome) -> str:
    """A single bucket for the failure analysis in the results report."""
    if outcome.resolved:
        return "resolved"
    if outcome.status in (ENVIRONMENT_ERROR, UNSUPPORTED):
        return outcome.status
    if outcome.grade is not None and outcome.grade.error:
        return "grading_error"
    if outcome.grade is not None and outcome.grade.regressions:
        return "broke_passing_tests"
    if outcome.status == StopReason.RESOLVED.value:
        # The agent's own suite went green but the official tests disagree — it fixed
        # something, just not the thing the issue was about.
        return "wrong_fix"
    return outcome.status or "unknown"
