# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade step only touches an installed, upstream Git marketplace."""
import json
from pathlib import Path
import subprocess
import tomllib

import pytest

from nexus import codex_doctor
from nexus import codex_servers as servers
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


def test_a_current_plugin_is_not_refreshed(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(GIT_MARKET)
    run = FakeCodex(tmp_path, versions=[plugins.wheel_version()])
    assert converge(tmp_path, run) is None
    assert [c[2] for c in run.calls] == ["list"]


def test_a_missing_codex_cli_names_the_command_to_run_by_hand(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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

BIN = {"nx-mcp-codex": "/opt/nx/bin/nx-mcp-codex", "nx-mcp-catalog": "/opt/nx/bin/nx-mcp-catalog", "uv": "/opt/uv/bin/uv"}


def with_block(tmp_path: Path, config: str = GIT_MARKET) -> Path:
    home = tmp_path / "home"
    tmp_path.mkdir(exist_ok=True)
    (home / "plugins/cache/nexus-plugins/conexus/8.8.0/mcp").mkdir(parents=True)
    (home / "plugins/cache/nexus-plugins/conexus/8.8.0/mcp/sequential_thinking.py").write_text("# stub\n")
    (home / "config.toml").write_text(config)
    servers.sync_servers(home, which=BIN.get)
    return home


def test_upgrade_refreshes_the_server_block_after_the_plugins(tmp_path: Path) -> None:
    home = with_block(tmp_path)
    config = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text(config.replace("/opt/nx/bin/nx-mcp-codex", "/old/tool/bin/nx-mcp-codex"), encoding="utf-8")
    run = FakeCodex(home, versions=["0.1.0", plugins.wheel_version()])
    notice = converge(home, run, which=BIN.get)
    assert notice and notice.splitlines()[0].startswith("Codex plugin files updated. Review the hooks and restart Codex Desktop")
    assert notice.splitlines()[1].startswith(f"Codex servers in {home / 'config.toml'} refreshed")
    assert tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["nexus"]["command"] == "/opt/nx/bin/nx-mcp-codex"


def test_upgrade_refreshes_the_block_even_when_the_marketplace_is_a_local_snapshot(tmp_path: Path) -> None:
    home = with_block(tmp_path, GIT_MARKET.replace("https://github.com/Hellblazer/nexus.git", "./snapshot"))
    text = (home / "config.toml").read_text(encoding="utf-8")
    (home / "config.toml").write_text(text.replace("/opt/nx/bin/nx-mcp-codex", "/old/nx-mcp-codex"), encoding="utf-8")
    notice = converge(home, pytest.fail, which=BIN.get)
    assert notice and "refreshed" in notice and "plugins" not in notice.lower().replace("codex servers", "")


def test_upgrade_never_creates_the_block_and_stays_quiet_when_it_is_current(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(GIT_MARKET.replace("https://github.com/Hellblazer/nexus.git", "./snapshot"))
    before = (home / "config.toml").read_bytes()
    assert converge(home, pytest.fail, which=BIN.get) is None and (home / "config.toml").read_bytes() == before
    block_home = with_block(tmp_path / "current")
    assert converge(block_home, FakeCodex(block_home, versions=[plugins.wheel_version()]), which=BIN.get) is None


def test_dry_run_says_the_block_would_be_refreshed_and_writes_nothing(tmp_path: Path) -> None:
    home = with_block(tmp_path)
    text = (home / "config.toml").read_text(encoding="utf-8").replace("/opt/nx/bin/nx-mcp-codex", "/old/nx-mcp-codex")
    (home / "config.toml").write_text(text, encoding="utf-8")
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
