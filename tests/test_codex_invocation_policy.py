# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; scripts/build_codex_plugins.py skill invocation policy
# class: U
"""A Claude skill that is user-only stays user-only in Codex, through agents/openai.yaml."""
from __future__ import annotations

from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {"conexus": "conexus", "conexus-prose-edit": "prose-edit", "sn": "sn"}


def _user_only_sources() -> set[tuple[str, str]]:
    """(codex plugin, skill name) for every source command or skill that sets disable-model-invocation."""
    found = set()
    for plugin, directory in SOURCES.items():
        base = ROOT / directory
        for path in [*base.glob("commands/*.md"), *base.glob("skills/*/SKILL.md")]:
            front = path.read_text(encoding="utf-8").split("---\n", 2)[1]
            if re.search(r"^disable-model-invocation:\s*true\s*$", front, re.M):
                found.add((plugin, path.stem if path.parent.name == "commands" else path.parent.name))
    return found


def _rendered_policies() -> dict[tuple[str, str], object]:
    return {(p.parts[-5], p.parts[-3]): yaml.safe_load(p.read_text(encoding="utf-8"))
            for p in (ROOT / "codex").glob("*/skills/*/agents/openai.yaml")}


def test_every_user_only_source_skill_is_user_only_in_the_codex_tree() -> None:
    sources = _user_only_sources()
    assert len(sources) >= 10  # the ten commands and prose-edit; a smaller count means the scan found nothing
    rendered = _rendered_policies()
    assert set(rendered) == sources
    for key, config in rendered.items():
        assert config == {"policy": {"allow_implicit_invocation": False}}, key
        assert (ROOT / "codex" / key[0] / "skills" / key[1] / "SKILL.md").is_file(), key

