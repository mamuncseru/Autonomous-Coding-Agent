# End-to-End Guide

The agent and its benchmark harness are wired as a single pipeline with clean
seams between workspace management, sandbox execution, test parsing, model
calls, logging, and SWE-bench-lite grading.

```mermaid
flowchart LR
  A["Issue + Repo"] --> B["Workspace.create()<br/>git-backed copy"]
  B --> C["CodingAgent.run()<br/>up to 8 attempts"]
  C --> D["ToolRegistry<br/>7 file/search/edit tools"]
  C --> E["PytestRunner<br/>inside Sandbox"]
  E --> F["parse_pytest_output()<br/>TestReport + FailureCategory"]
  F --> C
  C --> G["RunLogger<br/>events.jsonl, transcript.md,<br/>patch.diff, summary.json"]
  G -.-> H["bench/grading.py<br/>reset tests + apply test_patch<br/>F2P & P2P verdict"]
```

| Stage | Module / Command | Output | Needs |
| --- | --- | --- | --- |
| Workspace isolation | `codeagent/workspace.py` | Copy of repo with git baseline | Local filesystem + `git` |
| File & search tools | `codeagent/tools/` | Bounded, path-confined tool results | CPU |
| Sandboxed execution | `codeagent/sandbox/` | `SandboxResult` (exit, stdout, stderr, timeout) | Docker or Linux `unshare` |
| Failure parsing | `codeagent/testing/` | `TestReport` + `FailureCategory` | `pytest` in sandbox |
| Agent loop | `codeagent/agent.py` | `AgentResult` + best-attempt diff | `AnthropicClient` or `ScriptedClient` |
| Run logging & cost | `codeagent/runlog.py`, `pricing.py` | `events.jsonl`, `transcript.md`, `patch.diff`, `summary.json` | Local disk |
| Benchmark selection | `python -m codeagent instances` | Selected pytest-native SWE-bench-lite list | Cached JSON (`~/.cache/codeagent`) |
| Environment validation | `python -m codeagent evaluate --gold` | `results.json` + `report.md` | Network (first fetch) + pip |
| Benchmark evaluation | `python -m codeagent evaluate --count 10` | Per-instance logs + `results.json` + `report.md` | `ANTHROPIC_API_KEY` |
| Report rebuild | `python -m codeagent report --results DIR` | Regenerated `report.md` from `results.json` | Offline |

---

## 1. Workspace copy

`Workspace.create(source, dest)` copies the target repository into a run
directory and establishes a git baseline. The original checkout is never
modified. Every file and search tool resolves paths through `Workspace` before
touching disk, rejecting `..`, symlinks pointing outside the root, and absolute
paths.

## 2. The eight-attempt loop

`CodingAgent.run(issue)` starts with a top-level `list_dir` and the issue text,
then enters a tool-use loop:

- **Explore and edit**: `list_dir`, `read_file`, `grep`, `find_files`,
  `edit_file`, `create_file`, and `apply_patch`.
- **Targeted check**: `run_tests(node_ids=[...])` runs specific tests in the
  sandbox as free exploration without consuming an attempt.
- **Full attempt**: `run_tests()` with no arguments runs the full test suite
  and consumes 1 of the 8 attempts.

Every tool error returns `is_error: true` as feedback rather than crashing the
loop. When the loop ends, `_settle()` restores the **best** attempt's diff
(green > usable > fewer failures > earlier) so a late regression cannot clobber
an earlier improvement.

## 3. Sandboxed pytest and structural parsing

`PytestRunner` invokes pytest inside `DockerSandbox` or `LocalSandbox` with
`-rA --tb=long -p no:cacheprovider --color=no`. `parse_pytest_output()` parses
pytest's section grammar into per-test `TestCase` outcomes, failing node ids,
exception types, raising frames, and a single `FailureCategory` ranked
most-structural-first (`sandbox_error` → `timeout` → `collection_error` →
`syntax_error` → `import_error` → `exception` → `assertion`).

## 4. Logging and cache-aware cost

`RunLogger` writes four files for every run:

- `events.jsonl` — ordered, timestamped JSONL with contiguous step ids (a gap
  indicates a lost event).
- `transcript.md` — human-readable trace with bounded excerpts.
- `patch.diff` — the best-attempt unified diff.
- `summary.json` — outcome, attempt count, token totals, USD cost, and wall
  time.

All logged payloads pass through `redact()` recursively before hitting disk.
Cost is computed in `pricing.py` with cache writes at `1.25×` and cache reads
at `0.10×` of the base input rate.

## 5. SWE-bench-lite evaluation and grading

For each selected instance:

1. **Prepare**: depth-1 git fetch of `base_commit` + per-instance venv built
   from `EnvironmentSpec` (the repo's own pinned test requirements followed by
   contemporaneous runtime pins, with `SETUPTOOLS_SCM_PRETEND_VERSION` set from
   the dataset version).
2. **Measure baseline**: apply `test_patch`, run the graded test files, record
   which `PASS_TO_PASS` tests already fail on this host, then `workspace.revert()`
   so the agent never sees the evaluation tests.
3. **Run agent (or `--gold`)**: run `CodingAgent` (or apply the maintainer's
   `patch` in `--gold` mode).
4. **Grade**: reset test paths to `base_commit`, re-apply `test_patch`, run the
   test files, and require every `FAIL_TO_PASS` test to pass and every
   baseline-passing `PASS_TO_PASS` test to keep passing.
5. **Report**: `evaluate.py` appends each row to `results.json` as it finishes
   (making runs resumable), and `report.py` renders `report.md` with pass rates,
   token/cost tables, and a bucketed failure analysis.
