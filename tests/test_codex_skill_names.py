# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; skill names and descriptions across the three Codex plugins
# class: U
"""Skill names are unique across the plugins, and each skill fits Codex's metadata limits.

Codex namespaces a plugin skill as plugin:name, so a clash would not break loading
today, but a bare name in text, or a future flat listing, would then mean two skills.
The limits are the skill parser's (name 64, description 1024 characters).
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MAX_NAME, MAX_DESCRIPTION = 64, 1024


def _skills() -> list[tuple[str, str, dict]]:
    found = []
    for path in sorted((ROOT / "codex").glob("*/skills/*/SKILL.md")):
        meta = yaml.safe_load(path.read_text(encoding="utf-8").split("---", 2)[1])
        found.append((path.parents[2].name, path.parent.name, meta))
    return found


def test_a_skill_name_belongs_to_one_plugin() -> None:
    skills = _skills()
    assert {plugin for plugin, _, _ in skills} == {"conexus", "conexus-prose-edit", "sn"}
    assert len(skills) > 60
    clashes = {name: count for name, count in Counter(name for _, name, _ in skills).items() if count > 1}
    assert not clashes, clashes


def test_every_skill_fits_the_metadata_limits() -> None:
    for plugin, name, meta in _skills():
        assert meta["name"] == name and len(name) <= MAX_NAME, (plugin, name)
        assert 0 < len(meta["description"]) <= MAX_DESCRIPTION, (plugin, name, len(meta["description"]))
