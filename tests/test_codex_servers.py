# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-hxa24; src/nexus/codex_servers.py, nx codex install-servers
"""Setup writes the user-level Codex servers (RDR-268, review C1 and S6).

Codex gives agent-plugin servers a shared budget and a 300 s tool timeout; a ``[mcp_servers.<name>]`` table of the same
name in ``$CODEX_HOME/config.toml`` replaces the plugin's server and has neither limit. Every test writes into a
temporary ``CODEX_HOME``; the operator's ``~/.codex`` is never read or written.
"""
from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path

import pytest
from tests._codex_skills import skill_text
from click.testing import CliRunner

from nexus import codex_servers as servers
from tests._module_seam import setattr_in
from nexus.cli import main

BIN = {"nx-mcp-codex": "/opt/nx/bin/nx-mcp-codex", "nx-mcp-catalog": "/opt/nx/bin/nx-mcp-catalog",
       "uv": "/opt/uv/bin/uv", "uvx": "/opt/uv/bin/uvx"}
#: serena's args as the plugin's mcp.json has them, with the plugin-root variable; the block holds them with the cache path.
SERENA_PLUGIN_ARGS = ["--from", "git+https://example.org/serena@abc123", "serena", "start-mcp-server", "--context", "codex",
                      "--config", "${PLUGIN_ROOT}/serena.yml"]


def serena_args(home: Path, version: str = "8.8.0") -> list[str]:
    return [a.replace("${PLUGIN_ROOT}", str(home / "plugins/cache/nexus-plugins/sn" / version)) for a in SERENA_PLUGIN_ARGS]


def which(name: str) -> str | None:
    return BIN.get(name)


def make_home(tmp_path: Path, config: str = "", *, plugins: tuple[str, ...] = ("conexus", "sn"), name: str = "codex-home") -> Path:
    """A CODEX_HOME whose plugin cache holds the rendered plugins, as `codex plugin add` leaves it."""
    home = tmp_path / name
    home.mkdir()
    for plugin in plugins:
        root = home / "plugins/cache/nexus-plugins" / plugin / "8.8.0"
        (root / "mcp").mkdir(parents=True)
        if plugin == "conexus":
            (root / "mcp/sequential_thinking.py").write_text("# stub\n")
        if plugin == "sn":
            (root / "mcp.json").write_text(json.dumps({"mcpServers": {
                "serena": {"type": "stdio", "command": "uvx", "args": SERENA_PLUGIN_ARGS},
                "context7": {"type": "streamable-http", "url": "https://mcp.context7.com/mcp"}}}))
    enabled = "".join(f'[plugins."{p}@nexus-plugins"]\nenabled = true\n' for p in plugins)
    (home / "config.toml").write_text(config + ("\n" if config and not config.endswith("\n") else "") + enabled)
    return home


def parsed(home: Path) -> dict:
    return tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))


def sync(home: Path, **kw):
    return servers.sync_servers(home, which=which, **kw)


def test_the_block_names_the_plugin_servers_and_points_at_absolute_entry_points(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    result = sync(home)
    assert result.status == "written" and result.path == home / "config.toml"
    table = parsed(home)["mcp_servers"]
    assert set(table) == {"nexus", "nexus-catalog", "serena"}
    assert table["nexus"] == {"command": "/opt/nx/bin/nx-mcp-codex", "args": [], "tool_timeout_sec": 600,
                              "env": {"NX_MCP_HOST": "codex"}}
    assert table["nexus-catalog"] == {"command": "/opt/nx/bin/nx-mcp-catalog", "args": [], "env": {"NX_MCP_HOST": "codex"}}
    # sequential-thinking stays the plugin's: its cache path carries the plugin version, so a block entry would dangle
    # after Codex upgrades the plugin by itself, and its spec fits the plugin budget once nexus and the catalog leave it
    assert "sequential-thinking" not in table
    assert table["serena"] == {"command": "/opt/uv/bin/uvx", "args": serena_args(home)}
    assert "${PLUGIN_ROOT}" not in (home / "config.toml").read_text(encoding="utf-8").split(servers.BEGIN)[1]
    # the plugin servers these replace are the same names, and the plugin settings are untouched
    assert parsed(home)["plugins"]["conexus@nexus-plugins"] == {"enabled": True}


def test_serena_is_written_only_when_the_sn_plugin_is_enabled(tmp_path: Path) -> None:
    home = make_home(tmp_path, plugins=("conexus",))
    sync(home)
    assert "serena" not in parsed(home)["mcp_servers"]
    disabled = make_home(tmp_path, plugins=("conexus", "sn"), name="disabled")
    disabled.joinpath("config.toml").write_text(
        '[plugins."conexus@nexus-plugins"]\nenabled = true\n[plugins."sn@nexus-plugins"]\nenabled = false\n')
    sync(disabled)
    assert "serena" not in parsed(disabled)["mcp_servers"]


def test_content_outside_the_block_is_kept_byte_for_byte_and_a_backup_is_made(tmp_path: Path) -> None:
    before = 'model = "gpt-5"\n\n[projects."/work/x"]\ntrust_level = "trusted"  # keep this comment\n'
    home = make_home(tmp_path, before)
    original = (home / "config.toml").read_bytes()
    result = sync(home)
    after = (home / "config.toml").read_text(encoding="utf-8")
    assert after.startswith(original.decode())
    assert result.backup is not None and result.backup.read_bytes() == original
    assert parsed(home)["model"] == "gpt-5" and parsed(home)["projects"]["/work/x"] == {"trust_level": "trusted"}


def test_a_second_run_changes_nothing_and_makes_no_backup(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    written = (home / "config.toml").read_bytes()
    backups = sorted(home.glob("config.toml.*"))
    again = sync(home)
    assert again.status == "unchanged" and again.backup is None
    assert (home / "config.toml").read_bytes() == written
    assert sorted(home.glob("config.toml.*")) == backups


def test_a_stale_block_is_replaced_in_place_and_the_lines_around_it_stay(tmp_path: Path) -> None:
    home = make_home(tmp_path, 'model = "gpt-5"\n')
    sync(home)
    text = (home / "config.toml").read_text(encoding="utf-8")
    stale = text.replace("/opt/nx/bin/nx-mcp-codex", "/old/venv/bin/nx-mcp-codex") + '[after]\napproval_policy = "never"\n'
    (home / "config.toml").write_text(stale, encoding="utf-8")
    result = sync(home)
    assert result.status == "written"
    table = parsed(home)
    assert table["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"
    assert table["after"] == {"approval_policy": "never"} and table["model"] == "gpt-5"
    assert (home / "config.toml").read_text(encoding="utf-8").count(servers.BEGIN) == 1


def test_an_unparseable_config_is_refused_and_left_alone(tmp_path: Path) -> None:
    home = make_home(tmp_path, "model = \n")
    before = (home / "config.toml").read_bytes()
    with pytest.raises(servers.CodexConfigError, match="does not parse"):
        sync(home)
    assert (home / "config.toml").read_bytes() == before
    assert not list(home.glob("config.toml.*"))


@pytest.mark.parametrize("damage", ["no-end", "end-first", "two-blocks"])
def test_a_damaged_marker_pair_is_refused(tmp_path: Path, damage: str) -> None:
    home = make_home(tmp_path)
    sync(home)
    text = (home / "config.toml").read_text(encoding="utf-8")
    broken = {"no-end": text.replace(servers.END, "# end removed"),
              "end-first": servers.END + "\n" + text,
              "two-blocks": text + text}[damage]
    (home / "config.toml").write_text(broken, encoding="utf-8")
    with pytest.raises(servers.CodexConfigError, match="marker"):
        sync(home)
    assert (home / "config.toml").read_text(encoding="utf-8") == broken


def test_a_server_the_user_defined_outside_the_block_is_not_duplicated(tmp_path: Path) -> None:
    home = make_home(tmp_path, '[mcp_servers.nexus]\ncommand = "/mine/nx-mcp"\n')
    result = sync(home)
    table = parsed(home)["mcp_servers"]
    assert table["nexus"] == {"command": "/mine/nx-mcp"}
    assert set(table) == {"nexus", "nexus-catalog", "serena"}
    assert any("nexus" in note and "yours" in note for note in result.notes)


def test_a_missing_entry_point_refuses_before_any_write(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()
    with pytest.raises(servers.CodexConfigError, match=r"nx-mcp-codex.*update it \(nx self install, then nx upgrade\)") as raised:
        servers.sync_servers(home, which=lambda name: None if name == "nx-mcp-codex" else which(name))
    assert "update it (uv tool install" not in str(raised.value), "the README says never to update with uv tool install"
    assert (home / "config.toml").read_bytes() == before


def test_servers_that_need_a_missing_piece_are_skipped_with_a_note(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    result = servers.sync_servers(home, which=lambda name: None if name in {"uv", "uvx"} else which(name))
    table = parsed(home)["mcp_servers"]
    assert set(table) == {"nexus", "nexus-catalog"}
    assert any("serena" in n for n in result.notes) and not any("sequential-thinking" in n for n in result.notes)


def test_no_config_file_is_created_with_the_block_alone(tmp_path: Path) -> None:
    home = tmp_path / "fresh"
    result = sync(home)
    assert result.status == "written" and result.backup is None
    assert set(parsed(home)["mcp_servers"]) == {"nexus", "nexus-catalog"}  # no plugin cache: only the entry-point servers


def test_a_failed_check_after_the_write_restores_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()
    monkeypatch.setattr(servers, "render_block", lambda entries: servers.BEGIN + "\n[mcp_servers.nexus\n" + servers.END + "\n")
    with pytest.raises(servers.CodexConfigError, match="restored"):
        sync(home)
    assert (home / "config.toml").read_bytes() == before


def test_a_failed_check_keeps_the_backup_it_restores_from_even_when_older_backups_sort_after_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A clock that stepped back makes the new backup sort lowest; pruning before the check would delete the copy the
    restore needs."""
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()
    for n in range(servers.MAX_BACKUPS):
        (home / f"config.toml.nexus-backup-2099010{n + 1}T000000Z").write_text("old\n", encoding="utf-8")
    monkeypatch.setattr(servers, "render_block", lambda entries: servers.BEGIN + "\n[mcp_servers.nexus\n" + servers.END + "\n")
    with pytest.raises(servers.CodexConfigError, match="restored"):
        sync(home)
    assert (home / "config.toml").read_bytes() == before


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()
    result = sync(home, dry_run=True)
    assert result.status == "would-write"
    assert (home / "config.toml").read_bytes() == before and not list(home.glob("config.toml.*"))


def test_remove_takes_the_block_out_and_leaves_the_rest(tmp_path: Path) -> None:
    home = make_home(tmp_path, 'model = "gpt-5"\n')
    sync(home)
    result = sync(home, remove=True)
    assert result.status == "removed"
    assert "mcp_servers" not in parsed(home) and parsed(home)["model"] == "gpt-5"
    assert sync(home, remove=True).status == "unchanged"


def test_refresh_acts_only_where_a_block_exists(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    assert servers.refresh_servers(home, which=which) is None  # setup was never run here: nothing to refresh
    assert "mcp_servers" not in parsed(home)
    sync(home)
    text = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text(text.replace("/opt/nx/bin/nx-mcp-codex", "/gone/nx-mcp-codex"), encoding="utf-8")
    note = servers.refresh_servers(home, which=which)
    assert note and "refreshed" in note
    assert parsed(home)["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"
    assert servers.refresh_servers(home, which=which) is None  # up to date: silent


def test_the_default_home_is_codex_home_then_dot_codex(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "elsewhere"))
    assert servers.codex_home() == tmp_path / "elsewhere"
    monkeypatch.delenv("CODEX_HOME")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert servers.codex_home() == Path.home() / ".codex"


def test_the_command_writes_to_the_home_it_is_given_and_reports_the_servers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    monkeypatch.setattr(servers, "which_off_cwd", which)
    out = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(home)])
    assert out.exit_code == 0, out.output
    assert "nexus" in out.output and "tool_timeout_sec" not in out.output
    assert set(parsed(home)["mcp_servers"]) == {"nexus", "nexus-catalog", "serena"}
    bad = make_home(tmp_path, "model = \n", name="bad")
    refused = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(bad)])
    assert refused.exit_code != 0 and "does not parse" in refused.output


def test_every_nx_codex_command_the_skills_and_docs_name_exists() -> None:
    root = Path(__file__).resolve().parents[1]
    files = [*(root / "codex").rglob("*.md"), root / "docs/mcp-hosts.md"]
    named: dict[str, set[Path]] = {}
    for path in files:
        for sub in re.findall(r"\bnx codex ([a-z][a-z-]*)", path.read_text(encoding="utf-8")):
            named.setdefault(sub, set()).add(path)
    setup = root / "codex/conexus/skills/setup"
    assert "install-servers" in named and {p for p in setup.glob("*.md")} & named["install-servers"]
    assert set(named) <= set(main.commands["codex"].commands), named


def test_the_codex_setup_skill_tells_a_user_with_no_cli_to_install_it_first() -> None:
    text = skill_text(Path(__file__).resolve().parents[1] / "codex/conexus/skills/setup/SKILL.md")
    assert "uv tool install conexus" in text and text.index("uv tool install conexus") < text.index("## Step 1")
    assert "nx codex install-servers --dry-run" in text


def _setup_skill() -> str:
    return skill_text(Path(__file__).resolve().parents[1] / "codex/conexus/skills/setup/SKILL.md")


def test_the_setup_skill_names_the_install_servers_fix_for_a_cli_that_works_in_a_terminal_but_is_missing_in_codex() -> None:
    """The plugin's mcp.json starts nx-mcp-codex from Codex's own PATH; an app without ~/.local/bin starts no server, and
    `install the CLI` is then the wrong advice. install-servers writes absolute paths."""
    text = _setup_skill()
    head = text[: text.index("## Step 1")]
    assert "works in the user's terminal" in head and "PATH" in head and "nx codex install-servers" in head


def test_the_setup_skill_says_the_step_writes_the_codex_config_and_codex_asks_for_approval() -> None:
    step = _setup_skill()[_setup_skill().index("## Step 4 (Codex)"):]
    assert "~/.codex/config.toml" in step and "approval" in step


def test_a_symlinked_config_is_written_through_the_link(tmp_path: Path) -> None:
    """A dotfiles user keeps config.toml in a repo and links it; replacing the link with a regular file moves their config."""
    home = make_home(tmp_path)
    real = tmp_path / "dotfiles" / "codex-config.toml"
    real.parent.mkdir()
    real.write_bytes((home / "config.toml").read_bytes())
    (home / "config.toml").unlink()
    (home / "config.toml").symlink_to(real)
    result = sync(home)
    assert result.status == "written"
    assert (home / "config.toml").is_symlink() and (home / "config.toml").resolve() == real
    assert servers.BEGIN in real.read_text(encoding="utf-8")
    assert "nexus" in tomllib.loads(real.read_text(encoding="utf-8"))["mcp_servers"]
    assert sync(home, remove=True).status == "removed" and (home / "config.toml").is_symlink()
    assert servers.BEGIN not in real.read_text(encoding="utf-8")


def test_only_the_newest_backups_are_kept(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    for n in range(8):
        sync(home)
        text = (home / "config.toml").read_text(encoding="utf-8")
        (home / "config.toml").write_text(text.replace("/opt/nx/bin/nx-mcp-codex", f"/gone{n}/nx-mcp-codex"), encoding="utf-8")
    sync(home)
    backups = sorted(home.glob("config.toml.nexus-backup-*"))
    assert len(backups) == servers.MAX_BACKUPS == 5
    newest = backups[-1].read_text(encoding="utf-8")
    assert "/gone7/nx-mcp-codex" in newest, "the kept backups are the newest, so the last pre-write file is among them"


def test_an_entry_point_inside_an_activated_venv_is_replaced_by_the_tool_install_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    venv = tmp_path / "work" / ".venv"
    tool_bin = tmp_path / "tools-bin"
    tool_bin.mkdir()
    for exe in ("nx-mcp-codex", "nx-mcp-catalog"):
        (tool_bin / exe).write_text("#!/bin/sh\n")
        (tool_bin / exe).chmod(0o755)
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(tool_bin))
    in_venv = {"nx-mcp-codex": str(venv / "bin/nx-mcp-codex"), "nx-mcp-catalog": str(venv / "bin/nx-mcp-catalog")}
    home = make_home(tmp_path, plugins=("conexus",))
    result = servers.sync_servers(home, which=lambda name: in_venv.get(name) or which(name))
    table = parsed(home)["mcp_servers"]
    assert table["nexus"]["command"] == str(tool_bin / "nx-mcp-codex")
    assert table["nexus-catalog"]["command"] == str(tool_bin / "nx-mcp-catalog")
    assert any("virtual environment" in n for n in result.notes)


def test_an_entry_point_only_in_an_activated_venv_is_refused_before_any_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    venv = tmp_path / "work" / ".venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(tmp_path / "no-such-dir"))
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()
    with pytest.raises(servers.CodexConfigError, match=r"virtual environment.*update it \(nx self install, then nx upgrade\)") as raised:
        servers.sync_servers(home, which=lambda name: str(venv / "bin" / name) if name.startswith("nx-mcp") else which(name))
    assert "update it (uv tool install" not in str(raised.value)
    assert (home / "config.toml").read_bytes() == before


def test_an_entry_point_outside_the_venv_is_used_as_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "work" / ".venv"))
    home = make_home(tmp_path)
    sync(home)
    assert parsed(home)["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"


TRUST = '[projects."/Users/example/git/some repo"]\ntrust_level = "trusted"\n'
EXAMPLE = '[mcp_servers.example]\ncommand = "/usr/bin/example"\nargs = ["--flag"]\n'


def _codex_inserts(home: Path, *tables: str) -> None:
    """What Codex's toml_edit does when it adds a table to a file whose last item is our block: the table lands before the
    END marker, which is a trailing comment of the document."""
    text = (home / "config.toml").read_text(encoding="utf-8")
    end = text.index(servers.END)
    (home / "config.toml").write_text(text[:end] + "\n".join(tables) + "\n" + text[end:], encoding="utf-8")


def _stale(home: Path) -> None:
    text = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text(text.replace("/opt/nx/bin/nx-mcp-codex", "/gone/nx-mcp-codex"), encoding="utf-8")


def _block_text(home: Path) -> str:
    text = (home / "config.toml").read_text(encoding="utf-8")
    return text[text.index(servers.BEGIN):text.index(servers.END)]


def test_a_table_codex_added_inside_the_block_survives_a_refresh_and_moves_out_of_it(tmp_path: Path) -> None:
    home = make_home(tmp_path, 'model = "gpt-5"\n')
    sync(home)
    _codex_inserts(home, TRUST, EXAMPLE)
    _stale(home)
    note = servers.refresh_servers(home, which=which)
    assert note and "refreshed" in note
    table = parsed(home)
    assert table["projects"]["/Users/example/git/some repo"] == {"trust_level": "trusted"}
    assert table["mcp_servers"]["example"] == {"command": "/usr/bin/example", "args": ["--flag"]}
    assert table["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"
    assert "[projects" not in _block_text(home) and "[mcp_servers.example]" not in _block_text(home), "the block holds only the installer's tables"
    assert sync(home).status == "unchanged", "the moved tables stay where they are on the next run"


def test_a_table_codex_added_inside_the_block_survives_remove(tmp_path: Path) -> None:
    home = make_home(tmp_path, 'model = "gpt-5"\n')
    sync(home)
    _codex_inserts(home, TRUST, EXAMPLE)
    result = sync(home, remove=True)
    assert result.status == "removed"
    table = parsed(home)
    assert table["projects"]["/Users/example/git/some repo"] == {"trust_level": "trusted"}
    assert table["mcp_servers"] == {"example": {"command": "/usr/bin/example", "args": ["--flag"]}}
    assert servers.BEGIN not in (home / "config.toml").read_text(encoding="utf-8")


TOOL_APPROVAL = '[mcp_servers.nexus.tools.nx_answer]\napproval_mode = "approve"\n'


def test_a_table_under_a_managed_server_survives_sync_and_refresh_and_stays_with_its_server(tmp_path: Path) -> None:
    home = make_home(tmp_path, 'model = "gpt-5"\n')
    sync(home)
    _codex_inserts(home, TOOL_APPROVAL)
    result = sync(home)
    assert parsed(home)["mcp_servers"]["nexus"]["tools"] == {"nx_answer": {"approval_mode": "approve"}}, result.notes
    assert parsed(home)["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"
    block = _block_text(home)
    assert block.index("[mcp_servers.nexus]") < block.index("[mcp_servers.nexus.tools.nx_answer]") < block.index('[mcp_servers."nexus-catalog"]')
    _stale(home)
    assert servers.refresh_servers(home, which=which)
    assert parsed(home)["mcp_servers"]["nexus"]["tools"]["nx_answer"] == {"approval_mode": "approve"}
    assert sync(home).status == "unchanged"


def test_remove_takes_the_tables_under_a_managed_server_with_it_and_says_so(tmp_path: Path) -> None:
    """A table left under a server that is gone would name a server with no command, which Codex does not load."""
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, TOOL_APPROVAL + "\n" + EXAMPLE)
    result = sync(home, remove=True)
    assert parsed(home)["mcp_servers"] == {"example": {"command": "/usr/bin/example", "args": ["--flag"]}}
    assert any("nexus" in n and "removed with the server" in n for n in result.notes), result.notes


def test_dry_run_names_the_tables_it_would_move_and_changes_nothing(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, TRUST)
    before = (home / "config.toml").read_bytes()
    result = sync(home, dry_run=True)
    assert result.status == "would-write"
    assert any("projects" in n and "some repo" in n for n in result.notes), result.notes
    assert (home / "config.toml").read_bytes() == before


def test_a_foreign_table_that_shares_a_managed_servers_name_prefix_is_not_taken_for_one(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, '[mcp_servers.nexus-extra]\ncommand = "x"\n')
    sync(home, remove=True)
    assert parsed(home)["mcp_servers"] == {"nexus-extra": {"command": "x"}}


def test_a_comment_above_a_foreign_table_moves_with_it(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, "# added by codex\n" + TRUST)
    sync(home, remove=True)
    text = (home / "config.toml").read_text(encoding="utf-8")
    assert "# added by codex\n[projects." in text


def test_a_foreign_table_with_crlf_endings_is_kept(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    text = (home / "config.toml").read_text(encoding="utf-8").replace("\n", "\r\n")
    (home / "config.toml").write_bytes(text.encode())
    _codex_inserts(home, TRUST.replace("\n", "\r\n").rstrip("\r\n"))
    sync(home, remove=True)
    assert parsed(home)["projects"]["/Users/example/git/some repo"] == {"trust_level": "trusted"}


def _venv_which(venv: Path):
    return lambda name: str(venv / "bin" / name) if name == "uvx" else which(name)


def test_serena_launcher_inside_an_activated_venv_is_replaced_by_the_tool_install_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    venv, tool_bin = tmp_path / "work" / ".venv", tmp_path / "tools-bin"
    tool_bin.mkdir()
    (tool_bin / "uvx").write_text("#!/bin/sh\n")
    (tool_bin / "uvx").chmod(0o755)
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(tool_bin))
    home = make_home(tmp_path)
    result = servers.sync_servers(home, which=_venv_which(venv))
    assert parsed(home)["mcp_servers"]["serena"]["command"] == str(tool_bin / "uvx")
    assert any("virtual environment" in n for n in result.notes)


def test_serena_launcher_found_only_inside_an_activated_venv_is_not_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    venv = tmp_path / "work" / ".venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.setenv("UV_TOOL_BIN_DIR", str(tmp_path / "no-such-dir"))
    home = make_home(tmp_path)
    result = servers.sync_servers(home, which=_venv_which(venv))
    written = parsed(home)["mcp_servers"]
    assert "serena" not in written and "nexus" in written, "the Nexus servers are still written"
    assert str(venv) not in (home / "config.toml").read_text(encoding="utf-8")
    assert any("serena was not written" in n and "virtual environment" in n for n in result.notes), result.notes


# -- a server the user adds under a name the installer could write (the block records which it wrote) --------------------

CUSTOM_SERENA = '[mcp_servers.serena]\ncommand = "/home/me/bin/my-serena"\nargs = ["--mine"]\n'


def _sn_disabled_install(tmp_path: Path) -> Path:
    home = make_home(tmp_path, plugins=("conexus",))
    assert set(sync(home).servers) == {"nexus", "nexus-catalog"}
    return home


def test_the_block_records_the_servers_it_wrote(tmp_path: Path) -> None:
    home = _sn_disabled_install(tmp_path)
    assert f"{servers.MANAGED_MARK} nexus, nexus-catalog" in _block_text(home).splitlines()


def test_a_serena_the_user_adds_while_sn_is_disabled_survives_a_refresh_and_is_reported(tmp_path: Path) -> None:
    home = _sn_disabled_install(tmp_path)
    _codex_inserts(home, CUSTOM_SERENA)
    _stale(home)
    dry = sync(home, dry_run=True)
    assert any("mcp_servers.serena" in n and "kept" in n for n in dry.notes), dry.notes
    assert "my-serena" in (home / "config.toml").read_text(encoding="utf-8")  # a dry run changed nothing
    note = servers.refresh_servers(home, which=which)
    assert note and "refreshed" in note
    assert parsed(home)["mcp_servers"]["serena"] == {"command": "/home/me/bin/my-serena", "args": ["--mine"]}
    assert "mcp_servers.serena" not in _block_text(home)
    assert sync(home).status == "unchanged"


def test_a_serena_the_user_adds_while_sn_is_disabled_survives_remove(tmp_path: Path) -> None:
    home = _sn_disabled_install(tmp_path)
    _codex_inserts(home, CUSTOM_SERENA)
    assert sync(home, remove=True).status == "removed"
    assert parsed(home)["mcp_servers"] == {"serena": {"command": "/home/me/bin/my-serena", "args": ["--mine"]}}


def test_sn_enabled_later_does_not_replace_the_users_serena(tmp_path: Path) -> None:
    home = _sn_disabled_install(tmp_path)
    _codex_inserts(home, CUSTOM_SERENA)
    (home / "config.toml").write_text((home / "config.toml").read_text(encoding="utf-8") + '[plugins."sn@nexus-plugins"]\nenabled = true\n')
    (home / "plugins/cache/nexus-plugins/sn/8.8.0").mkdir(parents=True)
    (home / "plugins/cache/nexus-plugins/sn/8.8.0/mcp.json").write_text(json.dumps({"mcpServers": {
        "serena": {"type": "stdio", "command": "uvx", "args": SERENA_PLUGIN_ARGS}}}))
    result = sync(home)
    assert "serena" not in result.servers and any("serena is defined outside the block" in n for n in result.notes)
    assert parsed(home)["mcp_servers"]["serena"]["command"] == "/home/me/bin/my-serena"


def _older_block(home: Path) -> None:
    """A block as an install before the managed-servers line wrote it."""
    text = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text("\n".join(l for l in text.splitlines() if not l.startswith(servers.MANAGED_MARK)) + "\n",
                                      encoding="utf-8")


def test_an_older_block_is_refreshed_when_its_tables_are_the_ones_the_installer_writes(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _older_block(home)
    _stale(home)
    assert servers.MANAGED_MARK not in _block_text(home)
    note = servers.refresh_servers(home, which=which)
    assert note and "refreshed" in note
    assert parsed(home)["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"
    assert set(parsed(home)["mcp_servers"]) == {"nexus", "nexus-catalog", "serena"}
    assert f"{servers.MANAGED_MARK} nexus, nexus-catalog, serena" in _block_text(home).splitlines()


def test_an_older_block_with_a_table_that_is_not_the_installers_is_refused_and_left_alone(tmp_path: Path) -> None:
    home = _sn_disabled_install(tmp_path)
    _older_block(home)
    _codex_inserts(home, CUSTOM_SERENA)
    before = (home / "config.toml").read_bytes()
    for kw in ({}, {"remove": True}):
        with pytest.raises(servers.CodexConfigError, match=r"mcp_servers\.serena.*Move it out of the block"):
            sync(home, **kw)
    assert servers.refresh_servers(home, which=which).startswith("Codex servers in")  # reported, not raised
    assert (home / "config.toml").read_bytes() == before


# -- what a table inside the block can hold ----------------------------------------------------------------------------

SN_ENABLED = '[plugins."sn@nexus-plugins"]\nenabled = true\n'


def test_a_plugin_enable_table_codex_added_inside_the_block_still_counts_when_deciding_what_to_write(tmp_path: Path) -> None:
    """Codex adds the table that enables a plugin just above END as it adds any other. Reading the config without it would
    take sn for disabled, and a refresh would take serena out of the block."""
    home = make_home(tmp_path, plugins=("conexus", "sn"))
    assert "serena" in sync(home).servers
    outside = (home / "config.toml").read_text(encoding="utf-8").replace(SN_ENABLED, "")
    assert 'sn@nexus-plugins' not in outside
    (home / "config.toml").write_text(outside, encoding="utf-8")
    _codex_inserts(home, SN_ENABLED)
    _stale(home)
    result = sync(home)
    assert result.status == "written" and "serena" in result.servers, result
    assert "serena" in parsed(home)["mcp_servers"]
    assert parsed(home)["plugins"]["sn@nexus-plugins"] == {"enabled": True}
    assert "sn@nexus-plugins" not in _block_text(home)


MULTILINE = '[projects."/x/y"]\nnote = """\nfirst\n[b]\nlast\n"""\ntrust_level = "trusted"\n'


def test_a_table_with_a_header_like_line_inside_a_multi_line_string_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, MULTILINE)
    _stale(home)
    before = (home / "config.toml").read_bytes()
    for kw in ({}, {"dry_run": True}, {"remove": True}):
        with pytest.raises(servers.CodexConfigError, match=r"would change when it is moved out"):
            sync(home, **kw)
    assert (home / "config.toml").read_bytes() == before
    assert servers.refresh_servers(home, which=which).startswith("Codex servers in")


def test_a_table_with_a_multi_line_string_and_no_header_like_line_is_moved_unchanged(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, '[projects."/x/y"]\nnote = """\nfirst\n\nlast\n"""\ntrust_level = "trusted"\n')
    sync(home, remove=True)
    assert parsed(home)["projects"]["/x/y"] == {"note": "first\n\nlast\n", "trust_level": "trusted"}


# -- the rest of the paths ---------------------------------------------------------------------------------------------


def _cache_sn(home: Path, version: str) -> Path:
    root = home / "plugins/cache/nexus-plugins/sn" / version
    root.mkdir(parents=True)
    (root / "mcp.json").write_text(json.dumps({"mcpServers": {
        "serena": {"type": "stdio", "command": "uvx", "args": SERENA_PLUGIN_ARGS}}}))
    return root


def test_the_newest_cached_plugin_version_wins_by_number_not_by_text(tmp_path: Path) -> None:
    home = make_home(tmp_path, plugins=("conexus", "sn"))
    _cache_sn(home, "8.9.0")
    _cache_sn(home, "8.10.0")  # "8.10.0" sorts before "8.9.0" as text and after it as a version
    sync(home)
    assert parsed(home)["mcp_servers"]["serena"]["args"] == serena_args(home, "8.10.0")


def test_an_enabled_sn_with_no_cached_copy_is_skipped_with_a_note(tmp_path: Path) -> None:
    home = make_home(tmp_path, plugins=("conexus",))
    (home / "config.toml").write_text((home / "config.toml").read_text(encoding="utf-8") + SN_ENABLED, encoding="utf-8")
    result = sync(home)
    assert result.servers == ("nexus", "nexus-catalog")
    assert any("sn plugin's cached copy was not found" in n for n in result.notes), result.notes


def test_a_block_with_a_line_outside_any_table_is_refused(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    text = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text(text.replace(f"{servers.MANAGED_MARK} nexus, nexus-catalog, serena\n",
                                                   f"{servers.MANAGED_MARK} nexus, nexus-catalog, serena\nstray = 1\n"),
                                      encoding="utf-8")
    with pytest.raises(servers.CodexConfigError, match=r"line outside any table \('stray = 1'\)"):
        sync(home)


def test_an_older_block_that_does_not_parse_is_refused_and_left_alone(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _older_block(home)
    text = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text(text.replace('args = []', 'args = [', 1), encoding="utf-8")
    before = (home / "config.toml").read_bytes()
    with pytest.raises(servers.CodexConfigError, match="does not parse as TOML"):
        sync(home)
    assert (home / "config.toml").read_bytes() == before


def test_the_check_before_a_rewrite_refuses_a_block_that_does_not_parse() -> None:
    with pytest.raises(servers.CodexConfigError, match="could not be rewritten safely"):
        servers._check_foreign_kept(["[a", "b = 1"], frozenset(), "x = 1\n")  # noqa: SLF001


def test_a_table_with_a_multi_line_array_and_an_array_of_tables_move_unchanged(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _codex_inserts(home, '[matrix]\nrows = [\n  [1, 2],\n  [3, 4],\n]\n', '[[tools]]\nname = "a"\n\n[[tools]]\nname = "b"\n')
    sync(home, remove=True)
    assert parsed(home)["matrix"] == {"rows": [[1, 2], [3, 4]]}
    assert parsed(home)["tools"] == [{"name": "a"}, {"name": "b"}]


def test_the_tool_install_is_looked_for_in_xdg_bin_home_then_dot_local_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    venv = tmp_path / "work" / ".venv"
    monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    monkeypatch.delenv("UV_TOOL_BIN_DIR", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    in_venv = {n: str(venv / "bin" / n) for n in ("nx-mcp-codex", "nx-mcp-catalog")}
    for var, directory in (("XDG_BIN_HOME", tmp_path / "xdg-bin"), (None, tmp_path / "home" / ".local" / "bin")):
        monkeypatch.delenv("XDG_BIN_HOME", raising=False)
        if var:
            monkeypatch.setenv(var, str(directory))
        directory.mkdir(parents=True)
        for exe in in_venv:
            (directory / exe).write_text("#!/bin/sh\n")
            (directory / exe).chmod(0o755)
        home = make_home(tmp_path, plugins=("conexus",), name=f"home-{var}")
        servers.sync_servers(home, which=lambda name: in_venv.get(name) or which(name))
        assert parsed(home)["mcp_servers"]["nexus"]["command"] == str(directory / "nx-mcp-codex"), var


def test_a_config_that_is_not_utf8_is_refused_untouched(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    (home / "config.toml").write_bytes(b'model = "\xff\xfe"\n')
    with pytest.raises(servers.CodexConfigError, match="not UTF-8"):
        sync(home)
    assert (home / "config.toml").read_bytes() == b'model = "\xff\xfe"\n'


def test_a_valid_block_that_lacks_a_server_is_caught_and_the_file_restored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()
    monkeypatch.setattr(servers, "render_block", lambda entries: servers.BEGIN + '\n[mcp_servers.other]\ncommand = "x"\n' + servers.END + "\n")
    with pytest.raises(servers.CodexConfigError, match=r"lacks \['nexus'.*restored"):
        sync(home)
    assert (home / "config.toml").read_bytes() == before


def test_a_failed_check_with_no_file_before_leaves_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "bare-home"
    home.mkdir()
    monkeypatch.setattr(servers, "render_block", lambda entries: servers.BEGIN + '\n[mcp_servers.other]\ncommand = "x"\n' + servers.END + "\n")
    with pytest.raises(servers.CodexConfigError, match="restored"):
        servers.sync_servers(home, which=which)
    assert not (home / "config.toml").exists() and not list(home.glob("config.toml*"))


def test_a_write_that_cannot_replace_the_file_leaves_it_and_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = make_home(tmp_path)
    before = (home / "config.toml").read_bytes()

    def refuse(src, dst):
        raise PermissionError("read-only")

    setattr_in(monkeypatch, servers, "os.replace", refuse)
    with pytest.raises(PermissionError):
        sync(home)
    monkeypatch.undo()
    assert (home / "config.toml").read_bytes() == before
    assert not list(home.glob("config.toml.*.tmp"))


def test_refresh_says_it_would_refresh_on_a_dry_run_and_what_it_kept_when_it_did(tmp_path: Path) -> None:
    home = make_home(tmp_path)
    sync(home)
    _stale(home)
    assert servers.refresh_servers(home, which=which, dry_run=True).endswith("would be refreshed.")
    done = servers.refresh_servers(home, which=which)
    assert "refreshed (previous file kept as config.toml.nexus-backup-" in done
