# 01 · Run the offline demo

`examples/offline_demo.py` exercises the entire `CodingAgent` loop — workspace
copy, tool execution, sandboxed `pytest`, structured failure parsing, second
attempt recovery, and run logging — without an API key or Docker.

## Run it

```bash
.venv/bin/python examples/offline_demo.py
```

Observed output:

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

Final patch:

    diff --git a/billing/core.py b/billing/core.py
    index b085a76..177da44 100644
    --- a/billing/core.py
    +++ b/billing/core.py
    @@ -8,5 +8,5 @@ def split_bill(total_cents, people):
         """
         if people <= 0:
             raise ValueError("split_bill() needs at least one person")
    -    share = total_cents // people
    -    return [share] * people
    +    share, remainder = divmod(total_cents, people)
    +    return [share + 1] * remainder + [share] * (people - remainder)


Artifacts written to /tmp/codeagent-demo-ghhhj1u8/run:
  events.jsonl
  patch.diff
  summary.json
  transcript.md

Demo finished: the first fix failed, the agent read the failure, the second passed.
```

## What happened inside the loop

1. **Workspace copy**: `Workspace.create(source, scratch / "workspace")` copied
   `billing-repo` and created a git baseline commit so `workspace.diff()` tracks
   every edit.
2. **Explore**: `ScriptedClient` called `grep(pattern="def split_bill")` and
   `read_file(path="billing/core.py")`.
3. **Attempt 1 (fails on purpose)**: the script applied the plausible-but-wrong
   fix `round(total_cents / people)` and called `run_tests()`. `LocalSandbox`
   ran `pytest` inside an isolated network namespace (`network_isolated: True`)
   and returned two parsed `AssertionError` failures.
4. **Attempt 2 (recovers)**: the script replaced the rounding logic with
   `divmod(total_cents, people)` and called `run_tests()` again. All 4 tests
   passed, stopping the loop with `StopReason.RESOLVED`.
5. **Artifacts**: `RunLogger` wrote `events.jsonl`, `transcript.md`,
   `patch.diff`, and `summary.json`, and the demo asserted `result.resolved` and
   `result.attempts_used == 2` before cleaning up its temp directory.
