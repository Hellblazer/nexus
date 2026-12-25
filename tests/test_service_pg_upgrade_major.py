# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route the managed major upgrade without invoking a live copy job."""
import json
import sys
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.commands import service_pg_upgrade as command
from nexus.daemon.pg_bundle_source import pg_upgrade_command, pg_upgrade_text
from nexus.db.pg_upgrade.state import state_path


class Refused(Exception):
    code = "busy"
    message = "service busy"


@pytest.fixture
def job(tmp_path, monkeypatch):
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres/PG_VERSION").write_text("17\n")
    calls = []
    result = SimpleNamespace(ok=True, phase="admitted", message="complete", smoke_omitted_groups=["images"])

    def run(root, *, check_only, progress):
        calls.append((root, check_only))
        progress("checking")
        return result

    def finish(root, **kwargs):
        calls.append((root, kwargs))
        return result

    api = SimpleNamespace(
        PgUpgradeRefused=Refused, run=run, rollback=finish, finalize=finish,
        plan=lambda root: SimpleNamespace(current_major=17, target_major=19, state=None,
            prechecks=[("disk", True, "enough space")], next_action="apply",
            sizes=SimpleNamespace(data_bytes=918000000, free_bytes=2000000000, copy_peak_bytes=1440000000)),
        status=lambda root: SimpleNamespace(phase=None, started_at=None, updated_at=None,
            job_alive=False, retained_until=None, finalize_ready=False, reason="no job"),
    )
    # Exercise the supported dispatch path on every host. The Windows
    # contract below checks the platform gate before loading the job.
    monkeypatch.setattr(command, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(command, "_job", lambda: api)
    return api, calls


def invoke(root, *args):
    return CliRunner().invoke(command.pg_upgrade_cmd, ["--config-dir", str(root), *args])


def test_default_plan(tmp_path, job):
    result = invoke(tmp_path)
    assert result.exit_code == 0, result.exception
    for word in ("17", "19", "enough space", "918000000", "2000000000", "1440000000", "estimate", "--apply", "--check-only"):
        assert word in result.output
    assert not job[1]
    assert "--old-bin" not in pg_upgrade_command(17, tmp_path)
    assert "19" in pg_upgrade_text(17, tmp_path)


@pytest.mark.parametrize("args, expected", [
    (["--apply"], False), (["--check-only"], True),
    (["--rollback"], {"discard_writes": False}),
    (["--rollback", "--discard-writes-since-upgrade"], {"discard_writes": True}),
    (["--finalize"], {"backup": None}),
])
def test_dispatch(tmp_path, job, args, expected):
    result = invoke(tmp_path, *args)
    assert result.exit_code == 0, result.exception
    assert job[1] == [(tmp_path, expected)]
    assert "complete" in result.output and "images" in result.output


def test_19_with_archive(tmp_path, job):
    (tmp_path / "postgres/PG_VERSION").write_text("19")
    path = tmp_path / "archive.dump"
    assert invoke(tmp_path, "--finalize", "--backup", str(path)).exit_code == 0
    assert job[1] == [(tmp_path, {"backup": path})]


def test_resume_between_renames(tmp_path, job):
    (tmp_path / "postgres").rename(tmp_path / "postgres.pg17")
    path = state_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    assert invoke(tmp_path, "--apply").exit_code == 0
    assert job[1] == [(tmp_path, False)]


@pytest.mark.parametrize("args", [
    ["--status", "--apply"], ["--backup", "a"], ["--rollback", "--finalize"],
    ["--check-only", "--rollback"], ["--discard-writes-since-upgrade"], ["--old-bin", ".", "--rollback"],
])
def test_conflict(tmp_path, job, args):
    assert invoke(tmp_path, *args).exit_code == 2
    assert not job[1]


def test_status(tmp_path, job):
    assert json.loads(invoke(tmp_path, "--status").output)["job"]["phase"] is None
    state = job[0].status(tmp_path)
    state.phase = "retained"
    job[0].status = lambda root: state
    row = json.loads(invoke(tmp_path, "--status").output)
    assert row["job"]["phase"] == "retained" and row["state"] == "unknown"
    assert not job[1]


def test_refusal(tmp_path, job):
    def refuse(*args, **kwargs):
        raise Refused()
    job[0].run = refuse
    result = invoke(tmp_path, "--apply")
    assert result.exit_code == 1 and "busy" in result.output


@pytest.mark.parametrize("args", [[], ["--check-only"], ["--apply"], ["--rollback"], ["--finalize"]])
def test_windows(tmp_path, monkeypatch, args):
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres/PG_VERSION").write_text("17\n")
    if sys.platform != "win32":
        monkeypatch.setattr(command, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(command, "_job", lambda: pytest.fail("Windows loaded the migration job"))
    result = invoke(tmp_path, *args)
    assert result.exit_code == 1 and "Windows" in result.output and "17" in result.output


def test_dry_run_does_not_trigger_upgrade_finish(tmp_path, job, monkeypatch):
    calls = []
    monkeypatch.setattr("nexus.upgrade_finish.check_version_transition", lambda *a, **kw: calls.append(a))
    result = CliRunner().invoke(main, ["daemon", "service", "pg-upgrade", "--config-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert not calls


def test_failed_precheck_and_result(tmp_path, job):
    plan = job[0].plan(tmp_path)
    plan.prechecks = [("disk", False, "no space")]
    job[0].plan = lambda root: plan
    result = invoke(tmp_path)
    assert result.exit_code == 1 and "no space" in result.output and "--apply" not in result.output
    job[0].run = lambda *a, **kw: SimpleNamespace(ok=False, message="stopped", phase="copied", smoke_omitted_groups=[])
    result = invoke(tmp_path, "--apply")
    assert result.exit_code == 1 and "stopped" in result.output
