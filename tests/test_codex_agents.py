# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.6; src/nexus/codex_agents.py, src/nexus/commands/codex_cmd.py
# class: U
"""Setup installs the generated Codex agent profiles (RDR-268 Step 9).

A Codex plugin cannot ship agents (the plugin loader reads skills, hooks and servers; the roles come from
``<config folder>/agents`` of the user layer and of a trusted project layer, ``codex-rs/agent-roles/src/loader.rs``
``discover_agent_roles_in_dir`` at rust-v0.177.4). The generated ``agents/*.toml`` of the cached plugin are therefore
copied into ``~/.codex/agents`` (or a project's ``.codex/agents``) with a marker on their first line. A file with the
marker is ours: refreshed, pruned when a release drops the role, removed by ``--remove``. A file without it is the user's
and is never written, pruned or removed. Every test writes into a temporary ``CODEX_HOME``.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus import codex_agents as agents
from nexus import codex_servers as servers
from nexus.cli import main

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402
GENERATED = {"conexus": ROOT / "codex/conexus/agents", "conexus-prose-edit": ROOT / "codex/conexus-prose-edit/agents"}
ALL = sorted(p.name for d in GENERATED.values() for p in d.glob("*.toml"))


def make_home(tmp_path: Path, *, plugins: tuple[str, ...] = ("conexus", "conexus-prose-edit"), version: str = "8.8.0",
              name: str = "codex-home") -> Path:
    """A CODEX_HOME whose plugin cache holds the rendered plugins' agent files, as `codex plugin add` leaves it."""
    home = tmp_path / name
    home.mkdir()
    for plugin in plugins:
        root = home / "plugins/cache/nexus-plugins" / plugin / version
        shutil.copytree(GENERATED[plugin], root / "agents")
    (home / "config.toml").write_text("".join(f'[plugins."{p}@nexus-plugins"]\nenabled = true\n' for p in plugins),
                                      encoding="utf-8")
    return home


def installed(home: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted((home / "agents").glob("*.toml"))}


def test_install_copies_every_generated_profile_byte_for_byte(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    result = agents.sync_agents(home)
    assert result.status == "written" and result.directory == home / "agents"
    assert len(ALL) == 11 and sorted(result.written) == ALL
    for d in GENERATED.values():
        for path in d.glob("*.toml"):
            assert (home / "agents" / path.name).read_bytes() == path.read_bytes()
    assert all(text.startswith(agents.MARKER) for text in installed(home).values())


def test_a_second_install_changes_nothing(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    agents.sync_agents(home)
    stamps = {p: p.stat().st_mtime_ns for p in (home / "agents").glob("*.toml")}
    again = agents.sync_agents(home)
    assert again.status == "unchanged" and not again.written and not again.removed
    assert stamps == {p: p.stat().st_mtime_ns for p in (home / "agents").glob("*.toml")}


def test_the_marker_the_installer_checks_is_the_one_the_generator_writes() -> None:
    assert agents.MARKER == builder.MANAGED_MARKER
    assert (GENERATED["conexus"] / agents.SENTINELS["conexus"].rsplit("/", 1)[1]).is_file()
    assert (GENERATED["conexus-prose-edit"] / agents.SENTINELS["conexus-prose-edit"].rsplit("/", 1)[1]).is_file()


def test_an_upgrade_refreshes_a_changed_role_adds_a_new_one_and_prunes_a_dropped_one(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    agents.sync_agents(home)
    old = home / "plugins/cache/nexus-plugins/conexus/8.8.0"
    new = home / "plugins/cache/nexus-plugins/conexus/8.9.0"
    shutil.copytree(old, new)
    (new / "agents/nexus-developer.toml").write_text(
        (new / "agents/nexus-developer.toml").read_text(encoding="utf-8").replace('name = "nexus-developer"',
                                                                                 'name = "nexus-developer"\n# newer'),
        encoding="utf-8")
    (new / "agents/nexus-debugger.toml").unlink()
    (new / "agents/nexus-newcomer.toml").write_text(f'{agents.MARKER}, test\nname = "nexus-newcomer"\n'
                                                    'description = "d"\ndeveloper_instructions = "x"\n', encoding="utf-8")
    result = agents.sync_agents(home)
    assert result.status == "written"
    assert sorted(result.written) == ["nexus-developer.toml", "nexus-newcomer.toml"] and result.removed == ("nexus-debugger.toml",)
    assert "# newer" in installed(home)["nexus-developer.toml"] and not (home / "agents/nexus-debugger.toml").exists()


def test_the_newest_cached_version_is_the_source(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "plugins/cache/nexus-plugins/conexus/8.10.0").mkdir()
    shutil.copytree(home / "plugins/cache/nexus-plugins/conexus/8.8.0/agents", home / "plugins/cache/nexus-plugins/conexus/8.10.0/agents")
    (home / "plugins/cache/nexus-plugins/conexus/8.10.0/agents/nexus-developer.toml").write_text(
        f'{agents.MARKER}, ten\nname = "nexus-developer"\ndescription = "ten"\ndeveloper_instructions = "x"\n', encoding="utf-8")
    agents.sync_agents(home)
    assert "ten" in installed(home)["nexus-developer.toml"], "8.10.0 sorts after 8.8.0 by number, not by text"


def test_a_file_of_the_users_with_a_profiles_name_is_never_overwritten_pruned_or_removed(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "agents").mkdir()
    mine = home / "agents/nexus-developer.toml"
    mine.write_text('name = "nexus-developer"\ndescription = "mine"\ndeveloper_instructions = "my own"\n', encoding="utf-8")
    other = home / "agents/reviewer.toml"
    other.write_text('name = "reviewer"\ndescription = "r"\ndeveloper_instructions = "r"\n', encoding="utf-8")
    result = agents.sync_agents(home)
    assert result.status == "written" and "nexus-developer.toml" not in result.written
    assert any("nexus-developer.toml" in n and "yours" in n for n in result.notes)
    assert "my own" in mine.read_text(encoding="utf-8") and other.exists()
    assert len(result.written) == len(ALL) - 1
    # a dropped role of the same name must not take the user's file with it, and neither does --remove
    (home / "plugins/cache/nexus-plugins/conexus/8.8.0/agents/nexus-developer.toml").unlink()
    agents.sync_agents(home)
    assert mine.exists()
    gone = agents.sync_agents(home, remove=True)
    assert gone.status == "removed" and mine.exists() and other.exists()
    assert not [p for p in (home / "agents").glob("*.toml") if p.read_text(encoding="utf-8").startswith(agents.MARKER)]


def test_remove_takes_only_the_managed_files_and_tolerates_nothing_to_remove(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    assert agents.sync_agents(home, remove=True).status == "unchanged", "no agents directory at all"
    agents.sync_agents(home)
    (home / "agents/keep.toml").write_text('name = "keep"\ndescription = "k"\ndeveloper_instructions = "k"\n', encoding="utf-8")
    (home / "agents/notes.txt").write_text("not toml", encoding="utf-8")
    result = agents.sync_agents(home, remove=True)
    assert result.status == "removed" and sorted(result.removed) == ALL
    assert sorted(p.name for p in (home / "agents").iterdir()) == ["keep.toml", "notes.txt"]


def test_dry_run_writes_and_removes_nothing(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    assert agents.sync_agents(home, dry_run=True).status == "would-write" and not (home / "agents").exists()
    agents.sync_agents(home)
    before = installed(home)
    assert agents.sync_agents(home, dry_run=True, remove=True).status == "would-write" and installed(home) == before


def test_without_the_plugin_nothing_is_written_and_nothing_managed_is_pruned(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    agents.sync_agents(home)
    (home / "config.toml").write_text('[plugins."conexus@nexus-plugins"]\nenabled = false\n'
                                      '[plugins."conexus-prose-edit@nexus-plugins"]\nenabled = false\n', encoding="utf-8")
    before = installed(home)
    result = agents.sync_agents(home)
    assert result.status == "none" and any("plugin" in n for n in result.notes)
    assert installed(home) == before, "a plugin that is switched off does not strip the profiles it installed"
    bare = tmp_path / "bare"
    bare.mkdir()
    assert agents.sync_agents(bare).status == "none" and not (bare / "agents").exists()


def test_only_the_enabled_plugins_roles_are_installed(tmp_path: Path) -> None:
    home = make_home(tmp_path, plugins=("conexus",))
    agents.sync_agents(home)
    assert "nexus-line-editor.toml" not in installed(home) and len(installed(home)) == 10


def test_a_project_install_goes_to_the_projects_codex_agents_and_leaves_the_user_layer_alone(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    result = agents.sync_agents(home, project=project)
    assert result.directory == project / ".codex/agents" and sorted(p.name for p in result.directory.glob("*.toml")) == ALL
    assert not (home / "agents").exists()


def test_a_config_that_does_not_parse_is_refused_before_any_write(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "config.toml").write_text("[plugins\n", encoding="utf-8")
    with pytest.raises(servers.CodexConfigError):
        agents.sync_agents(home)
    assert not (home / "agents").exists()


def test_a_symlinked_agents_directory_is_written_through(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    target = tmp_path / "dotfiles-agents"
    target.mkdir()
    (home / "agents").symlink_to(target, target_is_directory=True)
    agents.sync_agents(home)
    assert sorted(p.name for p in target.glob("*.toml")) == ALL and (home / "agents").is_symlink()


def test_refresh_never_creates_and_reports_only_a_change(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    assert agents.refresh_agents(home) is None and not (home / "agents").exists()
    agents.sync_agents(home)
    assert agents.refresh_agents(home) is None
    (home / "agents/nexus-debugger.toml").write_text(f"{agents.MARKER}, stale\nname = \"nexus-debugger\"\n", encoding="utf-8")
    notice = agents.refresh_agents(home)
    assert notice and "refreshed" in notice and str(home / "agents") in notice
    assert agents.refresh_agents(home) is None
    assert agents.refresh_agents(home, dry_run=True) is None


# --- the commands -------------------------------------------------------------------------------------------------------

BIN = {"nx-mcp-codex": "/opt/nx/bin/nx-mcp-codex", "nx-mcp-catalog": "/opt/nx/bin/nx-mcp-catalog"}


def test_install_agents_names_the_directory_and_the_files(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    out = CliRunner().invoke(main, ["codex", "install-agents", "--home", str(home)])
    assert out.exit_code == 0, out.output
    assert f"Wrote {len(ALL)} agent profiles to {home / 'agents'}" in out.output
    again = CliRunner().invoke(main, ["codex", "install-agents", "--home", str(home)])
    assert "Already up to date" in again.output and "Start a new Codex session" not in again.output
    gone = CliRunner().invoke(main, ["codex", "install-agents", "--home", str(home), "--remove"])
    assert f"Removed {len(ALL)} agent profiles from {home / 'agents'}" in gone.output and not installed(home)


def test_install_agents_into_a_project_says_the_project_must_be_trusted(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    project = tmp_path / "proj"
    project.mkdir()
    out = CliRunner().invoke(main, ["codex", "install-agents", "--home", str(home), "--project", str(project)])
    assert out.exit_code == 0 and "trusts the project" in out.output and (project / ".codex/agents/nexus-developer.toml").is_file()


def test_install_servers_installs_the_agents_too_and_no_agents_skips_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "which_off_cwd", BIN.get)
    home = make_home(tmp_path)
    out = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home), "--no-agents"])
    assert out.exit_code == 0, out.output
    assert not (home / "agents").exists()
    out = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home)])
    assert out.exit_code == 0 and len(installed(home)) == len(ALL) and f"agent profiles to {home / 'agents'}" in out.output
    again = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home)])
    assert "Already up to date" in again.output, again.output
    gone = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home), "--remove"])
    assert gone.exit_code == 0 and not installed(home) and "Removed the Nexus servers" in gone.output


def test_install_servers_when_the_servers_are_current_still_installs_missing_agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(servers, "which_off_cwd", BIN.get)
    home = make_home(tmp_path)
    CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home), "--no-agents"])
    out = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home)])
    assert "Already up to date" in out.output and len(installed(home)) == len(ALL)


def test_upgrade_refreshes_installed_agents_after_the_servers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from nexus import plugin_lockstep as plugins  # noqa: PLC0415

    home = make_home(tmp_path)
    (home / "config.toml").write_text("", encoding="utf-8")  # no marketplace: the plugin half is skipped
    assert plugins.converge_codex(dry_run=False, home=home, which=BIN.get) is None, "never creates"
    (home / "config.toml").write_text("".join(f'[plugins."{p}@nexus-plugins"]\nenabled = true\n'
                                              for p in ("conexus", "conexus-prose-edit")), encoding="utf-8")
    agents.sync_agents(home)
    (home / "agents/nexus-debugger.toml").write_text(f"{agents.MARKER}, stale\nname = \"nexus-debugger\"\n", encoding="utf-8")
    notice = plugins.converge_codex(dry_run=False, home=home, which=BIN.get)
    assert notice and "agent profiles" in notice and re.search(r"refreshed", notice)
    assert (home / "agents/nexus-debugger.toml").read_text(encoding="utf-8").startswith(agents.MARKER + ", generated from")
    assert os.path.isdir(home / "agents")


# --- project copies (critique 3): nx upgrade refreshes the ones install-agents --project recorded ---------------------------


@pytest.fixture
def config_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "nexus-config"
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(path))
    return path


def _stale(directory: Path) -> Path:
    stale = directory / "nexus-debugger.toml"
    stale.write_text(f"{agents.MARKER}, stale\nname = \"nexus-debugger\"\n", encoding="utf-8")
    return stale


def test_a_project_install_is_recorded_and_a_remove_forgets_it(tmp_path: Path, config_dir: Path) -> None:
    home, project = make_home(tmp_path), tmp_path / "proj"
    project.mkdir()
    agents.sync_agents(home, project=project, dry_run=True)
    assert not (config_dir / agents.PROJECTS_FILE).exists(), "a dry run records nothing"
    agents.sync_agents(home, project=project)
    assert json.loads((config_dir / agents.PROJECTS_FILE).read_text(encoding="utf-8")) == [str(project.resolve())]
    agents.sync_agents(home, project=project)  # unchanged still records once
    assert agents._projects() == [str(project.resolve())]
    agents.sync_agents(home, project=project, remove=True)
    assert agents._projects() == []
    agents.sync_agents(home)
    assert agents._projects() == [], "a user-level install records no project"


def test_nx_upgrade_refreshes_a_recorded_project_copy_and_skips_one_that_is_gone(tmp_path: Path, config_dir: Path) -> None:
    home = make_home(tmp_path)
    live, gone = tmp_path / "live", tmp_path / "gone"
    live.mkdir()
    gone.mkdir()
    agents.sync_agents(home, project=live)
    agents.sync_agents(home, project=gone)
    stale = _stale(live / ".codex/agents")
    shutil.rmtree(gone)
    notice = agents.refresh_agents(home, dry_run=True)
    assert notice and str(live / ".codex/agents") in notice and "would be refreshed" in notice
    assert stale.read_text(encoding="utf-8").endswith("name = \"nexus-debugger\"\n"), "a dry run writes nothing"
    assert str(gone.resolve()) in agents._projects(), "a dry run does not edit the record"
    notice = agents.refresh_agents(home)
    assert notice and str(live / ".codex/agents") in notice and "refreshed" in notice and str(gone) not in notice
    assert stale.read_text(encoding="utf-8").startswith(agents.MARKER + ", generated from")
    assert agents._projects() == [str(live.resolve())], "the vanished project was dropped"
    assert agents.refresh_agents(home) is None


def test_a_project_nobody_recorded_is_not_touched_by_upgrade(tmp_path: Path, config_dir: Path) -> None:
    home, project = make_home(tmp_path), tmp_path / "unrecorded"
    (project / ".codex/agents").mkdir(parents=True)
    stale = _stale(project / ".codex/agents")
    before = stale.read_text(encoding="utf-8")
    assert agents.refresh_agents(home) is None and stale.read_text(encoding="utf-8") == before


def test_upgrade_reports_user_and_project_refreshes_together(tmp_path: Path, config_dir: Path) -> None:
    home, project = make_home(tmp_path), tmp_path / "proj"
    project.mkdir()
    agents.sync_agents(home)
    agents.sync_agents(home, project=project)
    _stale(home / "agents")
    _stale(project / ".codex/agents")
    lines = (agents.refresh_agents(home) or "").splitlines()
    assert len(lines) == 2 and str(home / "agents") in lines[0] and str(project / ".codex/agents") in lines[1]


def test_a_config_directory_that_cannot_be_written_does_not_fail_an_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(blocker / "sub"))
    home, project = make_home(tmp_path), tmp_path / "proj"
    project.mkdir()
    assert agents.sync_agents(home, project=project).status == "written"
    assert agents.refresh_agents(home) is None


def test_the_marker_line_claims_only_what_install_agents_and_upgrade_do() -> None:
    first = (GENERATED["conexus"] / "nexus-developer.toml").read_text(encoding="utf-8").splitlines()[0]
    assert "nx codex install-agents" in first and "nx upgrade" in first and "install-servers" not in first


def test_nx_upgrade_itself_reaches_a_recorded_project_copy(tmp_path: Path, config_dir: Path) -> None:
    from nexus import plugin_lockstep as plugins  # noqa: PLC0415

    home, project = make_home(tmp_path), tmp_path / "proj"
    project.mkdir()
    agents.sync_agents(home, project=project)
    stale = _stale(project / ".codex/agents")
    notice = plugins.converge_codex(dry_run=False, home=home, which=BIN.get)
    assert notice and str(project / ".codex/agents") in notice
    assert stale.read_text(encoding="utf-8").startswith(agents.MARKER + ", generated from")
