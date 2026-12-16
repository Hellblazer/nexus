# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: nexus-47zbg; scripts/select_affected_tests.py
# class: A
"""``RENDER_TESTS``: a change to a source ``scripts/build_codex_plugins.py`` renders into ``codex/`` selects the two codex tests.

Split from ``test_select_affected_tests.py`` (the test-file size cap); it uses that file's tree helpers.
"""
from __future__ import annotations

import pathlib

import pytest

import select_affected_tests as sat
from tests.scripts.test_select_affected_tests import REPO_ROOT, _sel, _write, tree  # noqa: F401 -- tree is a fixture


class TestRenderTests:
    """``codex/`` is rendered from the plugin trees by scripts/build_codex_plugins.py; the two tests that compare the
    render to the committed tree name the builder and ``codex/``, never what it reads (nexus-47zbg: a
    conexus/resources/agent-shared/ edit left codex/ stale and develop went red on 9e6ebf8c2e)."""

    RESIDUE = "tests/test_codex_residue.py"
    DISTRIBUTION = "tests/test_codex_distribution.py"

    @pytest.fixture()
    def render_tree(self, tree: pathlib.Path) -> pathlib.Path:
        for rel in sat.RENDER_TESTS:
            _write(tree, rel, "def test_the_render_matches_the_committed_tree():\n    pass\n")
        return tree

    def test_a_shared_resource_change_selects_both_codex_tests(self, render_tree: pathlib.Path) -> None:
        path = "conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        _write(render_tree, path, "# protocol\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE in got and self.DISTRIBUTION in got
        assert any("codex" in w for w in got[self.RESIDUE])

    def test_a_change_to_the_rendered_output_selects_both_codex_tests(self, render_tree: pathlib.Path) -> None:
        path = "codex/conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        _write(render_tree, path, "# protocol\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE in got and self.DISTRIBUTION in got

    @pytest.mark.parametrize("path", [
        "conexus/skills/rdr-gate/SKILL.md", "conexus/agents/developer.md", "prose-edit/skills/prose-edit/SKILL.md",
        "sn/.mcp.json", "scripts/codex/hooks.json", ".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json",
    ])
    def test_every_source_the_builder_reads_selects_them(self, render_tree: pathlib.Path, path: str) -> None:
        _write(render_tree, path, "x\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE in got and self.DISTRIBUTION in got, path

    @pytest.mark.parametrize("path", [
        "docs/architecture.md", "src/nexus/d.py", "conexus/hooks/hooks.json", "tool-spill/README.md", "conexus/CHANGELOG.md",
    ])
    def test_a_file_the_builder_does_not_read_selects_neither(self, render_tree: pathlib.Path, path: str) -> None:
        _write(render_tree, path, "x\n")
        got = _sel(render_tree, [path]).files
        assert self.RESIDUE not in got and self.DISTRIBUTION not in got, path

    def test_the_render_rule_survives_the_cap(self, render_tree: pathlib.Path) -> None:
        path = "conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        _write(render_tree, path, "# protocol\n")
        got = _sel(render_tree, [path], cap_pct=1.0)
        assert got.capped
        assert self.RESIDUE in got.files and self.DISTRIBUTION in got.files

    def test_the_real_tree_selects_both_for_a_shared_resource(self) -> None:
        path = "conexus/resources/agent-shared/CONTEXT_PROTOCOL.md"
        got = sat.select(REPO_ROOT, [path], base="HEAD", use_meta=False, use_docs=False)
        assert self.RESIDUE in got.files and self.DISTRIBUTION in got.files

    @pytest.mark.lint
    def test_the_render_map_names_real_tests_and_real_paths(self) -> None:
        """Every key is a test file, and every pattern that is not a per-plugin source slot (a plugin may lack a
        ``commands/`` or a ``registry.yaml``, and the builder lists whatever is tracked) names something in the tree:
        a typo would select nothing, silently."""
        slots = {f"{plugin}/{sub}" for plugin in ("conexus", "prose-edit") for sub in sat._CODEX_PLUGIN_SOURCES}
        slots.add("prose-edit/registry.yaml")
        checked = 0
        for test, patterns in sat.RENDER_TESTS.items():
            assert (REPO_ROOT / test).is_file(), test
            for p in patterns:
                if p in slots and not (REPO_ROOT / p).exists():
                    continue
                target = REPO_ROOT / p
                assert (target.is_dir() if p.endswith("/") else target.is_file()), p
                checked += 1
        assert checked >= 2 * 10, f"the check read only {checked} paths"
