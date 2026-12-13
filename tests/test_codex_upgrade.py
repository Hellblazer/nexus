# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade step only touches an installed, upstream Git marketplace."""
import json
from pathlib import Path
import subprocess

import pytest

from nexus import plugin_lockstep as plugins
from nexus.commands import upgrade as upgrade_command


@pytest.mark.parametrize("source", ["./snapshot", "https://example.org/other.git"])
def test_unrelated_or_local_marketplace_is_left_alone(tmp_path: Path, source: str) -> None:
    (tmp_path / "config.toml").write_text(
        f'[marketplaces.nexus-plugins]\nsource_type="git"\nsource="{source}"\n'
        '[plugins."conexus@nexus-plugins"]\nenabled=true\n'
    )
    assert plugins.converge_codex(home=tmp_path, dry_run=False, run=pytest.fail) is None


def test_codex_refreshes_once_and_checks_the_installed_version(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(
        '[marketplaces.nexus-plugins]\nsource_type="git"\nsource="https://github.com/Hellblazer/nexus.git"\n'
        '[plugins."conexus@nexus-plugins"]\nenabled=true\n'
        '[plugins."sn@nexus-plugins"]\nenabled=true\n'
    )
    calls = []
    installed = "0.1.0"

    def run(argv, **kwargs):
        assert kwargs["env"]["CODEX_HOME"] == str(tmp_path.resolve())
        calls.append(argv)
        rows = [{"pluginId": name + "@nexus-plugins", "version": installed} for name in ("conexus", "sn")]
        return subprocess.CompletedProcess(argv, 0, json.dumps({"installed": rows}))

    def upgrade(dry_run=False):
        return plugins.converge_codex(home=tmp_path, dry_run=dry_run, run=run, codex_path="/bin/codex")

    assert "would check" in upgrade(True)
    assert not calls
    assert "still behind" in upgrade()
    assert [c[2] for c in calls] == ["list", "marketplace", "list"]
    assert calls[1][-2:] == ["upgrade", "nexus-plugins"]
    installed = plugins.wheel_version()
    assert upgrade() is None
    assert calls[-1][2] == "list"


def test_upgrade_runs_codex_convergence(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(plugins, "converge_plugins", lambda **kw: None)
    monkeypatch.setattr(plugins, "render", lambda *args: None)
    monkeypatch.setattr(plugins, "retired_plugin_installs", lambda: [])
    monkeypatch.setattr(plugins, "converge_codex", lambda *, dry_run: f"Codex dry run {dry_run}")
    upgrade_command._converge_plugins(dry_run=True)
    assert "Codex dry run True" in capsys.readouterr().out


def test_codex_reports_unmatched_installations(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(
        '[marketplaces.nexus-plugins]\nsource_type="git"\nsource="https://github.com/Hellblazer/nexus.git"\n'
        '[plugins."conexus@nexus-plugins"]\nenabled=true\n'
    )

    def run(argv, **kwargs):
        assert argv[2] == "list"
        return subprocess.CompletedProcess(argv, 0, '{"installed": []}')

    notice = plugins.converge_codex(home=tmp_path, dry_run=False, run=run, codex_path="/bin/codex")
    assert notice and "could not match" in notice
