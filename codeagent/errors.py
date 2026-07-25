"""Exception hierarchy.

Everything the agent raises deliberately descends from `CodeAgentError`, so the
run loop can distinguish "our code decided this is a problem" from a genuine bug
in the agent itself and let the latter crash the run.
"""

from __future__ import annotations


class CodeAgentError(Exception):
    """Base class for every error this package raises on purpose."""


class WorkspaceError(CodeAgentError):
    """The workspace could not be prepared, or a path escaped its root."""


class ToolError(CodeAgentError):
    """A tool call failed in a way the model is expected to see and recover from.

    These are turned into `tool_result` blocks with `is_error=True` rather than
    aborting the attempt — a bad `grep` pattern is feedback, not a crash.
    """


class SandboxError(CodeAgentError):
    """The sandbox could not be created, or died in a way we cannot attribute."""


class ModelError(CodeAgentError):
    """The model client failed or returned something the loop cannot use."""


class BenchmarkError(CodeAgentError):
    """An evaluation instance could not be loaded or prepared."""
