# Roadmap

The project was built in phases, one commit per phase, with every boundary
tested offline before moving to the next. The full living plan and environment
constraints are in
[`ROADMAP.md`](https://github.com/mamuncseru/Autonomous-Coding-Agent/blob/main/ROADMAP.md)
in the repository.

| Phase | What | Status |
| --- | --- | --- |
| 0 | Scaffold: `.venv` (Python 3.11), package layout, config surface, smoke tests | ✅ Done |
| 1 | Workspace & tools: git-backed copy, path containment, 7 file/search/edit tools | ✅ Done |
| 2 | Sandbox: `Sandbox` protocol, `DockerSandbox` (fake-CLI argv tests) + `LocalSandbox` (`unshare -rn`, `rlimit`) | ✅ Done |
| 3 | `pytest` runner & structural failure parsing against real sandbox output | ✅ Done |
| 4 | Eight-attempt agent loop: stagnation detection, budgets, best-attempt restoration, live + scripted clients | ✅ Done |
| 5 | Logging & cost: `events.jsonl`, `transcript.md`, `patch.diff`, `summary.json`, secret redaction, cache-aware pricing | ✅ Done |
| 6 | SWE-bench-lite harness: JSON rows API, depth-1 fetch, `EnvironmentSpec` pins, baseline grading, `--gold` check (`pallets__flask-4992` F2P 1/1, P2P 18/18) | ✅ Done |
| 7 | Resumable evaluator, failure-bucketed `report.py`, CLI (`solve` / `instances` / `evaluate` / `report`) | ✅ Done (live agent run blocked on `ANTHROPIC_API_KEY`) |
| 8 | Offline demo, documentation site, and checked-in evaluation results | 🚧 Offline demo and docs done; live agent results pending API key |

## Two environment traps that shaped the harness

**Depth-1 fetches break `setuptools_scm`.** A shallow checkout has no git tags,
so `setuptools_scm` falls back to `0.1.dev1+g<sha>`. That is harmless until a
project checks its own version — `pytest` does via `minversion` in
`pyproject.toml` — causing every test run to abort with a usage error (0/129).
Setting `SETUPTOOLS_SCM_PRETEND_VERSION` from the dataset's known version fixes
the whole class of failure.

**Host-side `PASS_TO_PASS` drift.** Without per-instance Docker images from
2022–2023, a few `PASS_TO_PASS` tests already fail at `base_commit` under newer
dependencies (maintainers' own gold patches scored 126/129, 103/114, 52/54).
Measuring the baseline at `base_commit` before the agent starts — and reverting
`test_patch` before the agent ever sees the workspace — keeps regression grading
honest without blaming the agent for pre-existing host drift.
