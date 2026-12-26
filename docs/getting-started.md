# Getting Started

This page takes you from a fresh clone to running the offline test suite and
the two-attempt offline demo in a few minutes. Nothing here needs an API key,
Docker, or network access.

!!! warning "Work in progress"
    Phases 0–7 are implemented and verified by 241 offline tests, and the
    SWE-bench-lite harness has been validated end-to-end with `--gold` on
    `pallets__flask-4992` (F2P 1/1, P2P 18/18). Live agent evaluation runs on
    SWE-bench-lite are pending an `ANTHROPIC_API_KEY`. See the
    [roadmap](roadmap.md).

---

## Requirements

- **Python 3.11 or later** (developed on 3.11).
- `anthropic >= 0.40.0` and `pytest >= 8.0.0` (from `requirements.txt`).
- **Docker** is optional: `--sandbox auto` uses Docker when a daemon answers
  and falls back to `LocalSandbox` (which uses unprivileged `unshare -rn` for
  network isolation on Linux).
- **`ANTHROPIC_API_KEY`** is only required for `codeagent solve` and non-gold
  `codeagent evaluate`.

## Install

```bash
git clone https://github.com/mamuncseru/Autonomous-Coding-Agent.git
cd Autonomous-Coding-Agent

python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

---

## Step 1: Run the test suite

```bash
.venv/bin/python -m pytest
```

You should see **241 passed**. The entire suite runs offline with no API key,
no Docker daemon, and no network:

- The model is replaced by `ScriptedClient`.
- `DockerSandbox` is tested against a fake `docker` CLI whose exact `argv` is
  asserted.
- The pytest failure parser is tested against **real** `pytest` output executed
  inside `LocalSandbox` rather than hand-written fixture strings.
- The SWE-bench grading tests build local repositories with git-generated
  `test_patch` diffs so patch application is genuinely exercised.

## Step 2: Run the offline demo

```bash
.venv/bin/python examples/offline_demo.py
```

The demo constructs a temporary repository with a real bug in `split_bill()`,
gives it to `CodingAgent` backed by `ScriptedClient` and `LocalSandbox`, and
runs the full loop. The first fix is deliberately plausible-but-wrong
(`round(total_cents / people)`), so Attempt 1 fails, the agent reads the parsed
`AssertionError`, and Attempt 2 distributes the remainder with `divmod`:

```text
==============================================================================
Autonomous coding agent — offline demo (no API key, no Docker)
==============================================================================

Repository : /tmp/codeagent-demo-ghhhj1u8/billing-repo
Issue      : split_bill() loses a penny when the total does not divide evenly
Sandbox    : local subprocess, network isolated: True

------------------------------------------------------------------------------
Attempt 1: FAIL  2 failed, 2 passed in 2.1s
           tests/test_core.py::test_uneven_split_keeps_every_penny
           AssertionError: assert 999 == 1000
           tests/test_core.py::test_uneven_split_favours_the_earlier_shares
           AssertionError: assert [333, 333, 333] == [334, 333, 333]
Attempt 2: PASS  4 passed in 0.2s
------------------------------------------------------------------------------

Outcome    : resolved after 2 attempt(s), 6 model call(s), 2s
Cost       : unknown (scripted model, so unpriced)
```

Every run writes four artifacts to its run directory: `events.jsonl`,
`patch.diff`, `summary.json`, and `transcript.md`.

## Step 3: Inspect the SWE-bench-lite selection

```bash
.venv/bin/python -m codeagent instances
```

On the first run this fetches the 300-row SWE-bench-lite split as plain JSON
from the HuggingFace datasets-server rows API and caches it under
`~/.cache/codeagent/swebench_lite.json`. Later runs work with `--offline`:

```text
10 instance(s):

 1. pytest-dev__pytest-11148           pytest-dev/pytest        v8.0    2023-06-29  F2P=2 P2P=129
 2. pytest-dev__pytest-11143           pytest-dev/pytest        v8.0    2023-06-26  F2P=1 P2P=114
 3. sphinx-doc__sphinx-11445           sphinx-doc/sphinx        v7.1    2023-05-28  F2P=2 P2P=8
 4. pallets__flask-5063                pallets/flask            v2.3    2023-04-14  F2P=2 P2P=54
 5. pallets__flask-4992                pallets/flask            v2.3    2023-02-22  F2P=1 P2P=18
 6. pylint-dev__pylint-7993            pylint-dev/pylint        v2.15   2022-12-27  F2P=1 P2P=10
 7. pylint-dev__pylint-7228            pylint-dev/pylint        v2.15   2022-07-25  F2P=2 P2P=10
 8. pylint-dev__pylint-7114            pylint-dev/pylint        v2.15   2022-07-03  F2P=1 P2P=56
 9. pylint-dev__pylint-7080            pylint-dev/pylint        v2.15   2022-06-28  F2P=2 P2P=120
10. sphinx-doc__sphinx-10451           sphinx-doc/sphinx        v5.1    2022-05-15  F2P=2 P2P=80
```

---

## What next

- Walk through the whole architecture in the [End-to-End Guide](end-to-end.md).
- Follow the four hands-on [Tutorials](tutorials/index.md).
- Read [Concepts](concepts.md) for the tool contracts, loop stop conditions,
  failure categories, and cost accounting.
