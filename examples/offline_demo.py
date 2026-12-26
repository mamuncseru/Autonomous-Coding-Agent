"""The whole loop, with no API key and no Docker.

Builds a small repository with a real bug, hands the issue to the agent with a scripted
model standing in for the real one, and lets it run: explore, make a plausible fix, run
the tests, read the failure, fix it properly, run the tests again.

The first fix is deliberately the *obvious* one, and it is wrong — which is the point.
An agent that gets it right first time never exercises the part of the loop that
matters.

    python examples/offline_demo.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from codeagent.agent import CodingAgent
from codeagent.config import AgentConfig, SandboxConfig, SandboxKind
from codeagent.model import ScriptedClient, ScriptedResponse
from codeagent.pricing import format_cost
from codeagent.runlog import RunLogger
from codeagent.sandbox import LocalSandbox
from codeagent.workspace import Workspace

ISSUE = textwrap.dedent(
    """\
    split_bill() loses money.

    Splitting £10.00 three ways gives us three shares of £3.33, which adds up to
    £9.99 — a penny short. The shares must always add up to exactly the total; when
    the amount does not divide evenly, the remaining pennies should go to the first
    few people rather than disappearing.

        >>> split_bill(1000, 3)
        [334, 333, 333]
        >>> sum(split_bill(1000, 3))
        1000
    """
)

REPO_FILES: dict[str, str] = {
    "conftest.py": "",
    "README.md": "# billing\n\nSplitting bills, in whole pennies.\n",
    "billing/__init__.py": "from billing.core import split_bill\n\n__all__ = ['split_bill']\n",
    "billing/core.py": textwrap.dedent(
        '''\
        """Bill splitting, in whole pennies."""


        def split_bill(total_cents, people):
            """Split `total_cents` between `people`, returning each person's share.

            The shares must add up to exactly `total_cents`.
            """
            if people <= 0:
                raise ValueError("split_bill() needs at least one person")
            share = total_cents // people
            return [share] * people
        '''
    ),
    "tests/test_core.py": textwrap.dedent(
        '''\
        import pytest

        from billing.core import split_bill


        def test_even_split():
            assert split_bill(900, 3) == [300, 300, 300]


        def test_uneven_split_keeps_every_penny():
            assert sum(split_bill(1000, 3)) == 1000


        def test_uneven_split_favours_the_earlier_shares():
            assert split_bill(1000, 3) == [334, 333, 333]


        def test_rejects_nobody():
            with pytest.raises(ValueError):
                split_bill(1000, 0)
        '''
    ),
}

# The obvious fix: round instead of truncating. It makes the numbers look right and
# still loses a penny — 1000/3 rounds to 333 three times, which sums to 999.
PLAUSIBLE_BUT_WRONG = """\
    share = round(total_cents / people)
    return [share] * people"""

# The real fix: hand out the remainder rather than discarding it.
CORRECT = """\
    share, remainder = divmod(total_cents, people)
    return [share + 1] * remainder + [share] * (people - remainder)"""

ORIGINAL = """\
    share = total_cents // people
    return [share] * people"""

SCRIPT = [
    ScriptedResponse.calling(
        "grep",
        text="Finding where the split happens.",
        pattern="def split_bill",
    ),
    ScriptedResponse.calling(
        "read_file",
        text="Reading the implementation.",
        path="billing/core.py",
    ),
    ScriptedResponse.calling(
        "edit_file",
        text="Integer division truncates, so the remainder is dropped. Rounding should keep it.",
        path="billing/core.py",
        old_string=ORIGINAL,
        new_string=PLAUSIBLE_BUT_WRONG,
    ),
    ScriptedResponse.calling("run_tests", text="Checking whether that holds up."),
    ScriptedResponse.calling(
        "edit_file",
        text=(
            "Rounding does not help: 1000/3 rounds to 333 three times and still sums to 999. "
            "The remainder has to be distributed, not rounded away."
        ),
        path="billing/core.py",
        old_string=PLAUSIBLE_BUT_WRONG,
        new_string=CORRECT,
    ),
    ScriptedResponse.calling("run_tests", text="Re-running the suite."),
    ScriptedResponse(
        text=(
            "split_bill() truncated the per-person share and threw the remainder away. "
            "It now uses divmod and gives the leftover pennies to the earliest shares, "
            "so the parts always sum to the total."
        )
    ),
]


def build_repo(root: Path) -> Path:
    for relpath, content in REPO_FILES.items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="codeagent-demo-"))
    try:
        source = build_repo(scratch / "billing-repo")
        workspace = Workspace.create(source, scratch / "workspace")
        run_dir = scratch / "run"
        logger = RunLogger(run_dir, run_id="offline-demo", model="scripted")

        config = AgentConfig(
            max_attempts=8,
            sandbox=SandboxConfig(kind=SandboxKind.LOCAL, timeout_seconds=120),
        )

        print("=" * 78)
        print("Autonomous coding agent — offline demo (no API key, no Docker)")
        print("=" * 78)
        print(f"\nRepository : {source}")
        print(f"Issue      : split_bill() loses a penny when the total does not divide evenly")

        sandbox = LocalSandbox(workspace, config.sandbox)
        with sandbox:
            print(f"Sandbox    : local subprocess, network isolated: {sandbox.network_isolated}\n")
            agent = CodingAgent(workspace, sandbox, ScriptedClient(SCRIPT), config, logger=logger)
            result = agent.run(ISSUE)

        summary = logger.finish(result)

        print("-" * 78)
        for attempt in result.attempts:
            mark = "PASS" if attempt.green else "FAIL"
            print(f"Attempt {attempt.index}: {mark:4}  {attempt.report.headline()}")
            for failure in attempt.report.failures[:2]:
                print(f"           {failure.node_id}")
                print(f"           {failure.exception_type}: {failure.message[:60]}")
        print("-" * 78)

        print(f"\nOutcome    : {result.summary()}")
        print(f"Cost       : {format_cost(summary['cost_usd'])} (scripted model, so unpriced)")
        print("\nFinal patch:\n")
        print(textwrap.indent(result.patch or "(empty)", "    "))

        print(f"\nArtifacts written to {run_dir}:")
        for name in sorted(path.name for path in run_dir.iterdir()):
            print(f"  {name}")

        # The demo asserts its own outcome — a demo that quietly stops working is worse
        # than no demo.
        assert result.resolved, "the scripted run should end green"
        assert result.attempts_used == 2, "the first fix should fail and the second succeed"
        print("\nDemo finished: the first fix failed, the agent read the failure, the second passed.")
        return 0
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
