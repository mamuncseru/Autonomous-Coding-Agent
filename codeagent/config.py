"""Every knob the agent has, in one place.

Defaults are chosen for the real task (fixing a bug in a real repository), not for
the tests — the tests override what they need. Anything a later phase has to tune
lives here rather than being threaded through call signatures.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum

# `claude-opus-5` reaches for tools freely and verifies its own work, which is what
# this loop wants. Thinking is on by default on this model; we set it explicitly so
# the request is self-documenting, and `xhigh` effort is the recommended setting for
# coding and agentic work.
DEFAULT_MODEL = "claude-opus-5"
DEFAULT_EFFORT = "xhigh"

# The pytest image used by the Docker backend. Overridden per SWE-bench instance in
# Phase 6, since those repositories pin their own Python versions.
DEFAULT_DOCKER_IMAGE = "python:3.11-slim"


class SandboxKind(str, Enum):
    """Which backend actually executes `pytest`.

    `AUTO` probes for a working Docker daemon and falls back to `LOCAL`, so the same
    command works on a machine with Docker and on one without.
    """

    AUTO = "auto"
    DOCKER = "docker"
    LOCAL = "local"


@dataclass(frozen=True)
class SandboxConfig:
    """Resource limits applied to every test run.

    The agent writes the code that runs in here, so these are enforcement, not
    politeness: a fix that accidentally recurses forever must not take the host with
    it, and a test suite must not be able to reach the network to fetch a "fix".
    """

    kind: SandboxKind = SandboxKind.AUTO
    image: str = DEFAULT_DOCKER_IMAGE
    #: Wall-clock ceiling for a single command. A hung test is a failed attempt.
    timeout_seconds: float = 600.0
    memory_mb: int = 4096
    cpus: float = 2.0
    #: Docker only; the local backend cannot take the network away from a process
    #: it does not own, which is documented in the README's threat model.
    network_disabled: bool = True
    #: Run as the invoking user inside the container so files written by the tests
    #: are not left root-owned in the bind-mounted workspace.
    run_as_current_user: bool = True

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.memory_mb <= 0:
            raise ValueError("memory_mb must be positive")
        if self.cpus <= 0:
            raise ValueError("cpus must be positive")


@dataclass(frozen=True)
class ToolLimits:
    """Caps on what a single tool result may return.

    Every one of these exists because the alternative is a tool result that eats the
    context window: a `grep` for `def ` across django, or a `read_file` on a 40k-line
    generated module.
    """

    max_read_lines: int = 400
    max_grep_matches: int = 100
    max_list_entries: int = 200
    #: Applied last, to whatever the tool produced, so no single result can blow past
    #: this regardless of which limit above failed to bite.
    max_result_chars: int = 20_000


@dataclass(frozen=True)
class AgentConfig:
    """Top-level configuration for one agent run."""

    model: str = DEFAULT_MODEL
    effort: str = DEFAULT_EFFORT
    #: Caps thinking *and* response text together on this model, so it needs room for
    #: both. Requests are streamed, which is what makes a budget this large safe.
    max_tokens: int = 32_000
    #: The hard iteration cap from the spec: eight edit-test-read-failures rounds.
    max_attempts: int = 8
    #: Cap on tool calls inside a single attempt, so one attempt cannot spend the
    #: whole budget exploring without ever running the tests.
    max_tool_calls_per_attempt: int = 60
    tools: ToolLimits = field(default_factory=ToolLimits)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    #: Where run artifacts (events.jsonl, transcript.md, summary.json) are written.
    runs_dir: str = "runs"

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.max_tool_calls_per_attempt < 1:
            raise ValueError("max_tool_calls_per_attempt must be at least 1")
        if self.max_tokens < 1024:
            raise ValueError("max_tokens must leave room for thinking and an answer")
        if self.effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ValueError(f"unknown effort level: {self.effort!r}")

    @property
    def live_mode(self) -> bool:
        """Whether a real Anthropic call is possible in this environment."""
        return bool(os.environ.get("ANTHROPIC_API_KEY"))
