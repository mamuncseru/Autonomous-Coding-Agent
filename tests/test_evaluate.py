"""The evaluation runner, the results report, and the CLI surface."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codeagent.bench.dataset import Instance
from codeagent.bench.evaluate import EvaluationResult, evaluate, load_completed
from codeagent.bench.grading import GradeReport
from codeagent.bench.harness import InstanceOutcome
from codeagent.bench.report import build_report, failure_analysis, results_table
from codeagent.cli import build_parser, main
from codeagent.model import Usage

from tests.test_bench import make_row


def outcome(
    instance_id: str,
    *,
    resolved: bool = False,
    status: str = "attempts_exhausted",
    cost: float | None = 0.5,
    grade: GradeReport | None = None,
    **kwargs,
) -> InstanceOutcome:
    return InstanceOutcome(
        instance_id=instance_id,
        repo=kwargs.pop("repo", "pallets/flask"),
        resolved=resolved,
        status=status,
        cost_usd=cost,
        usage=kwargs.pop("usage", Usage(input_tokens=1000, output_tokens=500, cache_read_input_tokens=9000)),
        attempts_used=kwargs.pop("attempts_used", 3),
        model_calls=kwargs.pop("model_calls", 9),
        elapsed_seconds=kwargs.pop("elapsed_seconds", 120.0),
        grade=grade if grade is not None else GradeReport(instance_id, resolved=resolved),
        **kwargs,
    )


def make_result(*outcomes: InstanceOutcome) -> EvaluationResult:
    return EvaluationResult(
        outcomes=list(outcomes),
        model="claude-opus-5",
        started_at="2026-07-25T10:00:00+00:00",
        finished_at="2026-07-25T10:40:00+00:00",
        elapsed_seconds=2400.0,
    )


# --------------------------------------------------------------------------- aggregates


def test_pass_rate_is_reported_over_everything_and_over_what_was_attempted():
    result = make_result(
        outcome("a", resolved=True),
        outcome("b"),
        # Never reached the agent — counts against the total, not against the agent.
        outcome("c", status="environment_error", cost=None, grade=GradeReport("c", error="boom")),
    )

    assert result.total == 3
    assert len(result.resolved) == 1
    assert result.pass_rate == pytest.approx(1 / 3)
    assert result.pass_rate_attempted == pytest.approx(1 / 2)


def test_cost_and_usage_are_summed_across_instances():
    result = make_result(outcome("a", cost=0.25), outcome("b", cost=0.75))

    assert result.total_cost == pytest.approx(1.0)
    assert result.total_usage.output_tokens == 1000
    assert result.total_usage.total_input_tokens == 20_000


def test_cost_is_unknown_rather_than_zero_when_nothing_was_priced():
    result = make_result(outcome("a", cost=None), outcome("b", cost=None))

    assert result.total_cost is None


def test_instances_are_bucketed_by_failure_mode():
    result = make_result(
        outcome("a", resolved=True),
        outcome("b", status="stagnated"),
        outcome("c", status="stagnated"),
    )

    assert result.by_failure_mode() == {"stagnated": ["b", "c"], "resolved": ["a"]}


# ------------------------------------------------------------------------------ runner


def scripted_instances(count: int = 3) -> list[Instance]:
    return [
        Instance.from_row(make_row(instance_id=f"inst-{index}", repo="pallets/flask"))
        for index in range(count)
    ]


def test_every_instance_is_run_and_written_as_it_finishes(tmp_path: Path, monkeypatch):
    instances = scripted_instances()
    seen: list[str] = []

    def fake_run(instance, **kwargs):
        seen.append(instance.instance_id)
        return outcome(instance.instance_id, resolved=instance.instance_id == "inst-1")

    monkeypatch.setattr("codeagent.bench.evaluate.run_instance", fake_run)

    result = evaluate(
        instances,
        model_factory=lambda: None,
        output_dir=tmp_path / "out",
        work_root=tmp_path / "work",
    )

    assert sorted(seen) == ["inst-0", "inst-1", "inst-2"]
    assert [item.instance_id for item in result.outcomes] == ["inst-0", "inst-1", "inst-2"]
    assert len(result.resolved) == 1

    rows = load_completed(tmp_path / "out" / "results.jsonl")
    assert set(rows) == {"inst-0", "inst-1", "inst-2"}
    assert json.loads((tmp_path / "out" / "results.json").read_text())["resolved"] == 1


def test_a_rerun_resumes_instead_of_repeating_work(tmp_path: Path, monkeypatch):
    instances = scripted_instances()
    calls: list[str] = []

    def fake_run(instance, **kwargs):
        calls.append(instance.instance_id)
        return outcome(instance.instance_id, resolved=True)

    monkeypatch.setattr("codeagent.bench.evaluate.run_instance", fake_run)
    evaluate(instances, model_factory=lambda: None, output_dir=tmp_path / "out", work_root=tmp_path)
    calls.clear()

    result = evaluate(
        instances, model_factory=lambda: None, output_dir=tmp_path / "out", work_root=tmp_path
    )

    assert calls == []  # nothing re-run
    assert result.total == 3
    assert len(result.resolved) == 3  # rebuilt from the persisted rows


def test_no_resume_starts_the_evaluation_over(tmp_path: Path, monkeypatch):
    instances = scripted_instances(1)
    calls: list[str] = []
    monkeypatch.setattr(
        "codeagent.bench.evaluate.run_instance",
        lambda instance, **kwargs: (calls.append(instance.instance_id), outcome(instance.instance_id))[1],
    )
    evaluate(instances, model_factory=lambda: None, output_dir=tmp_path / "out", work_root=tmp_path)

    evaluate(
        instances,
        model_factory=lambda: None,
        output_dir=tmp_path / "out",
        work_root=tmp_path,
        resume=False,
    )

    assert calls == ["inst-0", "inst-0"]
    assert len(load_completed(tmp_path / "out" / "results.jsonl")) == 1


def test_one_exploding_instance_does_not_end_the_evaluation(tmp_path: Path, monkeypatch):
    instances = scripted_instances()

    def fake_run(instance, **kwargs):
        if instance.instance_id == "inst-1":
            raise RuntimeError("disk exploded")
        return outcome(instance.instance_id, resolved=True)

    monkeypatch.setattr("codeagent.bench.evaluate.run_instance", fake_run)

    result = evaluate(
        instances, model_factory=lambda: None, output_dir=tmp_path / "out", work_root=tmp_path
    )

    assert result.total == 3
    statuses = {item.instance_id: item.status for item in result.outcomes}
    assert statuses["inst-1"] == "harness_error"
    assert "disk exploded" in dict(
        (item.instance_id, item.error) for item in result.outcomes
    )["inst-1"]


# ------------------------------------------------------------------------------ report


def test_the_table_has_one_row_per_instance():
    table = results_table([outcome("a", resolved=True), outcome("b")])

    lines = table.splitlines()
    assert lines[0].startswith("| Instance |")
    assert len(lines) == 4  # header, separator, two rows
    assert "`a`" in table and "`b`" in table
    assert "| yes |" in table and "| no |" in table


def test_every_unresolved_instance_gets_a_named_bucket_and_an_explanation():
    analysis = failure_analysis(
        [
            outcome("a", resolved=True),
            outcome("b", status="environment_error", grade=GradeReport("b", error="pip failed")),
            outcome(
                "c",
                status="resolved",
                grade=GradeReport("c", resolved=False, pass_to_pass_failed=("t.py::x",)),
            ),
        ]
    )

    assert "environment_error" in analysis
    assert "Measures the environment, not the agent" in analysis
    assert "broke_passing_tests" in analysis
    assert "1 PASS_TO_PASS regression(s)" in analysis


def test_the_report_leads_with_the_numbers_that_matter():
    report = build_report(
        make_result(
            outcome("a", resolved=True, cost=1.0),
            outcome("b", cost=1.0),
            outcome("c", status="environment_error", cost=None, grade=GradeReport("c", error="x")),
        ),
        notes=["a note worth keeping"],
    )

    assert "**Pass rate**: 33% (1/3 selected)" in report
    assert "**Pass rate over instances the agent could attempt**: 50% (1/2)" in report
    assert "**Total cost**: $2.00" in report
    assert "**Cost per resolved instance**: $2.00" in report
    assert "a note worth keeping" in report
    assert "## Failure analysis" in report


def test_a_perfect_run_still_renders():
    report = build_report(make_result(outcome("a", resolved=True)))

    assert "**Pass rate**: 100% (1/1 selected)" in report
    assert "| resolved | 1 |" in report


# --------------------------------------------------------------------------------- cli


@pytest.mark.parametrize(
    "argv",
    [
        ["solve", "--repo", ".", "--issue", "x"],
        ["evaluate", "--count", "3"],
        ["report", "--results", "results/latest"],
        ["instances"],
    ],
)
def test_the_parser_exposes_the_documented_commands(argv: list[str]):
    args = build_parser().parse_args(argv)

    assert args.command == argv[0]
    assert callable(args.func)


def test_defaults_match_the_spec():
    args = build_parser().parse_args(["instances"])

    assert args.max_attempts == 8
    assert args.model == "claude-opus-5"
    assert args.sandbox == "auto"


def test_solve_without_a_key_says_what_to_do(monkeypatch, capsys, tmp_path: Path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    with pytest.raises(SystemExit) as excinfo:
        main(["solve", "--repo", str(tmp_path), "--issue", "something is broken"])

    assert "ANTHROPIC_API_KEY is not set" in str(excinfo.value)
    assert "offline_demo" in str(excinfo.value)


def test_gold_evaluation_does_not_require_a_key(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(
        "codeagent.cli.load_selection", lambda args: scripted_instances(1)
    )
    monkeypatch.setattr(
        "codeagent.bench.evaluate.run_instance",
        lambda instance, **kwargs: outcome(instance.instance_id, resolved=True, status="gold"),
    )

    exit_code = main(
        [
            "evaluate",
            "--gold",
            "--output",
            str(tmp_path / "out"),
            "--work-dir",
            str(tmp_path / "work"),
        ]
    )

    assert exit_code == 0
    report = (tmp_path / "out" / "report.md").read_text()
    assert "environment validation" in report
    assert "measures the harness, not the agent" in report


def test_report_command_rebuilds_from_results_json(tmp_path: Path, capsys):
    output = tmp_path / "out"
    output.mkdir()
    (output / "results.json").write_text(
        json.dumps(
            {
                "model": "claude-opus-5",
                "rows": [outcome("a", resolved=True).as_row()],
                "elapsed_seconds": 10,
            }
        ),
        encoding="utf-8",
    )

    assert main(["report", "--results", str(output)]) == 0
    assert "**Resolved**: 1" in (output / "report.md").read_text()


def test_report_command_says_when_there_is_nothing_to_report(tmp_path: Path):
    with pytest.raises(SystemExit, match="run `evaluate` first"):
        main(["report", "--results", str(tmp_path)])
