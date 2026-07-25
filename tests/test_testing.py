"""Running pytest in the sandbox and parsing what it says.

The parser is exercised against real pytest output wherever possible — a fixture
string is only as good as my memory of pytest's format, and the whole loop depends on
this being right.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from codeagent.config import SandboxConfig, SandboxKind
from codeagent.sandbox import LocalSandbox
from codeagent.testing import (
    FailureCategory,
    PytestRunner,
    TestOutcome,
    build_pytest_command,
    parse_pytest_output,
)
from codeagent.workspace import Workspace


@pytest.fixture
def runner(workspace: Workspace):
    sandbox = LocalSandbox(workspace, SandboxConfig(kind=SandboxKind.LOCAL, timeout_seconds=120))
    with sandbox:
        yield PytestRunner(sandbox)


def fix_the_bug(workspace: Workspace) -> None:
    core = workspace.root / "calc" / "core.py"
    core.write_text(
        core.read_text().replace("sum(values) // len(values)", "sum(values) / len(values)"),
        encoding="utf-8",
    )


# ------------------------------------------------------------------- command building


def test_command_carries_the_flags_the_parser_depends_on():
    command = build_pytest_command()

    assert command[:3] == ["python", "-m", "pytest"]
    assert "-rA" in command  # node ids for every outcome
    assert "--tb=long" in command
    assert ["-p", "no:cacheprovider"] == command[command.index("-p") : command.index("-p") + 2]
    assert "--color=no" in command


def test_command_appends_node_ids_and_extra_args():
    command = build_pytest_command(["tests/test_core.py::test_mean"], extra_args=["-x"])

    assert command[-1] == "tests/test_core.py::test_mean"
    assert "-x" in command


# ------------------------------------------------------------------------- real runs


def test_runner_reports_the_real_failure_with_its_location(runner: PytestRunner):
    report = runner.run()

    assert report.green is False
    assert report.usable is True
    assert report.category is FailureCategory.ASSERTION
    assert "tests/test_core.py::test_mean_of_integers" in report.failed
    assert "tests/test_core.py::test_median_of_odd_length" in report.passed

    failure = report.failures[0]
    assert failure.node_id == "tests/test_core.py::test_mean_of_integers"
    assert failure.exception_type == "AssertionError"
    # The frame that raised is in the test, which is where pytest points.
    assert failure.file.endswith("test_core.py")
    assert failure.line is not None
    assert "assert" in failure.traceback


def test_runner_goes_green_once_the_bug_is_fixed(runner: PytestRunner, workspace: Workspace):
    fix_the_bug(workspace)

    report = runner.run()

    assert report.green is True
    assert report.category is FailureCategory.NONE
    assert report.failed == ()
    assert len(report.passed) == 3
    assert "All tests passed." in report.render_for_model()


def test_runner_can_select_individual_tests(runner: PytestRunner):
    report = runner.run(["tests/test_core.py::test_median_of_odd_length"])

    assert report.green is True
    assert report.passed == ("tests/test_core.py::test_median_of_odd_length",)


def test_runner_detects_a_collection_error(runner: PytestRunner, workspace: Workspace):
    (workspace.root / "tests" / "test_broken.py").write_text(
        "import definitely_not_installed\n\n\ndef test_x():\n    assert True\n",
        encoding="utf-8",
    )

    report = runner.run()

    assert report.category is FailureCategory.COLLECTION_ERROR
    assert any("test_broken" in path for path in report.collection_errors)
    assert "Collection failed" in report.render_for_model()


def test_runner_detects_a_syntax_error_the_agent_introduced(
    runner: PytestRunner, workspace: Workspace
):
    core = workspace.root / "calc" / "core.py"
    core.write_text(core.read_text() + "\ndef broken(:\n    pass\n", encoding="utf-8")

    report = runner.run()

    assert report.green is False
    assert report.category in (FailureCategory.COLLECTION_ERROR, FailureCategory.SYNTAX_ERROR)
    assert "SyntaxError" in report.raw_output


def test_runner_reports_a_timeout_rather_than_a_failure(runner: PytestRunner, workspace: Workspace):
    (workspace.root / "tests" / "test_slow.py").write_text(
        "import time\n\n\ndef test_slow():\n    time.sleep(30)\n", encoding="utf-8"
    )

    report = runner.run(["tests/test_slow.py"], timeout=2)

    assert report.timed_out is True
    assert report.usable is False
    assert report.green is False
    assert report.category is FailureCategory.TIMEOUT
    assert "timed out" in report.render_for_model()


def test_runner_reports_when_no_tests_were_collected(runner: PytestRunner, workspace: Workspace):
    empty = workspace.root / "empty_suite"
    empty.mkdir()

    report = runner.run(["empty_suite"])

    assert report.green is False
    assert report.category is FailureCategory.NO_TESTS_RAN


def test_runner_surfaces_a_broken_sandbox_as_unusable(workspace: Workspace):
    sandbox = LocalSandbox(workspace, python_executable="/nonexistent/python")
    with sandbox:
        report = PytestRunner(sandbox).run()

    assert report.usable is False
    assert report.category is FailureCategory.SANDBOX_ERROR
    assert "could not complete" in report.render_for_model()


def test_is_available_answers_honestly(workspace: Workspace):
    with LocalSandbox(workspace) as good:
        assert PytestRunner(good).is_available() is True
    with LocalSandbox(workspace, python_executable="/nonexistent/python") as bad:
        assert PytestRunner(bad).is_available() is False


def test_runs_leave_no_cache_directory_in_the_diff(runner: PytestRunner, workspace: Workspace):
    runner.run()

    assert not (workspace.root / ".pytest_cache").exists()
    assert ".pytest_cache" not in workspace.diff()


# --------------------------------------------------------------------- parser details

SKIP_AND_XFAIL_OUTPUT = """\
=========================== short test summary info ============================
PASSED tests/test_a.py::test_one
SKIPPED [1] tests/test_b.py:12: needs network
XFAIL tests/test_c.py::test_known_bug
XPASS tests/test_c.py::test_surprise
======================== 1 passed, 1 skipped in 0.05s =========================
"""


def test_parser_understands_skips_and_expected_failures():
    report = parse_pytest_output(SKIP_AND_XFAIL_OUTPUT, exit_code=0)

    outcomes = {case.node_id: case.outcome for case in report.cases}
    assert outcomes["tests/test_a.py::test_one"] is TestOutcome.PASSED
    assert outcomes["tests/test_b.py:12"] is TestOutcome.SKIPPED
    assert outcomes["tests/test_c.py::test_known_bug"] is TestOutcome.XFAIL
    assert outcomes["tests/test_c.py::test_surprise"] is TestOutcome.XPASS
    assert report.green is True


IMPORT_ERROR_OUTPUT = """\
=================================== FAILURES ===================================
_________________________________ test_thing __________________________________
tests/test_thing.py:3: in test_thing
    from app.missing import helper
E   ModuleNotFoundError: No module named 'app.missing'
tests/test_thing.py:3: ModuleNotFoundError
=========================== short test summary info ============================
FAILED tests/test_thing.py::test_thing - ModuleNotFoundError: No module named 'app.missing'
"""


def test_parser_categorises_an_import_error():
    report = parse_pytest_output(IMPORT_ERROR_OUTPUT, exit_code=1)

    assert report.category is FailureCategory.IMPORT_ERROR
    failure = report.failures[0]
    assert failure.exception_type == "ModuleNotFoundError"
    assert failure.file == "tests/test_thing.py"
    assert failure.line == 3
    assert "app.missing" in failure.message


def test_parser_matches_a_class_based_test_to_its_traceback():
    output = textwrap.dedent(
        """\
        =================================== FAILURES ===================================
        ______________________ TestWidget.test_render_uses_theme _______________________
        widgets/render.py:41: in render
            raise ValueError("no theme")
        E   ValueError: no theme
        widgets/render.py:41: ValueError
        =========================== short test summary info ============================
        FAILED tests/test_widget.py::TestWidget::test_render_uses_theme - ValueError: no theme
        """
    )

    report = parse_pytest_output(output, exit_code=1)

    failure = report.failures[0]
    assert failure.node_id == "tests/test_widget.py::TestWidget::test_render_uses_theme"
    assert failure.category is FailureCategory.EXCEPTION
    assert failure.location == "widgets/render.py:41"
    assert "no theme" in failure.traceback


def test_structural_failures_outrank_assertions_in_the_category():
    output = textwrap.dedent(
        """\
        =================================== FAILURES ===================================
        __________________________________ test_a _____________________________________
        E   AssertionError: assert 1 == 2
        tests/test_a.py:4: AssertionError
        __________________________________ test_b _____________________________________
        E   ImportError: cannot import name 'thing'
        tests/test_b.py:2: ImportError
        =========================== short test summary info ============================
        FAILED tests/test_a.py::test_a - AssertionError: assert 1 == 2
        FAILED tests/test_b.py::test_b - ImportError: cannot import name 'thing'
        """
    )

    report = parse_pytest_output(output, exit_code=1)

    # Two failures, but the import error is the one worth acting on first.
    assert len(report.failures) == 2
    assert report.category is FailureCategory.IMPORT_ERROR


def test_parser_hands_over_raw_output_when_it_cannot_parse():
    report = parse_pytest_output("something went sideways\n" * 3, exit_code=1)

    rendered = report.render_for_model()
    assert "Could not parse the failure" in rendered
    assert "sideways" in rendered


def test_long_tracebacks_are_clipped_from_the_middle():
    body = "\n".join(f"    frame {n}" for n in range(2000))
    output = (
        "=================================== FAILURES ===================================\n"
        "__________________________________ test_a _____________________________________\n"
        f"{body}\n"
        "E   RuntimeError: boom\n"
        "app/mod.py:9: RuntimeError\n"
        "=========================== short test summary info ============================\n"
        "FAILED tests/test_a.py::test_a - RuntimeError: boom\n"
    )

    failure = parse_pytest_output(output, exit_code=1).failures[0]

    assert "characters of traceback omitted" in failure.traceback
    assert len(failure.traceback) < 4_000
    assert "frame 0" in failure.traceback
    assert "RuntimeError" in failure.traceback


def test_render_limits_how_many_failures_it_details():
    lines = ["=========================== short test summary info ============================"]
    lines += [f"FAILED tests/test_a.py::test_{n} - AssertionError: nope" for n in range(12)]
    report = parse_pytest_output("\n".join(lines), exit_code=1)

    rendered = report.render_for_model(max_failures=3)

    assert "12 failing test(s)" in rendered
    assert "9 more failures not shown" in rendered


def test_counts_and_headline_describe_the_run():
    report = parse_pytest_output(SKIP_AND_XFAIL_OUTPUT, exit_code=0, duration_seconds=1.5)

    assert report.counts()["passed"] == 1
    assert report.counts()["skipped"] == 1
    assert "in 1.5s" in report.headline()
