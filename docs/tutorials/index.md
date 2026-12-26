# Tutorials

Four hands-on walkthroughs covering the agent loop, workspace containment,
sandboxed pytest parsing, and SWE-bench-lite grading. Every tutorial runs
offline with no API key and no Docker.

| # | Tutorial | You will learn | Time |
| --- | --- | --- | --- |
| 01 | [Run the offline demo](offline-demo.md) | Watch the two-attempt failure-driven loop with `ScriptedClient` and inspect its artifacts | 5 min |
| 02 | [Workspace containment and tools](workspace-and-tools.md) | Path-escape rejection, ambiguous edit refusal, and git-backed diffs | 10 min |
| 03 | [Sandboxed pytest and failure parsing](sandbox-and-parsing.md) | `LocalSandbox` network isolation, `PytestRunner`, and `FailureCategory` | 10 min |
| 04 | [SWE-bench-lite selection and grading](swebench-grading.md) | Dataset breakdown, `EnvironmentSpec` pins, baseline measurement, and `--gold` | 15 min |

All commands assume you are at the repository root using the project's virtual
environment (`.venv/bin/python`).
