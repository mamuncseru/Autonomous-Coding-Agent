"""Turning an instance into something the agent can work on.

Two steps: get the repository at exactly the base commit, and build an environment its
tests can run in. The checkout is a single-commit shallow fetch — the history is not
needed and cloning all of matplotlib to fix one function would be minutes per instance.

Note on trust: `pip install -e .` executes the repository's own build code. Under the
Docker backend that happens inside the container. Under the local backend it happens on
the host, which is the documented cost of running without a daemon — the *agent's* code
is still sandboxed, but the benchmark's setup is not.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from codeagent.bench.dataset import Instance
from codeagent.bench.specs import EnvironmentSpec, install_environment, spec_for
from codeagent.errors import BenchmarkError

DEFAULT_BASE_PYTHON = "python3.11"
CLONE_TIMEOUT_SECONDS = 900.0


@dataclass
class PreparedInstance:
    """A checked-out instance with a working environment, or the reason there isn't one."""

    instance: Instance
    repo_dir: Path
    python_executable: str = ""
    ok: bool = False
    error: str = ""
    seconds: float = 0.0
    log: list[str] = field(default_factory=list, repr=False)

    def record(self, step: str, result: subprocess.CompletedProcess[str]) -> None:
        self.log.append(
            f"$ {step}\n  exit {result.returncode}\n"
            + (result.stderr or result.stdout or "").strip()[-2000:]
        )


def _run(
    command: list[str],
    *,
    cwd: Path | None = None,
    timeout: float = 600.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=None if cwd is None else str(cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            env=None if env is None else {**os.environ, **env},
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, returncode=124, stdout="", stderr="timed out")
    except OSError as exc:
        return subprocess.CompletedProcess(command, returncode=127, stdout="", stderr=str(exc))


def fetch_repo(instance: Instance, dest: Path, *, timeout: float = CLONE_TIMEOUT_SECONDS) -> None:
    """Put `instance.repo` at `instance.base_commit` into `dest`.

    A depth-1 fetch of one SHA rather than a clone: GitHub serves it directly, and it is
    the difference between a fraction of a second and several minutes on a large repo.
    """
    dest.mkdir(parents=True, exist_ok=True)
    if not (dest / ".git").exists():
        init = _run(["git", "init", "-q"], cwd=dest)
        if init.returncode != 0:
            raise BenchmarkError(f"git init failed: {init.stderr.strip()}")
        _run(["git", "remote", "add", "origin", instance.clone_url], cwd=dest)

    fetch = _run(
        ["git", "fetch", "--depth", "1", "-q", "origin", instance.base_commit],
        cwd=dest,
        timeout=timeout,
    )
    if fetch.returncode != 0:
        raise BenchmarkError(
            f"could not fetch {instance.repo}@{instance.base_commit[:10]}: {fetch.stderr.strip()}"
        )

    checkout = _run(["git", "checkout", "-q", "-f", instance.base_commit], cwd=dest)
    if checkout.returncode != 0:
        raise BenchmarkError(f"could not check out base commit: {checkout.stderr.strip()}")


def build_environment(
    prepared: PreparedInstance,
    spec: EnvironmentSpec,
    *,
    base_python: str = DEFAULT_BASE_PYTHON,
) -> None:
    """Create a virtualenv for this instance and install the project into it."""
    venv_dir = prepared.repo_dir.parent / "venv"
    interpreter = shutil.which(base_python) or sys.executable

    if not (venv_dir / "bin" / "python").exists():
        created = _run([interpreter, "-m", "venv", str(venv_dir)], timeout=300)
        prepared.record(f"venv ({base_python})", created)
        if created.returncode != 0:
            raise BenchmarkError(f"could not create virtualenv: {created.stderr.strip()}")

    python = str(venv_dir / "bin" / "python")
    steps: list[tuple[str, list[str]]] = [
        ("upgrade pip", [python, "-m", "pip", "-q", "install", "--upgrade", "pip", "setuptools", "wheel"]),
    ]
    for name in spec.existing_requirement_files(prepared.repo_dir):
        steps.append((f"requirements {name}", [python, "-m", "pip", "-q", "install", "-r", name]))
    steps.append(("install project", [python, "-m", "pip", "-q", "install", *spec.install]))
    # Pins go last so they override whatever the project's own metadata resolved to.
    if spec.packages():
        steps.append(("pins", [python, "-m", "pip", "-q", "install", *spec.packages()]))

    install_env = install_environment(prepared.instance)
    for name, command in steps:
        result = _run(
            command, cwd=prepared.repo_dir, timeout=spec.install_timeout, env=install_env
        )
        prepared.record(name, result)
        if result.returncode != 0 and name != "upgrade pip":
            raise BenchmarkError(f"environment setup failed at '{name}': {result.stderr.strip()[-400:]}")

    prepared.python_executable = python


def import_check(prepared: PreparedInstance, module: str) -> subprocess.CompletedProcess[str]:
    """Confirm the project actually imports before blaming the agent for a red suite."""
    result = _run(
        [prepared.python_executable, "-c", f"import {module}"],
        cwd=prepared.repo_dir,
        timeout=120,
    )
    prepared.record(f"import {module}", result)
    return result


def prepare_instance(
    instance: Instance,
    root: Path | str,
    *,
    base_python: str = DEFAULT_BASE_PYTHON,
) -> PreparedInstance:
    """Fetch and install one instance. Never raises — failure is a reported outcome.

    An instance whose dependencies no longer resolve is an *environment* failure, and
    the results table keeps those separate from the agent failing to fix a bug.
    """
    started = time.monotonic()
    root = Path(root)
    repo_dir = root / "repo"
    prepared = PreparedInstance(instance=instance, repo_dir=repo_dir)

    try:
        fetch_repo(instance, repo_dir)
        build_environment(prepared, spec_for(instance), base_python=base_python)
        prepared.ok = True
    except BenchmarkError as exc:
        prepared.error = str(exc)
    finally:
        prepared.seconds = time.monotonic() - started

    return prepared
