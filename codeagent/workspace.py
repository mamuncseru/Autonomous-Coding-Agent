"""The repository copy the agent is allowed to mutate.

Two jobs. First, containment: every path the model supplies is resolved and then
checked against the workspace root, so `..`, symlinks pointing outward, and absolute
paths are all rejected by the same check. Second, undo: the workspace is git-backed,
so at any point we can ask "what has the agent changed?" (a unified diff) and "put it
back" (revert to the baseline commit) without tracking edits ourselves.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from codeagent.errors import WorkspaceError

#: Directories never copied into a workspace and never searched. Copying `.git` is
#: excluded deliberately — a workspace gets its own baseline history, and cloning
#: django's object store to fix a one-line bug is pure waste.
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".venv",
        "venv",
        "node_modules",
        ".eggs",
        ".idea",
        ".vscode",
    }
)

_BASELINE_MESSAGE = "codeagent baseline"

# Committing needs an identity, and the machine running this may not have one
# configured. These are passed per-command rather than written to the repo config.
_GIT_IDENTITY = (
    "-c",
    "user.name=codeagent",
    "-c",
    "user.email=codeagent@localhost",
    "-c",
    "commit.gpgsign=false",
)


class Workspace:
    """A git-backed working copy rooted at `root`."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise WorkspaceError(f"workspace root is not a directory: {self.root}")
        self._ensure_baseline()

    # ------------------------------------------------------------------ construction

    @classmethod
    def create(cls, source: Path | str, dest: Path | str) -> Workspace:
        """Copy `source` into `dest` and turn the copy into a workspace.

        The original repository is never touched — the agent only ever edits the copy,
        which is what makes an 8-attempt loop safe to run against someone's checkout.
        """
        source = Path(source).resolve()
        dest = Path(dest)
        if not source.is_dir():
            raise WorkspaceError(f"source repository is not a directory: {source}")
        if dest.exists() and any(dest.iterdir()):
            raise WorkspaceError(f"destination already exists and is not empty: {dest}")

        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            source,
            dest,
            symlinks=True,
            ignore=shutil.ignore_patterns(*EXCLUDED_DIRS),
            dirs_exist_ok=True,
        )
        return cls(dest)

    # ------------------------------------------------------------------------- paths

    def resolve(self, relpath: str) -> Path:
        """Resolve a model-supplied path, or refuse it.

        Containment is checked *after* resolution, which is what makes one check
        sufficient: `../../etc/passwd`, a symlink pointing at `/etc`, and a bare
        `/etc/passwd` all resolve to somewhere outside the root and are all rejected
        here.
        """
        if not isinstance(relpath, str) or not relpath.strip():
            raise WorkspaceError("path must be a non-empty string")
        if "\x00" in relpath:
            raise WorkspaceError("path contains a NUL byte")

        resolved = (self.root / relpath).resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise WorkspaceError(f"path escapes the workspace: {relpath}")
        return resolved

    def relative(self, path: Path) -> str:
        """Path as the model should see it — relative to the root, POSIX separators."""
        try:
            return path.resolve().relative_to(self.root).as_posix() or "."
        except ValueError:  # pragma: no cover - resolve() already guarantees this
            raise WorkspaceError(f"path is outside the workspace: {path}") from None

    # --------------------------------------------------------------------------- git

    def _git(
        self, *args: str, stdin: str | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise WorkspaceError(
                f"git {' '.join(args)} failed ({result.returncode}): "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        return result

    def _ensure_baseline(self) -> None:
        """Guarantee a git repo with a commit representing "before the agent".

        A directory that is already a clean checkout keeps its history and its HEAD
        becomes the baseline. A directory with uncommitted changes gets them committed
        first, so the diff we later hand back contains the agent's work and nothing
        else.
        """
        if not (self.root / ".git").exists():
            self._git("init", "-q")
            self._git("checkout", "-q", "-B", "main")

        self._git("add", "-A")
        if self._git("status", "--porcelain").stdout.strip() or not self._has_commit():
            self._git(*_GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", _BASELINE_MESSAGE)
        self.base_commit = self._git("rev-parse", "HEAD").stdout.strip()

    def _has_commit(self) -> bool:
        return self._git("rev-parse", "--verify", "-q", "HEAD", check=False).returncode == 0

    def diff(self) -> str:
        """Unified diff of everything the agent has changed since the baseline.

        `add -N` registers untracked files as intent-to-add so newly created files
        appear in the diff as additions rather than vanishing from it.
        """
        self._git("add", "-A", "-N")
        return self._git("diff", "--no-color", "--", ".").stdout

    def changed_files(self) -> list[str]:
        self._git("add", "-A", "-N")
        out = self._git("diff", "--name-only", "--", ".").stdout
        return [line for line in out.splitlines() if line]

    def revert(self) -> None:
        """Discard every change, returning the workspace to the baseline commit."""
        self._git("reset", "-q")
        self._git("checkout", "-q", self.base_commit, "--", ".")
        self._git("clean", "-qfd")

    def apply_patch(self, patch: str) -> None:
        """Apply a unified diff to the workspace, or raise with git's own complaint."""
        if not patch.strip():
            raise WorkspaceError("patch is empty")
        if not patch.endswith("\n"):
            patch += "\n"
        result = self._git("apply", "--whitespace=nowarn", "-", stdin=patch, check=False)
        if result.returncode != 0:
            raise WorkspaceError(f"patch did not apply: {result.stderr.strip()}")

    # ------------------------------------------------------------------- walking

    def walk_files(self, start: Path | None = None):
        """Yield every file under `start`, skipping the directories nobody greps."""
        root = start or self.root
        if root.is_file():
            yield root
            return
        stack = [root]
        while stack:
            current = stack.pop()
            try:
                entries = sorted(current.iterdir())
            except (PermissionError, OSError):
                continue
            for entry in entries:
                if entry.is_symlink():
                    # A symlink can point anywhere; following one during a walk would
                    # silently take the search outside the workspace.
                    continue
                if entry.is_dir():
                    if entry.name not in EXCLUDED_DIRS:
                        stack.append(entry)
                elif entry.is_file():
                    yield entry
