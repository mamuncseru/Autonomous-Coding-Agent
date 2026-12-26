"""The results table, and an honest account of what went wrong.

Two rules shape this file. Pass rate is reported over *every* selected instance and
over the ones the agent could actually attempt, because quoting only the second number
flatters the agent and quoting only the first blames it for a dependency resolution.
And every unresolved instance lands in a named bucket — "not resolved" is a result, not
an explanation.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from codeagent.bench.evaluate import EvaluationResult
from codeagent.bench.harness import InstanceOutcome, stop_reason_label
from codeagent.pricing import format_cost

#: What each failure bucket means, so the table is readable without the source.
FAILURE_NOTES: dict[str, str] = {
    "resolved": "All FAIL_TO_PASS tests pass and no PASS_TO_PASS test regressed.",
    "environment_error": (
        "The instance never reached the agent — its dependencies could not be installed "
        "on this host. Measures the environment, not the agent."
    ),
    "unsupported": (
        "The instance's tests are not driven by pytest (django's unittest labels, "
        "sympy's bare function names), so this harness declines to run them."
    ),
    "grading_error": "The official test patch could not be applied or the graded run did not complete.",
    "wrong_fix": (
        "The agent's own test run went green, but the official FAIL_TO_PASS tests still "
        "fail — it fixed something, just not the thing the issue was about."
    ),
    "broke_passing_tests": (
        "The issue was addressed but previously passing tests regressed. A fix that "
        "trades one failure for another is not a fix."
    ),
    "attempts_exhausted": "The agent used all of its attempts without the suite going green.",
    "stagnated": "The agent repeated the same diff and got the same failures; the run was stopped.",
    "tool_budget_exhausted": "The agent explored past its budget without running the tests.",
    "model_finished": "The agent stopped working before resolving the issue.",
    "sandbox_failure": "The sandbox failed repeatedly, so no conclusion about the fix is possible.",
    "model_error": "The model call failed and the run could not continue.",
    "harness_error": "The harness itself raised on this instance.",
}


def _tokens(outcome: InstanceOutcome) -> str:
    usage = outcome.usage
    if not usage.total_input_tokens and not usage.output_tokens:
        return "—"
    return f"{usage.total_input_tokens:,}/{usage.output_tokens:,}"


def results_table(outcomes: Sequence[InstanceOutcome]) -> str:
    """One row per instance."""
    header = (
        "| Instance | Repo | Resolved | Attempts | Model calls | Tokens (in/out) | "
        "Cost | Wall | Outcome |\n"
        "| --- | --- | :-: | --: | --: | --: | --: | --: | --- |"
    )
    rows = []
    for outcome in outcomes:
        rows.append(
            "| `{instance}` | {repo} | {mark} | {attempts} | {calls} | {tokens} | "
            "{cost} | {wall} | {bucket} |".format(
                instance=outcome.instance_id,
                repo=outcome.repo,
                mark="yes" if outcome.resolved else "no",
                attempts=outcome.attempts_used or "—",
                calls=outcome.model_calls or "—",
                tokens=_tokens(outcome),
                cost=format_cost(outcome.cost_usd) if outcome.cost_usd else "—",
                wall=f"{outcome.elapsed_seconds:.0f}s",
                bucket=stop_reason_label(outcome),
            )
        )
    return "\n".join([header, *rows])


def failure_analysis(outcomes: Sequence[InstanceOutcome]) -> str:
    """Group every instance into a named bucket, with what the bucket means."""
    buckets: dict[str, list[InstanceOutcome]] = {}
    for outcome in outcomes:
        buckets.setdefault(stop_reason_label(outcome), []).append(outcome)

    ordered = sorted(buckets.items(), key=lambda item: (item[0] == "resolved", -len(item[1])))
    lines = ["| Outcome | Count | Instances | What it means |", "| --- | --: | --- | --- |"]
    for name, group in ordered:
        instances = ", ".join(f"`{outcome.instance_id}`" for outcome in group)
        note = FAILURE_NOTES.get(name, "—")
        lines.append(f"| {name} | {len(group)} | {instances} | {note} |")

    detail = [line for line in _failure_details(outcomes) if line]
    if detail:
        lines += ["", "### What actually happened, per unresolved instance", ""] + detail
    return "\n".join(lines)


def _failure_details(outcomes: Iterable[InstanceOutcome]) -> list[str]:
    lines: list[str] = []
    for outcome in outcomes:
        if outcome.resolved:
            continue
        parts: list[str] = []
        if outcome.error:
            parts.append(outcome.error.strip().splitlines()[0][:300])
        grade = outcome.grade
        if grade is not None and not grade.error:
            if grade.fail_to_pass_failed:
                parts.append(
                    f"{len(grade.fail_to_pass_failed)} FAIL_TO_PASS test(s) still failing "
                    f"(e.g. `{grade.fail_to_pass_failed[0]}`)"
                )
            if grade.regressions:
                parts.append(
                    f"{len(grade.regressions)} PASS_TO_PASS regression(s) "
                    f"(e.g. `{grade.regressions[0]}`)"
                )
        if not parts:
            parts.append(f"stopped as `{outcome.status}`")
        lines.append(f"- **`{outcome.instance_id}`** — {'; '.join(parts)}")
    return lines


def build_report(
    result: EvaluationResult,
    *,
    title: str = "SWE-bench-lite evaluation",
    notes: Sequence[str] = (),
) -> str:
    """The full markdown report: headline numbers, table, failure analysis."""
    total = result.total
    resolved = len(result.resolved)
    graded = len(result.attempted)
    cost = result.total_cost
    usage = result.total_usage

    lines = [
        f"# {title}",
        "",
        f"- **Model**: `{result.model or 'unknown'}`",
        f"- **Instances**: {total}",
        f"- **Resolved**: {resolved}",
        f"- **Pass rate**: {result.pass_rate:.0%} ({resolved}/{total} selected)",
    ]
    if graded and graded != total:
        lines.append(
            f"- **Pass rate over instances the agent could attempt**: "
            f"{result.pass_rate_attempted:.0%} ({resolved}/{graded})"
        )
    lines += [
        f"- **Total cost**: {format_cost(cost)}",
        f"- **Mean cost per instance**: {format_cost(cost / total) if cost and total else 'unknown'}",
        f"- **Cost per resolved instance**: "
        f"{format_cost(cost / resolved) if cost and resolved else 'unknown'}",
        f"- **Tokens**: {usage.total_input_tokens:,} in / {usage.output_tokens:,} out",
        f"- **Mean attempts (graded instances)**: {result.mean_attempts:.1f}",
        f"- **Wall time**: {result.elapsed_seconds / 60:.0f} min",
        f"- **Run**: {result.started_at} → {result.finished_at}",
        "",
    ]

    if notes:
        lines += ["## Notes", ""] + [f"- {note}" for note in notes] + [""]

    lines += ["## Results", "", results_table(result.outcomes), ""]
    lines += ["## Failure analysis", "", failure_analysis(result.outcomes), ""]
    return "\n".join(lines)
