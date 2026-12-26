"""The sandbox contract.

`pytest` runs code the agent just wrote, against a test suite the agent may also have
touched. That is untrusted code by construction, so it never runs in the agent's own
process or environment. A sandbox is anything that can execute a command against the
workspace under a wall-clock, memory, and CPU ceiling, and report back structurally.
"""

from __future__ import annotations

import abc
import time
from dataclasses import dataclass, field
from typing import ClassVar, Mapping, Sequence

from codeagent.config import SandboxConfig
from codeagent.errors import SandboxError
from codeagent.workspace import Workspace

#: Where the workspace appears inside a container. The local backend uses the real
#: host path, so anything comparing paths must go through `Sandbox.workdir`.
CONTAINER_WORKDIR = "/workspace"

#: Environment handed to every command. Deliberately tiny: the host environment on a
#: shared machine carries proxies, licence servers, and API keys that have no business
#: being visible to code the model wrote.
BASE_ENV: Mapping[str, str] = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "PYTHONUNBUFFERED": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
    # Keeps a failing suite from being made "green" by a stale .pyc, and keeps the
    # workspace diff free of cache files.
    "PYTHONHASHSEED": "0",
    # Headless by construction. Without this, matplotlib probes for a GUI backend on
    # every figure — on a machine with no display that turns a plotting-heavy suite
    # (seaborn's is 120 tests) from a couple of minutes into tens of minutes.
    "MPLBACKEND": "Agg",
}


@dataclass(frozen=True)
class SandboxResult:
    """What one command did."""

    command: tuple[str, ...]
    exit_code: int
    stdout: str
    stderr: str
    duration_seconds: float
    timed_out: bool = False
    #: Set when the sandbox itself failed (image missing, daemon gone) rather than the
    #: command failing — the difference between "the fix is wrong" and "we can't tell".
    infrastructure_error: str | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.infrastructure_error

    @property
    def output(self) -> str:
        """stdout and stderr in one blob, which is how pytest output is read."""
        if self.stdout and self.stderr:
            return f"{self.stdout}\n{self.stderr}"
        return self.stdout or self.stderr

    def summary(self) -> str:
        if self.infrastructure_error:
            return f"sandbox error: {self.infrastructure_error}"
        if self.timed_out:
            return f"timed out after {self.duration_seconds:.1f}s"
        return f"exit {self.exit_code} in {self.duration_seconds:.1f}s"


class Sandbox(abc.ABC):
    """Executes commands against a workspace under resource limits."""

    kind: ClassVar[str]

    def __init__(self, workspace: Workspace, config: SandboxConfig | None = None) -> None:
        self.workspace = workspace
        self.config = config or SandboxConfig()
        self._started = False

    # ------------------------------------------------------------------- lifecycle

    def start(self) -> None:
        """Prepare the backend. Idempotent."""
        if not self._started:
            self._start()
            self._started = True

    def cleanup(self) -> None:
        """Tear the backend down. Idempotent, and safe to call after a failed start."""
        if self._started:
            self._started = False
            self._cleanup()

    def __enter__(self) -> Sandbox:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.cleanup()

    def _start(self) -> None:  # pragma: no cover - overridden where there is work to do
        return None

    def _cleanup(self) -> None:  # pragma: no cover - ditto
        return None

    # --------------------------------------------------------------------- running

    @property
    @abc.abstractmethod
    def workdir(self) -> str:
        """The workspace path as commands inside this sandbox see it."""

    def exec(
        self,
        command: Sequence[str],
        *,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
    ) -> SandboxResult:
        """Run one command, always returning a result rather than raising on failure.

        A non-zero exit is data — it is the whole point of this component. Only a
        broken *backend* is reported as an error, via `infrastructure_error`.
        """
        if not command:
            raise SandboxError("command must not be empty")
        command = [str(part) for part in command]

        limit = self.config.timeout_seconds if timeout is None else timeout
        if limit <= 0:
            raise SandboxError("timeout must be positive")

        started = time.monotonic()
        try:
            # Starting the backend is part of "running a command" — a daemon that has
            # gone away must surface as an infrastructure error like any other, not as
            # an exception the agent loop has to special-case.
            self.start()
            return self._exec(command, timeout=limit, env=self._environment(env))
        except SandboxError as exc:
            return SandboxResult(
                command=tuple(command),
                exit_code=-1,
                stdout="",
                stderr=str(exc),
                duration_seconds=time.monotonic() - started,
                infrastructure_error=str(exc),
            )

    @abc.abstractmethod
    def _exec(
        self, command: Sequence[str], *, timeout: float, env: Mapping[str, str]
    ) -> SandboxResult:
        """Backend-specific execution."""

    def _environment(self, extra: Mapping[str, str] | None) -> dict[str, str]:
        env = dict(BASE_ENV)
        env["HOME"] = self.home
        if extra:
            env.update({str(key): str(value) for key, value in extra.items()})
        return env

    @property
    def home(self) -> str:
        """A writable HOME that is not the invoking user's."""
        return "/tmp"

    # ----------------------------------------------------------------------- files

    def read_file(self, relpath: str) -> str:
        """Read a workspace file from the host side.

        Both backends put the workspace on the host filesystem — the container gets it
        as a bind mount — so file access never needs to go through the sandbox.
        """
        target = self.workspace.resolve(relpath)
        if not target.is_file():
            raise SandboxError(f"no such file in workspace: {relpath}")
        return target.read_text(encoding="utf-8", errors="replace")

    def write_file(self, relpath: str, content: str) -> None:
        target = self.workspace.resolve(relpath)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
