"""How to build the environment for an instance.

The repository at its base commit is not enough to run its tests: its own pinned test
requirements have to go in, and its *runtime* dependencies have to be held near where
they were when the commit was made. `pip install -e .` on a 2023 Flask commit pulls
today's Werkzeug, and the package fails to import before a single test runs — the
`url_quote` removal is the canonical example.

So each entry here is a small recipe, keyed by repo and version, and the default does
the sensible thing for a repo that has no entry.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from codeagent.bench.dataset import Instance


@dataclass(frozen=True)
class EnvironmentSpec:
    """Everything needed to turn a checkout into a runnable test environment."""

    #: Requirement files inside the repo, installed if they exist. These are pinned as
    #: of the base commit, which is exactly the environment we want.
    requirement_files: tuple[str, ...] = (
        "requirements/tests.txt",
        "requirements/dev.txt",
        "requirements_dev.txt",
        "test-requirements.txt",
    )
    #: Extra packages installed after the repo itself, for runtime dependencies the
    #: repo leaves unpinned. Order matters: these are installed last so they win.
    pins: tuple[str, ...] = ()
    #: How the project itself is installed.
    install: tuple[str, ...] = ("-e", ".")
    #: Always present, because the harness and the agent both drive pytest.
    base_packages: tuple[str, ...] = ("pytest",)
    #: Seconds allowed for the whole install.
    install_timeout: float = 1800.0
    #: Extra arguments for every pytest invocation in this repo.
    pytest_args: tuple[str, ...] = ()
    #: Extra environment for the install step.
    env: dict[str, str] = field(default_factory=dict)
    notes: str = ""

    def packages(self) -> list[str]:
        return [*self.base_packages, *self.pins]

    def existing_requirement_files(self, repo_dir: Path) -> list[str]:
        return [name for name in self.requirement_files if (repo_dir / name).is_file()]


DEFAULT_SPEC = EnvironmentSpec()

#: Keyed by `(repo, version)`. A repo with no entry for its version falls back to the
#: repo-wide entry under `""`, then to `DEFAULT_SPEC`.
SPECS: dict[tuple[str, str], EnvironmentSpec] = {
    # Flask's setup.cfg leaves Werkzeug unbounded; 2.3.x removed `url_quote`, which
    # these commits import at module scope.
    ("pallets/flask", "2.3"): EnvironmentSpec(
        pins=("werkzeug==2.2.3", "jinja2==3.1.2", "itsdangerous==2.1.2", "click==8.1.3"),
        notes="Werkzeug 2.3 removed url_quote, which flask 2.3-dev imports at import time.",
    ),
    ("pallets/flask", "2.0"): EnvironmentSpec(
        pins=("werkzeug==2.0.3", "jinja2==3.0.3", "itsdangerous==2.0.1", "click==8.0.4"),
    ),
    # pylint pins astroid tightly; the matching minor is what its tests expect.
    ("pylint-dev/pylint", "2.15"): EnvironmentSpec(pins=("astroid==2.12.13",)),
    ("pylint-dev/pylint", "2.14"): EnvironmentSpec(pins=("astroid==2.11.6",)),
    ("pylint-dev/pylint", "2.13"): EnvironmentSpec(pins=("astroid==2.11.2",)),
    # Sphinx's test suite is sensitive to its docutils minor version.
    ("sphinx-doc/sphinx", "7.1"): EnvironmentSpec(pins=("docutils==0.20.1",)),
    ("sphinx-doc/sphinx", "5.1"): EnvironmentSpec(pins=("docutils==0.18.1", "jinja2==3.0.3")),
    ("sphinx-doc/sphinx", "5.0"): EnvironmentSpec(pins=("docutils==0.18.1", "jinja2==3.0.3")),
    # seaborn is the hardest environment in the set: its tests are written against a
    # specific pandas/matplotlib pairing and fail wholesale against a newer one. These
    # are the versions current when each release was cut.
    ("mwaskom/seaborn", "0.13"): EnvironmentSpec(
        pins=("numpy==1.25.2", "pandas==2.0.3", "matplotlib==3.7.2", "scipy==1.11.1"),
        notes="seaborn 0.13 dev (Sep 2023); newer pandas breaks ~25 tests outright.",
    ),
    ("mwaskom/seaborn", "0.12"): EnvironmentSpec(
        pins=("numpy==1.23.5", "pandas==1.5.3", "matplotlib==3.6.3", "scipy==1.10.1"),
    ),
    ("pydata/xarray", ""): EnvironmentSpec(
        pins=("numpy==1.23.5", "pandas==1.5.3", "packaging", "pytest-xdist"),
    ),
    ("pytest-dev/pytest", ""): EnvironmentSpec(
        # pytest's own suite exercises its plugin machinery; these are its declared
        # test dependencies.
        pins=("hypothesis", "xmlschema", "attrs"),
    ),
    ("psf/requests", ""): EnvironmentSpec(pins=("urllib3<2", "chardet", "certifi", "idna")),
}


def install_environment(instance: Instance) -> dict[str, str]:
    """Environment variables for the install step.

    A depth-1 fetch has no tags, so `setuptools_scm` cannot derive a version and falls
    back to `0.1.dev1+g<sha>`. That is mostly cosmetic — until a project checks its own
    version, as pytest does via `minversion` in `pyproject.toml`, at which point *every*
    test run in that repo aborts with a usage error and the instance scores 0/129 for
    reasons that have nothing to do with the fix. Declaring the version the dataset
    already knows about removes the whole class of failure, and is inert for projects
    that do not use setuptools_scm.
    """
    spec = spec_for(instance)
    env = dict(spec.env)
    if instance.version:
        env.setdefault("SETUPTOOLS_SCM_PRETEND_VERSION", instance.version)
    return env


def spec_for(instance: Instance) -> EnvironmentSpec:
    """The recipe for this instance, most specific match first."""
    return (
        SPECS.get((instance.repo, instance.version))
        or SPECS.get((instance.repo, ""))
        or DEFAULT_SPEC
    )


def is_supported(instance: Instance) -> bool:
    """Whether this harness can run the instance's tests at all.

    Node ids containing `::` are pytest's. django's `test_x (module.Class)` and sympy's
    bare `test_x` are different runners entirely — this returns False for them rather
    than running the wrong command and reporting a spurious failure.
    """
    identifiers = (*instance.fail_to_pass, *instance.pass_to_pass)
    return bool(identifiers) and all("::" in identifier for identifier in identifiers)
