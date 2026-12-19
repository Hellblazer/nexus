# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade step only touches an installed, upstream Git marketplace."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib

import pytest

from nexus import codex_doctor
from nexus import codex_servers as servers
from nexus import plugin_lockstep as plugins
from nexus.commands import upgrade as upgrade_command


def _install_skills(home: Path, name: str = "conexus") -> Path:
    """Exercise current-release fixtures with the actual generated files, even after the next version bump."""
    root = home / "plugins/cache/nexus-plugins" / name / plugins.wheel_version()
    package = Path(__file__).parents[1] / "codex" / name
    shutil.copytree(package / "skills", root / "skills")
    shutil.copyfile(package / "skill-files.json", root / "skill-files.json")
    return root


@pytest.mark.parametrize("source", ["./snapshot", "https://example.org/other.git"])
def test_unrelated_or_local_marketplace_is_left_alone(tmp_path: Path, source: str) -> None:
    _install_skills(tmp_path)
    (tmp_path / "config.toml").write_text(
        f'[marketplaces.nexus-plugins]\nsource_type="git"\nsource="{source}"\n'
        '[plugins."conexus@nexus-plugins"]\nenabled=true\n'
    )
    assert plugins.converge_codex(home=tmp_path, dry_run=False, run=pytest.fail) is None


def test_codex_refreshes_once_and_checks_the_installed_version(tmp_path: Path) -> None:
    _install_skills(tmp_path)
    _install_skills(tmp_path, "sn")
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


# --- the branches the first version of this file left unrun (code review of 2026-12-15) -------------------------------

CODEX = "/bin/codex"
GIT_MARKET = ('[marketplaces.nexus-plugins]\nsource_type="git"\nsource="https://github.com/Hellblazer/nexus.git"\n'
              '[plugins."conexus@nexus-plugins"]\nenabled=true\n')


class FakeCodex:
    """A runner that checks every call it gets: the program, the subcommand shape, the working directory, the
    environment, the timeout and ``check``. A call it does not expect fails the test."""

    def __init__(self, home: Path, *, versions: list[str] | None = None, fail_on: tuple[str, ...] | None = None,
                 error: BaseException | None = None, garbage: bool = False) -> None:
        self.home, self.versions, self.fail_on, self.error, self.garbage = home, list(versions or []), fail_on, error, garbage
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        assert argv[:2] == [CODEX, "plugin"], argv
        assert kwargs["cwd"] == self.home and kwargs["check"] is True and kwargs["timeout"] == plugins.UPDATE_TIMEOUT_S
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["env"]["CODEX_HOME"] == str(self.home.resolve())
        self.calls.append(argv)
        verb = tuple(argv[2:])
        if self.fail_on is not None and verb[: len(self.fail_on)] == self.fail_on:
            if self.error:
                raise self.error
        if verb == ("list", "--marketplace", "nexus-plugins", "--json"):
            if self.garbage:
                return subprocess.CompletedProcess(argv, 0, "not json")
            version = self.versions.pop(0)
            return subprocess.CompletedProcess(argv, 0, json.dumps(
                {"installed": [{"pluginId": "conexus@nexus-plugins", "version": version}]}))
        assert verb == ("marketplace", "upgrade", "nexus-plugins"), argv
        return subprocess.CompletedProcess(argv, 0, "")


def converge(home: Path, run, **kw):
    return plugins.converge_codex(home=home, dry_run=kw.pop("dry_run", False), run=run, codex_path=kw.pop("codex_path", CODEX), **kw)


def test_a_lagging_plugin_that_the_refresh_brings_current_reports_the_update(tmp_path: Path) -> None:
    _install_skills(tmp_path)
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    run = FakeCodex(tmp_path, versions=["0.1.0", plugins.wheel_version()])
    assert converge(tmp_path, run) == (
        "Codex plugin files updated. Review the hooks and restart Codex Desktop before verifying a receiving thread. "
        "For mail, stop any old watcher, run a normal turn and confirm tuple_subscriptions. "
        "Run nx codex wake --idle-only --check --thread UUID --identity ID. "
        "To include waiting mail, start nx codex wake --idle-only --catch-up --thread UUID --identity ID "
        "(may start paid turns). Verify a matching reply with the sender."
    )
    assert [c[2] for c in run.calls] == ["list", "marketplace", "list"]


def test_a_current_plugin_is_not_refreshed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugins, "wheel_version", lambda: "8.10.7")
    _install_skills(tmp_path)
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    run = FakeCodex(tmp_path, versions=[plugins.wheel_version()])
    assert converge(tmp_path, run) is None
    assert [c[2] for c in run.calls] == ["list"]


def test_a_missing_codex_cli_names_the_command_to_run_by_hand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_skills(tmp_path)
    monkeypatch.setattr(codex_doctor, "MAC_APP_CODEX", ())
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    asked: list[tuple[str, bool]] = []
    monkeypatch.setattr(plugins, "which_off_cwd", lambda name, *, allow_batch=False: asked.append((name, allow_batch)))
    notice = plugins.converge_codex(home=tmp_path, dry_run=False, run=pytest.fail)
    assert asked == [("codex", True)]
    assert notice == "Codex CLI unavailable. Check plugin updates with codex plugin marketplace upgrade nexus-plugins"


def _bundle_runner(expected: Path):
    versions = iter(["0.1.0", plugins.wheel_version()])
    verbs: list[str] = []

    def run(argv, **kwargs):
        assert argv[0] == str(expected), argv
        verbs.append(argv[2])
        rows = [{"pluginId": "conexus@nexus-plugins", "version": next(versions)}] if argv[2] == "list" else []
        return subprocess.CompletedProcess(argv, 0, json.dumps({"installed": rows}))

    return run, verbs


def test_the_desktop_bundle_runs_the_update_when_no_codex_is_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_skills(tmp_path)
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    bundle = tmp_path / "codex"
    bundle.touch(mode=0o755)
    monkeypatch.setattr(codex_doctor, "MAC_APP_CODEX", (bundle,))
    monkeypatch.setattr(plugins, "which_off_cwd", lambda name, *, allow_batch=False: None)
    run, verbs = _bundle_runner(bundle)
    notice = plugins.converge_codex(home=tmp_path, dry_run=False, run=run)
    assert notice and notice.startswith("Codex plugin files updated.")
    assert verbs == ["list", "marketplace", "list"]


def test_the_desktop_bundle_wins_over_a_codex_on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_skills(tmp_path)
    """Desktop reads the plugin cache the bundled CLI maintains, so the update runs with that binary even when `codex` is on PATH."""
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    bundle = tmp_path / "codex"
    bundle.touch(mode=0o755)
    monkeypatch.setattr(codex_doctor, "MAC_APP_CODEX", (bundle,))
    monkeypatch.setattr(plugins, "which_off_cwd", lambda name, *, allow_batch=False: "/usr/local/bin/codex")
    run, verbs = _bundle_runner(bundle)
    notice = plugins.converge_codex(home=tmp_path, dry_run=False, run=run)
    assert notice and notice.startswith("Codex plugin files updated.")
    assert verbs == ["list", "marketplace", "list"]


def test_a_wheel_version_that_does_not_parse_leaves_the_marketplace_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _install_skills(tmp_path)
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    monkeypatch.setattr(plugins, "wheel_version", lambda: "unknown")
    assert converge(tmp_path, pytest.fail) is None


@pytest.mark.parametrize("failure", [
    pytest.param(dict(fail_on=("marketplace",), error=subprocess.CalledProcessError(1, "codex"), versions=["0.1.0"]), id="upgrade-exits-nonzero"),
    pytest.param(dict(fail_on=("list",), error=subprocess.TimeoutExpired("codex", 45), versions=["0.1.0"]), id="list-times-out"),
    pytest.param(dict(fail_on=("list",), error=FileNotFoundError("codex"), versions=["0.1.0"]), id="codex-vanished"),
    pytest.param(dict(garbage=True), id="list-is-not-json"),
])
def test_a_runner_failure_is_reported_as_unverified(tmp_path: Path, failure: dict) -> None:
    _install_skills(tmp_path)
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    run = FakeCodex(tmp_path, **failure)
    assert converge(tmp_path, run) == "Codex plugin update could not be verified. Check with codex plugin marketplace upgrade nexus-plugins"
    assert run.calls  # the runner was reached; the failure came from it


def test_a_plugin_still_behind_after_the_refresh_is_named(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    notice = converge(tmp_path, FakeCodex(tmp_path, versions=["0.1.0", "0.1.0"]))
    assert notice and notice.startswith("Codex plugins still behind or missing after refresh: conexus@nexus-plugins.")


def test_an_isolated_registry_never_reaches_the_operators_codex_profile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With NX_PLUGIN_REGISTRY set and no home given, converge looks at nothing: not the plugins, not the server block."""
    codex_home = tmp_path / "operator"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(GIT_MARKET + f"{servers.BEGIN}\n[mcp_servers.nexus]\ncommand = \"/stale\"\nargs = []\n{servers.END}\n")
    before = (codex_home / "config.toml").read_bytes()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv(plugins.REGISTRY_ENV, str(tmp_path / "registry.json"))
    assert plugins.converge_codex(dry_run=False, run=pytest.fail, codex_path=CODEX, which=lambda name: pytest.fail(name)) is None
    assert (codex_home / "config.toml").read_bytes() == before and not list(codex_home.glob("config.toml.*"))


# --- the user-level server block ------------------------------------------------------------------------------------

BIN = {name: str(Path(Path.cwd().anchor) / "Nexus Tools" / "bin" / (name + (".exe" if sys.platform == "win32" else "")))
       for name in ("nx-mcp-codex", "nx-mcp-catalog", "uv")}


def _stale_server(home: Path) -> str:
    """Change the actual TOML command, including its drive and escaped backslashes on Windows."""
    path = home / "config.toml"
    text = path.read_text(encoding="utf-8")
    current = BIN["nx-mcp-codex"]
    old = str(Path(current).with_name("old") / Path(current).name)
    assert tomllib.loads(text)["mcp_servers"]["nexus"]["command"] == current
    stale = text.replace(json.dumps(current), json.dumps(old))
    assert tomllib.loads(stale)["mcp_servers"]["nexus"]["command"] == old
    path.write_text(stale, encoding="utf-8")
    return stale


def with_block(tmp_path: Path, config: str = GIT_MARKET) -> Path:
    home = tmp_path / "home"
    tmp_path.mkdir(exist_ok=True)
    mcp = _install_skills(home) / "mcp"
    mcp.mkdir()
    (mcp / "sequential_thinking.py").write_text("# stub\n")
    (home / "config.toml").write_text(config)
    servers.sync_servers(home, which=BIN.get)
    return home


def test_upgrade_refreshes_the_server_block_after_the_plugins(tmp_path: Path) -> None:
    home = with_block(tmp_path)
    _stale_server(home)
    run = FakeCodex(home, versions=["0.1.0", plugins.wheel_version()])
    notice = converge(home, run, which=BIN.get)
    assert notice and notice.splitlines()[0].startswith("Codex plugin files updated. Review the hooks and restart Codex Desktop")
    assert notice.splitlines()[1].startswith(f"Codex servers in {home / 'config.toml'} refreshed")
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["nexus"]["command"] == BIN["nx-mcp-codex"]


def test_upgrade_refreshes_the_block_even_when_the_marketplace_is_a_local_snapshot(tmp_path: Path) -> None:
    home = with_block(tmp_path, GIT_MARKET.replace("https://github.com/Hellblazer/nexus.git", "./snapshot"))
    _stale_server(home)
    notice = converge(home, pytest.fail, which=BIN.get)
    assert notice and "refreshed" in notice and "plugins" not in notice.lower().replace("codex servers", "")
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["nexus"]["command"] == BIN["nx-mcp-codex"]


def test_upgrade_never_creates_the_block_and_stays_quiet_when_it_is_current(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _install_skills(home)
    (home / "config.toml").write_text(GIT_MARKET.replace("https://github.com/Hellblazer/nexus.git", "./snapshot"))
    before = (home / "config.toml").read_bytes()
    assert converge(home, pytest.fail, which=BIN.get) is None and (home / "config.toml").read_bytes() == before
    block_home = with_block(tmp_path / "current")
    assert converge(block_home, FakeCodex(block_home, versions=[plugins.wheel_version()]), which=BIN.get) is None


def test_dry_run_says_the_block_would_be_refreshed_and_writes_nothing(tmp_path: Path) -> None:
    home = with_block(tmp_path)
    text = _stale_server(home)
    notice = converge(home, pytest.fail, dry_run=True, which=BIN.get)
    assert notice and "would be refreshed" in notice
    assert (home / "config.toml").read_text(encoding="utf-8") == text


def test_a_block_that_cannot_be_refreshed_is_reported_and_the_file_is_left_alone(tmp_path: Path) -> None:
    home = with_block(tmp_path, GIT_MARKET.replace("https://github.com/Hellblazer/nexus.git", "./snapshot"))
    broken = (home / "config.toml").read_text(encoding="utf-8").replace(servers.END, "# end removed")
    (home / "config.toml").write_text(broken, encoding="utf-8")
    notice = converge(home, pytest.fail, which=BIN.get)
    assert notice and "were not refreshed" in notice and "marker" in notice
    assert (home / "config.toml").read_text(encoding="utf-8") == broken


@pytest.mark.parametrize("before", [[], ["0.1.0"]], ids=["already-ahead", "overshoot"])
def test_newer_plugin_warns_without_a_downgrade(tmp_path: Path, before: list[str]) -> None:
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    run = FakeCodex(tmp_path, versions=[*before, "999.0.1"])
    notice = converge(tmp_path, run)
    assert notice and all(s in notice for s in ("conexus@nexus-plugins", "999.0.1", plugins.wheel_version(), "nx self install"))
    assert [c[2] for c in run.calls] == (["list", "marketplace", "list"] if before else ["list"])
    assert "Review the hooks" not in notice


def _cached(home: Path, name: str, version: str) -> Path:
    target = home / "plugins/cache/nexus-plugins" / name / version
    shutil.copytree(Path(__file__).parents[1] / "codex" / name, target)
    (home / "config.toml").write_text(GIT_MARKET.replace("conexus@", f"{name}@"))
    return target


def test_doctor_warns_when_a_hookless_plugin_is_ahead(tmp_path: Path) -> None:
    _cached(tmp_path, "sn", "999.0.1")
    notice = codex_doctor.review_notice(tmp_path)
    assert notice and all(s in notice for s in ("sn@nexus-plugins", "999.0.1", plugins.wheel_version(), "nx self install"))


@pytest.mark.parametrize(("name", "skill"), [("conexus", "peer-messaging"), ("conexus-prose-edit", "prose-edit")])
@pytest.mark.parametrize("defect", ["missing", "corrupt", "no-op", "pinned", "wrong-ref", "linked", "lost-index", "pruned-index", "changed-digest"])
def test_check_and_repair_only_the_damaged_package(tmp_path: Path, name: str, skill: str, defect: str) -> None:
    version = plugins.wheel_version()
    key = name + "@nexus-plugins"
    root = _cached(tmp_path, name, version)
    part = root / "skills" / skill / "full-skill-1.md"
    good = part.read_bytes()
    config = tmp_path / "config.toml"
    if defect == "pinned":
        config.write_text(config.read_text().replace("source_type", 'ref="keep"\nsource_type'))
    if defect == "corrupt":
        part.write_bytes(good.replace(b"Codex", b"C0dex"))
    else:
        part.unlink()
    if defect == "linked":
        other = tmp_path / "unrelated.md"
        other.write_bytes(good)
        part.symlink_to(other)
    before = config.read_bytes()
    notice = codex_doctor.review_notice(tmp_path)
    assert notice and key in notice and part.name in notice and "Review hooks" not in notice
    converge(tmp_path, pytest.fail, dry_run=True)
    assert not part.is_file() or defect in ("corrupt", "linked")
    verbs = []

    def run(argv, **kwargs):
        verbs.append(argv[2])
        if argv[2] == "list":
            source = dict(source="git-subdir", url="https://github.com/Hellblazer/nexus.git",
                          path=f"codex/{name}", ref="main" if defect == "wrong-ref" else "v" + version)
            row = dict(pluginId=key, version=version, source=source, enabled=True)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"installed": [row]}))
        assert argv[2:] == ["add", key]
        assert defect in ("missing", "no-op", "corrupt", "lost-index", "pruned-index", "changed-digest")
        if defect == "lost-index":
            (root / "skill-files.json").unlink()
        elif defect == "changed-digest":
            # All expected files still exist and match the replacement index, but the original bytes were lost.
            part.write_bytes(good + b"changed")
            index = root / "skill-files.json"
            rows = json.loads(index.read_text())
            rows[part.relative_to(root).as_posix()] = hashlib.sha256(part.read_bytes()).hexdigest()
            index.write_text(json.dumps(rows))
        elif defect == "pruned-index":
            index = root / "skill-files.json"
            keep = {k: v for k, v in json.loads(index.read_text()).items() if not k.startswith(f"skills/{skill}/")}
            assert keep
            index.write_text(json.dumps(keep))
        elif defect != "no-op":
            part.write_bytes(good)
        return subprocess.CompletedProcess(argv, 0, "")

    result = converge(tmp_path, run)
    assert config.read_bytes() == before
    if defect in ("missing", "corrupt"):
        assert result and "repaired" in result and key in result and part.read_bytes() == good
        assert verbs == ["list", "add", "list"]
        assert part.name not in (codex_doctor.review_notice(tmp_path) or "")
    elif defect == "changed-digest":
        assert result and "skill-files.json" in result and "repaired" not in result and "Review hooks" not in result
    elif defect in ("lost-index", "pruned-index"):
        assert result and "skill-files.json" in result and "repaired" not in result
        assert "Review hooks" not in result and "Review the hooks" not in result
        assert "skill-files.json" in (codex_doctor.review_notice(tmp_path) or "")
    else:
        assert result and part.name in result and "repaired" not in result and "Review hooks" not in result
        assert verbs.count("add") == int(defect == "no-op")


@pytest.mark.parametrize("market", ["nexus-local", "nexus-plugins"])
def test_local_damage_and_implicit_enablement_precede_trust(tmp_path: Path, market: str) -> None:
    root = _cached(tmp_path, "conexus", "8.10.7")
    if market != "nexus-plugins":
        base = root.parents[1]
        base.rename(base.with_name(market))
        root = base.with_name(market) / "conexus" / "8.10.7"
    (tmp_path / "config.toml").write_text(f'[plugins."conexus@{market}"]\n')
    (root / "skills/mailbox/full-skill-1.md").unlink()
    notice = codex_doctor.review_notice(tmp_path)
    assert notice and "full-skill-1.md" in notice and "Review hooks" not in notice


def test_unrecognized_version_never_prompts_for_trust(tmp_path: Path) -> None:
    _cached(tmp_path, "conexus", "unrecognized")
    notice = codex_doctor.review_notice(tmp_path)
    assert notice and "unrecognized" in notice and "Review hooks" not in notice


def test_an_index_cannot_omit_a_referenced_part(tmp_path: Path) -> None:
    root = _cached(tmp_path, "conexus-prose-edit", plugins.wheel_version())
    index = root / "skill-files.json"
    rows = json.loads(index.read_text())
    del rows["skills/prose-edit/full-skill-1.md"]
    index.write_text(json.dumps(rows))
    assert "skill-files.json" in (codex_doctor.review_notice(tmp_path) or "")


def test_a_missing_enabled_companion_blocks_approval(tmp_path: Path) -> None:
    _cached(tmp_path, "conexus", plugins.wheel_version())
    with (tmp_path / "config.toml").open("a") as f:
        f.write('[plugins."sn@nexus-plugins"]\nenabled=true\n')
    notice = codex_doctor.review_notice(tmp_path)
    assert notice and "sn@nexus-plugins" in notice and "no installed copy" in notice and "Review hooks" not in notice


def test_whole_legacy_skills_without_an_index_are_accepted(tmp_path: Path) -> None:
    root = _cached(tmp_path, "sn", "8.10.6")
    (root / "skill-files.json").unlink()
    assert codex_doctor.review_notice(tmp_path) is None
    root.rename(root.with_name("8.10.7"))
    assert "skill-files.json" in (codex_doctor.review_notice(tmp_path) or "")
