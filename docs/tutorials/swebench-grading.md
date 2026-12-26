# 04 · SWE-bench-lite selection and grading

`codeagent/bench/` loads SWE-bench-lite as plain JSON (cached under
`~/.cache/codeagent/swebench_lite.json`), filters to pytest-native repositories,
builds per-instance environments from `EnvironmentSpec`, measures a pre-agent
baseline, and grades against `FAIL_TO_PASS` and `PASS_TO_PASS`.

## Inspect the cached dataset

Run this snippet (after running `codeagent instances` once to populate the
cache):

```python
from collections import Counter
from codeagent.bench.dataset import (
    load_instances,
    select_instances,
    DEFAULT_SELECTION_REPOS,
)
from codeagent.bench.specs import is_supported, spec_for

instances = load_instances(allow_download=False)
supported = [i for i in instances if is_supported(i)]
default_pool = [i for i in supported if i.repo in DEFAULT_SELECTION_REPOS]
by_repo = Counter(i.repo for i in instances)

print(f"total={len(instances)}, pytest_supported={len(supported)}, default_pool={len(default_pool)}")
print("top repos:", by_repo.most_common(6))

for inst in select_instances(instances, count=5):
    spec = spec_for(inst)
    print(f"  {inst.instance_id:<28} v{inst.version:<5} pins={spec.pins[:2]}")
```

Observed output:

```text
total=300, pytest_supported=108, default_pool=47
top repos: [('django/django', 114), ('sympy/sympy', 77), ('matplotlib/matplotlib', 23), ('scikit-learn/scikit-learn', 23), ('pytest-dev/pytest', 17), ('sphinx-doc/sphinx', 16)]
  pytest-dev__pytest-11148     v8.0   pins=('hypothesis', 'xmlschema')
  pytest-dev__pytest-11143     v8.0   pins=('hypothesis', 'xmlschema')
  sphinx-doc__sphinx-11445     v7.1   pins=('docutils==0.20.1',)
  pallets__flask-5063          v2.3   pins=('werkzeug==2.2.3', 'jinja2==3.1.2')
  pallets__flask-4992          v2.3   pins=('werkzeug==2.2.3', 'jinja2==3.1.2')
```

## Validate environments with `--gold`

Before trusting any agent score on a host, apply each maintainer's own gold
patch to verify the environment reproduces cleanly:

```bash
.venv/bin/python -m codeagent evaluate --gold --instances pallets__flask-4992
```

In `--gold` mode the harness:

1. Checks out `base_commit` via a depth-1 fetch and builds a per-instance venv
   using `EnvironmentSpec` (plus `SETUPTOOLS_SCM_PRETEND_VERSION` so shallow
   checkouts do not break version checks).
2. Runs `measure_baseline()` with `test_patch` applied, then calls
   `workspace.revert()`.
3. Applies the maintainer's `patch` instead of calling the agent.
4. Resets test paths, re-applies `test_patch`, runs the test files, and grades
   every `FAIL_TO_PASS` and baseline-passing `PASS_TO_PASS` test.

If `--gold` fails on an instance, the environment is unsound and no agent
number from that instance means anything.
