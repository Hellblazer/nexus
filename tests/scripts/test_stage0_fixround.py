# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Phase 1 phase-review fix round of stage 0 (nexus-zzbtl.5): behaviours the review found missing in scripts/stage0_checks.py.

Each test here fails without its fix. They are in their own file because test_stage0_checks.py is near its size cap.
"""
from __future__ import annotations

import builtins
import json
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import meta_tests as mt
import select_affected_tests as sat
import stage0_checks as s0
from nexus import ci_service_verdict as verdicts
from tests._child_process import kill_group
from tests._module_seam import setattr_in
from nexus.ci_service_verdict import RunRecord

REPO = Path(__file__).resolve().parents[2]
_TICK = threading.Event()   # never set: a bounded pause between polls that sleep_ratchet.py does not count
_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture()
def clone(tmp_path: Path) -> tuple[Path, str]:
    """A work repository one commit ahead of its origin/develop: (work, tip sha)."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git("init", "-q", "--bare", "--initial-branch=develop", cwd=origin)
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-q", "--initial-branch=develop", cwd=work)
    _git("remote", "add", "origin", str(origin), cwd=work)
    (work / "base").write_text("base")
    _git("add", "base", cwd=work)
    _git("commit", "-q", "-m", "base", cwd=work)
    _git("push", "-q", "-u", "origin", "develop", cwd=work)
    (work / "note.md").write_text("note")
    _git("add", "note.md", cwd=work)
    _git("commit", "-q", "-m", "note", cwd=work)
    return work, _git("rev-parse", "HEAD", cwd=work)


# ── F3: a signal ends the process with 128 + the signal ──────────────────────

_WEDGED_RUN = '''
import os, sys
sys.path.insert(0, {scripts!r})
import push_check_gate as gate
import stage0_checks as s0

def wedge(ctx):    # a leg that runs a child that never ends, as the real legs run theirs (the handler kills it, which ends the leg)
    open({ready!r}, "w").write("ready")
    gate._run_child(["sleep", "120"], ctx.repo, os.environ.copy(), 130)
    return s0.LegResult(True)

sys.exit(s0.main(["--repo", {work!r}, "--tip", {tip!r}, "--base", "refs/remotes/origin/develop"],
                 legs_factory=lambda _ctx: ([s0.Leg("wedge", s0.CHEAP, wedge)], {{}})))
'''


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_the_process_exits_128_plus_the_signal_not_stage_0s_own_error_code(clone, tmp_path: Path, sig: signal.Signals) -> None:
    """A real signal to a real stage 0 process with a leg that never ends. Exit 2 means "stage 0 could not run" and the push script goes on
    after it in report mode; 128 + the signal is what a shell reports for a process the signal stopped, and the push script stops on it."""
    work, tip = clone
    ready = tmp_path / "ready"
    code = _WEDGED_RUN.format(scripts=str(REPO / "scripts"), ready=str(ready), work=str(work), tip=tip)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        end = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < end and proc.poll() is None:
            _TICK.wait(0.05)
        assert ready.exists(), "the wedged leg never started"
        proc.send_signal(sig)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()
    assert proc.returncode == 128 + sig, out + err
    assert s0.signal_exit(sig) == 128 + sig


# ── helpers for the legs below ───────────────────────────────────────────────

def _commit_file(work: Path, rel: str, text: str) -> str:
    path = work / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git("add", rel, cwd=work)
    _git("commit", "-q", "-m", f"add {rel}", cwd=work)
    return _git("rev-parse", "HEAD", cwd=work)


def _main(work: Path, tip: str, legs: list[s0.Leg], *extra: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = s0.main(["--repo", str(work), "--tip", tip, "--base", "refs/remotes/origin/develop", *extra], legs_factory=lambda _ctx: (legs, {}))
    return code, capsys.readouterr().out


# ── F2: a census that says rows only moved reaches the report ────────────────

CENSUS_OUT = "CENSUS_LINES_STALE 3\nCENSUS_SIDECAR_STALE 2\n"
CENSUS_ALARM = "CENSUS_LINES_STALE_ALARM 150 alarm_line=100 owner=release: rerun with --write"


def _fake_census(exit_code: int, out: str) -> str:
    return f"import sys\nsys.stdout.write({out!r})\nsys.exit({exit_code})\n"


def test_a_census_that_exits_0_with_stale_lines_is_green_and_reported_not_silent(clone, capsys) -> None:
    """A census whose rows only moved prints CENSUS_LINES_STALE and CENSUS_SIDECAR_STALE and exits 0. The leg used to drop that output, so no
    reader (this report or CI) ever saw it. It is green, with the lines as its reported finding; a census with nothing to say is plain green."""
    work, _tip = clone
    tip = _commit_file(work, "scripts/fake_census.py", _fake_census(0, CENSUS_OUT))
    leg = s0._census_leg("fake-census", "scripts/fake_census.py")
    code, out = _main(work, tip, [leg], capsys=capsys)
    assert code == 0 and "PUSH_STAGE0_RED" not in out and "red=0" in out
    assert "PUSH_STAGE0_REPORTED fake-census" in out and "  CENSUS_LINES_STALE 3" in out and "  CENSUS_SIDECAR_STALE 2" in out
    quiet = _commit_file(work, "scripts/fake_census.py", _fake_census(0, "all rows match\n"))
    code, out = _main(work, quiet, [leg], capsys=capsys)
    assert "PUSH_STAGE0_REPORTED" not in out and "PUSH_STAGE0_GREEN fake-census" in out


def test_a_census_that_exits_1_is_still_red_whatever_it_printed(clone, capsys) -> None:
    work, _tip = clone
    tip = _commit_file(work, "scripts/fake_census.py", _fake_census(1, CENSUS_OUT))
    code, out = _main(work, tip, [s0._census_leg("fake-census", "scripts/fake_census.py")], "--enforce", capsys=capsys)
    assert code == 1 and "PUSH_STAGE0_RED fake-census" in out and "PUSH_STAGE0_REPORTED" not in out


def test_a_reused_leg_shows_the_finding_it_reported_when_it_ran(clone, tmp_path: Path, capsys) -> None:
    """The two-step --allowed-paths-from-range push runs stage 0 twice; the second run reuses the first's greens. The reused leg lost its
    reported lines, so the report the pusher reads last no longer showed the finding."""
    work, _tip = clone
    tip = _commit_file(work, "scripts/fake_census.py", _fake_census(0, CENSUS_OUT))
    leg = s0._census_leg("fake-census", "scripts/fake_census.py")
    handover = tmp_path / "h" / "file.json"
    _code, first = _main(work, tip, [leg], "--handover", str(handover), "--reuse-green", capsys=capsys)
    assert "  CENSUS_LINES_STALE 3" in first and "PUSH_STAGE0_REUSED" not in first
    _code, second = _main(work, tip, [leg], "--handover", str(handover), "--reuse-green", capsys=capsys)
    assert "PUSH_STAGE0_REUSED fake-census" in second
    assert "PUSH_STAGE0_REPORTED fake-census" in second and "  CENSUS_LINES_STALE 3" in second and "  CENSUS_SIDECAR_STALE 2" in second


# ── F5: the Java walker leg judges each class, and a held lease is not red ───

WALKERS = ("TenantKeyedStateGateTest", "CollectionRouteCensusTest", "EgressGuardCensusTest", "RawSqlGateTest",
           "SqlStringLiteralGateTest", "KeyedRoutesCensusTest", "ChildRowLockerCensusTest")


def _class_line(name: str, run: int = 4, failures: int = 0, errors: int = 0, skipped: int = 0, package: str = "dev.nexus.service.db") -> str:
    return f"[INFO] Tests run: {run}, Failures: {failures}, Errors: {errors}, Skipped: {skipped}, Time elapsed: 0.5 s -- in {package}.{name}\n"


def _all_ran(**over: dict) -> str:
    return "".join(_class_line(n, **over.get(n, {})) for n in WALKERS) + "[INFO] Tests run: 28, Failures: 0, Errors: 0, Skipped: 0\n[INFO] BUILD SUCCESS\n"


def _java_ctx(tmp_path: Path, **over: object) -> s0.Ctx:
    repo = tmp_path / "repo"
    for name in WALKERS:
        path = repo / "service/src/test/java/dev/nexus/service/db" / f"{name}.java"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("class X {}\n")
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    fields = dict(repo=repo, tree=tree, base="refs/remotes/origin/develop", tip="t" * 40, base_sha="b" * 40, tree_sha="e" * 40,
                  paths={"service/src/main/java/A.java"}, python="python3")
    return s0.Ctx(**{**fields, **over})  # type: ignore[arg-type]


def _java(ctx: s0.Ctx, monkeypatch: pytest.MonkeyPatch, out: str, code: int = 0) -> tuple[s0.LegResult, list[dict]]:
    seen: list[dict] = []

    def fake_exec(argv, cwd, cost, extra_env=None):  # noqa: ANN001
        seen.append(dict(extra_env or {}))
        return code, out

    monkeypatch.setattr(s0, "_exec", fake_exec)
    monkeypatch.setenv("NX_LOCAL_HEAVY", "1")      # these tests are about the local Maven run; the routing off a lab host is tested below
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "java-walkers")
    return s0.run_leg(leg, ctx), seen


def test_the_java_leg_is_green_when_surefire_ran_every_class(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _seen = _java(_java_ctx(tmp_path), monkeypatch, _all_ran())
    assert result.ok and not result.unverified, result.detail


@pytest.mark.parametrize("what, out_for, needle", [
    ("a class with no Tests run line", lambda: "".join(_class_line(n) for n in WALKERS[1:]) + "[INFO] Tests run: 24, Failures: 0, Errors: 0, Skipped: 0\n",
     "no 'Tests run' line for TenantKeyedStateGateTest"),
    ("a class that ran no test", lambda: _all_ran(RawSqlGateTest={"run": 0}), "RawSqlGateTest ran no test"),
    ("a class that skipped a test", lambda: _all_ran(KeyedRoutesCensusTest={"skipped": 1}), "KeyedRoutesCensusTest skipped 1 of 4"),
    ("no surefire output at all", lambda: "[INFO] BUILD SUCCESS\n", "no 'Tests run' line for ChildRowLockerCensusTest"),
    ("one fat total over short classes", lambda: _class_line("TenantKeyedStateGateTest", run=99) + "[INFO] Tests run: 99, Failures: 0, Errors: 0, Skipped: 0\n",
     "no 'Tests run' line for CollectionRouteCensusTest"),
])
def test_an_exit_0_that_did_not_walk_every_class_is_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, what: str, out_for, needle: str) -> None:
    """The leg used to compare surefire's LAST total with the number of classes: any 7 tests in total, from any classes, made it green."""
    result, _seen = _java(_java_ctx(tmp_path), monkeypatch, out_for())
    assert not result.ok and not result.unverified, what
    assert needle in result.detail, result.detail


def test_a_maven_run_that_exits_nonzero_is_red_whatever_it_printed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _seen = _java(_java_ctx(tmp_path), monkeypatch, _all_ran(), code=1)
    assert not result.ok and "exited 1" in result.detail


def test_a_held_build_lease_is_unverified_not_red_and_enforce_does_not_refuse_on_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = "build_lease_acquire_wait: gave up on build lease 'service' after 300s (NX_BUILD_LEASE_WAIT).\n"
    result, _seen = _java(_java_ctx(tmp_path), monkeypatch, out, code=s0.LEASE_HELD_EXIT)
    assert not result.ok and result.unverified and result.detail.startswith("UNVERIFIED") and "no walker was walked" in result.detail
    ctx = _java_ctx(tmp_path)
    assert s0.verdict({"java-walkers": result}, enforce=True) == 0, "a busy box is not a finding about the code"
    text = s0.render_report(ctx, {"java-walkers": result}, {}, 1.0, "enforce", [])
    assert "unverified=1" in text and "red=0" in text and "PUSH_STAGE0_UNVERIFIED java-walkers" in text and "PUSH_STAGE0_RED" not in text
    other, _ = _java(_java_ctx(tmp_path), monkeypatch, "boom\n", code=s0.LEASE_HELD_EXIT)
    assert not other.unverified, "exit 75 without the lease message is a failed run, not a held lease"


def test_the_maven_run_waits_for_the_lease_for_less_than_the_legs_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """scripts/mvnw-leased.sh waits an hour by default; the leg's bound is 1800 s, so the lease wait could outlast the leg and the leg's
    timeout would stop it as a red with no word about the lease."""
    monkeypatch.delenv("NX_BUILD_LEASE_WAIT", raising=False)
    monkeypatch.delenv("NX_STAGE0_TIMEOUT_S", raising=False)
    _result, seen = _java(_java_ctx(tmp_path), monkeypatch, _all_ran())
    wait = int(seen[0]["NX_BUILD_LEASE_WAIT"])
    assert 0 < wait < s0.TIMEOUT_S[s0.HEAVY] // 2
    monkeypatch.setenv("NX_BUILD_LEASE_WAIT", "7")
    assert s0.lease_wait_s() == 7, "a caller's smaller wait wins"
    monkeypatch.setenv("NX_BUILD_LEASE_WAIT", "99999")
    assert s0.lease_wait_s() == wait, "a larger one does not lift the bound"


# ── F1: the develop livelock line prints from stage 0 ────────────────────────

NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=timezone.utc)


def _develop_run(run_id: int, *, age_h: float, status: str = "queued", conclusion: str | None = None) -> RunRecord:
    created = NOW - timedelta(hours=age_h)
    return RunRecord(run_id, "Service CI", "push", "a" * 40, "develop", status, conclusion, created, created)


def _line(runs, **kw) -> str:
    ctx = s0.Ctx(repo=Path("."), tree=Path("."), base="b", tip="t" * 40, base_sha="b" * 40, tree_sha="e" * 40, paths=set(), python="python3")
    return s0.livelock_line(ctx, fetch=lambda _repo: runs, now=NOW, **kw)


def test_a_develop_run_waiting_over_four_hours_prints_fired_yes() -> None:
    line = _line([_develop_run(11, age_h=5.0), _develop_run(10, age_h=9.0, status="completed", conclusion="success")])
    assert line.startswith("SERVICE_CI_LIVELOCK mode=report owner=release fired=yes") and "oldest_waiting_hours=5.0" in line, line


def test_a_recent_wait_prints_fired_no_with_the_counts_it_read() -> None:
    line = _line([_develop_run(11, age_h=1.0)])
    assert " fired=no " in line and "runs_waiting=1" in line and "runs_read=1" in line, line


def test_an_unreadable_listing_prints_unchecked_never_nothing() -> None:
    line = _line(None)
    assert line.startswith("SERVICE_CI_LIVELOCK") and "unchecked" in line and "fired=" not in line, line


def test_the_line_is_in_the_report_and_never_a_red(clone, capsys) -> None:
    """Through the real advisory table and ``main``: the line is in the one report block, a firing alarm is a report line and not a refusal."""
    work, tip = clone
    code = s0.main(["--repo", str(work), "--tip", tip, "--base", "refs/remotes/origin/develop", "--enforce"], legs_factory=lambda _ctx: ([], {}))
    out = capsys.readouterr().out
    assert code == 0 and "PUSH_STAGE0_ADVISORY SERVICE_CI_LIVELOCK mode=report owner=release unchecked" in out, out
    assert out.index("PUSH_STAGE0_ADVISORY SERVICE_CI_LIVELOCK") < out.index("PUSH_STAGE0_REPORT_END")


def test_the_firing_line_reaches_the_report_through_the_advisory_table(clone, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    fired = "SERVICE_CI_LIVELOCK mode=report owner=release fired=yes oldest_waiting_hours=5.0 last_verdict_run=10 runs_waiting=1 runs_read=2 window_hours=4"
    monkeypatch.setattr(s0, "livelock_line", lambda _ctx: fired)
    monkeypatch.setattr(s0, "ADVISORIES", (s0.livelock_line,))
    work, tip = clone
    code = s0.main(["--repo", str(work), "--tip", tip, "--base", "refs/remotes/origin/develop", "--enforce"], legs_factory=lambda _ctx: ([], {}))
    assert code == 0 and f"PUSH_STAGE0_ADVISORY {fired}" in capsys.readouterr().out


def test_a_python_without_the_nexus_package_prints_unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def no_nexus(name, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        if name == "nexus":
            raise ModuleNotFoundError("No module named 'structlog'")      # what the system Python gives: the package's own dependency is absent
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_nexus)
    line = _line([])
    assert "unchecked" in line and "not importable" in line, line


def test_the_github_read_is_bounded_by_the_module_and_off_in_the_tests() -> None:
    assert verdicts._GH_TIMEOUT_S <= 60, "the one gh call stage 0 makes is bounded"
    ctx = s0.Ctx(repo=Path("."), tree=Path("."), base="b", tip="t" * 40, base_sha="b" * 40, tree_sha="e" * 40, paths=set(), python="python3")
    assert "the GitHub read is off" in s0.livelock_line(ctx), "the autouse fixture keeps every stage 0 test off the network"


# ── M-h: the staleness advisory reuses the meta-tests leg's selection ────────

def test_the_staleness_advisory_reuses_the_selection_the_meta_tests_leg_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The advisory ran ``meta_tests.py staleness`` after the legs, which selects again (about 13 s on the real tree). The leg's ``select --json``
    now carries the report; the advisory reads it and runs nothing."""
    alarm = {"alarm": True, "line": "meta-surfaces staleness (report mode, owner release): ALARM (40.0 days old)"}
    picked = json.dumps({"always": {}, "selected": {"tests/a.py": "x"}, "known": 5, "changed": ["x"], "java": {}, "java_known": 0, "staleness": alarm})
    verbs: list[str] = []

    def fake_exec(argv, cwd, cost, extra_env=None):  # noqa: ANN001
        verbs.append(argv[2])
        return (0, picked) if argv[2] == "select" else (0, "meta-tests ran in 1.0s (exit 0)\n")

    monkeypatch.setattr(s0, "_exec", fake_exec)
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    (tree / "scripts" / "meta_tests.py").write_text("")
    ctx = s0.Ctx(repo=tmp_path, tree=tree, base="b", tip="t" * 40, base_sha="b" * 40, tree_sha="e" * 40, paths={"src/nexus/a.py"}, python="python3",
                 meta_background=True)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "meta-tests")
    s0.run_leg(leg, ctx)
    assert verbs == ["select"] and ctx.selection_staleness == alarm
    assert s0.staleness_line(ctx) == alarm["line"] and verbs == ["select"], "no second selection"
    ctx.selection_staleness = {"alarm": False, "line": "ok"}
    assert s0.staleness_line(ctx) is None and verbs == ["select"], "under the lines: silent, still no second selection"


def test_the_advisory_still_runs_the_staleness_command_when_no_selection_carried_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older tip's meta_tests.py has no ``staleness`` key in its select output, and a range with no meta-tests leg has no selection."""
    seen: list[list[str]] = []
    monkeypatch.setattr(s0, "_exec", lambda argv, cwd, cost, extra_env=None: (seen.append(list(argv)) or (0, json.dumps({"alarm": False, "line": "ok"}))))
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    (tree / "scripts" / "meta_tests.py").write_text("")
    ctx = s0.Ctx(repo=tmp_path, tree=tree, base="b", tip="t" * 40, base_sha="b" * 40, tree_sha="e" * 40, paths=set(), python="python3")
    assert s0.staleness_line(ctx) is None and [a[2] for a in seen] == ["staleness"]


# ── M-e: the hand Maven lines stop early ─────────────────────────────────────

def test_the_hand_maven_lines_the_selectors_print_carry_the_early_stop(tmp_path: Path) -> None:
    """A hand run of the engine classes stops scheduling after five failures, as stage 0's own Maven line does; CI's lines are untouched."""

    sel = mt.Selection(known={}, java_known=[], java={"service/src/test/java/dev/nexus/service/db/RawSqlGateTest.java": "walks"})
    line = mt.java_command(sel)
    assert line is not None and "-Dsurefire.skipAfterFailureCount=5" in line and "-Dtest=" in line

    picked = sat.Selection()
    sat._service(tmp_path, sat.Index(files={}), ["service/src/test/java/dev/nexus/service/AFooTest.java"], picked, {}, False, sat.Selection(), sat.Selection())
    (note,) = [n for n in picked.notes if n.startswith("service/ changed: run the touched engine classes")]
    assert "-Dsurefire.skipAfterFailureCount=5" in note and "-Dtest=AFooTest" in note


# ── the Java leg off a lab host goes through lab-remote ──────────────────────

def _routed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, tools: set[str], out: str = "", code: int = 0, env: dict[str, str] | None = None,
            lab_class: str = "") -> tuple[s0.LegResult, list[list[str]], list[Path]]:
    """The real Java leg with ``shutil.which`` and ``s0._exec`` faked: (its result, every argv it ran, every cwd)."""
    ran: list[list[str]] = []
    cwds: list[Path] = []

    def fake_exec(argv, cwd, cost, extra_env=None):  # noqa: ANN001
        ran.append(list(argv))
        cwds.append(Path(cwd))
        return code, out

    setattr_in(monkeypatch, s0, "shutil.which", lambda name, *a, **k: f"/usr/bin/{name}" if name in tools else None)
    monkeypatch.setattr(s0, "_exec", fake_exec)
    monkeypatch.delenv("NX_LOCAL_HEAVY", raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    ctx = _java_ctx(tmp_path, java_lab_class=lab_class)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "java-walkers")
    result = s0.run_leg(leg, ctx)
    return result, ran, cwds


def test_on_a_lab_host_the_leg_keeps_its_local_lab_run_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, ran, _cwds = _routed(tmp_path, monkeypatch, tools={"lab-run"}, out=_all_ran(), lab_class="lab-m")
    assert result.ok and len(ran) == 1
    assert ran[0][:3] == ["scripts/mvnw-leased.sh", "--lab-run", "lab-m"] and "lab-remote" not in ran[0]


def test_on_the_laptop_the_leg_runs_through_lab_remote_from_the_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No lab-run on PATH, so no Maven here: ``lab-remote -c lab-m -- env NX_BUILD_LEASE_WAIT=<n> scripts/mvnw-leased.sh test ...`` from the checkout
    the leg judges, with no --host. lab-remote does not forward the environment, so the lease wait is on the remote command line."""
    result, ran, cwds = _routed(tmp_path, monkeypatch, tools={"lab-remote"}, out=_all_ran())
    assert result.ok, result.detail
    (argv,) = ran
    assert argv[:5] == ["/usr/bin/lab-remote", "-c", "lab-m", "--", "env"] and "--host" not in argv
    assert argv[5] == f"NX_BUILD_LEASE_WAIT={s0.lease_wait_s()}" and argv[6] == "scripts/mvnw-leased.sh" and "--lab-run" not in argv
    assert argv[7] == "test" and any(a.startswith("-Dtest=") for a in argv) and "-Dsurefire.skipAfterFailureCount=5" in argv
    assert cwds == [_java_ctx(tmp_path).repo], "lab-remote copies the directory it is run from: the checkout"
    assert "lab-remote -c lab-m -- scripts/mvnw-leased.sh" in result.reproduce, "the reproduce line names the explicit lab-remote path"


def test_a_lab_class_given_on_the_laptop_is_the_lab_remote_class(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _result, ran, _cwds = _routed(tmp_path, monkeypatch, tools={"lab-remote"}, out=_all_ran(), lab_class="lab-s")
    assert ran[0][1:3] == ["-c", "lab-s"]


def test_a_laptop_without_lab_remote_is_unverified_with_the_command_and_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, ran, _cwds = _routed(tmp_path, monkeypatch, tools=set())
    assert ran == [] and not result.ok and result.unverified and result.detail.startswith("UNVERIFIED"), result.detail
    assert "lab-remote is not on PATH" in result.detail and "lab-remote -c lab-m -- scripts/mvnw-leased.sh" in result.reproduce


@pytest.mark.parametrize("code, out", [(98, "lab-remote: another run holds this worktree's copy\n"), (255, "lab-remote: ssh to chas failed\n"),
                                       (97, "lab-remote: the host's copy is missing\n"), (75, "lab-remote: the preflight refused the run\n")])
def test_a_lab_remote_failure_is_unverified_never_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, out: str) -> None:
    result, ran, _cwds = _routed(tmp_path, monkeypatch, tools={"lab-remote"}, out=out, code=code)
    assert len(ran) == 1 and not result.ok and result.unverified and result.detail.startswith("UNVERIFIED"), result.detail
    assert f"exited {code}" in result.detail and "lab-remote -c lab-m -- scripts/mvnw-leased.sh" in result.reproduce
    assert s0.verdict({"java-walkers": result}, enforce=True) == 0


def test_a_real_maven_red_through_lab_remote_is_red_and_a_held_lease_there_is_unverified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    red, _ran, _cwds = _routed(tmp_path, monkeypatch, tools={"lab-remote"}, out="[ERROR] Tests run: 3, Failures: 1\n", code=1)
    assert not red.ok and not red.unverified and "exited 1" in red.detail
    held, _ran, _cwds = _routed(tmp_path, monkeypatch, tools={"lab-remote"}, code=75,
                                out="build_lease_acquire: REFUSED — service build lease 'service' is held by someone\n")
    assert held.unverified and "build lease" in held.detail


def test_a_surefire_gap_through_lab_remote_is_still_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ran, _cwds = _routed(tmp_path, monkeypatch, tools={"lab-remote"}, out=_all_ran(RawSqlGateTest={"skipped": 1}))
    assert not result.ok and not result.unverified and "RawSqlGateTest skipped 1 of 4" in result.detail


def test_nx_local_heavy_keeps_the_local_run_on_the_laptop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, ran, cwds = _routed(tmp_path, monkeypatch, tools=set(), out=_all_ran(), env={"NX_LOCAL_HEAVY": "1"})
    assert result.ok and len(ran) == 1 and ran[0][0] == "scripts/mvnw-leased.sh" and not any(Path(a).name == "lab-remote" for a in ran[0])
    assert "--lab-run" not in ran[0]


def test_the_census_moved_row_alarm_reaches_the_report(clone, capsys) -> None:
    """The alarm line _census_rows prints above its alarm line is a reported finding of the leg, like the count line."""
    work, _tip = clone
    tip = _commit_file(work, "scripts/fake_census.py", _fake_census(0, "CENSUS_LINES_STALE 150\n" + CENSUS_ALARM + "\n"))
    _code, out = _main(work, tip, [s0._census_leg("fake-census", "scripts/fake_census.py")], capsys=capsys)
    assert "PUSH_STAGE0_REPORTED fake-census" in out and "  " + CENSUS_ALARM in out, out
