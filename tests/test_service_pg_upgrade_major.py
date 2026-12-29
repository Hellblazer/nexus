# SPDX-License-Identifier: AGPL-3.0-or-later
"""Route the managed major upgrade without invoking a live copy job."""
import inspect
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nexus.cli import main
from nexus.commands import service_pg_upgrade as command
from nexus.daemon.pg_bundle_source import pg_upgrade_command, pg_upgrade_text
from nexus.db.pg_upgrade import job as pg_job
from nexus.db.pg_upgrade.state import Phase, read_state, state_path
from nexus.health import _human_bytes
from nexus.upgrade_ladder.unattended import UNATTENDED_ENV, unattended_run
from tests.db._pg_major_job_fakes import TARGET_ID, FakeSteps, make_install, patch_controldata


@pytest.fixture
def job(tmp_path, monkeypatch):
    (tmp_path / "postgres").mkdir()
    (tmp_path / "postgres/PG_VERSION").write_text("17\n")
    calls = []
    result = SimpleNamespace(ok=True, phase="admitted", message="complete", smoke_omitted_groups=["images"],
                             check_failed=False)

    # The job's own signatures, so a fake cannot accept a call the job would refuse.
    def run(root, *, check_only=False, progress=None):
        calls.append((root, check_only))
        progress("checking")
        return result

    def rollback(root, *, discard_writes=False, progress=None):
        calls.append((root, {"discard_writes": discard_writes}))
        progress("putting PostgreSQL 17 back")
        return result

    def finalize(root, *, backup=None, progress=None):
        calls.append((root, {"backup": backup}))
        progress("restoring the backup")
        return result

    def discard_kept(root, *, confirm):
        calls.append((root, "preview"))
        if not confirm(((root / "postgres.next", 111), (root / "pg-bundle.next", 222),
                        (root / "service/pg19-pending", 333))):
            raise pg_job.PgUpgradeRefused("cancelled", "Nothing removed")
        calls.append((root, "discard"))
        return pg_job.JobResult("rolled_back", True, "Discarded the kept files")

    api = SimpleNamespace(
        PgUpgradeRefused=pg_job.PgUpgradeRefused, run=run, rollback=rollback, finalize=finalize,
        discard_kept=discard_kept,
        plan=lambda root: SimpleNamespace(current_major=17, target_major=19, state=None,
            prechecks=[("disk", True, "enough space")], next_action="apply", last_check_failure=None,
            sizes=SimpleNamespace(data_bytes=918000000, free_bytes=2000000000, copy_peak_bytes=1440000000,
                                  reclaimable_bytes=0, finalize_bytes=3_000_000_000)),
        status=lambda root: SimpleNamespace(phase=None, started_at=None, updated_at=None,
            job_alive=False, retained_until=None, finalize_ready=False, reason="no job", reclaimable_bytes=0),
    )
    monkeypatch.setattr(command, "_job", lambda: api)
    return api, calls


def invoke(root, *args, answer=None):
    return CliRunner().invoke(command.pg_upgrade_cmd, ["--config-dir", str(root), *args], input=answer)


@pytest.mark.parametrize("windows", [False, True])
def test_default_plan(tmp_path, job, windows, monkeypatch):
    if windows:
        monkeypatch.setattr(command, "sys", SimpleNamespace(platform="win32"))
    result = invoke(tmp_path)
    assert result.exit_code == 0, result.exception
    for word in ("17", "19", "enough space", "875.5 MiB", "1.9 GiB", "1.3 GiB", "estimate", "--apply", "--check-only",
                 "--finalize later needs about 2.8 GiB"):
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
@pytest.mark.parametrize("windows", [False, True])
def test_dispatch(tmp_path, job, args, expected, windows, monkeypatch):
    if windows:
        monkeypatch.setattr(command, "sys", SimpleNamespace(platform="win32"))
    result = invoke(tmp_path, *args)
    assert result.exit_code == 0, result.exception
    assert job[1] == [(tmp_path, expected)]
    assert "complete" in result.output and "images" in result.output
    progress = {"--apply": "checking", "--check-only": "checking", "--rollback": "putting PostgreSQL 17 back",
                "--finalize": "restoring the backup"}[args[0]]
    assert progress in result.output


@pytest.mark.parametrize("name", ["run", "rollback", "discard_kept", "finalize", "plan", "status"])
def test_the_fakes_take_what_the_job_takes(tmp_path, job, name):
    real = inspect.signature(getattr(pg_job, name)).parameters
    fake = inspect.signature(getattr(job[0], name)).parameters
    assert [(p.name, p.kind) for p in fake.values()] == [(p.name if p.name != "config_dir" else "root", p.kind)
                                                        for p in real.values()]


@pytest.mark.parametrize("args", [["--rollback"], ["--apply"]])
def test_a_kept_copy_is_said_with_its_size(tmp_path, job, args):
    """After a rollback, or an apply that rolled itself back, the user learns what the 19 copy holds."""
    result_ = SimpleNamespace(ok=args == ["--rollback"], phase="rolled_back", message="PostgreSQL 17 is restored",
                              smoke_omitted_groups=(), check_failed=False)
    job[0].rollback = lambda root, *, discard_writes=False, progress=None: result_
    job[0].run = lambda root, *, check_only=False, progress=None: result_
    status = job[0].status(tmp_path)
    status.reclaimable_bytes = 3 * 1024**3
    job[0].status = lambda root: status
    out = invoke(tmp_path, *args)
    assert out.exit_code == (0 if args == ["--rollback"] else 1), out.output
    assert "3.0 GiB" in out.output and "next --apply removes it" in out.output
    assert "--discard-kept" in out.output


def test_no_kept_copy_is_said_when_there_is_none(tmp_path, job):
    job[0].rollback = lambda root, *, discard_writes=False, progress=None: SimpleNamespace(
        ok=True, phase="rolled_back", message="restored", smoke_omitted_groups=())
    out = invoke(tmp_path, "--rollback")
    assert out.exit_code == 0 and "disk" not in out.output.lower()


def test_the_plan_says_nothing_of_finalize_when_no_restore_is_ahead(tmp_path, job):
    plan = job[0].plan(tmp_path)
    plan.sizes.finalize_bytes = 0
    job[0].plan = lambda root: plan
    out = invoke(tmp_path)
    assert out.exit_code == 0 and "--finalize later" not in out.output


def test_plan_reports_the_reclaimable_copy(tmp_path, job):
    plan = job[0].plan(tmp_path)
    plan.sizes.reclaimable_bytes = 1234567
    job[0].plan = lambda root: plan
    out = invoke(tmp_path)
    assert out.exit_code == 0 and "reclaimable 1.2 MiB" in out.output


@pytest.mark.parametrize("current, state_, offered", [
    (19, "retained", False), (19, "finalized", False), (19, None, False), (17, "swapped", False),
    (17, "rolled_back", True), (17, None, True),
])
def test_the_plan_names_apply_only_where_it_starts_an_upgrade(tmp_path, job, current, state_, offered):
    plan = job[0].plan(tmp_path)
    plan.current_major, plan.state, plan.prechecks, plan.next_action = current, state_, [], "what the job says"
    job[0].plan = lambda root: plan
    out = invoke(tmp_path)
    assert out.exit_code == 0 and "what the job says" in out.output
    assert ("--check-only" in out.output) is offered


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


@pytest.mark.parametrize("args", [
    ["--status"], ["--apply"], ["--check-only"], ["--rollback"], ["--finalize"],
    ["--discard-writes-since-upgrade"], ["--backup", "dump"], ["--old-bin", "."], ["--yes"],
])
def test_discard_kept_is_exclusive(tmp_path, job, args):
    result = invoke(tmp_path, "--discard-kept", *args)
    assert result.exit_code == 2, result.output
    assert args[0] in result.output
    assert not job[1]


@pytest.mark.parametrize("answer", ["\n", "n\n", "y\n"])
def test_discard_kept_previews_all_paths_and_requires_consent(tmp_path, job, monkeypatch, answer):
    monkeypatch.setattr(command, "_attended", lambda: True)
    monkeypatch.delenv(UNATTENDED_ENV, raising=False)
    monkeypatch.setattr("nexus.upgrade_finish.check_version_transition",
                        lambda *a, **kw: pytest.fail("discard must not trigger upgrade finish"))
    result = CliRunner().invoke(main, ["daemon", "service", "pg-upgrade", "--config-dir", str(tmp_path),
                                       "--discard-kept"], input=answer)
    assert "[y/N]" in result.output, result.output
    preview = result.output.split("[y/N]")[0]
    for path, size in (("postgres.next", 111), ("pg-bundle.next", 222), ("service/pg19-pending", 333)):
        assert any(str(tmp_path / path) in line and f"{size} bytes" in line for line in preview.splitlines())
    assert "permanently" in preview and "PostgreSQL 19" in preview and "writes" in preview
    assert "--finalize" in preview and "PostgreSQL 17" in preview
    if answer == "y\n":
        assert result.exit_code == 0 and "Discarded the kept files" in result.output
        assert job[1] == [(tmp_path, "preview"), (tmp_path, "discard")]
    else:
        assert result.exit_code == 1 and "cancelled" in result.output
        assert job[1] == [(tmp_path, "preview")]


@pytest.mark.parametrize("mode", ["pipe", "environment", "context"])
def test_discard_kept_refuses_unattended_even_with_yes_on_stdin(tmp_path, job, monkeypatch, mode):
    if mode != "pipe":
        monkeypatch.setattr(command, "_attended", lambda: True)
    monkeypatch.setenv(UNATTENDED_ENV, "1" if mode == "environment" else "0")
    with unattended_run(mode == "context"):
        result = invoke(tmp_path, "--discard-kept", answer="y\n")
    assert result.exit_code == 1 and "interactive" in result.output
    assert "[y/N]" not in result.output and not job[1]


def test_status(tmp_path, job):
    assert json.loads(invoke(tmp_path, "--status").stdout)["job"]["phase"] is None
    state = job[0].status(tmp_path)
    state.phase = "retained"
    job[0].status = lambda root: state
    row = json.loads(invoke(tmp_path, "--status").stdout)
    assert row["job"]["phase"] == "retained" and row["state"] == "unknown"
    assert row["job"]["reclaimable_bytes"] == 0
    assert not job[1]


def test_refusal(tmp_path, job):
    def refuse(*args, **kwargs):
        raise pg_job.PgUpgradeRefused("busy", "service busy")
    job[0].run = refuse
    result = invoke(tmp_path, "--apply")
    assert result.exit_code == 1 and "busy" in result.output


@pytest.mark.parametrize("args, expected", [([], 0), (["--discard-kept", "--old-bin", "."], 2)])
def test_dry_run_and_invalid_discard_do_not_trigger_upgrade_finish(tmp_path, job, monkeypatch, args, expected):
    calls = []
    monkeypatch.setattr("nexus.upgrade_finish.check_version_transition", lambda *a, **kw: calls.append(a))
    result = CliRunner().invoke(main, ["daemon", "service", "pg-upgrade", "--config-dir", str(tmp_path), *args])
    assert result.exit_code == expected, result.output
    assert not calls


def test_failed_precheck_and_result(tmp_path, job):
    plan = job[0].plan(tmp_path)
    plan.prechecks = [("disk", False, "no space")]
    job[0].plan = lambda root: plan
    result = invoke(tmp_path)
    assert result.exit_code == 1 and "no space" in result.output and "--apply" not in result.output
    job[0].run = lambda *a, **kw: SimpleNamespace(
        ok=False, message="stopped", phase="copied", smoke_omitted_groups=[], check_failed=False)
    result = invoke(tmp_path, "--apply")
    assert result.exit_code == 1 and "stopped" in result.output


# -- the real job, with its programs faked ---------------------------------------


@pytest.fixture
def real(tmp_path, monkeypatch):
    """A stopped 17 install driven by the real job: the record, the locks and the cutover are real."""
    make_install(tmp_path)
    patch_controldata(monkeypatch.setattr)
    monkeypatch.delenv(pg_job.FAIL_VALIDATION_ENV, raising=False)
    steps = FakeSteps(tmp_path)

    def build(root, say):
        steps.said.clear()
        return steps

    monkeypatch.setattr(pg_job, "LocalSteps", build)
    return SimpleNamespace(root=tmp_path, steps=steps)


def test_apply_then_rollback_through_the_real_job(real):
    applied = invoke(real.root, "--apply")
    assert applied.exit_code == 0, (applied.output, applied.exception)
    for line in ("staging the PostgreSQL 19 bundle", "pg_upgrade --copy", "upgraded to PostgreSQL 19"):
        assert line in applied.output

    refused = invoke(real.root, "--rollback")
    assert refused.exit_code == 1 and "discard_writes_required" in refused.output

    back = invoke(real.root, "--rollback", "--discard-writes-since-upgrade")
    assert back.exit_code == 0, (back.output, back.exception)
    assert read_state(real.root).phase is Phase.ROLLED_BACK
    for line in ("putting PostgreSQL 17 back in place", "PostgreSQL 19 copy", "next --apply removes it"):
        assert line in back.output
    assert (real.root / "postgres.next").is_dir()

    row = json.loads(invoke(real.root, "--status").stdout)
    assert row["job"]["reclaimable_bytes"] > 0 and row["phase"] == "restored"
    shown = invoke(real.root)
    assert f"reclaimable {_human_bytes(row['job']['reclaimable_bytes'])}" in shown.output


def test_finalize_through_the_real_job_streams_its_lines(real):
    assert invoke(real.root, "--apply").exit_code == 0
    out = invoke(real.root, "--finalize")
    assert out.exit_code == 1 and "no_backup" in out.output

    archive = real.root / "nexus.dump"
    archive.write_bytes(b"dump")
    admitted = read_state(real.root).admitted_at
    assert admitted is not None
    Path(f"{archive}.manifest.json").write_text(json.dumps({
        "archive": archive.name, "archive_sha256": "0" * 64, "archive_bytes": 4,
        "created_at": datetime.fromtimestamp(admitted + 1, UTC).isoformat(), "system_identifier": TARGET_ID,
        "pg_major": 19, "engine_version": None, "database": "nexus", "roles": [], "superusers": [],
        "tables": {}, "manifest_version": 1,
    }), encoding="utf-8")

    done = invoke(real.root, "--finalize", "--backup", str(archive))

    assert done.exit_code == 0, (done.output, done.exception)
    streamed = [f"restoring {archive} into a scratch cluster to check it",
                "the backup restores; removing the PostgreSQL 17 copy", "finalized: the PostgreSQL 17 copy"]
    assert [done.output.find(line) for line in streamed] == sorted(done.output.find(line) for line in streamed)
    assert all(line in done.output for line in streamed)


@pytest.mark.parametrize("mode", ["--apply", "--check-only"])
def test_a_cluster_already_on_19_is_answered_before_anything_starts(real, mode):
    (real.root / "postgres/PG_VERSION").write_text("19\n")

    out = invoke(real.root, mode)

    assert out.exit_code == 0, (out.output, out.exception)
    assert "already PostgreSQL 19" in out.output
    assert real.steps.events == [] and not (real.root / "service/pg19-pending").exists()
    assert not (real.root / "pg-upgrade-status.json").exists()
