# SPDX-License-Identifier: AGPL-3.0-or-later
"""Consent for the local PG17 upgrade is separate from ladder consent."""
import io
import shutil
import sys
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nexus.commands import service_pg_upgrade as pg
from nexus.commands import upgrade as up
from nexus.daemon import pg_bundle_refresh
from nexus.daemon.pg_bundle_source import pg_upgrade_command
from nexus.db.pg_upgrade import cutover, engine_smoke, prechecks, state, validate
from nexus.db.pg_upgrade import job as pg_job
from nexus.db.pg_upgrade.state import read_state, state_path
from nexus.progress.step_report import StepReporter, no_ticker
from nexus.upgrade_ladder import preconditions
from tests._module_seam import setattr_in
from tests.db._pg_major_job_fakes import FakeSteps, make_install, patch_controldata

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the upgrade does not run on Windows")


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
                           last_check_failure=None,
                           prechecks=[("disk", True, "ready")],
                           sizes=SimpleNamespace(data_bytes=918000000, free_bytes=9000000000, copy_peak_bytes=1500000000,
                                                 reclaimable_bytes=0, finalize_bytes=2_000_000_000))
    result = SimpleNamespace(ok=True, message="finished", phase="retained", smoke_omitted_groups=(), check_failed=False)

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


@pytest.fixture
def real_job(install, monkeypatch):
    """The ``install`` fixture with the real job behind the offer: record, locks and cutover are real, the
    programs are faked."""
    make_install(install.root)
    patch_controldata(monkeypatch.setattr)
    monkeypatch.delenv(pg_job.FAIL_VALIDATION_ENV, raising=False)
    steps = FakeSteps(install.root)
    monkeypatch.setattr(pg_job, "LocalSteps", lambda root, say: steps)
    monkeypatch.setattr(pg, "_job", lambda: pg_job)
    return steps


@posix_only
@pytest.mark.parametrize("auto", [False, True])
def test_a_finished_upgrade_is_not_called_pending(install, real_job, auto):
    assert invoke().exit_code == 0
    assert read_state(install.root).phase.value == "retained"

    again = invoke(*(["--auto"] if auto else []))

    assert again.exit_code == 0, again.exception
    assert "[y/N]" not in again.output and "[pg-major] pending" not in again.output
    if auto:
        assert "pg-major" not in again.output and "--finalize" not in again.output
    else:
        assert "PostgreSQL 19 upgrade is done" in again.stdout
        assert "PostgreSQL 17 copy is kept" in again.stdout and "nx backup" in again.stdout
        assert f"{pg_upgrade_command(17, install.root)} --finalize" in again.stdout


@posix_only
@pytest.mark.parametrize("phase", ["admitted", "swapping", "rolling_back"])
def test_a_failure_past_the_swap_names_apply(install, real_job, monkeypatch, phase):
    """``nx upgrade`` does not resume a recorded upgrade, so "run it again" would be the wrong remedy."""
    if phase == "admitted":
        def fail():
            raise RuntimeError("the service did not answer")

        real_job.hooks["smoke_live_19"] = fail
    else:
        real, renames = cutover.replace_with_retry, []

        def rename(src, dst, **kwargs):
            renames.append(src)
            if len(renames) > 1:  # Ctrl-C leaves the swap half done; a disk that stays gone, the rollback of it
                raise KeyboardInterrupt if phase == "swapping" else OSError("the disk went away")
            real(src, dst, **kwargs)

        monkeypatch.setattr(cutover, "replace_with_retry", rename)

    result = invoke()

    assert result.exit_code == 1, result.output
    assert read_state(install.root).phase.value == phase
    assert f"Run `{pg_upgrade_command(17, install.root)} --apply`" in result.output
    assert "Run `nx upgrade` again" not in result.output
    # From ``rolling_back`` that run goes backwards: it finishes the rollback, and upgrades nothing.
    wanted = "to finish the rollback" if phase == "rolling_back" else "to finish the PostgreSQL upgrade"
    assert wanted in result.output


@posix_only
def test_an_interrupted_finalize_names_finalize(install, real_job):
    assert invoke().exit_code == 0
    state.begin_finalize(install.root)

    again = invoke()

    assert again.exit_code == 0, again.exception
    assert "[pg-major] pending" not in again.output and "[y/N]" not in again.output
    assert "was interrupted:" in again.stdout
    assert f"{pg_upgrade_command(17, install.root)} --finalize" in again.stdout


@posix_only
def test_a_kept_copy_that_is_not_complete_says_what_to_do(install, real_job):
    assert invoke().exit_code == 0
    record = read_state(install.root)
    shutil.rmtree(record.data_retained_path)

    again = invoke()

    assert again.exit_code == 0, again.exception
    assert "[pg-major] pending" not in again.output and "[y/N]" not in again.output
    assert "incomplete" in again.stdout and "`--finalize` refuses it" in again.stdout
    assert str(record.data_retained_path) in again.stdout and "put it back" in again.stdout
    # A refused bundle change says the same, and does not send the user to the finalize that refuses.
    refusal = state.bundle_change_refusal(install.root)
    assert refusal is not None and state.incomplete_copy_notice(record) in refusal
    assert "Finalize it with" not in refusal
    # What the line says is true: finalize refuses this state.
    with pytest.raises(state.IllegalTransition, match="intact retained copy"):
        cutover.finalize(install.root, archive=install.root / "backup", verify_backup=lambda archive: None)


def test_after_a_failed_check_the_remedy_is_to_say_no_and_the_next_offer_says_why(install, real_job):
    """The same data fails the same check: "run it again, every step is safe" is the wrong advice."""
    failure = validate.Failure("counts", "nexus", "nexus.chunks", "3 != 2")
    real_job.verdict = SimpleNamespace(ok=False, failures=(failure,), repaired=(), probes=())

    result = invoke()

    assert result.exit_code == 1, result.output
    assert read_state(install.root).phase.value == "rolled_back"
    assert "every step is safe to repeat" not in result.output
    assert "run `nx upgrade` again and answer n at the PostgreSQL prompt" in result.output

    real_job.refusals = (prechecks.Refusal("disk", "no space", "free some"),)
    with pytest.raises(pg_job.PgUpgradeRefused, match="no space"):
        pg_job.run(install.root)  # a later attempt that changed nothing: the offer keeps the warning

    again = invoke(answer="n\n")

    assert again.exit_code == 0, again.exception
    said, prompt = again.output.index("counts nexus nexus.chunks: 3 != 2"), again.output.index("[y/N]")
    assert "An earlier attempt failed a check" in again.output and said < prompt
    assert install.calls[-1] == "ladder"


def test_after_an_engine_check_that_could_not_start_the_remedy_is_not_to_say_no(install, real_job):
    """It names what to fix, and the next run can pass: the advice to decline the upgrade would be wrong."""
    def no_embedder() -> None:
        raise engine_smoke.SmokeSetupError("no embedder: run `nx init --service`")

    real_job.hooks["smoke"] = no_embedder

    result = invoke()

    assert result.exit_code == 1, result.output
    assert read_state(install.root).phase.value == "rolled_back"
    assert "run `nx init --service`" in result.output and "answer n" not in result.output


def test_an_engine_busy_until_its_data_moves_finish_is_offered_in_the_same_run(install, monkeypatch):
    """The offer needs an idle engine, so it comes after the wait for the engine's own boot work."""
    moves = ["running"]
    monkeypatch.setattr(pg_bundle_refresh, "engine_busy_reason",
                        lambda root: "the engine is running data moves" if moves else None)
    monkeypatch.setattr(up, "_wait_for_engine_data_moves", moves.clear)

    result = invoke()

    assert result.exit_code == 0, result.exception
    assert "[y/N]" in result.output and "running data moves" not in result.output
    assert install.calls == ["plan", "run", "ladder"]


def test_no_heartbeat_over_the_consent_prompt(install, monkeypatch):
    """The prompt waits as long as the user takes; a redraw meanwhile would write over it."""
    now, echoed, stream = [0.0], [], io.StringIO()
    reporter = StepReporter(1, echo=echoed.append, stream=stream, tty=True, clock=lambda: now[0], ticker=no_ticker)
    with reporter.step("Run the upgrade ladder's data steps") as step:
        def answer_after_an_hour(*_args, **_kwargs):
            now[0] += 3600
            step.tick()
            return False

        setattr_in(monkeypatch, pg, "click.confirm", answer_after_an_hour)
        pg.offer_pg_major(dry_run=False, auto_mode=False, skip_t3=False, assume_yes=False)

        assert not [line for line in echoed if "elapsed" in line] and "elapsed" not in stream.getvalue()
        step.tick()
        assert [line for line in echoed if "elapsed" in line]  # it beats again after the answer


@pytest.mark.parametrize("answer", ["n\n", "\n", "y\n"])
def test_only_explicit_yes_starts_job(install, answer):
    result = invoke(answer=answer)
    assert result.exit_code == 0, (result.output, result.exception)
    for word in ("875.5 MiB", "8.4 GiB", "1.4 GiB", "estimate", "Upgrade PostgreSQL 17 to 19? [y/N]"):
        assert word in result.output
    assert "--finalize later needs about 1.9 GiB free under the config directory" in result.output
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
    assert "reclaimable 2.0 GiB" in result.output and "removes it just before it copies" in result.output


def test_a_run_that_rolled_back_says_what_the_copy_holds(install):
    install.result.ok, install.result.phase, install.result.message = False, "rolled_back", "validation failed"
    install.api.status = lambda root: SimpleNamespace(reclaimable_bytes=1024**3)
    result = invoke()
    assert result.exit_code == 1 and "1.0 GiB" in result.output and "next --apply removes it" in result.output
    assert "Run `nx upgrade` again" in result.output  # rolled back: the offer comes round again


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
