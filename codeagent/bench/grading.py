"""Official grading: apply the tests the agent never saw, then check both contracts.

`FAIL_TO_PASS` are the tests the issue is about — they usually do not exist in the repo
at the base commit, because they arrive with `test_patch`. That is the point: the agent
works from the issue text alone and cannot tune its fix to the assertions it will be
judged on. `PASS_TO_PASS` are the tests that already worked and must still work.

An instance is resolved only if every FAIL_TO_PASS test passes *and* every PASS_TO_PASS
test still passes. A fix that resolves the issue by breaking something else is not a fix.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from codeagent.bench.dataset import Instance
from codeagent.errors import BenchmarkError, WorkspaceError
from codeagent.testing import PytestRunner, TestReport
from codeagent.workspace import Workspace

#: Files touched by a diff, read off its headers.
_DIFF_TARGET = re.compile(r"^\+\+\+ b/(?P<path>.+)$", re.MULTILINE)
_DIFF_SOURCE = re.compile(r"^--- a/(?P<path>.+)$", re.MULTILINE)

GRADING_TIMEOUT_SECONDS = 1800.0


def patched_files(patch: str) -> tuple[str, ...]:
    """Every path a unified diff touches."""
    paths = [match.group("path") for match in _DIFF_TARGET.finditer(patch)]
    paths += [match.group("path") for match in _DIFF_SOURCE.finditer(patch)]
    return tuple(dict.fromkeys(path for path in paths if path != "dev/null"))


def apply_test_patch(workspace: Workspace, instance: Instance) -> None:
    """Restore the test files to their base state, then apply the official test patch.

    The restore matters: the agent may have edited a test file — it is told not to, but
    "told not to" is not an enforcement mechanism. Resetting those paths first means an
    edited test cannot survive into grading, and the patch applies to a clean tree.
    """
    if not instance.test_patch.strip():
        raise BenchmarkError(f"{instance.instance_id} has no test patch to grade against")

    for path in patched_files(instance.test_patch):
        # `--` guards against a path that looks like a revision; a missing path simply
        # means the patch creates it.
        workspace._git("checkout", "-q", workspace.base_commit, "--", path, check=False)

    try:
        workspace.apply_patch(instance.test_patch)
    except WorkspaceError as exc:
        raise BenchmarkError(f"official test patch did not apply: {exc}") from None


@dataclass
class GradeReport:
    """The verdict for one instance."""

    instance_id: str
    resolved: bool = False
    fail_to_pass_passed: tuple[str, ...] = ()
    fail_to_pass_failed: tuple[str, ...] = ()
    pass_to_pass_passed: tuple[str, ...] = ()
    pass_to_pass_failed: tuple[str, ...] = ()
    error: str = ""
    report: TestReport | None = field(default=None, repr=False)

    @property
    def fail_to_pass_rate(self) -> float:
        total = len(self.fail_to_pass_passed) + len(self.fail_to_pass_failed)
        return len(self.fail_to_pass_passed) / total if total else 0.0

    @property
    def regressions(self) -> tuple[str, ...]:
        """PASS_TO_PASS tests the change broke."""
        return self.pass_to_pass_failed

    def summary(self) -> str:
        if self.error:
            return f"not graded: {self.error}"
        return (
            f"{'RESOLVED' if self.resolved else 'unresolved'} — "
            f"F2P {len(self.fail_to_pass_passed)}/"
            f"{len(self.fail_to_pass_passed) + len(self.fail_to_pass_failed)}, "
            f"P2P {len(self.pass_to_pass_passed)}/"
            f"{len(self.pass_to_pass_passed) + len(self.pass_to_pass_failed)}"
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "instance_id": self.instance_id,
            "resolved": self.resolved,
            "fail_to_pass_passed": list(self.fail_to_pass_passed),
            "fail_to_pass_failed": list(self.fail_to_pass_failed),
            "pass_to_pass_failed": list(self.pass_to_pass_failed),
            "pass_to_pass_passed_count": len(self.pass_to_pass_passed),
            "error": self.error,
        }


def grade(
    instance: Instance,
    workspace: Workspace,
    runner: PytestRunner,
    *,
    timeout: float = GRADING_TIMEOUT_SECONDS,
) -> GradeReport:
    """Apply the official test patch and evaluate both test contracts."""
    try:
        apply_test_patch(workspace, instance)
    except BenchmarkError as exc:
        return GradeReport(instance_id=instance.instance_id, error=str(exc))

    node_ids = [*instance.fail_to_pass, *instance.pass_to_pass]
    if not node_ids:
        return GradeReport(instance_id=instance.instance_id, error="instance lists no tests")

    report = runner.run(node_ids, timeout=timeout)
    if not report.usable:
        return GradeReport(
            instance_id=instance.instance_id,
            error=report.headline(),
            report=report,
        )

    passed = set(report.passed)
    f2p_passed = tuple(node for node in instance.fail_to_pass if node in passed)
    f2p_failed = tuple(node for node in instance.fail_to_pass if node not in passed)
    p2p_passed = tuple(node for node in instance.pass_to_pass if node in passed)
    p2p_failed = tuple(node for node in instance.pass_to_pass if node not in passed)

    return GradeReport(
        instance_id=instance.instance_id,
        # A test that did not run counts as failed — silence is not a pass.
        resolved=not f2p_failed and not p2p_failed,
        fail_to_pass_passed=f2p_passed,
        fail_to_pass_failed=f2p_failed,
        pass_to_pass_passed=p2p_passed,
        pass_to_pass_failed=p2p_failed,
        report=report,
    )


def apply_gold_patch(workspace: Workspace, instance: Instance) -> None:
    """Apply the maintainer's real fix.

    Used to validate the harness itself: if the gold patch does not resolve an instance,
    the environment is wrong and any agent result for it is meaningless.
    """
    if not instance.patch.strip():
        raise BenchmarkError(f"{instance.instance_id} has no gold patch")
    workspace.apply_patch(instance.patch)
