# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/lab-preflight: tell ``lab-remote`` before dispatch that a run would exit 75 at once (labrun-0uy.2.4).

Real files under ``tmp_path`` and real pids; nothing patches the stdlib. The drift tests compare the script's
copied constants and verdicts with the conftest / lease code they were read from, so a change there turns this
file red instead of letting the script disagree with the run it predicts.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

from tests import _suite_lease as suite_lease_module
from tests import _substrate_preflight
from tests import conftest as root_conftest
from tests.db import _service_fixture

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "lab-preflight"
JAR_REL = Path("service/target/nexus-service-1.0-SNAPSHOT.jar")
PYTEST_ARGV = ["uv", "run", "pytest", "-n", "auto", "tests/test_x.py"]


def _load(path: Path = SCRIPT) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("lab_preflight_under_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def lp() -> ModuleType:
    return _load()


#: The service tree of a fake checkout: every kind of file the session start's staleness test reads or leaves out.
SOURCES_COUNTED = [  # under tests/db/_service_fixture.py _SERVICE_SRC_DIRS: a newer one makes the jar STALE
    "service/src/main/java/nexus/A.java",
    "service/src/main/resources/db/changelog/001.xml",
    "service/src/main/resources/db/vendor/ddl_utils.xml",
    "service/src/build/Gen.java",
]
SOURCES_IGNORED = [  # not in it: a newer one changes nothing
    "service/pom.xml",
    "service/mvnw",
    "service/src/main/resources/META-INF/native-image/traced/reachability-metadata.json",
    "service/src/main/resources/META-INF/nexus/release.properties",
    "service/src/main/resources/templates/t.txt",
    "service/src/test/java/T.java",
]
AGE_S = 1000.0  # sources are this old, the jar half that


def _set_mtime(path: Path, when: float) -> None:
    os.utime(path, (when, when))


def _repo(tmp_path: Path, *, jar: bool) -> Path:
    """A checkout whose service sources are older than its jar (when *jar*): the state after a build."""
    root = tmp_path / "checkout"
    root.mkdir(parents=True)
    now = time.time()
    for rel in [*SOURCES_COUNTED, *SOURCES_IGNORED]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x\n")
        _set_mtime(root / rel, now - AGE_S)
    if jar:
        (root / JAR_REL).parent.mkdir(parents=True)
        with zipfile.ZipFile(root / JAR_REL, "w") as zf:
            zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")
        _set_mtime(root / JAR_REL, now - AGE_S / 2)
    return root


def _touch_newer(root: Path, rel: str) -> None:
    """Edit *rel* after the build: its mtime is now, later than the jar's."""
    _set_mtime(root / rel, time.time())


def _fake_docker(tmp_path: Path, *, rc: int = 0, hang: bool = False) -> str:
    """A PATH that starts with a ``docker`` that answers ``docker info`` with *rc* (or never answers); the real daemon is never asked."""
    bindir = tmp_path / f"fakebin-{rc}-{int(hang)}"
    bindir.mkdir(exist_ok=True)
    exe = bindir / "docker"
    exe.write_text("#!/bin/sh\nexec sleep 30\n" if hang else f"#!/bin/sh\nexit {rc}\n")
    exe.chmod(0o755)
    return f"{bindir}{os.pathsep}{os.environ['PATH']}"


def _run(lp: ModuleType, argv: list[str], root: Path, tmp_path: Path, **env: str) -> tuple[int, list[str]]:
    # A lease root of our own, so the box's real leases never reach a verdict; a docker that answers, so the box's does not either.
    return lp.check(argv, {"NX_BUILD_LEASE_ROOT": str(tmp_path / "leases"), "PATH": _fake_docker(tmp_path), **env}, root)


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


# --- (a) refusal -----------------------------------------------------------------------------


def test_missing_jar_with_a_pytest_engine_argv_exits_75_with_one_remedy_line(lp, tmp_path):
    code, lines = _run(lp, PYTEST_ARGV, _repo(tmp_path, jar=False), tmp_path)
    assert code == 75
    assert len(lines) == 1
    assert "scripts/build-gate-jar.sh --lab-run <class>" in lines[0] and "own step" in lines[0]
    assert "NX_TEST_T2_SUBSTRATE=none" in lines[0]
    assert "service/target/nexus-service-1.0-SNAPSHOT.jar" in lines[0]


@pytest.mark.parametrize(
    "argv",
    [
        ["uv", "run", "pytest"],
        ["pytest", "tests/"],
        ["python3", "-m", "pytest", "-x"],
        ["python3", "scripts/watched_pytest.py", "--stall", "180", "--status", "s.txt", "--", "uv", "run", "pytest", "tests/a.py"],
        ["uv run pytest -n auto tests/a.py"],  # one argument holding the whole command line
        ["NX_TEST_T2_SUBSTRATE=optin", "uv", "run", "pytest"],
        ["uv", "run", "pytest", "-m", "lint"],  # the engine preflight reads the env var only (measured 2026-11-22)
        ["uv", "run", "pytest", "--collect-only", "-q"],  # ditto
        ["uv", "run", "pytest", "-m", "integration"],
    ],
    ids=lambda argv: " ".join(argv)[:60],
)
def test_every_pytest_shape_that_reaches_the_session_start_is_refused(lp, tmp_path, argv):
    code, _ = _run(lp, argv, _repo(tmp_path, jar=False), tmp_path)
    assert code == 75


def test_the_environment_variable_unset_or_optin_boots_an_engine(lp, tmp_path):
    root = _repo(tmp_path, jar=False)
    assert _run(lp, PYTEST_ARGV, root, tmp_path)[0] == 75
    assert _run(lp, PYTEST_ARGV, root, tmp_path, NX_TEST_T2_SUBSTRATE="optin")[0] == 75


# --- (b) exit 0 when no engine or the jar is present --------------------------------------------


def test_substrate_none_in_the_environment_needs_no_engine(lp, tmp_path):
    assert _run(lp, PYTEST_ARGV, _repo(tmp_path, jar=False), tmp_path, NX_TEST_T2_SUBSTRATE="none") == (0, [])


def test_substrate_none_in_the_command_wins_over_the_environment(lp, tmp_path):
    root = _repo(tmp_path, jar=False)
    argv = ["NX_TEST_T2_SUBSTRATE=none", *PYTEST_ARGV]
    assert _run(lp, argv, root, tmp_path, NX_TEST_T2_SUBSTRATE="optin") == (0, [])
    # and the other way round: the command's value is the one the run sees
    assert _run(lp, ["NX_TEST_T2_SUBSTRATE=optin", *PYTEST_ARGV], root, tmp_path, NX_TEST_T2_SUBSTRATE="none")[0] == 75


@pytest.mark.parametrize("value", ["sqlite", "per-test", "engine"])
def test_a_retired_substrate_value_is_refused_by_name_and_boots_nothing(lp, tmp_path, value):
    assert _run(lp, PYTEST_ARGV, _repo(tmp_path, jar=False), tmp_path, NX_TEST_T2_SUBSTRATE=value) == (0, [])


@pytest.mark.parametrize(
    "argv",
    [
        ["ls", "-l"],
        ["scripts/build-gate-jar.sh"],
        ["uv", "run", "ruff", "check", "scripts/lab-preflight"],
        ["uv", "run", "python", "scripts/file_size_ratchet.py", "check"],
        ["bash", "-c", "echo tests/test_pytest_helpers.py"],  # a file NAMED like pytest is not pytest
        [],
        ["uv", "run", "pytest", "--help"],
        ["uv", "run", "pytest", "--version"],
    ],
    ids=lambda argv: " ".join(argv)[:60] or "empty",
)
def test_a_command_that_starts_no_pytest_session_needs_no_engine(lp, tmp_path, argv):
    assert _run(lp, argv, _repo(tmp_path, jar=False), tmp_path) == (0, [])


@pytest.mark.parametrize(
    "argv",
    [
        # a compound command that builds the jar is not checked against it: the build comes first
        ["scripts/build-gate-jar.sh", "&&", "uv", "run", "pytest", "-n", "auto"],
        ["scripts/build-gate-jar.sh --lab-run lab-l && uv run pytest -n auto"],
        ["bash", "-c", "scripts/build-gate-jar.sh && uv run pytest tests/a.py"],
        ["sh", "-c", "scripts/build-gate-jar.sh; uv run pytest"],
        ["./mvnw", "-f", "service/pom.xml", "package", ";", "uv", "run", "pytest"],
        ["scripts/mvnw-leased.sh", "--lab-run", "lab-s", "package", "&&", "uv", "run", "pytest"],
        ["echo", "built;", "ls"],
        # the word pytest is an argument, not the command
        ["uv", "pip", "install", "pytest"],
        ["echo", "pytest"],
        ["grep", "pytest", "pyproject.toml"],
        ["pip", "install", "pytest-xdist"],
        ["cat", "tests/test_pytest.py"],
        # prints and exits before any session starts
        ["uv", "run", "pytest", "--markers"],
        ["python3", "-m", "pytest", "-h"],
        # a wrapper with nothing after its `--`
        ["python3", "scripts/watched_pytest.py", "--stall", "180"],
        # the substrate named after the wrapper's `--`
        ["python3", "scripts/watched_pytest.py", "--stall", "180", "--", "env", "NX_TEST_T2_SUBSTRATE=none", "uv", "run", "pytest"],
        ["python3", "scripts/watched_pytest.py", "--", "NX_TEST_T2_SUBSTRATE=none", "uv", "run", "pytest"],
        ["env", "-i", "NX_TEST_T2_SUBSTRATE=none", "uv", "run", "pytest"],
        # an option VALUE spelled pytest is not the command word (confirm round, b4ca4ec41d)
        ["uv", "run", "--with", "pytest", "python", "scripts/foo.py"],
        ["uv", "run", "--with", "pytest", "bash", "scripts/build-gate-jar.sh"],
        ["uv", "run", "--extra", "pytest", "./script.py"],
        ["uv", "run", "--python", "pytest", "ls"],
        ["env", "-C", "pytest", "ls"],
    ],
    ids=lambda argv: " ".join(argv)[:70].replace("\n", "\\n"),
)
def test_a_command_that_builds_the_jar_or_only_mentions_pytest_is_not_judged(lp, tmp_path, argv):
    assert _run(lp, argv, _repo(tmp_path, jar=False), tmp_path) == (0, [])


@pytest.mark.parametrize(
    "argv",
    [
        ["env", "NX_TEST_T2_SUBSTRATE=optin", "uv", "run", "pytest"],
        ["export", "NX_TEST_T2_SUBSTRATE=optin", "uv", "run", "pytest"],
        ["python3", "scripts/watched_pytest.py", "--stall", "180", "--", "env", "NX_TEST_T2_SUBSTRATE=optin", "uv", "run", "pytest"],
        ["uv", "run", "--no-sync", "pytest", "tests/a.py"],
        ["/usr/bin/env", "-i", "uv", "run", "python3.12", "-m", "pytest"],
        ["uv", "run", "py.test"],
    ],
    ids=lambda argv: " ".join(argv)[:70],
)
def test_the_command_word_is_found_through_its_wrappers(lp, tmp_path, argv):
    assert _run(lp, argv, _repo(tmp_path, jar=False), tmp_path)[0] == 75


def test_the_jar_present_exits_0_without_output(lp, tmp_path):
    assert _run(lp, PYTEST_ARGV, _repo(tmp_path, jar=True), tmp_path) == (0, [])


def test_a_dangling_jar_link_counts_as_missing_like_the_conftest_check(lp, tmp_path):
    root = _repo(tmp_path, jar=False)
    (root / JAR_REL).parent.mkdir(parents=True)
    (root / JAR_REL).symlink_to(tmp_path / "gone.jar")
    assert _run(lp, PYTEST_ARGV, root, tmp_path)[0] == 75


def test_an_unreadable_service_target_counts_as_a_present_jar(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    target = root / "service" / "target"
    target.chmod(0)
    try:
        try:
            (target / "nexus-service-1.0-SNAPSHOT.jar").exists()
            pytest.skip("this user can stat through a mode-0 directory (root): no EACCES to fail open on")
        except OSError:
            pass
        assert lp.jar_present(root) is True
        assert _run(lp, PYTEST_ARGV, root, tmp_path)[0] == 0  # the stamp is as unreadable: a warning, never a refusal
    finally:
        target.chmod(0o755)


def test_a_huge_pgid_in_the_build_lease_does_not_crash_the_check(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    lease = tmp_path / "leases" / "service"
    lease.mkdir(parents=True)
    (lease / "pgid").write_text("9" * 40)  # os.killpg raises OverflowError, not OSError
    assert lp.build_lease_held(tmp_path / "leases", root, {}) is None
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])


def test_a_huge_pid_in_the_suite_lease_does_not_crash_the_check(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _hold_suite_lease(tmp_path, "9" * 40)
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])


def test_main_fails_open_on_its_own_error(lp, capsys):
    # a repo root of the wrong type makes check() raise AttributeError; main must say so and exit 0
    assert lp.main(PYTEST_ARGV, {}, 123) == 0  # type: ignore[arg-type]
    assert "skipped on its own error" in capsys.readouterr().err


# --- (c) leases only warn ---------------------------------------------------------------------


def _hold_suite_lease(tmp_path: Path, pid: int | str) -> None:
    lease = tmp_path / "leases" / "suite"
    lease.mkdir(parents=True)
    (lease / "pid").write_text(str(pid))
    (lease / "label").write_text("nexus-wt: pytest tests/")


def _build_lease(tmp_path: Path, *, worktree: Path | None, pid: int = 0) -> None:
    lease = tmp_path / "leases" / "service"
    lease.mkdir(parents=True)
    (lease / "pid").write_text(str(pid or os.getpid()))
    (lease / "label").write_text("mvnw-leased")
    if worktree is not None:
        (lease / "worktree").write_text(str(worktree))


def test_a_held_suite_lease_warns_and_exits_0(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _hold_suite_lease(tmp_path, os.getpid())
    code, lines = _run(lp, PYTEST_ARGV, root, tmp_path)
    assert code == 0
    assert len(lines) == 1 and "suite lease is held" in lines[0] and f"pid {os.getpid()}" in lines[0]


def test_a_held_build_lease_for_this_checkout_warns_and_exits_0(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _build_lease(tmp_path, worktree=root)
    code, lines = _run(lp, PYTEST_ARGV, root, tmp_path)
    assert code == 0
    assert len(lines) == 1 and "build lease" in lines[0]


def test_both_leases_held_give_two_warnings_and_exit_0(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _hold_suite_lease(tmp_path, os.getpid())
    _build_lease(tmp_path, worktree=root)
    code, lines = _run(lp, PYTEST_ARGV, root, tmp_path)
    assert code == 0 and len(lines) == 2


def test_a_build_in_another_checkout_and_a_dead_holder_are_silent(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    other = tmp_path / "other"
    other.mkdir()
    _build_lease(tmp_path, worktree=other)
    _hold_suite_lease(tmp_path, _dead_pid())
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])


def test_leases_are_not_read_for_a_run_that_needs_no_engine(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _hold_suite_lease(tmp_path, os.getpid())
    assert _run(lp, ["ls"], root, tmp_path) == (0, [])
    assert _run(lp, PYTEST_ARGV, root, tmp_path, NX_TEST_T2_SUBSTRATE="none") == (0, [])


def test_a_held_lease_does_not_hide_a_missing_jar(lp, tmp_path):
    root = _repo(tmp_path, jar=False)
    _hold_suite_lease(tmp_path, os.getpid())
    assert _run(lp, PYTEST_ARGV, root, tmp_path)[0] == 75


# --- (a)/(e) drift: the script's copies against the code they were read from --------------------


def test_drift_the_jar_path_is_the_conftest_fixtures_jar(lp):
    assert Path(*lp.SERVICE_JAR) == _service_fixture._SERVICE_JAR.relative_to(_service_fixture._REPO_ROOT)
    assert lp.jar_path(REPO) == _service_fixture._SERVICE_JAR


def test_drift_the_jar_the_script_checks_is_the_one_the_conftests_preflight_asks_about(lp, monkeypatch):
    """The conftest's session start refuses through ``_substrate_preflight.refusal`` -> ``_service_fixture.jar_freshness_skip_reason``.

    Replace that function with a sentinel: the preflight must carry the sentinel, i.e. it reaches the very function whose
    ``not jar.exists()`` branch this script copies. A rename or a second jar check in front of it breaks this.
    """
    monkeypatch.setattr(_service_fixture, "jar_freshness_skip_reason", lambda *a, **k: "SENTINEL-JAR-REASON")
    assert "SENTINEL-JAR-REASON" in (_substrate_preflight.refusal() or "")
    assert (_substrate_preflight.refusal() or "").startswith(_substrate_preflight.PREFIX)
    assert "_preflight_engine_substrate" in Path(root_conftest.__file__).read_text()  # the gate that calls it


def test_drift_a_missing_jar_is_what_the_fixtures_freshness_check_calls_not_built(lp, tmp_path, monkeypatch):
    monkeypatch.setenv("NX_BUILD_LEASE_ROOT", str(tmp_path / "leases"))  # no live build can answer first
    absent = tmp_path / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"
    assert "service jar not built" in (_service_fixture.jar_freshness_skip_reason(absent) or "")
    assert lp.check(PYTEST_ARGV, {}, tmp_path)[0] == 75  # the same absence, as the script reads it


def test_drift_the_retired_substrates_and_the_boot_predicate_match_the_conftest(lp, monkeypatch):
    assert lp.RETIRED_SUBSTRATES == frozenset(root_conftest._RETIRED_T2_SUBSTRATES)
    assert lp.SUBSTRATE_ENV == "NX_TEST_T2_SUBSTRATE"
    values = [None, "none", "optin", "", "anything-else", *sorted(root_conftest._RETIRED_T2_SUBSTRATES)]
    assert len(values) >= 8
    for value in values:
        if value is None:
            monkeypatch.delenv(lp.SUBSTRATE_ENV, raising=False)
        else:
            monkeypatch.setenv(lp.SUBSTRATE_ENV, value)
        assert lp.substrate_boots_engine(value) is root_conftest._selected_t2_substrate_boots_engine(), value


def test_drift_the_lease_names_and_root_match_the_lease_modules(lp, monkeypatch):
    assert lp.SUITE_LEASE == suite_lease_module.RESOURCE
    assert lp.BUILD_LEASE_ROOT_ENV == "NX_BUILD_LEASE_ROOT"
    monkeypatch.delenv("NX_BUILD_LEASE_ROOT", raising=False)
    assert lp.lease_root(REPO, {}) == _service_fixture._build_lease_root()
    monkeypatch.setenv("NX_BUILD_LEASE_ROOT", "/some/where")
    assert lp.lease_root(REPO, {"NX_BUILD_LEASE_ROOT": "/some/where"}) == _service_fixture._build_lease_root()


def test_drift_the_suite_lease_verdict_matches_the_lease_module_on_real_lease_files(lp, tmp_path):
    cases: dict[str, int | str | None] = {
        "no lease": None,
        "live pid": os.getpid(),
        "dead pid": _dead_pid(),
        "garbage pid": "not-a-pid",
        "empty pid": "",
    }
    seen = set()
    for name, pid in cases.items():
        root = tmp_path / name.replace(" ", "-")
        if pid is not None:
            lease = root / "suite"
            lease.mkdir(parents=True)
            (lease / "pid").write_text(str(pid))
        mine = lp.suite_lease_held(root)
        theirs = suite_lease_module.holder(root)
        assert (mine is None) == (theirs is None), name
        seen.add(mine is None)
    assert seen == {True, False}, "the cases must cover both a held and a free verdict"


def test_drift_the_build_lease_verdict_matches_the_fixture_on_real_lease_files(lp, tmp_path):
    checkout = tmp_path / "checkout"
    other = tmp_path / "other"
    checkout.mkdir()
    other.mkdir()
    dead = str(_dead_pid())
    me, my_group = str(os.getpid()), str(os.getpgid(0))
    # (pid, pgid, worktree, age_s): pgid wins over pid; a missing pid and pgid reads the populate grace
    cases = {
        "live pid, this checkout": (me, "", str(checkout), 0),
        "live pid, no worktree file": (me, "", "", 0),
        "live pid, other checkout": (me, "", str(other), 0),
        "dead pid": (dead, "", str(checkout), 0),
        "live pgid beats dead pid": (dead, my_group, str(checkout), 0),
        "dead pgid beats live pid": (me, "999999999", str(checkout), 0),
        "garbage pid": ("-1", "", str(checkout), 0),
        "empty and fresh": ("", "", "", 0),
        "empty and old": ("", "", "", 3600),
        "unreadable worktree": (me, "", str(tmp_path / "missing"), 0),
    }
    verdicts = set()
    for name, (pid, pgid, worktree, age) in cases.items():
        root = tmp_path / name.replace(" ", "-").replace(",", "")
        lease = root / "service"
        lease.mkdir(parents=True)
        (lease / "pid").write_text(pid)
        (lease / "pgid").write_text(pgid)
        if worktree:
            (lease / "worktree").write_text(worktree)
        if age:
            old = time.time() - age
            os.utime(lease, (old, old))
        mine = lp.build_lease_held(root, checkout, {})
        theirs = _service_fixture.build_in_progress_reason(root, repo_root=checkout)
        assert (mine is None) == (theirs is None), name
        verdicts.add(mine is None)
    assert verdicts == {True, False}, "the cases must cover both a held and a free verdict"
    root = tmp_path / "absent-lease"
    assert lp.build_lease_held(root, checkout, {}) is None
    assert _service_fixture.build_in_progress_reason(root, repo_root=checkout) is None


# --- (d) the real command line: exit code, `--`, and the cap -----------------------------------

#: lab-remote kills the script at 10 s; the timeout below sits well under it, so a script that grew slow fails here
#: instead of silently becoming a no-op in production. No wall-clock assertion: a loaded box must not make this flaky.
CAP_S = 5


def _installed_copy(tmp_path: Path, *, jar: bool) -> Path:
    root = _repo(tmp_path, jar=jar)
    (root / "scripts").mkdir()
    shutil.copy2(SCRIPT, root / "scripts" / "lab-preflight")
    return root


def _cli(root: Path, tmp_path: Path, *argv: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k != "NX_TEST_T2_SUBSTRATE"}
    clean.update({"NX_BUILD_LEASE_ROOT": str(tmp_path / "leases"), "PATH": _fake_docker(tmp_path), **env})
    return subprocess.run(
        [sys.executable, str(root / "scripts" / "lab-preflight"), *argv],
        capture_output=True, text=True, env=clean, cwd=root, timeout=CAP_S,
    )


def test_cli_exits_75_with_one_stderr_line(tmp_path):
    root = _installed_copy(tmp_path, jar=False)
    done = _cli(root, tmp_path, "--", "uv", "run", "pytest", "-n", "auto")
    assert done.returncode == 75
    assert done.stdout == ""
    assert len(done.stderr.splitlines()) == 1 and "scripts/build-gate-jar.sh --lab-run" in done.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="closes the child's fd 2 with a POSIX shell redirect")
@pytest.mark.parametrize("redirect", ["2>&-", "2>/dev/full"])
def test_cli_keeps_its_verdict_when_stderr_cannot_be_written(tmp_path, redirect):
    # a broken stderr must not turn the 75 verdict into exit 1 or 120 (confirm round, b4ca4ec41d)
    if redirect == "2>/dev/full" and not Path("/dev/full").exists():
        pytest.skip("no /dev/full on this host")
    root = _installed_copy(tmp_path, jar=False)
    clean = {k: v for k, v in os.environ.items() if k != "NX_TEST_T2_SUBSTRATE"}
    clean["NX_BUILD_LEASE_ROOT"] = str(tmp_path / "leases")
    script = root / "scripts" / "lab-preflight"
    done = subprocess.run(
        ["sh", "-c", f'"$0" "$1" -- uv run pytest {redirect}', sys.executable, str(script)],
        capture_output=False, env=clean, cwd=root, timeout=CAP_S,
    )
    assert done.returncode == 75


def test_cli_exits_0_for_no_engine_and_for_a_present_jar_and_reads_the_environment(tmp_path):
    missing = _installed_copy(tmp_path / "a", jar=False)
    present = _installed_copy(tmp_path / "b", jar=True)
    for root, argv, env in [
        (missing, ("--", "uv", "run", "pytest"), {"NX_TEST_T2_SUBSTRATE": "none"}),
        (missing, ("--", "ls"), {}),
        (missing, ("--", "scripts/build-gate-jar.sh", "&&", "uv", "run", "pytest"), {}),
        (present, ("--", "uv", "run", "pytest"), {}),
    ]:
        done = _cli(root, tmp_path, *argv, **env)
        assert (done.returncode, done.stderr) == (0, ""), argv
    assert _cli(missing, tmp_path, "--", "uv", "run", "pytest").returncode == 75


# A plugin for a child pytest: aim the fixture's jar at a path that does not exist, the state of every lab-remote copy
# (patching the fixture's own default, as tests/test_substrate_preflight.py does), so the child's real session start runs.
_JARLESS_SEAM = """
import functools, os
from pathlib import Path
import tests.db._service_fixture as sf
sf.jar_freshness_skip_reason = functools.partial(sf.jar_freshness_skip_reason, Path(os.environ["SEAM_JAR"]))
"""


def _child_pytest(tmp_path: Path, args: list[str], **extra: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "_jarless_seam.py").write_text(_JARLESS_SEAM)
    drop = {
        "NX_TEST_T2_SUBSTRATE", "NX_BUILD_LEASE_WAIT", "NX_SUITE_LEASE_HELD_BY", "NX_SUITE_LEASE_WAIT",
        "NX_SUITE_LEASE_UNGUARDED", "NEXUS_PG_BIN", "NX_TEST_SUBSTRATE_CACHE",
        "LAB_CPUS", "LAB_MEM_MB", "LAB_REMOTE", "NX_LOCAL_HEAVY",  # a grant makes the child's suite lease step aside
    }
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update(
        NX_BUILD_LEASE_ROOT=str(tmp_path / "leases"),
        XDG_CACHE_HOME=str(tmp_path / "cache"),
        PYTHONPATH=str(tmp_path),
        PYTEST_ADDOPTS="",
        SEAM_JAR=str(tmp_path / "service" / "target" / "nexus-service-1.0-SNAPSHOT.jar"),
        **extra,
    )
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "_jarless_seam", "-p", "no:cacheprovider", "-q",
         *args, "tests/test_arg_grouping.py"],
        cwd=REPO, env=env, capture_output=True, text=True, timeout=240,
    )


@pytest.mark.parametrize("flags", [["--collect-only"], ["-m", "lint"], []], ids=["collect-only", "m-lint", "plain"])
def test_end_to_end_the_conftest_refuses_what_the_script_refuses_collect_only_and_m_lint_included(lp, tmp_path, flags):
    """Pins the rule the script applies to ``--collect-only`` and ``-m lint``: the conftest exits 75 on them too."""
    child = _child_pytest(tmp_path, flags)
    out = child.stdout + child.stderr
    assert child.returncode == 75, out
    assert "service jar not built" in out
    assert lp.check(["uv", "run", "pytest", *flags], {}, tmp_path)[0] == 75  # the same absence, the same verdict


def test_end_to_end_a_no_engine_substrate_goes_ahead_where_the_script_exits_0(lp, tmp_path):
    child = _child_pytest(tmp_path, ["--collect-only"], NX_TEST_T2_SUBSTRATE="none")
    assert child.returncode == 0, child.stdout + child.stderr
    assert lp.check(["uv", "run", "pytest", "--collect-only"], {"NX_TEST_T2_SUBSTRATE": "none"}, tmp_path) == (0, [])


# --- (f) a stale jar: the session start's own test, mirrored (nexus-zzbtl) ---------------------------------------


def test_a_service_source_newer_than_the_jar_refuses_with_the_remedy(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])
    _touch_newer(root, SOURCES_COUNTED[0])
    code, lines = _run(lp, PYTEST_ARGV, root, tmp_path)
    assert code == 75 and len(lines) == 1
    assert "STALE" in lines[0] and "A.java" in lines[0] and "scripts/build-gate-jar.sh --lab-run lab-m" in lines[0]


@pytest.mark.parametrize("rel", SOURCES_COUNTED)
def test_a_newer_file_in_each_counted_tree_refuses(lp, tmp_path, rel):
    root = _repo(tmp_path, jar=True)
    _touch_newer(root, rel)
    assert _run(lp, PYTEST_ARGV, root, tmp_path)[0] == 75


@pytest.mark.parametrize("rel", SOURCES_IGNORED)
def test_a_newer_file_the_session_start_does_not_read_does_not_refuse(lp, tmp_path, rel):
    root = _repo(tmp_path, jar=True)
    _touch_newer(root, rel)  # the traced metadata, the pom, a template: startup accepts the jar, so does this
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])


def test_the_key_marker_newer_than_the_sources_vouches_for_the_jar_and_an_older_one_does_not(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _touch_newer(root, SOURCES_COUNTED[0])
    marker = root / "service" / "target" / lp.GATE_JAR_MARKER
    marker.write_text("key\n")
    _set_mtime(marker, time.time() + 5)  # a cache hit verified this tree's sources after the edit
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])
    _set_mtime(marker, time.time() - 5 * AGE_S)  # a marker older than both the jar and the source adds nothing
    assert _run(lp, PYTEST_ARGV, root, tmp_path)[0] == 75


def test_a_copy_with_no_service_sources_or_an_unreadable_tree_is_not_called_stale(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    shutil.rmtree(root / "service" / "src")
    assert _run(lp, PYTEST_ARGV, root, tmp_path) == (0, [])
    assert lp.jar_staleness(tmp_path / "nowhere") is None


def test_the_staleness_is_not_read_for_a_run_that_needs_no_engine_or_builds_the_jar_first(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    _touch_newer(root, SOURCES_COUNTED[0])
    assert _run(lp, PYTEST_ARGV, root, tmp_path, NX_TEST_T2_SUBSTRATE="none") == (0, [])
    assert _run(lp, ["ls"], root, tmp_path) == (0, [])
    assert _run(lp, ["bash", "-c", "scripts/build-gate-jar.sh && uv run pytest tests/a.py"], root, tmp_path) == (0, [])


def test_drift_the_counted_trees_and_the_marker_are_the_session_starts(lp):
    """A directory list or marker name that changes there turns this red, so the script cannot refuse what startup accepts."""
    theirs = tuple(d.relative_to(_service_fixture._REPO_ROOT).parts for d in _service_fixture._SERVICE_SRC_DIRS)
    assert lp.SERVICE_SRC_DIRS == theirs
    assert lp.GATE_JAR_MARKER == _service_fixture._GATE_JAR_MARKER


@pytest.mark.parametrize(
    "newer, marker_ahead",
    [
        ([], False),
        (SOURCES_COUNTED[:1], False), (SOURCES_COUNTED[1:2], False), (SOURCES_COUNTED[2:3], False), (SOURCES_COUNTED[3:], False),
        (SOURCES_COUNTED, False),
        (SOURCES_IGNORED, False),
        ([*SOURCES_IGNORED, SOURCES_COUNTED[0]], False),
        (SOURCES_COUNTED[:1], True),
    ],
    ids=["fresh", "java", "changelog", "vendor", "build", "all-counted", "all-ignored", "ignored+java", "java-with-marker"],
)
def test_drift_the_verdict_is_the_fixtures_on_the_same_tree_and_mtimes(lp, tmp_path, monkeypatch, newer, marker_ahead):
    """Run ``jar_freshness_skip_reason`` itself, aimed at the fake tree, and require the same stale-or-not answer."""
    root = _repo(tmp_path, jar=True)
    monkeypatch.setenv("NX_BUILD_LEASE_ROOT", str(tmp_path / "leases"))
    monkeypatch.setattr(_service_fixture, "_SERVICE_SRC_DIRS", tuple(root.joinpath(*parts) for parts in lp.SERVICE_SRC_DIRS))
    for rel in newer:
        _touch_newer(root, rel)
    if marker_ahead:
        marker = root / "service" / "target" / _service_fixture._GATE_JAR_MARKER
        marker.write_text("key\n")
        _set_mtime(marker, time.time() + 5)
    reason = _service_fixture.jar_freshness_skip_reason(root / JAR_REL)
    fixture_stale = reason is not None and "STALE" in reason
    assert reason is None or fixture_stale, reason  # the jar is complete, no lease: only staleness can speak
    assert (lp.jar_staleness(root) is not None) is fixture_stale
    assert (_run(lp, PYTEST_ARGV, root, tmp_path)[0] == 75) is fixture_stale
    if fixture_stale:
        assert "A.java" in reason or "Gen.java" in reason or ".xml" in reason


# --- (h) a script run by a shell is judged by the pytest inside it, with the substrate its own lines set ---------


def _rows(*argvs: list[str]) -> list:
    return [pytest.param(a, id=" ".join(a)[:70].replace("\n", "\\n")) for a in argvs]


@pytest.mark.parametrize(
    "argv",
    _rows(
        ["export NX_FOO=1; uv run pytest"],
        ["export NX_TEST_T2_SUBSTRATE=optin; uv run pytest"],
        ["uv run pytest\nuv run pytest"],
        ["uv run pytest | tee out.txt"],
        ["true || uv run pytest"],
        ["uv run pytest &"],
        ["bash", "-c", "cd service && uv run pytest tests/a.py"],
        ["bash", "-lc", "uv run pytest tests/a.py 2>&1 | tail -5"],
        ["sh", "-c", "echo hi; NX_TEST_T2_SUBSTRATE=optin uv run pytest"],
        ["bash -c 'uv run pytest -k \"a or b\"'"],
        ["bash", "-c", "bash -c 'uv run pytest'"],
        ["bash", "-c", "FOO=1; uv run pytest"],
        ["bash", "-c", "export NX_TEST_T2_SUBSTRATE=optin && uv run pytest x"],
        ["NX_TEST_T2_SUBSTRATE=optin", "bash", "-c", "uv run pytest x"],
        ["env", "NX_TEST_T2_SUBSTRATE=optin", "bash", "-c", "uv run pytest x"],
        ["bash", "-c", "NX_TEST_T2_SUBSTRATE=none bash -c 'true'; uv run pytest x"],  # the inner script's scope ended
        ["uv", "run", "pytest", "-n", "auto", "$(uv", "run", "python", "scripts/select_affected_tests.py)"],
        # as words of an argv no shell reads, `export NX_FOO=1;` is a prefix of the command that follows it
        ["export", "NX_FOO=1;", "uv", "run", "pytest"],
    ),
)
def test_a_shell_script_is_checked_like_its_pytest(lp, tmp_path, argv):
    code, lines = _run(lp, argv, _repo(tmp_path / "a", jar=False), tmp_path)
    assert code == 75 and "build-gate-jar.sh" in lines[0]
    root = _repo(tmp_path / "b", jar=True)
    assert _run(lp, argv, root, tmp_path) == (0, [])
    _touch_newer(root, SOURCES_COUNTED[0])
    assert _run(lp, argv, root, tmp_path)[0] == 75  # a stale jar too


@pytest.mark.parametrize(
    "argv",
    _rows(
        ["export NX_TEST_T2_SUBSTRATE=none && uv run pytest x"],
        ["export NX_TEST_T2_SUBSTRATE=none; uv run pytest"],
        ["bash", "-c", "export NX_TEST_T2_SUBSTRATE=none && uv run pytest x"],
        ["bash", "-c", "NX_TEST_T2_SUBSTRATE=none; uv run pytest x"],
        ["bash", "-c", "export NX_TEST_T2_SUBSTRATE='none'\nuv run pytest x"],
        ["NX_TEST_T2_SUBSTRATE=none", "bash", "-c", "uv run pytest x"],
        ["env", "NX_TEST_T2_SUBSTRATE=none", "bash", "-c", "uv run pytest x"],
        ["bash", "-c", "export NX_TEST_T2_SUBSTRATE=optin; export NX_TEST_T2_SUBSTRATE=none; uv run pytest x"],
        ["bash", "-c", "NX_TEST_T2_SUBSTRATE=none bash -c 'uv run pytest x'"],
        ["bash", "-c", "uv run pytest --help && ls"],
    ),
)
def test_a_substrate_the_script_sets_to_none_needs_no_engine_whatever_the_environment_says(lp, tmp_path, argv):
    root = _repo(tmp_path, jar=False)
    assert _run(lp, argv, root, tmp_path, NX_TEST_T2_SUBSTRATE="optin") == (0, [])
    assert _run(lp, argv, root, tmp_path) == (0, [])


@pytest.mark.parametrize(
    "argv",
    _rows(
        ["bash", "-c", ". ./.env; uv run pytest x"],
        ["bash", "-c", "source .env && uv run pytest x"],
        ["bash", "-c", "eval \"$(cat env.sh)\"; uv run pytest x"],
        ["bash", "-c", "unset NX_TEST_T2_SUBSTRATE; uv run pytest x"],
        ["bash", "-c", "read NX_TEST_T2_SUBSTRATE < f; uv run pytest x"],
        ["bash", "-c", "declare -x NX_TEST_T2_SUBSTRATE=none; uv run pytest x"],
        ["bash", "-c", "if true; then export NX_TEST_T2_SUBSTRATE=none; fi; uv run pytest x"],
        ["bash", "-c", "uv run pytest x; . ./.env"],
        [". ./.env; uv run pytest x"],
    ),
)
def test_a_script_whose_substrate_cannot_be_followed_is_not_judged_and_says_so(lp, tmp_path, argv):
    code, lines = _run(lp, argv, _repo(tmp_path, jar=False), tmp_path)
    assert code == 0 and len(lines) == 1 and "warning" in lines[0] and "not judged" in lines[0]


def test_a_sourced_file_in_a_script_with_no_pytest_in_it_is_silent(lp, tmp_path):
    assert _run(lp, ["bash", "-c", ". ./.env; ls"], _repo(tmp_path, jar=False), tmp_path) == (0, [])


@pytest.mark.parametrize(
    "argv",
    _rows(
        ["git", "commit", "-m", "x; pytest tests"],
        ["git commit -m 'x; pytest tests'"],
        ["git", "commit", "-m", "run pytest && uv run pytest"],
        ["echo", "a | uv run pytest"],
        ["grep", "-E", "pytest|ruff", "pyproject.toml"],
        ["python3", "scripts/foo.py", "--note", "uv run pytest\nmore"],
        ["bd", "update", "nexus-1", "--notes", "failed: uv run pytest -x; see log"],
    ),
)
def test_a_word_of_an_argv_is_literal_so_a_pytest_inside_a_quoted_message_is_not_run(lp, tmp_path, argv):
    assert _run(lp, argv, _repo(tmp_path, jar=False), tmp_path) == (0, [])


@pytest.mark.parametrize(
    "argv",
    _rows(
        ["bash", "-c", "scripts/build-gate-jar.sh --lab-run lab-m && uv run pytest tests/a.py"],
        ["bash", "-c", "scripts/mvnw-leased.sh --lab-run lab-s package; uv run pytest"],
        ["bash", "-c", "cd service && ./mvnw -q package -DskipTests; cd .. && uv run pytest"],
        ["mvn -f service/pom.xml package && uv run pytest"],
        ["scripts/build-gate-jar.sh", "&&", "uv", "run", "pytest"],
    ),
)
def test_a_script_that_builds_the_jar_skips_the_jar_checks(lp, tmp_path, argv):
    assert _run(lp, argv, _repo(tmp_path / "a", jar=False), tmp_path) == (0, [])
    root = _repo(tmp_path / "b", jar=True)
    _touch_newer(root, SOURCES_COUNTED[0])
    assert _run(lp, argv, root, tmp_path) == (0, [])


@pytest.mark.parametrize(
    "argv",
    _rows(
        ["bash", "-c", "echo pytest && ls"],
        ["bash", "-c", "uv run pytest --help && ls"],
        ["bash", "-c", "NX_TEST_T2_SUBSTRATE=none uv run pytest; ls"],
        ["bash", "-c", "grep -E 'pytest|ruff' pyproject.toml | head"],
        ["bash", "-c", "echo 'unterminated"],  # unreadable: not judged
        ["bash", "-c", "bash -c 'bash -c \"bash -c \\\"bash -c pytest\\\"\"'"],
    ),
)
def test_a_script_with_no_engine_pytest_in_it_is_not_judged(lp, tmp_path, argv):
    assert _run(lp, argv, _repo(tmp_path, jar=False), tmp_path) == (0, [])


def test_simple_commands_splits_a_shell_script_and_leaves_an_argv_literal(lp):
    assert lp.simple_commands(["a", "&&", "b", "|", "c"]) == [["a", "&&", "b", "|", "c"]]
    assert lp.simple_commands(["a && b;c | d &"]) == [["a"], ["b"], ["c"], ["d"]]
    assert lp.simple_commands(["a;b\nc & d"]) == [["a"], ["b"], ["c"], ["d"]]
    assert lp.simple_commands(["uv run pytest 2>&1 | tee o"]) == [["uv", "run", "pytest", "2", "1"], ["tee", "o"]]
    assert lp.simple_commands(["git", "commit", "-m", "x; pytest"]) == [["git", "commit", "-m", "x; pytest"]]
    assert lp.simple_commands(["bash", "-c", "x && y"]) == [[lp._PUSH], ["x"], ["y"], [lp._POP]]
    assert lp.simple_commands(["echo 'x"]) is None  # an unclosed quote: unreadable, so not judged
    assert lp.simple_commands([]) == []


# --- (i) docker: a warning, never a refusal ----------------------------------------------------------------------


def _check_with_docker(lp, tmp_path, **docker):
    return lp.check(PYTEST_ARGV, {"NX_BUILD_LEASE_ROOT": str(tmp_path / "leases"), "PATH": _fake_docker(tmp_path, **docker)},
                    _repo(tmp_path, jar=True))


def test_a_docker_that_fails_only_warns(lp, tmp_path):
    code, lines = _check_with_docker(lp, tmp_path, rc=1)
    assert code == 0 and len(lines) == 1 and "warning" in lines[0] and "docker info failed" in lines[0]


def test_a_docker_info_that_hangs_only_warns_at_the_real_timeout_and_the_whole_check_is_inside_the_budget(lp, tmp_path):
    start = time.monotonic()
    code, lines = _check_with_docker(lp, tmp_path, hang=True)  # the script's own DOCKER_TIMEOUT_S, not a patched one
    elapsed = time.monotonic() - start
    assert code == 0 and len(lines) == 1 and "did not answer" in lines[0] and "warning" in lines[0]
    assert elapsed >= lp.DOCKER_TIMEOUT_S - 0.1 and elapsed < 10  # lab-remote kills the script at 10 s


def test_a_missing_docker_socket_with_no_answer_only_warns_and_names_the_socket(lp, tmp_path):
    sock = tmp_path / "no" / "docker.sock"
    env = {"NX_BUILD_LEASE_ROOT": str(tmp_path / "leases"), "PATH": _fake_docker(tmp_path, rc=1), "DOCKER_HOST": f"unix://{sock}"}
    root = _repo(tmp_path, jar=True)
    code, lines = lp.check(PYTEST_ARGV, env, root)
    assert code == 0 and str(sock) in lines[0] and "warning" in lines[0]
    empty = tmp_path / "emptybin"
    empty.mkdir()
    code, lines = lp.check(PYTEST_ARGV, {**env, "PATH": str(empty)}, root)  # no docker client either
    assert code == 0 and "no docker client" in lines[0] and "warning" in lines[0]


def test_a_docker_that_answers_is_silent(lp, tmp_path):
    assert _check_with_docker(lp, tmp_path, rc=0) == (0, [])


def test_docker_is_not_asked_for_a_run_that_needs_no_engine(lp, tmp_path):
    root = _repo(tmp_path, jar=True)
    env = {"NX_BUILD_LEASE_ROOT": str(tmp_path / "leases"), "PATH": _fake_docker(tmp_path, rc=1)}
    assert lp.check(["ls"], env, root) == (0, [])
    assert lp.check(PYTEST_ARGV, {**env, "NX_TEST_T2_SUBSTRATE": "none"}, root) == (0, [])


def test_docker_is_still_only_a_warning_when_the_command_builds_the_jar_first(lp, tmp_path):
    env = {"NX_BUILD_LEASE_ROOT": str(tmp_path / "leases"), "PATH": _fake_docker(tmp_path, rc=1)}
    code, lines = lp.check(["bash", "-c", "scripts/build-gate-jar.sh && uv run pytest"], env, _repo(tmp_path, jar=False))
    assert code == 0 and "docker" in lines[0]


def test_docker_socket_comes_from_docker_host_or_the_default(lp):
    assert lp.docker_socket({}) == "/var/run/docker.sock"
    assert lp.docker_socket({"DOCKER_HOST": "unix:///run/user/1/docker.sock"}) == "/run/user/1/docker.sock"
    assert lp.docker_socket({"DOCKER_HOST": "tcp://h:2375"}) is None


def test_the_timeouts_the_script_can_spend_sum_inside_the_ten_second_budget_at_their_defaults(lp):
    assert lp.DOCKER_TIMEOUT_S + lp.GIT_TIMEOUT_S < 10  # the docker probe and the lease root's git call: the only waits
