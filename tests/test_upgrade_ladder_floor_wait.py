# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where ``nx upgrade`` waits for the engine's data moves (nexus-880-upgrade-floor-wait).

The wait sits inside the ladder step, before the walk, so the rungs run with the boot floor open and nothing is deferred. It is not
run on ``--dry-run`` (read-only) or ``--auto`` (the SessionStart hook is budgeted and quiet), and a failed wait stops the upgrade
non-zero before any rung runs. The wait itself is tested in ``tests/test_upgrade_data_move_wait.py``; the 8.7.1 fail-fast behaviour
of every other command is pinned by ``tests/test_boot_floor_fail_fast.py`` and is untouched here.
"""
from __future__ import annotations

import pytest
from click.testing import CliRunner

import nexus.commands.upgrade as up
from nexus.upgrade_data_move_wait import DataMoveWaitError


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

    monkeypatch.setattr("nexus.upgrade_data_move_wait.wait_for_engine_data_moves", boom)
    with pytest.raises(up.click.ClickException, match="data move m failed"):
        up._wait_for_engine_data_moves()
