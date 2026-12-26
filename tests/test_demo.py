"""The offline demo is part of the product, so it is tested like the rest of it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

DEMO = Path(__file__).resolve().parent.parent / "examples" / "offline_demo.py"


def test_the_demo_runs_green_without_a_key_or_docker(monkeypatch):
    """A demo that quietly stops working is worse than no demo."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp"}

    result = subprocess.run(
        [sys.executable, str(DEMO)],
        capture_output=True,
        text=True,
        timeout=600,
        env=env,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Attempt 1: FAIL" in result.stdout
    assert "Attempt 2: PASS" in result.stdout
    assert "resolved after 2 attempt(s)" in result.stdout
    # The fix in the patch is the real one, not the plausible-looking one.
    assert "divmod(total_cents, people)" in result.stdout
    assert "round(total_cents / people)" not in result.stdout.split("Final patch:")[-1]
