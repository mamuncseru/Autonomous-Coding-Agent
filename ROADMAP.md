# Roadmap — Autonomous_coding_agent (#9 in my_ten_agentic_ai)

An autonomous coding agent that takes a **repo path** and an **issue description**, explores
the codebase with real tools, proposes a fix, applies edits, runs `pytest` inside a
**sandbox**, reads the failures, and **iterates up to 8 attempts** — logging every step —
then gets evaluated on **10 SWE-bench-lite instances** with a results table covering
pass rate, cost, and failure analysis.

Core requirements:

- **Tools, not prompting tricks** — `grep`, `read_file`, `list_dir`, `edit_file` (exact
  string replace), `apply_patch`, `run_tests`. Every path is confined to the workspace.
- **Sandboxed test execution** — pytest never runs in the agent's own process or
  environment. Network off, CPU/memory/wall-clock capped, non-root, workspace mounted.
- **Failure-driven iteration** — the agent doesn't get told it failed, it gets the parsed
  pytest output back and decides what to do next. Hard cap of 8 attempts.
- **Every step logged** — a replayable JSONL trace plus a human-readable markdown
  transcript per run, with tokens and cost attributed to each model call.
- **Real evaluation** — 10 SWE-bench-lite instances, checkout at `base_commit`, official
  `FAIL_TO_PASS` / `PASS_TO_PASS` grading, results table + failure taxonomy.

One commit per phase; each phase is checked off in the commit that completes it.

## Environment constraints (verified 2026-07-24)

These are facts about this machine, and they shape the design rather than limit the scope:

| Constraint | Consequence |
| --- | --- |
| No `docker` / `podman` binary, no root | `Sandbox` is a protocol with two backends. `DockerSandbox` is the specified path (built, unit-tested against a faked docker CLI, and the command lines it emits are asserted). `LocalSandbox` runs the same contract via subprocess + per-instance venv with `rlimit`/timeout caps, and is what actually executes here. `--sandbox auto` picks Docker when the daemon answers. |
| Unprivileged user namespaces **are** permitted (`unshare -rn` works) | The local backend is not a fig leaf: it takes the network away for real via an empty netns, on top of the wall-clock kill, `RLIMIT_AS`, `RLIMIT_CPU`, process-group kill, throwaway `HOME`, and scrubbed environment. It reports `network_isolated` honestly if the kernel ever refuses. |
| No `ANTHROPIC_API_KEY` | `ModelClient` is injectable. `AnthropicClient` is the live path (cost tracking, tool use, prompt caching); `ScriptedClient` replays canned tool-call sequences so the full loop — including failed attempts and recovery — is exercised offline in tests and in `examples/offline_demo.py`. |
| SWE-bench-lite repos are heavy (django, sympy, sphinx) | A depth-1 fetch of the base commit (sub-second even on large repos) plus a per-instance venv. The dataset itself is cached under `~/.cache/codeagent` after one JSON fetch, so later runs need no network. |
| Test identifiers differ per repo | Only pytest node ids can be run by a pytest runner. django uses unittest labels (`test_x (module.Class)`, driven by `tests/runtests.py`) and sympy uses bare function names (`bin/test`) — together 64% of SWE-bench-lite. The harness detects this and reports `unsupported` rather than running the wrong command and scoring a spurious failure; evaluation is drawn from the 57 pytest-native instances, and the results say so. |
| Old commits vs today's PyPI | `pip install -e .` on a 2023 Flask commit pulls today's Werkzeug and the package fails to import before a single test runs. `EnvironmentSpec` installs the repo's own pinned test requirements and then applies contemporaneous runtime pins. `--gold` re-runs the maintainer's patch to prove an environment is sound before any agent number from it is believed. |

## Phases

- [x] **Phase 0 — Scaffold**: git repo, `.venv` (python3.11), deps, `codeagent/` package
  skeleton, pytest config, `.gitignore`, and a smoke test that imports the package and
  asserts the version/config surface.
- [x] **Phase 1 — Workspace & tools**: `Workspace` (a repo checkout the agent may mutate,
  with `git`-backed diff/revert/snapshot) and the tool layer — `list_dir`, `read_file`
  (line-ranged), `grep` (regex, glob-filtered, capped), `edit_file` (unique-match string
  replace), `create_file`, `apply_patch`. Path containment checked after `resolve()`.
  Tool results are truncated to a token budget. Offline tests for every tool incl. escapes.
- [x] **Phase 2 — Sandbox**: `Sandbox` protocol (`exec`, `write_file`, `read_file`,
  `cleanup`) with `DockerSandbox` (image, `--network none`, `--memory`, `--cpus`,
  `--user`, bind-mounted workspace, timeout) and `LocalSandbox` (subprocess, venv,
  resource limits, temp HOME). `SandboxResult` = exit code / stdout / stderr / duration /
  timed-out flag. Tests drive Docker through a fake CLI and assert the exact argv.
- [x] **Phase 3 — pytest runner & failure parsing**: `build_pytest_command` fixes the
  invocation (`-rA` for node ids on every outcome, `--tb=long`, `-p no:cacheprovider`,
  `--color=no`), and the parser turns raw output into `TestReport` — per-test outcome,
  failing node ids, exception type/message, the frame that raised, plus a
  `FailureCategory` (collection error, import error, syntax error, assertion, exception,
  timeout, no-tests-ran, sandbox error) ranked most-structural-first. Parsed from the
  section grammar rather than the summary line, and tested against real pytest output.
  *(Dropped junit-xml: it is a second source of truth that fails in exactly the same
  cases as the text output, so it would add disagreement without adding coverage.)*
- [x] **Phase 4 — Agent loop**: the 8-attempt controller — explore → propose → edit →
  test → read failures → revise. `run_tests` is a tool, so an "attempt" is one full run
  of the suite rather than a turn counter; a node-id run is exploration and is free.
  Tool-use loop with `is_error` feedback, stagnation detection (identical diff *and*
  identical failure set), exploration budget, consecutive-sandbox-failure bail-out,
  early exit on green, and the *best* attempt's diff restored as the deliverable rather
  than whatever was on disk last. Both model clients.
- [x] **Phase 5 — Logging & cost**: `RunLogger` writing `events.jsonl` (every model turn,
  tool call, tool result, attempt boundary — timestamped, ordered, contiguous step ids),
  `transcript.md` (readable), `patch.diff`, and `summary.json` (outcome, attempts, tokens,
  cost, wall time). Cost prices cache writes at 1.25x and cache reads at 0.1x off
  `total_input_tokens`, not the uncached remainder — the difference is an order of
  magnitude on an agentic run. Secrets scrubbed recursively before anything is written.
- [x] **Phase 6 — SWE-bench-lite harness**: instance loading over the HF datasets-server
  rows API (plain JSON, disk-cached — no `datasets`/`pyarrow` for 300 rows), depth-1
  fetch of the base commit, per-instance venv built from an `EnvironmentSpec` table,
  `test_patch` applied *after* the agent finishes — with the test paths reset first, so
  an edited test cannot survive into grading — official `FAIL_TO_PASS` + `PASS_TO_PASS`
  evaluation, and a `gold=True` mode that runs the maintainer's own patch as the
  harness's self-check. Validated end to end on `pallets__flask-4992`: F2P 1/1, P2P 18/18.
- [x] **Phase 7 — Evaluation run & results**: `evaluate` runs the selected instances
  (resumable — each row is appended as it finishes, a rerun skips what is done; one
  exploding instance cannot end the run), and `report.py` produces the results table
  (pass rate over *all* selected and over the instances the agent could attempt,
  per-instance attempts/tokens/cost, aggregate and per-resolved cost) plus a failure
  analysis that puts every unresolved instance in a named bucket with what the bucket
  means. CLI: `solve` / `instances` / `evaluate` / `evaluate --gold` / `report`.
  **The agent's own numbers are blocked on `ANTHROPIC_API_KEY`, which is not set here**;
  what is checked in is the `--gold` environment validation, which is the prerequisite
  for believing any agent number at all.
- [ ] **Phase 8 — Offline demo & docs**: `examples/offline_demo.py` (mini-bench + scripted
  model, no key, no Docker — shows a first attempt failing and a later attempt passing),
  README with architecture, the tool contracts, the sandbox threat model, how to run the
  real SWE-bench-lite eval, and the results table checked in.

## Status log

- **2026-07-24** — repo created, environment probed, roadmap drafted.
