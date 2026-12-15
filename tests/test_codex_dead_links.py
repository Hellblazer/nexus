# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: GH-1705; codex/, scripts/build_codex_plugins.py
# class: U
"""Every relative Markdown link in a built Codex package resolves to a file inside that package.

The Codex build turns agents into skills and drops the agents/ directory, so a link
the Claude plugin keeps valid (agents/developer.md) can dead-end in the Codex one.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"(?<!\!)\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1", re.M | re.S)
EXTERNAL = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|#|\$\{|<)")


def dead_links(package: Path) -> list[str]:
    found: list[str] = []
    for md in sorted(package.rglob("*.md")):
        text = FENCE.sub("", md.read_text(encoding="utf-8"))
        for target in LINK.findall(text):
            if EXTERNAL.match(target):
                continue
            resolved = (md.parent / target.split("#", 1)[0]).resolve()
            if not (resolved.is_relative_to(package) and resolved.exists()):
                found.append(f"{md.relative_to(package)} -> {target}")
    return found


def test_codex_packages_have_no_dead_relative_links(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(tmp_path),
                    "--skip-ref-check"], cwd=tmp_path, check=True)
    packages = [p.resolve() for p in sorted((tmp_path / "codex").iterdir()) if p.is_dir()]
    assert len(packages) == 3
    checked = sum(1 for package in packages for _ in package.rglob("*.md"))
    assert checked > 50, f"only {checked} Markdown files examined"
    assert [d for package in packages for d in dead_links(package)] == []


def test_dead_link_finder_flags_a_missing_target_and_accepts_present_ones(tmp_path: Path) -> None:
    package = tmp_path.resolve()
    (package / "a").mkdir()
    (package / "a/here.md").write_text("x")
    (package / "a/doc.md").write_text(
        "[ok](here.md) [anchor](here.md#top) [web](https://x.y/z) [self](#s) [gone](../agents/developer.md)\n"
        "```\n[fenced](nope.md)\n```\n  - item\n\n    ```text\n    [indented](nope.md)\n    ```\n[out](../../escape.md)\n")
    assert dead_links(package) == ["a/doc.md -> ../agents/developer.md", "a/doc.md -> ../../escape.md"]
