# SWE-bench-lite evaluation

This guide covers listing instances, validating environments with `--gold`,
running the resumable evaluator, and rebuilding markdown reports.

## 1. List the selection

```bash
.venv/bin/python -m codeagent instances --count 10
```

By default, `select_instances()` picks the newest 10 instances from the 5
pure-Python pytest-native repositories (`DEFAULT_SELECTION_REPOS`:
`pytest-dev/pytest`, `sphinx-doc/sphinx`, `pallets/flask`, `pylint-dev/pylint`,
`psf/requests`). Override with `--instances id1,id2,...` or pass a local JSON
file with `--dataset path/to/file.json` (`--offline` forbids network fetches).

`hints_text` from SWE-bench is deliberately **not** loaded or passed to the
agent: it contains maintainer PR commentary and would turn the task into an
easier benchmark.

## 2. Validate environments first (`--gold`)

```bash
.venv/bin/python -m codeagent evaluate --gold --count 10 --output results/gold
```

`--gold` applies each maintainer's own patch instead of invoking the agent.
This requires no `ANTHROPIC_API_KEY`. Any instance whose gold patch fails to
resolve has an unsound environment on this host, so agent results from it
should not be trusted.

## 3. Run the agent evaluation

```bash
export ANTHROPIC_API_KEY="sk-ant-..."

.venv/bin/python -m codeagent evaluate \
  --count 10 \
  --workers 1 \
  --output results/run1 \
  --work-dir .cache/instances
```

Key operational properties of `codeagent/bench/evaluate.py`:

- **Resumable by default**: each finished instance is written immediately to
  `results.json`; re-running with the same `--output` skips completed instances
  (disable with `--no-resume`).
- **Isolated failures**: an unexpected exception on one instance is recorded as
  `harness_error` and does not abort the rest of the batch.
- **Per-instance artifacts**: each instance gets its own run directory with
  `events.jsonl`, `transcript.md`, `patch.diff`, and `summary.json`.

## 4. Rebuild `report.md`

```bash
.venv/bin/python -m codeagent report --results results/run1
```

This regenerates `results/run1/report.md` from `results/run1/results.json`
offline without re-running any instance.
