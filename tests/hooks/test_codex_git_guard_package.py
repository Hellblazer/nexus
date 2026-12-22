# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-e7rm4; src/nexus/hooks/codex_git_guard.py, src/nexus/hooks/codex_plugin_root.py
"""Where the Codex Git guard looks for its scripts, and what it says when the package lacks some (nexus-e7rm4 review).

``PLUGIN_ROOT`` must be an absolute path (a relative one would be read against the hook's working directory, the repository the agent
works in), and a package missing any script its manifest lists, not only the rule script, gets the notice that the guard did not run
and which scripts are missing, because the rule script turns every rule off when its seatbelt import fails.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from nexus.hooks import codex_git_guard as guard
from nexus.hooks.codex_plugin_root import plugin_root
from tests.hooks.test_codex_git_guard import PACKAGE, TEXT_DENY, _isolated, _notice, payload  # noqa: F401 -- _isolated is an autouse fixture


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
    return monkeypatch


@pytest.mark.parametrize("value", ["", "   ", "relative/plugin", ".", "./hooks", "..", "~/plugin"])
def test_a_plugin_root_that_is_empty_blank_or_relative_counts_as_unset(clean_env: pytest.MonkeyPatch, value: str) -> None:
    clean_env.setenv("PLUGIN_ROOT", value)
    assert plugin_root() is None
    clean_env.setenv("CLAUDE_PLUGIN_ROOT", value)
    assert plugin_root() is None


def test_an_unusable_first_name_falls_to_the_second_and_an_absolute_one_is_taken(clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    clean_env.setenv("PLUGIN_ROOT", "relative/plugin")
    clean_env.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))
    assert plugin_root() == tmp_path
    clean_env.setenv("PLUGIN_ROOT", f"  {tmp_path / 'first'}  ")
    assert plugin_root() == tmp_path / "first", "surrounding blanks are trimmed and the first name wins"


def test_a_relative_plugin_root_does_not_run_the_script_found_under_the_working_directory(
        clean_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The hook's working directory is the agent's repository: a copy of the package planted there is not the one that runs."""
    shutil.copytree(PACKAGE, tmp_path / "planted")
    clean_env.chdir(tmp_path)
    clean_env.setenv("PLUGIN_ROOT", "planted")
    clean_env.setenv("CLAUDE_PLUGIN_ROOT", "planted")
    assert "PLUGIN_ROOT is not set" in _notice(guard.run(payload(TEXT_DENY, tmp_path)))


@pytest.fixture
def installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the rendered package, which the test may damage, as the installed one."""
    root = tmp_path / "installed"
    shutil.copytree(PACKAGE, root)
    monkeypatch.setenv("PLUGIN_ROOT", str(root))
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
    return root


def test_the_whole_package_is_not_reported_missing_anything(installed: Path) -> None:
    listed = json.loads((installed / "hooks/scripts-manifest.json").read_text(encoding="utf-8"))
    assert len(listed) == 9, "non-vacuity: the manifest lists the rule script and the eight it imports"
    assert guard.missing_scripts(installed / "hooks/scripts") == []


@pytest.mark.parametrize("rel", ["routing/_user_git_seatbelt.py", "routing/_lib.py", "_interpreter.py", "_audience.py"])
def test_a_package_missing_a_script_the_rule_script_imports_lets_the_command_run_and_names_it(installed: Path, rel: str, tmp_path: Path) -> None:
    (installed / "hooks/scripts" / rel).unlink()
    text = _notice(guard.run(payload(TEXT_DENY, tmp_path)))
    assert "did not run" in text and rel in text and "update the conexus plugin" in text, text
    assert guard.run(payload(TEXT_DENY, tmp_path, child=False)).stdout is None, "a parent's call gets no notice"


def test_several_missing_scripts_are_all_named(installed: Path, tmp_path: Path) -> None:
    for rel in ("_exec_path.py", "_endpoint_resolve.py"):
        (installed / "hooks/scripts" / rel).unlink()
    text = _notice(guard.run(payload(TEXT_DENY, tmp_path)))
    assert "_exec_path.py" in text and "_endpoint_resolve.py" in text, text


@pytest.mark.parametrize("manifest", [None, "not json", "[1]", '{"routing/subagent_git_write_requires_orchestrator.py": 1}'], ids=["absent", "text", "list", "rule-only"])
def test_a_package_with_no_usable_manifest_is_held_to_the_rule_script_alone(installed: Path, manifest: str | None, tmp_path: Path) -> None:
    path = installed / "hooks/scripts-manifest.json"
    path.unlink() if manifest is None else path.write_text(manifest, encoding="utf-8")
    (installed / "hooks/scripts/routing/_user_git_seatbelt.py").unlink()
    assert guard.missing_scripts(installed / "hooks/scripts") == []
    (installed / "hooks/scripts/routing/subagent_git_write_requires_orchestrator.py").unlink()
    assert guard.missing_scripts(installed / "hooks/scripts") == ["routing/subagent_git_write_requires_orchestrator.py"]
    assert "subagent_git_write_requires_orchestrator.py" in _notice(guard.run(payload(TEXT_DENY, tmp_path)))
