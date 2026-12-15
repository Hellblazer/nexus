"""tests/e2e/lib/drive_hook.sh runs a nexus.hooks module from a shell.

scripts/validate/04-hooks.sh smoke-tests the hook modules through it, so a
verb that returns must exit 0 and a missing module must exit non-zero.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DRIVE = ROOT / "tests" / "e2e" / "lib" / "drive_hook.sh"


def _drive(module: str, payload: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DRIVE), module],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_a_hook_verb_that_returns_exits_zero() -> None:
    event = {
        "session_id": "s",
        "tool_name": "Write",
        "tool_input": {"file_path": "/tmp/x", "content": "y"},
    }
    proc = _drive("auto_approve", event)
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert "AttributeError" not in proc.stderr


def test_a_missing_hook_module_exits_non_zero() -> None:
    proc = _drive("no_such_hook_module", {})
    assert proc.returncode != 0
    assert "ModuleNotFoundError" in proc.stderr
