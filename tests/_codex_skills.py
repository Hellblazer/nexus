# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read a generated Codex skill as the model reads it in full (nexus-kw1qs).

A skill over ``SKILL_TARGET_BYTES`` is written as a stub SKILL.md plus numbered sibling parts (``full-skill-1.md`` and on) that hold
the rendered text, so a test of what a skill SAYS reads the parts joined when there are any. A test of the stub reads the SKILL.md.
"""
from __future__ import annotations

import re
from pathlib import Path

PART = re.compile(r"full-skill-(\d+)\.md")


def parts_of(skill_md: Path) -> list[Path]:
    """The part files beside *skill_md*, in order (empty for a skill that is written whole)."""
    found = [(int(m[1]), p) for p in skill_md.parent.iterdir() if (m := PART.fullmatch(p.name))]
    return [p for _, p in sorted(found)]


def skill_text(skill_md: Path) -> str:
    """The rendered text of the skill whose SKILL.md is *skill_md*: its parts joined when it has any, else the file itself."""
    parts = parts_of(skill_md)
    return "".join(p.read_text(encoding="utf-8") for p in parts) if parts else skill_md.read_text(encoding="utf-8")
