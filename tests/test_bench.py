"""The SWE-bench harness: instances, selection, specs, and grading.

Grading is exercised against a locally built instance rather than a downloaded one, so
these tests never touch the network. The instance's `test_patch` is generated with git
itself — a hand-written diff that silently fails to apply would make every grading
assertion vacuous.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from codeagent.bench.dataset import (
    PYTEST_NATIVE_REPOS,
    Instance,
    load_from_file,
    load_instances,
    select_instances,
)
from codeagent.bench.grading import (
    apply_gold_patch,
    apply_test_patch,
    grade,
    patched_files,
)
from codeagent.bench.harness import UNSUPPORTED, InstanceOutcome, run_instance, stop_reason_label
from codeagent.bench.specs import DEFAULT_SPEC, SPECS, is_supported, spec_for
from codeagent.errors import BenchmarkError
from codeagent.sandbox import LocalSandbox
from codeagent.testing import PytestRunner
from codeagent.workspace import Workspace

EXTRA_TEST = '''

def test_mean_is_exact():
    assert mean([1, 2]) == 1.5
'''

GOLD_PATCH_MARKER = "sum(values) / len(values)"


def make_row(**overrides) -> dict:
    row = {
        "repo": "pallets/flask",
        "instance_id": "pallets__flask-4992",
        "base_commit": "4c288bc",
        "patch": "diff --git a/src/flask/config.py b/src/flask/config.py\n",
        "test_patch": "diff --git a/tests/test_config.py b/tests/test_config.py\n",
        "problem_statement": "Add a TOML config loader.",
        "hints_text": "maintainer said to use tomllib",
        "created_at": "2023-02-22T00:00:00Z",
        "version": "2.3",
        "FAIL_TO_PASS": '["tests/test_config.py::test_config_from_file_toml"]',
        "PASS_TO_PASS": '["tests/test_config.py::test_config_from_json", "tests/test_config.py::test_from_object"]',
        "environment_setup_commit": "deadbeef",
    }
    row.update(overrides)
    return row


@pytest.fixture
def calc_instance(workspace: Workspace) -> Instance:
    """A real instance built from the sample repo, with a git-generated test patch."""
    test_file = workspace.root / "tests" / "test_core.py"
    original = test_file.read_text()
    test_file.write_text(original + EXTRA_TEST, encoding="utf-8")
    test_patch = workspace.diff()
    workspace.revert()

    core = workspace.root / "calc" / "core.py"
    core.write_text(
        core.read_text().replace("sum(values) // len(values)", GOLD_PATCH_MARKER),
        encoding="utf-8",
    )
    gold_patch = workspace.diff()
    workspace.revert()

    return Instance(
        instance_id="calc__calc-1",
        repo="local/calc",
        base_commit=workspace.base_commit,
        problem_statement="mean() truncates instead of returning an exact average.",
        patch=gold_patch,
        test_patch=test_patch,
        fail_to_pass=(
            "tests/test_core.py::test_mean_is_exact",
            "tests/test_core.py::test_mean_of_integers",
        ),
        pass_to_pass=(
            "tests/test_core.py::test_median_of_odd_length",
            "tests/test_core.py::test_mean_rejects_empty",
        ),
    )


@pytest.fixture
def runner(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        yield PytestRunner(sandbox)


# --------------------------------------------------------------------------- instances


def test_instance_parses_the_datasets_json_encoded_columns():
    instance = Instance.from_row(make_row())

    assert instance.fail_to_pass == ("tests/test_config.py::test_config_from_file_toml",)
    assert len(instance.pass_to_pass) == 2
    assert instance.clone_url == "https://github.com/pallets/flask.git"
    assert instance.repo_slug == "pallets__flask"


def test_maintainer_hints_are_deliberately_not_carried():
    """Feeding hints_text to the agent would be grading an easier task."""
    instance = Instance.from_row(make_row())

    assert "maintainer said" not in json.dumps(instance.as_row())
    assert not hasattr(instance, "hints_text")


def test_test_files_are_deduplicated_in_order():
    instance = Instance.from_row(
        make_row(
            FAIL_TO_PASS='["tests/b.py::test_x"]',
            PASS_TO_PASS='["tests/b.py::test_y", "tests/a.py::test_z"]',
        )
    )

    assert instance.test_files() == ("tests/b.py", "tests/a.py")


def test_a_row_round_trips_through_a_file(tmp_path: Path):
    path = tmp_path / "instances.json"
    path.write_text(json.dumps([make_row()]), encoding="utf-8")

    loaded = load_from_file(path)

    assert loaded[0].instance_id == "pallets__flask-4992"
    assert loaded[0].fail_to_pass


def test_instances_load_from_cache_without_network(tmp_path: Path):
    cache = tmp_path / "swebench_lite.json"
    cache.write_text(json.dumps([make_row()]), encoding="utf-8")

    loaded = load_instances(cache_dir=tmp_path, allow_download=False)

    assert [instance.instance_id for instance in loaded] == ["pallets__flask-4992"]


def test_a_missing_cache_says_what_to_do_rather_than_hanging(tmp_path: Path):
    with pytest.raises(BenchmarkError, match="no cached dataset"):
        load_instances(cache_dir=tmp_path, allow_download=False)


# --------------------------------------------------------------------------- selection


def test_selection_keeps_only_repos_whose_tests_this_harness_can_run():
    instances = [
        Instance.from_row(make_row(instance_id="a", repo="pallets/flask")),
        Instance.from_row(make_row(instance_id="b", repo="django/django")),
        Instance.from_row(make_row(instance_id="c", repo="sympy/sympy")),
    ]

    selected = select_instances(instances, count=10)

    assert [instance.instance_id for instance in selected] == ["a"]
    assert "django/django" not in PYTEST_NATIVE_REPOS


def test_selection_is_deterministic_and_newest_first():
    instances = [
        Instance.from_row(make_row(instance_id="old", created_at="2019-01-01")),
        Instance.from_row(make_row(instance_id="new", created_at="2023-01-01")),
        Instance.from_row(make_row(instance_id="mid", created_at="2021-01-01")),
    ]

    first = [item.instance_id for item in select_instances(instances, count=2)]
    second = [item.instance_id for item in select_instances(instances, count=2)]

    assert first == ["new", "mid"] == second


def test_explicit_instance_ids_win_over_the_default_filters():
    instances = [
        Instance.from_row(make_row(instance_id="a", repo="pallets/flask")),
        Instance.from_row(make_row(instance_id="b", repo="django/django")),
    ]

    selected = select_instances(instances, instance_ids=["b"])

    assert [item.instance_id for item in selected] == ["b"]


def test_an_unknown_instance_id_is_an_error_not_a_silent_skip():
    with pytest.raises(BenchmarkError, match="unknown instance id"):
        select_instances([Instance.from_row(make_row())], instance_ids=["nope"])


# ------------------------------------------------------------------------------ specs


def test_spec_lookup_prefers_the_exact_version_then_the_repo_then_the_default():
    exact = spec_for(Instance.from_row(make_row(repo="pallets/flask", version="2.3")))
    repo_wide = spec_for(Instance.from_row(make_row(repo="psf/requests", version="9.9")))
    fallback = spec_for(Instance.from_row(make_row(repo="nobody/nothing", version="1")))

    assert exact is SPECS[("pallets/flask", "2.3")]
    assert repo_wide is SPECS[("psf/requests", "")]
    assert fallback is DEFAULT_SPEC


def test_the_flask_spec_pins_the_werkzeug_that_actually_imports():
    """Flask 2.3-dev imports url_quote, which Werkzeug 2.3 removed."""
    spec = spec_for(Instance.from_row(make_row(repo="pallets/flask", version="2.3")))

    assert any(pin.startswith("werkzeug==2.2") for pin in spec.pins)
    assert "pytest" in spec.packages()


def test_requirement_files_are_only_installed_when_present(workspace: Workspace, tmp_path: Path):
    spec = DEFAULT_SPEC
    assert spec.existing_requirement_files(workspace.root) == []

    (workspace.root / "requirements").mkdir()
    (workspace.root / "requirements" / "tests.txt").write_text("pytest\n", encoding="utf-8")

    assert spec.existing_requirement_files(workspace.root) == ["requirements/tests.txt"]


@pytest.mark.parametrize(
    "f2p, supported",
    [
        ('["tests/test_x.py::test_y"]', True),
        ('["test_x (module.Class)"]', False),  # django
        ('["test_ccode_Relational"]', False),  # sympy
        ("[]", False),
    ],
)
def test_only_pytest_style_identifiers_are_supported(f2p: str, supported: bool):
    instance = Instance.from_row(make_row(FAIL_TO_PASS=f2p, PASS_TO_PASS="[]"))

    assert is_supported(instance) is supported


# ---------------------------------------------------------------------------- grading


def test_patched_files_reads_the_diff_headers():
    patch = (
        "--- a/src/mod.py\n+++ b/src/mod.py\n@@ -1 +1 @@\n-a\n+b\n"
        "--- /dev/null\n+++ b/tests/test_new.py\n@@ -0,0 +1 @@\n+x\n"
    )

    assert patched_files(patch) == ("src/mod.py", "tests/test_new.py")


def test_grading_applies_the_tests_the_agent_never_saw(
    workspace: Workspace, runner: PytestRunner, calc_instance: Instance
):
    assert "test_mean_is_exact" not in (workspace.root / "tests" / "test_core.py").read_text()

    apply_test_patch(workspace, calc_instance)

    assert "test_mean_is_exact" in (workspace.root / "tests" / "test_core.py").read_text()


def test_an_edited_test_file_is_reset_before_the_official_patch_lands(
    workspace: Workspace, calc_instance: Instance
):
    """The agent is told not to touch tests; this is what makes that binding."""
    test_file = workspace.root / "tests" / "test_core.py"
    test_file.write_text("def test_nothing():\n    assert True\n", encoding="utf-8")

    apply_test_patch(workspace, calc_instance)

    content = test_file.read_text()
    assert "test_nothing" not in content
    assert "test_mean_of_integers" in content
    assert "test_mean_is_exact" in content


def test_the_gold_patch_resolves_the_instance(
    workspace: Workspace, runner: PytestRunner, calc_instance: Instance
):
    """The harness's own self-check: if this fails, the environment is wrong."""
    apply_gold_patch(workspace, calc_instance)

    report = grade(calc_instance, workspace, runner)

    assert report.resolved is True
    assert report.fail_to_pass_failed == ()
    assert report.pass_to_pass_failed == ()
    assert report.fail_to_pass_rate == 1.0
    assert "RESOLVED" in report.summary()


def test_an_untouched_repo_is_unresolved(
    workspace: Workspace, runner: PytestRunner, calc_instance: Instance
):
    report = grade(calc_instance, workspace, runner)

    assert report.resolved is False
    assert set(report.fail_to_pass_failed) == set(calc_instance.fail_to_pass)
    assert report.pass_to_pass_failed == ()
    assert report.regressions == ()


def test_a_fix_that_breaks_a_passing_test_is_not_resolved(
    workspace: Workspace, runner: PytestRunner, calc_instance: Instance
):
    """Resolving the issue by breaking something else is not resolving the issue."""
    core = workspace.root / "calc" / "core.py"
    core.write_text(
        core.read_text()
        .replace("sum(values) // len(values)", GOLD_PATCH_MARKER)
        .replace('raise ValueError("mean() requires at least one value")', "return 0"),
        encoding="utf-8",
    )

    report = grade(calc_instance, workspace, runner)

    assert report.resolved is False
    assert report.fail_to_pass_failed == ()  # the issue itself was fixed
    assert report.regressions == ("tests/test_core.py::test_mean_rejects_empty",)


def test_grading_reports_a_patch_that_will_not_apply(
    workspace: Workspace, runner: PytestRunner, calc_instance: Instance
):
    broken = Instance(**{**calc_instance.__dict__, "test_patch": "not a diff at all\n"})

    report = grade(broken, workspace, runner)

    assert report.resolved is False
    assert "did not apply" in report.error
    assert "not graded" in report.summary()


def test_an_instance_with_no_test_patch_is_rejected(
    workspace: Workspace, calc_instance: Instance
):
    empty = Instance(**{**calc_instance.__dict__, "test_patch": "  \n"})

    with pytest.raises(BenchmarkError, match="no test patch"):
        apply_test_patch(workspace, empty)


# ---------------------------------------------------------------------------- harness


def test_an_unsupported_instance_is_reported_not_attempted(tmp_path: Path):
    """No network, no clone — the identifier format alone settles it."""
    instance = Instance.from_row(
        make_row(repo="django/django", FAIL_TO_PASS='["test_x (module.Class)"]', PASS_TO_PASS="[]")
    )

    outcome = run_instance(
        instance,
        model_factory=lambda: pytest.fail("the model must not be built for an unsupported instance"),
        work_root=tmp_path / "work",
        runs_root=tmp_path / "runs",
    )

    assert outcome.status == UNSUPPORTED
    assert outcome.resolved is False
    assert "django and sympy" in outcome.error
    assert not (tmp_path / "work").exists()


@pytest.mark.parametrize(
    "outcome, expected",
    [
        (InstanceOutcome("i", "r", resolved=True), "resolved"),
        (InstanceOutcome("i", "r", status="environment_error"), "environment_error"),
        (InstanceOutcome("i", "r", status="unsupported"), "unsupported"),
        (InstanceOutcome("i", "r", status="attempts_exhausted"), "attempts_exhausted"),
        (InstanceOutcome("i", "r", status="stagnated"), "stagnated"),
    ],
)
def test_failure_analysis_buckets(outcome: InstanceOutcome, expected: str):
    assert stop_reason_label(outcome) == expected


def test_an_agent_that_went_green_but_failed_grading_is_labelled_a_wrong_fix():
    from codeagent.bench.grading import GradeReport

    outcome = InstanceOutcome(
        "i",
        "r",
        status="resolved",
        resolved=False,
        grade=GradeReport("i", resolved=False, fail_to_pass_failed=("tests/a.py::test_b",)),
    )

    assert stop_reason_label(outcome) == "wrong_fix"


def test_breaking_previously_passing_tests_gets_its_own_bucket():
    from codeagent.bench.grading import GradeReport

    outcome = InstanceOutcome(
        "i",
        "r",
        status="resolved",
        resolved=False,
        grade=GradeReport("i", resolved=False, pass_to_pass_failed=("tests/a.py::test_c",)),
    )

    assert stop_reason_label(outcome) == "broke_passing_tests"


def test_outcome_serialises_for_the_results_table():
    from codeagent.bench.grading import GradeReport

    outcome = InstanceOutcome(
        "pallets__flask-4992",
        "pallets/flask",
        resolved=True,
        status="resolved",
        attempts_used=2,
        cost_usd=0.42,
        patch="a\nb\n",
        grade=GradeReport("pallets__flask-4992", resolved=True),
    )

    row = outcome.as_row()

    assert row["instance_id"] == "pallets__flask-4992"
    assert row["resolved"] is True
    assert row["patch_lines"] == 2
    assert row["grade"]["resolved"] is True
    json.dumps(row)  # must be serialisable for results.json
