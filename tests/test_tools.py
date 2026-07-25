"""The tool layer: what the model can see, what it can change, and how it fails."""

from __future__ import annotations

from pathlib import Path

import pytest

from codeagent.config import ToolLimits
from codeagent.errors import ToolError
from codeagent.tools.base import TRUNCATION_NOTICE, ToolRegistry, truncate
from codeagent.tools.edit import ApplyPatchTool, CreateFileTool, EditFileTool
from codeagent.tools.read import ListDirTool, ReadFileTool
from codeagent.tools.search import FindFilesTool, GrepTool
from codeagent.workspace import Workspace

# --------------------------------------------------------------------------- list_dir


def test_list_dir_shows_entries_with_directories_marked(workspace: Workspace, limits):
    out = ListDirTool(workspace, limits).run()

    assert "calc/" in out
    assert "tests/" in out
    assert "README.md" in out


def test_list_dir_descends_when_asked(workspace: Workspace, limits):
    shallow = ListDirTool(workspace, limits).run(depth=1)
    deep = ListDirTool(workspace, limits).run(depth=2)

    assert "core.py" not in shallow
    assert "core.py" in deep


def test_list_dir_hides_noise_directories(workspace: Workspace, limits):
    (workspace.root / "__pycache__").mkdir()

    assert "__pycache__" not in ListDirTool(workspace, limits).run()


def test_list_dir_caps_long_listings(workspace: Workspace):
    crowded = workspace.root / "many"
    crowded.mkdir()
    for index in range(30):
        (crowded / f"file_{index:03d}.py").write_text("x\n", encoding="utf-8")

    out = ListDirTool(workspace, ToolLimits(max_list_entries=10)).run(path="many")

    assert "20 more entries not shown" in out


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"path": "nope"}, "no such directory"),
        ({"path": "calc/core.py"}, "not a directory"),
        ({"depth": 9}, "depth must be"),
    ],
)
def test_list_dir_errors(workspace: Workspace, limits, kwargs, message):
    with pytest.raises(ToolError, match=message):
        ListDirTool(workspace, limits).run(**kwargs)


# -------------------------------------------------------------------------- read_file


def test_read_file_numbers_lines_from_one(workspace: Workspace, limits):
    out = ReadFileTool(workspace, limits).run(path="calc/core.py")

    assert "calc/core.py (lines 1-" in out
    assert '     1\t"""Summary statistics."""' in out
    assert "sum(values) // len(values)" in out


def test_read_file_honours_a_line_range(workspace: Workspace, limits):
    out = ReadFileTool(workspace, limits).run(path="calc/core.py", start_line=4, end_line=6)

    assert "lines 4-6" in out
    assert "     4\tdef mean(values):" in out
    assert '     1\t"""Summary statistics."""' not in out


def test_read_file_stops_at_the_line_limit_and_says_so(workspace: Workspace):
    long_file = workspace.root / "long.py"
    long_file.write_text("\n".join(f"line {n}" for n in range(1, 51)), encoding="utf-8")

    out = ReadFileTool(workspace, ToolLimits(max_read_lines=10)).run(path="long.py")

    assert "read from line 11 to continue" in out
    assert "    10\tline 10" in out
    assert "\tline 11" not in out


def test_read_file_reports_an_empty_file_plainly(workspace: Workspace, limits):
    (workspace.root / "empty.py").write_text("", encoding="utf-8")

    assert "is empty" in ReadFileTool(workspace, limits).run(path="empty.py")


def test_read_file_refuses_binary(workspace: Workspace, limits):
    (workspace.root / "blob.bin").write_bytes(b"\x00\x01\x02binary")

    with pytest.raises(ToolError, match="binary"):
        ReadFileTool(workspace, limits).run(path="blob.bin")


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"path": "missing.py"}, "no such file"),
        ({"path": "calc"}, "is a directory"),
        ({"path": "calc/core.py", "start_line": 999}, "past the end"),
        ({"path": "calc/core.py", "start_line": 5, "end_line": 2}, "end_line must not be smaller"),
    ],
)
def test_read_file_errors(workspace: Workspace, limits, kwargs, message):
    with pytest.raises(ToolError, match=message):
        ReadFileTool(workspace, limits).run(**kwargs)


# ------------------------------------------------------------------------------ grep


def test_grep_finds_matches_with_path_and_line(workspace: Workspace, limits):
    out = GrepTool(workspace, limits).run(pattern=r"def mean")

    assert "calc/core.py:4: def mean(values):" in out
    assert "1 match(es)" in out


def test_grep_reports_no_matches_rather_than_erroring(workspace: Workspace, limits):
    assert "No matches" in GrepTool(workspace, limits).run(pattern="tachyon")


def test_grep_filters_by_glob_and_path(workspace: Workspace, limits):
    scoped = GrepTool(workspace, limits).run(pattern="values", path="tests")
    assert "calc/core.py" not in scoped

    globbed = GrepTool(workspace, limits).run(pattern="calc", glob="*.md")
    assert "README.md" in globbed
    assert "calc/__init__.py" not in globbed


def test_grep_is_case_insensitive_on_request(workspace: Workspace, limits):
    assert "No matches" in GrepTool(workspace, limits).run(pattern="SUMMARY STATISTICS")
    assert "README" not in GrepTool(workspace, limits).run(
        pattern="SUMMARY STATISTICS", case_insensitive=True
    ).splitlines()[0]


def test_grep_caps_matches_and_says_how_to_narrow(workspace: Workspace):
    noisy = workspace.root / "noisy.py"
    noisy.write_text("\n".join("target = 1" for _ in range(50)), encoding="utf-8")

    out = GrepTool(workspace, ToolLimits(max_grep_matches=5)).run(pattern="target")

    assert "stopped at 5 matches" in out
    assert out.count("noisy.py:") == 5


def test_grep_skips_binary_files(workspace: Workspace, limits):
    (workspace.root / "blob.bin").write_bytes(b"\x00needle\x00")

    assert "blob.bin" not in GrepTool(workspace, limits).run(pattern="needle")


def test_grep_rejects_a_bad_regex(workspace: Workspace, limits):
    with pytest.raises(ToolError, match="invalid regular expression"):
        GrepTool(workspace, limits).run(pattern="([unclosed")


# ------------------------------------------------------------------------- find_files


def test_find_files_matches_bare_names_and_paths(workspace: Workspace, limits):
    tool = FindFilesTool(workspace, limits)

    assert "tests/test_core.py" in tool.run(glob="test_*.py")
    assert "calc/core.py" in tool.run(glob="calc/*.py")
    assert "calc/core.py" in tool.run(glob="*.py")


def test_find_files_reports_nothing_found(workspace: Workspace, limits):
    assert "No files matching" in FindFilesTool(workspace, limits).run(glob="*.rs")


# -------------------------------------------------------------------------- edit_file


def test_edit_file_replaces_a_unique_string_and_echoes_the_result(
    workspace: Workspace, limits
):
    out = EditFileTool(workspace, limits).run(
        path="calc/core.py",
        old_string="return sum(values) // len(values)",
        new_string="return sum(values) / len(values)",
    )

    assert "1 replacement(s)" in out
    assert "Now reads:" in out
    assert "sum(values) / len(values)" in (workspace.root / "calc" / "core.py").read_text()


def test_edit_file_refuses_an_ambiguous_match_and_reports_the_count(
    workspace: Workspace, limits
):
    target = workspace.root / "dup.py"
    target.write_text("value = 1\nvalue = 1\n", encoding="utf-8")

    with pytest.raises(ToolError, match="appears 2 times"):
        EditFileTool(workspace, limits).run(
            path="dup.py", old_string="value = 1", new_string="value = 2"
        )
    assert target.read_text() == "value = 1\nvalue = 1\n"


def test_edit_file_replace_all_takes_every_occurrence(workspace: Workspace, limits):
    target = workspace.root / "dup.py"
    target.write_text("value = 1\nvalue = 1\n", encoding="utf-8")

    out = EditFileTool(workspace, limits).run(
        path="dup.py", old_string="value = 1", new_string="value = 2", replace_all=True
    )

    assert "2 replacement(s)" in out
    assert target.read_text() == "value = 2\nvalue = 2\n"


def test_edit_file_deletion_is_allowed(workspace: Workspace, limits):
    out = EditFileTool(workspace, limits).run(
        path="README.md", old_string="A tiny statistics helper.\n", new_string=""
    )

    assert "text removed" in out
    assert "statistics helper" not in (workspace.root / "README.md").read_text()


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"path": "missing.py", "old_string": "a", "new_string": "b"}, "no such file"),
        ({"path": "calc", "old_string": "a", "new_string": "b"}, "is a directory"),
        ({"path": "calc/core.py", "old_string": "", "new_string": "b"}, "must not be empty"),
        ({"path": "calc/core.py", "old_string": "a", "new_string": "a"}, "identical"),
        ({"path": "calc/core.py", "old_string": "nowhere", "new_string": "b"}, "was not found"),
    ],
)
def test_edit_file_errors(workspace: Workspace, limits, kwargs, message):
    with pytest.raises(ToolError, match=message):
        EditFileTool(workspace, limits).run(**kwargs)


# ------------------------------------------------------------------------ create_file


def test_create_file_writes_and_creates_parents(workspace: Workspace, limits):
    out = CreateFileTool(workspace, limits).run(
        path="calc/util/helpers.py", content="def helper():\n    return 1\n"
    )

    assert "Created calc/util/helpers.py (2 lines)" in out
    assert (workspace.root / "calc" / "util" / "helpers.py").exists()


def test_create_file_says_when_it_overwrites(workspace: Workspace, limits):
    out = CreateFileTool(workspace, limits).run(path="README.md", content="# replaced\n")

    assert out.startswith("Overwrote")


def test_create_file_cannot_escape_the_workspace(workspace: Workspace, limits):
    from codeagent.errors import WorkspaceError

    with pytest.raises(WorkspaceError):
        CreateFileTool(workspace, limits).run(path="../outside.py", content="x\n")


# ------------------------------------------------------------------------ apply_patch


def test_apply_patch_reports_the_files_it_touched(workspace: Workspace, limits):
    patch = (
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -1,3 +1,3 @@\n"
        " # calc\n"
        " \n"
        "-A tiny statistics helper.\n"
        "+A small statistics helper.\n"
    )

    out = ApplyPatchTool(workspace, limits).run(patch=patch)

    assert "Patch applied" in out
    assert "README.md" in out


def test_apply_patch_failure_tells_the_model_what_to_do(workspace: Workspace, limits):
    with pytest.raises(ToolError, match="read the file again"):
        ApplyPatchTool(workspace, limits).run(
            patch="--- a/README.md\n+++ b/README.md\n@@ -1,1 +1,1 @@\n-nonexistent\n+x\n"
        )


# --------------------------------------------------------------------------- registry


def test_registry_exposes_every_tool_with_a_valid_schema(registry: ToolRegistry):
    schemas = registry.schemas()

    assert {schema["name"] for schema in schemas} == {
        "list_dir",
        "read_file",
        "grep",
        "find_files",
        "edit_file",
        "create_file",
        "apply_patch",
    }
    for schema in schemas:
        assert schema["description"].strip()
        assert schema["input_schema"]["type"] == "object"
        assert set(schema["input_schema"]["required"]) <= set(
            schema["input_schema"]["properties"]
        )


def test_registry_schema_order_is_stable(workspace: Workspace):
    first = [schema["name"] for schema in ToolRegistry.default(workspace).schemas()]
    second = [schema["name"] for schema in ToolRegistry.default(workspace).schemas()]

    assert first == second


def test_registry_invoke_returns_a_result(registry: ToolRegistry):
    result = registry.invoke("grep", {"pattern": "def mean"})

    assert result.is_error is False
    assert "calc/core.py" in result.text


@pytest.mark.parametrize(
    "name, arguments, message",
    [
        ("nonexistent", {}, "unknown tool"),
        ("grep", {"pattern": "x", "bogus": 1}, "unknown argument"),
        ("grep", {}, "missing required argument"),
        ("read_file", {"path": "missing.py"}, "no such file"),
    ],
)
def test_registry_turns_failures_into_error_results(registry, name, arguments, message):
    result = registry.invoke(name, arguments)

    assert result.is_error is True
    assert message in result.text


def test_registry_truncates_oversized_results(workspace: Workspace):
    (workspace.root / "big.py").write_text("\n".join("x = 1" for _ in range(500)), encoding="utf-8")
    registry = ToolRegistry.default(workspace, ToolLimits(max_result_chars=200))

    result = registry.invoke("read_file", {"path": "big.py"})

    assert "truncated" in result.text
    assert len(result.text) <= 200 + len(TRUNCATION_NOTICE.format(dropped=999_999))


def test_registry_rejects_duplicate_tool_names(workspace: Workspace, limits):
    with pytest.raises(ValueError, match="duplicate tool name"):
        ToolRegistry([GrepTool(workspace, limits), GrepTool(workspace, limits)])


def test_truncate_leaves_short_text_alone():
    assert truncate("short", 100) == "short"
    assert "truncated" in truncate("x" * 200, 50)


def test_mutating_tools_are_flagged(registry: ToolRegistry):
    mutating = {tool.name for tool in registry if tool.mutates}

    assert mutating == {"edit_file", "create_file", "apply_patch"}
