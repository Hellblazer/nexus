# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a workflow step's own ``run:`` body, and read a workflow's step order, from the parsed YAML.

A GitHub Actions ``run:`` text is inlined with its ``${{ ... }}`` expressions before the shell sees it. These helpers
do the same inlining (failing on an expression the caller did not supply, so a changed step shape is loud) and run
the result under ``bash``, so a test asserts what the step DOES for given inputs instead of what its text says.
The pattern is the one ``tests/test_dorny_guard_shell_logic.py`` established for the fail-loud guards.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

_GH_EXPR_RE = re.compile(r"\$\{\{\s*(.+?)\s*\}\}")


def load_workflow(name: str) -> dict:
    """The parsed workflow ``name`` (a file under ``.github/workflows``)."""
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def find_step(job: dict, needle: str) -> dict:
    """The one step of ``job`` whose name, ``run`` or ``uses`` mentions ``needle``."""
    hits = [s for s in job["steps"] if needle in f'{s.get("name", "")}\n{s.get("run", "")}\n{s.get("uses", "")}']
    assert len(hits) == 1, f"expected exactly one step mentioning {needle!r}, found {len(hits)}"
    return hits[0]


def step_index(job: dict, needle: str) -> int:
    """Position of the one step mentioning ``needle`` (same match as :func:`find_step`)."""
    return job["steps"].index(find_step(job, needle))


def render(run_text: str, values: dict[str, str]) -> str:
    """Inline every ``${{ expr }}`` from ``values``; an expression with no value raises ``KeyError``."""
    def repl(m: re.Match[str]) -> str:
        expr = m.group(1).strip()
        if expr not in values:
            raise KeyError(f"step references {expr!r} but the test supplied no value (have {sorted(values)})")
        return values[expr]

    return _GH_EXPR_RE.sub(repl, run_text)


def run_step(step: dict, values: dict[str, str] | None = None, *, cwd: Path | None = None,
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Execute ``step['run']`` under bash after inlining ``values``, as the runner would."""
    script = render(step["run"], values or {})
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=cwd, env=env, check=False)
