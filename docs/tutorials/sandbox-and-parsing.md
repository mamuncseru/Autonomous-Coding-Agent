# 03 · Sandboxed pytest and failure parsing

Untrusted edits never run in the agent's own process. `PytestRunner` executes
`pytest` inside a `Sandbox` (`DockerSandbox` or `LocalSandbox`) and parses the
raw output into a structured `TestReport`.

## Try it

Run this snippet from the repository root:

```python
import tempfile
from pathlib import Path
from codeagent.workspace import Workspace
from codeagent.config import SandboxConfig, SandboxKind
from codeagent.sandbox import LocalSandbox
from codeagent.testing import PytestRunner

with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / "repo"
    src.mkdir()
    (src / "conftest.py").write_text("")
    (src / "math_ops.py").write_text("def double(x):\n    return x + 1\n")
    (src / "test_math.py").write_text(
        "from math_ops import double\n\ndef test_double():\n    assert double(4) == 8\n"
    )
    ws = Workspace.create(src, Path(tmp) / "ws")
    with LocalSandbox(ws, SandboxConfig(kind=SandboxKind.LOCAL, timeout_seconds=30)) as sb:
        print("network_isolated:", sb.network_isolated)
        runner = PytestRunner(sb)
        report = runner.run()
        print("headline:", report.headline())
        print("category:", report.category.value, "usable:", report.usable, "green:", report.green)
        for f in report.failures:
            print("failure:", f.node_id, "|", f.exception_type, "|", f.message)
```

Observed output:

```text
network_isolated: True
headline: 1 failed in 0.2s
category: assertion usable: True green: False
failure: test_math.py::test_double | AssertionError | assert 5 == 8
```

## What `TestReport` gives the agent

- `network_isolated`: `LocalSandbox` probes whether unprivileged `unshare -rn`
  is permitted by the kernel and reports the truth rather than silently claiming
  isolation.
- `category`: ranked most-structural-first (`sandbox_error` → `timeout` →
  `collection_error` → `syntax_error` → `import_error` → `exception` →
  `assertion`).
- `usable` vs. `green`: a timeout or broken sandbox yields `usable = False` so
  the agent loop can bail out after two consecutive sandbox errors instead of
  blaming the fix.
- `report.render_for_model()`: formats the headline, failing node ids, raising
  frames, and bounded tracebacks (`MAX_TRACEBACK_CHARS = 3_000`,
  `MAX_DETAILED_FAILURES = 5`) into a compact tool result.
