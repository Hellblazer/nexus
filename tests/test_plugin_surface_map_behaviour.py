# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``SURFACE_BY_PLUGIN`` is for: a change under a marketplace plugin's surface is drift the ledger check sees.

``tests/test_plugin_release_drift_ledger.py`` diffs each plugin's pinned tag against HEAD over that plugin's own entry in
``SURFACE_BY_PLUGIN`` (``_drifted_paths``). A plugin that ships in ``marketplace.json`` with no entry is invisible to the
check: its hooks change on develop, nothing is declared, nothing fails (the sn gap the map was made to close). So for each
plugin the real marketplace lists, this builds a small repo with the plugin pinned at a tag, changes a file under each of
its surface prefixes, and runs the ledger's own check in block mode: it must refuse, naming every changed file.
"""
from __future__ import annotations

import json
import pathlib
import subprocess

import ledger_mode
import plugin_channel
import plugin_surface
import pytest

from tests import test_plugin_release_drift_ledger as drift

#: Where the ledger sits in a tree, taken from the check's own constants, so the fixture worlds put it where the check reads it.
_LEDGER_REL = drift.LEDGER.relative_to(drift.REPO_ROOT)


def _marketplace_plugins() -> list[str]:
    """The plugins the ledger check examines: those marketplace.json pins at a ref (``_pinned_refs`` asserts it finds one)."""
    return sorted(drift._pinned_refs())


def _probe(prefix: str) -> str:
    """A file the surface prefix covers: a directory prefix takes a new file, an exact path is itself."""
    return prefix + "probe.txt" if prefix.endswith("/") else prefix


def _world(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, plugin: str, paths: list[str]) -> None:
    """A repo with *plugin* pinned at v9.9.0, an empty ledger, and every path changed after the tag."""
    repo = tmp_path / "world"
    repo.mkdir()

    def run(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    def write(rel: str, content: str) -> None:
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(content, encoding="utf-8")

    run("init", "-q", "-b", "main")
    run("config", "user.email", "test@test.invalid")
    run("config", "user.name", "test")
    for rel in paths:
        write(rel, "v1\n")
    market = {"plugins": [{"name": plugin, "source": {"source": "git-subdir", "ref": "v9.9.0"}}]}
    write(".claude-plugin/marketplace.json", json.dumps(market))
    write(str(_LEDGER_REL), "# Pending\n")
    write("pyproject.toml", '[project]\nname = "w"\nversion = "9.9.0"\n')
    run("add", ".")
    run("commit", "-q", "-m", "baseline")
    run("tag", "v9.9.0")
    for rel in paths:
        write(rel, "v2 changed after the tag\n")
    run("add", ".")
    run("commit", "-q", "-m", "later develop")
    monkeypatch.setattr(drift, "REPO_ROOT", repo)
    monkeypatch.setattr(drift, "MARKETPLACE", repo / ".claude-plugin" / "marketplace.json")
    monkeypatch.setattr(drift, "LEDGER", repo / _LEDGER_REL)


@pytest.mark.parametrize("plugin", _marketplace_plugins())
def test_a_change_under_each_marketplace_plugins_surface_is_refused_as_undeclared_drift(
    plugin: str, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefixes = drift.SURFACE_BY_PLUGIN.get(plugin, ())
    assert prefixes, (
        f"marketplace.json ships {plugin!r} but SURFACE_BY_PLUGIN has no entry for it: a change to its hooks or skills "
        "is pinned out of every session exactly like conexus's, and the ledger check would never see it. Add a surface."
    )
    paths = [_probe(p) for p in prefixes]
    _world(tmp_path, monkeypatch, plugin, paths)
    monkeypatch.setenv(ledger_mode.ENV, "block")  # this pins what BLOCK mode refuses, whatever the run's mode
    with pytest.raises(AssertionError) as refused:
        drift.test_every_drifted_file_is_declared_in_the_ledger()
    unseen = [p for p in paths if p not in str(refused.value)]
    assert not unseen, f"the ledger check refused but did not name {unseen}: part of {plugin}'s surface is not watched"


def test_codex_marketplace_packages_participate_in_release_checks() -> None:
    catalog = ".agents/plugins/marketplace.json"
    entries = json.loads((drift.REPO_ROOT / catalog).read_text())["plugins"]
    assert entries
    targets = [(entry["name"], entry["source"]["path"].removeprefix("./") + "/plugin.json") for entry in entries]
    for plugin, path in [("conexus", catalog), *targets]:
        assert plugin_surface.matches(path), path
        assert plugin_channel.is_channel_path(path), path
        assert any(path == prefix or (prefix.endswith("/") and path.startswith(prefix))
                   for prefix in plugin_surface.SURFACE_BY_PLUGIN[plugin]), (plugin, path)
