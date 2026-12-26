# 02 · Workspace containment and tools

The agent never touches the original repository. `Workspace.create()` makes a
git-backed copy, and `ToolRegistry.default()` exposes seven bounded tools whose
paths are resolved and checked against the workspace root.

## Try it

Run this snippet from the repository root:

```python
import tempfile
from pathlib import Path
from codeagent.workspace import Workspace
from codeagent.tools.base import ToolRegistry
from codeagent.config import ToolLimits

with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / "repo"
    src.mkdir()
    (src / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n\ndef sub(a, b):\n    return a - b\n"
    )
    ws = Workspace.create(src, Path(tmp) / "ws")
    reg = ToolRegistry.default(ws, ToolLimits())

    # 1. Path escape is rejected
    r_escape = reg.invoke("read_file", {"path": "../secret.txt"})
    print("escape:", r_escape.is_error, "|", r_escape.text)

    # 2. Ambiguous edit_file is refused with the match count
    r_ambig = reg.invoke(
        "edit_file",
        {"path": "calc.py", "old_string": "return a - b", "new_string": "return a + b"},
    )
    print("ambiguous:", r_ambig.is_error, "|", r_ambig.text)

    # 3. Unique context succeeds and shows the updated file
    r_ok = reg.invoke(
        "edit_file",
        {
            "path": "calc.py",
            "old_string": "def add(a, b):\n    return a - b",
            "new_string": "def add(a, b):\n    return a + b",
        },
    )
    print("unique:", r_ok.is_error, "|", r_ok.text)
    print("diff:\n" + ws.diff())
```

Observed output:

```text
escape: True | Error: path escapes the workspace: ../secret.txt
ambiguous: True | Error: old_string appears 2 times in calc.py. Add surrounding context to make it unique, or pass replace_all=true if every occurrence should change.
unique: False | Edited calc.py (1 replacement(s)).
Now reads:
     1	def add(a, b):
     2	    return a + b
     3	
     4	def sub(a, b):
     5	    return a - b
diff:
diff --git a/calc.py b/calc.py
index 496e925..6cddd28 100644
--- a/calc.py
+++ b/calc.py
@@ -1,5 +1,5 @@
 def add(a, b):
-    return a - b
+    return a + b
 
 def sub(a, b):
     return a - b
```

## Why these two refusals matter

- **Errors are feedback, not crashes**: both failures return `is_error = True`
  with an actionable message instead of raising out of the agent loop.
- **No silent mis-edits**: refusing an ambiguous `edit_file` prevents the model
  from accidentally patching `sub()` instead of `add()`.
- **Clean git diff**: `ws.diff()` always returns the exact unified diff against
  the workspace's baseline commit, and `ws.revert()` restores the clean state.
