# SPDX-License-Identifier: AGPL-3.0-or-later
"""Consent for the local PG17 upgrade is separate from ladder consent."""
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nexus.commands import service_pg_upgrade as pg
from nexus.commands import upgrade as up
from nexus.daemon import pg_bundle_refresh
from nexus.db.pg_upgrade.state import state_path
from nexus.upgrade_ladder import preconditions


@pytest.fixture
def install(tmp_path, monkeypatch):
    for name in ("NX_UPGRADE_UNATTENDED", "NX_ASSUME_YES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NX_LOCAL", "1")
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres/PG_VERSION").write_text("17")
    for name in (
        "_run_upgrade", "_converge_preconditions", "_emit_name_vs_embed_dim_advisory",
        "_migrate_repos_json_to_catalog", "_refresh_all_git_hooks", "_converge_plugins",
        "_refresh_generated_agents", "_install_beads_prime_best_effort", "_wait_for_engine_data_moves",
        "_cycle_supervised_daemons_to_current", "_say_if_the_engine_is_migrating", "_report_pending_pg_bundle",
    ):
        monkeypatch.setattr(up, name, lambda *a, **k: None)
    monkeypatch.setattr("nexus.config.backfill_install_mode_record", lambda: None)
    monkeypatch.setattr("nexus.lockstep_marker.settle_upgrade_retry", lambda *_: None)
    calls = []
    monkeypatch.setattr(up, "_run_ladder", lambda **kw: calls.append("ladder"))
    monkeypatch.setattr(pg_bundle_refresh, "engine_busy_reason", lambda root: None)
    attended = pg._attended
    monkeypatch.setattr(pg, "_attended", lambda: True)
    monkeypatch.setattr(preconditions, "sys", SimpleNamespace(platform="linux"))
    plan = SimpleNamespace(current_major=17, target_major=19, state=None, next_action="start",
                           prechecks=[("disk", True, "ready")],
                           sizes=SimpleNamespace(data_bytes=918000000, free_bytes=9000000000, copy_peak_bytes=1500000000,
                                                 reclaimable_bytes=0))
    result = SimpleNamespace(ok=True, message="finished", phase="retained", smoke_omitted_groups=())

    def read(root):
        assert root == tmp_path
        calls.append("plan")
        return plan

    def run(root, *, check_only=False, progress=None):
        assert root == tmp_path
        calls.append("run")
        progress("validating")
        return result

    def status(root):
        return SimpleNamespace(reclaimable_bytes=0)

    api = SimpleNamespace(plan=read, run=run, status=status, PgUpgradeRefused=RuntimeError)
    monkeypatch.setattr(pg, "_job", lambda: api)
    return SimpleNamespace(calls=calls, plan=plan, result=result, api=api, root=tmp_path, attended=attended)


def invoke(*args, answer="y\n"):
    return CliRunner().invoke(up.upgrade, list(args), input=answer)


@pytest.mark.parametrize("answer", ["n\n", "\n", "y\n"])
def test_only_explicit_yes_starts_job(install, answer):
    result = invoke(answer=answer)
    assert result.exit_code == 0, (result.output, result.exception)
    for word in ("918000000", "9000000000", "1500000000", "estimate", "Upgrade PostgreSQL 17 to 19? [y/N]"):
        assert word in result.output
    if answer == "y\n":
        assert install.calls == ["plan", "run", "ladder"]
        assert "validating" in result.output and "retained" in result.output
    else:
        assert install.calls == ["plan", "ladder"]
        assert "nx daemon service pg-upgrade" in result.output


@pytest.mark.parametrize("flag", ["--dry-run", "--skip-t3", "--yes", "--auto", "NX_UPGRADE_UNATTENDED", "NX_ASSUME_YES", "pipe"])
def test_no_prompt_or_job(install, monkeypatch, flag):
    if flag == "pipe":
        monkeypatch.setattr(pg, "_attended", install.attended)
    elif flag.startswith("NX_"):
        monkeypatch.setenv(flag, "1")
    result = invoke(*([flag] if flag.startswith("--") else []))
    assert result.exit_code == 0, result.exception
    assert install.calls == ["ladder"]
    assert "[y/N]" not in result.output
    command = "nx daemon service pg-upgrade"
    if flag in ("--auto", "NX_UPGRADE_UNATTENDED"):
        assert command in result.stderr and command not in result.stdout
    else:
        assert command in result.stdout


def test_the_prompt_says_what_an_earlier_copy_holds_and_when_it_goes(install):
    install.plan.state = "rolled_back"
    install.plan.sizes.reclaimable_bytes = 2 * 1024**3
    install.plan.next_action = "upgrade (--apply). A copy is kept; the next --apply removes it just before it copies"
    result = invoke(answer="n\n")
    assert result.exit_code == 0, result.exception
    assert f"reclaimable {2 * 1024**3}" in result.output and "removes it just before it copies" in result.output


def test_a_run_that_rolled_back_says_what_the_copy_holds(install):
    install.result.ok, install.result.phase, install.result.message = False, "rolled_back", "validation failed"
    install.api.status = lambda root: SimpleNamespace(reclaimable_bytes=1024**3)
    result = invoke()
    assert result.exit_code == 1 and "1.0 GiB" in result.output and "next --apply removes it" in result.output


def test_busy_defers(install, monkeypatch):
    monkeypatch.setattr(pg_bundle_refresh, "engine_busy_reason", lambda root: "vacuum running")
    result = invoke()
    assert result.exit_code == 0 and "vacuum running" in result.output
    assert install.calls == ["ladder"] and "[y/N]" not in result.output


@pytest.mark.parametrize("case", ["cloud", "19", "windows", "corrupt", "failed-check", "changed"])
def test_no_unsafe_offer(install, monkeypatch, case):
    if case == "cloud":
        monkeypatch.setenv("NX_LOCAL", "0")
    elif case == "19":
        (install.root / "postgres/PG_VERSION").write_text("19")
    elif case == "windows":
        monkeypatch.setattr(preconditions, "sys", SimpleNamespace(platform="win32"))
    elif case == "corrupt":
        path = state_path(install.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{")
    elif case == "changed":
        install.plan.state = "swapping"
    else:
        install.plan.prechecks = [("disk", False, "no space")]
    result = invoke()
    assert result.exit_code == 0 and "[y/N]" not in result.output and "run" not in install.calls
    if case in ("corrupt", "changed"):
        assert "--status" in result.output
    if case == "failed-check":
        assert "no space" in result.output


def test_failed_migration_is_not_swallowed(install):
    install.result.ok = False
    install.result.message = "NX_TEST_PG_MAJOR_VALIDATION_FAILED"
    result = invoke()
    assert result.exit_code == 1 and "NX_TEST_PG_MAJOR_VALIDATION_FAILED" in result.output
    assert install.calls == ["plan", "run"]


def test_unreadable_mode_does_not_prompt_or_break_other_steps(install, monkeypatch):
    monkeypatch.delenv("NX_LOCAL")
    (install.root / "config.yml").write_text("bad: [")
    result = invoke()
    assert result.exit_code == 0, result.exception
    assert install.calls == ["ladder"] and "[y/N]" not in result.output


@pytest.mark.parametrize("step", ["plan", "run"])
def test_refusal_message_survives_the_job_boundary(install, step):
    class Refused(Exception):
        code = "busy"
        message = "index build in progress"

    def refuse(*args, **kwargs):
        raise Refused()

    install.api.PgUpgradeRefused = Refused
    setattr(install.api, step, refuse)
    result = invoke()
    assert "busy: index build in progress" in result.output
    if step == "run":
        assert result.exit_code == 1 and "ladder" not in install.calls
    else:
        assert result.exit_code == 0 and "[y/N]" not in result.output
