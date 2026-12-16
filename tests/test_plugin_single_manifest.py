# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: GH-1708; conexus/evals,.claude-plugin/marketplace.json
"""Each marketplace plugin ships exactly one manifest, at its root (GH #1708).

claude.ai account marketplaces refuse a plugin whose tree holds a second
``.claude-plugin/plugin.json`` (``marketplace_sync_multiple_manifests``), and
the plugin then never reaches Desktop chat or Cowork. Eight eval-fixture
plugins under ``conexus/evals`` carried one each from 8.5.15 to 8.10.0. Claude
Code loads a plugin without a manifest, naming it after its directory, so a
case-local eval plugin needs none.

The check reads the files git tracks, which is what the marketplace serves.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
MARKETPLACE = REPO_ROOT / ".claude-plugin" / "marketplace.json"
MANIFEST = ".claude-plugin/plugin.json"


def _plugin_dirs() -> list[str]:
    plugins = json.loads(MARKETPLACE.read_text(encoding="utf-8"))["plugins"]
    dirs = []
    for plugin in plugins:
        path = plugin["source"]["path"] if isinstance(plugin["source"], dict) else plugin["source"]
        dirs.append(path.removeprefix("./").rstrip("/"))
    return dirs


def _tracked_manifests(plugin_dir: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-files", "--", f"{plugin_dir}/"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    return [p for p in out if p == MANIFEST or p.endswith("/" + MANIFEST)]


def test_every_marketplace_plugin_has_exactly_one_manifest_at_its_root() -> None:
    dirs = _plugin_dirs()
    assert len(dirs) >= 4, f"expected the marketplace's plugins, found {dirs}"
    problems = []
    for plugin_dir in dirs:
        found = _tracked_manifests(plugin_dir)
        root = f"{plugin_dir}/{MANIFEST}"
        if found != [root]:
            problems.append(f"{plugin_dir}: {found or 'no manifest'}; only {root} may exist")
    assert not problems, "\n".join(problems)
