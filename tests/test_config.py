"""Phase 0 smoke tests: the package imports and its configuration surface holds."""

from __future__ import annotations

import pytest

import codeagent
from codeagent.config import AgentConfig, SandboxConfig, SandboxKind, ToolLimits
from codeagent.errors import CodeAgentError, SandboxError, ToolError


def test_package_exposes_version_and_config():
    assert codeagent.__version__
    assert codeagent.AgentConfig is AgentConfig


def test_defaults_match_the_spec():
    config = AgentConfig()
    # The eight-attempt cap is the requirement, not a tunable default.
    assert config.max_attempts == 8
    assert config.model == "claude-opus-5"
    assert config.effort == "xhigh"
    assert config.sandbox.kind is SandboxKind.AUTO
    assert config.sandbox.network_disabled is True


def test_config_is_frozen():
    config = AgentConfig()
    with pytest.raises(Exception):
        config.max_attempts = 3  # type: ignore[misc]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"max_tool_calls_per_attempt": 0},
        {"max_tokens": 10},
        {"effort": "turbo"},
    ],
)
def test_invalid_config_is_rejected(kwargs):
    with pytest.raises(ValueError):
        AgentConfig(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [{"timeout_seconds": 0}, {"memory_mb": 0}, {"cpus": -1}],
)
def test_invalid_sandbox_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        SandboxConfig(**kwargs)


def test_tool_limits_are_independent_per_config():
    a, b = AgentConfig(), AgentConfig()
    assert a.tools == ToolLimits()
    assert a.tools is not b.tools


def test_live_mode_follows_the_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert AgentConfig().live_mode is False
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert AgentConfig().live_mode is True


def test_error_hierarchy():
    assert issubclass(ToolError, CodeAgentError)
    assert issubclass(SandboxError, CodeAgentError)
