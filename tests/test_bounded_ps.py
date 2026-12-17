# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-zzbtl: the suite's probe commands answer within their bound once spawned, and say so when they give up.

The incident: a loaded laptop's kernel blocked every process listing for about ten minutes, and
``subprocess.run(["ps", ...], timeout=10)`` waited it out, because on a timeout it kills the child and then
waits for it without a limit. The fake commands here never answer, which is what a stuck one looks like
from outside. A child stuck inside the kernel cannot be made in a test, so
``test_a_give_up_never_waits_on_the_child_and_abandons_it`` pins the property that matters: nothing
waits on the child without a limit.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest
import structlog

from tests import _bounded_ps, _manager_probe
from tests import _tmp_root as tmp_root
from tests import conftest as cf
from tests._module_seam import setattr_in

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX ps and shell-script stand-ins")

#: A hung probe must be answered well inside this; the unbounded wait ran 593 s.
_BOUND_S = 8.0
_REPO_ROOT = Path(__file__).resolve().parent.parent
_HANG = "exec sleep 600"


@pytest.fixture(autouse=True)
def _own_probe_state(monkeypatch):
    """Notices and abandoned children of these tests are not the real session's: its summary must not print them."""
    abandoned: list = []
    monkeypatch.setattr(_bounded_ps, "NOTICES", [])
    monkeypatch.setattr(_bounded_ps, "_ABANDONED", abandoned)
    yield
    for child in abandoned:
        child.kill()
        child.wait(timeout=5)


@pytest.fixture(autouse=True)
def _no_untimed_wait_in_bounded_run(monkeypatch):
    """Every test here runs under a ``Popen.wait`` that raises when ``tests/_bounded_ps.py`` calls it without a
    limit, so every branch of ``bounded_run`` (normal exit, truncation, give-up, failed spawn) is covered, and
    adding a ``proc.wait()`` after a kill, which is the original bug, fails the suite. A caller elsewhere (a test's
    own ``subprocess.run`` or a timed ``wait``) is untouched. The guard is a ``Popen`` subclass bound as what
    ``_bounded_ps`` sees as ``subprocess.Popen``, so no other module or thread in the process sees it."""
    untimed: list[int] = []

    class GuardedPopen(_bounded_ps.subprocess.Popen):
        def wait(self, timeout=None):
            if timeout is None and sys._getframe(1).f_code.co_filename == _bounded_ps.__file__:
                untimed.append(self.pid)
                raise AssertionError("an untimed wait inside tests/_bounded_ps.py")
            return super().wait(timeout)

    setattr_in(monkeypatch, (_bounded_ps,), "subprocess.Popen", GuardedPopen)
    yield
    assert untimed == []


def _fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **scripts: str) -> None:
    """Put the executables ``name=body`` first on PATH."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in scripts.items():
        script = bin_dir / name
        script.write_text(f"#!/bin/sh\n{body}\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")


def test_a_ps_that_never_exits_gets_an_empty_list_inside_the_bound(tmp_path, monkeypatch) -> None:
    _fake(tmp_path, monkeypatch, ps=_HANG)
    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        rows = _bounded_ps.bounded_ps_all(timeout=1.0)
    assert rows == []
    assert time.monotonic() - started < _BOUND_S
    assert [(e["event"], e["command"]) for e in logs] == [("probe_gave_up", "ps -ww -eo pid=,command=")]
    assert len(_bounded_ps.NOTICES) == 1 and "gave up on `ps -ww -eo pid=,command=`" in _bounded_ps.NOTICES[0]


def test_a_ps_that_answers_is_parsed(tmp_path, monkeypatch) -> None:
    _fake(tmp_path, monkeypatch, ps="printf '  12 /bin/foo --a b\\n\\nnot-a-pid x\\n 345 postgres -D /x/y\\n'")
    assert _bounded_ps.bounded_ps_all(timeout=5.0) == [(12, "/bin/foo --a b"), (345, "postgres -D /x/y")]
    assert _bounded_ps.NOTICES == []


def test_ps_gets_the_longer_bound() -> None:
    """A slow ps that finishes under load beats skipping the reap; the manager reads keep their own 10 s."""
    assert _bounded_ps.PS_TIMEOUT_S == 30.0
    assert _manager_probe.MANAGER_PROBE_TIMEOUT_S == 10.0


def test_a_give_up_abandons_the_child_without_waiting_on_it(tmp_path, monkeypatch) -> None:
    """The no-wait guard is the autouse fixture above; here the give-up leaves the child on the abandoned list."""
    _fake(tmp_path, monkeypatch, hang=_HANG)
    started = time.monotonic()
    assert _bounded_ps.bounded_run(["hang"], timeout=1.0) is None
    assert time.monotonic() - started < _BOUND_S
    assert [p.args for p in _bounded_ps._ABANDONED] == [["hang"]]


def test_abandoned_children_are_pruned_once_they_have_exited(tmp_path, monkeypatch) -> None:
    _fake(tmp_path, monkeypatch, hang=_HANG)
    live = subprocess.Popen(["sleep", "600"])
    _bounded_ps._ABANDONED.append(live)
    assert _bounded_ps.bounded_run(["hang"], timeout=0.5) is None
    gone = _bounded_ps._ABANDONED[-1]
    gone.wait(timeout=5)  # killed at the give-up; reaped here
    _bounded_ps._prune_abandoned()
    assert _bounded_ps._ABANDONED == [live], "a child still running stays on the list, an exited one leaves it"
    live.kill()
    live.wait(timeout=5)
    _bounded_ps._prune_abandoned()
    assert _bounded_ps._ABANDONED == []


def test_a_spawn_failure_is_noted_and_is_not_a_timeout(tmp_path, monkeypatch) -> None:
    """A script that cannot be executed (mode 0600: EACCES at spawn, as on a noexec mount), or a fork that
    fails: ``None`` by default, the ``OSError`` for a caller that asks, and a summary line either way."""
    script = tmp_path / "noexec.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o600)
    with structlog.testing.capture_logs() as logs:
        assert _bounded_ps.bounded_run([str(script)], timeout=5.0) is None
        with pytest.raises(PermissionError):
            _bounded_ps.bounded_run([str(script)], timeout=5.0, raise_spawn_errors=True)
    assert [e["event"] for e in logs] == ["probe_failed", "probe_failed"]
    assert len(_bounded_ps.NOTICES) == 2 and all("could not start" in n for n in _bounded_ps.NOTICES)

    def eagain(*_a, **_k):
        raise BlockingIOError(11, "Resource temporarily unavailable")

    setattr_in(monkeypatch, (_bounded_ps,), "subprocess.Popen", eagain)
    assert _bounded_ps.bounded_run(["ps"], timeout=5.0) is None
    assert len(_bounded_ps.NOTICES) == 3


def test_a_reader_thread_that_cannot_start_does_not_leak_the_child(tmp_path, monkeypatch) -> None:
    _fake(tmp_path, monkeypatch, hang=_HANG)

    class CannotStart(_bounded_ps.threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    with monkeypatch.context() as m:
        setattr_in(m, (_bounded_ps,), "threading.Thread", CannotStart)
        assert _bounded_ps.bounded_run(["hang"], timeout=5.0) is None
        first = list(_bounded_ps._ABANDONED)
        with pytest.raises(OSError, match="reader"):
            _bounded_ps.bounded_run(["hang"], timeout=5.0, raise_spawn_errors=True)
    children = first + [p for p in _bounded_ps._ABANDONED if p not in first]
    assert len(first) == 1 and len(children) >= 1
    assert all("could not start a reader" in n for n in _bounded_ps.NOTICES) and len(_bounded_ps.NOTICES) == 2
    for child in children:  # killed at the failure, not left running: each exits at once
        child.wait(timeout=5)
        assert child.returncode is not None


def test_a_truncated_child_that_already_exited_is_not_an_error(tmp_path, monkeypatch) -> None:
    """The cap's ``kill()`` may land on a child that has just exited; that is not an exception."""
    _fake(tmp_path, monkeypatch, loud="exec yes")
    monkeypatch.setattr(_bounded_ps, "MAX_OUTPUT_BYTES", 1024)

    armed = [True]  # the abandoned child keeps this class, and the fixture's teardown kills it for real

    class KillRaises(_bounded_ps.subprocess.Popen):
        def kill(self):
            if armed[0]:
                raise ProcessLookupError(3, "No such process")
            super().kill()

    with monkeypatch.context() as m:
        setattr_in(m, (_bounded_ps,), "subprocess.Popen", KillRaises)
        result = _bounded_ps.bounded_run(["loud"], timeout=5.0)
    armed[0] = False
    # the child was never killed, so it was still running: the bounded wait gave up on it, which is a give-up
    assert result is None
    for child in _bounded_ps._ABANDONED:
        child.send_signal(9)
        child.wait(timeout=5)


def test_output_that_is_not_utf8_never_raises(tmp_path, monkeypatch) -> None:
    _fake(tmp_path, monkeypatch, bad="printf 'a\\377b\\n'")
    assert _bounded_ps.bounded_run(["bad"], timeout=5.0) == (0, "a�b\n")


def test_output_is_capped_and_the_child_is_stopped(tmp_path, monkeypatch) -> None:
    _fake(tmp_path, monkeypatch, loud="exec yes")
    monkeypatch.setattr(_bounded_ps, "MAX_OUTPUT_BYTES", 64 * 1024)
    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        result = _bounded_ps.bounded_run(["loud"], timeout=20.0)
    assert time.monotonic() - started < _BOUND_S
    assert result is not None
    assert len(result[1]) == 64 * 1024 and set(result[1]) == {"y", "\n"}
    assert [e["event"] for e in logs] == ["probe_truncated"]
    assert len(_bounded_ps.NOTICES) == 1


def test_the_conftest_probe_and_the_end_pass_ride_the_same_bound(tmp_path, monkeypatch) -> None:
    """``_ps_all`` is what the START pass snapshots and what ``reap_leaked_test_daemons`` defaults to."""
    _fake(tmp_path, monkeypatch, ps=_HANG)
    monkeypatch.setattr(_bounded_ps, "PS_TIMEOUT_S", 1.0)
    started = time.monotonic()
    assert cf._ps_all() == []
    assert cf.reap_leaked_test_daemons(tmp_root=tmp_path) == []
    assert time.monotonic() - started < _BOUND_S


def test_a_hung_service_manager_reads_unavailable_inside_the_bound(tmp_path, monkeypatch) -> None:
    """``_snapshot_manager_state`` asks ``systemctl`` and ``launchctl``; a manager that never answers is
    "timeout" (a give-up, which the end-of-run diff ignores), and each give-up is logged by command."""
    _fake(tmp_path, monkeypatch, systemctl=_HANG, launchctl=_HANG)
    monkeypatch.delenv(cf._MANAGER_PROBE_OPT_OUT, raising=False)
    monkeypatch.setattr(_manager_probe, "MANAGER_PROBE_TIMEOUT_S", 1.0)
    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        state = cf._snapshot_manager_state()
    assert time.monotonic() - started < _BOUND_S
    assert state == {"systemd": "timeout", "launchd": "timeout"}
    assert sorted(e["command"].split()[0] for e in logs if e["event"] == "probe_gave_up") == ["launchctl", "systemctl"]


class TestOneSidedGiveUpIsNoVerdict:
    """A give-up on one of the two manager snapshots must not fail the run with a false MANAGER message, and a
    manager that ANSWERED "unavailable" or "absent" must still count as a reading, so one that becomes
    unreachable mid-run is still flagged."""

    def test_a_timeout_on_one_side_is_no_change(self) -> None:
        assert cf._diff_manager_state({"launchd": "timeout"}, {"launchd": "loaded", "launchd:state": "running"}) == ([], [])
        assert cf._diff_manager_state({"launchd": "loaded"}, {"launchd": "timeout"}) == ([], [])
        assert cf._diff_manager_state({"systemd": "timeout"}, {"systemd:UnitFileState": "enabled"}) == ([], [])

    def test_an_answered_unavailable_is_still_a_value(self) -> None:
        changes, _ = cf._diff_manager_state({"systemd:UnitFileState": "enabled"}, {"systemd": "unavailable"})
        assert changes == ["systemd None -> 'unavailable'", "systemd:UnitFileState 'enabled' -> None"]

    def test_both_sides_read_and_differing_is_still_a_change(self) -> None:
        changes, _ = cf._diff_manager_state({"launchd": "loaded"}, {"launchd": "absent"})
        assert changes == ["launchd 'loaded' -> 'absent'"]
        changes, notes = cf._diff_manager_state(
            {"systemd:UnitFileState": "enabled", "systemd:NRestarts": "1"},
            {"systemd:UnitFileState": "disabled", "systemd:NRestarts": "3"},
        )
        assert changes == ["systemd:UnitFileState 'enabled' -> 'disabled'"] and notes == ["systemd:NRestarts 1 -> 3"]

    def test_a_manager_command_that_exits_non_zero_keeps_its_old_mapping(self, tmp_path, monkeypatch) -> None:
        _fake(tmp_path, monkeypatch, systemctl="exit 1", launchctl="exit 113")
        monkeypatch.delenv(cf._MANAGER_PROBE_OPT_OUT, raising=False)
        assert cf._snapshot_manager_state() == {"systemd": "unavailable", "launchd": "absent"}
        assert _bounded_ps.NOTICES == []


class TestAGiveUpIsVisibleOnAPassingRun:
    def test_the_start_pass_says_when_an_empty_listing_skipped_the_reap(self, tmp_path, monkeypatch) -> None:
        stale = tmp_path / "pytest-of-u" / "pytest-0"
        stale.mkdir(parents=True)
        monkeypatch.setattr(cf, "stale_pytest_roots", lambda *a, **k: [stale])
        monkeypatch.setattr(cf, "_ps_all", lambda: [])
        assert cf._drain_stale_roots_at_start(tmp_path / "pytest-of-u" / "pytest-1") == []
        assert len(_bounded_ps.NOTICES) == 1
        assert "START reap skipped 1 stale pytest root(s)" in _bounded_ps.NOTICES[0]

    def test_a_listing_with_rows_adds_no_notice(self, tmp_path, monkeypatch) -> None:
        stale = tmp_path / "pytest-of-u" / "pytest-0"
        stale.mkdir(parents=True)
        monkeypatch.setattr(cf, "stale_pytest_roots", lambda *a, **k: [stale])
        monkeypatch.setattr(cf, "_ps_all", lambda: [(1, "/sbin/launchd")])
        cf._drain_stale_roots_at_start(tmp_path / "pytest-of-u" / "pytest-1")
        assert _bounded_ps.NOTICES == []

    def test_a_worker_hands_its_notices_to_the_controller(self) -> None:
        _bounded_ps.add_notice("worker line")
        config = type("Config", (), {"workeroutput": {}})()
        _bounded_ps.publish_worker_notices(config)
        assert config.workeroutput["probe_notices"] == ["worker line"]
        _bounded_ps.NOTICES.clear()
        node = type("Node", (), {"workeroutput": {"probe_notices": ["worker line", "other"]}})()
        cf.pytest_testnodedown(node, None)
        assert _bounded_ps.NOTICES == ["worker line", "other"]
        assert _bounded_ps.publish_worker_notices(type("Serial", (), {})()) is None  # no workeroutput: nothing to publish

    def test_the_conftest_summary_hook_prints_each_notice_once_with_a_count(self) -> None:
        _bounded_ps.add_notice("gave up on `ps`")
        _bounded_ps.add_notice("gave up on `ps`")
        _bounded_ps.add_notice("other")
        lines: list[str] = []
        reporter = type("Reporter", (), {"write_line": lambda self, line, **k: lines.append(line)})()
        cf.pytest_terminal_summary(reporter, 0, type("Config", (), {})())
        assert lines[:2] == ["nexus test probe: gave up on `ps` (x2)", "nexus test probe: other"]

    def test_a_passing_session_with_a_give_up_in_setup_shows_it_in_the_terminal_summary(self, tmp_path, monkeypatch) -> None:
        """A tiny project whose session fixture forces a give-up while everything passes. pytest's capture swallows
        a structlog warning raised there; the summary line is written to the terminal reporter and is not."""
        _fake(tmp_path, monkeypatch, hang=_HANG)
        project = tmp_path / "proj"
        project.mkdir()
        (project / "conftest.py").write_text(
            "import pytest\n"
            "from tests import _bounded_ps\n"
            "from tests.conftest import pytest_terminal_summary  # the real hook\n\n"
            "@pytest.fixture(scope='session', autouse=True)\n"
            "def _forced_give_up():\n"
            "    _bounded_ps.bounded_run(['hang'], timeout=0.5)\n"
        )
        (project / "test_ok.py").write_text("def test_ok():\n    assert True\n")
        env = {**os.environ, "PYTHONPATH": str(_REPO_ROOT), "NX_TEST_T2_SUBSTRATE": "none", "PYTHONDONTWRITEBYTECODE": "1"}
        run = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", "--rootdir", str(project)],
            cwd=project, env=env, capture_output=True, text=True, timeout=120, check=False,
        )
        assert run.returncode == 0, run.stdout + run.stderr
        assert "1 passed" in run.stdout
        assert "nexus test probe: gave up on `hang` after 0.5s" in run.stdout


class TestTheExecProbeStillFailsWhenTheScriptCannotRun:
    """A noexec mount or a security module refuses the spawn itself (EACCES); it does not exit 126. That is a
    failure of the run dir, never a no-verdict give-up (only a timeout is)."""

    @staticmethod
    def _real_unexecutable(monkeypatch) -> None:
        real_chmod = Path.chmod

        def no_exec(self, mode, *a, **k):
            return real_chmod(self, 0o600 if self.name == ".exec-probe.sh" else mode, *a, **k)

        monkeypatch.setattr(Path, "chmod", no_exec)

    def test_a_script_the_kernel_refuses_fails_the_probe_and_leaves_no_dir(self, tmp_path, monkeypatch) -> None:
        self._real_unexecutable(monkeypatch)
        with pytest.raises(PermissionError, match="cannot run"):
            tmp_root.make_run_dir(tmp_path / "root")
        assert list((tmp_path / "root").iterdir()) == []
        assert len(_bounded_ps.NOTICES) == 1 and "could not start" in _bounded_ps.NOTICES[0]

    def test_a_spawn_that_raises_permission_error_fails_the_same_way(self, tmp_path, monkeypatch) -> None:
        real_popen = _bounded_ps.subprocess.Popen

        def refuse(argv, *a, **k):
            if str(argv[0]).endswith(".exec-probe.sh"):
                raise PermissionError(13, "Permission denied", argv[0])
            return real_popen(argv, *a, **k)

        setattr_in(monkeypatch, (_bounded_ps,), "subprocess.Popen", refuse)
        with pytest.raises(PermissionError, match="cannot run"):
            tmp_root.make_run_dir(tmp_path / "root")
        assert list((tmp_path / "root").iterdir()) == []

    def test_a_probe_that_times_out_is_no_verdict_and_a_working_script_passes(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(tmp_root, "_EXEC_PROBE_TIMEOUT_S", 1.0)
        real_popen = _bounded_ps.subprocess.Popen

        def hang(argv, *a, **k):
            if str(argv[0]).endswith(".exec-probe.sh"):
                return real_popen(["sleep", "600"], *a, **k)
            return real_popen(argv, *a, **k)

        with monkeypatch.context() as m:
            setattr_in(m, (_bounded_ps,), "subprocess.Popen", hang)
            run = tmp_root.make_run_dir(tmp_path / "root")
        assert run.is_dir()
        assert len(_bounded_ps.NOTICES) == 1 and "gave up on" in _bounded_ps.NOTICES[0]
        assert tmp_root.make_run_dir(tmp_path / "root").is_dir()
