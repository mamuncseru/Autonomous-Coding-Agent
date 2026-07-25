"""Workspace: containment, git-backed diff, and revert."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from codeagent.errors import WorkspaceError
from codeagent.workspace import Workspace

from tests.conftest import build_repo


def test_create_copies_the_source_and_leaves_it_alone(sample_repo: Path, tmp_path: Path):
    workspace = Workspace.create(sample_repo, tmp_path / "work")

    assert (workspace.root / "calc" / "core.py").exists()
    assert workspace.root != sample_repo

    (workspace.root / "calc" / "core.py").write_text("changed", encoding="utf-8")
    assert "changed" not in (sample_repo / "calc" / "core.py").read_text()


def test_create_skips_vcs_and_cache_directories(sample_repo: Path, tmp_path: Path):
    (sample_repo / ".git").mkdir()
    (sample_repo / ".git" / "SOURCE_MARKER").write_text("upstream\n", encoding="utf-8")
    (sample_repo / "calc" / "__pycache__").mkdir()
    (sample_repo / "calc" / "__pycache__" / "core.pyc").write_bytes(b"\x00compiled")

    workspace = Workspace.create(sample_repo, tmp_path / "work")

    # The workspace has a `.git` because it made its own; nothing from the source's
    # object store came along for the ride.
    assert not (workspace.root / ".git" / "SOURCE_MARKER").exists()
    assert not (workspace.root / "calc" / "__pycache__").exists()


def test_create_refuses_a_non_empty_destination(sample_repo: Path, tmp_path: Path):
    dest = tmp_path / "work"
    dest.mkdir()
    (dest / "leftover.txt").write_text("x", encoding="utf-8")

    with pytest.raises(WorkspaceError, match="not empty"):
        Workspace.create(sample_repo, dest)


def test_create_refuses_a_missing_source(tmp_path: Path):
    with pytest.raises(WorkspaceError, match="not a directory"):
        Workspace.create(tmp_path / "nope", tmp_path / "work")


@pytest.mark.parametrize(
    "candidate",
    [
        "../escape.py",
        "calc/../../escape.py",
        "/etc/passwd",
        "",
        "   ",
        "calc/\x00core.py",
    ],
)
def test_resolve_rejects_paths_that_leave_the_workspace(workspace: Workspace, candidate: str):
    with pytest.raises(WorkspaceError):
        workspace.resolve(candidate)


def test_resolve_rejects_a_symlink_pointing_outside(workspace: Workspace, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    (workspace.root / "link").symlink_to(outside)

    with pytest.raises(WorkspaceError, match="escapes the workspace"):
        workspace.resolve("link/secret.txt")


def test_resolve_accepts_paths_inside_including_absolute(workspace: Workspace):
    assert workspace.resolve("calc/core.py").is_file()
    assert workspace.resolve("./calc/../calc/core.py").is_file()
    assert workspace.resolve(str(workspace.root / "calc" / "core.py")).is_file()


def test_relative_renders_paths_the_way_the_model_sees_them(workspace: Workspace):
    assert workspace.relative(workspace.root / "calc" / "core.py") == "calc/core.py"
    assert workspace.relative(workspace.root) == "."


def test_diff_reports_edits_and_new_files(workspace: Workspace):
    assert workspace.diff() == ""

    core = workspace.root / "calc" / "core.py"
    core.write_text(core.read_text().replace("//", "/"), encoding="utf-8")
    (workspace.root / "calc" / "extra.py").write_text("VALUE = 1\n", encoding="utf-8")

    diff = workspace.diff()
    assert "calc/core.py" in diff
    assert "calc/extra.py" in diff
    assert "+    return sum(values) / len(values)" in diff
    assert set(workspace.changed_files()) == {"calc/core.py", "calc/extra.py"}


def test_revert_restores_edits_and_removes_new_files(workspace: Workspace):
    core = workspace.root / "calc" / "core.py"
    original = core.read_text()
    core.write_text("broken", encoding="utf-8")
    (workspace.root / "calc" / "extra.py").write_text("VALUE = 1\n", encoding="utf-8")

    workspace.revert()

    assert core.read_text() == original
    assert not (workspace.root / "calc" / "extra.py").exists()
    assert workspace.diff() == ""


def test_apply_patch_applies_and_shows_up_in_the_diff(workspace: Workspace):
    patch = (
        "--- a/calc/core.py\n"
        "+++ b/calc/core.py\n"
        "@@ -6,7 +6,7 @@\n"
        '     """Return the arithmetic mean of a sequence of numbers."""\n'
        "     if not values:\n"
        '         raise ValueError("mean() requires at least one value")\n'
        "-    return sum(values) // len(values)\n"
        "+    return sum(values) / len(values)\n"
        " \n"
        " \n"
        " def median(values):\n"
    )
    workspace.apply_patch(patch)

    assert "return sum(values) / len(values)" in (workspace.root / "calc" / "core.py").read_text()
    assert "calc/core.py" in workspace.changed_files()


def test_apply_patch_that_does_not_match_leaves_the_tree_untouched(workspace: Workspace):
    core = workspace.root / "calc" / "core.py"
    before = core.read_text()
    patch = (
        "--- a/calc/core.py\n"
        "+++ b/calc/core.py\n"
        "@@ -1,3 +1,3 @@\n"
        "-this line is not in the file\n"
        "+replacement\n"
        " context\n"
    )

    with pytest.raises(WorkspaceError, match="did not apply"):
        workspace.apply_patch(patch)
    assert core.read_text() == before


def test_apply_patch_rejects_an_empty_patch(workspace: Workspace):
    with pytest.raises(WorkspaceError, match="empty"):
        workspace.apply_patch("   \n")


def test_existing_checkout_keeps_its_history_as_the_baseline(tmp_path: Path):
    repo = build_repo(tmp_path / "repo")
    identity = ["-c", "user.name=t", "-c", "user.email=t@e", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), *identity, "commit", "-q", "-m", "upstream"], check=True
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()

    workspace = Workspace(repo)

    assert workspace.base_commit == head
    assert workspace.diff() == ""


def test_uncommitted_changes_become_part_of_the_baseline(tmp_path: Path):
    repo = build_repo(tmp_path / "repo")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "calc"], check=True)
    subprocess.run(
        [
            "git", "-C", str(repo),
            "-c", "user.name=t", "-c", "user.email=t@e", "-c", "commit.gpgsign=false",
            "commit", "-q", "-m", "partial",
        ],
        check=True,
    )
    (repo / "dirty.txt").write_text("pre-existing\n", encoding="utf-8")

    workspace = Workspace(repo)

    # The agent's diff must contain the agent's work only, not whatever was already
    # sitting uncommitted in the checkout.
    assert workspace.diff() == ""
    assert (repo / "dirty.txt").exists()


def test_walk_files_skips_excluded_directories_and_symlinks(workspace: Workspace, tmp_path: Path):
    (workspace.root / "node_modules").mkdir()
    (workspace.root / "node_modules" / "junk.js").write_text("x", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    (workspace.root / "link").symlink_to(outside)

    found = {workspace.relative(path) for path in workspace.walk_files()}

    assert "calc/core.py" in found
    assert not any(name.startswith("node_modules") for name in found)
    assert not any(name.startswith("link") for name in found)
