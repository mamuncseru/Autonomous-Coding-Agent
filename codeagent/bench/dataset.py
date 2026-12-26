"""Loading SWE-bench-lite instances.

Fetched over the HuggingFace datasets-server rows API, which returns plain JSON — no
`datasets`, no `pyarrow`, no parquet reader for what is ultimately 300 rows. The result
is cached on disk, so exactly one machine-lifetime network call is needed and every
later run (including a run with no network) reads the cache.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

from codeagent.errors import BenchmarkError

DATASET = "princeton-nlp/SWE-bench_Lite"
SPLIT = "test"
ROWS_ENDPOINT = "https://datasets-server.huggingface.co/rows"
PAGE_SIZE = 100
TOTAL_LITE_INSTANCES = 300

#: Repositories whose SWE-bench test identifiers are pytest node ids, and which this
#: harness can therefore run directly. django uses unittest labels
#: (`test_x (module.Class)`) driven by `tests/runtests.py`, and sympy uses bare function
#: names driven by `bin/test`; supporting them means a runner and an output parser each,
#: which this harness does not have. Selection defaults to this set, and says so.
PYTEST_NATIVE_REPOS = frozenset(
    {
        "psf/requests",
        "pytest-dev/pytest",
        "sphinx-doc/sphinx",
        "pylint-dev/pylint",
        "pallets/flask",
        "mwaskom/seaborn",
        "pydata/xarray",
        "matplotlib/matplotlib",
        "scikit-learn/scikit-learn",
        "astropy/astropy",
    }
)

#: The default pool to *select* from, which is narrower than the set we can run. The
#: repos left out — matplotlib, scikit-learn, astropy, xarray, seaborn — build C
#: extensions or pin a scientific stack to a specific numpy/pandas pairing, and without
#: the official Docker images their environments do not reproduce on an arbitrary host.
#: Gold-patch validation is what established this, not guesswork: selecting newest-first
#: across all pytest-native repos produced ten instances of which the maintainers' own
#: patches resolved one. They remain selectable with `--instances`.
DEFAULT_SELECTION_REPOS = frozenset(
    {
        "psf/requests",
        "pytest-dev/pytest",
        "sphinx-doc/sphinx",
        "pylint-dev/pylint",
        "pallets/flask",
    }
)


def default_cache_dir() -> Path:
    return Path(os.environ.get("CODEAGENT_CACHE", Path.home() / ".cache" / "codeagent"))


@dataclass(frozen=True)
class Instance:
    """One SWE-bench task: a repository at a commit, an issue, and a grading contract."""

    instance_id: str
    repo: str
    base_commit: str
    problem_statement: str
    patch: str = ""
    test_patch: str = ""
    version: str = ""
    environment_setup_commit: str = ""
    created_at: str = ""
    fail_to_pass: tuple[str, ...] = ()
    pass_to_pass: tuple[str, ...] = ()
    #: `hints_text` from the dataset is deliberately not carried: it contains maintainer
    #: comments from the real PR discussion, and feeding it to the agent would be
    #: grading a different, easier task.
    extra: dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def clone_url(self) -> str:
        return f"https://github.com/{self.repo}.git"

    @property
    def repo_slug(self) -> str:
        return self.repo.replace("/", "__")

    def test_files(self) -> tuple[str, ...]:
        """The test files this instance is graded on.

        Used to point the agent's own test runs at the relevant suite — running all of
        matplotlib to check a one-line fix is minutes of wall time per attempt.
        """
        files: list[str] = []
        for node_id in (*self.fail_to_pass, *self.pass_to_pass):
            path = node_id.split("::", 1)[0]
            if path.endswith(".py") and path not in files:
                files.append(path)
        return tuple(files)

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> Instance:
        return cls(
            instance_id=row["instance_id"],
            repo=row["repo"],
            base_commit=row["base_commit"],
            problem_statement=row.get("problem_statement", ""),
            patch=row.get("patch", ""),
            test_patch=row.get("test_patch", ""),
            version=str(row.get("version", "")),
            environment_setup_commit=row.get("environment_setup_commit", ""),
            created_at=row.get("created_at", ""),
            fail_to_pass=tuple(_as_list(row.get("FAIL_TO_PASS"))),
            pass_to_pass=tuple(_as_list(row.get("PASS_TO_PASS"))),
        )

    def as_row(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "repo": self.repo,
            "base_commit": self.base_commit,
            "problem_statement": self.problem_statement,
            "patch": self.patch,
            "test_patch": self.test_patch,
            "version": self.version,
            "environment_setup_commit": self.environment_setup_commit,
            "created_at": self.created_at,
            "FAIL_TO_PASS": list(self.fail_to_pass),
            "PASS_TO_PASS": list(self.pass_to_pass),
        }


def _as_list(value: Any) -> list[str]:
    """The dataset stores these columns as JSON-encoded strings."""
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return [str(value)]
    return [str(item) for item in parsed] if isinstance(parsed, list) else [str(parsed)]


def fetch_rows(*, total: int = TOTAL_LITE_INSTANCES, timeout: float = 120.0) -> list[dict[str, Any]]:
    """Page through the datasets-server rows API."""
    rows: list[dict[str, Any]] = []
    for offset in range(0, total, PAGE_SIZE):
        query = urllib.parse.urlencode(
            {
                "dataset": DATASET,
                "config": "default",
                "split": SPLIT,
                "offset": offset,
                "length": min(PAGE_SIZE, total - offset),
            }
        )
        try:
            with urllib.request.urlopen(f"{ROWS_ENDPOINT}?{query}", timeout=timeout) as response:
                payload = json.load(response)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise BenchmarkError(f"could not fetch {DATASET}: {exc}") from None
        rows.extend(item["row"] for item in payload.get("rows", []))
    return rows


def load_instances(
    *,
    cache_dir: Path | str | None = None,
    refresh: bool = False,
    allow_download: bool = True,
) -> list[Instance]:
    """Load every SWE-bench-lite instance, from cache when possible."""
    cache_path = Path(cache_dir or default_cache_dir()) / "swebench_lite.json"

    if cache_path.exists() and not refresh:
        try:
            rows = json.loads(cache_path.read_text(encoding="utf-8"))
        except ValueError:
            rows = []
        if rows:
            return [Instance.from_row(row) for row in rows]

    if not allow_download:
        raise BenchmarkError(
            f"no cached dataset at {cache_path} and downloading is disabled. "
            "Run once with network access, or point --dataset at a JSON file."
        )

    rows = fetch_rows()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(rows), encoding="utf-8")
    return [Instance.from_row(row) for row in rows]


def load_from_file(path: Path | str) -> list[Instance]:
    """Load instances from a JSON file — a list of rows, or a single row."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = payload if isinstance(payload, list) else [payload]
    return [Instance.from_row(row) for row in rows]


def select_instances(
    instances: Sequence[Instance],
    *,
    count: int = 10,
    instance_ids: Iterable[str] | None = None,
    repos: Iterable[str] | None = DEFAULT_SELECTION_REPOS,
    newest_first: bool = True,
) -> list[Instance]:
    """Pick the evaluation set.

    The default is deterministic rather than random, and biased on purpose: newest
    first, from the pure-Python pytest-native repositories, because those are the ones
    whose environments reproduce on an arbitrary host. That bias is a property of the
    *environment*, not of the agent — a uniform sample would mostly measure whether a
    2014 package still installs, or whether matplotlib's C extensions build here.

    The bias is stated in the results rather than hidden, and `--gold` is what makes it
    checkable: an instance whose maintainer patch does not pass has an unsound
    environment, and no agent number from it means anything.
    """
    if instance_ids is not None:
        wanted = list(instance_ids)
        index = {instance.instance_id: instance for instance in instances}
        missing = [name for name in wanted if name not in index]
        if missing:
            raise BenchmarkError(f"unknown instance id(s): {', '.join(missing)}")
        return [index[name] for name in wanted]

    pool = list(instances)
    if repos is not None:
        allowed = set(repos)
        pool = [instance for instance in pool if instance.repo in allowed]
    if not pool:
        raise BenchmarkError("no instances match the selection filters")

    pool.sort(key=lambda instance: instance.created_at, reverse=newest_first)
    return pool[:count]
