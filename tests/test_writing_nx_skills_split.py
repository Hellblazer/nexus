# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shipped skill-authoring skill is generic; the nexus checkout's steps live in nexus's own skill (nexus-sby49 D1).

``conexus/skills/writing-nx-skills`` reaches every user, so it carries the process (frontmatter, skill types, cross-references,
promotion) and says "run your project's plugin-structure checks". The steps that only work in the nexus repository
(``tests/test_plugin_structure.py``, ``conexus/registry.yaml``, the SessionStart text) are in ``.claude/skills/conexus-plugin-authoring``.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "conexus" / "skills" / "writing-nx-skills"
OWN = ROOT / ".claude" / "skills" / "conexus-plugin-authoring" / "SKILL.md"

_NEXUS_ONLY = ("test_plugin_structure", "registry.yaml", "Hellblazer", "src/nexus", "_STANDALONE_SKILLS", "GUIDANCE_IMPERATIVE",
               "tests/", "nexus checkout", "BAD_KEYWORDS")


def test_the_shipped_skill_and_its_promotion_page_name_no_nexus_checkout_step() -> None:
    for page in (SHIPPED / "SKILL.md", SHIPPED / "promotion.md"):
        text = page.read_text(encoding="utf-8")
        assert len(text.splitlines()) > 30, f"{page} was not read"
        found = [t for t in _NEXUS_ONLY if t in text]
        assert not found, (page.name, found)


def test_the_shipped_skill_still_carries_the_generic_rule_and_points_to_the_project_checks() -> None:
    text = (SHIPPED / "SKILL.md").read_text(encoding="utf-8")
    assert "plugin-structure checks" in text
    for part in ("### Frontmatter", "### Skill Types", "### Cross-References", "## Promoting a Memory File"):
        assert part in text, part
    assert "promotion.md" in text
    assert "process is product" in (SHIPPED / "promotion.md").read_text(encoding="utf-8").lower() or "process or a specific" in (
        SHIPPED / "promotion.md").read_text(encoding="utf-8"), "the generic process-versus-specific rule stays shipped"


def test_nexuss_own_skill_holds_the_steps_that_left() -> None:
    text = OWN.read_text(encoding="utf-8")
    head = text.split("---", 2)[1]
    assert re.search(r"^name: conexus-plugin-authoring$", head, re.M) and re.search(r"^description: Use when ", head, re.M)
    assert re.search(r"^effort: (low|medium|high)$", head, re.M)
    for needle in ("tests/test_plugin_structure.py", "conexus/registry.yaml", "_STANDALONE_SKILLS", "GUIDANCE_IMPERATIVE", "Skill Routing"):
        assert needle in text, needle
