# Autonomous coding agent

An agent that takes a repository and an issue, finds the bug, fixes it, and **proves it
by running the tests** — in a sandbox, reading the failures, and trying again up to
eight times. Every step is logged. It is evaluated on SWE-bench-lite with official
grading.

```
issue ─▶ explore (grep/read) ─▶ edit ─▶ run pytest in a sandbox ─▶ read failures ─┐
             ▲                                                                    │
             └────────────────────── up to 8 attempts ◀───────────────────────────┘
```

The loop is not "ask the model for a patch and hope". The model gets real tools, its
edits land on a real checkout, and the only thing that decides whether it is done is
whether the test suite goes green.

---

## Quick start

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt

# The whole loop with no API key and no Docker: the obvious fix fails,
# the agent reads the failure, the second fix passes.
.venv/bin/python examples/offline_demo.py

# Fix a real issue in a real repository (needs ANTHROPIC_API_KEY)
.venv/bin/python -m codeagent solve --repo /path/to/repo --issue "..."

# The benchmark
.venv/bin/python -m codeagent instances                 # what would be evaluated
.venv/bin/python -m codeagent evaluate --gold           # validate the environments
.venv/bin/python -m codeagent evaluate --count 10       # run the agent
```

---

## How it works

### The tools

The agent gets seven tools over a **copy** of the repository (the original is never
touched) plus `run_tests`. Every path is resolved and then checked against the workspace
root, so `..`, symlinks pointing outward, and absolute paths are rejected by the same
check.

| Tool | What it does | Notable behaviour |
| --- | --- | --- |
| `list_dir` | Directory listing, 1–3 levels | Skips `.git`, caches, `node_modules` |
| `read_file` | Line-numbered read, optional range | Refuses binaries; caps at 400 lines and says where to resume |
| `grep` | Regex across the repo | Glob- and path-filtered; caps matches and says how to narrow |
| `find_files` | Filename glob | Matches full path or bare name |
| `edit_file` | Exact string replace | **Refuses an ambiguous match** and reports the count |
| `create_file` | Write a whole file | Creates parents; says whether it overwrote |
| `apply_patch` | Unified diff | Atomic — a failed hunk writes nothing |
| `run_tests` | pytest in the sandbox | No arguments = full run = **one attempt**; node ids = free exploration |

Every failure comes back as a `tool_result` with `is_error: true` — a bad regex is
feedback, not a crash. Results are capped at three levels so no single call can eat the
context window.

### The loop

`run_tests` being a tool is what makes an "attempt" a concrete thing: one full run of
the suite, not a turn counter. The controller stops when:

| Stop reason | Meaning |
| --- | --- |
| `resolved` | The suite went green |
| `attempts_exhausted` | Eight full runs, still red |
| `stagnated` | Identical diff **and** identical failures three times (with a warning first) |
| `tool_budget_exhausted` | Exploring long past the budget without testing |
| `model_finished` | The model stopped working, after being prodded once |
| `sandbox_failure` | Two consecutive sandbox failures — no conclusion is possible |
| `model_error` | The model call failed |

The deliverable is the **best** attempt's diff, not whatever was on disk when the run
ended: green wins, then a usable run, then fewer failures, then earlier. A run that
improves and then regresses still hands back the good version.

### The sandbox

pytest runs code the agent just wrote, against tests the agent could also have touched.
That is untrusted by construction, so it never runs in the agent's own process.

| | `DockerSandbox` | `LocalSandbox` |
| --- | --- | --- |
| Isolation | Container, `--network none`, `--memory`/`--memory-swap`, `--cpus`, `--user`, `--init` | Subprocess, empty network namespace via unprivileged `unshare -rn` |
| Filesystem | Workspace bind-mounted at `/workspace` | The workspace directory itself |
| Limits | Docker cgroups + in-container `timeout` | `RLIMIT_AS`, `RLIMIT_CPU`, `RLIMIT_CORE`, wall-clock kill of the whole process group |
| Environment | Scrubbed, throwaway `HOME` | Scrubbed, throwaway `HOME` |
| Lifetime | One long-lived container per run, so a `pip install -e .` survives across commands | One process per command |

`--sandbox auto` prefers Docker and falls back; `--sandbox docker` fails loudly rather
than silently running tests on the host.

**What the local backend does not give you**: a filesystem boundary. The tests can read
anything the invoking user can read, and write anywhere that user can write. It reports
`network_isolated` honestly if the kernel refuses the namespace. Use Docker when the
repository is not one you trust.

### Reading the failures

The parser works off pytest's section grammar, not the "1 failed, 2 passed" line. For
each failing test it recovers the node id, the exception type and message, and the frame
that raised, and assigns a `FailureCategory`. Categories are ranked
**most-structural-first**, so a syntax error outranks a failing assertion in the same run
— fixing the assertion first would be guesswork.

`usable` and `green` are kept apart on purpose: a timeout or a broken sandbox means we
cannot conclude anything about the fix, which is different from the fix being wrong.

### What gets logged

Every run writes four files:

| File | What it is |
| --- | --- |
| `events.jsonl` | Every model turn, tool call, tool result, and attempt — ordered, timestamped, contiguous step ids (a gap means a lost event) |
| `transcript.md` | The same run for a human who wants to know what the agent was thinking at attempt 4 |
| `patch.diff` | The deliverable |
| `summary.json` | Outcome, attempts, tokens, cost, wall time — the row that feeds the results table |

Payloads are scrubbed for key-shaped strings before anything is written.

**Cost** is computed off `total_input_tokens` with cache writes at 1.25× and cache reads
at 0.1×. In an agentic loop the conversation is re-sent every turn, so by the tenth turn
most of the input is a cache read; billing off `usage.input_tokens` — which is only the
*uncached remainder* — under-reports a run by an order of magnitude. An unpriced model
reports `unknown`, not a confident zero.

---

## The benchmark

### Instances

Loaded over the HuggingFace datasets-server rows API — plain JSON, cached to
`~/.cache/codeagent`, no `datasets`/`pyarrow` for 300 rows. `hints_text` is deliberately
**not** carried: it is maintainer commentary from the real pull request, and feeding it
to the agent would be grading an easier task.

### Which instances, and why

SWE-bench-lite's test identifiers are not uniform:

| Repos | Identifier | Runner |
| --- | --- | --- |
| requests, pytest, sphinx, pylint, flask, seaborn, xarray, matplotlib, scikit-learn, astropy | `tests/test_x.py::TestC::test_y` | pytest |
| django (114 instances) | `test_y (module.TestC)` | `tests/runtests.py` |
| sympy (77 instances) | `test_y` | `bin/test` |

This harness drives pytest. django and sympy need a different runner *and* a different
output parser each; rather than run the wrong command and score a spurious failure, the
harness detects the identifier format and reports `unsupported`. Evaluation is drawn
from the **57 pytest-native instances**, newest first — the newest ones are the ones
whose dependencies still resolve on a current Python.

That selection is deterministic and biased, and the bias is a property of the
environment rather than of the agent. It is stated in the results instead of hidden; a
uniform random sample of SWE-bench-lite would mostly measure whether a 2014 package
still installs. `--instances a,b,c` overrides it.

### Environments

`pip install -e .` on a 2023 Flask commit pulls today's Werkzeug, and the package fails
to import before a single test runs. So each instance gets its own venv built from an
`EnvironmentSpec`: the repository's own pinned test requirements (which are pinned as of
the base commit, exactly what we want) followed by contemporaneous runtime pins.

One trap worth naming: a depth-1 fetch has no tags, so `setuptools_scm` falls back to
`0.1.dev1+g<sha>`. That is cosmetic until a project checks its own version — pytest does,
via `minversion` in `pyproject.toml` — at which point *every* test run in that repo
aborts with a usage error and the instance scores 0/129 for reasons that have nothing to
do with the fix. `SETUPTOOLS_SCM_PRETEND_VERSION` is set from the version the dataset
already knows.

### Grading

The official `test_patch` is applied **after** the agent is done, and the test paths are
reset to their base state first. The agent is told not to edit tests; this is what makes
that binding.

`FAIL_TO_PASS` tests usually do not exist in the repository at the base commit — they
arrive with the test patch. That is the point: the agent works from the issue text and
cannot tune its fix to the assertions it will be judged on.

An instance is **resolved** only if every `FAIL_TO_PASS` test passes *and* every
`PASS_TO_PASS` test still passes. A test that did not run counts as failed — silence is
not a pass.

### Validating the harness before believing it

```bash
.venv/bin/python -m codeagent evaluate --gold
```

This applies each maintainer's own patch instead of running the agent. If the gold patch
does not resolve an instance, the environment here is unsound and **no agent number from
that instance means anything**. Results are in [`results/`](results/).

---

## Results

See [`results/`](results/) for the generated report, and
[`ROADMAP.md`](ROADMAP.md) for build status.

---

## Testing

```bash
.venv/bin/python -m pytest
```

The suite runs offline: no API key, no Docker, no network. The model is replaced by
`ScriptedClient`, Docker by a fake CLI whose argv is asserted exactly, and the SWE-bench
grading tests build their instance locally with a git-generated `test_patch` — a
hand-written diff that silently failed to apply would make every grading assertion
vacuous.

The pytest parser is tested against **real** pytest output from the sandbox rather than
fixture strings, because the whole loop depends on it being right.

---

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
```
