# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.1.9; src/nexus/codex_doctor.py
# class: U
"""What ``nx doctor`` and ``setup_status`` say about Codex: its version against the floor and the conexus hooks' trust.

Codex runs a plugin hook only when the user trusts it, and it distrusts a trusted hook whose declaration or plugin files changed
(``codex-rs/hooks/src/engine/plugin_trust.rs``, rust-v0.177.4). The doctor recomputes the two hashes from ``config.toml`` and the
installed plugin, and never starts ``codex app-server`` (which syncs plugins and creates databases in the home it runs against):
``test_no_code_path_runs_codex_beyond_version`` is that behaviour, and the install gate compares the computation with a real Codex.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import stat
import subprocess
import tomllib
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus import codex_doctor as cd
from nexus import codex_servers, plugin_lockstep
from nexus.cli import main
from nexus.mcp import _first_run, setup_tools

ROOT = Path(__file__).resolve().parents[1]
FLOOR = "0.177.4"
PLUGIN_ID = "conexus@nexus-local"


def _install(home: Path, *, version: str = "8.8.0") -> Path:
    """The rendered conexus package where ``codex plugin add`` caches it."""
    target = home / "plugins" / "cache" / "nexus-local" / "conexus" / version
    shutil.copytree(ROOT / "codex" / "conexus", target)
    return target


def _config(home: Path, installed: Path, *, trust: set[str] | None = None, skip: set[str] = frozenset(),  # type: ignore[assignment]
            content: str | None = None, enabled: bool = True, extra: str = "") -> None:
    """``config.toml`` with the plugin enabled and the named events trusted (all of them when *trust* is None)."""
    lines = [f'[plugins."{PLUGIN_ID}"]', f"enabled = {str(enabled).lower()}", ""]
    declared = json.loads((installed / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    digest = content or cd.content_hash(installed, 1e18)
    for event, groups in declared.items():
        if event in skip or (trust is not None and event not in trust):
            continue
        for g, group in enumerate(groups):
            for h, handler in enumerate(group["hooks"]):
                lines += [f'[hooks.state."{cd.hook_key(PLUGIN_ID, event, g, h)}"]',
                          f'trusted_hash = "{cd.declaration_hash(event, group, handler)}"', f'trusted_content_hash = "{digest}"', ""]
    (home / "config.toml").write_text("\n".join(lines) + extra, encoding="utf-8")


def _run(version: str = "codex-cli 0.177.4"):
    def run(argv: list[str], timeout: float) -> str | None:
        return version if argv[1:] == ["--version"] else None
    return run


def _check(home: Path, tmp_path: Path, version: str = "codex-cli 0.177.4") -> list[cd.Row]:
    return cd.check(codex=tmp_path / "codex", run=_run(version), home=home)


def _texts(rows: list[cd.Row], level: str | None = None) -> str:
    return "\n".join(r.text for r in rows if level is None or r.level == level)


@pytest.fixture
def home(tmp_path: Path) -> tuple[Path, Path]:
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    return codex_home, _install(codex_home)


def test_the_floor_is_the_version_the_package_was_verified_on() -> None:
    assert cd.FLOOR == (0, 177, 4)


@pytest.mark.parametrize(("text", "parsed"), [("codex-cli 0.177.4", (0, 177, 4)), ("codex 0.180.0-alpha.2\n", (0, 180, 0)),
                                              ("codex-cli 1.2.3", (1, 2, 3)), ("nonsense", None), ("", None)])
def test_a_version_is_read_from_the_cli_line(text: str, parsed: tuple | None) -> None:
    assert cd.parse_version(text) == parsed


@pytest.mark.parametrize(("version", "level"), [("codex-cli 0.177.4", "ok"), ("codex-cli 0.178.0", "ok"), ("codex-cli 0.177.3", "warn"),
                                                ("codex-cli 0.100.0", "warn"), ("garbled", "warn")])
def test_a_version_below_the_floor_warns_and_names_the_floor(tmp_path: Path, version: str, level: str) -> None:
    rows = _check(tmp_path / "empty-home", tmp_path, version)
    assert rows[0].level == level
    if level == "warn":
        assert FLOOR in rows[0].text


def test_no_codex_says_nothing(tmp_path: Path) -> None:
    assert cd.check(codex=None, home=tmp_path) == []


# --- trust, from config.toml and the installed plugin -------------------------------------------------------------------------


def test_every_hook_trusted_is_one_ok_row(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    rows = _check(codex_home, tmp_path)
    assert "6 conexus hooks trusted" in _texts(rows, "ok")
    assert not [r for r in rows if r.level == "warn"]


def test_a_fresh_home_leaves_every_hook_untrusted_and_says_what_that_costs(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed, trust=set())
    rows = _check(codex_home, tmp_path)
    warned = _texts(rows, "warn")
    assert "6 untrusted" in warned and "SessionStart" in warned and "Stop" in warned and "without a message" in warned
    assert "/hooks" in warned
    assert not [r for r in rows[1:] if r.level == "ok" and "hooks trusted" in r.text], "an all-untrusted listing reports no ok hook row"


def test_some_untrusted_names_them_and_counts_the_trusted(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed, skip={"Stop", "SessionEnd"})
    rows = _check(codex_home, tmp_path)
    assert "2 untrusted (SessionEnd, Stop)" in _texts(rows, "warn")
    assert "4 of 6 conexus hooks trusted" in _texts(rows, "ok")


def _assert_review(text: str, reason: str) -> None:
    assert "hook review pending" in text.lower() and reason in text
    assert "Review hooks" in text and "interactive Codex CLI" in text and "/hooks" in text
    assert "desktop chat" in text and "conexus@" in text
    assert "Nothing is missing" not in text


def test_desktop_setup_without_codex_on_path_preserves_approval_state(
        home: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex_home, installed = home
    _config(codex_home, installed, skip={"Stop"})
    config = codex_home / "config.toml"
    before = config.read_bytes()
    bundle = tmp_path / "ChatGPT.app" / "bin" / "codex"
    bundle.parent.mkdir(parents=True)
    bundle.touch(mode=0o755)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    monkeypatch.delenv(cd.CODEX_BIN_ENV, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(cd, "MAC_APP_CODEX", (bundle,))
    monkeypatch.setattr(cd, "_run", _run())
    monkeypatch.setattr(setup_tools, "usable_service", lambda: True)
    monkeypatch.setattr(setup_tools, "setup_script", lambda: None)
    assert cd.find_codex() == bundle
    for answer in (setup_tools.run_setup("local", False), _first_run.codex_status_answer(setup_tools.run_status()),
                   cd.render(cd.check(codex=cd.find_codex()))):
        _assert_review(answer, "1 untrusted (Stop)")
        assert str(bundle) in answer
    assert config.read_bytes() == before
    monkeypatch.setattr(codex_servers, "which_off_cwd", lambda name: f"/bin/{name}")
    result = CliRunner().invoke(main, ["codex", "install-servers", "--home", str(codex_home), "--no-agents"])
    assert result.exit_code == 0, result.output
    _assert_review(result.output, "1 untrusted (Stop)")
    assert str(bundle) in result.output
    assert tomllib.loads(config.read_text())["hooks"] == tomllib.loads(before.decode())["hooks"]
    monkeypatch.setattr(cd, "MAC_APP_CODEX", ())
    emitted: list[str] = []
    cd.print_check(emitted.append)
    for answer in (*emitted, _first_run.codex_status_answer(setup_tools.run_status())):
        _assert_review(answer, "1 untrusted (Stop)")
        assert str(bundle) not in answer
    monkeypatch.delenv("NX_MCP_HOST")
    assert setup_tools.run_setup("local", False) == setup_tools.NOTHING_MISSING
    assert _first_run.codex_status_answer("plain") == "plain"


@pytest.mark.parametrize(("mode", "usable", "script", "expected"), [
    ("local", False, False, "nx init"),
    ("cli-only", False, False, "CLI is already installed"),
    ("local", True, True, "Setup failed"),
    ("cloud", True, False, "a Nexus service is configured"),
])
def test_pending_review_keeps_the_setup_result_and_never_runs_codex(
        home: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, mode: str, usable: bool, script: bool, expected: str) -> None:
    codex_home, installed = home
    _config(codex_home, installed, skip={"SessionStart"})
    config = codex_home / "config.toml"
    before = config.read_bytes()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    monkeypatch.setattr(cd, "find_codex", lambda: pytest.fail("setup only needs the cached plugin"))
    monkeypatch.setattr(setup_tools, "usable_service", lambda: usable)
    monkeypatch.setattr(setup_tools, "setup_script", lambda: Path("setup") if script else None)
    monkeypatch.setattr(setup_tools, "_call_script", lambda *_: {"state": "failed", "log": "/setup.log"})
    result = setup_tools.run_setup(mode, False)
    assert expected in result
    _assert_review(result, "1 untrusted (SessionStart)")
    assert config.read_bytes() == before


def test_version_only_refresh_invalidates_all_six_approvals_without_rewriting_them(
        home: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    codex_home, installed = home
    root = codex_home / "plugins/cache/nexus-plugins/conexus"
    root.mkdir(parents=True)
    old = installed.rename(root / "8.10.0")
    manifest = old / "plugin.json"
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "version": "8.10.0"}))
    _config(codex_home, old)
    config = codex_home / "config.toml"
    config.write_text(config.read_text().replace("conexus@nexus-local", "conexus@nexus-plugins")
                      + '\n[marketplaces.nexus-plugins]\nsource_type="git"\nsource="https://github.com/Hellblazer/nexus.git"\n')
    before = config.read_bytes()
    hooks = (old / "hooks/hooks.json").read_bytes()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("NX_MCP_HOST", "codex")
    monkeypatch.setattr(plugin_lockstep, "wheel_version", lambda: "8.10.1")
    monkeypatch.setattr(cd, "find_codex", lambda: Path("/bin/codex"))
    monkeypatch.setattr(cd, "_run", _run())
    assert "6 conexus hooks trusted" in cd.render(cd.check(codex=cd.find_codex()))
    new = root / "8.10.1"

    def run(argv, **kwargs):
        if argv[2:] == ["marketplace", "upgrade", "nexus-plugins"]:
            old.rename(new)
            changed = new / "plugin.json"
            changed.write_text(changed.read_text().replace('"8.10.0"', '"8.10.1"'))
        else:
            assert argv[2] == "list"
        version = json.loads(((new if new.exists() else old) / "plugin.json").read_text())["version"]
        return subprocess.CompletedProcess(argv, 0, json.dumps({"installed": [
            {"pluginId": "conexus@nexus-plugins", "version": version}]}))

    def upgrade():
        return plugin_lockstep.converge_codex(home=codex_home, dry_run=False, run=run, codex_path="/bin/codex")

    first = upgrade()
    assert first and "Codex plugin files updated" in first
    assert "--idle-only --check" in first and "--idle-only --catch-up" in first
    assert (new / "hooks/hooks.json").read_bytes() == hooks
    answer = _first_run.codex_status_answer(setup_tools.NOTHING_MISSING)
    for text in (first, upgrade(), answer, cd.render(cd.check(codex=cd.find_codex()))):
        _assert_review(text or "", "6 changed since trusted")
    assert "service unavailable" in _first_run.codex_status_answer("service unavailable")
    assert config.read_bytes() == before


def test_a_changed_plugin_file_distrusts_every_hook(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks" / "guidance.md").write_text("changed\n", encoding="utf-8")
    rows = _check(codex_home, tmp_path)
    assert "6 changed since trusted" in _texts(rows, "warn")
    assert "hooks trusted" not in _texts(rows, "ok")


def test_a_changed_declaration_distrusts_that_hook_only(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    path = installed / "hooks" / "hooks.json"
    declared = json.loads(path.read_text(encoding="utf-8"))
    declared["hooks"]["Stop"][0]["hooks"][0]["timeout"] += 1
    path.write_text(json.dumps(declared), encoding="utf-8")
    current = cd.content_hash(installed, 1e18)
    text = (codex_home / "config.toml").read_text(encoding="utf-8")
    # keep the content approval current so only the declaration differs
    (codex_home / "config.toml").write_text(re.sub(r'trusted_content_hash = "[^"]+"', f'trusted_content_hash = "{current}"', text),
                                            encoding="utf-8")
    rows = _check(codex_home, tmp_path)
    assert "1 changed since trusted (Stop)" in _texts(rows, "warn") and "5 of 6" in _texts(rows, "ok")


def test_an_approval_without_a_content_hash_is_not_claimed_trusted(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    text = (codex_home / "config.toml").read_text(encoding="utf-8")
    (codex_home / "config.toml").write_text("\n".join(x for x in text.splitlines() if not x.startswith("trusted_content_hash")),
                                            encoding="utf-8")
    rows = _check(codex_home, tmp_path)
    assert "older Codex" in _texts(rows, "warn") and "/hooks" in _texts(rows, "warn")
    assert "hooks trusted" not in _texts(rows, "ok")


def test_a_hook_the_user_disabled_is_named(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed, skip={"Stop"}, extra=f'\n[hooks.state."{cd.hook_key(PLUGIN_ID, "Stop", 0, 0)}"]\nenabled = false\n')
    text = (codex_home / "config.toml").read_text(encoding="utf-8")
    assert "disabled (Stop)" in _texts(_check(codex_home, tmp_path), "warn"), text


def test_a_plugin_that_is_not_enabled_or_not_cached_is_said_plainly(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    assert "not enabled" in _texts(_check(tmp_path / "nowhere", tmp_path))
    _config(codex_home, installed, enabled=False)
    assert "not enabled" in _texts(_check(codex_home, tmp_path))
    _config(codex_home, installed)
    shutil.rmtree(codex_home / "plugins")
    assert "no installed copy" in _texts(_check(codex_home, tmp_path), "warn"), "enabled with nothing cached is a warning, not an ok"
    installed = _install(codex_home)
    (installed / "hooks" / "hooks.json").unlink()
    assert "no installed copy with a hooks file" in _texts(_check(codex_home, tmp_path), "warn")


def test_an_unreadable_config_is_a_warning_not_a_crash(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, _ = home
    (codex_home / "config.toml").write_text("[[[ not toml", encoding="utf-8")
    assert "check /hooks in Codex" in _texts(_check(codex_home, tmp_path), "warn")


def test_a_fingerprint_over_the_deadline_is_a_warning(home: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    monkeypatch.setattr(cd, "TOTAL_DEADLINE_S", -1.0)
    assert "could not read their trust" in _texts(_check(codex_home, tmp_path), "warn")


def test_an_event_codex_did_not_ship_is_never_reported_trusted(home: tuple[Path, Path], tmp_path: Path) -> None:
    """A state entry for an unknown event can carry the very hash this check computes; it is still not a claim of trusted."""
    codex_home, installed = home
    path = installed / "hooks" / "hooks.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["hooks"]["FutureEvent"] = [{"hooks": [{"type": "command", "command": "x"}]}]
    path.write_text(json.dumps(document), encoding="utf-8")
    group = document["hooks"]["FutureEvent"][0]
    _config(codex_home, installed, skip={"FutureEvent"}, extra=f'[hooks.state."{cd.hook_key(PLUGIN_ID, "FutureEvent", 0, 0)}"]\n'
            f'trusted_hash = "{cd.declaration_hash("FutureEvent", group, group["hooks"][0])}"\n'
            f'trusted_content_hash = "{cd.content_hash(installed, 1e18)}"\n')
    rows = _check(codex_home, tmp_path)
    assert "1 for an event this check does not know (FutureEvent)" in _texts(rows, "warn")
    assert "/hooks" in _texts(rows, "warn")
    assert "6 of 7 conexus hooks trusted" in _texts(rows, "ok"), "the unknown event is not among the trusted"


def test_the_known_events_are_the_ones_the_schema_fixtures_cover() -> None:
    names = {"".join(part.title() for part in f.name.split(".")[0].split("-"))
             for f in (ROOT / "tests" / "fixtures" / "codex_hooks").glob("*.command.input.schema.json")}
    assert names == set(cd.KNOWN_EVENTS)


@pytest.mark.parametrize("config", ['hooks = "scalar"\n', 'hooks = ["a"]\n', '[hooks]\nstate = "x"\n',
                                    f'[hooks.state]\n"{PLUGIN_ID}:hooks/hooks.json:stop:0:0" = "x"\n'])
def test_a_config_shape_codex_does_not_write_is_a_named_warning_with_the_hooks_pointer(
        home: tuple[Path, Path], tmp_path: Path, config: str) -> None:
    codex_home, installed = home
    plugin = f'[plugins."{PLUGIN_ID}"]\nenabled = true\n'
    (codex_home / "config.toml").write_text(config + plugin if config.startswith("hooks =") else plugin + config, encoding="utf-8")
    text = _texts(_check(codex_home, tmp_path), "warn")
    assert "could not read their trust" in text and "check /hooks in Codex" in text


@pytest.mark.parametrize("document", ['["not", "a", "table"]', '{"hooks": []}', '{"hooks": {"Stop": "x"}}', '{"hooks": {"Stop": ["x"]}}',
                                      '{"hooks": {"Stop": [{"hooks": "x"}]}}'])
def test_a_hooks_file_of_another_shape_is_a_named_warning_with_the_hooks_pointer(
        home: tuple[Path, Path], tmp_path: Path, document: str) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks" / "hooks.json").write_text(document, encoding="utf-8")
    text = _texts(_check(codex_home, tmp_path), "warn")
    assert "could not read their trust" in text and "check /hooks in Codex" in text


def test_an_unforeseen_failure_still_points_at_the_hooks_screen(home: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex_home, _ = home
    monkeypatch.setattr(cd, "_hook_rows", lambda *_: (_ for _ in ()).throw(RuntimeError("x")))
    assert "a check failed (RuntimeError); check /hooks in Codex" in _texts(_check(codex_home, tmp_path), "warn")


def test_the_check_is_bounded_at_three_seconds() -> None:
    assert cd.TOTAL_DEADLINE_S <= 3.0


# --- the behaviour: no Codex process but --version ---------------------------------------------------------------------------


def _fake_codex(tmp_path: Path) -> tuple[Path, Path]:
    """A ``codex`` that logs its argv and writes under ``$CODEX_HOME`` as the real 0.177.4 does: any run creates
    ``tmp/arg0-macos/codex-arg0XXXX/{.lock,applypatch,apply_patch}`` (measured), and anything but ``--version`` also what app-server writes."""
    log = tmp_path / "spawned.log"
    script = tmp_path / "bin" / "codex"
    script.parent.mkdir()
    script.write_text(
        f'#!/bin/sh\necho "$@" >> "{log}"\n'
        'if [ -d "$CODEX_HOME" ]; then d="$CODEX_HOME/tmp/arg0-macos/codex-arg0$$"; mkdir -p "$d"; '
        ': > "$d/.lock"; : > "$d/applypatch"; : > "$d/apply_patch"; fi\n'
        'if [ "$1" = "--version" ]; then echo "codex-cli 0.177.4"; exit 0; fi\n'
        'mkdir -p "$CODEX_HOME/plugins/.tmp"; : > "$CODEX_HOME/state_5.sqlite"; echo "{}"\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script, log


@pytest.mark.skipif(os.name == "nt", reason="the fake codex is a shell script")
def test_no_code_path_runs_codex_beyond_version(home: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The doctor and the Codex ``setup_status`` answer run only ``codex --version`` against the real ``CODEX_HOME``: no app-server,
    no ``mcp list``, and nothing created in the home (at 0.177.4 an app-server start creates databases there and syncs plugins)."""

    codex_home, installed = home
    _config(codex_home, installed)
    before = sorted(str(p.relative_to(codex_home)) for p in codex_home.rglob("*"))
    script, log = _fake_codex(tmp_path)
    scratch_root = tmp_path / "scratch-root"
    scratch_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv(cd.CODEX_BIN_ENV, str(script))
    monkeypatch.setattr("nexus.mcp.codex_profile.is_codex_host", lambda: True)
    rows = cd.check(codex=cd.find_codex())
    answer = _first_run.codex_status_answer("status")
    emitted: list[str] = []
    cd.print_check(emitted.append)
    assert rows and "Codex 0.177.4" in answer and emitted
    assert log.read_text(encoding="utf-8").split("\n")[:-1] == ["--version"] * 3, "three callers, each a version read and nothing else"
    assert sorted(str(p.relative_to(codex_home)) for p in codex_home.rglob("*")) == before, "the real home is left as it was"
    assert list(scratch_root.iterdir()) == [], "the throwaway home the version read ran in is removed"


def test_the_shipped_module_has_no_way_to_start_app_server() -> None:
    assert not hasattr(cd, "_hooks_listing")


# --- the hashes ------------------------------------------------------------------------------------------------------------------


def test_the_hook_key_is_the_plugin_the_file_the_event_and_the_indexes() -> None:
    assert cd.hook_key("conexus@m", "SessionStart", 0, 0) == "conexus@m:hooks/hooks.json:session_start:0:0"
    assert cd.hook_key("conexus@m", "UserPromptSubmit", 1, 2) == "conexus@m:hooks/hooks.json:user_prompt_submit:1:2"


def test_a_command_handler_hashes_as_async_false_and_an_mcp_tool_as_written() -> None:
    command = {"type": "command", "command": "x", "timeout": 3}
    assert cd.declaration_hash("Stop", {"hooks": [command]}, command) == cd.declaration_hash(
        "Stop", {"hooks": [command]}, {**command, "async": False})
    tool = {"type": "mcp_tool", "server": "s", "tool": "t", "input": {}, "timeout": 3}
    assert cd.declaration_hash("UserPromptSubmit", {}, tool) != cd.declaration_hash("UserPromptSubmit", {}, {**tool, "async": False})


def test_a_matcher_changes_the_declaration_and_none_does_not() -> None:
    handler = {"type": "command", "command": "x"}
    assert cd.declaration_hash("Stop", {"matcher": None}, handler) == cd.declaration_hash("Stop", {}, handler)
    assert cd.declaration_hash("Stop", {"matcher": "Bash"}, handler) != cd.declaration_hash("Stop", {}, handler)


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def test_the_content_hash_ignores_what_codex_ignores_and_sees_everything_else(tmp_path: Path) -> None:
    base = {"a.txt": b"one", "sub/b.txt": b"two"}
    reference = cd.content_hash(_tree(tmp_path / "r", base), 1e18)
    noisy = cd.content_hash(_tree(tmp_path / "n", {**base, "__pycache__/x.pyc": b"z", "m.pyc": b"z", "pkg.egg-info/PKG": b"z",
                                                  ".venv/bin/python": b"z"}), 1e18)
    assert noisy == reference
    assert cd.content_hash(_tree(tmp_path / "e1", {**base, "a.txt": b"One"}), 1e18) != reference
    assert cd.content_hash(_tree(tmp_path / "e2", {**base, "c.txt": b""}), 1e18) != reference
    assert cd.content_hash(_tree(tmp_path / "e3", {"a.txt": b"one", "sub/c.txt": b"two"}), 1e18) != reference
    (tmp_path / "e4").mkdir()
    _tree(tmp_path / "e4", base)
    (tmp_path / "e4" / "empty-dir").mkdir()
    assert cd.content_hash(tmp_path / "e4", 1e18) != reference


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlink_in_the_plugin_is_refused_as_codex_refuses_it(tmp_path: Path) -> None:
    root = _tree(tmp_path / "p", {"a.txt": b"one"})
    (root / "link").symlink_to(root / "a.txt")
    with pytest.raises(OSError, match="unsupported"):
        cd.content_hash(root, 1e18)


def test_find_codex_prefers_the_environment_then_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "mycodex"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("NX_CODEX_BIN", str(fake))
    assert cd.find_codex() == fake
    monkeypatch.setenv("NX_CODEX_BIN", str(tmp_path / "missing"))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    monkeypatch.setattr(cd, "MAC_APP_CODEX", (tmp_path / "no-app",))
    assert cd.find_codex() is None


def test_the_rows_render_as_doctor_lines() -> None:
    text = cd.render([cd.Row("ok", "fine"), cd.Row("warn", "bad")])
    assert text.splitlines() == ["[✓] fine", "[!] bad"]




# --- the real binary ------------------------------------------------------------------------------------------------------


def _real_codex() -> Path | None:
    value = os.environ.get("NX_CODEX_BIN")
    if value and Path(value).exists():
        return Path(value)
    return cd.find_codex()


@pytest.mark.skipif(_real_codex() is None, reason="no Codex CLI")
def test_the_real_codex_answers_its_version_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    codex = _real_codex()
    assert codex is not None
    throwaway, scratch_root = tmp_path / "throwaway-home", tmp_path / "scratch-root"
    throwaway.mkdir()
    scratch_root.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(throwaway))
    monkeypatch.setattr(tempfile, "tempdir", str(scratch_root))
    rows = cd.check(codex=codex)
    assert rows and rows[0].text.startswith("Codex ")
    assert list(throwaway.iterdir()) == [], "the real binary, run through the doctor, writes nothing under the CODEX_HOME it inherited"
    assert list(scratch_root.iterdir()) == [], "and the empty home it was given instead is removed"


def test_the_declaration_hash_is_what_a_real_codex_reported() -> None:
    """``tests/fixtures/codex_hooks/trust_golden.json`` holds each hook's declaration and the hash ``codex 0.177.4`` listed for it
    (``hooks/list`` ``currentHash``, the part before the slash), so the doctor's re-implementation is checked against a value it did
    not compute. The install gate repeats the comparison live, with the content hash, on every run."""
    golden = json.loads((ROOT / "tests" / "fixtures" / "codex_hooks" / "trust_golden.json").read_text(encoding="utf-8"))["hooks"]
    assert len(golden) == 6
    for event, entry in golden.items():
        assert cd.declaration_hash(event, entry["group"], entry["group"]["hooks"][0]) == entry["hash"], event


@pytest.mark.parametrize("extra_plugin", [True, False])
def test_doctor_and_setup_refuse_ambiguous_hook_trust(home: tuple[Path, Path], tmp_path: Path, extra_plugin: bool) -> None:
    codex_home, installed = home
    extra = '[plugins."conexus@another"]\nenabled = true\n' if extra_plugin else ""
    if not extra_plugin:
        _install(codex_home, version="8.7.0")
    _config(codex_home, installed, extra=extra)
    rows = _check(codex_home, tmp_path)
    assert "multiple" in _texts(rows, "warn")
    assert "hooks trusted" not in _texts(rows, "ok")
    assert "multiple" in (cd.review_notice(codex_home) or "")


# -- the guard's scripts in the installed package (nexus-e7rm4) -----------------------------------------------------------------------------


def _scripts_texts(rows: list[cd.Row]) -> str:
    return "\n".join(r.text for r in rows if r.text.startswith("Codex Git guard"))


def test_an_unchanged_package_has_no_finding_about_its_scripts(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    manifest = json.loads((installed / "hooks/scripts-manifest.json").read_text(encoding="utf-8"))
    assert len(manifest) > 1 and (installed / "hooks/scripts/routing/subagent_git_write_requires_orchestrator.py").is_file(), "non-vacuity"
    assert _scripts_texts(_check(codex_home, tmp_path)) == ""
    (installed / "hooks/scripts/__pycache__").mkdir(exist_ok=True)
    (installed / "hooks/scripts/__pycache__/x.cpython-313.pyc").write_bytes(b"\0")
    assert _scripts_texts(_check(codex_home, tmp_path)) == "", "bytecode the guard itself writes is not a change (Codex ignores it too)"


def test_an_edited_script_is_named_with_what_to_do(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks/scripts/_exec_path.py").write_text("# edited\n", encoding="utf-8")
    text = _scripts_texts(_check(codex_home, tmp_path))
    assert "changed since it was installed: _exec_path.py" in text and "missing" not in text and "not part of the package" not in text
    assert "Reinstall the conexus plugin" in text and "approve its hooks again" in text and "does not run" in text


def test_a_removed_script_is_named(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks/scripts/routing/_lib.py").unlink()
    text = _scripts_texts(_check(codex_home, tmp_path))
    assert "missing: routing/_lib.py" in text and "changed since" not in text


def test_an_extra_file_under_the_scripts_is_named(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks/scripts/routing/planted.py").write_text("", encoding="utf-8")
    text = _scripts_texts(_check(codex_home, tmp_path))
    assert "not part of the package: routing/planted.py" in text and "missing" not in text


def test_each_kind_of_change_is_named_in_one_row(home: tuple[Path, Path], tmp_path: Path) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks/scripts/_interpreter.py").write_text("x", encoding="utf-8")
    (installed / "hooks/scripts/_audience.py").unlink()
    (installed / "hooks/scripts/new.py").write_text("", encoding="utf-8")
    rows = [r for r in _check(codex_home, tmp_path) if r.text.startswith("Codex Git guard")]
    assert len(rows) == 1 and rows[0].level == "warn" and rows[0].review_pending
    assert all(x in rows[0].text for x in ("_interpreter.py", "_audience.py", "new.py"))


def test_a_script_with_windows_line_ends_is_not_a_change(home: tuple[Path, Path], tmp_path: Path) -> None:
    """A Windows install may hold the package with ``\\r\\n``; the manifest is over ``\\n``."""
    codex_home, installed = home
    _config(codex_home, installed)
    script = installed / "hooks/scripts/_exec_path.py"
    script.write_bytes(script.read_bytes().replace(b"\n", b"\r\n"))
    assert _scripts_texts(_check(codex_home, tmp_path)) == ""


def test_no_codex_package_gives_no_script_finding(tmp_path: Path) -> None:
    empty = tmp_path / "empty-home"
    empty.mkdir()
    assert _scripts_texts(_check(empty, tmp_path)) == ""
    (empty / "config.toml").write_text(f'[plugins."{PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
    assert _scripts_texts(_check(empty, tmp_path)) == "", "enabled but not cached: the hooks row says so, this one has nothing to compare"


def test_a_package_without_a_manifest_gives_no_script_finding(home: tuple[Path, Path], tmp_path: Path) -> None:
    """An older package has neither the scripts nor the manifest."""
    codex_home, installed = home
    (installed / "hooks/scripts-manifest.json").unlink()
    _config(codex_home, installed)
    (installed / "hooks/scripts/_exec_path.py").write_text("# edited\n", encoding="utf-8")
    assert _scripts_texts(_check(codex_home, tmp_path)) == ""


def test_several_cached_versions_give_no_script_finding_but_the_hooks_row_says_why(home: tuple[Path, Path], tmp_path: Path) -> None:
    """The newest cached copy need not be the active one, so a script row for either could name the wrong package. The hooks row
    already tells the user to keep one cached version (the same refusal the hook trust check makes), and it does so here."""
    codex_home, installed = home
    _install(codex_home, version="8.7.0")
    _config(codex_home, installed)
    (installed / "hooks/scripts/_exec_path.py").write_text("# edited\n", encoding="utf-8")
    rows = _check(codex_home, tmp_path)
    assert _scripts_texts(rows) == ""
    assert "multiple" in _texts(rows, "warn") and "one cached version" in _texts(rows, "warn")


def test_setup_status_shows_the_script_finding_without_a_codex_launcher(home: tuple[Path, Path]) -> None:
    codex_home, installed = home
    _config(codex_home, installed)
    (installed / "hooks/scripts/_exec_path.py").write_text("# edited\n", encoding="utf-8")
    rows = cd.check(codex=None, home=codex_home)
    assert "_exec_path.py" in _scripts_texts(rows)


def test_the_manifest_lists_exactly_what_the_build_copies() -> None:
    manifest = json.loads((ROOT / "codex/conexus/hooks/scripts-manifest.json").read_text(encoding="utf-8"))
    on_disk = {p.relative_to(ROOT / "codex/conexus/hooks/scripts").as_posix() for p in (ROOT / "codex/conexus/hooks/scripts").rglob("*.py")
               if "__pycache__" not in p.parts}
    assert set(manifest) == on_disk and len(on_disk) > 1
