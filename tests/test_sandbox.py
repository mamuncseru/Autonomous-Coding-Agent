"""Sandbox backends.

The local backend is exercised for real — it is what runs on this machine. Docker is
driven through a fake `docker` executable that records its argv, so the command lines
the backend emits are asserted exactly without needing a daemon.
"""

from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

import pytest

from codeagent.config import SandboxConfig, SandboxKind
from codeagent.errors import SandboxError
from codeagent.sandbox import (
    DockerSandbox,
    LocalSandbox,
    SandboxResult,
    create_sandbox,
    docker_available,
    network_isolation_available,
)
from codeagent.workspace import Workspace

FAKE_DOCKER = """#!/bin/sh
log="{log}"
{{ for arg in "$@"; do printf '%s\\n' "$arg"; done; printf -- '--END--\\n'; }} >> "$log"
case "$1" in
  info) exit ${{FAKE_DOCKER_INFO_EXIT:-0}} ;;
  run)  printf 'c0ffee1234\\n'; exit ${{FAKE_DOCKER_RUN_EXIT:-0}} ;;
  exec) printf 'fake-stdout\\n'; printf 'fake-stderr\\n' >&2; exit ${{FAKE_DOCKER_EXEC_EXIT:-0}} ;;
esac
exit 0
"""


@pytest.fixture
def fake_docker(tmp_path: Path) -> tuple[str, Path]:
    """A stand-in `docker` binary that logs every invocation's argv."""
    log = tmp_path / "docker.log"
    binary = tmp_path / "fake-docker"
    binary.write_text(FAKE_DOCKER.format(log=log), encoding="utf-8")
    binary.chmod(0o755)
    return str(binary), log


def invocations(log: Path) -> list[list[str]]:
    """Split the fake binary's log back into one argv list per call."""
    if not log.exists():
        return []
    calls: list[list[str]] = []
    current: list[str] = []
    for line in log.read_text(encoding="utf-8").splitlines():
        if line == "--END--":
            calls.append(current)
            current = []
        else:
            current.append(line)
    return calls


# ---------------------------------------------------------------------- local backend


def test_local_runs_a_command_and_reports_the_exit_code(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        ok = sandbox.exec(["sh", "-c", "echo hello"])
        bad = sandbox.exec(["sh", "-c", "echo oops >&2; exit 3"])

    assert ok.ok is True
    assert ok.stdout.strip() == "hello"
    assert bad.ok is False
    assert bad.exit_code == 3
    assert "oops" in bad.stderr
    assert "exit 3" in bad.summary()


def test_local_runs_in_the_workspace_root(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["sh", "-c", "pwd; ls"])

    assert str(workspace.root) in result.stdout
    assert "calc" in result.stdout


def test_local_does_not_leak_the_host_environment(workspace: Workspace, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "hunter2")

    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["sh", "-c", "echo [${SECRET_TOKEN:-unset}]"])

    assert "[unset]" in result.stdout


def test_local_uses_a_throwaway_home(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        home_dir = sandbox.home
        result = sandbox.exec(["sh", "-c", "echo $HOME"])

    assert result.stdout.strip() == home_dir
    assert home_dir != os.path.expanduser("~")
    # The temporary HOME is removed on cleanup rather than accumulating per run.
    assert not Path(home_dir).exists()


def test_local_extra_environment_is_merged(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["sh", "-c", "echo $EXTRA"], env={"EXTRA": "value"})

    assert result.stdout.strip() == "value"


def test_local_kills_a_command_that_overruns_its_timeout(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["sh", "-c", "sleep 30"], timeout=1)

    assert result.timed_out is True
    assert result.ok is False
    assert result.exit_code == 124
    assert result.duration_seconds < 15
    assert "timed out" in result.summary()


def test_local_kills_the_whole_process_group(workspace: Workspace):
    """A test that forks children must not leave them running after the kill."""
    marker = workspace.root / "child-alive.txt"
    script = f"sh -c 'sleep 20; echo x > {marker}' & sleep 30"

    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["sh", "-c", script], timeout=1)

    assert result.timed_out is True
    assert not marker.exists()


def test_local_enforces_the_memory_ceiling(workspace: Workspace):
    config = SandboxConfig(kind=SandboxKind.LOCAL, memory_mb=128)
    program = "x = bytearray(400 * 1024 * 1024); print(len(x))"

    with LocalSandbox(workspace, config) as sandbox:
        result = sandbox.exec(["python", "-c", program], timeout=60)

    assert result.ok is False
    assert "MemoryError" in result.output or result.exit_code != 0


def test_local_rewrites_python_to_the_sandbox_interpreter(workspace: Workspace):
    with LocalSandbox(workspace, python_executable=sys.executable) as sandbox:
        result = sandbox.exec(["python", "-c", "import sys; print(sys.executable)"])

    assert result.stdout.strip() == sys.executable


def test_local_reports_a_missing_executable_as_infrastructure_error(workspace: Workspace):
    """A missing interpreter is a broken environment, not a failing test suite.

    Worth pinning: with network isolation on, `unshare` swallows the exec failure and
    reports a plain exit 127, which is exactly what a test suite could also return.
    """
    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["definitely-not-a-real-binary"])

    assert result.ok is False
    assert result.infrastructure_error is not None
    assert "command not found" in result.infrastructure_error
    assert "sandbox error" in result.summary()


def test_local_rejects_a_workspace_file_that_is_not_executable(workspace: Workspace):
    (workspace.root / "script.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")

    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["./script.sh"])

    assert result.infrastructure_error is not None
    assert "not an executable file" in result.infrastructure_error


def test_local_runs_an_executable_script_from_the_workspace(workspace: Workspace):
    script = workspace.root / "script.sh"
    script.write_text("#!/bin/sh\necho from-script\n", encoding="utf-8")
    script.chmod(0o755)

    with LocalSandbox(workspace) as sandbox:
        result = sandbox.exec(["./script.sh"])

    assert result.stdout.strip() == "from-script"


@pytest.mark.skipif(
    not network_isolation_available(), reason="unprivileged network namespaces unavailable"
)
def test_local_takes_the_network_away(workspace: Workspace):
    program = textwrap.dedent(
        """
        import socket
        s = socket.socket()
        s.settimeout(3)
        try:
            s.connect(("1.1.1.1", 80))
        except OSError as exc:
            print("blocked:", type(exc).__name__)
        else:
            print("connected")
        """
    )

    with LocalSandbox(workspace) as sandbox:
        assert sandbox.network_isolated is True
        result = sandbox.exec(["python", "-c", program], timeout=30)

    assert "blocked" in result.stdout
    assert "connected" not in result.stdout


def test_local_reports_honestly_when_it_cannot_isolate_the_network(workspace: Workspace):
    config = SandboxConfig(kind=SandboxKind.LOCAL, network_disabled=False)

    with LocalSandbox(workspace, config) as sandbox:
        assert sandbox.network_isolated is False


# --------------------------------------------------------------------- docker backend


def test_docker_start_emits_the_expected_run_command(workspace: Workspace, fake_docker):
    binary, log = fake_docker
    config = SandboxConfig(kind=SandboxKind.DOCKER, image="python:3.11-slim", memory_mb=2048, cpus=1.5)

    sandbox = DockerSandbox(workspace, config, docker_binary=binary)
    sandbox.start()

    argv = invocations(log)[0]
    assert argv[:3] == ["run", "--detach", "--rm"]
    assert "--init" in argv
    assert argv[-3:] == ["python:3.11-slim", "sleep", "infinity"]
    assert ["--volume", f"{workspace.root}:/workspace"] == _pair(argv, "--volume")
    assert ["--workdir", "/workspace"] == _pair(argv, "--workdir")
    assert ["--memory", "2048m"] == _pair(argv, "--memory")
    assert ["--memory-swap", "2048m"] == _pair(argv, "--memory-swap")
    assert ["--cpus", "1.5"] == _pair(argv, "--cpus")
    assert ["--network", "none"] == _pair(argv, "--network")
    assert ["--user", f"{os.getuid()}:{os.getgid()}"] == _pair(argv, "--user")
    assert sandbox.container_id == "c0ffee1234"


def test_docker_respects_configuration_that_relaxes_isolation(workspace: Workspace, fake_docker):
    binary, log = fake_docker
    config = SandboxConfig(
        kind=SandboxKind.DOCKER, network_disabled=False, run_as_current_user=False
    )

    DockerSandbox(workspace, config, docker_binary=binary).start()

    argv = invocations(log)[0]
    assert "--network" not in argv
    assert "--user" not in argv


def test_docker_exec_runs_inside_the_container_under_a_timeout(workspace: Workspace, fake_docker):
    binary, log = fake_docker
    config = SandboxConfig(kind=SandboxKind.DOCKER)

    with DockerSandbox(workspace, config, docker_binary=binary) as sandbox:
        result = sandbox.exec(["pytest", "-q"], timeout=90)

    argv = invocations(log)[1]
    assert argv[0] == "exec"
    assert ["--workdir", "/workspace"] == _pair(argv, "--workdir")
    assert argv[-6:] == ["c0ffee1234", "timeout", "--signal=KILL", "90", "pytest", "-q"]
    assert "--env" in argv
    assert "PYTHONDONTWRITEBYTECODE=1" in argv
    assert result.stdout.strip() == "fake-stdout"
    assert result.stderr.strip() == "fake-stderr"
    assert result.exit_code == 0


def test_docker_maps_the_timeout_exit_code_to_timed_out(workspace: Workspace, fake_docker, monkeypatch):
    binary, _ = fake_docker
    monkeypatch.setenv("FAKE_DOCKER_EXEC_EXIT", "124")

    with DockerSandbox(workspace, SandboxConfig(), docker_binary=binary) as sandbox:
        result = sandbox.exec(["pytest"], timeout=5)

    assert result.timed_out is True
    assert result.ok is False


def test_docker_cleanup_removes_the_container(workspace: Workspace, fake_docker):
    binary, log = fake_docker

    sandbox = DockerSandbox(workspace, SandboxConfig(), docker_binary=binary)
    sandbox.start()
    sandbox.cleanup()
    sandbox.cleanup()  # idempotent

    removals = [argv for argv in invocations(log) if argv[0] == "rm"]
    assert removals == [["rm", "--force", "c0ffee1234"]]


def test_docker_start_failure_becomes_an_infrastructure_error(
    workspace: Workspace, fake_docker, monkeypatch
):
    binary, _ = fake_docker
    monkeypatch.setenv("FAKE_DOCKER_RUN_EXIT", "1")

    sandbox = DockerSandbox(workspace, SandboxConfig(), docker_binary=binary)
    result = sandbox.exec(["pytest"])

    assert result.ok is False
    assert result.infrastructure_error is not None
    assert "could not start container" in result.infrastructure_error


def test_docker_available_is_false_without_a_daemon():
    assert docker_available("definitely-not-docker") is False


def test_docker_available_follows_the_probe_exit_code(fake_docker, monkeypatch):
    binary, _ = fake_docker
    assert docker_available(binary) is True

    monkeypatch.setenv("FAKE_DOCKER_INFO_EXIT", "1")
    assert docker_available(binary) is False


# ---------------------------------------------------------------------------- factory


def test_create_sandbox_honours_an_explicit_local_choice(workspace: Workspace):
    sandbox = create_sandbox(workspace, SandboxConfig(kind=SandboxKind.LOCAL))

    assert isinstance(sandbox, LocalSandbox)


def test_create_sandbox_refuses_to_fake_docker_when_docker_was_requested(workspace: Workspace):
    config = SandboxConfig(kind=SandboxKind.DOCKER)

    with pytest.raises(SandboxError, match="no Docker daemon"):
        create_sandbox(workspace, config, docker_binary="definitely-not-docker")


def test_create_sandbox_uses_docker_when_asked_and_available(workspace: Workspace, fake_docker):
    binary, _ = fake_docker

    sandbox = create_sandbox(
        workspace, SandboxConfig(kind=SandboxKind.DOCKER), docker_binary=binary
    )

    assert isinstance(sandbox, DockerSandbox)


def test_auto_prefers_docker_and_falls_back_to_local(workspace: Workspace, fake_docker):
    binary, _ = fake_docker

    with_docker = create_sandbox(workspace, SandboxConfig(), docker_binary=binary)
    without_docker = create_sandbox(workspace, SandboxConfig(), docker_binary="not-docker")

    assert isinstance(with_docker, DockerSandbox)
    assert isinstance(without_docker, LocalSandbox)


# ----------------------------------------------------------------------------- shared


def test_empty_command_is_rejected(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        with pytest.raises(SandboxError, match="must not be empty"):
            sandbox.exec([])


def test_non_positive_timeout_is_rejected(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        with pytest.raises(SandboxError, match="timeout must be positive"):
            sandbox.exec(["true"], timeout=0)


def test_sandbox_file_access_goes_through_the_workspace(workspace: Workspace):
    with LocalSandbox(workspace) as sandbox:
        sandbox.write_file("notes/scratch.txt", "content\n")

        assert sandbox.read_file("notes/scratch.txt") == "content\n"
        with pytest.raises(SandboxError, match="no such file"):
            sandbox.read_file("notes/missing.txt")


def test_result_output_joins_both_streams():
    result = SandboxResult(("x",), 0, "out", "err", 0.1)

    assert result.output == "out\nerr"
    assert SandboxResult(("x",), 0, "out", "", 0.1).output == "out"


def _pair(argv: list[str], flag: str) -> list[str]:
    """The flag and the value that follows it, for readable assertions."""
    index = argv.index(flag)
    return argv[index : index + 2]
