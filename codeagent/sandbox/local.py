"""Subprocess backend: what runs when there is no Docker daemon.

It is not a container, and the README says so plainly. What it does give is the four
things that actually matter for running a test suite written by a model: a wall-clock
kill, an address-space ceiling, a CPU ceiling, and — where the kernel allows
unprivileged user namespaces — a real empty network namespace, so a "fix" cannot
quietly download its way to green.
"""

from __future__ import annotations

import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Mapping, Sequence

from codeagent.errors import SandboxError
from codeagent.sandbox.base import Sandbox, SandboxResult

#: Interpreter names a command may start with; rewritten to the sandbox's interpreter
#: so `pytest` runs against the environment we prepared, not whatever `python` means
#: on the host's PATH.
PYTHON_ALIASES = frozenset({"python", "python3", "python3.11"})

#: Extra head-room over the wall-clock limit before the CPU rlimit fires. The
#: wall-clock kill is the one we want to hit — it produces a clean "timed out"
#: instead of SIGXCPU noise — so the CPU limit is only a backstop for a process that
#: ignores its process group being killed.
CPU_LIMIT_SLACK_SECONDS = 30


def network_isolation_available() -> bool:
    """Whether `unshare -rn` works for this user, probed once per process."""
    global _NETNS_SUPPORTED
    if _NETNS_SUPPORTED is None:
        if shutil.which("unshare") is None:
            _NETNS_SUPPORTED = False
        else:
            try:
                probe = subprocess.run(
                    ["unshare", "--map-root-user", "--net", "true"],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                _NETNS_SUPPORTED = probe.returncode == 0
            except (OSError, subprocess.SubprocessError):
                _NETNS_SUPPORTED = False
    return _NETNS_SUPPORTED


_NETNS_SUPPORTED: bool | None = None


class LocalSandbox(Sandbox):
    """Runs commands in a resource-limited subprocess rooted at the workspace."""

    kind = "local"

    def __init__(
        self,
        workspace,
        config=None,
        *,
        python_executable: str | None = None,
    ) -> None:
        super().__init__(workspace, config)
        self.python_executable = python_executable or sys.executable
        self._home_dir: tempfile.TemporaryDirectory[str] | None = None
        self._isolate_network = False

    # ------------------------------------------------------------------- lifecycle

    def _start(self) -> None:
        # A throwaway HOME keeps pip/pytest caches and any stray dotfile writes out of
        # the real one, and out of the workspace diff.
        self._home_dir = tempfile.TemporaryDirectory(prefix="codeagent-home-")
        self._isolate_network = self.config.network_disabled and network_isolation_available()

    def _cleanup(self) -> None:
        if self._home_dir is not None:
            self._home_dir.cleanup()
            self._home_dir = None

    @property
    def home(self) -> str:
        return self._home_dir.name if self._home_dir else tempfile.gettempdir()

    @property
    def workdir(self) -> str:
        return str(self.workspace.root)

    @property
    def network_isolated(self) -> bool:
        """Whether commands actually run without a network. False is a real answer."""
        return self._isolate_network

    # --------------------------------------------------------------------- running

    def _exec(
        self, command: Sequence[str], *, timeout: float, env: Mapping[str, str]
    ) -> SandboxResult:
        program = command[0]
        if program in PYTHON_ALIASES:
            program = self.python_executable
        # Checked before launching, and against the real program rather than the
        # `unshare` wrapper: once wrapped, a missing executable comes back as a plain
        # exit 127, which is indistinguishable from a test suite that genuinely exited
        # 127. The loop needs those kept apart.
        self._require_executable(program, env)

        argv = [program, *command[1:]]
        if self._isolate_network:
            argv = ["unshare", "--map-root-user", "--net", *argv]

        started = time.monotonic()
        try:
            process = subprocess.Popen(
                argv,
                cwd=str(self.workspace.root),
                env=dict(env),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                # Its own session, so a runaway test that forks children can be killed
                # as a group rather than leaving orphans behind.
                start_new_session=True,
                preexec_fn=self._apply_limits(timeout),  # noqa: PLW1509 - intentional
            )
        except (OSError, ValueError) as exc:
            raise SandboxError(f"could not start command {argv[0]!r}: {exc}") from None

        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_process_group(process)
            stdout, stderr = process.communicate()

        return SandboxResult(
            command=tuple(command),
            exit_code=process.returncode if not timed_out else 124,
            stdout=stdout or "",
            stderr=stderr or "",
            duration_seconds=time.monotonic() - started,
            timed_out=timed_out,
        )

    def _require_executable(self, program: str, env: Mapping[str, str]) -> None:
        """Raise unless `program` is something we can actually exec.

        Resolution uses the sandbox's own PATH, not the host's, so this agrees with
        what the child process will see.
        """
        if os.sep in program:
            candidate = Path(program)
            if not candidate.is_absolute():
                candidate = self.workspace.root / candidate
            if not (candidate.is_file() and os.access(candidate, os.X_OK)):
                raise SandboxError(f"not an executable file: {program}")
            return
        if shutil.which(program, path=env.get("PATH")) is None:
            raise SandboxError(f"command not found in the sandbox: {program}")

    def _apply_limits(self, timeout: float):
        """Build the child-side hook that installs rlimits before exec."""
        memory_bytes = self.config.memory_mb * 1024 * 1024
        cpu_seconds = int(timeout) + CPU_LIMIT_SLACK_SECONDS

        def preexec() -> None:  # pragma: no cover - runs in the forked child
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
            resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
            # A crashing test suite should not litter the workspace with core dumps.
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

        return preexec

    @staticmethod
    def _kill_process_group(process: subprocess.Popen[str]) -> None:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # pragma: no cover - already gone
            process.kill()

    # ----------------------------------------------------------------- convenience

    def python_available(self) -> bool:
        """Whether this sandbox's interpreter exists — checked before a test run."""
        return Path(self.python_executable).exists() or shutil.which(self.python_executable)
