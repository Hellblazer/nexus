# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real processes behind scripts/stress_new_tests.py (nexus-zzbtl.8): the busy-loop burners and the runner that kills a run's whole group.

Split from test_stress_new_tests.py, which holds the rest. A handful of sleeping or spinning children, no fakes.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import _stress_repeat as repeat_plugin
import stress_new_tests as stress
from tests._child_process import pid_alive, signal_group
from tests._module_seam import setattr_in
from tests._settle import settle

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_the_real_burners_spin_until_stopped_and_are_gone_after() -> None:
    procs = stress.start_burners(3)
    try:
        assert len(procs) == 3 and all(p.poll() is None for p in procs)
    finally:
        stress.stop_burners(procs)
    assert all(p.poll() is not None for p in procs)


def test_a_burner_start_that_fails_part_way_stops_the_ones_it_started(monkeypatch: pytest.MonkeyPatch) -> None:
    real, made = subprocess.Popen, []

    def flaky(*args, **kwargs):  # type: ignore[no-untyped-def]
        if len(made) == 2:
            raise OSError("fork failed")
        made.append(real(*args, **kwargs))
        return made[-1]

    setattr_in(monkeypatch, stress, "subprocess.Popen", flaky)
    with pytest.raises(OSError, match="fork failed"):
        stress.start_burners(4)
    assert len(made) == 2 and all(p.poll() is not None for p in made), "no burner is left spinning"


def test_a_burner_ends_by_itself_when_its_parent_dies() -> None:
    script = ("import os, sys; sys.path.insert(0, %r); import stress_new_tests as s; "
              "procs = s.start_burners(1); print(procs[0].pid, flush=True); os._exit(0)" % str(REPO_ROOT / "scripts"))
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, check=True)
    pid = int(done.stdout.split()[0])
    settle(lambda: pid_alive(pid), 10.0, what="an orphaned burner")


def test_stopping_burners_ignores_what_is_not_a_process_and_still_stops_the_rest_after_one_already_gone() -> None:
    procs = stress.start_burners(2)
    signal_group(procs[0], signal.SIGKILL)
    procs[0].wait(timeout=10)
    stress.stop_burners([object(), *procs])
    assert all(p.poll() is not None for p in procs) and procs[1].returncode == -signal.SIGKILL, "the second one was killed, not left spinning"


def test_sigterm_and_sighup_both_end_the_run_through_systemexit() -> None:
    before = (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP))
    restore = stress.install_term_handlers()
    try:
        for number in (signal.SIGTERM, signal.SIGHUP):
            with pytest.raises(SystemExit):
                signal.getsignal(number)(number, None)  # type: ignore[operator]
    finally:
        restore()
    assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)) == before


def test_the_real_runner_ends_a_run_past_its_timeout_with_exit_124(tmp_path: Path) -> None:
    done = stress.make_runner(1)([sys.executable, "-c", "import time; time.sleep(60)"], dict(os.environ), tmp_path)
    assert done.returncode == 124 and "killed after 1s" in done.output
    ok = stress.make_runner(30)([sys.executable, "-c", "print('hi')"], dict(os.environ), tmp_path)
    assert (ok.returncode, ok.output.strip()) == (0, "hi")


def test_the_timeout_kill_reaches_a_grandchild_in_the_runs_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_file = tmp_path / "grandchild.pid"
    # The child is slow on purpose (1.5 s, longer than the run's 1 s timeout): the timeout must start only once the child has
    # recorded its grandchild, or a loaded box kills the group before there is a second member and the pidfile is never written.
    script = ("import subprocess, sys, time; time.sleep(1.5); g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
              f"open({str(pid_file)!r}, 'w').write(str(g.pid)); time.sleep(60)")
    real_popen = subprocess.Popen

    def popen_then_wait(*args, **kwargs):  # type: ignore[no-untyped-def]
        child = real_popen(*args, **kwargs)
        settle(lambda: not (pid_file.exists() and pid_file.read_text()), 30.0, what="the child's grandchild pidfile")
        return child

    setattr_in(monkeypatch, stress, "subprocess.Popen", popen_then_wait)
    done = stress.make_runner(1)([sys.executable, "-c", script], dict(os.environ), tmp_path)
    setattr_in(monkeypatch, stress, "subprocess.Popen", real_popen)
    assert done.returncode == 124
    grandchild = int(pid_file.read_text())
    settle(lambda: pid_alive(grandchild), 10.0, what="the grandchild (killing the child alone leaves it running)")


def test_a_stray_process_holding_the_pipe_open_cannot_hang_the_runner_after_the_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stress, "KILL_DRAIN_S", 1)
    script = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'], start_new_session=True); "
              "time.sleep(60)")
    started = time.monotonic()
    done = stress.make_runner(1)([sys.executable, "-c", script], dict(os.environ), tmp_path)
    assert done.returncode == 124 and time.monotonic() - started < 6


# ── the repeating plugin, in a real pytest session (nexus-zzbtl.26) ─────────

SAMPLES = ["test_x", "test_x[stressrun3]", "test_x[a-stressrun12]", "test_x[stressrun3-b]", "test_x[a-stressrun3-b]", "test_x[stressrun-a]"]


def test_the_script_and_the_plugin_read_a_repetition_id_the_same_way() -> None:
    assert [repeat_plugin.run_of(n) for n in SAMPLES] == [None, 3, 12, 3, 3, None]
    assert [(m := stress._RUN.search(n)) and int(m.group(1)) for n in SAMPLES] == [None, 3, 12, 3, 3, None]
    assert [stress._without_run(n) for n in SAMPLES] == [repeat_plugin.without_run(n) for n in SAMPLES]
    assert [stress._without_run(n) for n in SAMPLES] == ["test_x", "test_x", "test_x[a]", "test_x[b]", "test_x[a-b]", "test_x[stressrun-a]"]


_CONFTEST = ("import os, pytest\n\n\n@pytest.fixture(scope='session')\ndef engine():\n"
             "    with open(os.environ['BOOTS'], 'a') as f:\n        f.write('boot\\n')\n    yield 1\n")
_ALPHA = ("import os, pytest\n\npytestmark = pytest.mark.integration\n\n\n"
          "def test_one(engine):\n    open(os.environ['ORDER'], 'a').write('alpha.one\\n')\n\n\n"
          "@pytest.mark.parametrize('a', ['x', 'y'])\ndef test_two(engine, a):\n    open(os.environ['ORDER'], 'a').write(f'alpha.two.{a}\\n')\n")
#: test_three fails on its FAIL_AT-th call of the session (the run it is in, as it is called once a run).
_BETA = ("import os, pytest\n\npytestmark = pytest.mark.integration\n\n\n"
         "def test_three(engine):\n    order = os.environ['ORDER']\n    open(order, 'a').write('beta.three\\n')\n"
         "    calls = open(order).read().splitlines().count('beta.three')\n    assert calls != int(os.environ.get('FAIL_AT', '0'))\n")


def _real_session(tmp_path: Path, runs: int, env_extra: dict[str, str], extra: dict[str, str] | None = None) -> tuple[Path, Path, Path, list[str], subprocess.CompletedProcess]:
    work = tmp_path / "session"
    (work / "tests").mkdir(parents=True)
    for name, body in {"conftest.py": _CONFTEST, "test_alpha.py": _ALPHA, "test_beta.py": _BETA, **(extra or {})}.items():
        (work / "tests" / name).write_text(body)
    files = ["tests/test_alpha.py", "tests/test_beta.py", *(f"tests/{n}" for n in (extra or {}) if n.startswith("test_"))]
    junit, boots, order = work / "j.xml", work / "boots", work / "order"
    command = stress.integration_command(files, junit, sys.executable, repeat=runs)
    done = subprocess.run(command, cwd=work, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL,
                          env={**os.environ, "PYTHONPATH": str(REPO_ROOT / "scripts"), "BOOTS": str(boots), "ORDER": str(order), "NX_TEST_SIGNAL_FENCE": "off",
                               **env_extra})
    return junit, boots, order, files, done


def test_a_real_session_boots_once_runs_every_test_run_by_run_and_the_junit_reads_back_per_run(tmp_path: Path) -> None:
    junit, boots, order, files, done = _real_session(tmp_path, 5, {})
    assert done.returncode == 0, done.stdout + done.stderr
    assert boots.read_text().splitlines() == ["boot"], "the session fixture, the engine's stand-in, was set up once for five runs"
    assert order.read_text().splitlines() == ["alpha.one", "alpha.two.x", "alpha.two.y", "beta.three"] * 5, "run by run, not test by test"
    reads = stress.read_junit_runs(junit, files, 5)
    assert len(reads) == 5
    for read in reads:
        assert read.per_file["tests/test_alpha.py"]["passed"] == 3 and read.per_file["tests/test_beta.py"]["passed"] == 1 and read.failed == []
    assert stress.read_junit(junit, files).cases == 20 and len({c.get("name") for c in stress._testcases(junit)}) == 20, "ids are unique, nothing is merged"


def test_a_failure_in_one_repetition_of_a_real_session_lands_in_that_run_under_the_tests_own_name(tmp_path: Path) -> None:
    junit, boots, order, files, done = _real_session(tmp_path, 4, {"FAIL_AT": "3"})
    assert done.returncode == 1
    reads = stress.read_junit_runs(junit, files, 4)
    assert [r.failed for r in reads] == [[], [], ["tests/test_beta.py::test_three"], []]
    assert [r.per_file["tests/test_beta.py"]["failed"] for r in reads] == [0, 0, 1, 0] and boots.read_text().splitlines() == ["boot"]


_UNITTEST = ("import unittest, pytest\n\npytestmark = pytest.mark.integration\n\n\n"
             "class Legacy(unittest.TestCase):\n    def test_legacy(self):\n        self.assertTrue(True)\n")


def test_a_real_unittest_case_is_not_repeated_and_the_session_reads_as_a_case_count_gap(tmp_path: Path) -> None:
    junit, boots, order, files, done = _real_session(tmp_path, 4, {}, {"test_legacy.py": _UNITTEST})
    assert done.returncode == 0, done.stdout + done.stderr
    reads = stress.read_junit_runs(junit, files, 4)
    legacy = "tests/test_legacy.py"
    assert [sum(r.per_file[legacy].values()) for r in reads] == [1, 0, 0, 0], "pytest_generate_tests does not run for it: one case, in run 1"
    assert stress.case_gaps(reads, files) == {n: [f"{legacy} (0 cases in run {n}, 1 in run 1)"] for n in (2, 3, 4)}
    assert [sum(r.per_file["tests/test_alpha.py"].values()) for r in reads] == [3, 3, 3, 3]
