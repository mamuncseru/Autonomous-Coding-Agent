# Autonomous Coding Agent

[![Docs](https://img.shields.io/badge/docs-mamuncseru.github.io-9333ea)](https://mamuncseru.github.io/Autonomous-Coding-Agent/)
![Status](https://img.shields.io/badge/status-work%20in%20progress-f59e0b)
![Python](https://img.shields.io/badge/python-3.11%2B-3776ab)

An autonomous coding agent that takes a repository and an issue, explores the
codebase with confined tools, edits a git-backed copy, and **proves the fix by
running `pytest` in a sandbox** — reading structured failures and iterating up
to eight attempts. Every step is logged, and the harness evaluates on
SWE-bench-lite with official `FAIL_TO_PASS` / `PASS_TO_PASS` grading.

📖 **Documentation:** <https://mamuncseru.github.io/Autonomous-Coding-Agent/>

## The principle

> The loop is not "ask the model for a patch and hope". The model gets real
> tools, its edits land on a real checkout, and the only thing that decides
> whether it is done is whether the test suite goes green in an isolated
> sandbox.

```
issue ─▶ explore (grep/read) ─▶ edit ─▶ run pytest in a sandbox ─▶ read failures ─┐
             ▲                                                                    │
             └────────────────────── up to 8 attempts ◀───────────────────────────┘
```

## Headline status

Live SWE-bench-lite agent numbers have not been run yet because
`ANTHROPIC_API_KEY` is not set in the development environment. Everything
offline is built and verified:

| Check | Result | Notes |
| --- | --- | --- |
| Offline test suite (`pytest`) | **241 passed** | No API key, no Docker, no network |
| Offline demo (`examples/offline_demo.py`) | **Resolved in 2 attempts** | Attempt 1 fails (`AssertionError: assert 999 == 1000`), Attempt 2 passes (4/4) |
| SWE-bench-lite gold validation | **`pallets__flask-4992` F2P 1/1, P2P 18/18** | Full 10-instance agent eval pending `ANTHROPIC_API_KEY` |

See [Results](https://mamuncseru.github.io/Autonomous-Coding-Agent/results/) for
the dataset breakdown, gold-patch validation notes, and failure taxonomy.

## Quick start

```bash
git clone https://github.com/mamuncseru/Autonomous-Coding-Agent.git
cd Autonomous-Coding-Agent
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 241 offline tests (no API key, no Docker, no network)
.venv/bin/python -m pytest

# Whole loop offline: obvious fix fails, agent reads failure, second fix passes
.venv/bin/python examples/offline_demo.py

# Fix a real issue in a real repository (needs ANTHROPIC_API_KEY)
.venv/bin/python -m codeagent solve --repo /path/to/repo --issue "..."

# SWE-bench-lite harness
.venv/bin/python -m codeagent instances                 # list selected instances
.venv/bin/python -m codeagent evaluate --gold           # validate environments
.venv/bin/python -m codeagent evaluate --count 10       # run the agent
```

## How the contracts are kept honest

| Contract | Enforced by |
| --- | --- |
| **Workspace confinement:** the original repo is never touched; `..`, outward symlinks, and absolute paths are rejected after `resolve()` | `Workspace` + `ToolRegistry` (`tests/test_workspace.py`, `tests/test_tools.py`) |
| **Sandboxed execution:** `DockerSandbox` (`--network none`, cgroups, `--user`, `--init`) or `LocalSandbox` (`unshare -rn`, `rlimit`, process-group kill, scrubbed env) | `codeagent/sandbox/` (`tests/test_sandbox.py`) |
| **Structural failure parsing:** parsed from pytest's section grammar against real sandbox output; syntax/import errors outrank assertions | `codeagent/testing/parsing.py` (`tests/test_testing.py`) |
| **Honest cost & logging:** `events.jsonl`, `transcript.md`, `patch.diff`, `summary.json`; secrets scrubbed recursively; cache writes 1.25×, reads 0.1× | `RunLogger`, `pricing.py` (`tests/test_runlog.py`) |
| **Binding test isolation in grading:** `test_patch` is applied *after* the agent finishes, with test paths reset to base first; pre-agent baseline measured and reverted | `codeagent/bench/grading.py`, `harness.py` (`tests/test_bench.py`) |

## Status

| Phase | State |
| --- | --- |
| 0–2: scaffold, workspace & 7 tools, Docker + local sandboxes | ✅ Done |
| 3–5: pytest structural parser, 8-attempt loop, logging & cache-aware pricing | ✅ Done |
| 6–7: SWE-bench-lite harness, baseline grading, resumable evaluator, report & CLI | ✅ Done (live agent run blocked on `ANTHROPIC_API_KEY`) |
| 8: offline demo, documentation site, checked-in evaluation results | 🚧 Offline demo and docs done; live agent results pending API key |

The full plan, environment constraints, and phase log are in
[ROADMAP.md](ROADMAP.md).

## Layout

```
codeagent/
  workspace.py       git-backed repo copy: containment, diff, revert
  tools/             list_dir, read_file, grep, find_files, edit_file, create_file, apply_patch
  sandbox/           Sandbox protocol + Docker and local backends
  testing/           pytest invocation and structural failure parsing
  agent.py           the eight-attempt loop
  model.py           ModelClient: live Anthropic + scripted offline
  runlog.py          events.jsonl, transcript.md, summary.json
  pricing.py         cost, with cache tokens priced correctly
  bench/             SWE-bench-lite: dataset, specs, prepare, grading, evaluate, report
  cli.py             solve / instances / evaluate / report
examples/
  offline_demo.py    the whole loop, no key, no Docker
tests/               241 offline unit and integration tests
docs/                this project's documentation site
```

## Documentation site

```bash
pip install -r requirements-docs.txt
mkdocs serve
```

It deploys to GitHub Pages automatically on every push to `main`.
