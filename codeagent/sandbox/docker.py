"""Docker backend: the specified path for running tests the agent wrote.

One long-lived container per run rather than one per command, because a SWE-bench
instance installs its dependencies once (`pip install -e .`) and every later `pytest`
has to see them. The workspace is a bind mount, so edits made by the tools are visible
inside the container immediately and test artifacts land back on the host.
"""

from __future__ import annotations

import os
import subprocess
import time
from typing import Mapping, Sequence

from codeagent.errors import SandboxError
from codeagent.sandbox.base import CONTAINER_WORKDIR, Sandbox, SandboxResult

#: How long to wait for the daemon when probing availability.
PROBE_TIMEOUT_SECONDS = 15

#: Head-room on the host-side timeout. The in-container `timeout` is the primary kill
#: — it stops the test process without disturbing the container — and this is only the
#: backstop for a `docker exec` that itself wedges.
HOST_TIMEOUT_SLACK_SECONDS = 30

#: `timeout(1)` reports a SIGKILLed child as 137, and its own expiry as 124.
TIMEOUT_EXIT_CODES = frozenset({124, 137})


def docker_available(binary: str = "docker") -> bool:
    """Whether a Docker daemon is actually reachable, not just whether the CLI exists."""
    try:
        probe = subprocess.run(
            [binary, "info"],
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0


class DockerSandbox(Sandbox):
    """Runs commands inside a container with the workspace bind-mounted."""

    kind = "docker"

    def __init__(self, workspace, config=None, *, docker_binary: str = "docker") -> None:
        super().__init__(workspace, config)
        self.docker_binary = docker_binary
        self.container_id: str | None = None

    @property
    def workdir(self) -> str:
        return CONTAINER_WORKDIR

    # ------------------------------------------------------------------- lifecycle

    def _start(self) -> None:
        argv = [
            self.docker_binary,
            "run",
            "--detach",
            "--rm",
            # PID 1 that reaps zombies, so a test suite spawning subprocesses does not
            # slowly fill the container's process table.
            "--init",
            "--workdir",
            CONTAINER_WORKDIR,
            "--volume",
            f"{self.workspace.root}:{CONTAINER_WORKDIR}",
            "--memory",
            f"{self.config.memory_mb}m",
            # Without this, the container can swap past the memory ceiling instead of
            # being OOM-killed, and a runaway test takes the host's swap with it.
            "--memory-swap",
            f"{self.config.memory_mb}m",
            "--cpus",
            str(self.config.cpus),
        ]
        if self.config.network_disabled:
            argv += ["--network", "none"]
        if self.config.run_as_current_user:
            # Files written by the tests land in the bind mount; as root they would be
            # left undeletable by the user who started the run.
            argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
        argv += [self.config.image, "sleep", "infinity"]

        result = self._run_docker(argv, timeout=120)
        if result.returncode != 0:
            raise SandboxError(
                f"could not start container from {self.config.image!r}: "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        self.container_id = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
        if not self.container_id:
            raise SandboxError("docker run returned no container id")

    def _cleanup(self) -> None:
        if self.container_id:
            self._run_docker(
                [self.docker_binary, "rm", "--force", self.container_id],
                timeout=60,
            )
            self.container_id = None

    # --------------------------------------------------------------------- running

    def _exec(
        self, command: Sequence[str], *, timeout: float, env: Mapping[str, str]
    ) -> SandboxResult:
        if not self.container_id:
            raise SandboxError("sandbox container is not running")

        argv = [self.docker_binary, "exec", "--workdir", CONTAINER_WORKDIR]
        for key, value in sorted(env.items()):
            argv += ["--env", f"{key}={value}"]
        argv += [
            self.container_id,
            "timeout",
            "--signal=KILL",
            str(int(timeout)),
            *command,
        ]

        started = time.monotonic()
        result = self._run_docker(argv, timeout=timeout + HOST_TIMEOUT_SLACK_SECONDS)
        duration = time.monotonic() - started

        if result.returncode is None:  # host-side timeout; the exec never came back
            return SandboxResult(
                command=tuple(command),
                exit_code=124,
                stdout=result.stdout,
                stderr=result.stderr,
                duration_seconds=duration,
                timed_out=True,
            )

        return SandboxResult(
            command=tuple(command),
            exit_code=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            duration_seconds=duration,
            timed_out=result.returncode in TIMEOUT_EXIT_CODES,
        )

    def _run_docker(self, argv: list[str], *, timeout: float):
        """Run a docker CLI command, normalising a host-side timeout into returncode None."""
        try:
            return subprocess.run(
                argv,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            return subprocess.CompletedProcess(
                argv,
                returncode=None,  # type: ignore[arg-type]
                stdout=_as_text(exc.stdout),
                stderr=_as_text(exc.stderr),
            )
        except OSError as exc:
            raise SandboxError(f"could not run {self.docker_binary!r}: {exc}") from None


def _as_text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
