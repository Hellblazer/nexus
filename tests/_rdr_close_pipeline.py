# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-8qmom; conexus/skills/rdr-close
# class: U
"""Run the rdr-close skill's body-change check exactly as the skill ships it.

The command is read out of ``conexus/skills/rdr-close/SKILL.md`` (the one line that starts with ``git diff HEAD --``), so
a test that uses it follows the shipped text and cannot drift from it. ``NNN`` in the skill's path is replaced by the
number of the file under test, and the command runs under ``sh`` in the repository's root.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

_SKILL = Path(__file__).resolve().parent.parent / "conexus" / "skills" / "rdr-close" / "SKILL.md"


def pipeline_lines() -> list[str]:
    """Every command line in the skill that diffs the RDR file against HEAD."""
    return [ln.strip() for ln in _SKILL.read_text(encoding="utf-8").splitlines() if ln.strip().startswith("git diff HEAD -- docs/rdr/")]


def close_pipeline(number: str = "001") -> str:
    lines = pipeline_lines()
    assert len(lines) == 1, f"expected exactly one body-change pipeline in the skill, found {len(lines)}"
    return re.sub(r"\bNNN\b", number, lines[0])


def run_close_pipeline(repo: Path, number: str = "001") -> str:
    """The pipeline's output for *repo*; the empty string means 'frontmatter-only, skip the reindex'."""
    done = subprocess.run(["sh", "-c", close_pipeline(number)], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout
