"""Search tools: find text, find filenames."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from typing import Any

from codeagent.errors import ToolError
from codeagent.tools.base import Tool
from codeagent.tools.read import MAX_FILE_BYTES, looks_binary


def _match_glob(relpath: str, pattern: str) -> bool:
    """Match a glob against the full relative path and against the bare filename.

    `*.py` is what people mean when they say "python files", but as a path glob it
    only matches files at the root — so both readings are accepted.
    """
    return fnmatch.fnmatch(relpath, pattern) or fnmatch.fnmatch(Path(relpath).name, pattern)


class GrepTool(Tool):
    name = "grep"
    description = """
    Search the repository for a Python regular expression and return matching lines as
    `path:line: text`. This is the fastest way to find where something is defined or
    used. Narrow with `path` (a subdirectory) and `glob` (e.g. "*.py") when a pattern is
    common — the result is capped, and a truncated search tells you less than a precise
    one.
    """
    properties: dict[str, dict[str, Any]] = {
        "pattern": {"type": "string", "description": "Python regular expression to search for."},
        "path": {
            "type": "string",
            "description": "Directory or file to search under. Defaults to the repository root.",
        },
        "glob": {
            "type": "string",
            "description": 'Only search files whose name or path matches this glob, e.g. "*.py".',
        },
        "case_insensitive": {
            "type": "boolean",
            "description": "Ignore case when matching. Defaults to false.",
        },
    }
    required = ("pattern",)

    def run(
        self,
        pattern: str,
        path: str = ".",
        glob: str | None = None,
        case_insensitive: bool = False,
    ) -> str:
        try:
            regex = re.compile(pattern, re.IGNORECASE if case_insensitive else 0)
        except re.error as exc:
            raise ToolError(f"invalid regular expression: {exc}") from None

        target = self.workspace.resolve(path)
        if not target.exists():
            raise ToolError(f"no such path: {path}")

        matches: list[str] = []
        files_searched = 0
        truncated = False

        for file in self.workspace.walk_files(target):
            relpath = self.workspace.relative(file)
            if glob and not _match_glob(relpath, glob):
                continue
            try:
                if file.stat().st_size > MAX_FILE_BYTES or looks_binary(file):
                    continue
            except OSError:
                continue

            files_searched += 1
            try:
                content = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            for number, line in enumerate(content.splitlines(), start=1):
                if regex.search(line):
                    if len(matches) >= self.limits.max_grep_matches:
                        truncated = True
                        break
                    matches.append(f"{relpath}:{number}: {line.strip()[:300]}")
            if truncated:
                break

        if not matches:
            return f"No matches for {pattern!r} in {files_searched} files under {path}."

        header = f"{len(matches)} match(es) for {pattern!r} in {files_searched} files:"
        body = "\n".join(matches)
        if truncated:
            body += (
                f"\n[... stopped at {self.limits.max_grep_matches} matches; "
                "narrow the pattern, path, or glob to see the rest]"
            )
        return f"{header}\n{body}"


class FindFilesTool(Tool):
    name = "find_files"
    description = """
    Find files by name using a glob, e.g. "test_*.py" or "django/db/models/*.py". Use
    this when you know roughly what a file is called but not where it lives.
    """
    properties: dict[str, dict[str, Any]] = {
        "glob": {"type": "string", "description": 'Glob matched against the path and the filename.'},
        "path": {
            "type": "string",
            "description": "Directory to search under. Defaults to the repository root.",
        },
    }
    required = ("glob",)

    def run(self, glob: str, path: str = ".") -> str:
        if not glob.strip():
            raise ToolError("glob must not be empty")

        target = self.workspace.resolve(path)
        if not target.exists():
            raise ToolError(f"no such path: {path}")

        found = [
            relpath
            for file in self.workspace.walk_files(target)
            if _match_glob(relpath := self.workspace.relative(file), glob)
        ]
        if not found:
            return f"No files matching {glob!r} under {path}."

        found.sort()
        shown = found[: self.limits.max_list_entries]
        body = "\n".join(shown)
        if len(found) > len(shown):
            body += f"\n[... {len(found) - len(shown)} more matches not shown]"
        return f"{len(found)} file(s) matching {glob!r}:\n{body}"
