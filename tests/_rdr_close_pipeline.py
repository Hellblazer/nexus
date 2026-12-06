# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-8qmom; conexus/skills/rdr-close
# class: U
"""Run the rdr-close skill's body-change check exactly as the skill ships it.

The check is the one fenced ``bash`` block in ``conexus/skills/rdr-close/SKILL.md`` that diffs the RDR file against HEAD,
read from the skill so a test that uses it follows the shipped text and cannot drift from it. ``NNN`` in the block is
replaced by the number of the file under test, ``$RDR_DIR`` is set in the environment (as the skill's Path Detection
section sets it), and the block runs under ``sh`` in the repository's root.

The block's signal is its output, not its exit status: ``FRONTMATTER ONLY`` means skip the reindex, ``BODY CHANGED`` plus
the first changed line means reindex the file named on the ``FILE:`` line, and a line starting ``STOP`` means the check could not be read (no single file, or
no diff to read) and the caller must look. The block prints the resolved path on a ``FILE:`` line, because the model runs
each fenced block as its own shell call and no variable survives to the next one.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

_SKILL = Path(__file__).resolve().parent.parent / "conexus" / "skills" / "rdr-close" / "SKILL.md"


def check_blocks() -> list[str]:
    """Every fenced bash block in the skill that diffs an RDR file against HEAD."""
    text = _SKILL.read_text(encoding="utf-8")
    blocks = re.findall(r"```bash\n(.*?)```", text, re.DOTALL)
    return [b for b in blocks if "git diff HEAD" in b]


def check_block(number: str = "001") -> str:
    blocks = check_blocks()
    assert len(blocks) == 1, f"expected exactly one body-change block in the skill, found {len(blocks)}"
    return re.sub(r"\bNNN\b", number, blocks[0])


SKIP = "FRONTMATTER ONLY: skip the reindex\n"


def run_close_check(repo: Path, number: str = "001", rdr_dir: str = "docs/rdr") -> str:
    """The block's full output for *repo*: a ``FILE: <path>`` line, then one verdict line (or a ``STOP`` line)."""
    env = {**os.environ, "RDR_DIR": rdr_dir}
    done = subprocess.run(["sh", "-c", check_block(number)], cwd=repo, env=env, capture_output=True, text=True)
    return done.stdout


def run_close_pipeline(repo: Path, number: str = "001", rdr_dir: str = "docs/rdr") -> str:
    """The block's verdict, without the ``FILE:`` line: ``SKIP`` for frontmatter-only, ``BODY CHANGED: <diff line>`` or a ``STOP`` line."""
    return "".join(ln for ln in run_close_check(repo, number, rdr_dir).splitlines(keepends=True) if not ln.startswith("FILE: "))
