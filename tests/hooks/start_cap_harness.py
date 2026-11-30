# SPDX-License-Identifier: AGPL-3.0-or-later
"""A storage-free driver for the SubagentStart conexus hook, for the protocol and cap tests (RDR-261 Phase 1, nexus-y1ijm.2).

``test_subagent_start_byte_budget.py`` drives ``nexus.hooks.subagent_start.run`` in a child process with the live-state sections
seeded, and carries ``t2_tenant`` because the hook registers the dispatch with the engine. The tests here only read what the hook
emits, so the same driver runs with that one registration stubbed and mints no tenant. Everything else (the seeded T2 scan, the
seeded T1 index, the Knowledge Map cache, the account seam) is the budget test's own, imported rather than copied.

It lives in its own module because ``tests/hooks/`` modules are not shared by name and the driver text is derived from the budget
test's, so a change to that driver reaches here.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from tests._child_encoding import PYTHON_CHILD_ENCODING
from tests.hooks.budget_caps_harness import _project_at_caps
from tests.hooks.test_subagent_start_byte_budget import _CONEXUS_PY_DRIVER, _REAL_SHAPE_PAYLOAD, _seeded_env

_STUB_ANCHOR = "from nexus.hooks import subagent_start, t2_prefix_scan\n"
DRIVER = _CONEXUS_PY_DRIVER.replace(
    _STUB_ANCHOR, "from nexus.hooks import subagent_start, subagent_work, t2_prefix_scan\nsubagent_work.register_start = lambda data: None\n", 1)
assert DRIVER != _CONEXUS_PY_DRIVER, "the budget test's driver changed shape; the registration stub did not apply"

RULES_PATH = ".nexus/subagent-rules.md"
LISTED = (
    "nexus-code-review-expert", "nexus-substantive-critic", "nexus-deep-analyst", "nexus-codebase-deep-analyzer",
    "nexus-test-validator",
)


def emit(*, home: Path, cwd: Path, agent_type: str, user_settings: "dict | None" = None, timeout: float = 30) -> str:
    """The hook's emitted stdout (the JSON envelope), stripped of its trailing newline. The seeded state is the budget test's."""
    payload = json.dumps({**json.loads(_REAL_SHAPE_PAYLOAD), "agent_type": agent_type, "cwd": str(cwd)})
    result = subprocess.run(
        [sys.executable, "-c", DRIVER], input=payload, capture_output=True, text=True, encoding=PYTHON_CHILD_ENCODING,
        timeout=timeout, env=_seeded_env(home, str(cwd), user_settings), cwd=str(cwd),
    )
    assert result.returncode == 0, f"nexus.hooks.subagent_start exited {result.returncode}: {result.stderr}"
    return result.stdout.rstrip("\n")


def context(emitted: str) -> str:
    return json.loads(emitted)["hookSpecificOutput"]["additionalContext"]


def with_rules_keys(project: dict) -> dict:
    """*project* with the rules file and the five listed agent types added, as the Activation commit will set them."""
    return {**project, "subagent_rules": RULES_PATH, "subagent_rules_agents": list(LISTED)}


def capped_project() -> dict:
    return with_rules_keys(_project_at_caps())


__all__ = ["DRIVER", "LISTED", "RULES_PATH", "capped_project", "context", "emit", "with_rules_keys"]
