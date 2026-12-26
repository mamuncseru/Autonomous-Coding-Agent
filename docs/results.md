# Results

!!! warning "Live agent evaluation pending `ANTHROPIC_API_KEY`"
    The full agent loop, sandboxes, structured pytest parser, logger, CLI, and
    SWE-bench-lite grading harness are implemented and verified by **241
    passing offline tests**. The live 10-instance SWE-bench-lite agent run has
    not been executed yet because `ANTHROPIC_API_KEY` is not set in the
    development environment.

<div class="ag-verdict" markdown>

**What is verified today.** The offline loop (including multi-attempt recovery
from a failing first patch), the sandbox isolation layers, the structural
pytest parser, and the SWE-bench-lite gold-patch grading path are all tested
and passing. Live agent pass rates and USD costs will be added here once
`codeagent evaluate --count 10` is run with a live API key.

</div>

---

## Verified checks

| Check | Command | Result |
| --- | --- | --- |
| Offline unit & integration suite | `.venv/bin/python -m pytest` | **241 passed** (0 skipped, 0 failed) |
| Two-attempt recovery demo | `.venv/bin/python examples/offline_demo.py` | **Resolved** in 2 attempts, 6 model calls; `LocalSandbox` network isolated = `True` |
| End-to-end SWE-bench-lite gold grading | `evaluate --gold` on `pallets__flask-4992` | **Resolved** — F2P 1/1, P2P 18/18 |

---

## SWE-bench-lite dataset breakdown

Inspecting the cached 300-row SWE-bench-lite split (`~/.cache/codeagent/swebench_lite.json`)
explains how the default evaluation pool is chosen:

| Repository | Total | Pytest-supported (`::` node ids) | In default selection pool |
| --- | --: | --: | :-: |
| `django/django` | 114 | 0 | no (`tests/runtests.py`) |
| `sympy/sympy` | 77 | 0 | no (`bin/test`) |
| `matplotlib/matplotlib` | 23 | 23 | no (C extensions) |
| `scikit-learn/scikit-learn` | 23 | 23 | no (C extensions) |
| `pytest-dev/pytest` | 17 | 16 | **yes** |
| `sphinx-doc/sphinx` | 16 | 16 | **yes** |
| `astropy/astropy` | 6 | 6 | no (C extensions) |
| `psf/requests` | 6 | 6 | **yes** |
| `pylint-dev/pylint` | 6 | 6 | **yes** |
| `pydata/xarray` | 5 | 5 | no (scientific stack) |
| `mwaskom/seaborn` | 4 | 4 | no (scientific stack) |
| `pallets/flask` | 3 | 3 | **yes** |
| **Total** | **300** | **108** | **47** |

Why the default pool is narrowed to the 5 pure-Python pytest-native
repositories (`DEFAULT_SELECTION_REPOS`):

- `django` (114) and `sympy` (77) — 64% of SWE-bench-lite — use non-pytest
  runners and identifier formats. `is_supported()` detects this and reports
  `unsupported` rather than running the wrong command.
- `matplotlib`, `scikit-learn`, `astropy`, `xarray`, and `seaborn` build C
  extensions or require tight numpy/pandas pairings that do not reproduce
  reliably on an arbitrary host without the official Docker images. Gold-patch
  validation established this directly: selecting newest-first across all 10
  pytest-native repos produced 10 instances of which the maintainers' own
  patches resolved only 1. They remain selectable via `--instances`.

---

## Default 10-instance evaluation set

Output of `.venv/bin/python -m codeagent instances --offline` (newest-first
from `DEFAULT_SELECTION_REPOS`):

| # | Instance | Version | Date | F2P | P2P |
| --: | --- | --- | --- | --: | --: |
| 1 | `pytest-dev__pytest-11148` | v8.0 | 2023-06-29 | 2 | 129 |
| 2 | `pytest-dev__pytest-11143` | v8.0 | 2023-06-26 | 1 | 114 |
| 3 | `sphinx-doc__sphinx-11445` | v7.1 | 2023-05-28 | 2 | 8 |
| 4 | `pallets__flask-5063` | v2.3 | 2023-04-14 | 2 | 54 |
| 5 | `pallets__flask-4992` | v2.3 | 2023-02-22 | 1 | 18 |
| 6 | `pylint-dev__pylint-7993` | v2.15 | 2022-12-27 | 1 | 10 |
| 7 | `pylint-dev__pylint-7228` | v2.15 | 2022-07-25 | 2 | 10 |
| 8 | `pylint-dev__pylint-7114` | v2.15 | 2022-07-03 | 1 | 56 |
| 9 | `pylint-dev__pylint-7080` | v2.15 | 2022-06-28 | 2 | 120 |
| 10 | `sphinx-doc__sphinx-10451` | v5.1 | 2022-05-15 | 2 | 80 |

---

## Failure taxonomy reported by `report.py`

When `codeagent evaluate` runs, `codeagent/bench/report.py` reports pass rate
over both *all selected* instances and *attempted* instances, and places every
unresolved instance into a named bucket:

| Bucket | Meaning |
| --- | --- |
| `resolved` | All `FAIL_TO_PASS` tests pass and no baseline-passing `PASS_TO_PASS` test regressed |
| `environment_error` | Dependencies could not be installed on this host (measures environment, not agent) |
| `unsupported` | Non-pytest runner (`django`, `sympy`) |
| `grading_error` | Official `test_patch` failed to apply or the graded run did not complete |
| `wrong_fix` | Agent's own test run went green, but official `FAIL_TO_PASS` tests still fail |
| `broke_passing_tests` | Issue addressed, but previously passing `PASS_TO_PASS` tests regressed |
| `attempts_exhausted` | Agent used all 8 attempts without going green |
| `stagnated` | Identical diff and identical failures three times |
| `tool_budget_exhausted` | Explored past tool budget without running tests |
| `model_finished` | Stopped calling tools before resolving |
| `sandbox_failure` | Two consecutive unusable sandbox runs |
| `model_error` | Model API call failed |
| `harness_error` | Harness raised an unexpected exception |
