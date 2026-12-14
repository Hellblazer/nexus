# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where ``nx upgrade`` waits for the engine's data moves (nexus-880-upgrade-floor-wait).

The wait sits inside the ladder step, before the walk, so the rungs run with the boot floor open and nothing is deferred. It is not
run on ``--dry-run`` (read-only), on ``--auto`` (the SessionStart hook is budgeted and quiet) or against a managed engine, and a
failed wait stops the upgrade non-zero before any rung runs. It does run in the lockstep hook's detached child
(``NX_UPGRADE_UNATTENDED``): skipping it there would bring back the broken ``nx search`` for those users, and the stall rule bounds it.
The wait itself is tested in ``tests/test_upgrade_data_move_wait.py``; the 8.7.1 fail-fast behaviour of every other command is pinned
by ``tests/test_boot_floor_fail_fast.py`` and is untouched here.
"""
from __future__ import annotations

import pytest
from click.testing import CliRunner

import nexus.commands.upgrade as up
from nexus.upgrade_data_move_wait import DataMoveWaitError, fetch_status_bounded


@pytest.fixture()
def order(monkeypatch) -> list[str]:
    calls: list[str] = []
    for name in (
        "_run_upgrade", "_converge_preconditions", "_emit_name_vs_embed_dim_advisory", "_migrate_repos_json_to_catalog",
        "_refresh_all_git_hooks", "_converge_plugins", "_refresh_generated_agents", "_install_beads_prime_best_effort",
        "_cycle_supervised_daemons_to_current",
    ):
        monkeypatch.setattr(up, name, lambda *a, **k: None)
    monkeypatch.setattr(up, "_run_ladder", lambda *a, **k: calls.append("ladder"))
    monkeypatch.setattr(up, "_wait_for_engine_data_moves", lambda: calls.append("wait"))
    monkeypatch.setattr("nexus.config.backfill_install_mode_record", lambda: None)
    monkeypatch.setattr("nexus.lockstep_marker.settle_upgrade_retry", lambda *_a: None)
    return calls


def test_an_interactive_upgrade_waits_for_the_moves_and_then_walks_the_ladder(order) -> None:
    result = CliRunner().invoke(up.upgrade, [])
    assert result.exit_code == 0, result.output
    assert order == ["wait", "ladder"]


def test_the_lockstep_hooks_unattended_child_waits_too(order, monkeypatch) -> None:
    """The detached plain `nx upgrade` the lockstep hook starts on a version drift (NX_UPGRADE_UNATTENDED) is the run that
    meets the stamp moves for a user who never types `nx upgrade`; without the wait its rungs defer and `nx search` fails."""
    monkeypatch.setenv("NX_UPGRADE_UNATTENDED", "1")
    result = CliRunner().invoke(up.upgrade, [])
    assert result.exit_code == 0, result.output
    assert order == ["wait", "ladder"]


@pytest.mark.parametrize("flags", [["--dry-run"], ["--auto"]])
def test_dry_run_and_auto_do_not_wait(order, flags: list[str]) -> None:
    result = CliRunner().invoke(up.upgrade, flags)
    assert result.exit_code == 0, result.output
    assert order == ["ladder"]


def test_a_failed_wait_fails_the_upgrade_before_any_rung_runs(monkeypatch, order) -> None:
    def failed() -> None:
        raise up.click.ClickException("data move rdr229-stamp-chunks failed; `nx doctor` shows the detail.")

    monkeypatch.setattr(up, "_wait_for_engine_data_moves", failed)
    result = CliRunner().invoke(up.upgrade, [])
    assert result.exit_code != 0
    assert "rdr229-stamp-chunks" in result.output and "nx doctor" in result.output
    assert order == []


def test_the_wrapper_turns_the_waits_error_into_a_click_exception(monkeypatch) -> None:
    def boom(**_k) -> None:
        raise DataMoveWaitError("data move m failed; `nx doctor` shows the detail.")

    monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
    monkeypatch.setattr("nexus.upgrade_data_move_wait.wait_for_engine_data_moves", boom)
    with pytest.raises(up.click.ClickException, match="data move m failed"):
        up._wait_for_engine_data_moves()


def test_the_wrapper_hands_the_wait_a_bounded_read_the_restart_and_click_echo(monkeypatch) -> None:
    seen: dict = {}
    monkeypatch.setattr("nexus.config.is_local_mode", lambda: True)
    monkeypatch.setattr("nexus.upgrade_data_move_wait.wait_for_engine_data_moves", lambda **kw: seen.update(kw))
    up._wait_for_engine_data_moves()
    assert seen["fetch_status"] is fetch_status_bounded
    assert seen["restart"] is up._restart_engine_for_moves
    assert seen["echo"] is up.click.echo


def test_a_managed_engine_is_not_waited_for_or_restarted(monkeypatch) -> None:
    monkeypatch.setattr("nexus.config.is_local_mode", lambda: False)

    def must_not_run(**_k) -> None:
        raise AssertionError("the wait ran against a managed engine")

    monkeypatch.setattr("nexus.upgrade_data_move_wait.wait_for_engine_data_moves", must_not_run)
    up._wait_for_engine_data_moves()


def test_the_restart_goes_through_the_version_skew_cycles_stop_and_start(monkeypatch, tmp_path) -> None:
    """One restart primitive: `_restart` (nx daemon service stop, then start), quiet, with the registry's discover as its lease check."""
    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
    seen: dict = {}

    def fake_restart(nx, run, discover, installed, *, auto_mode):
        seen.update(nx=nx, run=run, installed=installed, auto_mode=auto_mode)
        return "failed: X"

    monkeypatch.setattr(up, "_restart", fake_restart)
    monkeypatch.setattr("nexus.commands.daemon._resolve_nx_bin", lambda: ["nx"])
    assert up._restart_engine_for_moves() == "failed: X"
    assert seen["nx"] == ["nx"] and seen["run"] is up.run_bounded and seen["auto_mode"] is True


def test_a_config_the_client_cannot_read_skips_the_wait_and_does_not_fail_the_upgrade(monkeypatch) -> None:
    """tests/test_upgrade_cmd.py pins that a malformed config.yml leaves a successful upgrade successful."""
    def unreadable() -> bool:
        raise ValueError("while parsing a flow sequence")

    monkeypatch.setattr("nexus.config.is_local_mode", unreadable)

    def must_not_run(**_k) -> None:
        raise AssertionError("the wait ran without knowing the install's mode")

    monkeypatch.setattr("nexus.upgrade_data_move_wait.wait_for_engine_data_moves", must_not_run)
    up._wait_for_engine_data_moves()
