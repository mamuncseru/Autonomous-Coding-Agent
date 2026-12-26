# Running on a real repository

`python -m codeagent solve` points the agent at any local git repository and
issue description. It requires `ANTHROPIC_API_KEY` in the environment.

## Basic invocation

```bash
export ANTHROPIC_API_KEY="sk-ant-..."

.venv/bin/python -m codeagent solve \
  --repo /path/to/repo \
  --issue "split_bill() drops remainder pennies on uneven splits"
```

For multi-line issue descriptions, pass `--issue-file path/to/issue.md` instead
of `--issue`.

## Useful flags

Global flags go before the subcommand (`solve`), subcommand flags go after:

```bash
.venv/bin/python -m codeagent \
  --model claude-opus-5 \
  --max-attempts 8 \
  --sandbox auto \
  --test-timeout 600 \
  --runs-dir runs \
  solve \
  --repo /path/to/repo \
  --issue-file issue.md \
  --run-id my-fix-01
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `--model` | `claude-opus-5` | Anthropic model id (see `PRICING` in `codeagent/pricing.py`) |
| `--max-attempts` | `8` | Hard cap on full `pytest` runs |
| `--sandbox` | `auto` | `auto` (Docker if daemon answers, else local), `docker`, or `local` |
| `--docker-image` | `python:3.11-slim` | Container image when using `DockerSandbox` |
| `--test-timeout` | `600.0` | Wall-clock timeout in seconds per test command |
| `--runs-dir` | `runs` | Parent directory for run outputs |

## Run outputs

Your original repository at `--repo` is never modified. Each run creates
`runs/<run-id>/` containing:

- `workspace/` — the git-backed copy holding the best attempt's diff
- `patch.diff` — the final unified diff ready for `git apply`
- `events.jsonl` — replayable event log with contiguous step ids
- `transcript.md` — human-readable trace of model thoughts, tools, and attempts
- `summary.json` — stop reason, attempt count, token usage, USD cost, wall time

The exit code is `0` if `result.resolved` is `True`, and `1` otherwise.
