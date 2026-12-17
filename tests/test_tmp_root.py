# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: test-harness
# guards: nexus-kyujr; tests/_tmp_root.py
# class: A
"""Pytest basetemp and TMPDIR on tmpfs inside a lab-run grant (nexus-kyujr).

The decision is driven with injected mount tables, free space and cgroup headroom, so no outcome depends on the box running it. The end-to-end tests run a real nested pytest (serial, xdist and a SIGKILLed one) against a directory standing in for ``/dev/shm`` (``NX_TEST_TMP_SHM_DIR``), so they run on a laptop too.
"""
from __future__ import annotations

import ast
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from structlog.testing import capture_logs

from tests import _engine_substrate as sub
from tests import _tmp_root as tr
from tests._module_seam import setattr_in

#: Skips a test that drives the tmpfs root, uid-owned dirs, mode bits, AF_UNIX sockets, signals or a shell-script
#: fake: decide_tmp_root declines the tmpfs root off Linux, so a Windows run never takes these paths, and on Windows
#: the simulated Linux renders /dev/shm with backslashes and st_uid is 0.
_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="drives the POSIX-only tmpfs root (declined off Linux)")

REPO_ROOT = Path(__file__).resolve().parents[1]

_TMPFS_MOUNTS = (
    "proc /proc proc rw 0 0\n"
    "tmpfs /dev/shm tmpfs rw,nosuid,nodev 0 0\n"
    "/dev/nvme0n1p2 / ext4 rw 0 0\n"
)
_NOEXEC_MOUNTS = "tmpfs /dev/shm tmpfs rw,nosuid,nodev,noexec 0 0\n"
_NO_TMPFS_MOUNTS = "proc /proc proc rw 0 0\n/dev/nvme0n1p2 / ext4 rw 0 0\n"
_GRANT = {"LAB_CPUS": "8"}
#: The plugin names the root after the running user.
_ROOT = f"nexus-tmp-{sub._current_uid()}"


def _roomy(_p: Path) -> int:
    return 64 * 1024**3


def _decide(**kw) -> tr.TmpDecision:
    base = dict(
        env=dict(_GRANT), system="Linux", mounts_text=_TMPFS_MOUNTS,
        free_bytes=_roomy, writable=lambda _p: True, uid=1000,
        cgroup_headroom=lambda: None,
    )
    return tr.decide_tmp_root(**{**base, **kw})


class TestDecision:
    @_POSIX_ONLY
    def test_a_linux_grant_with_room_gets_a_per_uid_root_beside_the_cluster_root(self) -> None:
        d = _decide()
        assert d.root == Path("/dev/shm/nexus-tmp-1000") and d.reason is None and not d.forced
        assert d.root != sub._tmpfs_candidate(1000)

    def test_outside_a_grant_nothing_moves(self) -> None:
        d = _decide(env={})
        assert d.root is None and "LAB_CPUS" in d.reason and not d.expected_tmpfs

    def test_a_blank_grant_variable_is_not_a_grant(self) -> None:
        assert _decide(env={"LAB_CPUS": "  "}).root is None

    def test_macos_in_a_grant_is_unchanged(self) -> None:
        d = _decide(system="Darwin")
        assert d.root is None and d.reason == "not Linux"

    def test_dev_shm_that_is_not_tmpfs_is_refused_and_warned_about(self) -> None:
        d = _decide(mounts_text=_NO_TMPFS_MOUNTS)
        assert d.root is None and "not tmpfs" in d.reason and d.expected_tmpfs

    @_POSIX_ONLY
    def test_a_noexec_dev_shm_is_refused(self) -> None:
        d = _decide(mounts_text=_NOEXEC_MOUNTS)
        assert d.root is None and "noexec" in d.reason and d.expected_tmpfs

    def test_an_unreadable_mount_table_is_refused(self, monkeypatch) -> None:
        monkeypatch.setattr(sub, "_read_mounts", lambda: None)
        d = _decide(mounts_text=None)
        assert d.root is None and "/proc/mounts" in d.reason

    @_POSIX_ONLY
    def test_an_unwritable_dev_shm_is_refused(self) -> None:
        d = _decide(writable=lambda _p: False)
        assert d.root is None and "not writable" in d.reason

    @_POSIX_ONLY
    def test_too_little_free_space_is_refused(self) -> None:
        d = _decide(free_bytes=lambda _p: 1 * 1024**3)
        assert d.root is None and "1024 MiB free" in d.reason

    @_POSIX_ONLY
    def test_low_cgroup_headroom_is_refused(self) -> None:
        d = _decide(cgroup_headroom=lambda: 2 * 1024**3)
        assert d.root is None and "cgroup memory headroom is 2048 MiB" in d.reason

    @_POSIX_ONLY
    def test_no_cgroup_limit_is_not_a_refusal(self) -> None:
        assert _decide(cgroup_headroom=lambda: None).root is not None

    @_POSIX_ONLY
    def test_the_floor_is_the_cluster_roots_floor(self) -> None:
        assert tr.MIN_FREE_BYTES == sub._TMPFS_MIN_FREE_BYTES
        assert _decide(cgroup_headroom=lambda: tr.MIN_FREE_BYTES).root is not None
        assert _decide(cgroup_headroom=lambda: tr.MIN_FREE_BYTES - 1).root is None

    def test_default_override_keeps_the_old_behaviour(self) -> None:
        d = _decide(env={**_GRANT, "NX_TEST_TMP_ROOT": "default"})
        assert d.root is None and "NX_TEST_TMP_ROOT=default" in d.reason and not d.expected_tmpfs

    def test_a_directory_override_is_forced_outside_a_grant_too(self, tmp_path) -> None:
        d = _decide(env={"NX_TEST_TMP_ROOT": str(tmp_path / "keep")})
        assert d.root == tmp_path / "keep" and d.forced

    def test_cluster_default_override_keeps_the_tempdir_for_everything(self) -> None:
        d = _decide(env={**_GRANT, "NX_TEST_PG_ROOT": "default"})
        assert d.root is None and "NX_TEST_PG_ROOT=default" in d.reason

    def test_the_seam_stands_in_for_dev_shm_on_any_platform(self, tmp_path) -> None:
        d = _decide(env={**_GRANT, "NX_TEST_TMP_SHM_DIR": str(tmp_path)}, system="Darwin", mounts_text="")
        assert d.root == tmp_path / "nexus-tmp-1000"

    @_POSIX_ONLY
    def test_the_tmpdir_leaves_room_for_a_cluster_socket_path(self) -> None:
        d = _decide(uid=123456)
        assert d.root is not None
        assert sub._socket_path_fits(d.root / ("r" + "x" * 8) / "t")

    @_POSIX_ONLY
    def test_a_root_whose_socket_paths_would_pass_sun_path_is_refused(self) -> None:
        d = _decide(uid="9" * 100)
        assert d.root is None and "sun_path" in d.reason and d.expected_tmpfs

    def test_the_seam_skips_the_sun_path_gate(self, tmp_path) -> None:
        """The seam stands in for /dev/shm on a laptop whose temp paths are long; the gate
        is for the real thing."""
        shm = tmp_path / ("s" * 120)
        shm.mkdir()
        d = _decide(env={"LAB_CPUS": "4", "NX_TEST_TMP_SHM_DIR": str(shm)})
        assert d.root is not None


class TestEnvSpellings:
    def test_the_names_the_service_fixture_spells_out_are_the_ones_set(self) -> None:
        """tests/db/_service_fixture.py cannot import these (it sits below both modules in the
        import graph), so it repeats them."""
        from tests.db import _service_fixture as fx

        assert fx.TMP_ORIG_ENV == sub._TMP_ORIG_ENV == tr.ORIG_ENV
        assert fx.TMP_SESSION_ENV == tr.SESSION_ENV


class TestRunDirs:
    @_POSIX_ONLY
    def test_layout_privacy_and_owner_record(self, tmp_path) -> None:
        run = tr.make_run_dir(tmp_path / "root")
        assert run.parent == tmp_path / "root" and run.name.startswith("r")
        assert (tmp_path / "root").stat().st_mode & 0o777 == 0o700
        assert (run / "t").is_dir() and (run / "p").is_dir()
        rec = json.loads((run / "owner.json").read_text())
        assert rec["pid"] == os.getpid()

    @_POSIX_ONLY
    def test_a_root_someone_else_owns_is_refused(self, tmp_path, monkeypatch) -> None:
        (tmp_path / "root").mkdir()
        monkeypatch.setattr(sub, "_current_uid", lambda: str(os.getuid() + 1))
        with pytest.raises(PermissionError, match="owned by uid"):
            tr.make_run_dir(tmp_path / "root")

    def test_a_root_that_is_a_symlink_is_refused(self, tmp_path) -> None:
        real = tmp_path / "real"
        real.mkdir()
        (tmp_path / "root").symlink_to(real)
        with pytest.raises(PermissionError, match="not a real directory"):
            tr.make_run_dir(tmp_path / "root")

    @_POSIX_ONLY
    def test_a_world_readable_root_is_tightened(self, tmp_path) -> None:
        root = tmp_path / "root"
        root.mkdir(mode=0o755)
        root.chmod(0o755)
        tr.make_run_dir(root)
        assert root.stat().st_mode & 0o077 == 0

    def test_a_script_that_cannot_run_fails_the_probe_and_leaves_no_dir(self, tmp_path, monkeypatch) -> None:
        def refuse(*_a, **_k):
            return subprocess.CompletedProcess([], 126)

        setattr_in(monkeypatch, tr, "subprocess.run", refuse)
        with pytest.raises(PermissionError, match="cannot run"):
            tr.make_run_dir(tmp_path / "root")
        assert list((tmp_path / "root").iterdir()) == []


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class TestSweep:
    def test_a_run_whose_controller_is_gone_is_removed_and_drained_first(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = tr.make_run_dir(root, pid=_dead_pid(), probe=False)
        (run / "p" / "stranded").write_text("x")
        seen: list[tuple[Path, bool]] = []
        removed = tr.sweep_stale_runs(root, drain=lambda p: seen.append((p, p.is_dir())))
        assert removed == [run] and not run.exists()
        assert seen == [(run / "p", True)], "the daemon reaper sees the tree BEFORE it is deleted"

    def test_a_live_controller_keeps_its_run(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = tr.make_run_dir(root, probe=False)
        assert tr.sweep_stale_runs(root) == [] and run.is_dir()

    def test_a_recycled_pid_is_a_dead_controller(self, tmp_path) -> None:
        if tr._process_start(os.getpid()) is None:
            pytest.skip("no /proc: start times are not recorded here")
        root = tmp_path / "root"
        run = tr.make_run_dir(root, probe=False)
        rec = json.loads((run / "owner.json").read_text())
        rec["starttime"] = str(int(rec["starttime"]) + 1)
        (run / "owner.json").write_text(json.dumps(rec))
        assert tr.sweep_stale_runs(root) == [run]

    def test_a_bare_dir_is_kept_until_it_is_old_enough(self, tmp_path) -> None:
        root = tmp_path / "root"
        bare = root / "rbare0000"
        bare.mkdir(parents=True)
        assert tr.sweep_stale_runs(root) == [] and bare.is_dir()
        past = time.time() - tr.BARE_MIN_AGE_S - 5
        os.utime(bare, (past, past))
        assert tr.sweep_stale_runs(root) == [bare] and not bare.exists()

    def test_only_real_r_dirs_are_touched(self, tmp_path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        other = root / "keepme"
        other.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "f").write_text("x")
        link = root / "rlink0000"
        link.symlink_to(elsewhere)
        (root / "rfile").write_text("x")
        assert tr.sweep_stale_runs(root, now=time.time() + 10 * tr.BARE_MIN_AGE_S) == []
        assert other.is_dir() and (elsewhere / "f").exists() and link.is_symlink()

    def test_a_read_only_tree_is_still_removed(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = tr.make_run_dir(root, pid=_dead_pid(), probe=False)
        locked = run / "p" / "locked"
        locked.mkdir()
        (locked / "f").write_text("x")
        locked.chmod(0o500)
        assert tr.sweep_stale_runs(root) == [run] and not run.exists()

    @staticmethod
    def _unreadable_tree(run: Path) -> None:
        """What 5588beead's shard 3 met at exit: a tmp_path a test left at 0o200
        (gc_core's Windows handler chmods to S_IWRITE), plus a 0-mode dir and a
        0-mode file inside it, and a 0-mode file in a read-only dir."""
        wonly = run / "p" / "test_the_handler_records_what_0"
        (wonly / "zero").mkdir(parents=True)
        (wonly / "zero" / "f").write_text("x")
        (wonly / "zero" / "f").chmod(0)
        (wonly / "zero").chmod(0)
        wonly.chmod(0o200)
        ro = run / "p" / "ro"
        ro.mkdir()
        (ro / "g").write_text("x")
        (ro / "g").chmod(0)
        ro.chmod(0o500)

    @_POSIX_ONLY
    def test_an_unreadable_tree_is_removed_without_raising(self, tmp_path) -> None:
        root = tmp_path / "root"
        probe_run = tr.make_run_dir(root, probe=False)
        self._unreadable_tree(probe_run)
        # Non-vacuity: a bare rmtree must hit an error whose func is not a one-path
        # remover (os.open on the POSIX fd walk, os.scandir elsewhere): the old
        # handler's func(p) raised TypeError on os.open.
        seen: list[object] = []
        shutil.rmtree(probe_run, onexc=lambda func, _p, _e: seen.append(func))
        if not seen:
            pytest.skip("this user is not refused by mode bits (root): nothing to exercise")
        assert any(f not in (os.unlink, os.rmdir) for f in seen), seen

        run = tr.make_run_dir(root, probe=False)
        self._unreadable_tree(run)
        tr._rm_tree(run)
        assert not run.exists()
        tr._rm_tree(probe_run)
        assert not probe_run.exists()

    @_POSIX_ONLY
    def test_a_tree_it_cannot_fully_remove_does_not_raise(self, tmp_path, monkeypatch) -> None:
        run = tr.make_run_dir(tmp_path / "root", probe=False)
        self._unreadable_tree(run)
        def refuse(*_a: object, **_k: object) -> None:
            raise PermissionError(1, "Operation not permitted")

        setattr_in(monkeypatch, tr, "os.chmod", refuse)
        tr._rm_tree(run)  # must return, not raise or recurse without end
        monkeypatch.undo()
        tr._rm_tree(run)
        assert not run.exists()

    def test_a_failing_drain_does_not_stop_the_removal(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = tr.make_run_dir(root, pid=_dead_pid(), probe=False)

        def boom(_p: Path) -> None:
            raise RuntimeError("ps failed")

        assert tr.sweep_stale_runs(root, drain=boom) == [run]

    @_POSIX_ONLY
    def test_a_run_dir_another_user_owns_is_never_touched(self, tmp_path, monkeypatch) -> None:
        """/dev/shm is shared: a dead-looking run dir that is not ours is left alone, drained
        by nobody and removed by nobody."""
        root = tmp_path / "root"
        run = tr.make_run_dir(root, pid=_dead_pid(), probe=False)
        drained: list[Path] = []
        monkeypatch.setattr(sub, "_current_uid", lambda: str(os.getuid() + 1))
        assert tr.sweep_stale_runs(root, drain=drained.append) == []
        assert run.is_dir() and drained == []
        monkeypatch.undo()
        assert tr.sweep_stale_runs(root) == [run], "the same dir IS swept when it is ours"

    @_POSIX_ONLY
    def test_the_conftest_drain_signals_only_daemons_under_the_stale_tree(self, tmp_path, monkeypatch) -> None:
        """The real ``_drain_stale_tmp_run`` of tests/conftest.py, with ``ps`` and the signal
        stubbed: a postmaster rooted in the stale ``p`` tree gets SIGQUIT, one outside it and
        the user's own are never signalled."""
        from tests import conftest as cf

        stale_p = tmp_path / "shm" / _ROOT / "rdead0000" / "p"
        (stale_p / "pytest-of-u" / "pytest-0" / "pgdata").mkdir(parents=True)
        procs = [
            (31, f"/opt/pg/bin/postgres -D {stale_p.resolve()}/pytest-of-u/pytest-0/pgdata -p 5433"),
            (32, f"/opt/pg/bin/postgres -D {tmp_path.resolve()}/elsewhere/pgdata -p 5434"),
            (33, "/usr/local/pgsql/bin/postgres -D /Users/dev/pgdata"),
        ]
        killed: list[tuple[int, str]] = []
        monkeypatch.setattr(cf, "_ps_all", lambda: procs)
        cf._drain_stale_tmp_run(stale_p, _kill=lambda pid, sig: killed.append((pid, sig)))
        assert killed == [(31, "QUIT")]


_HOLDER = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(fd, fcntl.LOCK_EX)
print("READY", os.readlink("/proc/self/ns/pid") if os.path.exists("/proc/self/ns/pid") else "", flush=True)
sys.stdin.read()
"""

_TRY_LOCK = """
import fcntl, os, sys
fd = os.open(sys.argv[1], os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(1)
"""

#: Set to 1 where a skip of the cross-namespace test must be a failure (qwent's WSL
#: allows unprivileged user namespaces; chas's AppArmor does not, so there it skips).
REQUIRE_PIDNS_ENV = "NX_REQUIRE_PIDNS"

needs_flock = pytest.mark.skipif(tr.fcntl is None, reason="no fcntl (Windows): the pid rule is the only rule")


@contextlib.contextmanager
def _holding(lock: Path, *, wrap: tuple[str, ...] = ()):
    """A real child process that holds ``flock(LOCK_EX)`` on *lock* until the block ends
    (and on exit of the block, the child is gone and the lock with it). Yields the
    child's PID-namespace id, or None where there is no procfs. If the child never says
    READY (an *wrap* such as ``unshare`` was refused) the block is not entered: the
    ``RuntimeError`` carries what the child printed on stderr."""
    child = subprocess.Popen(
        [*wrap, sys.executable, "-c", _HOLDER, str(lock)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        line = child.stdout.readline()
        if not line.startswith("READY"):
            child.wait(timeout=30)
            raise RuntimeError(child.stderr.read().strip() or f"exit {child.returncode}")
        parts = line.split()
        yield parts[1] if len(parts) > 1 else None
    finally:
        with contextlib.suppress(OSError):
            child.stdin.close()
        child.wait(timeout=30)
        child.stdout.close()
        child.stderr.close()


def _lock_dir(root: Path, *, pid: int) -> Path:
    """A run dir in the shape of today's controller as far as the sweep can tell: an
    owner record naming *pid* and an ``owner.lock`` file for a holder to lock."""
    run = tr.make_run_dir(root, pid=pid, probe=False)
    (run / "owner.lock").touch()
    return run


@needs_flock
class TestOwnerLock:
    """nexus-fuz9t: liveness of a run dir that carries ``owner.lock`` is the flock, not the pid
    (a reaper in another PID namespace sees every sibling's controller pid as dead)."""

    def test_a_held_lock_keeps_the_run_though_its_pid_is_dead(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = _lock_dir(root, pid=_dead_pid())
        (run / "p" / "live").write_text("x")
        with _holding(run / "owner.lock"):
            drained: list[Path] = []
            assert tr.sweep_stale_runs(root, drain=drained.append) == []
            assert run.is_dir() and (run / "p" / "live").exists() and drained == []

    def test_the_same_run_goes_when_the_holder_exits_though_its_pid_is_live(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = _lock_dir(root, pid=os.getpid())  # a live pid: only the lock can condemn it
        with _holding(run / "owner.lock"):
            assert tr.sweep_stale_runs(root) == []
        drained: list[tuple[Path, bool]] = []
        removed = tr.sweep_stale_runs(root, drain=lambda p: drained.append((p, p.is_dir())))
        assert removed == [run] and not run.exists()
        assert drained == [(run / "p", True)], "drained before it is deleted, as for a pid-dead dir"

    def test_a_free_lock_is_a_dead_owner_even_with_no_owner_record(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = tr.make_run_dir(root, probe=False)
        (run / "owner.json").unlink()
        (run / "owner.lock").touch()  # fresh mtime: the bare-dir age rule would keep it
        assert tr.sweep_stale_runs(root) == [run]

    def test_a_lock_that_cannot_be_tried_keeps_the_run(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = tr.make_run_dir(root, pid=_dead_pid(), probe=False)
        (run / "owner.lock").symlink_to(tmp_path)  # O_NOFOLLOW refuses: not ours to judge
        assert tr.sweep_stale_runs(root) == [] and run.is_dir()

    def test_a_run_with_no_lock_follows_the_pid_rule_both_ways(self, tmp_path) -> None:
        """What a controller of an older tree left: no owner.lock, so a live pid keeps it and
        a dead one does not."""
        root = tmp_path / "root"
        live = tr.make_run_dir(root, probe=False)
        dead = tr.make_run_dir(root, pid=_dead_pid(), probe=False)
        assert not (live / "owner.lock").exists() and not (dead / "owner.lock").exists()
        assert tr.sweep_stale_runs(root) == [dead]
        assert live.is_dir() and not dead.exists()

    def test_the_controllers_run_dir_holds_a_lock_a_second_process_cannot_take(self, tmp_path) -> None:
        run, fd = tr.make_owned_run_dir(tmp_path / "root", probe=False)
        try:
            assert fd is not None and (run / "owner.lock").is_file()
            assert json.loads((run / "owner.json").read_text())["controller_pid"] == os.getpid()
            blocked = subprocess.run([sys.executable, "-c", _TRY_LOCK, str(run / "owner.lock")], check=False)
            assert blocked.returncode == 1, "the lock must be held while the controller lives"
            assert tr.sweep_stale_runs(tmp_path / "root") == [] and run.is_dir()
            assert not list(run.glob("owner.lock.tmp")), "the temporary name is gone once the lock is in place"
        finally:
            tr.release_owner_lock(fd)
        free = subprocess.run([sys.executable, "-c", _TRY_LOCK, str(run / "owner.lock")], check=False)
        assert free.returncode == 0, "closing the descriptor drops the lock"

    def test_the_lock_is_not_inherited_by_a_child_the_controller_execs(self, tmp_path) -> None:
        """An xdist worker is exec'd from the controller; if it held the lock, a controller that
        died would still look alive for as long as any worker did."""
        run, fd = tr.make_owned_run_dir(tmp_path / "root", probe=False)
        try:
            assert os.get_inheritable(fd) is False
            survivor = subprocess.Popen(
                [sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
        finally:
            tr.release_owner_lock(fd)  # the controller "dies" while its child lives on
        try:
            assert tr.sweep_stale_runs(tmp_path / "root") == [run]
        finally:
            survivor.stdin.close()
            survivor.wait(timeout=30)

    def test_the_plugin_holds_the_lock_until_it_has_removed_the_run_dir(self, tmp_path) -> None:
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        run = plug.run
        assert run is not None and plug._owner_fd is not None
        blocked = subprocess.run([sys.executable, "-c", _TRY_LOCK, str(run / "owner.lock")], check=False)
        assert blocked.returncode == 1
        plug.pytest_unconfigure(_config())
        assert not run.exists() and plug._owner_fd is None

    def test_a_run_in_another_pid_namespace_is_not_swept(self, tmp_path) -> None:
        """The incident, for real: lab-run #88 put each job in its own PID namespace, and a
        reaper outside it saw every sibling's controller pid as dead. The holder here runs
        under ``unshare --pid`` (its pid, as the sweeper would have recorded it, means nothing
        out here), and the sweep must still leave the run alone. ``unshare`` is refused where
        unprivileged user namespaces are (chas: AppArmor); that skips, unless
        ``NX_REQUIRE_PIDNS=1``, which makes the refusal a failure so a lab-run on a host that
        allows it (qwent's WSL) can prove the test ran."""
        if shutil.which("unshare") is None:
            if os.environ.get(REQUIRE_PIDNS_ENV) == "1":
                pytest.fail("NX_REQUIRE_PIDNS=1 but unshare is not installed")
            pytest.skip("unshare is not installed")
        root = tmp_path / "root"
        run = _lock_dir(root, pid=_dead_pid())
        wrap = ("unshare", "--user", "--map-root-user", "--pid", "--fork", "--mount-proc")
        try:
            holder = _holding(run / "owner.lock", wrap=wrap)
            ns = holder.__enter__()
        except RuntimeError as exc:
            if os.environ.get(REQUIRE_PIDNS_ENV) == "1":
                pytest.fail(f"NX_REQUIRE_PIDNS=1 but unshare refused: {exc}")
            pytest.skip(f"unshare refused: {exc}")
        try:
            if ns is not None:
                ours = os.readlink("/proc/self/ns/pid")
                assert ns != ours, "the holder must be in a PID namespace of its own"
            assert tr.sweep_stale_runs(root) == [] and run.is_dir()
        finally:
            holder.__exit__(None, None, None)
        assert tr.sweep_stale_runs(root) == [run], "gone with its holder"


@needs_flock
class TestLockIsHeldBeforeItIsPublished:
    def test_owner_lock_is_flocked_when_it_is_renamed_into_place(self, tmp_path, monkeypatch) -> None:
        """A sweeper that sees ``owner.lock`` must see it held. Renaming first and locking after
        leaves a window where it reads a free lock and removes a live controller's tree."""
        seen: list[bool] = []
        real = os.replace

        def spy(src, dst, *args, **kwargs):
            if str(dst).endswith("owner.lock"):
                fd = os.open(src, os.O_RDONLY)
                try:
                    tr.fcntl.flock(fd, tr.fcntl.LOCK_EX | tr.fcntl.LOCK_NB)
                except BlockingIOError:
                    seen.append(True)
                else:
                    seen.append(False)
                finally:
                    os.close(fd)
            return real(src, dst, *args, **kwargs)

        setattr_in(monkeypatch, tr, "os.replace", spy)
        _run, fd = tr.make_owned_run_dir(tmp_path / "root", probe=False)
        tr.release_owner_lock(fd)
        assert seen == [True], f"owner.lock was renamed into place {len(seen)} time(s), held at each: {seen}"


#: ``_owner_is_live`` as it was before nexus-fuz9t (509df9541), copied verbatim: what a sweeper of
#: an older tree, run on the same host over the same per-uid root, decides about a run dir.
def _pre_fuz9t_owner_is_live(rec: dict) -> bool:
    pid = rec.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass  # alive, someone else's: treat as live (the safe direction)
    except (OSError, OverflowError):
        return False
    recorded = rec.get("starttime")
    now = tr._process_start(pid)
    return recorded is None or now is None or recorded == now


class TestOlderTreesLeaveANewRunDirAlone:
    """nexus-fuz9t: a tree from before the flock fix still judges a run dir by the pid in ``owner.json``, and
    across a PID namespace that pid reads as dead. The record therefore shows such a reader a pid that is
    alive in every namespace, and keeps the real controller under its own keys."""

    def _record(self, tmp_path, controller_pid: int, *, legacy: bool) -> dict:
        run = tmp_path / "run"
        run.mkdir()
        tr._write_owner_record(run, controller_pid, legacy=legacy)
        return json.loads((run / "owner.json").read_text())

    @pytest.mark.skipif(os.name == "nt", reason="positive control of the frozen pre-fuz9t probe, os.kill(pid, 0): no probe on Windows")
    def test_the_older_rule_condemns_a_dead_controllers_old_shaped_record(self, tmp_path) -> None:
        rec = self._record(tmp_path, _dead_pid(), legacy=True)
        assert _pre_fuz9t_owner_is_live(rec) is False

    @_POSIX_ONLY
    def test_the_older_rule_reads_a_new_record_live_whoever_the_controller_is(self, tmp_path) -> None:
        rec = self._record(tmp_path, _dead_pid(), legacy=False)
        assert _pre_fuz9t_owner_is_live(rec) is True, "an older sweeper keeps the dir, wherever it runs"
        assert tr._owner_is_live(rec) is False, "and this tree's no-lock rule still reads the real controller"

    def test_the_real_controller_is_what_this_trees_pid_rule_reads(self, tmp_path) -> None:
        assert tr._owner_is_live(self._record(tmp_path, os.getpid(), legacy=False)) is True
        assert tr._owner_is_live({"pid": os.getpid(), "starttime": None}) is True, "an older tree's shape still reads"

    @_POSIX_ONLY
    def test_a_free_lock_dir_goes_although_its_record_shows_a_live_pid(self, tmp_path) -> None:
        """The sweep never asks the record for a dir that carries a lock: the lock decides."""
        root = tmp_path / "root"
        run, fd = tr.make_owned_run_dir(root, probe=False)
        assert json.loads((run / "owner.json").read_text())["pid"] == 1
        tr.release_owner_lock(fd)  # the controller exits
        assert tr.sweep_stale_runs(root) == [run]

    @needs_flock
    def test_a_held_lock_keeps_the_dir_although_the_controller_pid_is_dead(self, tmp_path) -> None:
        root = tmp_path / "root"
        run, fd = tr.make_owned_run_dir(root, probe=False)
        try:
            tr._write_owner_record(run, _dead_pid())  # the record names a dead controller; the lock says live
            assert tr.sweep_stale_runs(root) == [] and run.is_dir()
        finally:
            tr.release_owner_lock(fd)

    def test_an_owner_lock_tmp_left_by_a_killed_controller_goes_with_its_bare_dir(self, tmp_path) -> None:
        """Killed between creating the lock and renaming it in: no ``owner.lock``, no ``owner.json``,
        so the run dir is a bare one and the age rule removes it, the leftover with it."""
        root = tmp_path / "root"
        run = root / "rbare1111"
        run.mkdir(parents=True)
        (run / "owner.lock.tmp").touch()
        assert tr.sweep_stale_runs(root) == [] and run.is_dir(), "young: left alone"
        past = time.time() - tr.BARE_MIN_AGE_S - 5
        os.utime(run, (past, past))
        assert tr.sweep_stale_runs(root) == [run] and not run.exists()


@needs_flock
class TestLongKeptIsReported:
    def _events(self, logs) -> list[dict]:
        return [e for e in logs if e.get("event") == "nexus_test_tmp.kept_long"]

    def test_a_run_whose_lock_is_held_for_hours_is_logged_and_kept(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = _lock_dir(root, pid=_dead_pid())
        old = time.time() - tr.LONG_KEPT_AGE_S - 60
        os.utime(run, (old, old))
        with _holding(run / "owner.lock"), capture_logs() as logs:
            assert tr.sweep_stale_runs(root) == []
        (event,) = self._events(logs)
        assert event["path"] == str(run) and event["state"] == "live" and event["bead"] == "nexus-fuz9t"
        assert run.is_dir(), "report only: a run is never reaped on age"

    def test_a_run_held_for_minutes_is_not_logged(self, tmp_path) -> None:
        root = tmp_path / "root"
        run = _lock_dir(root, pid=_dead_pid())
        with _holding(run / "owner.lock"), capture_logs() as logs:
            tr.sweep_stale_runs(root)
        assert self._events(logs) == []


def _plugin(tmp_path, env=None, **decide_kw) -> tuple[tr.TmpRootPlugin, dict]:
    shm = tmp_path / "shm"
    shm.mkdir(exist_ok=True)
    env = {"LAB_CPUS": "4", "NX_TEST_TMP_SHM_DIR": str(shm), "TMPDIR": "/orig/tmp"} if env is None else env
    plug = tr.TmpRootPlugin(
        env=env,
        decide=lambda env: tr.decide_tmp_root(
            env=env, free_bytes=_roomy, cgroup_headroom=lambda: None, **decide_kw),
    )
    return plug, env


def _config(basetemp=None, worker=False, factory_basetemp=None) -> SimpleNamespace:
    """*factory_basetemp* stands in for the basetemp pytest's tmp_path factory made (the
    controller's own); None is a run whose controller never made one."""
    cfg = SimpleNamespace(
        option=SimpleNamespace(basetemp=basetemp),
        _tmp_path_factory=SimpleNamespace(_basetemp=factory_basetemp),
    )
    if worker:
        cfg.workerinput = {}
    return cfg


class TestPlugin:
    @_POSIX_ONLY
    def test_the_decision_points_both_pytest_and_tempfile_into_the_run_dir(self, tmp_path) -> None:
        plug, env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        run = plug.run
        assert run is not None and run.parent == tmp_path / "shm" / _ROOT
        assert env["TMPDIR"] == str(run / "t")
        assert env["PYTEST_DEBUG_TEMPROOT"] == str(run / "p")
        assert env[sub._TMP_ORIG_ENV] == "/orig/tmp"
        assert env[tr.SESSION_ENV] == f"tmpfs={run}"

    def test_the_original_tempdir_is_recorded_for_the_boot_slots_and_the_sweep(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv(sub._TMP_ORIG_ENV, "/orig/tmp")
        assert sub._original_tempdir() == Path("/orig/tmp")
        assert sub.substrate_pg_roots(env={}, system="Darwin", short_dir=tmp_path / "s") == [Path("/orig/tmp")]
        monkeypatch.delenv(sub._TMP_ORIG_ENV)
        assert sub._original_tempdir() == Path(tempfile.gettempdir())

    def test_a_worker_imported_after_the_switch_still_keeps_its_boot_slots_on_the_original_tempdir(self, tmp_path) -> None:
        """An xdist worker imports the substrate with TMPDIR already moved; its boot-slot
        directory must still be the one every other run on the box uses."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("NX_TEST_TMP")}
        env.update(TMPDIR=str(tmp_path / "moved"), NX_TEST_TMP_ORIG=str(tmp_path / "orig"), PYTHONPATH=str(REPO_ROOT))
        out = subprocess.run(
            [sys.executable, "-c", "import tests._engine_substrate as s; print(s._BOOT_SEMAPHORE_DIR.parent)"],
            env=env, capture_output=True, text=True, check=True, cwd=REPO_ROOT,
        ).stdout.strip()
        assert out == str(tmp_path / "orig")

    @_POSIX_ONLY
    def test_a_given_basetemp_is_left_alone(self, tmp_path) -> None:
        plug, env = _plugin(tmp_path)
        plug.pytest_configure(_config(basetemp=str(tmp_path / "mine")))
        assert "PYTEST_DEBUG_TEMPROOT" not in env and env["TMPDIR"].startswith(str(tmp_path / "shm"))
        assert "--basetemp" in plug.summary_line()

    def test_a_worker_and_a_nested_run_do_not_decide(self, tmp_path) -> None:
        plug, env = _plugin(tmp_path)
        plug.pytest_configure(_config(worker=True))
        assert not plug.decided and tr.SESSION_ENV not in env
        env[tr.SESSION_ENV] = "disk=inherited"
        plug.pytest_configure(_config())
        assert not plug.decided and env["TMPDIR"] == "/orig/tmp" and plug.summary_line() is None

    @_POSIX_ONLY
    def test_the_end_of_the_run_removes_the_run_and_puts_the_environment_back(self, tmp_path) -> None:
        plug, env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        run = plug.run
        (run / "p" / "pytest-of-x").mkdir()
        (run / "p" / "pytest-of-x" / "blob").write_bytes(b"0" * 3 * 1024**2)
        assert "3 MiB at the end of the run" in plug.summary_line()
        assert run.is_dir(), "the summary-time report plugins still write into the basetemp"
        plug.pytest_unconfigure(_config())
        assert not run.exists() and list((tmp_path / "shm" / _ROOT).iterdir()) == []
        assert env["TMPDIR"] == "/orig/tmp" and "PYTEST_DEBUG_TEMPROOT" not in env
        assert tr.SESSION_ENV not in env and sub._TMP_ORIG_ENV not in env

    @_POSIX_ONLY
    def test_the_summary_line_names_the_root_the_size_and_the_report_home(self, tmp_path) -> None:
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        line = plug.summary_line()
        assert f"basetemp and TMPDIR on tmpfs {plug.run}" in line and "removed at exit" in line
        assert str(Path("/orig/tmp") / f"nexus-test-reports-{sub._current_uid()}" / plug.run.name) in line

    @_POSIX_ONLY
    def test_nx_reports_are_copied_to_disk_before_the_basetemp_goes(self, tmp_path) -> None:
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        bt = plug.run / "p" / "pytest-of-u" / "pytest-0"
        (bt / "popen-gw0").mkdir(parents=True)
        (bt / "nx-ddl-report.json").write_text('{"a": 1}')
        (bt / "nx-storage-touch-report.json").write_text("{}")
        (bt / "popen-gw0" / "nx-ddl-worker-1.json").write_text("{}")  # intermediate: merged by the controller
        (bt / "test_x0").mkdir()
        (bt / "test_x0" / "nx-not-a-report.json").write_text("{}")
        orig = tmp_path / "orig"
        orig.mkdir()
        plug._orig_tempdir = orig
        plug.pytest_unconfigure(_config(factory_basetemp=bt))
        home = orig / f"nexus-test-reports-{sub._current_uid()}" / plug.run.name
        assert sorted(f.name for f in home.iterdir()) == ["nx-ddl-report.json", "nx-storage-touch-report.json"]
        assert (home / "nx-ddl-report.json").read_text() == '{"a": 1}'
        assert not plug.run.exists()

    @_POSIX_ONLY
    def test_a_nested_runs_reports_never_overwrite_the_controllers(self, tmp_path) -> None:
        """A nested pytest inherits PYTEST_DEBUG_TEMPROOT and gets the next numbered
        basetemp; its reports have the same names (nexus-kyujr)."""
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        user = plug.run / "p" / "pytest-of-u"
        (user / "pytest-0").mkdir(parents=True)
        (user / "pytest-1").mkdir()
        (user / "pytest-0" / "nx-storage-touch-report.json").write_text("controller")
        (user / "pytest-1" / "nx-storage-touch-report.json").write_text("nested")
        (user / "pytest-1" / "nx-only-nested.json").write_text("nested")
        orig = tmp_path / "orig"
        orig.mkdir()
        plug._orig_tempdir = orig
        plug.pytest_unconfigure(_config(factory_basetemp=user / "pytest-0"))
        home = orig / f"nexus-test-reports-{sub._current_uid()}" / plug.run.name
        assert sorted(f.name for f in home.iterdir()) == ["nx-storage-touch-report.json"]
        assert (home / "nx-storage-touch-report.json").read_text() == "controller"

    @_POSIX_ONLY
    def test_a_controller_without_a_basetemp_harvests_nothing(self, tmp_path) -> None:
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        nested = plug.run / "p" / "pytest-of-u" / "pytest-1"
        nested.mkdir(parents=True)
        (nested / "nx-r.json").write_text("nested")
        orig = tmp_path / "orig"
        orig.mkdir()
        plug._orig_tempdir = orig
        plug.pytest_unconfigure(_config(factory_basetemp=None))
        assert list(orig.iterdir()) == []

    @_POSIX_ONLY
    def test_reports_are_harvested_when_the_run_root_has_a_symlinked_component(self, tmp_path) -> None:
        """pytest's tmp_path factory hands back a RESOLVED basetemp; the run dir is the
        path the plugin built from the root it was given. With a symlink in that path
        (macOS ``/tmp``, a tmpfs reached through a link) comparing the two unresolved
        dropped every report without a word (nexus-g2f0p)."""
        real = tmp_path / "real-shm"
        real.mkdir()
        link = tmp_path / "shm"
        link.symlink_to(real, target_is_directory=True)
        plug, _env = _plugin(tmp_path)  # NX_TEST_TMP_SHM_DIR is tmp_path/"shm", the link
        plug.pytest_configure(_config())
        assert plug.run is not None and plug.run.is_relative_to(link) and not plug.run.is_relative_to(real)
        user = plug.run / "p" / "pytest-of-u"
        (user / "pytest-0").mkdir(parents=True)
        (user / "pytest-0" / "nx-ddl-report.json").write_text('{"a": 1}')
        orig = tmp_path / "orig"
        orig.mkdir()
        plug._orig_tempdir = orig
        resolved_bt = (user / "pytest-0").resolve()
        assert resolved_bt != user / "pytest-0"  # the fixture is a real symlinked layout
        plug.pytest_unconfigure(_config(factory_basetemp=resolved_bt))
        home = orig / f"nexus-test-reports-{sub._current_uid()}" / plug.run.name
        assert [f.name for f in home.iterdir()] == ["nx-ddl-report.json"]

    @_POSIX_ONLY
    def test_the_harvest_reads_the_basetemp_pytest_itself_hands_out(
        self, tmp_path, request, tmp_path_factory,
    ) -> None:
        """Every other harvest test stands a SimpleNamespace in for the config. The plugin
        reads ``config._tmp_path_factory._basetemp``, a private attribute: this one runs the
        real hook against the real config so a pytest that renames it fails here, not by
        silently harvesting nothing (nexus-g2f0p)."""
        real_bt = tmp_path_factory.getbasetemp()
        assert request.config._tmp_path_factory._basetemp == real_bt
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        plug.pytest_unconfigure(request.config)
        assert plug._basetemp == real_bt
        assert real_bt.is_dir()  # the plugin only read it; the run dir it removed is its own

    @_POSIX_ONLY
    def test_only_the_newest_three_report_runs_are_kept(self, tmp_path) -> None:
        orig = tmp_path / "orig"
        homes = []
        for i in range(5):
            plug, _env = _plugin(tmp_path)
            plug.pytest_configure(_config())
            bt = plug.run / "p" / "pytest-of-u" / "pytest-0"
            bt.mkdir(parents=True)
            (bt / "nx-r.json").write_text(str(i))
            orig.mkdir(exist_ok=True)
            plug._orig_tempdir = orig
            plug.pytest_unconfigure(_config(factory_basetemp=bt))
            home = plug._report_home()
            os.utime(home, (1_000_000 + i, 1_000_000 + i))
            homes.append(home)
        assert [h.exists() for h in homes] == [False, False, True, True, True]

    def test_a_run_with_no_reports_makes_no_report_dir(self, tmp_path) -> None:
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        orig = tmp_path / "orig"
        orig.mkdir()
        plug._orig_tempdir = orig
        plug.pytest_unconfigure(_config())
        assert list(orig.iterdir()) == []

    def test_a_forced_root_is_kept_and_never_swept(self, tmp_path) -> None:
        keep = tmp_path / "keep"
        plug, env = _plugin(tmp_path, env={"NX_TEST_TMP_ROOT": str(keep), "TMPDIR": "/orig/tmp"})
        plug.pytest_configure(_config())
        (keep / "p" / "failed-test-dir").mkdir()
        plug.pytest_unconfigure(_config())
        assert (keep / "p" / "failed-test-dir").is_dir()
        assert env["TMPDIR"] == str(keep / "t") and "forced by NX_TEST_TMP_ROOT" in plug.summary_line()

    @_POSIX_ONLY
    def test_the_start_sweeps_a_crashed_runs_directory(self, tmp_path) -> None:
        root = tmp_path / "shm" / _ROOT
        stale = tr.make_run_dir(root, pid=_dead_pid(), probe=False)
        drained: list[Path] = []
        plug, _env = _plugin(tmp_path)
        plug._drain = drained.append
        plug.pytest_configure(_config())
        assert not stale.exists() and drained == [stale / "p"] and plug.run.is_dir()

    def test_a_refusal_stays_on_disk_says_why_and_warns_in_a_grant(self, tmp_path) -> None:
        plug, env = _plugin(tmp_path, mounts_text=_NO_TMPFS_MOUNTS, system="Linux", env={
            "LAB_CPUS": "4", "TMPDIR": "/orig/tmp"})
        with pytest.warns(UserWarning, match="not putting basetemp and TMPDIR on tmpfs"):
            plug.pytest_configure(_config())
        assert env["TMPDIR"] == "/orig/tmp" and env[tr.SESSION_ENV].startswith("disk=")
        assert "on disk" in plug.summary_line() and "not tmpfs" in plug.summary_line()

    def test_outside_a_grant_is_quiet_and_unchanged(self, tmp_path, recwarn) -> None:
        plug, env = _plugin(tmp_path, env={"TMPDIR": "/orig/tmp"})
        plug.pytest_configure(_config())
        assert not recwarn.list and env["TMPDIR"] == "/orig/tmp"
        assert "lab-run grant" in plug.summary_line()

    def test_a_decision_that_raises_falls_back_to_disk(self, tmp_path) -> None:
        def boom(env):
            raise RuntimeError("no")

        plug = tr.TmpRootPlugin(env={"TMPDIR": "/orig/tmp"}, decide=boom)
        with pytest.warns(UserWarning, match="could not decide"):
            plug.pytest_configure(_config())
        assert plug.run is None and plug.decided

    def test_the_real_conftest_registers_the_plugin_before_anything_else_in_configure(self) -> None:
        src = (REPO_ROOT / "tests" / "conftest.py").read_text()
        reg = src.index('register(TmpRootPlugin(drain=_drain_stale_tmp_run), "nexus-tmp-root")')
        assert reg < src.index("_clamp_xdist_workers(config)\n    _begin_pg_root_session(config)")


def _run_tree(tmp_path) -> Path:
    """A run dir shaped like a finished xdist run that had two failing tests, one passing test
    and one engine."""
    run = tr.make_run_dir(tmp_path / "shm" / _ROOT, probe=False)
    (run / "t" / "nexus-svc-log-abc").mkdir()
    (run / "t" / "nexus-svc-log-abc" / "engine.log").write_text("engine boom\n")
    (run / "t" / "unrelated-scratch").mkdir()
    bt = run / "p" / "pytest-of-u" / "pytest-0"
    for rel, body in (
        ("popen-gw0/test_failing_1_2_0", "param evidence"),
        ("popen-gw1/test_other_failure0", "worker evidence"),
        ("popen-gw1/test_passing0", "must not be copied"),
        ("test_serial_failure0", "controller evidence"),
    ):
        (bt / rel).mkdir(parents=True)
        (bt / rel / "data.txt").write_text(body)
    (run / "p" / "pytest-of-u" / "pytest-current").symlink_to(bt)
    return run


_FAILED = [
    "tests/test_x.py::TestA::test_failing[1-2]",
    "tests/test_y.py::test_other_failure",
    "tests/test_z.py::test_serial_failure",
]


_ENV_SETTERS = frozenset({"setdefault", "setenv", "putenv"})


def _tmpdir_override_sites(source: str) -> list[tuple[str, int]]:
    """``(enclosing scope, line)`` of every place *source* WRITES a ``TMPDIR`` into an
    environment mapping, whatever the spelling: a dict literal key (``{**os.environ,
    "TMPDIR": x}``), ``env["TMPDIR"] = x``, a ``TMPDIR=x`` keyword (``env.update(...)``,
    ``dict(...)``), ``setdefault``/``setenv``/``putenv`` with ``"TMPDIR"`` first, and a
    ``"TMPDIR=..."`` string (an argv-style assignment). Reads (``os.environ["TMPDIR"]``,
    ``.get("TMPDIR")``) and the word inside a docstring or a comment are not sites.
    Blind to a key held in a variable; every site found has to be justified below."""
    def is_name(n: ast.AST) -> bool:
        return isinstance(n, ast.Constant) and n.value == "TMPDIR"

    def is_assignment_str(n: ast.AST) -> bool:
        if not (isinstance(n, ast.Constant) and isinstance(n.value, str)):
            return False
        name, eq, _value = n.value.partition("=")
        return bool(eq) and name == "TMPDIR"

    found: list[tuple[str, int]] = []

    def visit(node: ast.AST, scope: tuple[str, ...]) -> None:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = (*scope, node.name)
        hit = False
        if isinstance(node, ast.Dict):
            hit = any(k is not None and is_name(k) for k in node.keys)
        elif isinstance(node, ast.Call):
            fn = node.func
            hit = any(kw.arg == "TMPDIR" for kw in node.keywords) or (
                isinstance(fn, ast.Attribute) and fn.attr in _ENV_SETTERS and bool(node.args) and is_name(node.args[0])
            )
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            hit = any(isinstance(t, ast.Subscript) and is_name(t.slice) for t in targets)
        elif is_assignment_str(node):
            hit = True
        if hit:
            found.append((".".join(scope) or "<module>", node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(ast.parse(source), ())
    return found


_FROM_SCRATCH = "env built from scratch (never os.environ), so NX_TEST_TMP_ORIG cannot be in it"
_IN_PROCESS = "an in-process env mapping or monkeypatch; no child process is spawned with it"
_NOT_NEXUS_TEST_CODE = (
    "the child is a shell or python tool that never imports tests.* nor runs tests/conftest.py, "
    "the only readers of NX_TEST_TMP_ORIG"
)


def _unexplained_tmpdir_message(unexplained: dict[str, int]) -> str:
    """The failure for TMPDIR overrides that neither use the helper nor carry an exempt entry: where each one
    is, the fix (the helper), and, only when the child cannot run nexus test code, the exact ledger line."""
    sites = "\n".join(f"  {k.split('::')[0]}:{line} ({k.split('::', 1)[1]})" for k, line in sorted(unexplained.items()))
    lines = "\n".join(f'    "{k}": "<why the child needs no ORIG_ENV drop>",' for k in sorted(unexplained))
    return (
        "a TMPDIR override outside tests._tmp_root.child_env_with_tmpdir, with no _TMPDIR_OVERRIDE_EXEMPT entry:\n"
        f"{sites}\n"
        "Fix (almost always): build the child's environment with the helper, e.g.\n"
        "    env = child_env_with_tmpdir(os.environ, tmp_path)   # from tests._tmp_root\n"
        "Only if the child never runs nexus test code (a bash runner, a stub CLI), add to _TMPDIR_OVERRIDE_EXEMPT "
        "in tests/test_tmp_root.py, with the real reason:\n"
        f"{lines}"
    )


#: Every place under ``tests/`` that writes a ``TMPDIR`` into an environment mapping and
#: does NOT go through :func:`tests._tmp_root.child_env_with_tmpdir`, with the reason it
#: is safe. A new site is a failure until it uses the helper or is added here with a
#: reason; an entry that no longer matches a site is a failure too, so the list cannot rot.
_TMPDIR_OVERRIDE_EXEMPT: dict[str, str] = {
    # RDR-260: shell text in the guard's case table (`TMPDIR=<primary>/sub; D=$(mktemp -d); ...`), read by the guard as a command; no child gets this env.
    "tests/_git_target_cases.py::<module>": "a case-table command string, not an environment",
    "tests/e2e/lib/setup_journey.py::sandbox_env": _FROM_SCRATCH,
    # nexus-sby49.12: a scratch TMPDIR for the settings notice's once-per-session mark, in a literal env; the child is a hook entry.
    "tests/e2e/hook-cli-skew/drive.py::main": _FROM_SCRATCH + " (the hook-skew driver's per-entry env)",
    "tests/hooks/test_hook_launcher_cwd.py::_run": _FROM_SCRATCH + " (PATH, HOME and the two CLAUDE_ variables only)",
    # nexus-igea9: the push-gate tests run scripts/git-push-develop.sh over a fixture repository; the gate's stub pytest runs in a
    # fixture tree with no tests/conftest.py, so neither imports tests.* (the only readers of NX_TEST_TMP_ORIG).
    "tests/scripts/test_git_push_develop_sh_checks.py::_push": _NOT_NEXUS_TEST_CODE + " (git-push-develop.sh over a fixture repo)",
    "tests/scripts/test_git_push_develop_sh_checks.py::test_a_temp_directory_that_cannot_be_made_is_a_gate_error":
        _NOT_NEXUS_TEST_CODE + " (a deliberately unusable TMPDIR for the push script's mktemp; no child runs nexus test code)",
    "tests/prose_edit/conftest.py::prose": _NOT_NEXUS_TEST_CODE + " (prose-edit scripts and the nx CLI)",
    # nexus-scmcs.3: the child is the bash acceptance runner (run-scenario.sh) or local_engine.bash's env -i
    # wrapper, with a stub claude and nx; neither imports tests.* nor runs tests/conftest.py.
    "tests/prose_edit/test_local_engine.py::Box.env": _NOT_NEXUS_TEST_CODE + " (local_engine.bash, stub nx)",
    "tests/prose_edit/test_markup_standin_runner.py::_run": _NOT_NEXUS_TEST_CODE + " (run-scenario.sh, stub claude)",
    "tests/prose_edit/test_markup_standin_runner.py::test_an_interpreter_without_mcp_stops_the_run_before_any_session_and_names_the_variable":
        _NOT_NEXUS_TEST_CODE + " (run-scenario.sh, stub claude)",
    "tests/prose_edit/test_markup_standin_runner.py::test_the_default_interpreter_is_checked_too":
        _NOT_NEXUS_TEST_CODE + " (run-scenario.sh, stub claude)",
    "tests/prose_edit/test_markup_standin_runner.py::test_a_session_run_through_run_scenario_with_the_switch_leaves_its_app_marker":
        _NOT_NEXUS_TEST_CODE + " (run-scenario.sh, stub claude)",
    "tests/prose_edit/test_allow_rule_setup.py::_symlinked_tmp":
        _NOT_NEXUS_TEST_CODE,
    "tests/prose_edit/test_brief_review.py::test_tmpdir_refuses_a_location_inside_the_repository_and_leaves_nothing":
        _NOT_NEXUS_TEST_CODE,
    "tests/prose_edit/test_fix_round5.py::test_each_runner_refuses_while_another_runner_holds_the_lock_before_it_writes_anything":
        _NOT_NEXUS_TEST_CODE,
    "tests/prose_edit/test_fix_round5.py::test_run_review_refuses_an_unknown_scenario_before_anything_runs":
        _NOT_NEXUS_TEST_CODE,
    "tests/prose_edit/test_fix_round7.py::test_the_readme_says_scenario_b_needs_a_and_the_runner_refuses_it_alone":
        _NOT_NEXUS_TEST_CODE,
    "tests/prose_edit/test_memory.py::test_user_level_records_lock_across_repos_in_a_per_user_directory":
        _NOT_NEXUS_TEST_CODE,
    "tests/scripts/test_container_io_sampler.py::_env": _NOT_NEXUS_TEST_CODE + " (a bash sampler script)",
    "tests/scripts/test_container_io_sampler.py::test_the_state_directory_goes_on_shared_memory_when_it_is_writable":
        _FROM_SCRATCH + " (_pick_state_base passes only PATH and its keywords)",
    "tests/test_engine_substrate_pg_root.py::TestDiskDecisionStaysOffTheRunsTmpfs.moved_tmpdir":
        _IN_PROCESS + "; it sets NX_TEST_TMP_ORIG itself",
    "tests/test_fresh_install_mvv_published_mode.py::_isolated_tmpdir": _IN_PROCESS + "; the children are install shell scripts",
    "tests/test_fresh_install_mvv_tmpdir.py::_run_block": _FROM_SCRATCH,
    "tests/test_install_ps1.py::Box.env": _FROM_SCRATCH,
    "tests/test_install_sh.py::Box.env": _FROM_SCRATCH,
    "tests/test_jvm_jar_launch_error_file_lint.py::test_the_hs_err_report_goes_to_the_original_tempdir_not_the_runs_tmpfs":
        _IN_PROCESS + "; it sets the marker itself",
    "tests/test_macos_guest_driver.py::Harness.env": _FROM_SCRATCH,
    "tests/test_native_boot_shapes_smoke_lint.py::test_missing_binary_fails_with_exit_2": _FROM_SCRATCH,
    "tests/test_native_boot_shapes_smoke_lint.py::test_external_db_url_without_a_container_skips_loudly_and_leaves_no_scratch":
        _FROM_SCRATCH,
    "tests/test_native_smoke_scratch_dir_lint.py::test_trap_removes_dir_on_success_and_keeps_it_on_failure": _FROM_SCRATCH,
    "tests/test_tmp_root.py::_plugin": _IN_PROCESS + " (handed to TmpRootPlugin as its env)",
    "tests/test_tmp_root.py::test_the_controller_does_not_sweep_through_a_symlink_planted_as_the_tmp_root":
        _IN_PROCESS + " (handed to TmpRootPlugin as its env)",
    "tests/test_tmp_root.py::test_the_keep_dir_is_the_runs_tmpdir_only_while_a_tmpfs_run_is_active":
        _IN_PROCESS + " (TMPDIR is the input _log_keep_dir reads)",
    "tests/test_tmp_root.py::TestPlugin.test_a_worker_imported_after_the_switch_still_keeps_its_boot_slots_on_the_original_tempdir":
        "drops every NX_TEST_TMP* key, then sets NX_TEST_TMP_ORIG to a value of its own",
    "tests/test_tmp_root.py::TestPlugin.test_a_forced_root_is_kept_and_never_swept": _IN_PROCESS,
    "tests/test_tmp_root.py::TestPlugin.test_a_refusal_stays_on_disk_says_why_and_warns_in_a_grant": _IN_PROCESS,
    "tests/test_tmp_root.py::TestPlugin.test_outside_a_grant_is_quiet_and_unchanged": _IN_PROCESS,
    "tests/test_tmp_root.py::TestPlugin.test_a_decision_that_raises_falls_back_to_disk": _IN_PROCESS,
    "tests/test_tmp_root.py::TestChildEnvWithTmpdir.test_it_sets_tmpdir_and_drops_the_original_tempdir_marker":
        "the unit test of the helper itself: a plain dict in, a plain dict out",
    "tests/test_tmp_root.py::TestChildEnvWithTmpdir.test_it_adds_nothing_when_there_was_no_marker":
        "the unit test of the helper itself: a plain dict in, a plain dict out",
    "tests/test_tmp_root.py::TestFailureEvidence._finished_plugin": _IN_PROCESS,
    "tests/test_tmp_root.py::_clean_env": "drops every NX_TEST_TMP* key (the marker included) before it sets TMPDIR",
    "tests/test_windows_gate_driver.py::Harness._env": _FROM_SCRATCH,
    # The eval fixture's endpoint guard checks the sandbox's HOME and TMPDIR layout, so these tests must hand bash a TMPDIR of their
    # own (under tmp_path); the env is a literal of PATH, HOME, TMPDIR and the stub switch; the children are bash and python3.
    "tests/test_eval_corpus_lint.py::_run_endpoint_guard": _FROM_SCRATCH + " (PATH, HOME, TMPDIR; the guard under test reads TMPDIR)",
    "tests/test_eval_corpus_lint.py::test_the_endpoint_guard_starts_a_stub_that_answers_and_stops_by_its_pid":
        _FROM_SCRATCH + " (PATH, HOME, TMPDIR; the guard under test reads TMPDIR and starts the stub under it)",
    "tests/test_eval_corpus_lint.py::test_the_endpoint_guard_writes_nothing_for_a_root_like_home_and_tmpdir":
        _FROM_SCRATCH + " (PATH, HOME, TMPDIR; the guard under test reads TMPDIR)",
}


class TestChildEnvWithTmpdir:
    """A child that gets its own TMPDIR must not inherit the outer run's
    NX_TEST_TMP_ORIG: inside a lab-run grant it names the box's real tempdir and wins over
    TMPDIR (nexus-kyujr). One helper, not a comprehension pasted at every site."""

    def test_it_sets_tmpdir_and_drops_the_original_tempdir_marker(self, tmp_path) -> None:
        base = {"PATH": "/bin", "TMPDIR": "/run/t", tr.ORIG_ENV: "/real/tmp", "KEEP": "1"}
        env = tr.child_env_with_tmpdir(base, tmp_path)
        assert env == {"PATH": "/bin", "TMPDIR": str(tmp_path), "KEEP": "1"}
        assert base[tr.ORIG_ENV] == "/real/tmp"  # the caller's mapping is not touched

    def test_it_adds_nothing_when_there_was_no_marker(self, tmp_path) -> None:
        assert tr.child_env_with_tmpdir({"A": "b"}, tmp_path) == {"A": "b", "TMPDIR": str(tmp_path)}

    @pytest.mark.parametrize("source", [
        'env = {**os.environ, "TMPDIR": str(d)}',
        'env = {"TMPDIR": str(d), **os.environ}',
        'env["TMPDIR"] = str(d)',
        'env.update(TMPDIR=str(d), PYTHONPATH=p)',
        'env = dict(prose.env, TMPDIR=str(d))',
        'env.setdefault("TMPDIR", str(d))',
        'monkeypatch.setenv("TMPDIR", str(d))',
        'os.putenv("TMPDIR", str(d))',
        'cmd = ["env", "TMPDIR=/x", "pytest"]',
        'def f():\n    env = {k: v for k, v in os.environ.items() if k != tr.ORIG_ENV}\n    env["TMPDIR"] = "x"',
    ], ids=["splat-first", "splat-last", "subscript", "update-kw", "dict-kw", "setdefault", "setenv", "putenv",
            "argv-assignment", "filter-pasted-under-another-spelling"])
    def test_the_scanner_flags_every_spelling_of_a_tmpdir_override(self, source) -> None:
        """Positive control for the lint below: it passes on a tree where it finds nothing,
        so each way a test can write a TMPDIR into an env must show up here (nexus-g2f0p)."""
        assert len(_tmpdir_override_sites(source)) == 1, source

    @pytest.mark.parametrize("source", [
        'd = os.environ["TMPDIR"]',
        'd = os.environ.get("TMPDIR", "/tmp")',
        '"""TMPDIR is a per-run tmpfs in a grant."""  # TMPDIR',
        'env = tr.child_env_with_tmpdir(os.environ, d)',
        'monkeypatch.delenv("TMPDIR")',
        'assert env["TMPDIR"] == str(d)',
    ])
    def test_the_scanner_ignores_reads_and_prose(self, source) -> None:
        assert _tmpdir_override_sites(source) == [], source

    @pytest.mark.lint
    @pytest.mark.class_a
    def test_every_tmpdir_override_in_the_tests_goes_through_the_helper_or_is_exempt_with_a_reason(self) -> None:
        """A test that gives a child pytest (or a substrate-importing script) its own
        ``TMPDIR`` must drop ``NX_TEST_TMP_ORIG`` or, inside a lab-run grant, the child
        scans and reaps the box's real tempdir. The filter lives in ONE place,
        :func:`tests._tmp_root.child_env_with_tmpdir`; it went stale in three pasted copies
        and a fourth pair hid in ``test_fence_home_twins_agree`` (nexus-g2f0p). This asserts
        the property rather than one spelling of the filter. Non-vacuity: the scan read the
        test tree and found the sites it is known to have."""
        scanned, found = 0, {}
        for f in sorted((REPO_ROOT / "tests").rglob("*.py")):
            if f.name == "_tmp_root.py":
                continue
            scanned += 1
            rel = f.relative_to(REPO_ROOT).as_posix()
            for scope, line in _tmpdir_override_sites(f.read_text(encoding="utf-8")):
                found.setdefault(f"{rel}::{scope}", line)
        assert scanned > 100, f"scanned only {scanned} files; the lint saw nothing"
        assert len(found) >= len(_TMPDIR_OVERRIDE_EXEMPT) // 2, f"the scan found only {len(found)} sites"
        unexplained = {k: v for k, v in found.items() if k not in _TMPDIR_OVERRIDE_EXEMPT}
        assert not unexplained, _unexplained_tmpdir_message(unexplained)
        stale = sorted(set(_TMPDIR_OVERRIDE_EXEMPT) - set(found))
        assert not stale, f"_TMPDIR_OVERRIDE_EXEMPT names sites that no longer exist: {stale}"
        unfilled = sorted(k for k, why in _TMPDIR_OVERRIDE_EXEMPT.items() if why.lstrip().startswith("<"))
        assert not unfilled, f"_TMPDIR_OVERRIDE_EXEMPT entries whose pasted placeholder reason was never filled in: {unfilled}"

    def test_a_child_that_re_resolves_its_tempdir_sees_the_given_one_even_with_a_marker_outside(
        self, tmp_path, monkeypatch,
    ) -> None:
        monkeypatch.setenv(tr.ORIG_ENV, str(tmp_path / "decoy"))
        out = subprocess.run(
            [sys.executable, "-c", "import tests._engine_substrate as s; print(s._original_tempdir())"],
            env={**tr.child_env_with_tmpdir(os.environ, tmp_path), "PYTHONPATH": str(REPO_ROOT)},
            capture_output=True, text=True, check=True, cwd=REPO_ROOT,
        ).stdout.strip()
        assert out == str(tmp_path)


class TestFailureEvidence:
    def test_the_tmp_dir_name_follows_pytests_own_rule(self) -> None:
        assert tr._tmp_dir_prefix("a.py::C::test_failing[1-2]") == "test_failing_1_2_"
        assert tr._tmp_dir_prefix("a.py::test_x[a::b]") == "test_x_a__b_"
        assert tr._tmp_dir_prefix("a.py::" + "t" * 50) == "t" * 30

    def test_the_failed_tests_dirs_are_found_in_the_controller_and_worker_basetemps(self, tmp_path) -> None:
        run = _run_tree(tmp_path)
        found = {d.name for d in tr.failed_tmp_dirs(run / "p", _FAILED)}
        assert found == {"test_failing_1_2_0", "test_other_failure0", "test_serial_failure0"}
        assert tr.failed_tmp_dirs(run / "p", []) == []

    def test_engine_logs_and_failed_dirs_are_copied_and_the_rest_is_not(self, tmp_path) -> None:
        run = _run_tree(tmp_path)
        dest = tmp_path / "out" / "failed"
        notes = tr.copy_failure_evidence(run, dest, _FAILED, exitstatus=1)
        assert (dest / "engine-logs" / "nexus-svc-log-abc" / "engine.log").read_text() == "engine boom\n"
        assert sorted(p.parent.name for p in dest.glob("tmp_path/**/data.txt")) == [
            "test_failing_1_2_0", "test_other_failure0", "test_serial_failure0",
        ], "the passing test's dir is not copied"
        assert not (dest / "unrelated-scratch").exists()
        # the worker's dir keeps its place in the tree, so two workers' same-named dirs do not collide
        assert (dest / "tmp_path" / "pytest-of-u" / "pytest-0" / "popen-gw0" / "test_failing_1_2_0" / "data.txt").is_file()
        summary = (dest / tr.FAILURE_SUMMARY_FILE).read_text()
        assert "exit status 1" in summary and "test_serial_failure" in summary and notes

    def test_the_size_cap_skips_and_says_so_and_engine_logs_come_first(self, tmp_path) -> None:
        run = _run_tree(tmp_path)
        big = run / "p" / "pytest-of-u" / "pytest-0" / "test_serial_failure0" / "big.bin"
        big.write_bytes(b"0" * 4096)
        dest = tmp_path / "out" / "failed"
        notes = tr.copy_failure_evidence(run, dest, _FAILED, exitstatus=1, cap=2048)
        assert (dest / "engine-logs" / "nexus-svc-log-abc" / "engine.log").is_file()
        assert not (dest / "tmp_path" / "pytest-of-u" / "pytest-0" / "test_serial_failure0").exists()
        assert any("skipped" in n and "test_serial_failure0" in n and "cap" in n for n in notes)
        assert "skipped" in (dest / tr.FAILURE_SUMMARY_FILE).read_text()

    def test_engine_logs_get_half_the_cap_so_a_failed_tests_dir_still_fits(self, tmp_path) -> None:
        """nexus-ww33u: a wide run's kept logs must not crowd out the failing test's own tmp_path."""
        run = _run_tree(tmp_path)
        (run / "t" / "nexus-svc-logs-1").mkdir()
        (run / "t" / "nexus-svc-logs-1" / "engine.log").write_bytes(b"0" * 3000)
        dest = tmp_path / "out" / "failed"
        notes = tr.copy_failure_evidence(run, dest, _FAILED, exitstatus=1, cap=4096)
        assert not (dest / "engine-logs" / "nexus-svc-logs-1").exists(), "over half the cap"
        assert any("nexus-svc-logs-1" in n and "skipped" in n for n in notes)
        assert (dest / "tmp_path" / "pytest-of-u" / "pytest-0" / "test_serial_failure0").is_dir()

    @_POSIX_ONLY
    def test_a_socket_in_a_failed_dir_does_not_stop_the_copy(self, tmp_path, monkeypatch) -> None:
        import socket

        run = _run_tree(tmp_path)
        d = run / "p" / "pytest-of-u" / "pytest-0" / "test_serial_failure0"
        monkeypatch.chdir(d)  # a relative bind: pytest's tmp_path is past sun_path on macOS
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.bind("s")
            dest = tmp_path / "out" / "failed"
            tr.copy_failure_evidence(run, dest, _FAILED, exitstatus=1)
            copied = dest / "tmp_path" / "pytest-of-u" / "pytest-0" / "test_serial_failure0"
            assert (copied / "data.txt").is_file() and not (copied / "s").exists()
        finally:
            sock.close()

    def test_the_fenced_home_is_copied_only_when_asked_and_ignores_the_cap(self, tmp_path) -> None:
        run = _run_tree(tmp_path)
        home = run / "t" / "nx-suite-home-xyz"
        (home / ".cache").mkdir(parents=True)
        (home / ".cache" / "blob").write_bytes(b"0" * 8192)
        (home / ".m2").symlink_to(tmp_path / "real-m2")
        asked = tmp_path / "asked" / "failed"
        tr.copy_failure_evidence(run, asked, _FAILED, exitstatus=1, keep_fenced_home=True, cap=16)
        assert (asked / "fenced-home" / "nx-suite-home-xyz" / ".cache" / "blob").stat().st_size == 8192
        assert (asked / "fenced-home" / "nx-suite-home-xyz" / ".m2").is_symlink(), "links stay links"
        not_asked = tmp_path / "not-asked" / "failed"
        tr.copy_failure_evidence(run, not_asked, _FAILED, exitstatus=1)
        assert not (not_asked / "fenced-home").exists()

    def _finished_plugin(self, tmp_path, exitstatus, *, env_extra=None, session=None):
        orig = tmp_path / "orig"
        orig.mkdir(exist_ok=True)
        plug, env = _plugin(tmp_path, env={
            "LAB_CPUS": "4", "NX_TEST_TMP_SHM_DIR": str(tmp_path / "shm"), "TMPDIR": str(orig), **(env_extra or {}),
        })
        plug.pytest_configure(_config())
        bt = plug.run / "p" / "pytest-of-u" / "pytest-0"
        (bt / "test_boom0").mkdir(parents=True)
        (bt / "test_boom0" / "data.txt").write_text("evidence")
        (plug.run / "t" / "nexus-svc-log-q").mkdir()
        (plug.run / "t" / "nexus-svc-log-q" / "engine.log").write_text("log")
        (plug.run / "t" / "nx-suite-home-q").mkdir()
        for nodeid, failed in (("t.py::test_boom", True), ("t.py::test_ok", False), ("t.py::test_boom", True)):
            plug.pytest_runtest_logreport(SimpleNamespace(nodeid=nodeid, failed=failed))
        plug.pytest_sessionfinish(session, exitstatus)
        return plug, orig

    @_POSIX_ONLY
    def test_a_guard_that_fails_the_session_after_sessionfinish_still_keeps_the_evidence(self, tmp_path) -> None:
        """nexus-ww33u: a conftest guard sets session.exitstatus after this plugin's sessionfinish saw 0;
        unconfigure reads the session's final value, so the guard-flipped run keeps its evidence."""
        session = SimpleNamespace(exitstatus=0)
        plug, _orig = self._finished_plugin(tmp_path, 0, session=session)
        session.exitstatus = 1
        plug.pytest_unconfigure(_config())
        assert (plug._report_home() / tr.FAILED_SUBDIR / tr.FAILURE_SUMMARY_FILE).is_file()

    @_POSIX_ONLY
    def test_failed_runs_outlive_newer_clean_runs_and_prune_on_their_own_count(self, tmp_path) -> None:
        """nexus-ww33u: three passing runs used to prune a failure's evidence away. Clean runs keep the
        newest REPORT_KEEP, failed runs the newest FAILED_KEEP, each counted apart."""
        plug, _orig = self._finished_plugin(tmp_path, 1)
        home_parent = plug._report_home().parent
        home_parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        failed_old = []
        for i in range(tr.FAILED_KEEP):  # older than every clean run; the current run is the newest failed
            d = home_parent / f"failed-{i}"
            (d / tr.FAILED_SUBDIR).mkdir(parents=True)
            os.utime(d, (now - 1000 - i, now - 1000 - i))
            failed_old.append(d)
        clean = []
        for i in range(tr.REPORT_KEEP + 2):
            d = home_parent / f"clean-{i}"
            d.mkdir()
            (d / "nx-ddl-report.json").write_text("{}")
            os.utime(d, (now - 100 - i, now - 100 - i))
            clean.append(d)
        plug.pytest_unconfigure(_config())
        assert [d.exists() for d in clean] == [True] * tr.REPORT_KEEP + [False] * 2
        assert [d.exists() for d in failed_old] == [True] * (tr.FAILED_KEEP - 1) + [False], (
            "the current failed run is the newest of FAILED_KEEP, so the oldest earlier one goes")
        assert (plug._report_home() / tr.FAILED_SUBDIR).is_dir()

    @_POSIX_ONLY
    def test_a_failed_run_keeps_its_evidence_under_the_report_home_before_the_run_goes(self, tmp_path) -> None:
        plug, orig = self._finished_plugin(tmp_path, 1)
        assert plug.failed_nodeids == ["t.py::test_boom"]
        run = plug.run
        plug.pytest_unconfigure(_config())
        failed = plug._report_home() / tr.FAILED_SUBDIR
        assert not run.exists()
        assert (failed / "engine-logs" / "nexus-svc-log-q" / "engine.log").read_text() == "log"
        assert (failed / "tmp_path" / "pytest-of-u" / "pytest-0" / "test_boom0" / "data.txt").read_text() == "evidence"
        assert "t.py::test_boom" in (failed / tr.FAILURE_SUMMARY_FILE).read_text()
        assert not (failed / "fenced-home").exists(), "removed unless NX_KEEP_FENCED_HOME is set"

    @_POSIX_ONLY
    def test_the_controllers_live_substrate_logs_are_kept_before_the_copy(self, tmp_path, monkeypatch) -> None:
        """nexus-ww33u: a substrate the controller booted is still up at unconfigure (its teardown is
        atexit); its logs live in pgdata, outside the run, so the harvest keeps them first."""
        plug, _orig = self._finished_plugin(tmp_path, 1)
        pgdata = tmp_path / "pgdata"
        pgdata.mkdir()
        (pgdata / "engine.log").write_text("controller engine")
        monkeypatch.setattr(sub, "_state", {"pgdata": str(pgdata), "log_keep_dir": str(plug.run / "t")})
        plug.pytest_unconfigure(_config())
        kept = plug._report_home() / tr.FAILED_SUBDIR / "engine-logs" / f"nexus-svc-logs-{os.getpid()}" / "engine.log"
        assert kept.read_text() == "controller engine"

    @_POSIX_ONLY
    def test_keep_fenced_home_copies_the_home_out_of_the_run_dir(self, tmp_path) -> None:
        plug, _orig = self._finished_plugin(tmp_path, 1, env_extra={"NX_KEEP_FENCED_HOME": "1"})
        plug.pytest_unconfigure(_config())
        assert (plug._report_home() / tr.FAILED_SUBDIR / "fenced-home" / "nx-suite-home-q").is_dir()

    @_POSIX_ONLY
    @pytest.mark.parametrize("exitstatus", [0, 5])
    def test_a_clean_run_keeps_no_evidence(self, tmp_path, exitstatus) -> None:
        plug, orig = self._finished_plugin(tmp_path, exitstatus)
        plug.pytest_unconfigure(_config())
        assert list(orig.iterdir()) == [], "nothing is written to disk for a passing run with no reports"

    @_POSIX_ONLY
    def test_the_summary_line_says_a_failed_run_is_kept_and_where(self, tmp_path) -> None:
        plug, _orig = self._finished_plugin(tmp_path, 1)
        line = plug.summary_line()
        assert "FAILED" in line and str(plug._report_home() / tr.FAILED_SUBDIR) in line and "SUMMARY.txt" in line
        (tmp_path / "ok").mkdir()
        ok, _ = self._finished_plugin(tmp_path / "ok", 0)
        assert "FAILED" not in ok.summary_line()

    @_POSIX_ONLY
    def test_the_terminal_summary_hook_learns_the_exit_status_too(self, tmp_path) -> None:
        plug, _env = _plugin(tmp_path)
        plug.pytest_configure(_config())
        written: list[str] = []
        plug.pytest_terminal_summary(SimpleNamespace(write_line=written.append), 1, _config())
        assert plug.failed_run and "FAILED" in written[0]


class TestKeptReportPath:
    def _env(self, run: Path) -> dict[str, str]:
        return {tr.SESSION_ENV: f"tmpfs={run}", tr.ORIG_ENV: "/orig/tmp"}

    @staticmethod
    def _owned(run: Path, pid: int | None = None) -> Path:
        """The run dir with the controller's owner record (*pid*, default this process)."""
        run.mkdir(parents=True, exist_ok=True)
        (run / "owner.json").write_text(json.dumps({"pid": os.getpid() if pid is None else pid, "starttime": None}))
        return run

    def test_a_run_dir_in_the_current_owner_shape_names_its_controller(self, tmp_path) -> None:
        """``owner.json`` shows an older tree's sweeper pid 1 and keeps the controller under its own key
        (nexus-fuz9t); the report path still follows the real controller, not whoever asks as pid 1."""
        run = tmp_path / "shm" / _ROOT / "rabc12345"
        run.mkdir(parents=True)
        tr._write_owner_record(run, os.getpid())
        report = run / "p" / "pytest-of-u" / "pytest-0" / "nx-ddl-report.json"
        kept = tr.kept_report_path(report, self._env(run))
        assert kept.name == "nx-ddl-report.json" and kept != report, "the controller's report is harvested"
        assert tr.kept_report_path(report, self._env(run), pid=1) == report, "pid 1 is not the controller"

    def test_a_basetemp_report_is_named_by_its_disk_copy(self, tmp_path) -> None:
        run = self._owned(tmp_path / "shm" / _ROOT / "rabc12345")
        report = run / "p" / "pytest-of-u" / "pytest-0" / "nx-ddl-report.json"
        assert tr.kept_report_path(report, self._env(run)) == (
            Path("/orig/tmp") / f"nexus-test-reports-{sub._current_uid()}" / "rabc12345" / "nx-ddl-report.json"
        )

    def test_a_report_path_resolved_through_a_symlinked_run_root_is_still_named_by_its_disk_copy(
        self, tmp_path,
    ) -> None:
        """pytest hands back a RESOLVED basetemp, so a report path is resolved while the
        run dir in ``SESSION_ENV`` is the path the plugin built, which can hold a symlink.
        Comparing the two unresolved named the tmpfs file the run deletes (nexus-g2f0p)."""
        real = tmp_path / "real-shm"
        link = tmp_path / "shm"
        real.mkdir()
        link.symlink_to(real, target_is_directory=True)
        run = self._owned(link / _ROOT / "rabc12345")
        (run / "p" / "pytest-of-u" / "pytest-0").mkdir(parents=True)
        report = (run / "p" / "pytest-of-u" / "pytest-0").resolve() / "nx-ddl-report.json"
        assert not report.is_relative_to(run) and report.is_relative_to(real.resolve())  # a real symlinked layout
        assert tr.kept_report_path(report, self._env(run)) == (
            Path("/orig/tmp") / f"nexus-test-reports-{sub._current_uid()}" / "rabc12345" / "nx-ddl-report.json"
        )

    def test_a_nested_runs_report_keeps_its_own_path(self, tmp_path) -> None:
        """A nested pytest is not the controller: the harvest does not copy its basetemp,
        so the report-home path it would print never exists (nexus-kyujr)."""
        run = self._owned(tmp_path / "shm" / _ROOT / "rabc12345", pid=os.getpid() + 1)
        report = run / "p" / "pytest-of-u" / "pytest-1" / "nx-storage-touch-report.json"
        assert tr.kept_report_path(report, self._env(run)) == report
        assert tr.kept_report_path(report, self._env(run), pid=os.getpid() + 1) != report

    def test_a_run_with_no_owner_record_is_not_remapped(self, tmp_path) -> None:
        run = tmp_path / "shm" / _ROOT / "rabc12345"
        report = run / "p" / "pytest-of-u" / "pytest-0" / "nx-ddl-report.json"
        assert tr.kept_report_path(report, self._env(run)) == report

    @pytest.mark.parametrize("rel", [
        "p/pytest-of-u/pytest-0/popen-gw0/nx-ddl-worker-1.json",  # not top level: never harvested
        "p/pytest-of-u/pytest-0/test_x0/nx-r.json",
        "p/pytest-of-u/pytest-0/notnx.json",
        "t/nx-ddl-report.json",  # TMPDIR, not the pytest root
    ])
    def test_what_the_harvest_does_not_copy_is_not_renamed(self, tmp_path, rel) -> None:
        run = tmp_path / "shm" / _ROOT / "rabc12345"
        assert tr.kept_report_path(run / rel, self._env(run)) == run / rel

    def test_outside_a_tmpfs_run_the_path_is_unchanged(self, tmp_path) -> None:
        p = tmp_path / "pytest-of-u" / "pytest-0" / "nx-ddl-report.json"
        for env in ({}, {tr.SESSION_ENV: "disk=because"}, {tr.SESSION_ENV: f"forced={tmp_path}"}):
            assert tr.kept_report_path(p, env) == p

    def test_both_report_plugins_print_the_kept_path(self, tmp_path, monkeypatch) -> None:
        import inspect

        from tests import _ddl_counter as ddl
        from tests import _storage_touch_guard as guard

        run = self._owned(tmp_path / "shm" / _ROOT / "rabc12345")
        report = run / "p" / "pytest-of-u" / "pytest-0" / "nx-x.json"
        monkeypatch.setenv(tr.SESSION_ENV, f"tmpfs={run}")
        monkeypatch.setenv(tr.ORIG_ENV, str(tmp_path / "orig"))
        want = tr.kept_report_path(report)
        assert want != report
        assert ddl._summary_report_path(report) == want and guard._summary_report_path(report) == want
        assert "(report: {_summary_report_path(path)})" in inspect.getsource(ddl._Recorder.pytest_terminal_summary)
        assert 'f"storage-touch report: {_summary_report_path(path)}"' in inspect.getsource(guard)

    def test_a_failing_import_falls_back_to_the_given_path(self, tmp_path, monkeypatch) -> None:
        from tests import _ddl_counter as ddl

        monkeypatch.setitem(sys.modules, "tests._tmp_root", None)  # makes the import raise ImportError
        assert ddl._summary_report_path(tmp_path / "nx-r.json") == tmp_path / "nx-r.json"


# --- end to end: a real nested pytest --------------------------------------------

_SANDBOX_CONFTEST = '''\
import functools, os

from tests._tmp_root import TmpRootPlugin, decide_tmp_root


def pytest_configure(config):
    # PROBE_HEADROOM_MIB pins the cgroup-headroom input of the decision; unset, the
    # nested run reads the real cgroup (the parent grant's memory state).
    pin = os.environ.get("PROBE_HEADROOM_MIB")
    decide = decide_tmp_root if pin is None else functools.partial(
        decide_tmp_root, cgroup_headroom=lambda: int(pin) * 1024**2)
    config.pluginmanager.register(TmpRootPlugin(decide=decide), "nexus-tmp-root")
'''

_SANDBOX_TEST = '''\
import json, os, subprocess, sys, tempfile, time
from pathlib import Path


def test_probe(tmp_path):
    session = os.environ["NX_TEST_TMP_SESSION"]
    out = {
        "session": session,
        "tmpdir_env": os.environ.get("TMPDIR"),
        "gettempdir": tempfile.gettempdir(),
        "tmp_path": str(tmp_path),
        "debug_root": os.environ.get("PYTEST_DEBUG_TEMPROOT"),
        "child_tempdir": subprocess.run(
            [sys.executable, "-c", "import tempfile;print(tempfile.gettempdir())"],
            capture_output=True, text=True, check=True).stdout.strip(),
        "worker": os.environ.get("PYTEST_XDIST_WORKER"),
    }
    if os.environ.get("PYTEST_XDIST_WORKER") is None:
        (tmp_path.parent / "nx-probe-report.json").write_text("{}")  # what the DDL counter does by default
    out_dir = Path(os.environ["PROBE_OUT"])
    (out_dir / f"{os.getpid()}.json").write_text(json.dumps(out))
    if os.environ.get("PROBE_HANG"):
        (out_dir / "hanging").write_text("x")
        time.sleep(120)
'''


_SANDBOX_FAILING_TEST = '''\
import os
from pathlib import Path


def test_fail(tmp_path):
    (tmp_path / "marker.txt").write_text("evidence-" + os.environ.get("PYTEST_XDIST_WORKER", "serial"))
    log_dir = Path(os.environ["TMPDIR"]) / "nexus-svc-log-e2e"
    log_dir.mkdir(exist_ok=True)
    (log_dir / "engine.log").write_text("engine went away")
    assert False, "on purpose"
'''


def _sandbox(tmp_path) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "conftest.py").write_text(_SANDBOX_CONFTEST)
    (proj / "test_probe.py").write_text(_SANDBOX_TEST)
    (proj / "pytest.ini").write_text("[pytest]\n")
    return proj


def _clean_env(tmp_path, **extra: str) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items()
        if not (k.startswith(("NX_TEST_TMP", "NX_TEST_PG", "PYTEST_")) or k in ("LAB_CPUS", "TMPDIR"))
    }
    orig = tmp_path / "orig-tmp"
    orig.mkdir(exist_ok=True)
    out = tmp_path / "probe-out"
    out.mkdir(exist_ok=True)
    env.update(
        TMPDIR=str(orig), PYTHONPATH=str(REPO_ROOT), PROBE_OUT=str(out),
        NX_NO_TELEMETRY="1", **extra,
    )
    return env


def _run_pytest(tmp_path, *args: str, **env_extra: str) -> subprocess.CompletedProcess[str]:
    env = _clean_env(tmp_path, **env_extra)
    env["NX_TEST_T2_SUBSTRATE"] = "none"  # the child needs no engine (and must not read the build lease)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-c", "pytest.ini", *args],
        cwd=_sandbox_dir(tmp_path), env=env, capture_output=True, text=True, timeout=180,
    )


def _sandbox_dir(tmp_path) -> Path:
    return tmp_path / "proj" if (tmp_path / "proj").is_dir() else _sandbox(tmp_path)


def _probes(tmp_path) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((tmp_path / "probe-out").glob("*.json"))]


def _grant_env(tmp_path) -> dict[str, str]:
    shm = tmp_path / "shm"
    shm.mkdir(exist_ok=True)
    """A grant whose tmpfs decision is PINNED to tmpfs: the fake shm dir plus a headroom
    far above the floor. The nested run must not inherit the parent grant's memory state
    (nexus-npbum: a busy lab-l parent read 1.2-1.8 GB headroom and decided disk)."""
    return {"LAB_CPUS": "4", "NX_TEST_TMP_SHM_DIR": str(shm), "PROBE_HEADROOM_MIB": str(_PINNED_HEADROOM_MIB)}


_PINNED_HEADROOM_MIB = 64 * 1024


class TestEndToEnd:
    @_POSIX_ONLY
    def test_serial_run_scratch_lives_in_the_private_dir_and_is_gone_after(self, tmp_path) -> None:
        r = _run_pytest(tmp_path, "-q", "test_probe.py", **_grant_env(tmp_path))
        assert r.returncode == 0, r.stdout + r.stderr
        (probe,) = _probes(tmp_path)
        run = Path(probe["session"].split("=", 1)[1])
        root = tmp_path / "shm" / _ROOT
        assert probe["session"].startswith("tmpfs=") and run.parent == root
        assert probe["tmpdir_env"] == str(run / "t") == probe["gettempdir"] == probe["child_tempdir"]
        assert probe["tmp_path"].startswith(str(run / "p") + os.sep)
        assert "pytest-of-" in probe["tmp_path"]
        assert not run.exists() and list(root.iterdir()) == [], "the basetemp is not retained on tmpfs"
        assert "FAILED" not in r.stdout
        assert f"basetemp and TMPDIR on tmpfs {run}" in r.stdout and "removed at exit" in r.stdout
        orig = tmp_path / "orig-tmp"
        assert [d.name for d in orig.iterdir()] == [f"nexus-test-reports-{sub._current_uid()}"], (
            "the only thing written to the original tempdir is the kept reports"
        )
        home = orig / f"nexus-test-reports-{sub._current_uid()}" / run.name
        assert (home / "nx-probe-report.json").is_file()
        assert not (home / tr.FAILED_SUBDIR).exists(), "a passing run keeps no failure evidence"

    @_POSIX_ONLY
    def test_xdist_workers_inherit_the_one_decision(self, tmp_path) -> None:
        pytest.importorskip("xdist")
        (proj := _sandbox_dir(tmp_path)).joinpath("test_second.py").write_text(
            _SANDBOX_TEST.replace("test_probe", "test_probe_two"))
        r = _run_pytest(tmp_path, "-q", "-n", "2", "--dist", "loadfile", **_grant_env(tmp_path))
        assert r.returncode == 0, r.stdout + r.stderr
        probes = _probes(tmp_path)
        assert len(probes) == 2 and {p["worker"] for p in probes} == {"gw0", "gw1"}
        sessions = {p["session"] for p in probes}
        assert len(sessions) == 1
        run = Path(sessions.pop().split("=", 1)[1])
        for p in probes:
            assert p["gettempdir"] == p["child_tempdir"] == str(run / "t")
            assert p["tmp_path"].startswith(str(run / "p") + os.sep)
        assert not run.exists()
        assert proj.is_dir()

    def test_low_headroom_pinned_decides_disk_and_says_why(self, tmp_path) -> None:
        r = _run_pytest(tmp_path, "-q", "test_probe.py", **{**_grant_env(tmp_path), "PROBE_HEADROOM_MIB": "1500"})
        assert r.returncode == 0, r.stdout + r.stderr
        (probe,) = _probes(tmp_path)
        assert probe["session"].startswith("disk=the cgroup memory headroom is 1500 MiB, below the 3072 MiB floor")
        assert probe["tmpdir_env"] == str(tmp_path / "orig-tmp")
        assert not (tmp_path / "shm").exists() or list((tmp_path / "shm").iterdir()) == []

    @_POSIX_ONLY
    def test_the_real_headroom_decision_is_self_consistent(self, tmp_path) -> None:
        """The one nested run that reads the real cgroup: its outcome depends on the host's
        memory state, so it asserts that what was reported matches what was done."""
        env = _grant_env(tmp_path)
        del env["PROBE_HEADROOM_MIB"]
        r = _run_pytest(tmp_path, "-q", "test_probe.py", **env)
        assert r.returncode == 0, r.stdout + r.stderr
        (probe,) = _probes(tmp_path)
        session = probe["session"]
        if session.startswith("tmpfs="):
            run = Path(session.split("=", 1)[1])
            assert run.parent == tmp_path / "shm" / _ROOT and probe["tmpdir_env"] == str(run / "t")
        else:
            assert session.startswith("disk=the cgroup memory headroom is "), session
            assert "below the 3072 MiB floor" in session
            assert probe["tmpdir_env"] == str(tmp_path / "orig-tmp")

    def test_outside_a_grant_the_run_is_unchanged(self, tmp_path) -> None:
        r = _run_pytest(tmp_path, "-q", "test_probe.py", NX_TEST_TMP_SHM_DIR=str(tmp_path / "shm"))
        assert r.returncode == 0, r.stdout + r.stderr
        (probe,) = _probes(tmp_path)
        assert probe["session"].startswith("disk=not inside a lab-run grant")
        assert probe["tmpdir_env"] == str(tmp_path / "orig-tmp")
        assert probe["debug_root"] is None
        assert not (tmp_path / "shm").exists() or list((tmp_path / "shm").iterdir()) == []
        assert "on disk" in r.stdout and "not inside a lab-run grant" in r.stdout

    def test_default_override_in_a_grant_is_unchanged(self, tmp_path) -> None:
        r = _run_pytest(tmp_path, "-q", "test_probe.py", NX_TEST_TMP_ROOT="default", **_grant_env(tmp_path))
        assert r.returncode == 0, r.stdout + r.stderr
        (probe,) = _probes(tmp_path)
        assert probe["tmpdir_env"] == str(tmp_path / "orig-tmp") and probe["session"].startswith("disk=")

    @_POSIX_ONLY
    def test_a_forced_directory_is_used_and_kept(self, tmp_path) -> None:
        keep = tmp_path / "keep"
        r = _run_pytest(tmp_path, "-q", "test_probe.py", NX_TEST_TMP_ROOT=str(keep))
        assert r.returncode == 0, r.stdout + r.stderr
        (probe,) = _probes(tmp_path)
        assert probe["tmpdir_env"] == str(keep / "t") and probe["tmp_path"].startswith(str(keep / "p"))
        assert (keep / "p").is_dir() and "forced by NX_TEST_TMP_ROOT" in r.stdout

    @_POSIX_ONLY
    def test_a_killed_run_leaves_one_dir_and_the_next_run_removes_it(self, tmp_path) -> None:
        _sandbox(tmp_path)
        env = _clean_env(tmp_path, PROBE_HANG="1", **_grant_env(tmp_path))
        env["NX_TEST_T2_SUBSTRATE"] = "none"
        out = tmp_path / "probe-out"
        proc = subprocess.Popen(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-c", "pytest.ini", "-q", "test_probe.py"],
            cwd=tmp_path / "proj", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 120
            while not (out / "hanging").exists():
                assert proc.poll() is None and time.monotonic() < deadline, "the probe never started"
                time.sleep(0.2)
        finally:
            proc.send_signal(signal.SIGKILL)
            proc.wait()
        root = tmp_path / "shm" / _ROOT
        (stale,) = list(root.iterdir())
        assert (stale / "owner.json").is_file()
        for f in out.iterdir():
            f.unlink()
        r = _run_pytest(tmp_path, "-q", "test_probe.py", **_grant_env(tmp_path))
        assert r.returncode == 0, r.stdout + r.stderr
        assert not stale.exists() and list(root.iterdir()) == []

    def _failed_home(self, tmp_path) -> tuple[Path, Path]:
        reports = tmp_path / "orig-tmp" / f"nexus-test-reports-{sub._current_uid()}"
        (home,) = list(reports.iterdir())
        return home, home / tr.FAILED_SUBDIR

    @_POSIX_ONLY
    def test_a_failed_serial_run_keeps_the_failed_tests_dir_and_the_engine_log(self, tmp_path) -> None:
        _sandbox(tmp_path).joinpath("test_fail.py").write_text(_SANDBOX_FAILING_TEST)
        r = _run_pytest(tmp_path, "-q", "test_fail.py", **_grant_env(tmp_path))
        assert r.returncode == 1, r.stdout + r.stderr
        run_dirs = list((tmp_path / "shm" / _ROOT).iterdir())
        assert run_dirs == [], "the run dir is still removed"
        home, failed = self._failed_home(tmp_path)
        markers = list((failed / "tmp_path").glob("**/marker.txt"))
        assert [m.read_text() for m in markers] == ["evidence-serial"]
        assert (failed / "engine-logs" / "nexus-svc-log-e2e" / "engine.log").read_text() == "engine went away"
        assert "test_fail.py::test_fail" in (failed / tr.FAILURE_SUMMARY_FILE).read_text()
        assert "this run FAILED" in r.stdout and str(failed) in r.stdout

    @_POSIX_ONLY
    def test_a_failed_xdist_run_keeps_the_workers_tmp_dir(self, tmp_path) -> None:
        pytest.importorskip("xdist")
        proj = _sandbox(tmp_path)
        proj.joinpath("test_fail.py").write_text(_SANDBOX_FAILING_TEST)
        proj.joinpath("test_second.py").write_text(_SANDBOX_TEST.replace("test_probe", "test_probe_two"))
        r = _run_pytest(tmp_path, "-q", "-n", "2", "--dist", "loadfile", **_grant_env(tmp_path))
        assert r.returncode == 1, r.stdout + r.stderr
        _home, failed = self._failed_home(tmp_path)
        (marker,) = list((failed / "tmp_path").glob("**/marker.txt"))
        assert marker.read_text().startswith("evidence-gw") and "popen-gw" in str(marker)
        assert (failed / "engine-logs" / "nexus-svc-log-e2e" / "engine.log").is_file()


# ── nexus-ww33u: a substrate keeps its logs before its teardown deletes pgdata ───────────────


def _fake_substrate(tmp_path: Path, keep: Path | None) -> dict:
    pgdata = tmp_path / "pgdata"
    pgdata.mkdir()
    (pgdata / "engine.log").write_bytes(b"A" * 100 + b"engine tail")
    (pgdata / "pg.log").write_text("pg says")
    return {"pgdata": str(pgdata), "log_keep_dir": str(keep) if keep else None}


def test_preserve_logs_keeps_each_logs_tail_under_the_runs_tmpdir(tmp_path, monkeypatch) -> None:
    keep = tmp_path / "run-t"
    keep.mkdir()
    monkeypatch.setattr(sub, "_state", _fake_substrate(tmp_path, keep))
    monkeypatch.setattr(sub, "_LOG_KEEP_TAIL_BYTES", 11)
    dest = sub.preserve_logs()
    assert dest == keep / f"nexus-svc-logs-{os.getpid()}"
    assert (dest / "engine.log").read_bytes() == b"engine tail", "only the tail is kept"
    assert (dest / "pg.log").read_text() == "pg says"
    assert tr._ENGINE_EVIDENCE_GLOBS[0] == "nexus-svc-*" and dest.match("nexus-svc-*"), "the failed-run copy finds it"


def test_preserve_logs_keeps_nothing_outside_a_tmpfs_run(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(sub, "_state", _fake_substrate(tmp_path, None))
    assert sub.preserve_logs() is None
    monkeypatch.setattr(sub, "_state", None)
    assert sub.preserve_logs() is None


def test_the_keep_dir_is_the_runs_tmpdir_only_while_a_tmpfs_run_is_active(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.delenv(sub._TMP_ORIG_ENV, raising=False)
    assert sub._log_keep_dir() is None, "outside a tmpfs run a kept log would land on disk for good"
    monkeypatch.setenv(sub._TMP_ORIG_ENV, "/orig")
    assert sub._log_keep_dir() == str(tmp_path)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "gone"))
    assert sub._log_keep_dir() is None


@pytest.mark.skipif(os.name == "nt", reason="the fake pg_ctl is a POSIX shell script")
def test_teardown_keeps_the_logs_before_it_removes_pgdata(tmp_path, monkeypatch) -> None:
    keep = tmp_path / "run-t"
    keep.mkdir()
    state = _fake_substrate(tmp_path, keep)
    pg_bin = tmp_path / "bin"
    pg_bin.mkdir()
    (pg_bin / "pg_ctl").write_text("#!/bin/sh\nexit 0\n")
    (pg_bin / "pg_ctl").chmod(0o755)
    state |= {"pg_bin": pg_bin, "svc": object()}
    monkeypatch.setattr(sub, "_state", state)
    monkeypatch.setattr(sub, "stop_group", lambda *_a, **_k: None)
    sub._teardown()
    assert not Path(state["pgdata"]).exists()
    assert (keep / f"nexus-svc-logs-{os.getpid()}" / "pg.log").read_text() == "pg says"
    assert sub._state is None


def test_preserve_logs_leaves_an_engine_log_already_written_in_place(tmp_path, monkeypatch) -> None:
    """In a tmpfs run the engine logs straight into the keep dir; preserve copies pg.log beside it only."""
    keep = tmp_path / "run-t"
    dest = keep / f"nexus-svc-logs-{os.getpid()}"
    dest.mkdir(parents=True)
    (dest / "engine.log").write_text("written in place, all of it")
    state = _fake_substrate(tmp_path, keep) | {"engine_log": str(dest / "engine.log")}
    monkeypatch.setattr(sub, "_state", state)
    monkeypatch.setattr(sub, "_LOG_KEEP_TAIL_BYTES", 3)
    assert sub.preserve_logs() == dest
    assert (dest / "engine.log").read_text() == "written in place, all of it"
    assert (dest / "pg.log").read_text() == "ays"


def test_the_sweep_keeps_a_killed_workers_cluster_logs_before_it_reaps_them(tmp_path, monkeypatch) -> None:
    """A SIGKILLed worker never runs its teardown; the next boot's sweep keeps the dead cluster's log
    tails in this run's TMPDIR before removing it (nexus-ww33u)."""
    keep = tmp_path / "run-t"
    keep.mkdir()
    cluster = tmp_path / "nexus_t2_substrate_pg_dead"
    cluster.mkdir()
    (cluster / "pg.log").write_text("FATAL: out of memory")
    monkeypatch.setattr(sub, "_log_keep_dir", lambda: str(keep))
    sub._keep_swept_cluster_logs(cluster)
    assert (keep / "nexus-svc-logs-swept-nexus_t2_substrate_pg_dead" / "pg.log").read_text() == "FATAL: out of memory"
    monkeypatch.setattr(sub, "_log_keep_dir", lambda: None)
    sub._keep_swept_cluster_logs(cluster)  # outside a tmpfs run: nothing, no error
    assert len(list(keep.iterdir())) == 1


@pytest.mark.skipif(os.name == "nt", reason="the fake pg_ctl is a POSIX shell script")
def test_a_failing_log_keep_never_leaks_the_cluster(tmp_path, monkeypatch) -> None:
    state = _fake_substrate(tmp_path, None)
    pg_bin = tmp_path / "bin"
    pg_bin.mkdir()
    (pg_bin / "pg_ctl").write_text("#!/bin/sh\nexit 0\n")
    (pg_bin / "pg_ctl").chmod(0o755)
    state |= {"pg_bin": pg_bin, "svc": object()}
    monkeypatch.setattr(sub, "_state", state)
    monkeypatch.setattr(sub, "stop_group", lambda *_a, **_k: None)

    def boom() -> None:
        raise RuntimeError("not an OSError")

    monkeypatch.setattr(sub, "preserve_logs", boom)
    sub._teardown()
    assert not Path(state["pgdata"]).exists() and sub._state is None


def test_the_controller_does_not_sweep_through_a_symlink_planted_as_the_tmp_root(tmp_path, monkeypatch) -> None:
    """nexus-bmjet: the root sits in world-writable /dev/shm under a predictable name."""
    elsewhere = tmp_path / "elsewhere"
    stale = elsewhere / "r00000000"
    stale.mkdir(parents=True)
    os.utime(stale, (1, 1))
    link = tmp_path / _ROOT
    link.symlink_to(elsewhere)
    swept: list[Path] = []
    monkeypatch.setattr(tr, "sweep_stale_runs", lambda root, **_k: swept.append(root) or [])
    plugin = tr.TmpRootPlugin(
        decide=lambda env: tr.TmpDecision(link, None, expected_tmpfs=True), env={"TMPDIR": str(tmp_path / "orig")},
    )
    plugin._begin()
    assert swept == [] and stale.exists()
    assert plugin.run is None, "make_run_dir refuses the symlink too, so the run stays on disk"


def test_the_unexplained_tmpdir_override_message_names_the_fix_and_the_exact_exempt_line() -> None:
    """A new site's failure says how to fix it, helper first, and gives the exact ledger line to paste
    (suite audit item 9, 2026-11-19: this guard was the most frequent develop red, 9 runs in two weeks)."""
    msg = _unexplained_tmpdir_message({"tests/x/test_y.py::_run": 42})
    assert "child_env_with_tmpdir(os.environ, tmp_path)" in msg
    assert '    "tests/x/test_y.py::_run": "<why the child needs no ORIG_ENV drop>",' in msg
    assert "tests/x/test_y.py:42" in msg
    assert msg.index("child_env_with_tmpdir(os.environ") < msg.index("add to _TMPDIR_OVERRIDE_EXEMPT")
    import inspect  # noqa: PLC0415

    guard = TestChildEnvWithTmpdir.test_every_tmpdir_override_in_the_tests_goes_through_the_helper_or_is_exempt_with_a_reason
    assert "_unexplained_tmpdir_message(unexplained)" in inspect.getsource(guard)
