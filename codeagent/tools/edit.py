"""Editing tools: the three ways the agent is allowed to change the repository."""

from __future__ import annotations

from typing import Any

from codeagent.errors import ToolError, WorkspaceError
from codeagent.tools.base import Tool
from codeagent.tools.read import MAX_FILE_BYTES, looks_binary, read_text

#: Lines of surrounding code echoed back after an edit, so the model can see what it
#: actually did without spending another `read_file` call to find out.
CONTEXT_LINES = 4


class EditFileTool(Tool):
    name = "edit_file"
    description = """
    Replace an exact string in a file. `old_string` must appear exactly once, including
    indentation and line breaks — include enough surrounding context to make it unique.
    If it appears more than once the edit is refused and you are told the count, so
    either add context or set replace_all. This is the tool to reach for by default: it
    fails loudly instead of silently editing the wrong place.
    """
    mutates = True
    properties: dict[str, dict[str, Any]] = {
        "path": {"type": "string", "description": "File relative to the repository root."},
        "old_string": {
            "type": "string",
            "description": "Exact text to replace, copied verbatim from the file.",
        },
        "new_string": {
            "type": "string",
            "description": "Replacement text. Pass an empty string to delete.",
        },
        "replace_all": {
            "type": "boolean",
            "description": "Replace every occurrence instead of requiring a unique match.",
        },
    }
    required = ("path", "old_string", "new_string")

    def run(
        self, path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> str:
        target = self.workspace.resolve(path)
        if not target.exists():
            raise ToolError(f"no such file: {path} (use create_file to make a new one)")
        if target.is_dir():
            raise ToolError(f"{path} is a directory")
        if looks_binary(target):
            raise ToolError(f"{path} looks like a binary file")
        if not old_string:
            raise ToolError("old_string must not be empty; use create_file to write a whole file")
        if old_string == new_string:
            raise ToolError("old_string and new_string are identical; nothing to do")

        content = read_text(target)
        occurrences = content.count(old_string)
        if occurrences == 0:
            raise ToolError(
                f"old_string was not found in {path}. It must match the file byte for byte, "
                "including indentation. Read the region first and copy the text exactly."
            )
        if occurrences > 1 and not replace_all:
            raise ToolError(
                f"old_string appears {occurrences} times in {path}. Add surrounding context "
                "to make it unique, or pass replace_all=true if every occurrence should change."
            )

        updated = content.replace(old_string, new_string)
        target.write_text(updated, encoding="utf-8")

        replaced = occurrences if replace_all else 1
        return (
            f"Edited {self.workspace.relative(target)} ({replaced} replacement(s)).\n"
            f"{self._context(updated, new_string)}"
        )

    def _context(self, content: str, needle: str) -> str:
        """Show the edited region back, with line numbers, so the result is verifiable."""
        index = content.find(needle) if needle else -1
        if index < 0:
            return "(text removed)"
        lines = content.splitlines()
        edited_line = content.count("\n", 0, index) + 1
        span = len(needle.splitlines()) or 1
        start = max(1, edited_line - CONTEXT_LINES)
        end = min(len(lines), edited_line + span + CONTEXT_LINES - 1)
        numbered = "\n".join(f"{n:6d}\t{lines[n - 1]}" for n in range(start, end + 1))
        return f"Now reads:\n{numbered}"


class CreateFileTool(Tool):
    name = "create_file"
    description = """
    Write a whole file, creating parent directories as needed. If the file already
    exists it is overwritten, so prefer edit_file for changes to existing code — this is
    for new files and for rewrites where the whole content is short.
    """
    mutates = True
    properties: dict[str, dict[str, Any]] = {
        "path": {"type": "string", "description": "File relative to the repository root."},
        "content": {"type": "string", "description": "Full contents of the file."},
    }
    required = ("path", "content")

    def run(self, path: str, content: str) -> str:
        target = self.workspace.resolve(path)
        if target.is_dir():
            raise ToolError(f"{path} is a directory")
        if not isinstance(content, str):
            raise ToolError("content must be a string")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise ToolError("content is too large to write in one call")

        existed = target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise ToolError(f"could not write {path}: {exc}") from None

        verb = "Overwrote" if existed else "Created"
        line_count = len(content.splitlines())
        return f"{verb} {self.workspace.relative(target)} ({line_count} lines)."


class ApplyPatchTool(Tool):
    name = "apply_patch"
    description = """
    Apply a unified diff to the repository, the same format `git apply` accepts. Use
    this when one change spans several files or several hunks. The patch is applied
    atomically — if any hunk fails, nothing is written and you get git's error back.
    """
    mutates = True
    properties: dict[str, dict[str, Any]] = {
        "patch": {
            "type": "string",
            "description": (
                "Unified diff with a/ and b/ prefixes, e.g. '--- a/pkg/mod.py' / "
                "'+++ b/pkg/mod.py' followed by @@ hunks."
            ),
        }
    }
    required = ("patch",)

    def run(self, patch: str) -> str:
        try:
            self.workspace.apply_patch(patch)
        except WorkspaceError as exc:
            raise ToolError(
                f"{exc}. Check that the context lines match the current file exactly; "
                "read the file again if it has changed since you wrote the patch."
            ) from None

        changed = self.workspace.changed_files()
        listing = "\n".join(f"  {name}" for name in changed) or "  (no files changed)"
        return f"Patch applied. Files changed since the baseline:\n{listing}"
