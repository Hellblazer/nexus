# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Phase 1 phase-review fix round of stage 0 (nexus-zzbtl.5): behaviours the review found missing in scripts/stage0_checks.py.

Each test here fails without its fix. They are in their own file because test_stage0_checks.py is near its size cap.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import stage0_checks as s0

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
            os.killpg(proc.pid, signal.SIGKILL)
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
