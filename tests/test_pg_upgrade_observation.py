# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline observation and recovery when the storage service cannot answer."""
import json
import stat
import sys

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.daemon import service_registry
from nexus.db import pg_cluster_upgrade as upgrade
from nexus.db.pg_upgrade.status import Observation, read_status
from tests._module_seam import setattr_in
from tests.test_service_pg_upgrade import PASSWORD, Rig, rig as rig

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="pre-17 repair is POSIX only")


def status(rig: Rig) -> dict:
    result = CliRunner().invoke(main, ["daemon", "service", "pg-upgrade", "--status", "--config-dir", str(rig.cfg)])
    assert result.exit_code == 0, result.output
    assert PASSWORD not in result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("fallback", [True, False])
def test_log_copy_error_retains_failed_target(rig: Rig, monkeypatch: pytest.MonkeyPatch, fallback: bool) -> None:
    def full(*args, **kwargs):
        raise OSError(28, PASSWORD)

    setattr_in(monkeypatch, upgrade, "shutil.copytree", full)
    if not fallback:
        real = upgrade.tempfile.mkdtemp

        def fail_quarantine(*args, **kwargs):
            if kwargs.get("dir") == rig.pgdata.parent:
                full()
            return real(*args, **kwargs)

        setattr_in(monkeypatch, upgrade, "tempfile.mkdtemp", fail_quarantine)
    result = rig.run("--apply", fail="pg_upgrade")
    assert result.exit_code == 1 and PASSWORD not in result.output
    assert "log copy failed" in result.output and "with pg_upgrade's logs" not in result.output
    if fallback:
        rig.assert_original_restored()
        box, = rig.cfg.glob(".pg-failed-*")
        assert stat.S_IMODE(box.stat().st_mode) == 0o700
        target = box / "target"
    else:
        assert "ROLLBACK INCOMPLETE" in result.output
        assert (rig.pgdata_old / "orig-marker").is_file()
        target = rig.pgdata
    assert str(target) in result.output
    assert (target / "pg_upgrade_output.d/log.txt").read_text() == "log line\n"
    assert not rig.service_calls
    snapshot = status(rig)
    assert snapshot["phase"] == ("restored" if fallback else "rollback_incomplete")
    assert snapshot["evidence"] == str(target)


def test_status_without_service_credentials_or_valid_cluster(rig: Rig) -> None:
    (rig.cfg / "pg_credentials").unlink()
    assert status(rig)["state"] == "unknown"
    record = rig.cfg / "pg-upgrade-status.json"
    record.write_text(PASSWORD)
    assert status(rig)["state"] == "unknown"
    assert not rig.service_calls and not rig.log_lines()


def test_apply_status_tracks_admission_and_preserves_terminal_failure(rig: Rig) -> None:
    seen = []

    def observe(verb: str) -> None:
        if verb == "start":
            seen.append(status(rig))

    rig.on_service = observe
    rig.service_rc["start"] = 1
    result = rig.run("--apply")
    assert result.exit_code == 1
    current = status(rig)
    assert seen[0]["phase"] == "starting_service"
    assert current["phase"] == "followup_failed"
    assert current["operation"] == seen[0]["operation"]
    assert (current["source_major"], current["target_major"]) == (16, 17)
    assert current["writer_fence"] == current["selection"] == "unknown"
    assert current["elapsed_s"] >= 0 and "reconcile" in current["next_action"]
    assert stat.S_IMODE((rig.cfg / "pg-upgrade-status.json").stat().st_mode) == 0o600


def test_heartbeat_is_not_progress_and_crash_goes_stale(rig: Rig) -> None:
    obs = Observation(rig.cfg, 16, 17)  # the below-17 command's; the 17 to 19 job's advice is its own
    obs.publish("copy", now=100)
    obs.pulse(now=150)
    live = read_status(rig.cfg, now=151)
    assert live["heartbeat_age_s"] == 1 and live["phase_age_s"] == 51
    assert live["state"] == "active" and live["progress"] == "unmeasured"
    assert read_status(rig.cfg, now=90)["state"] == "unknown"
    stale = read_status(rig.cfg, now=250)
    assert stale["state"] == "stale" and "reconcile" in stale["next_action"]


def test_finished_observation_cannot_be_reanimated(rig: Rig) -> None:
    obs = Observation(rig.cfg, 17, 19)
    obs.publish("copy", now=100)
    obs.publish("complete", now=112)
    obs.pulse(now=140)
    final = read_status(rig.cfg, now=300)
    assert final["state"] == "finished"
    assert final["elapsed_s"] == 12
    assert final["heartbeat_age_s"] == 188


def test_failed_observation_does_not_prevent_rollback(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*args, **kwargs):
        raise OSError(28, PASSWORD)

    setattr_in(monkeypatch, "nexus.db.pg_upgrade.status", "os.replace", full)
    result = rig.run("--apply", fail="pg_upgrade")
    assert result.exit_code == 1 and "Rolled back" in result.output
    rig.assert_original_restored()
    assert status(rig)["state"] == "unknown"


def test_status_cannot_request_mutation(rig: Rig) -> None:
    before = rig.snapshot()
    result = rig.run("--apply", "--status")
    assert result.exit_code == 2 and rig.snapshot() == before
    assert not rig.log_lines()


@pytest.mark.parametrize("route", [
    ["daemon", "service", "pg-upgrade"],
    ["daemon", "--", "service", "pg-upgrade"],
    ["daemon", "service", "--", "pg-upgrade"],
    ["--", "daemon", "--", "service", "--", "pg-upgrade"],
])
def test_offline_even_on_first_run_after_upgrade(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, route: list[str],
) -> None:
    stamp = rig.cfg / "last_seen_version"
    stamp.write_text("1.0.0")
    calls = []

    def converge(*args, **kwargs):
        calls.append(args)
        stamp.write_text("changed")

    monkeypatch.setattr("nexus.upgrade_finish.check_version_transition", converge)
    result = CliRunner().invoke(main, [*route, "--status", "--config-dir", str(rig.cfg)])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["state"] == "unknown"
    assert not calls and stamp.read_text() == "1.0.0"
    rig.run()
    assert calls, "ordinary commands still run version convergence"


def test_observation_failure_cannot_reuse_prior_completion(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    prior = Observation(rig.cfg, 16, 17)
    prior.publish("complete")
    previous = status(rig)["operation"]

    def full(*args, **kwargs):
        raise OSError(28, PASSWORD)

    setattr_in(monkeypatch, "nexus.db.pg_upgrade.status", "os.replace", full)
    result = rig.run("--apply", fail="pg_upgrade")
    assert "Operation ID" in result.output and previous not in result.output
    assert "status unavailable" in result.output
    assert status(rig)["state"] == "unknown"
    rig.assert_original_restored()


def test_interrupted_extension_maintenance_reports_evidence(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    original = upgrade.ClusterUpgrade._step

    def interrupt(self, what, *args, **kwargs):
        if what.startswith("psql"):
            raise KeyboardInterrupt
        return original(self, what, *args, **kwargs)

    monkeypatch.setattr(upgrade.ClusterUpgrade, "_step", interrupt)
    result = rig.run("--apply")
    assert result.exit_code != 0
    row = status(rig)
    assert row["phase"] == "interrupted" and row["last_phase"] == "extensions"
    assert row["operation"] in result.output
    assert row["evidence"] in result.output
    assert "reconcile" in result.output and "extension" in row["next_action"]
    assert not rig.calls("vacuumdb")


def test_unconfirmed_shutdown_points_at_target(rig: Rig) -> None:
    result = rig.run("--apply", fail="pg_upgrade,new_stop_noop")
    assert "ROLLBACK INCOMPLETE" in result.output
    row = status(rig)
    assert row["evidence"] == str(rig.pgdata)
    assert (rig.pgdata / "pg_upgrade_output.d/log.txt").is_file()


def test_status_rejects_another_service_identity(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    Observation(rig.cfg, 17, 19).publish("copy", now=100)
    assert read_status(rig.cfg, now=101)["state"] == "active"
    owner = (rig.cfg / "pg-upgrade-status.json").stat().st_uid
    monkeypatch.setattr(service_registry, "service_identity", lambda: str(owner + 1))
    assert read_status(rig.cfg, now=101)["state"] == "unknown"
