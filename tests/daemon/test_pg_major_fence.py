# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PostgreSQL start fence of the major-version upgrade (nexus-3rc7t.9).

Every PostgreSQL starter is driven through one table below, against real record files and real spawn locks in
``tmp_path``. Each starter's own work (the server start, the swap, the archive placement) is replaced by a recorder,
so a case says whether the starter got past the fence. A live job is a spawn lock held by another thread (a real
child process for the inheritance case); a dead job is a free lock. The 17 cluster check is stubbed here and run
against a real PostgreSQL in ``tests/db/test_pg_major_fence_live.py``.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus.daemon import binary_install, pg_bundle_refresh, replace_quiesce
from nexus.daemon import service_registry as sr
from nexus.daemon import storage_service_daemon as ssd
from nexus.daemon.service_registry import (
    ServiceRegistry,
    SpawnLockBusyError,
    StartFencedError,
    pid_running,
    spawn_lock_held_here,
    wait_for_exit,
)
from nexus.db import pg_bundle, pg_provision
from nexus.db.pg_upgrade import source_check, start_fence
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Phase
from tests._module_seam import setattr_in

_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="the major-version job, and so its recovery, is POSIX only")

#: ``admitted`` with the recovery pair still moving is its own case: the record's phase alone permits a start.
PARTIAL = "admitted_partial"
#: Before the swap: a start that finds no live job abandons the run.
ABANDONABLE = (Phase.FENCED, Phase.STAGED, Phase.COPIED, Phase.VALIDATED)
#: After it: no start abandons anything, only the job's commands finish or reverse.
PAST_SWAP = (Phase.SWAPPING, Phase.SWAPPED, Phase.ROLLING_BACK, PARTIAL)
FENCED = (*ABANDONABLE, *PAST_SWAP)
#: PostgreSQL starts here. In the FROZEN ones the bundle it starts from may not be changed (nexus-3rc7t.9).
OPEN = (None, Phase.PLANNED, Phase.ADMITTED, Phase.RETAINED, Phase.FINALIZED, Phase.ROLLED_BACK)
FROZEN = (Phase.ADMITTED, Phase.RETAINED)


def _cluster(path: Path, major: int) -> None:
    path.mkdir(parents=True)
    (path / "PG_VERSION").write_text(f"{major}\n", encoding="ascii")


def record(cfg: Path, phase: Phase | str | None) -> None:
    """Leave *cfg* as the job would leave it on reaching *phase*."""
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "pg_credentials").write_text(
        f"PG_PORT=15432\nPG_DATA={cfg / 'postgres'}\nNX_DB_URL=jdbc:x\nNX_DB_USER=nexus_svc\nNX_DB_PASS=p\n"
        "NX_DB_ADMIN_URL=jdbc:x\nNX_DB_ADMIN_USER=nexus_admin\nNX_DB_ADMIN_PASS=p\n",
        encoding="utf-8",
    )
    if phase is None:
        return
    _cluster(cfg / "postgres", 17)
    (cfg / "pg-bundle").mkdir()
    st.begin(
        cfg, system_identifier="7412345678901234567", source_major=17, target_major=19, source_tree_digest="a" * 64,
        data_path=cfg / "postgres", tree_path=cfg / "pg-bundle", data_checksums=False,
    )
    if phase is Phase.PLANNED:
        return
    if phase is Phase.ROLLED_BACK:
        st.advance(cfg, Phase.ROLLED_BACK)
        return
    target = Phase.ADMITTED if phase == PARTIAL else Phase.SWAPPED if phase is Phase.ROLLING_BACK else phase
    for step in st.PHASE_ORDER[1:st.PHASE_ORDER.index(target) + 1]:
        if step is Phase.STAGED:
            _cluster(cfg / "postgres.next", 19)
            (cfg / "pg-bundle.next").mkdir()
        if step is Phase.SWAPPING:
            st.record_smoke(cfg, omitted_groups=(), target_system_identifier="7499999999999999999")
        if step is Phase.SWAPPED:
            for rename in st.forward_renames(st.read_state(cfg)):
                os.rename(rename.source, rename.target)
        if step is Phase.FINALIZED:
            st.begin_finalize(cfg)
        st.advance(cfg, step)
    if phase is Phase.ROLLING_BACK:
        st.advance(cfg, Phase.ROLLING_BACK)
    if phase == PARTIAL:
        pending = cfg / "service" / "pg19-pending"
        pending.mkdir()
        (pending / "nexus-pg.meta.json").write_text("{}", encoding="utf-8")


def _phase(cfg: Path) -> Phase | None:
    found = st.read_state(cfg)
    return None if found is None else found.phase


def _registry(cfg: Path) -> ServiceRegistry:
    return ServiceRegistry(dir=cfg, tier="storage_service")


@contextlib.contextmanager
def job_holds_lock(cfg: Path) -> Iterator[object]:
    """A live job: the spawn lock held by someone else."""
    box: list = []
    holder = threading.Thread(target=lambda: box.append(_registry(cfg).try_hold_spawn_lock()))
    holder.start()
    holder.join()
    try:
        yield box[0]
    finally:
        box[0].release()


# -- the starters -------------------------------------------------------------
#
# Each takes (cfg, monkeypatch, acted) and runs one product entry. ``acted`` records that the entry got past the
# fence. A refusal is raised, or returned as the text the entry prints.

Starter = Callable[[Path, pytest.MonkeyPatch, list], str | None]


def _supervisor(cfg: Path) -> ssd.StorageServiceSupervisor:
    return ssd.StorageServiceSupervisor(
        config_dir=cfg, binary_path=Path("/fake/nexus-service"), pg_port=15432, service_port=18080,
        creds={"PG_PORT": "15432", "PG_DATA": str(cfg / "postgres"), "NX_SERVICE_TOKEN": "t"},
        engine_liveness_scan=lambda _c, _b: [],
    )


def supervisor_start(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    sup = _supervisor(cfg)
    mp.setattr(sup, "_start_locked", lambda **_kw: acted.append("start") or {})
    sup.start()


def supervisor_pg_restart(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    sup = _supervisor(cfg)
    mp.setattr(sup, "_confirm_or_start_pg", lambda: acted.append("start"))
    sup._ensure_pg_running()


def provision(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_provision, "_provision_impl", lambda *_a, **_kw: acted.append("provision"))
    pg_provision.provision(cfg)


def quiesce_start_pg(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_bundle, "binaries_for_start", lambda *_a: None)
    mp.setattr(pg_provision, "apply_managed_conf_before_start", lambda *_a: None)
    mp.setattr(pg_provision, "_start_cluster", lambda *_a, **_kw: acted.append("start"))
    replace_quiesce.default_ops(cfg).start_pg()


def _archive(cfg: Path) -> Path:
    archive = cfg.parent / "nexus-pg.txz"
    archive.write_bytes(b"bundle")
    return archive


def extract_first(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_bundle, "is_bundle_extracted", lambda _root: False)
    mp.setattr(pg_bundle, "cluster_major", lambda _cfg: None)
    mp.setattr(pg_bundle, "_extract_and_validate", lambda *_a: acted.append("extract"))
    mp.setattr(pg_bundle, "_write_marker", lambda *_a: None)
    pg_bundle.extract_bundle(_archive(cfg), cfg / "pg-bundle")


def settle_unproven(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_bundle, "cluster_major", lambda _cfg: None)
    mp.setattr(pg_bundle, "_hand_over_swap", lambda *_a: acted.append("settle"))
    pg_bundle.settle_unproven_swap(cfg / "pg-bundle", quiesce=nullcontext())


def _stub_prepare(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_bundle_refresh, "refresh_applicable", lambda _cfg: True)
    mp.setattr(pg_bundle_refresh, "swap_unproven", lambda _cfg: False)
    mp.setattr(pg_bundle_refresh, "_awaits_pg_upgrade", lambda _cfg: None)
    mp.setattr(pg_bundle_refresh, "kept_pg17", lambda *_a: None)
    mp.setattr(pg_bundle, "bundle_has_pg_background", lambda _root: True)
    mp.setattr(pg_bundle_refresh, "_placed_archive", lambda *_a: acted.append("place") or _archive(cfg))
    mp.setattr(pg_bundle, "prestage_bundle", lambda *_a: False)
    mp.setattr(pg_bundle_refresh, "_REFRESH_FAILURES", {})


def refresh_prepare(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> str | None:
    _stub_prepare(cfg, mp, acted)
    prep = pg_bundle_refresh.prepare_refresh("engine-service-v9.9.9", cfg)
    return None if prep.done is None else prep.done.problem


def refresh_outdated(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> str | None:
    _stub_prepare(cfg, mp, acted)
    mp.setattr(pg_bundle_refresh, "bundle_outdated", lambda *_a: True)
    mp.setattr(pg_bundle_refresh, "bundle_lacks_pg_background", lambda _cfg: False)
    mp.setattr(pg_bundle_refresh, "_outlook", lambda *_a: (True, ""))
    mp.setattr(pg_bundle_refresh, "engine_busy_reason", lambda *_a, **_kw: None)
    mp.setattr(pg_bundle_refresh, "apply_refresh", lambda prep, *_a: prep.done or pg_bundle_refresh.BundleRefresh())
    lines = pg_bundle_refresh.refresh_outdated_bundle("engine-service-v9.9.9", cfg, dry_run=False, acquire=True)
    return None if "place" in acted else "\n".join(lines)


def refresh_with_engine(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_bundle, "check_pg17_override", lambda _cfg: None)
    mp.setattr(pg_bundle_refresh, "_awaits_pg_upgrade", lambda _cfg: "waiting")
    done = pg_bundle_refresh.BundleRefresh()
    mp.setattr(pg_bundle_refresh, "prepare_refresh", lambda tag, _cfg: pg_bundle_refresh.PreparedBundle(tag=tag, done=done))
    pg_bundle_refresh.refresh_bundle_alongside_engine("t", cfg, lambda _guard: acted.append("engine"))


def place_archive(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> None:
    mp.setattr(pg_bundle, "prestage_bundle", lambda *_a: acted.append("prestage"))
    archive = _archive(cfg)
    provenance = {"sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}
    dest = binary_install.pg_bundle_dest(cfg)
    pg_bundle_refresh.place_verified_archive(cfg, archive, dest, provenance)


def install_binary_cmd(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> str | None:
    from nexus.commands import daemon as daemon_cmd  # noqa: PLC0415 - CLI entry, this case only

    mp.setenv("NEXUS_CONFIG_DIR", str(cfg))
    mp.setattr(daemon_cmd, "_emit_chash_poison_gate", lambda *_a, **_kw: None)
    mp.setattr(daemon_cmd, "_install_binary_steps", lambda *_a: acted.append("install"))
    result = CliRunner().invoke(daemon_cmd.daemon_group, ["service", "install-binary", "engine-service-v9.9.9"])
    if acted:
        assert result.exit_code == 0, result.output
        return None
    assert result.exit_code == 2, result.output
    return result.output


def init_provision(cfg: Path, mp: pytest.MonkeyPatch, acted: list) -> str | None:
    from nexus.commands import init  # noqa: PLC0415 - CLI entry, this case only

    mp.setenv("NEXUS_CONFIG_DIR", str(cfg))
    mp.setattr(init, "_select_bundled_pg", lambda _cfg: acted.append("bundle"))
    mp.setattr(pg_provision, "existing_cluster_present", lambda _cfg: True)
    mp.setattr(
        pg_provision, "provision",
        lambda _cfg: pg_provision.ProvisionResult(credentials_path=cfg / "pg_credentials", port=15432,
                                                  already_provisioned=True),
    )
    try:
        init._provision_postgres_step()
    except SystemExit:
        return "" if acted else "refused: " + _refusal_words(cfg)
    return None


def _refusal_words(cfg: Path) -> str:
    return st.start_refusal(cfg) or ""


STARTERS: dict[str, Starter] = {
    fn.__name__: fn for fn in (
        supervisor_start, supervisor_pg_restart, provision, quiesce_start_pg, extract_first, settle_unproven,
        refresh_prepare, refresh_outdated, refresh_with_engine, place_archive, install_binary_cmd, init_provision,
    )
}


#: The entries that replace the extracted tree or the recovery pair. ``install-binary``, ``init`` and the engine
#: change go on in the FROZEN phases: they reach the bundle only through these.
BUNDLE_CHANGES = ("extract_first", "settle_unproven", "refresh_prepare", "refresh_outdated", "place_archive")


def drive(starter: str, cfg: Path, mp: pytest.MonkeyPatch) -> tuple[list, str | None]:
    """Run one starter: what it did past the fence, and the refusal it raised or printed."""
    acted: list = []
    try:
        said = STARTERS[starter](cfg, mp, acted)
    except (StartFencedError, ssd.StorageServiceStartError, pg_bundle.PgBundleFrozenError) as exc:
        said = str(exc)
    return acted, said


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    return tmp_path / "cfg"


# -- refused and permitted ----------------------------------------------------


@pytest.mark.parametrize("phase", FENCED, ids=str)
@pytest.mark.parametrize("starter", list(STARTERS))
def test_refused_while_the_job_lives(cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str, phase) -> None:
    record(cfg, phase)
    before = st.state_path(cfg).read_bytes()

    with job_holds_lock(cfg):
        acted, said = drive(starter, cfg, monkeypatch)

    assert acted == []
    assert "PostgreSQL 17 to 19 upgrade is unfinished" in (said or "")
    assert st.state_path(cfg).read_bytes() == before


@pytest.mark.parametrize("phase", PAST_SWAP, ids=str)
@pytest.mark.parametrize("starter", list(STARTERS))
def test_a_dead_job_past_the_swap_stays_refused(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str, phase,
) -> None:
    record(cfg, phase)
    before = st.state_path(cfg).read_bytes()
    monkeypatch.setattr(source_check, "verify_source", lambda *_a: pytest.fail("nothing to verify past the swap"))

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted == []
    assert "upgrade is unfinished" in (said or "")
    assert st.state_path(cfg).read_bytes() == before


@pytest.mark.parametrize("starter,phase", [
    pytest.param(starter, phase, id=f"{starter}-{phase}")
    for starter in STARTERS for phase in OPEN if not (starter in BUNDLE_CHANGES and phase in FROZEN)
])
def test_runs_when_nothing_is_fenced(cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str, phase) -> None:
    record(cfg, phase)

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted, said


@pytest.mark.parametrize("phase", FROZEN, ids=str)
@pytest.mark.parametrize("starter", BUNDLE_CHANGES)
def test_a_bundle_change_is_refused_until_finalize(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str, phase,
) -> None:
    record(cfg, phase)
    before = st.state_path(cfg).read_bytes()

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted == []
    assert "upgrade is not finalized" in (said or "")
    assert st.state_path(cfg).read_bytes() == before


@pytest.mark.parametrize("starter", list(STARTERS))
def test_an_unreadable_record_refuses(cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str) -> None:
    record(cfg, None)
    st.state_path(cfg).parent.mkdir(parents=True)
    st.state_path(cfg).write_text("{", encoding="utf-8")

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted == []
    assert "cannot be read" in (said or "")


def test_the_supervisor_waits_for_an_unfenced_holder_and_then_starts(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record(cfg, None)
    acted: list = []
    hold = _registry(cfg).try_hold_spawn_lock()
    done = threading.Thread(target=lambda: supervisor_start(cfg, monkeypatch, acted))
    done.start()
    done.join(timeout=0.5)
    assert done.is_alive() and acted == []

    hold.release()
    done.join(timeout=30)

    assert acted == ["start"]


def test_the_pg_restart_tick_does_not_wait_for_a_holder(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The heartbeat calls it with its lease to keep: busy with nothing refused is a skipped tick."""
    record(cfg, None)
    with job_holds_lock(cfg), pytest.raises(SpawnLockBusyError):
        supervisor_pg_restart(cfg, monkeypatch, [])


@pytest.mark.parametrize("starter", ["refresh_prepare", "refresh_with_engine", "install_binary_cmd", "init_provision"])
def test_an_early_check_does_not_wait_for_an_unfenced_holder(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str,
) -> None:
    """Another start may hold the lock for a whole migration. The entries that only check go on; what they do
    afterwards takes the lock itself (each of these starters' own work is stubbed out here)."""
    record(cfg, None)
    acted: list = []
    with job_holds_lock(cfg):
        worker = threading.Thread(target=lambda: acted.extend(drive(starter, cfg, monkeypatch)[0]), daemon=True)
        worker.start()
        worker.join(timeout=20)
        assert not worker.is_alive(), "the check waited for the holder"
    assert acted


def test_a_start_nested_in_a_holder_does_not_deadlock(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``provision()`` runs inside a supervisor's ``start()``, under the lock the supervisor holds."""
    record(cfg, None)
    with start_fence.pg_start(cfg):
        acted: list = []
        provision(cfg, monkeypatch, acted)
    assert acted == ["provision"]
    assert not spawn_lock_held_here(_registry(cfg).spawn_lock_path())


def test_the_swap_holds_the_lock_and_frees_it_before_the_restart(cfg: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard's exit starts the service, and that supervisor needs the lock."""
    record(cfg, None)
    root = cfg / "pg-bundle"
    root.mkdir()
    held: dict[str, bool] = {}
    lock_path = _registry(cfg).spawn_lock_path()

    class Guard:
        def __enter__(self) -> None:
            held["enter"] = spawn_lock_held_here(lock_path)

        def __exit__(self, *_exc: object) -> None:
            held["exit"] = spawn_lock_held_here(lock_path)

    def stage(_archive: Path, extract_root: Path, _identity: str) -> Path:
        staged = pg_bundle.staging_dir(extract_root)
        staged.mkdir()
        return staged

    real = pg_bundle.replace_with_retry

    def rename(src: Path, dst: Path, **kw: object) -> None:
        held["swap"] = spawn_lock_held_here(lock_path)
        real(src, dst, **kw)

    monkeypatch.setattr(pg_bundle, "is_bundle_extracted", lambda _root: True)
    monkeypatch.setattr(pg_bundle, "cluster_major", lambda _cfg: None)
    monkeypatch.setattr(pg_bundle, "_stage", stage)
    monkeypatch.setattr(pg_bundle, "replace_with_retry", rename)

    pg_bundle.extract_bundle(_archive(cfg), root, quiesce=Guard())

    assert held == {"enter": False, "swap": True, "exit": False}


# -- the job's own start -------------------------------------------------------


def test_the_job_starts_17_for_its_source_record(cfg: Path) -> None:
    record(cfg, Phase.FENCED)
    hold = _registry(cfg).try_hold_spawn_lock()
    ran: list = []
    try:
        with pytest.raises(StartFencedError), start_fence.pg_start(cfg):
            ran.append("without the hold")
        with start_fence.pg_start(cfg, job_hold=hold):
            ran.append("with it")
    finally:
        hold.release()

    assert ran == ["with it"]


@pytest.mark.parametrize("phase", PAST_SWAP, ids=str)
def test_the_exemption_ends_at_the_swap(cfg: Path, phase) -> None:
    record(cfg, phase)
    hold = _registry(cfg).try_hold_spawn_lock()
    try:
        with pytest.raises(StartFencedError), start_fence.pg_start(cfg, job_hold=hold):
            pytest.fail("17 is not at its own path any more")
    finally:
        hold.release()


def test_another_directorys_hold_or_a_released_one_exempts_nothing(cfg: Path, tmp_path: Path) -> None:
    record(cfg, Phase.FENCED)
    foreign = _registry(tmp_path / "other").try_hold_spawn_lock()
    released = _registry(cfg).try_hold_spawn_lock()
    released.release()
    with job_holds_lock(cfg):
        for hold in (foreign, released):
            with pytest.raises(StartFencedError), start_fence.pg_start(cfg, job_hold=hold):
                pytest.fail("not the job's hold")
    foreign.release()


# -- abandoning a dead run ----------------------------------------------------


@pytest.fixture
def verified(monkeypatch: pytest.MonkeyPatch) -> list:
    """The 17 cluster passes its check; the list records each check."""
    seen: list = []
    monkeypatch.setattr(source_check, "verify_source", lambda _cfg, found: seen.append(found.phase))
    return seen


@_POSIX
@pytest.mark.parametrize("phase", ABANDONABLE, ids=str)
@pytest.mark.parametrize("starter", list(STARTERS))
def test_a_start_after_the_job_died_abandons_the_run_and_starts(
    cfg: Path, monkeypatch: pytest.MonkeyPatch, verified: list, starter: str, phase,
) -> None:
    record(cfg, phase)

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted, said
    assert _phase(cfg) is Phase.ROLLED_BACK
    assert verified == [phase]
    assert not (cfg / "postgres.next").exists() and not (cfg / "pg-bundle.next").exists()
    assert (cfg / "postgres" / "PG_VERSION").read_text(encoding="ascii") == "17\n"


@_POSIX
@pytest.mark.parametrize("starter", list(STARTERS))
def test_the_fence_stays_when_17_does_not_verify(cfg: Path, monkeypatch: pytest.MonkeyPatch, starter: str) -> None:
    """The real check, on a tree whose digest is not the recorded one."""
    record(cfg, Phase.COPIED)
    before = st.state_path(cfg).read_bytes()

    acted, said = drive(starter, cfg, monkeypatch)

    assert acted == []
    assert "upgrade is unfinished" in (said or "")
    assert st.state_path(cfg).read_bytes() == before
    assert (cfg / "postgres.next").is_dir() and (cfg / "pg-bundle.next").is_dir()


@_POSIX
def test_the_refusal_says_why_the_run_could_not_be_abandoned(cfg: Path) -> None:
    record(cfg, Phase.COPIED)
    with pytest.raises(StartFencedError, match="bundle digest"), start_fence.pg_start(cfg):
        pytest.fail("fenced")


@_POSIX
def test_a_missing_source_cluster_keeps_the_fence_and_the_target(cfg: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    (cfg / "postgres" / "PG_VERSION").write_text("19\n", encoding="ascii")

    with pytest.raises(StartFencedError, match="not where it was left"), start_fence.pg_start(cfg):
        pytest.fail("fenced")

    assert (cfg / "postgres.next").is_dir() and _phase(cfg) is Phase.COPIED
    assert verified == []


# -- what the dead job left running -------------------------------------------


@contextlib.contextmanager
def child(cwd: Path) -> Iterator[subprocess.Popen]:
    """A process of this test's own, sleeping in *cwd*. Stopped here if the fence did not stop it."""
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; print('up', flush=True); time.sleep(120)"],
        cwd=cwd, stdout=subprocess.PIPE, start_new_session=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline() == b"up\n"
        yield proc
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        proc.stdout.close()


@_POSIX
def test_a_recorded_process_in_its_recorded_directory_is_stopped(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.STAGED)
    work = tmp_path / "work"
    work.mkdir()
    with child(work) as left:
        start_fence.record_job_process(cfg, left.pid, work)

        with start_fence.pg_start(cfg):
            pass

        assert wait_for_exit([left.pid], timeout_s=10) == []
    assert _phase(cfg) is Phase.ROLLED_BACK
    assert not start_fence.job_processes_path(cfg).exists()


@_POSIX
def test_a_recorded_pid_now_in_another_directory_is_left_alone(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.STAGED)
    work, elsewhere = tmp_path / "work", tmp_path / "elsewhere"
    work.mkdir()
    elsewhere.mkdir()
    with child(elsewhere) as stranger:
        start_fence.record_job_process(cfg, stranger.pid, work)

        with start_fence.pg_start(cfg):
            pass

        assert pid_running(stranger.pid)
    assert _phase(cfg) is Phase.ROLLED_BACK


@_POSIX
def test_a_process_whose_directory_cannot_be_read_keeps_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list,
) -> None:
    record(cfg, Phase.STAGED)
    with child(tmp_path) as left:
        start_fence.record_job_process(cfg, left.pid, tmp_path)
        monkeypatch.setattr(start_fence, "inspect_process_cwd", lambda _pid: (None, None))

        with pytest.raises(StartFencedError, match="working directory"), start_fence.pg_start(cfg):
            pytest.fail("fenced")

        assert pid_running(left.pid)
    assert _phase(cfg) is Phase.STAGED and verified == []


def _fake_pg_ctl(tree: Path, log: Path) -> None:
    """Stops the pid in ``<-D>/postmaster.pid``, as ``pg_ctl stop`` does."""
    bin_dir = pg_bundle.bundle_bin_dir(tree)
    bin_dir.mkdir(parents=True)
    script = bin_dir / "pg_ctl"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import os, signal, sys
        data = sys.argv[sys.argv.index("-D") + 1]
        with open({str(log)!r}, "a") as out:
            out.write(" ".join(sys.argv[1:]) + "\\n")
        with open(os.path.join(data, "postmaster.pid")) as handle:
            os.kill(int(handle.readline()), signal.SIGINT)
    """), encoding="utf-8")
    script.chmod(0o700)


@_POSIX
@pytest.mark.parametrize("data,tree", [("postgres.next", "pg-bundle.next"), ("postgres", "pg-bundle")])
def test_a_server_left_running_is_stopped_by_its_data_directory(
    cfg: Path, tmp_path: Path, verified: list, data: str, tree: str,
) -> None:
    record(cfg, Phase.COPIED)
    log = tmp_path / "pg_ctl.log"
    _fake_pg_ctl(cfg / tree, log)
    with child(cfg / data) as server:
        (cfg / data / "postmaster.pid").write_text(f"{server.pid}\n{cfg / data}\n", encoding="ascii")

        with start_fence.pg_start(cfg):
            pass

        assert wait_for_exit([server.pid], timeout_s=10) == []
    assert f"-D {cfg / data} -m fast" in log.read_text(encoding="utf-8")
    assert _phase(cfg) is Phase.ROLLED_BACK


@_POSIX
def test_a_pid_that_is_now_another_users_does_not_keep_the_fence(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: list,
) -> None:
    """After a reboot a stale pid is often a system process: it cannot be signalled, its directory cannot be read,
    and it cannot be the job's."""
    record(cfg, Phase.COPIED)
    with child(tmp_path) as other:
        start_fence.record_job_process(cfg, other.pid, tmp_path)
        (cfg / "postgres" / "postmaster.pid").write_text(f"{other.pid}\n", encoding="ascii")
        real_kill = os.kill

        def kill(pid: int, sig: int) -> None:
            if pid == other.pid:
                raise PermissionError(1, "not permitted")
            real_kill(pid, sig)

        setattr_in(monkeypatch, sr, "os.kill", kill)
        monkeypatch.setattr(start_fence, "inspect_process_cwd", lambda _pid: (None, None))

        with start_fence.pg_start(cfg):
            pass

        assert other.poll() is None
    assert _phase(cfg) is Phase.ROLLED_BACK


@_POSIX
def test_a_stale_postmaster_pid_reused_elsewhere_signals_nothing(cfg: Path, tmp_path: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    log = tmp_path / "pg_ctl.log"
    _fake_pg_ctl(cfg / "pg-bundle", log)
    with child(tmp_path) as stranger:
        (cfg / "postgres" / "postmaster.pid").write_text(f"{stranger.pid}\n", encoding="ascii")

        with start_fence.pg_start(cfg):
            pass

        assert pid_running(stranger.pid)
    assert not log.exists()


@_POSIX
def test_a_child_of_the_job_does_not_keep_the_lock(cfg: Path) -> None:
    """The amendment's question: the job dies while something it spawned lives on."""
    record(cfg, None)
    job = textwrap.dedent("""\
        import subprocess, sys, time
        from pathlib import Path
        from nexus.daemon.service_registry import ServiceRegistry
        hold = ServiceRegistry(dir=Path(sys.argv[1]), tier="storage_service").try_hold_spawn_lock()
        left = subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(120)"], start_new_session=True,
            close_fds=False, stdout=subprocess.DEVNULL,
        )
        print(left.pid, flush=True)
        time.sleep(120)
    """)
    proc = subprocess.Popen([sys.executable, "-c", job, str(cfg)], stdout=subprocess.PIPE)
    left = 0
    try:
        assert proc.stdout is not None
        left = int(proc.stdout.readline())
        with pytest.raises(SpawnLockBusyError):
            _registry(cfg).try_hold_spawn_lock()
        proc.kill()
        proc.wait(timeout=30)

        _registry(cfg).try_hold_spawn_lock().release()
        assert pid_running(left)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        if left:
            os.kill(left, signal.SIGKILL)


def test_the_job_process_record_holds_every_process(cfg: Path, tmp_path: Path) -> None:
    start_fence.record_job_process(cfg, 101, tmp_path)
    start_fence.record_job_process(cfg, 102, tmp_path)

    rows = json.loads(start_fence.job_processes_path(cfg).read_text(encoding="utf-8"))
    assert [row["pid"] for row in rows] == [101, 102]

    start_fence.clear_job_processes(cfg)
    assert not start_fence.job_processes_path(cfg).exists()


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="Windows arms faulthandler instead of an interval timer")
def test_the_per_test_watchdog_is_armed_for_this_file() -> None:
    """A starter that stops refusing waits for the live holder for ever (tests/daemon/_watchdog.py)."""
    assert signal.getitimer(signal.ITIMER_REAL)[0] > 0, "check WATCHED_MODULES"
