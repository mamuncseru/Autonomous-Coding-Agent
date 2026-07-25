"""Tool contract and registry.

A tool is a small class that declares its own JSON schema and does one thing to the
workspace. The registry turns that set into the `tools` list for the API and
dispatches calls coming back from the model, converting anything that goes wrong into
an error result the model can read and recover from — a bad regex is feedback, not a
crash.
"""

from __future__ import annotations

import abc
import inspect
from dataclasses import dataclass
from typing import Any, ClassVar, Iterable, Sequence

from codeagent.config import ToolLimits
from codeagent.errors import ToolError, WorkspaceError
from codeagent.workspace import Workspace

TRUNCATION_NOTICE = "\n\n[... truncated: {dropped} more characters. Narrow the request.]"


def truncate(text: str, limit: int) -> str:
    """Cap a tool result, telling the model it was cut rather than lying by omission."""
    if limit <= 0 or len(text) <= limit:
        return text
    dropped = len(text) - limit
    return text[:limit] + TRUNCATION_NOTICE.format(dropped=dropped)


@dataclass(frozen=True)
class ToolResult:
    """What the registry hands back for one tool call."""

    text: str
    is_error: bool = False


class Tool(abc.ABC):
    """Base class for every tool the agent can call."""

    name: ClassVar[str]
    description: ClassVar[str]
    #: JSON Schema `properties` for this tool's arguments.
    properties: ClassVar[dict[str, dict[str, Any]]]
    required: ClassVar[tuple[str, ...]] = ()
    #: Read-only tools are safe to call in any order; the agent loop uses this to
    #: decide whether an attempt actually changed anything worth testing.
    mutates: ClassVar[bool] = False

    def __init__(self, workspace: Workspace, limits: ToolLimits | None = None) -> None:
        self.workspace = workspace
        self.limits = limits or ToolLimits()

    @classmethod
    def schema(cls) -> dict[str, Any]:
        """The tool definition sent to the API."""
        return {
            "name": cls.name,
            "description": inspect.cleandoc(cls.description),
            "input_schema": {
                "type": "object",
                "properties": cls.properties,
                "required": list(cls.required),
            },
        }

    @abc.abstractmethod
    def run(self, **kwargs: Any) -> str:
        """Do the thing. Raise `ToolError` for anything the model should see."""


class ToolRegistry:
    """The set of tools available in a run, plus dispatch."""

    def __init__(self, tools: Sequence[Tool]) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"duplicate tool name: {tool.name}")
            self._tools[tool.name] = tool

    @classmethod
    def default(cls, workspace: Workspace, limits: ToolLimits | None = None) -> ToolRegistry:
        """The standard exploration + editing tool set.

        Imported here rather than at module scope to keep the tool modules free to
        import from `base` without a cycle.
        """
        from codeagent.tools.edit import ApplyPatchTool, CreateFileTool, EditFileTool
        from codeagent.tools.read import ListDirTool, ReadFileTool
        from codeagent.tools.search import FindFilesTool, GrepTool

        classes = [
            ListDirTool,
            ReadFileTool,
            GrepTool,
            FindFilesTool,
            EditFileTool,
            CreateFileTool,
            ApplyPatchTool,
        ]
        return cls([tool_cls(workspace, limits) for tool_cls in classes])

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __iter__(self) -> Iterable[Tool]:
        return iter(self._tools.values())

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError:
            raise ToolError(f"unknown tool: {name}") from None

    def schemas(self) -> list[dict[str, Any]]:
        # Order is stable so the rendered `tools` block is byte-identical between
        # requests, which is what lets the prompt cache hold across an attempt.
        return [tool.schema() for tool in self._tools.values()]

    def invoke(self, name: str, arguments: dict[str, Any] | None) -> ToolResult:
        """Run one tool call, converting every expected failure into an error result."""
        arguments = arguments or {}
        try:
            tool = self.get(name)
            if not isinstance(arguments, dict):
                raise ToolError("tool arguments must be an object")
            self._check_arguments(tool, arguments)
            text = tool.run(**arguments)
        except (ToolError, WorkspaceError) as exc:
            return ToolResult(text=f"Error: {exc}", is_error=True)

        limit = self._tools[name].limits.max_result_chars
        return ToolResult(text=truncate(text, limit) or "(no output)")

    @staticmethod
    def _check_arguments(tool: Tool, arguments: dict[str, Any]) -> None:
        """Reject unknown or missing arguments before they reach `run`.

        The API validates against the schema, but a scripted client in tests does not,
        and a `TypeError` out of `run()` is a much worse message than this.
        """
        unknown = sorted(set(arguments) - set(tool.properties))
        if unknown:
            raise ToolError(
                f"unknown argument(s) for {tool.name}: {', '.join(unknown)}. "
                f"Accepted: {', '.join(sorted(tool.properties))}"
            )
        missing = [key for key in tool.required if key not in arguments]
        if missing:
            raise ToolError(f"missing required argument(s) for {tool.name}: {', '.join(missing)}")
