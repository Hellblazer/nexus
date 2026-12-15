# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: GH-1705; codex/, scripts/build_codex_plugins.py
# class: U
"""Every relative Markdown link in a built Codex package resolves to a file inside that package.

The Codex build turns agents into skills and drops the agents/ directory, so a link
the Claude plugin keeps valid (agents/developer.md) can dead-end in the Codex one.
A link that starts with the plugin-root placeholder the built files use (``${PLUGIN_ROOT}/...``
or ``<plugin-root>/...``) is resolved against the package root and checked the same way.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"(?<!\!)\[[^\]\n]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1", re.M | re.S)
EXTERNAL = re.compile(r"^(?:[a-zA-Z][a-zA-Z0-9+.-]*:|#)")
#: The plugin-root placeholders the built Codex files carry; any other ``${...}`` or ``<...>`` target is a finding.
PLUGIN_ROOT = re.compile(r"^(?:\$\{[A-Z_]*PLUGIN_ROOT\}|<plugin-root>)/")


def dead_links(package: Path, *, rooted: list[str] | None = None) -> list[str]:
    """Links in *package* that do not resolve inside it; *rooted* collects the plugin-root-placeholder links examined."""
    found: list[str] = []
    for md in sorted(package.rglob("*.md")):
        text = FENCE.sub("", md.read_text(encoding="utf-8"))
        for target in LINK.findall(text):
            if EXTERNAL.match(target):
                continue
            base = md.parent
            if (m := PLUGIN_ROOT.match(target)) is not None:
                base, target_path = package, target[m.end():]
                if rooted is not None:
                    rooted.append(f"{md.relative_to(package)} -> {target}")
            else:
                target_path = target
            resolved = (base / target_path.split("#", 1)[0]).resolve()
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
    rooted: list[str] = []
    assert [d for package in packages for d in dead_links(package, rooted=rooted)] == []
    assert len(rooted) > 20, f"only {len(rooted)} plugin-root links examined"


def test_dead_link_finder_flags_a_missing_target_and_accepts_present_ones(tmp_path: Path) -> None:
    package = tmp_path.resolve()
    (package / "a").mkdir()
    (package / "a/here.md").write_text("x")
    (package / "a/doc.md").write_text(
        "[ok](here.md) [anchor](here.md#top) [web](https://x.y/z) [self](#s) [gone](../agents/developer.md)\n"
        "```\n[fenced](nope.md)\n```\n  - item\n\n    ```text\n    [indented](nope.md)\n    ```\n[out](../../escape.md)\n")
    assert dead_links(package) == ["a/doc.md -> ../agents/developer.md", "a/doc.md -> ../../escape.md"]


def test_dead_link_finder_resolves_a_plugin_root_target_against_the_package_root(tmp_path: Path) -> None:
    package = tmp_path.resolve()
    (package / "resources").mkdir()
    (package / "resources/shared.md").write_text("x")
    (package / "skills").mkdir()
    (package / "skills/doc.md").write_text(
        "[a](${PLUGIN_ROOT}/resources/shared.md) [b](<plugin-root>/resources/shared.md#top) "
        "[c](${CLAUDE_PLUGIN_ROOT}/resources/shared.md) [gone](${PLUGIN_ROOT}/resources/missing.md) "
        "[gone2](<plugin-root>/resources/missing.md) [esc](${PLUGIN_ROOT}/../outside.md) [other](${SOMETHING}/x.md)\n")
    rooted: list[str] = []
    assert dead_links(package, rooted=rooted) == [
        "skills/doc.md -> ${PLUGIN_ROOT}/resources/missing.md",
        "skills/doc.md -> <plugin-root>/resources/missing.md",
        "skills/doc.md -> ${PLUGIN_ROOT}/../outside.md",
        "skills/doc.md -> ${SOMETHING}/x.md",
    ]
    assert len(rooted) == 6
