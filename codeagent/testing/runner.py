"""Build a pytest invocation, run it in the sandbox, parse what comes back."""

from __future__ import annotations

from typing import Sequence

from codeagent.sandbox.base import Sandbox
from codeagent.testing.parsing import TestReport, parse_pytest_output

#: Flags on every invocation, and why each one is there:
#:   -rA                    short summary for every outcome — the source of node ids
#:   --tb=long              full tracebacks; the in-repo frame is what the agent needs
#:   -p no:cacheprovider    no .pytest_cache, which would otherwise show up in the diff
#:   --color=no             ANSI codes would end up in the model's context
#:   -q                     drop the progress noise, keep the summary
BASE_PYTEST_ARGS = ("-rA", "--tb=long", "-p", "no:cacheprovider", "--color=no", "-q")


def build_pytest_command(
    node_ids: Sequence[str] | None = None,
    *,
    extra_args: Sequence[str] = (),
) -> list[str]:
    """The exact command line for a test run.

    `python -m pytest` rather than bare `pytest`, so the run uses the interpreter the
    sandbox was configured with instead of whatever happens to be first on PATH.
    """
    return ["python", "-m", "pytest", *BASE_PYTEST_ARGS, *extra_args, *(node_ids or [])]


class PytestRunner:
    """Runs pytest in a sandbox and returns a parsed report."""

    def __init__(self, sandbox: Sandbox) -> None:
        self.sandbox = sandbox

    def run(
        self,
        node_ids: Sequence[str] | None = None,
        *,
        timeout: float | None = None,
        extra_args: Sequence[str] = (),
    ) -> TestReport:
        command = build_pytest_command(node_ids, extra_args=extra_args)
        result = self.sandbox.exec(command, timeout=timeout)
        return parse_pytest_output(
            result.output,
            exit_code=result.exit_code,
            duration_seconds=result.duration_seconds,
            timed_out=result.timed_out,
            infrastructure_error=result.infrastructure_error or "",
        )

    def is_available(self) -> bool:
        """Whether pytest can run at all in this sandbox.

        Checked before blaming the agent for a red suite: if pytest is not installed,
        every attempt would "fail" for reasons the agent cannot fix.
        """
        result = self.sandbox.exec(["python", "-c", "import pytest"], timeout=120)
        return result.ok
