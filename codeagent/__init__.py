"""An autonomous coding agent that fixes issues and proves it by running the tests.

The agent takes a repository and an issue description, explores the code with real
tools, edits files, runs pytest inside a sandbox, reads the failures, and iterates.
Every step is logged so a run can be replayed and audited afterwards.
"""

from codeagent.agent import AgentResult, Attempt, CodingAgent, StopReason
from codeagent.config import AgentConfig, SandboxKind
from codeagent.errors import CodeAgentError, ModelError, SandboxError, ToolError, WorkspaceError
from codeagent.model import AnthropicClient, ModelClient, ScriptedClient, ScriptedResponse, Usage
from codeagent.workspace import Workspace

__version__ = "0.1.0"

__all__ = [
    "AgentConfig",
    "AgentResult",
    "AnthropicClient",
    "Attempt",
    "CodeAgentError",
    "CodingAgent",
    "ModelClient",
    "ModelError",
    "SandboxError",
    "SandboxKind",
    "ScriptedClient",
    "ScriptedResponse",
    "StopReason",
    "ToolError",
    "Usage",
    "Workspace",
    "WorkspaceError",
    "__version__",
]
