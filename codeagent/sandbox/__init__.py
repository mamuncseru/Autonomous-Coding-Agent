"""Sandboxed command execution, with a backend chosen at runtime."""

from __future__ import annotations

from codeagent.config import SandboxConfig, SandboxKind
from codeagent.errors import SandboxError
from codeagent.sandbox.base import BASE_ENV, CONTAINER_WORKDIR, Sandbox, SandboxResult
from codeagent.sandbox.docker import DockerSandbox, docker_available
from codeagent.sandbox.local import LocalSandbox, network_isolation_available
from codeagent.workspace import Workspace

__all__ = [
    "BASE_ENV",
    "CONTAINER_WORKDIR",
    "DockerSandbox",
    "LocalSandbox",
    "Sandbox",
    "SandboxResult",
    "create_sandbox",
    "docker_available",
    "network_isolation_available",
]


def create_sandbox(
    workspace: Workspace,
    config: SandboxConfig | None = None,
    *,
    docker_binary: str = "docker",
    **kwargs,
) -> Sandbox:
    """Build the sandbox the config asks for.

    `AUTO` prefers Docker and falls back to the local backend, so the same command line
    works on a laptop with Docker Desktop and on a shared host without it. `DOCKER`
    fails loudly instead of falling back — if you asked for the container, silently
    running the tests on the host is the wrong answer.
    """
    config = config or SandboxConfig()

    if config.kind is SandboxKind.DOCKER:
        if not docker_available(docker_binary):
            raise SandboxError(
                "sandbox kind is 'docker' but no Docker daemon is reachable. "
                "Start Docker, or use --sandbox auto to fall back to the local backend."
            )
        return DockerSandbox(workspace, config, docker_binary=docker_binary)

    if config.kind is SandboxKind.LOCAL:
        return LocalSandbox(workspace, config, **kwargs)

    if docker_available(docker_binary):
        return DockerSandbox(workspace, config, docker_binary=docker_binary)
    return LocalSandbox(workspace, config, **kwargs)
