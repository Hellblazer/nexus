# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/watched_pytest.py`` turns a hung or killed remote run into a loud, named failure (nexus-hlvg1).

Each case runs the real script over a real pytest subprocess on a generated test file.
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests._child_process import terminal_signals_default

SCRIPT = Path(__file__).parent.parent / "scripts" / "watched_pytest.py"
spec = importlib.util.spec_from_file_location("watched_pytest", SCRIPT)
assert spec is not None and spec.loader is not None
wp = importlib.util.module_from_spec(spec)
sys.modules["watched_pytest"] = wp  # dataclass field types resolve through sys.modules
spec.loader.exec_module(wp)

_HANG = '''
import os, subprocess, sys, time
def test_fast():
    pass
def test_hangs():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    open(os.environ["GRANDCHILD_PID_FILE"], "w").write(str(child.pid))
    time.sleep(120)
'''


def _watch(tmp_path: Path, body: str, *extra: str, env: dict[str, str] | None = None,
           pytest_args: tuple[str, ...] = ()) -> tuple[int, dict, str]:
    (tmp_path / "test_case.py").write_text(body)
    status = tmp_path / "status.json"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--log", str(tmp_path / "run.log"), "--status", str(status),
         "--cwd", str(tmp_path), "--no-notify", *extra, "--",
         sys.executable, "-m", "pytest", "test_case.py", "-p", "no:cacheprovider", "-o", "addopts=", *pytest_args],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "NX_TEST_T2_SUBSTRATE": "none", **(env or {})},
    )
    return proc.returncode, json.loads(status.read_text()), proc.stdout


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def test_a_passing_run_reports_passed_and_exits_zero(tmp_path: Path) -> None:
    code, status, out = _watch(tmp_path, "def test_ok():\n    pass\n")
    assert (code, status["state"], status["exit_code"]) == (0, "passed", 0), out
    assert "-v" in status["command"]


def test_a_failing_run_keeps_pytests_exit_code(tmp_path: Path) -> None:
    code, status, _ = _watch(tmp_path, "def test_bad():\n    assert False\n")
    assert (code, status["state"]) == (1, "failed")


@pytest.mark.skipif(sys.platform == "win32", reason="the grandchild probe uses os.kill(pid, 0), which is CTRL_C_EVENT on Windows")
def test_a_hang_is_killed_with_its_tree_and_the_test_is_named(tmp_path: Path) -> None:
    pid_file = tmp_path / "grandchild.pid"
    t0 = time.monotonic()
    # The stall clock starts with the watcher, so the nested interpreter's silent start
    # (imports, plugins, collection) counts against it. 3 s was too tight on a loaded shard:
    # the kill landed before pytest printed anything, so no test was named (nexus-npbum,
    # CI 39341824865 shard 6). 10 s covers that start and still fires long before the
    # test's own 120 s sleep.
    code, status, out = _watch(tmp_path, _HANG, "--stall", "10", "--faulthandler-timeout", "1",
                               env={"GRANDCHILD_PID_FILE": str(pid_file)})
    assert time.monotonic() - t0 < 60, "the watchdog must fire in seconds, not wait for the test"
    assert (code, status["state"]) == (wp.EXIT_STALLED, "stalled"), out
    assert status["current_test"] == "test_case.py::test_hangs", out
    assert "test_case.py::test_hangs" in out
    log = (tmp_path / "run.log").read_text()
    assert "Timeout (0:00:01)!" in log, "faulthandler must dump the stacks before the kill"
    grandchild = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(grandchild), "the kill must take the whole process tree"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX arm: a raw SIGINT death stands in for the Windows console break")
def test_a_run_killed_by_a_console_ctrl_event_is_named_as_that(tmp_path: Path) -> None:
    body = ("import os, signal\ndef test_breaks():\n"
            "    signal.signal(signal.SIGINT, signal.SIG_DFL)\n    os.kill(os.getpid(), signal.SIGINT)\n")
    code, status, out = _watch(tmp_path, body)
    assert (code, status["state"]) == (wp.EXIT_CONSOLE_BREAK, "console_break"), out
    assert status["current_test"] == "test_case.py::test_breaks"


@pytest.mark.parametrize("code", [0xC000013A, 0xC000013A - (1 << 32)])
def test_windows_status_control_c_exit_is_a_console_break(code: int) -> None:
    assert wp.classify(code, stalled=False, over_total=False) == ("console_break", wp.EXIT_CONSOLE_BREAK)


def test_max_total_caps_a_run_that_keeps_talking(tmp_path: Path) -> None:
    body = "import time\ndef test_chatty():\n    for _ in range(600):\n        print('x', flush=True)\n        time.sleep(0.1)\n"
    code, status, _ = _watch(tmp_path, body, "--max-total", "3", "--stall", "30")
    assert (code, status["state"]) == (wp.EXIT_MAX_TOTAL, "timeout")


@pytest.mark.parametrize("quiet", [["-q"], ["-qq"], ["-qqq"], ["--quiet"], ["--quiet", "--quiet"], ["--qui"], ["-xq"], ["-qx"], ["-qk"]])
def test_quiet_output_is_refused(quiet: list[str]) -> None:
    with pytest.raises(ValueError, match="-q"):
        wp.build_command(["pytest", "t.py", *quiet], 10)


@pytest.mark.parametrize("command", [
    ["pytest", "-k", "quick", "-m", "not q", "-rfE", "--tb=short", "-p", "no:cacheprovider", "-o", "addopts=", "-x"],
    ["pytest", "-kquick"], ["pytest", "-kquery"], ["pytest", "-mquick"], ["pytest", "-xkquick"], ["pytest", "-n4", "-kq"],
])
def test_a_q_inside_an_option_value_is_not_quiet(command: list[str]) -> None:
    assert wp.build_command(command, 10)[:len(command)] == command


@pytest.mark.parametrize("command", [
    ["uv", "run", "pytest", "-n", "8"],
    ["/venv/bin/pytest", "-n", "auto", "-p", "no:cacheprovider", "-o", "addopts="],
    ["uv", "run", "pytest", "--deselect", "tests/test_x.py::test_y", "--durations", "10", "--dist", "loadfile"],
])
def test_a_command_with_no_selection_gets_the_full_suite_hint(command: list[str]) -> None:
    # nexus-clmlb: option VALUES (8, addopts=, no:cacheprovider, a --deselect node id, 10, loadfile)
    # are not a selection.
    assert wp.selection_hint(command) == wp.SELECTION_HINT


@pytest.mark.parametrize("command", [
    ["uv", "run", "pytest", "tests/test_watched_pytest.py", "-n", "8"],
    ["uv", "run", "pytest", "-n", "8", "tests/db/test_x.py::test_y"],
    ["uv", "run", "pytest", "-k", "fan_in"],
    ["uv", "run", "pytest", "-kfan_in"],
    ["uv", "run", "pytest", "-m", "lint", "-o", "addopts=", "-n", "8"],
    ["uv", "run", "pytest", "--lf", "-n", "8"],
    ["uv", "run", "pytest", "--sw"],
    ["uv", "run", "python", "-m", "pytest", "tests/"],
    ["python", "scripts/something.py"],
])
def test_a_command_that_selects_tests_gets_no_hint(command: list[str]) -> None:
    assert wp.selection_hint(command) is None


def test_the_hint_is_printed_and_the_run_still_goes_ahead(tmp_path: Path) -> None:
    out = io.StringIO()
    status = tmp_path / "s.json"
    args = wp.parse_args(["--log", str(tmp_path / "l"), "--status", str(status), "--no-notify",
                          "--", sys.executable, "-m", "pytest", "--version"])
    code = wp.run(args, out)
    assert f"watched_pytest: {wp.SELECTION_HINT}" in out.getvalue()
    # The run went ahead: pytest itself ran and wrote its version line, and the status says so.
    assert code == 0, out.getvalue()
    assert "pytest" in (tmp_path / "l").read_text()
    assert json.loads(status.read_text())["state"] == "passed"


def test_the_watcher_ignores_console_ctrl_only_on_windows() -> None:
    """On Windows the watcher must outlive the break that killed the run, or nobody
    reports it. On POSIX it must not ignore SIGINT: the child would inherit that."""
    # A run started with '&' from a non-interactive shell inherits SIGINT=SIG_IGN;
    # start from the default so the assertion checks the function, not the inheritance.
    with terminal_signals_default():
        wp._ignore_console_ctrl()
        ignored = signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    assert ignored is (sys.platform == "win32")


def test_the_hung_test_is_tracked_from_v_lines() -> None:

    watch = wp._Watch(io.StringIO())
    watch.feed("t.py::test_a PASSED                                     [ 50%]\n")
    assert watch.current_test is None
    watch.feed("t.py::test_b \n")
    assert watch.current_test == "t.py::test_b"
    watch.feed("t.py::test_b FAILED                                     [100%]\n")
    assert watch.current_test is None
    # pytest leaves the line open while the test runs: the hang sits there.
    watch.feed("t.py::test_c ")
    assert watch.current_test == "t.py::test_c"


def _final(**fields: object) -> "wp.Status":
    return wp.Status(state=str(fields.pop("state", "failed")), command=["pytest"], started_at=0.0,
                     exit_code=int(fields.pop("exit_code", 1)), elapsed_s=3.0, **fields)  # type: ignore[arg-type]


def _fed(text: str) -> "wp._Watch":
    watch = wp._Watch(io.StringIO())
    for i in range(0, len(text), 7):  # odd chunks: a header or a nodeid can be cut anywhere
        watch.feed(text[i:i + 7])
    return watch


def _verdict(watch: "wp._Watch", **fields: object) -> "wp.Status":
    failed, errors, n_failed, n_error = watch.failures()
    return _final(current_test=watch.snapshot()[1], failed_tests=failed, error_tests=errors,
                  failed_count=n_failed, error_count=n_error, **fields)


_WARNS = """\
=============================== warnings summary ===============================
t.py::test_warns
  /x/t.py:3: UserWarning: careful
"""
_SHORT = """\
=========================== short test summary info ============================
FAILED t.py::test_bad - assert 0
FAILED t.py::test_worse[1] - assert 0
ERROR t.py::test_setup - RuntimeError
FAILED t.py::test_fourth - assert 0
========= 3 failed, 1 passed, 1 warning, 1 error in 0.10s =========
"""
_V_RUN = ("t.py::test_warns PASSED  [ 20%]\nt.py::test_bad FAILED  [ 40%]\nt.py::test_worse[1] FAILED  [ 60%]\n"
          "t.py::test_setup ERROR  [ 80%]\nt.py::test_fourth FAILED  [100%]\n")


def test_a_passing_run_with_a_warnings_summary_names_no_test() -> None:
    watch = _fed("t.py::test_warns PASSED [100%]\n" + _WARNS + "=== 1 passed, 1 warning in 0.10s ===\n")
    assert watch.snapshot()[1] is None
    assert watch.failures() == ([], [], 0, 0)


def test_a_failed_run_names_its_failures_not_the_warnings_test() -> None:
    watch = _fed(_V_RUN + "=== FAILURES ===\n___ test_bad ___\n" + _WARNS + _SHORT)
    assert wp._summary(_verdict(watch)) == (
        "failed (exit 1) after 3s: 3 failed, 1 error: t.py::test_bad, t.py::test_worse[1], t.py::test_fourth (+1 more)")


def test_failed_and_error_lines_are_counted_apart_and_a_disagreeing_name_list_is_dropped() -> None:
    names = _fed(_V_RUN + _SHORT)
    assert names.failures()[:2] == (["t.py::test_bad", "t.py::test_worse[1]", "t.py::test_fourth"], ["t.py::test_setup"])
    # a short summary of 3 names under a counts line that says 2 failed: the names came from somewhere else
    lied = _fed(_V_RUN + _SHORT.replace("3 failed", "2 failed"))
    assert lied.failures() == ([], ["t.py::test_setup"], 2, 1)
    assert wp._summary(_verdict(lied)).endswith(": 2 failed, 1 error: t.py::test_setup")


def test_ansi_coloured_headers_and_lines_are_read_like_plain_ones() -> None:
    coloured = "".join(f"\x1b[33m{line}\x1b[0m\n" for line in (_V_RUN + _WARNS + _SHORT).splitlines())
    watch = _fed(coloured)
    assert watch.snapshot()[1] is None
    assert watch.failures()[0] == ["t.py::test_bad", "t.py::test_worse[1]", "t.py::test_fourth"]
    assert watch.last_summary() == "3 failed, 1 passed, 1 warning, 1 error in 0.10s"


def test_a_test_id_with_spaces_is_named_whole() -> None:
    watch = _fed("t.py::test_x[a b] FAILED  [ 50%]\nt.py::test_y[d e] FAILED  [100%]\n"
                 "=== short test summary info ===\nFAILED t.py::test_x[a b] - boom\nFAILED t.py::test_y[d e]\n"
                 "=== 2 failed in 0.1s ===\n")
    assert watch.failures()[0] == ["t.py::test_x[a b]", "t.py::test_y[d e]"]


_XDIST = """\
[gw0] [ 25%] PASSED t.py::test_warns
[gw1] [ 50%] FAILED t.py::test_bad
""" + _WARNS + """\
=========================== short test summary info ============================
FAILED t.py::test_bad - assert 0
======================== 1 failed, 1 passed, 1 warning in 0.30s ========================
"""


def test_the_xdist_shape_names_the_failure_and_no_running_test() -> None:
    watch = _fed(_XDIST)
    assert wp._summary(_verdict(watch)) == "failed (exit 1) after 3s: 1 failed: t.py::test_bad"


_PRINTED_HEADERS = {
    "warnings": ("def test_printer():\n    print('\\n' + '=' * 30 + ' warnings summary ' + '=' * 30, flush=True)\n"
                 "def test_hang():\n    time.sleep(60)\n"),
    "session-start": ("def test_hang():\n    print('\\n' + '=' * 25 + ' test session starts ' + '=' * 25, flush=True)\n"
                      "    time.sleep(60)\n"),
}


@pytest.mark.parametrize("shape", sorted(_PRINTED_HEADERS))
def test_a_header_a_test_printed_mid_run_does_not_hide_the_hung_test(tmp_path: Path, shape: str) -> None:
    # The critic's repros (-s): a test prints an end-section or session-start header at the start of a line while the run is
    # live. The stall report must still name the hung test, as it did before the header handling existed.
    code, status, out = _watch(tmp_path, "import time\n" + _PRINTED_HEADERS[shape], "--stall", "10",
                               "--faulthandler-timeout", "1", pytest_args=("-s",))
    assert (code, status["state"]) == (wp.EXIT_STALLED, "stalled"), out
    assert status["current_test"] == "test_case.py::test_hang", out
    assert "in test_case.py::test_hang" in out


_FAILING = (
    "import warnings\n"
    "def test_warns():\n    warnings.warn('careful')\n"
    "def test_bad():\n    assert 0\n"
)


def test_a_real_failing_run_with_a_warning_names_the_failed_test(tmp_path: Path) -> None:
    code, status, out = _watch(tmp_path, _FAILING)
    assert code == 1
    assert (status["failed_tests"], status["failed_count"], status["current_test"]) == (["test_case.py::test_bad"], 1, None)
    verdict = out.split("watched_pytest:")[-1]
    assert "1 failed: test_case.py::test_bad" in verdict and "test_warns" not in verdict


def test_a_real_passing_run_with_a_warning_reports_no_test_and_no_failures(tmp_path: Path) -> None:
    code, status, out = _watch(tmp_path, _FAILING.split("def test_bad")[0])
    assert code == 0 and status["state"] == "passed"
    assert (status["current_test"], status["failed_tests"], status["error_tests"]) == (None, [], [])
    assert out.split("watched_pytest:")[-1].strip().startswith("passed (exit 0) after")
    assert " in test_case" not in out


#: pytest prints short-summary messages untruncated and UNINDENTED when $CI or $BUILD_NUMBER is non-empty
#: (``_pytest.compat.running_on_ci``), so a failure message that carries a nested pytest run's stdout puts that run's own
#: ``=== short test summary info ===``, ``FAILED inner...`` and ``=== 2 failed in ... ===`` lines at column 0 in the outer short
#: summary. Each case runs in both modes, set here rather than inherited from whoever runs the suite (develop CI sets CI=true).
_CI_MODES = {"ci-off": {"CI": "", "BUILD_NUMBER": ""}, "ci-on": {"CI": "true", "BUILD_NUMBER": ""}}
#: How the failing test hands the nested run's stdout to pytest.
_CARRIERS = {
    "print-then-assert": "    print(r.stdout)\n    assert r.returncode == 0\n",
    "raise": "    raise AssertionError(r.stdout)\n",
    "pytest-fail": "    pytest.fail(r.stdout)\n",
}


def _nested_body(carrier: str) -> str:
    return (
        "import subprocess, sys\n"
        "import pytest\n"
        "def test_runs_nested_pytest():\n"
        "    open('inner_t.py', 'w').write('def test_inner_fail(): assert 0\\ndef test_inner_two(): assert 0\\n')\n"
        "    r = subprocess.run([sys.executable, '-m', 'pytest', 'inner_t.py', '-v', '-p', 'no:cacheprovider', '-rA', '-o', 'addopts='],\n"
        "                       capture_output=True, text=True)\n"
        + _CARRIERS[carrier] +
        "def test_real_second(): assert 0\n"
    )


def _assert_only_the_real_failures(code: int, status: dict, out: str) -> None:
    assert code == 1
    assert status["failed_tests"] == ["test_case.py::test_runs_nested_pytest", "test_case.py::test_real_second"], out
    assert status["summary"].startswith("2 failed in "), status["summary"]
    assert (status["failed_count"], status["error_tests"], status["error_count"]) == (2, [], 0)
    assert "inner" not in out.split("watched_pytest:")[-1]


@pytest.mark.parametrize("ci", sorted(_CI_MODES))
@pytest.mark.parametrize("carrier", sorted(_CARRIERS))
def test_nested_pytest_output_in_a_failing_tests_message_names_only_the_real_failures(
        tmp_path: Path, carrier: str, ci: str) -> None:
    # The nested run fails 2 tests and the outer run fails 2, so a wrong list of nested names also passes the count check.
    _assert_only_the_real_failures(*_watch(tmp_path, _nested_body(carrier), env=_CI_MODES[ci]))


def test_nested_pytest_output_under_xdist_names_only_the_real_failures(tmp_path: Path) -> None:
    pytest.importorskip("xdist")
    code, status, out = _watch(tmp_path, _nested_body("raise"), env=_CI_MODES["ci-on"], pytest_args=("-n", "2"))
    status["failed_tests"].sort(key=lambda name: name != "test_case.py::test_runs_nested_pytest")  # workers finish in any order
    _assert_only_the_real_failures(code, status, out)


_INHERITED_CHILD = (
    "import subprocess, sys\n"
    "def test_only(tmp_path):\n"
    "    (tmp_path / 'inner_t.py').write_text('def test_i1(): assert 0\\ndef test_i3(): pass\\n')\n"
    "    subprocess.run([sys.executable, '-m', 'pytest', 'inner_t.py', '-p', 'no:cacheprovider', '-o', 'addopts=', '-v'], cwd=tmp_path)\n"
    "    assert 0\n"
)


@pytest.mark.parametrize("capture", ["-s", "--capture=sys"])
def test_a_nested_run_that_inherits_the_console_does_not_name_its_tests(tmp_path: Path, capture: str) -> None:
    # Without capture the child's whole report reaches the outer log in the RUN phase, before the outer's own report headers.
    code, status, out = _watch(tmp_path, _INHERITED_CHILD, env=_CI_MODES["ci-on"], pytest_args=(capture,))
    assert code == 1
    assert (status["failed_tests"], status["failed_count"]) == (["test_case.py::test_only"], 1), out
    assert status["summary"].startswith("1 failed in "), status["summary"]


def test_a_fixture_printing_a_nested_collection_error_does_not_name_the_nested_file(tmp_path: Path) -> None:
    # -rf leaves the short summary without ERROR lines, so the errors come from result lines and collection headers; the nested
    # run's "ERROR collecting inner_t.py" header sits at column 0 in the ERRORS section's captured stdout.
    body = (
        "import subprocess, sys\nimport pytest\n"
        "@pytest.fixture\ndef fx(tmp_path):\n"
        "    (tmp_path / 'inner_t.py').write_text('import nonexistent_zz\\ndef test_i(): pass\\n')\n"
        "    r = subprocess.run([sys.executable, '-m', 'pytest', 'inner_t.py', '-p', 'no:cacheprovider', '-o', 'addopts='],\n"
        "                       cwd=tmp_path, capture_output=True, text=True)\n"
        "    print(r.stdout)\n    raise RuntimeError('x')\n"
        "def test_e(fx): pass\n"
    )
    code, status, out = _watch(tmp_path, body, env=_CI_MODES["ci-on"], pytest_args=("-rf",))
    assert code == 1
    assert (status["error_tests"], status["error_count"], status["failed_tests"]) == (["test_case.py::test_e"], 1, []), out


@pytest.mark.parametrize("workers", [(), ("-n", "2")], ids=["serial", "xdist"])
@pytest.mark.parametrize("style", ["count", "times"])
def test_failures_are_named_under_the_count_and_times_console_styles(tmp_path: Path, style: str, workers: tuple[str, ...]) -> None:
    if workers:
        pytest.importorskip("xdist")
    body = "import pytest\ndef test_a(): assert 0\ndef test_b(): pass\n@pytest.fixture\ndef boom(): raise RuntimeError\ndef test_c(boom): pass\n"
    code, status, out = _watch(tmp_path, body, pytest_args=("-o", f"console_output_style={style}", *workers))
    assert code == 1
    assert (status["failed_tests"], status["failed_count"]) == (["test_case.py::test_a"], 1), out
    assert (status["error_tests"], status["error_count"]) == (["test_case.py::test_c"], 1), out


def test_a_nested_block_that_never_closes_still_leaves_the_runs_own_counts() -> None:
    # The child was killed: its header opens a block with no counts line. The run's own counts line is the stream's last.
    watch = _fed("=== test session starts ===\nt.py::test_a FAILED  [100%]\n=== short test summary info ===\n"
                 "FAILED t.py::test_a - boom\n=== test session starts ===\nFAILED inner.py::test_i\n=== 1 failed in 0.1s ===\n")
    assert (watch.last_summary(), watch.failures()) == ("1 failed in 0.1s", (["t.py::test_a"], [], 1, 0))
    # a closed nested block in the short summary, then more of the run's own report
    closed = _fed("=== test session starts ===\nt.py::test_a FAILED  [ 50%]\nt.py::test_b FAILED  [100%]\n"
                  "=== short test summary info ===\nFAILED t.py::test_a - boom\n=== test session starts ===\n"
                  "inner.py::test_i FAILED  [100%]\n=== ERRORS ===\n___ ERROR collecting inner.py ___\n"
                  "FAILED inner.py::test_i\n=== 1 failed in 0.1s ===\nFAILED t.py::test_b - x\n=== 2 failed in 0.3s ===\n")
    assert (closed.last_summary(), closed.failures()) == ("2 failed in 0.3s", (["t.py::test_a", "t.py::test_b"], [], 2, 0))


def test_a_name_in_the_short_summary_without_a_result_line_is_not_named() -> None:
    # A message lists a FAILED line for a test this session never ran. With one real failure the unevidenced name is left out;
    # with a count of 2 the one evidenced name disagrees and only the count is reported.
    short = ("t.py::test_a FAILED  [ 50%]\n=== short test summary info ===\n"
             "FAILED t.py::test_a - boom\nFAILED inner.py::test_never_ran\n")
    assert _fed(short + "=== 1 failed in 0.1s ===\n").failures() == (["t.py::test_a"], [], 1, 0)
    assert _fed(short + "=== 2 failed in 0.1s ===\n").failures() == ([], [], 2, 0)
    # A result line printed after the report sections began (a nested -v run in a message) is not evidence either.
    late = _fed("t.py::test_a FAILED  [ 50%]\n=== short test summary info ===\nFAILED t.py::test_a - boom\n"
                "inner.py::test_never_ran FAILED  [100%]\nFAILED inner.py::test_never_ran\n=== 2 failed in 0.1s ===\n")
    assert late.failures() == ([], [], 2, 0)


def test_an_error_is_named_by_its_result_line_or_its_collection_header() -> None:
    watch = _fed("t.py::test_setup ERROR  [ 50%]\n=== ERRORS ===\n___ ERROR at setup of test_setup ___\n"
                 "___ ERROR collecting bad.py ___\n=== short test summary info ===\n"
                 "ERROR t.py::test_setup - boom\nERROR bad.py - ImportError\nERROR other.py::test_fake - x\n"
                 "=== 3 errors in 0.1s ===\n")
    assert watch.failures()[1] == []  # three listed, but one has no evidence: the list is dropped against the count of 3
    two = _fed("t.py::test_setup ERROR  [ 50%]\n=== ERRORS ===\n___ ERROR collecting bad.py ___\n"
               "=== short test summary info ===\nERROR t.py::test_setup - boom\nERROR bad.py - ImportError\n"
               "ERROR other.py::test_fake - x\n=== 2 errors in 0.1s ===\n")
    assert two.failures()[1] == ["t.py::test_setup", "bad.py"]  # the unevidenced third is left out and 2 agrees with the count


def test_a_real_collection_error_is_named(tmp_path: Path) -> None:
    code, status, out = _watch(tmp_path, "import module_that_does_not_exist_xyz\ndef test_x(): pass\n")
    assert code != 0
    assert (status["error_tests"], status["error_count"], status["failed_tests"]) == (["test_case.py"], 1, []), out


def test_rf_with_a_fixture_error_falls_back_to_the_error_result_line(tmp_path: Path) -> None:
    body = ("import pytest\n@pytest.fixture\ndef boom(): raise RuntimeError('x')\n"
            "def test_needs_boom(boom): pass\ndef test_fine(): pass\n")
    code, status, out = _watch(tmp_path, body, pytest_args=("-rf",))
    assert code == 1
    assert (status["failed_tests"], status["error_tests"], status["error_count"]) == (
        [], ["test_case.py::test_needs_boom"], 1), out
    assert "1 error: test_case.py::test_needs_boom" in out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX arm: the interrupt is a SIGINT to the pytest process")
def test_an_interrupted_run_names_the_in_flight_test_and_the_earlier_failure(tmp_path: Path) -> None:
    body = ("import os, signal, warnings\n"
            "def test_warns():\n    warnings.warn('careful')\n"
            "def test_a(): assert 0\n"
            "def test_int(): os.kill(os.getpid(), signal.SIGINT)\n"
            "def test_never(): pass\n")
    code, status, out = _watch(tmp_path, body)
    assert status["state"] == "error" and status["current_test"] == "test_case.py::test_int", out
    assert "in test_case.py::test_int; 1 failed: test_case.py::test_a" in out
    assert "test_warns" not in out.split("watched_pytest:")[-1]


def _status(state: str) -> "wp.Status":
    return wp.Status(state=state, command=["pytest"], started_at=0.0, elapsed_s=12.0,
                     exit_code=124, current_test="t.py::test_hangs", detail="no output for 180s",
                     tail=["a", "b", "t.py::test_hangs "])


def test_an_ntfy_url_publishes_text_with_ntfy_headers_over_https() -> None:
    req = wp.notify_request("ntfy://ntfy.example/topic-x?title=Beszel&click=http://hub:8090",
                            _status("stalled"), "qwentescence")
    assert req.full_url == "https://ntfy.example/topic-x"
    assert req.get_method() == "POST"
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["title"] == "Beszel: qwentescence: pytest stalled"
    assert headers["priority"] == "5" and "rotating_light" in headers["tags"]
    assert headers["click"] == "http://hub:8090"
    body = req.data.decode()
    assert "t.py::test_hangs" in body and "no output for 180s" in body
    assert "\na\n" not in f"\n{body}\n", "a named test needs no stack tail in the push"


def test_a_pass_is_low_priority_and_carries_no_tail() -> None:
    req = wp.notify_request("ntfy://ntfy.example/t", _status("passed"), "h")
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["priority"] == "2" and "click" not in headers
    assert "t.py::test_hangs " not in req.data.decode().splitlines()


def test_any_other_url_gets_json() -> None:
    req = wp.notify_request("https://hooks.example/x", _status("failed"), "h")
    payload = json.loads(req.data)
    assert payload["state"] == "failed" and payload["title"] == "h: pytest failed"


def test_the_notify_url_resolves_flag_then_env_then_host_file(tmp_path: Path) -> None:
    config = tmp_path / "notify-url"
    assert wp.resolve_notify_url(None, env={}, config=config) is None
    config.write_text("ntfy://from-file/t\n")
    assert wp.resolve_notify_url(None, env={}, config=config) == "ntfy://from-file/t"
    env = {"WATCHED_PYTEST_NOTIFY_URL": "ntfy://from-env/t"}
    assert wp.resolve_notify_url(None, env=env, config=config) == "ntfy://from-env/t"
    assert wp.resolve_notify_url("ntfy://flag/t", env=env, config=config) == "ntfy://flag/t"


def test_a_failed_notify_never_echoes_the_private_topic() -> None:
    problem = wp._notify("ntfy://127.0.0.1:1/secret-topic", _status("stalled"))
    assert problem is not None and "secret-topic" not in problem


def test_hand_run_outputs_at_the_worktree_root_are_ignored_by_git() -> None:
    """lab-remote --fetch brings a run's status file back to the worktree root, and a
    commit that builds its paths from git status took one along (nexus-0asrr).
    The defaults come from the script itself, so renaming one without
    the ignore rule goes red here."""
    root = SCRIPT.parent.parent
    defaults = wp.parse_args(["--", "true"])
    outputs = [defaults.status, defaults.log, "suite_status.json", "lab-out/report.json"]
    tracked = [".test_durations.json", "tests/fixtures/pci_status_bodies.json"]
    probe = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "--no-index", *outputs, *tracked],
        capture_output=True, text=True, check=False,
    )
    ignored = set(probe.stdout.split())
    assert ignored >= set(outputs), f"not ignored: {sorted(set(outputs) - ignored)}"
    assert not ignored & set(tracked), f"rule too wide, ignores {sorted(ignored & set(tracked))}"
