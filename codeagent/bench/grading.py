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


@dataclass(frozen=True)
class Baseline:
    """Which of an instance's tests pass *before* anyone touches the code.

    The official SWE-bench numbers come from per-instance Docker images where every
    PASS_TO_PASS test genuinely passes. Reproduced on an arbitrary host, a handful of
    them fail for reasons that have nothing to do with any fix — a dependency behaves
    differently than it did in 2023. Requiring all of them anyway marks a correct fix
    as unresolved: in this environment the maintainers' own patches scored 126/129,
    103/114, 52/54.

    So the P2P contract is measured, not assumed: whatever passed at the base commit
    must still pass. That grades the agent on "did you break something that worked",
    which is the actual question, and it never lets a *newly* broken test slide.
    """

    passing: frozenset[str] = frozenset()
    #: P2P tests that were already failing here. Reported, never held against the agent.
    already_failing: tuple[str, ...] = ()
    #: F2P tests that already pass at the base commit — the instance is mis-specified or
    #: the environment is wrong, and its result should not be trusted either way.
    unexpectedly_passing: tuple[str, ...] = ()
    error: str = ""

    @property
    def usable(self) -> bool:
        return not self.error and not self.unexpectedly_passing


@dataclass
class GradeReport:
    """The verdict for one instance."""

    instance_id: str
    resolved: bool = False
    fail_to_pass_passed: tuple[str, ...] = ()
    fail_to_pass_failed: tuple[str, ...] = ()
    pass_to_pass_passed: tuple[str, ...] = ()
    pass_to_pass_failed: tuple[str, ...] = ()
    #: P2P tests excluded because they were already failing before the agent ran.
    pass_to_pass_excluded: tuple[str, ...] = ()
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


def test_file_targets(instance: Instance) -> list[str]:
    return sorted(
        {node.split("::", 1)[0] for node in (*instance.fail_to_pass, *instance.pass_to_pass)}
    )


def measure_baseline(
    instance: Instance,
    workspace: Workspace,
    runner: PytestRunner,
    *,
    timeout: float = GRADING_TIMEOUT_SECONDS,
) -> Baseline:
    """Run the graded tests at the base commit, then put the repository back.

    This has to happen before the agent starts, and it has to leave no trace: the test
    patch is applied, measured, and reverted, so the agent still cannot see the tests it
    will be judged on.
    """
    try:
        apply_test_patch(workspace, instance)
    except BenchmarkError as exc:
        workspace.revert()
        return Baseline(error=str(exc))

    try:
        report = runner.run(test_file_targets(instance), timeout=timeout)
        if not report.usable:
            return Baseline(error=f"baseline run did not complete: {report.headline()}")

        passing = frozenset(report.passed)
        return Baseline(
            passing=passing,
            already_failing=tuple(node for node in instance.pass_to_pass if node not in passing),
            unexpectedly_passing=tuple(
                node for node in instance.fail_to_pass if node in passing
            ),
        )
    finally:
        # Whatever happened, the agent must find a clean checkout with no test patch.
        workspace.revert()


def grade(
    instance: Instance,
    workspace: Workspace,
    runner: PytestRunner,
    *,
    timeout: float = GRADING_TIMEOUT_SECONDS,
    baseline: Baseline | None = None,
) -> GradeReport:
    """Apply the official test patch and evaluate both test contracts."""
    try:
        apply_test_patch(workspace, instance)
    except BenchmarkError as exc:
        return GradeReport(instance_id=instance.instance_id, error=str(exc))

    node_ids = [*instance.fail_to_pass, *instance.pass_to_pass]
    if not node_ids:
        return GradeReport(instance_id=instance.instance_id, error="instance lists no tests")

    # Run the *files*, not the node ids. Passing pytest a node id that no longer exists
    # — a renamed test, a parametrisation that changed shape — is a usage error, and
    # pytest then runs *nothing at all*: one stale identifier out of fifty-six turns a
    # perfectly good fix into a reported 0/56. Running the files and then checking each
    # identifier against the outcomes costs a few extra tests and cannot fail that way.
    files = sorted({node_id.split("::", 1)[0] for node_id in node_ids})
    report = runner.run(files, timeout=timeout)
    if not report.usable:
        return GradeReport(
            instance_id=instance.instance_id,
            error=report.headline(),
            report=report,
        )

    passed = set(report.passed)
    # Without a baseline, every PASS_TO_PASS test is required — the strict reading, and
    # the right one when the environment is known to match the benchmark's images.
    required = (
        set(instance.pass_to_pass)
        if baseline is None
        else {node for node in instance.pass_to_pass if node in baseline.passing}
    )
    excluded = tuple(node for node in instance.pass_to_pass if node not in required)

    f2p_passed = tuple(node for node in instance.fail_to_pass if node in passed)
    f2p_failed = tuple(node for node in instance.fail_to_pass if node not in passed)
    p2p_passed = tuple(node for node in required if node in passed)
    p2p_failed = tuple(node for node in instance.pass_to_pass if node in required and node not in passed)

    return GradeReport(
        instance_id=instance.instance_id,
        # A test that did not run counts as failed — silence is not a pass.
        resolved=not f2p_failed and not p2p_failed,
        fail_to_pass_passed=f2p_passed,
        fail_to_pass_failed=f2p_failed,
        pass_to_pass_passed=p2p_passed,
        pass_to_pass_failed=p2p_failed,
        pass_to_pass_excluded=excluded,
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
