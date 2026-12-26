"""Command line entry points.

    python -m codeagent solve --repo PATH --issue "..."      fix one issue in one repo
    python -m codeagent instances                            show the evaluation set
    python -m codeagent evaluate --count 10                  run the benchmark
    python -m codeagent evaluate --gold                      validate the environments
    python -m codeagent report --results results/run1        rebuild the report
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from codeagent.agent import CodingAgent
from codeagent.bench.dataset import load_from_file, load_instances, select_instances
from codeagent.bench.evaluate import EvaluationResult, evaluate
from codeagent.bench.harness import stop_reason_label
from codeagent.bench.report import build_report
from codeagent.config import AgentConfig, SandboxConfig, SandboxKind
from codeagent.errors import CodeAgentError
from codeagent.model import AnthropicClient
from codeagent.pricing import format_cost
from codeagent.runlog import RunLogger
from codeagent.sandbox import create_sandbox
from codeagent.workspace import Workspace

NO_KEY_MESSAGE = (
    "ANTHROPIC_API_KEY is not set, so the agent cannot call the model.\n"
    "Export a key to run for real, or see examples/offline_demo.py for a scripted run "
    "that exercises the whole loop without one."
)


def build_config(args: argparse.Namespace) -> AgentConfig:
    return AgentConfig(
        model=args.model,
        max_attempts=args.max_attempts,
        sandbox=SandboxConfig(
            kind=SandboxKind(args.sandbox),
            timeout_seconds=args.test_timeout,
            image=args.docker_image,
        ),
    )


def require_key() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit(NO_KEY_MESSAGE)


# ------------------------------------------------------------------------------ solve


def command_solve(args: argparse.Namespace) -> int:
    require_key()
    issue = Path(args.issue_file).read_text(encoding="utf-8") if args.issue_file else args.issue
    if not issue or not issue.strip():
        raise SystemExit("an issue description is required (--issue or --issue-file)")

    config = build_config(args)
    run_id = args.run_id or datetime.now(timezone.utc).strftime("run-%Y%m%d-%H%M%S")
    run_dir = Path(args.runs_dir) / run_id

    # The agent works on a copy; the repository it was pointed at is never modified.
    workspace = Workspace.create(args.repo, run_dir / "workspace")
    logger = RunLogger(run_dir, run_id=run_id, model=config.model)

    sandbox = create_sandbox(workspace, config.sandbox)
    with sandbox:
        model = AnthropicClient(model=config.model, effort=config.effort)
        result = CodingAgent(workspace, sandbox, model, config, logger=logger).run(issue)

    summary = logger.finish(result)
    print(f"\n{result.summary()}")
    print(f"cost: {format_cost(summary['cost_usd'])}")
    print(f"patch: {run_dir / 'patch.diff'} ({len(result.patch.splitlines())} lines)")
    print(f"transcript: {run_dir / 'transcript.md'}")
    return 0 if result.resolved else 1


# -------------------------------------------------------------------------- instances


def load_selection(args: argparse.Namespace):
    instances = (
        load_from_file(args.dataset)
        if args.dataset
        else load_instances(allow_download=not args.offline)
    )
    ids = [name.strip() for name in args.instances.split(",")] if args.instances else None
    return select_instances(instances, count=args.count, instance_ids=ids)


def command_instances(args: argparse.Namespace) -> int:
    selected = load_selection(args)
    print(f"{len(selected)} instance(s):\n")
    for index, instance in enumerate(selected, start=1):
        print(
            f"{index:2d}. {instance.instance_id:<34} {instance.repo:<24} "
            f"v{instance.version:<6} {instance.created_at[:10]}  "
            f"F2P={len(instance.fail_to_pass)} P2P={len(instance.pass_to_pass)}"
        )
    return 0


# --------------------------------------------------------------------------- evaluate


def command_evaluate(args: argparse.Namespace) -> int:
    if not args.gold:
        require_key()

    selected = load_selection(args)
    config = build_config(args)
    output_dir = Path(args.output)

    def report_progress(outcome) -> None:
        mark = "PASS" if outcome.resolved else "fail"
        print(
            f"  [{mark}] {outcome.instance_id:<34} {stop_reason_label(outcome):<20} "
            f"{outcome.elapsed_seconds:.0f}s "
            f"{format_cost(outcome.cost_usd) if outcome.cost_usd else ''}",
            flush=True,
        )

    print(f"Evaluating {len(selected)} instance(s) into {output_dir}\n", flush=True)
    result = evaluate(
        selected,
        model_factory=lambda: AnthropicClient(model=config.model, effort=config.effort),
        output_dir=output_dir,
        work_root=Path(args.work_dir),
        config=config,
        gold=args.gold,
        workers=args.workers,
        resume=not args.no_resume,
        model_name="gold-patch" if args.gold else config.model,
        on_result=report_progress,
    )

    write_report(result, output_dir, gold=args.gold)
    print(f"\nPass rate: {result.pass_rate:.0%} ({len(result.resolved)}/{result.total})")
    print(f"Total cost: {format_cost(result.total_cost)}")
    print(f"Report: {output_dir / 'report.md'}")
    return 0


def write_report(result: EvaluationResult, output_dir: Path, *, gold: bool = False) -> Path:
    notes = []
    if gold:
        notes.append(
            "This run applied each instance's **gold patch** (the maintainer's own fix) "
            "instead of running the agent. It measures the harness, not the agent: an "
            "instance the gold patch cannot resolve has an unsound environment here, and "
            "no agent result from it would mean anything."
        )
    report = build_report(
        result,
        title="SWE-bench-lite environment validation" if gold else "SWE-bench-lite evaluation",
        notes=notes,
    )
    path = output_dir / "report.md"
    path.write_text(report, encoding="utf-8")
    return path


# ----------------------------------------------------------------------------- report


def command_report(args: argparse.Namespace) -> int:
    output_dir = Path(args.results)
    summary_path = output_dir / "results.json"
    if not summary_path.exists():
        raise SystemExit(f"no results.json in {output_dir}; run `evaluate` first")

    from codeagent.bench.evaluate import _outcome_from_row

    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    result = EvaluationResult(
        outcomes=[_outcome_from_row(row) for row in payload.get("rows", [])],
        model=payload.get("model", ""),
        started_at=payload.get("started_at", ""),
        finished_at=payload.get("finished_at", ""),
        elapsed_seconds=float(payload.get("elapsed_seconds") or 0.0),
    )
    path = write_report(result, output_dir, gold=payload.get("model") == "gold-patch")
    print(f"wrote {path}")
    return 0


# ------------------------------------------------------------------------------ parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="codeagent", description=__doc__)
    parser.add_argument("--model", default=AgentConfig().model, help="Anthropic model id")
    parser.add_argument(
        "--max-attempts", type=int, default=AgentConfig().max_attempts,
        help="how many full test runs the agent gets",
    )
    parser.add_argument(
        "--sandbox", choices=[kind.value for kind in SandboxKind], default=SandboxKind.AUTO.value,
        help="where the tests run; 'auto' uses Docker when a daemon answers",
    )
    parser.add_argument("--docker-image", default=SandboxConfig().image)
    parser.add_argument("--test-timeout", type=float, default=SandboxConfig().timeout_seconds)
    parser.add_argument("--runs-dir", default="runs")

    sub = parser.add_subparsers(dest="command", required=True)

    solve = sub.add_parser("solve", help="fix one issue in one repository")
    solve.add_argument("--repo", required=True, help="path to the repository")
    solve.add_argument("--issue", help="issue text")
    solve.add_argument("--issue-file", help="file containing the issue text")
    solve.add_argument("--run-id", help="name for this run's directory")
    solve.set_defaults(func=command_solve)

    for name, help_text, func in (
        ("instances", "list the instances that would be evaluated", command_instances),
        ("evaluate", "run the benchmark", command_evaluate),
    ):
        item = sub.add_parser(name, help=help_text)
        item.add_argument("--count", type=int, default=10)
        item.add_argument("--instances", help="comma-separated instance ids")
        item.add_argument("--dataset", help="JSON file of instances instead of the cache")
        item.add_argument("--offline", action="store_true", help="never download the dataset")
        if name == "evaluate":
            item.add_argument("--output", default="results/latest")
            item.add_argument("--work-dir", default=".cache/instances")
            item.add_argument("--workers", type=int, default=1)
            item.add_argument("--no-resume", action="store_true")
            item.add_argument(
                "--gold", action="store_true",
                help="apply each maintainer patch instead of running the agent",
            )
        item.set_defaults(func=func)

    report = sub.add_parser("report", help="rebuild report.md from results.json")
    report.add_argument("--results", required=True)
    report.set_defaults(func=command_report)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except CodeAgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
