"""An autonomous coding agent that fixes issues and proves it by running the tests.

The agent takes a repository and an issue description, explores the code with real
tools, edits files, runs pytest inside a sandbox, reads the failures, and iterates.
Every step is logged so a run can be replayed and audited afterwards.
"""

from codeagent.config import AgentConfig, SandboxKind
from codeagent.errors import CodeAgentError, SandboxError, ToolError, WorkspaceError

__version__ = "0.1.0"

__all__ = [
    "AgentConfig",
    "SandboxKind",
    "CodeAgentError",
    "SandboxError",
    "ToolError",
    "WorkspaceError",
    "__version__",
]
