# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the next start does about a major-version upgrade whose job died (nexus-3rc7t.9).

The starters, the record and the fence's refusals are in ``test_pg_major_fence.py``. The job, and so the recovery
from its death (signals, process directories, ``pg_ctl`` stand-ins with a ``#!`` line), is POSIX only: Windows is
refused the migration, and CI's Windows set does not select this file.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from nexus.daemon import service_registry as sr
from nexus.daemon.service_registry import SpawnLockBusyError, StartFencedError, pid_running, wait_for_exit
from nexus.db import pg_bundle
from nexus.db.pg_upgrade import source_check, start_fence
from nexus.db.pg_upgrade import state as st
from nexus.db.pg_upgrade.state import Phase
from tests._module_seam import setattr_in
from tests.daemon.test_pg_major_fence import ABANDONABLE, STARTERS, _phase, _registry, cfg, drive, record  # noqa: F401
from tests.db._pg_major_fakes import child

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the major-version job, and so its recovery, is POSIX only",
)


# -- abandoning a dead run ----------------------------------------------------


@pytest.fixture
def verified(monkeypatch: pytest.MonkeyPatch) -> list:
    """The 17 cluster passes its check; the list records each check."""
    seen: list = []
    monkeypatch.setattr(source_check, "verify_source", lambda _cfg, found: seen.append(found.phase))
    return seen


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


def test_the_refusal_says_why_the_run_could_not_be_abandoned(cfg: Path) -> None:
    record(cfg, Phase.COPIED)
    with pytest.raises(StartFencedError, match="bundle digest"), start_fence.pg_start(cfg):
        pytest.fail("fenced")


def test_a_missing_source_cluster_keeps_the_fence_and_the_target(cfg: Path, verified: list) -> None:
    record(cfg, Phase.COPIED)
    (cfg / "postgres" / "PG_VERSION").write_text("19\n", encoding="ascii")

    with pytest.raises(StartFencedError, match="not where it was left"), start_fence.pg_start(cfg):
        pytest.fail("fenced")

    assert (cfg / "postgres.next").is_dir() and _phase(cfg) is Phase.COPIED
    assert verified == []


# -- what the dead job left running -------------------------------------------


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


def test_the_per_test_watchdog_is_armed_for_this_file() -> None:
    """A starter that stops refusing waits for ever (tests/daemon/_watchdog.py)."""
    assert signal.getitimer(signal.ITIMER_REAL)[0] > 0, "check WATCHED_MODULES"
