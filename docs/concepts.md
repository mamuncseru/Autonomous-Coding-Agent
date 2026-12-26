# Concepts

This page documents the core abstractions and design contracts in `codeagent`.

---

## The eight tools

The agent gets seven workspace tools plus `run_tests`. Every path is resolved
and checked against the workspace root before any read or write.

| Tool | What it does | Notable behaviour |
| --- | --- | --- |
| `list_dir` | Directory listing, 1–3 levels | Skips `.git`, caches, `node_modules` |
| `read_file` | Line-numbered read, optional range | Refuses binaries; caps at 400 lines (`ToolLimits.max_read_lines`) and says where to resume |
| `grep` | Regex search across the repo | Glob- and path-filtered; caps at 100 matches (`ToolLimits.max_grep_matches`) and says how to narrow |
| `find_files` | Filename glob | Matches full path or bare name |
| `edit_file` | Exact string replace | **Refuses an ambiguous match** and reports the occurrence count (unless `replace_all=true`) |
| `create_file` | Write a whole file | Creates parent directories; reports whether it overwrote |
| `apply_patch` | Unified diff | Atomic — a failed hunk writes nothing |
| `run_tests` | `pytest` in the sandbox | No arguments = full run = **one attempt**; `node_ids` = free exploration |

Every tool error returns a `tool_result` with `is_error: true` so a bad regex
or an ambiguous replacement becomes actionable feedback rather than an exception.
A final character cap (`ToolLimits.max_result_chars = 20_000`) ensures no single
tool output can exhaust the context window.

---

## Stop conditions and best-attempt selection

`run_tests` being a tool makes an **attempt** one full run of the test suite
rather than a turn counter. `CodingAgent` stops under seven explicit
`StopReason` values:

| Stop reason | Meaning |
| --- | --- |
| `resolved` | The test suite went green |
| `attempts_exhausted` | Eight full runs (`max_attempts = 8`), still red |
| `stagnated` | Identical diff **and** identical failure set three times (`STAGNATION_LIMIT = 3`, with a warning after the second) |
| `tool_budget_exhausted` | Exploration reached `2 × max_tool_calls_per_attempt` (120 calls) without a full test run (warned at 60) |
| `model_finished` | The model ended two consecutive turns without calling any tool (prodded once after the first) |
| `sandbox_failure` | Two consecutive unusable sandbox runs (`MAX_CONSECUTIVE_SANDBOX_ERRORS = 2`) — no conclusion about the fix is possible |
| `model_error` | The `ModelClient.complete()` call raised `ModelError` |

When the loop finishes, `_settle()` ranks all recorded attempts by
`(not green, not usable, failure_count, index)` and restores the best attempt's
diff onto the workspace. A run that fixes 9 of 10 tests on Attempt 3 and breaks
syntax on Attempt 8 still delivers Attempt 3's diff.

---

## Structural failure parsing

`codeagent/testing/parsing.py` parses pytest's section grammar (`FAILURES`,
`ERRORS`, `short test summary info`) rather than regex-scraping the summary
line. For each failing test it extracts:

- exact pytest `node_id`
- exception type and message
- the raising source frame
- a bounded traceback (`MAX_TRACEBACK_CHARS = 3_000`)

Every `TestReport` receives one `FailureCategory`, ranked most-structural-first:

1. `sandbox_error`
2. `timeout`
3. `collection_error`
4. `syntax_error`
5. `import_error`
6. `exception`
7. `assertion`
8. `no_tests_ran` (pytest exit code 5)
9. `unknown`
10. `none`

If a run has both a `SyntaxError` and an `AssertionError`, `syntax_error` wins
— fixing an assertion before the module parses is guesswork.

`TestReport.usable` and `TestReport.green` are kept separate on purpose: a
timeout or a broken sandbox produces `usable = False`, meaning nothing can be
concluded about the fix, which is distinct from the fix being wrong.

---

## Cache-aware cost accounting

In an agentic loop, the conversation prefix is re-sent on every turn. By turn
10, most input tokens are prompt-cache reads, while `usage.input_tokens` from
the Anthropic API is only the **uncached remainder**. Billing off
`usage.input_tokens` alone under-reports a run by an order of magnitude.

`codeagent/pricing.py` computes USD cost as:

$$\text{cost} = \frac{(\text{in}_{\text{uncached}} + 1.25\,\text{in}_{\text{cache\_write}} + 0.10\,\text{in}_{\text{cache\_read}}) \cdot P_{\text{in}} + \text{out} \cdot P_{\text{out}}}{10^6}$$

Any model absent from `PRICING` (such as `ScriptedClient`) returns `None` and
formats as `unknown`, never a misleading `$0.00`.

---

## Baseline-adjusted SWE-bench-lite grading

Reproducing 2022–2023 Python repositories on a modern host without per-instance
Docker images introduces a subtle failure mode: a handful of `PASS_TO_PASS`
tests may already fail at `base_commit` due to newer transitive dependencies.
Requiring those to pass would reject even the maintainer's gold patch.

`codeagent/bench/grading.py` handles this explicitly:

1. `measure_baseline()` applies `test_patch` before the agent starts, runs the
   graded test **files** (avoiding pytest usage errors on stale parametrised
   node ids), records `Baseline.passing` and `Baseline.already_failing`, and
   immediately calls `workspace.revert()` so the agent never sees `test_patch`.
2. After the agent finishes, `grade()` resets all paths touched by `test_patch`
   back to `base_commit` (making "do not edit tests" binding), re-applies
   `test_patch`, and requires every `FAIL_TO_PASS` test to pass and every
   baseline-passing `PASS_TO_PASS` test to still pass.
3. Any test that did not run counts as failed — silence is never a pass.
