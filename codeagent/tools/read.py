"""Read-only tools: look at a directory, look at a file."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from codeagent.errors import ToolError
from codeagent.tools.base import Tool
from codeagent.workspace import EXCLUDED_DIRS

#: Files above this are treated as unreadable rather than pulled into context.
MAX_FILE_BYTES = 2_000_000


def looks_binary(path: Path) -> bool:
    """A NUL byte in the first block is the same heuristic git uses."""
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(8192)
    except OSError:
        return True


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise ToolError(f"could not read {path.name}: {exc}") from None


class ListDirTool(Tool):
    name = "list_dir"
    description = """
    List the entries of a directory in the repository. Directories are shown with a
    trailing slash. Use this to orient yourself before reading files; it is much
    cheaper than reading a file to find out what is next to it.
    """
    properties: dict[str, dict[str, Any]] = {
        "path": {
            "type": "string",
            "description": "Directory relative to the repository root. Defaults to the root.",
        },
        "depth": {
            "type": "integer",
            "description": "How many levels to descend (1-3). Defaults to 1.",
            "minimum": 1,
            "maximum": 3,
        },
    }

    def run(self, path: str = ".", depth: int = 1) -> str:
        if not isinstance(depth, int) or not 1 <= depth <= 3:
            raise ToolError("depth must be an integer between 1 and 3")

        target = self.workspace.resolve(path)
        if not target.exists():
            raise ToolError(f"no such directory: {path}")
        if not target.is_dir():
            raise ToolError(f"not a directory: {path} (use read_file instead)")

        entries = self._collect(target, depth)
        shown = entries[: self.limits.max_list_entries]
        lines = [f"{self.workspace.relative(target)}/"]
        lines.extend(shown)
        if len(entries) > len(shown):
            lines.append(f"[... {len(entries) - len(shown)} more entries not shown]")
        return "\n".join(lines)

    def _collect(self, target: Path, depth: int, level: int = 0) -> list[str]:
        if level >= depth:
            return []
        try:
            children = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name))
        except OSError as exc:
            raise ToolError(f"could not list directory: {exc}") from None

        out: list[str] = []
        indent = "  " * level
        for child in children:
            if child.name in EXCLUDED_DIRS or child.name.endswith(".pyc"):
                continue
            if child.is_dir():
                out.append(f"{indent}{child.name}/")
                out.extend(self._collect(child, depth, level + 1))
            else:
                try:
                    size = child.stat().st_size
                except OSError:
                    size = 0
                out.append(f"{indent}{child.name}  ({size} bytes)")
        return out


class ReadFileTool(Tool):
    name = "read_file"
    description = """
    Read a text file from the repository with 1-based line numbers. Pass start_line and
    end_line to read one region of a large file — the line numbers in the output are the
    real ones, so you can use them directly when describing an edit.
    """
    properties: dict[str, dict[str, Any]] = {
        "path": {"type": "string", "description": "File relative to the repository root."},
        "start_line": {
            "type": "integer",
            "description": "First line to read (1-based, inclusive). Defaults to 1.",
            "minimum": 1,
        },
        "end_line": {
            "type": "integer",
            "description": "Last line to read (1-based, inclusive). Defaults to the end.",
            "minimum": 1,
        },
    }
    required = ("path",)

    def run(self, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
        target = self.workspace.resolve(path)
        if not target.exists():
            raise ToolError(f"no such file: {path}")
        if target.is_dir():
            raise ToolError(f"{path} is a directory (use list_dir instead)")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ToolError(
                f"{path} is {target.stat().st_size} bytes, too large to read whole. "
                "Use grep to locate the region, then read_file with start_line/end_line."
            )
        if looks_binary(target):
            raise ToolError(f"{path} looks like a binary file")

        lines = read_text(target).splitlines()
        if not lines:
            return f"{self.workspace.relative(target)} is empty."

        start = 1 if start_line is None else start_line
        end = len(lines) if end_line is None else end_line
        if start > len(lines):
            raise ToolError(f"{path} has only {len(lines)} lines; start_line={start} is past the end")
        if end < start:
            raise ToolError("end_line must not be smaller than start_line")

        end = min(end, len(lines))
        capped_end = min(end, start + self.limits.max_read_lines - 1)
        body = "\n".join(
            f"{number:6d}\t{lines[number - 1]}" for number in range(start, capped_end + 1)
        )

        header = f"{self.workspace.relative(target)} (lines {start}-{capped_end} of {len(lines)})"
        if capped_end < end:
            body += (
                f"\n[... stopped at the {self.limits.max_read_lines}-line limit; "
                f"read from line {capped_end + 1} to continue]"
            )
        return f"{header}\n{body}"
