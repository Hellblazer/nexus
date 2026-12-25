# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v; scripts/codex/phase3_appserver.py
# class: U
"""The Codex harness never mints an install on the production install beacon (nexus-c6t9v).

The Phase 3 harness builds each child's environment from scratch with a fresh ``NEXUS_CONFIG_DIR``. To the install beacon a
fresh config dir is a new install, so every ``nx-mcp`` a harness run started pinged production: about 340 throwaway installs
between 2026-12-15 and 12-22 (T2 conexus/install-pings-harness-source-codex-phase3-2026-12-22). ``NX_NO_TELEMETRY=1`` is the
opt-out ``nexus.install_ping`` reads, and it has to reach the ``nx-mcp`` Codex starts, which only sees the keys the generated
``[mcp_servers.nexus]`` table lists.
"""
from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

import pytest

from nexus import install_ping

if os.name == "nt":  # the harness drives POSIX Codex homes
    pytest.skip("the Phase 3 harness is POSIX-only", allow_module_level=True)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "codex"))
import phase3_appserver as appserver  # noqa: E402
import phase3_ctx as ctxm  # noqa: E402
import phase3_mcp as mcp_mod  # noqa: E402


def _env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    return appserver.minimal_env(tmp_path / "home", tmp_path / "codex", "/usr/bin:/bin", extra)


def test_the_variable_name_is_the_one_the_install_beacon_reads() -> None:
    assert appserver.NO_TELEMETRY_ENV == install_ping.NO_TELEMETRY_ENV


def test_minimal_env_opts_out_of_the_install_beacon(tmp_path: Path) -> None:
    env = _env(tmp_path)
    assert env["NX_NO_TELEMETRY"] == "1"
    assert env["NEXUS_CONFIG_DIR"] == str(tmp_path / "home" / "nexus-config")  # the fresh dir that made it a new install


@pytest.mark.parametrize("override", ["0", "", "garbage"])
def test_extra_cannot_override_the_opt_out(tmp_path: Path, override: str) -> None:
    assert _env(tmp_path, {"NX_NO_TELEMETRY": override, "OTHER": "kept"})["NX_NO_TELEMETRY"] == "1"
    assert _env(tmp_path, {"OTHER": "kept"})["OTHER"] == "kept"


def test_the_opt_out_the_env_carries_disables_the_beacon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_NO_TELEMETRY", _env(tmp_path)["NX_NO_TELEMETRY"])
    status = install_ping.telemetry_status()
    assert status["enabled"] is False and status["source"].startswith("env NX_NO_TELEMETRY=")


def test_the_generated_server_table_forwards_the_opt_out(tmp_path: Path) -> None:
    """Codex starts nx-mcp with only the keys in ``[mcp_servers.nexus.env]``, so the opt-out has to be one of them."""
    cfg = ctxm.nexus_server_config(["/py", "/stub.py"], _env(tmp_path))
    assert tomllib.loads(cfg)["mcp_servers"]["nexus"]["env"]["NX_NO_TELEMETRY"] == "1"


@pytest.mark.parametrize("given", [None, "0", ""])
def test_a_stdio_child_gets_the_opt_out_whatever_its_env_said(tmp_path: Path, given: str | None) -> None:
    out = tmp_path / "env.txt"
    script = f"import os, pathlib; pathlib.Path({str(out)!r}).write_text(os.environ['NX_NO_TELEMETRY'])"
    env = {"PATH": os.environ.get("PATH", "")} | ({} if given is None else {"NX_NO_TELEMETRY": given})
    server = mcp_mod.McpStdio([sys.executable, "-c", script], env, tmp_path)
    assert server.proc.wait(timeout=30) == 0
    assert out.read_text() == "1"


# -- the opt-out Codex cannot filter: config.yml under the throwaway HOME ---------------------------------------------------------


def _config_says_off(directory: Path) -> bool:
    import yaml  # noqa: PLC0415

    return yaml.safe_load((directory / "config.yml").read_text(encoding="utf-8"))["telemetry"]["enabled"] is False


def test_the_helper_writes_config_yml_under_the_home_and_each_config_dir(tmp_path: Path) -> None:
    home, cfg = tmp_path / "home", tmp_path / "cfg"
    assert appserver.opt_out_of_telemetry(cfg, home=home) == {"NX_NO_TELEMETRY": "1"}
    assert _config_says_off(home / ".config" / "nexus") and _config_says_off(cfg)


def test_the_helper_keeps_what_the_config_already_holds(tmp_path: Path) -> None:
    import yaml  # noqa: PLC0415

    (tmp_path / "config.yml").write_text("telemetry:\n  enabled: true\n  other: 1\nllm:\n  backend: x\n", encoding="utf-8")
    appserver.opt_out_of_telemetry(tmp_path)
    assert yaml.safe_load((tmp_path / "config.yml").read_text(encoding="utf-8")) == {
        "telemetry": {"enabled": False, "other": 1}, "llm": {"backend": "x"}}


def test_the_config_the_helper_writes_is_what_the_beacon_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    appserver.opt_out_of_telemetry(tmp_path / "cfg")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path / "cfg"))
    assert install_ping._config_enabled() is False  # noqa: SLF001 -- the one reader of the key the harness depends on


@pytest.fixture
def real_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for the user's real home: ``Path.home()`` answers with a tmp dir, so no test here touches the real one."""
    fake = tmp_path / "the-users-real-home"
    (fake / ".config" / "nexus").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake))
    monkeypatch.setattr(appserver, "_IMPORT_TIME_NEXUS_CONFIG_DIR", "")
    return fake


def test_the_helper_refuses_the_real_home_and_writes_nothing(tmp_path: Path, real_home: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    with pytest.raises(appserver.RealConfigError):
        appserver.opt_out_of_telemetry(elsewhere, home=real_home)
    assert not (real_home / ".config" / "nexus" / "config.yml").exists()
    assert not elsewhere.exists()  # every directory is checked before any is written


@pytest.mark.parametrize("where", ["", "sub/dir"])
def test_the_helper_refuses_the_real_config_dir_and_anything_under_it(tmp_path: Path, real_home: Path, where: str) -> None:
    with pytest.raises(appserver.RealConfigError):
        appserver.opt_out_of_telemetry(real_home / ".config" / "nexus" / where)
    assert not list((real_home / ".config" / "nexus").rglob("*"))


def test_the_helper_refuses_a_symlink_to_the_real_config_dir(tmp_path: Path, real_home: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(real_home / ".config" / "nexus")
    with pytest.raises(appserver.RealConfigError):
        appserver.opt_out_of_telemetry(link)
    assert not (real_home / ".config" / "nexus" / "config.yml").exists()


def test_the_helper_refuses_the_nexus_config_dir_the_process_started_with(tmp_path: Path, real_home: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    started_with = tmp_path / "started-with"
    started_with.mkdir()
    monkeypatch.setattr(appserver, "_IMPORT_TIME_NEXUS_CONFIG_DIR", str(started_with))
    with pytest.raises(appserver.RealConfigError):
        appserver.opt_out_of_telemetry(started_with / "nested")
    assert not list(started_with.rglob("*"))


def test_the_loopback_app_server_refuses_the_real_home(tmp_path: Path, real_home: Path) -> None:
    import tests._codex_loopback as lb  # noqa: PLC0415

    with pytest.raises(appserver.RealConfigError):
        lb.AppServer(real_home / ".codex", tmp_path)  # HOME is home.parent: the real home
    assert not (real_home / ".config" / "nexus" / "config.yml").exists()


def test_the_helper_accepts_a_throwaway_home(tmp_path: Path, real_home: Path) -> None:
    appserver.opt_out_of_telemetry(tmp_path / "cfg", home=tmp_path / "home")
    assert _config_says_off(tmp_path / "cfg") and _config_says_off(tmp_path / "home" / ".config" / "nexus")


def test_a_sandbox_opts_out_in_both_of_its_config_dirs(tmp_path: Path) -> None:
    import phase3_home as home  # noqa: PLC0415

    sb = home.Sandbox(work=tmp_path / "work", codex=None)
    assert _config_says_off(sb.home / ".config" / "nexus") and _config_says_off(sb.home / "nexus-config")
    assert sb.env({"NX_NO_TELEMETRY": "0"})["NX_NO_TELEMETRY"] == "1"


def test_the_install_gate_opts_out_in_its_env_its_server_table_and_both_config_dirs(tmp_path: Path) -> None:
    import install_gate as gate  # noqa: PLC0415

    box = gate.Gate(tmp_path / "work", Path("codex"), gate.Report())
    assert box.env()["NX_NO_TELEMETRY"] == "1"
    assert box.mail_server_env(tmp_path / "refs", tmp_path / "calls")["NX_NO_TELEMETRY"] == "1"
    assert _config_says_off(box.fake_home / ".config" / "nexus") and _config_says_off(box.config_dir)


def test_the_loopback_app_server_cannot_have_its_opt_out_overridden(tmp_path: Path) -> None:
    import tests._codex_loopback as lb  # noqa: PLC0415

    home = tmp_path / "hm" / ".codex"
    home.mkdir(parents=True)
    server = lb.AppServer(home, tmp_path, extra_env={"NX_NO_TELEMETRY": "0", "KEPT": "1"})
    assert server.env["NX_NO_TELEMETRY"] == "1" and server.env["KEPT"] == "1"
    assert _config_says_off(tmp_path / "hm" / ".config" / "nexus")


def test_the_push_claim_kit_and_profile_opt_out(tmp_path: Path) -> None:
    import tests._codex_push_claim_lab as pc  # noqa: PLC0415

    root, cfg, home = tmp_path / "root", tmp_path / "cfg", tmp_path / "home"
    root.mkdir()
    kit = pc.make_kit(root, base_url="http://127.0.0.1:1", token="t", config_dir=cfg, path_tail="/usr/bin")
    assert kit.env["NX_NO_TELEMETRY"] == "1" and _config_says_off(cfg)
    text = tomllib.loads(pc.profile_text(kit, home))
    assert text["mcp_servers"]["nexus"]["env"]["NX_NO_TELEMETRY"] == "1" and text["shell_environment_policy"]["set"]["NX_NO_TELEMETRY"] == "1"
    assert _config_says_off(home / ".config" / "nexus")


def test_the_guard_lab_opts_out_in_its_env_and_both_config_dirs(tmp_path: Path) -> None:
    import tests._codex_guard_lab as gl  # noqa: PLC0415
    import tests._codex_loopback as lb  # noqa: PLC0415

    lb.require_binary(lb.BINARY, "no Codex CLI for the guard lab")
    lab = gl.GuardLab(Path(lb.BINARY), tmp_path / "lab")
    try:
        assert lab.env["NX_NO_TELEMETRY"] == "1"
        assert _config_says_off(lab.home / ".config" / "nexus") and _config_says_off(tmp_path / "lab" / "nx")
    finally:
        lab.close()


# -- a real Codex: the MCP children it starts itself ------------------------------------------------------------------------------

#: What the plugin's ``mcp.json`` servers are to Codex: a stdio child it starts. It runs under whatever environment Codex gives it, drops the
#: opt-out variable (so only config.yml can answer), and puts the child where a wheel install is (not a checkout, not a CI box), then asks.
PROBE = """
import json, os, sys
os.environ.pop("NX_NO_TELEMETRY", None)
seen = sorted(os.environ)
from nexus import install_ping
install_ping.running_from_dev_checkout = lambda: False
install_ping.automation_reason = lambda: None
open(sys.argv[1], "w").write(json.dumps({"status": install_ping.telemetry_status(), "env": seen, "home": os.environ.get("HOME")}))
"""


def _probe_table(out: Path) -> str:
    return (f'\n[mcp_servers.probe]\ncommand = {json.dumps(sys.executable)}\nargs = {json.dumps(["-c", PROBE, str(out)])}\n'
            "startup_timeout_sec = 20\n")


def _wait_for_probe(app: object, out: Path) -> dict:
    from tests._settle import settle  # noqa: PLC0415

    app.rpc("mcpServerStatus/list", {})  # starts the configured servers
    settle(lambda: not out.exists(), deadline=60, what="the probe MCP child to report")
    return json.loads(out.read_text(encoding="utf-8"))


def _assert_beacon_off(report: dict, home: Path) -> None:
    assert report["home"] == str(home), report
    assert report["status"] == {"enabled": False, "source": "config telemetry.enabled"}, report


def test_an_mcp_child_codex_starts_in_a_sandbox_reports_telemetry_off(tmp_path: Path) -> None:
    import phase3_home as home  # noqa: PLC0415
    import tests._codex_loopback as lb  # noqa: PLC0415

    lb.require_binary(lb.BINARY, "no Codex CLI for the MCP child probe")
    sb = home.Sandbox(work=tmp_path / "work", codex=Path(lb.BINARY))
    out = tmp_path / "probe.json"
    config = sb.codex_home / "config.toml"
    config.write_text(config.read_text(encoding="utf-8") + _probe_table(out), encoding="utf-8")
    with appserver.AppServer(sb.codex, sb.env(), sb.project, sb.logs / "app-server.log") as app:
        report = _wait_for_probe(app, out)
    _assert_beacon_off(report, sb.home)


def test_an_mcp_child_the_loopback_app_server_starts_reports_telemetry_off(tmp_path: Path) -> None:
    import tests._codex_loopback as lb  # noqa: PLC0415

    lb.require_binary(lb.BINARY, "no Codex CLI for the MCP child probe")
    home = tmp_path / "hm" / ".codex"
    home.mkdir(parents=True)
    out = tmp_path / "probe.json"
    (home / "config.toml").write_text(_probe_table(out), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    with lb.AppServer(home, work, path=f"{Path(sys.executable).parent}:/usr/bin:/bin") as app:
        report = _wait_for_probe(app, out)
    _assert_beacon_off(report, home.parent)
