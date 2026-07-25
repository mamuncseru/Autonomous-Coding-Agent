"""Shared fixtures: a small buggy repository and a workspace over a copy of it."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from codeagent.config import ToolLimits
from codeagent.tools.base import ToolRegistry
from codeagent.workspace import Workspace

#: A deliberately broken `mean` (integer division) with a test that catches it. Small
#: enough to reason about in assertions, real enough to drive the whole loop.
SAMPLE_FILES: dict[str, str] = {
    "README.md": "# calc\n\nA tiny statistics helper.\n",
    # An empty root conftest is how a small repo without packaging makes itself
    # importable from its own tests; it puts the repo root on sys.path for pytest.
    "conftest.py": "",
    "calc/__init__.py": "from calc.core import mean, median\n\n__all__ = ['mean', 'median']\n",
    "calc/core.py": textwrap.dedent(
        '''\
        """Summary statistics."""


        def mean(values):
            """Return the arithmetic mean of a sequence of numbers."""
            if not values:
                raise ValueError("mean() requires at least one value")
            return sum(values) // len(values)


        def median(values):
            """Return the median of a sequence of numbers."""
            if not values:
                raise ValueError("median() requires at least one value")
            ordered = sorted(values)
            middle = len(ordered) // 2
            if len(ordered) % 2 == 1:
                return ordered[middle]
            return (ordered[middle - 1] + ordered[middle]) / 2
        '''
    ),
    "tests/test_core.py": textwrap.dedent(
        '''\
        import pytest

        from calc.core import mean, median


        def test_mean_of_integers():
            assert mean([1, 2, 3, 4]) == 2.5


        def test_median_of_odd_length():
            assert median([3, 1, 2]) == 2


        def test_mean_rejects_empty():
            with pytest.raises(ValueError):
                mean([])
        '''
    ),
}


def build_repo(root: Path, files: dict[str, str] | None = None) -> Path:
    """Write a file map to disk, creating parent directories."""
    for relpath, content in (files or SAMPLE_FILES).items():
        target = root / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


@pytest.fixture
def sample_repo(tmp_path: Path) -> Path:
    return build_repo(tmp_path / "source")


@pytest.fixture
def workspace(sample_repo: Path, tmp_path: Path) -> Workspace:
    return Workspace.create(sample_repo, tmp_path / "work")


@pytest.fixture
def limits() -> ToolLimits:
    return ToolLimits()


@pytest.fixture
def registry(workspace: Workspace, limits: ToolLimits) -> ToolRegistry:
    return ToolRegistry.default(workspace, limits)
