"""Running the whole evaluation set.

Resumable by construction: each instance's row is appended to `results.jsonl` as soon
as it finishes, and a rerun skips what is already there. An evaluation that takes an
hour and loses everything to one crash is not an evaluation you will run twice.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from codeagent.bench.dataset import Instance
from codeagent.bench.harness import InstanceOutcome, run_instance, stop_reason_label
from codeagent.bench.prepare import DEFAULT_BASE_PYTHON
from codeagent.config import AgentConfig
from codeagent.model import ModelClient, Usage

RESULTS_FILE = "results.jsonl"
SUMMARY_FILE = "results.json"


@dataclass
class EvaluationResult:
    """Every instance's outcome, plus the aggregates that go in the report."""

    outcomes: list[InstanceOutcome] = field(default_factory=list)
    model: str = ""
    started_at: str = ""
    finished_at: str = ""
    elapsed_seconds: float = 0.0

    @property
    def total(self) -> int:
        return len(self.outcomes)

    @property
    def resolved(self) -> list[InstanceOutcome]:
        return [outcome for outcome in self.outcomes if outcome.resolved]

    @property
    def attempted(self) -> list[InstanceOutcome]:
        """Instances where the agent actually got a working environment.

        Pass rate is reported both ways: over everything, and over the instances the
        agent could genuinely attempt. Quoting only the second number flatters the
        agent; quoting only the first blames it for a dependency resolution.
        """
        return [outcome for outcome in self.outcomes if outcome.graded]

    @property
    def pass_rate(self) -> float:
        return len(self.resolved) / self.total if self.total else 0.0

    @property
    def pass_rate_attempted(self) -> float:
        attempted = self.attempted
        return len(self.resolved) / len(attempted) if attempted else 0.0

    @property
    def total_cost(self) -> float | None:
        costs = [outcome.cost_usd for outcome in self.outcomes if outcome.cost_usd is not None]
        return sum(costs) if costs else None

    @property
    def total_usage(self) -> Usage:
        total = Usage()
        for outcome in self.outcomes:
            total = total + outcome.usage
        return total

    @property
    def mean_attempts(self) -> float:
        attempted = self.attempted
        if not attempted:
            return 0.0
        return sum(outcome.attempts_used for outcome in attempted) / len(attempted)

    def by_failure_mode(self) -> dict[str, list[str]]:
        buckets: dict[str, list[str]] = {}
        for outcome in self.outcomes:
            buckets.setdefault(stop_reason_label(outcome), []).append(outcome.instance_id)
        return dict(sorted(buckets.items(), key=lambda item: (-len(item[1]), item[0])))

    def as_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "instances": self.total,
            "resolved": len(self.resolved),
            "pass_rate": round(self.pass_rate, 4),
            "graded": len(self.attempted),
            "pass_rate_over_graded": round(self.pass_rate_attempted, 4),
            "total_cost_usd": self.total_cost,
            "total_usage": self.total_usage.as_dict(),
            "mean_attempts": round(self.mean_attempts, 2),
            "failure_modes": self.by_failure_mode(),
            "rows": [outcome.as_row() for outcome in self.outcomes],
        }


def load_completed(results_path: Path) -> dict[str, dict[str, Any]]:
    """Rows already written, keyed by instance id."""
    if not results_path.exists():
        return {}
    completed: dict[str, dict[str, Any]] = {}
    for line in results_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        completed[row["instance_id"]] = row
    return completed


def evaluate(
    instances: Sequence[Instance],
    *,
    model_factory: Callable[[], ModelClient],
    output_dir: Path | str,
    work_root: Path | str,
    config: AgentConfig | None = None,
    base_python: str = DEFAULT_BASE_PYTHON,
    gold: bool = False,
    workers: int = 1,
    resume: bool = True,
    model_name: str = "",
    on_result: Callable[[InstanceOutcome], None] | None = None,
) -> EvaluationResult:
    """Run every instance and collect the outcomes."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    results_path = output_dir / RESULTS_FILE
    runs_root = output_dir / "runs"

    completed = load_completed(results_path) if resume else {}
    if not resume:
        results_path.write_text("", encoding="utf-8")

    pending = [instance for instance in instances if instance.instance_id not in completed]
    started = time.monotonic()
    result = EvaluationResult(
        model=model_name, started_at=datetime.now(timezone.utc).isoformat(timespec="seconds")
    )

    def solve(instance: Instance) -> InstanceOutcome:
        return run_instance(
            instance,
            model_factory=model_factory,
            work_root=work_root,
            runs_root=runs_root,
            config=config,
            base_python=base_python,
            gold=gold,
        )

    outcomes: dict[str, InstanceOutcome] = {}
    if pending:
        # Threads, not processes: every instance is dominated by subprocesses (pip,
        # git, pytest) and by waiting on the API, so the GIL is not the constraint.
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(solve, instance): instance for instance in pending}
            for future in as_completed(futures):
                instance = futures[future]
                try:
                    outcome = future.result()
                except Exception as exc:  # noqa: BLE001 - one bad instance must not end the run
                    outcome = InstanceOutcome(
                        instance_id=instance.instance_id,
                        repo=instance.repo,
                        status="harness_error",
                        error=f"{type(exc).__name__}: {exc}",
                    )
                outcomes[instance.instance_id] = outcome
                _append_row(results_path, outcome.as_row())
                if on_result is not None:
                    on_result(outcome)

    # Reassemble in the caller's order so the table is stable across reruns.
    for instance in instances:
        if instance.instance_id in outcomes:
            result.outcomes.append(outcomes[instance.instance_id])
        elif instance.instance_id in completed:
            result.outcomes.append(_outcome_from_row(completed[instance.instance_id]))

    result.elapsed_seconds = time.monotonic() - started
    result.finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (output_dir / SUMMARY_FILE).write_text(
        json.dumps(result.as_dict(), indent=2, default=str) + "\n", encoding="utf-8"
    )
    return result


def _append_row(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, default=str) + "\n")


def _outcome_from_row(row: dict[str, Any]) -> InstanceOutcome:
    """Rebuild enough of an outcome from a persisted row to report on it."""
    usage = row.get("usage") or {}
    outcome = InstanceOutcome(
        instance_id=row["instance_id"],
        repo=row.get("repo", ""),
        resolved=bool(row.get("resolved")),
        status=row.get("status", ""),
        error=row.get("error", ""),
        attempts_used=int(row.get("attempts_used") or 0),
        model_calls=int(row.get("model_calls") or 0),
        usage=Usage(
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cache_creation_input_tokens=int(usage.get("cache_creation_input_tokens") or 0),
            cache_read_input_tokens=int(usage.get("cache_read_input_tokens") or 0),
        ),
        cost_usd=row.get("cost_usd"),
        elapsed_seconds=float(row.get("elapsed_seconds") or 0.0),
        setup_seconds=float(row.get("setup_seconds") or 0.0),
    )
    grade_row = row.get("grade")
    if grade_row is not None:
        from codeagent.bench.grading import GradeReport

        outcome.grade = GradeReport(
            instance_id=grade_row.get("instance_id", outcome.instance_id),
            resolved=bool(grade_row.get("resolved")),
            fail_to_pass_passed=tuple(grade_row.get("fail_to_pass_passed") or ()),
            fail_to_pass_failed=tuple(grade_row.get("fail_to_pass_failed") or ()),
            pass_to_pass_failed=tuple(grade_row.get("pass_to_pass_failed") or ()),
            error=grade_row.get("error", ""),
        )
    return outcome


def instances_from_rows(rows: Iterable[dict[str, Any]]) -> list[Instance]:
    return [Instance.from_row(row) for row in rows]
