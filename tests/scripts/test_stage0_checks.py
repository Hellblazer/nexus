# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stage0_checks.py (nexus-zzbtl.1): the fast pre-push runner, with seeded fake legs.

The legs run in cost order (seconds-scale ones together, concurrently, then the medium ones, then the heavy one), every leg runs
whatever an earlier one found, and every red is listed in one ``PUSH_STAGE0_REPORT`` block. Report mode exits 0, ``--enforce`` exits 1
on any red, and a leg whose script is missing is a red, never a skip. The hand-over file lets ``scripts/push_check_gate.py`` skip a
light leg that stage 0 already ran green on the same tree (the push script half is test_git_push_develop_sh_stage0.py).
"""
from __future__ import annotations

import io
import json
import subprocess
import threading
from pathlib import Path

import pytest

import push_check_gate as gate
import stage0_checks as s0
import stage0_handover as ho

_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _ctx(tmp_path: Path, **over: object) -> s0.Ctx:
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    fields = {"repo": tmp_path, "tree": tree, "base": "refs/remotes/origin/develop", "tip": "t" * 40, "base_sha": "b" * 40,
              "tree_sha": "e" * 40, "paths": {"README.md"}, "python": "python3"}
    return s0.Ctx(**{**fields, **over})  # type: ignore[arg-type]


def _fake(name: str, cost: int, ok: bool, log: list[str], **kw: object) -> s0.Leg:
    def run(_ctx: s0.Ctx) -> s0.LegResult:
        log.append(name)
        return s0.LegResult(ok, "" if ok else f"{name} found a problem")
    return s0.Leg(name, cost, run, **kw)  # type: ignore[arg-type]


def _run(legs: list[s0.Leg], ctx: s0.Ctx, **kw: object) -> dict[str, s0.LegResult]:
    return s0.run_legs(legs, ctx, out=io.StringIO(), **kw)  # type: ignore[arg-type]


# ── every leg runs, every red is listed ──────────────────────────────────────

def test_all_reds_are_reported_in_one_pass(tmp_path: Path) -> None:
    log: list[str] = []
    legs = [_fake("a", s0.CHEAP, False, log), _fake("b", s0.CHEAP, True, log), _fake("c", s0.MEDIUM, False, log),
            _fake("d", s0.MEDIUM, True, log), _fake("e", s0.HEAVY, False, log)]
    ctx = _ctx(tmp_path)
    results = _run(legs, ctx)
    assert sorted(log) == ["a", "b", "c", "d", "e"], "a red leg stops nothing: every leg runs"
    text = s0.render_report(ctx, results, {}, 1.0, "report")
    assert text.count("PUSH_STAGE0_REPORT ") == 1, "one block"
    assert [ln.split()[1] for ln in text.splitlines() if ln.startswith("PUSH_STAGE0_RED ")] == ["a", "c", "e"]
    assert "red=3" in text and "examined=5" in text
    assert "a found a problem" in text and "e found a problem" in text, "each red carries its own detail"


def test_a_leg_that_raises_is_a_red_and_the_rest_still_run(tmp_path: Path) -> None:
    log: list[str] = []

    def boom(_ctx: s0.Ctx) -> s0.LegResult:
        raise RuntimeError("the leg blew up")

    legs = [s0.Leg("boom", s0.CHEAP, boom), _fake("after", s0.CHEAP, True, log), _fake("later", s0.MEDIUM, True, log)]
    results = _run(legs, _ctx(tmp_path))
    assert not results["boom"].ok and "the leg blew up" in results["boom"].detail
    assert results["after"].ok and results["later"].ok


def test_a_skipped_leg_is_listed_with_its_reason_not_hidden(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    text = s0.render_report(ctx, {}, {"java-walkers": "no service/ path in the outbound range"}, 0.1, "report")
    assert "PUSH_STAGE0_SKIPPED java-walkers reason=no service/ path in the outbound range" in text
    assert "skipped=1" in text


def test_a_leg_that_reports_shows_its_first_lines_not_all_of_them(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    detail = "\n".join(f"finding {i}" for i in range(30))
    text = s0.render_report(ctx, {"file-size": s0.LegResult(True, detail, reported=True, reproduce="uv run python scripts/file_size_ratchet.py check")},
                            {}, 0.1, "report")
    assert "PUSH_STAGE0_REPORTED file-size" in text and "finding 0" in text and "finding 5" in text and "finding 6" not in text
    assert "+24 more line(s)" in text and "red=0" in text


def test_meta_tests_leg_goes_red_at_once_when_a_stale_manifest_would_run_the_whole_set(tmp_path: Path, monkeypatch) -> None:
    calls: list[list[str]] = []

    def fake_exec(argv, cwd, cost):
        calls.append(list(argv))
        return 0, json.dumps({"always": [f"t{i}" for i in range(267)], "selected": {}, "known": 267, "changed": ["x"]})

    monkeypatch.setattr(s0, "_exec", fake_exec)
    leg = next(leg for leg in s0.build_legs(_ctx(tmp_path))[0] if leg.name == "meta-tests")
    result = leg.run(_ctx(tmp_path))
    assert not result.ok and "stale" in result.detail and "267" in result.detail and "meta_tests.py build" in result.detail
    assert all("run" not in c[2:3] for c in calls), "the full run must not start"


def test_meta_tests_leg_runs_when_the_selection_is_small(tmp_path: Path, monkeypatch) -> None:
    seen: list[str] = []

    def fake_exec(argv, cwd, cost):
        seen.append(argv[2])
        if argv[2] == "select":
            return 0, json.dumps({"always": [], "selected": {"tests/a.py": "x"}, "known": 267, "changed": ["x"]})
        return 0, "selection took 0.1s\n3 passed"

    monkeypatch.setattr(s0, "_exec", fake_exec)
    leg = next(leg for leg in s0.build_legs(_ctx(tmp_path))[0] if leg.name == "meta-tests")
    assert leg.run(_ctx(tmp_path)).ok and seen == ["select", "run"]


def test_a_clean_run_says_so(tmp_path: Path) -> None:
    log: list[str] = []
    ctx = _ctx(tmp_path)
    text = s0.render_report(ctx, _run([_fake("a", s0.CHEAP, True, log)], ctx), {}, 0.1, "report")
    assert "red=0" in text and "PUSH_STAGE0_RED" not in text


# ── order and concurrency ────────────────────────────────────────────────────

def test_cheap_legs_start_before_medium_before_heavy(tmp_path: Path) -> None:
    log: list[str] = []
    legs = [_fake("h1", s0.HEAVY, True, log), _fake("m1", s0.MEDIUM, True, log), _fake("c1", s0.CHEAP, True, log),
            _fake("m2", s0.MEDIUM, False, log), _fake("c2", s0.CHEAP, False, log)]
    _run(legs, _ctx(tmp_path))
    pos = {n: i for i, n in enumerate(log)}
    assert max(pos["c1"], pos["c2"]) < min(pos["m1"], pos["m2"])
    assert max(pos["m1"], pos["m2"]) < pos["h1"]


def test_the_cheap_legs_run_together_not_one_after_another(tmp_path: Path) -> None:
    """Two cheap legs wait for each other at a barrier: run serially, the first would time out and turn red."""
    barrier = threading.Barrier(2, timeout=10)

    def meet(_ctx: s0.Ctx) -> s0.LegResult:
        barrier.wait()
        return s0.LegResult(True)

    results = _run([s0.Leg("one", s0.CHEAP, meet), s0.Leg("two", s0.CHEAP, meet)], _ctx(tmp_path))
    assert results["one"].ok and results["two"].ok


def test_results_come_back_in_cost_order_whatever_order_the_legs_were_given(tmp_path: Path) -> None:
    log: list[str] = []
    legs = [_fake("slow", s0.HEAVY, True, log), _fake("quick", s0.CHEAP, True, log)]
    assert list(_run(legs, _ctx(tmp_path))) == ["quick", "slow"]


# ── exit codes ───────────────────────────────────────────────────────────────

def test_report_mode_exits_zero_with_reds_and_enforce_exits_one(tmp_path: Path) -> None:
    log: list[str] = []
    ctx = _ctx(tmp_path)
    red = _run([_fake("a", s0.CHEAP, False, log)], ctx)
    green = _run([_fake("a", s0.CHEAP, True, log)], ctx)
    assert s0.verdict(red, enforce=False) == 0
    assert s0.verdict(red, enforce=True) == 1
    assert s0.verdict(green, enforce=True) == 0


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


def _main(clone: tuple[Path, str], legs: list[s0.Leg], *extra: str, skipped: dict[str, str] | None = None,
          capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    work, tip = clone
    code = s0.main(["--repo", str(work), "--tip", tip, "--base", "refs/remotes/origin/develop", *extra],
                   legs_factory=lambda _ctx: (legs, skipped or {}))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_main_in_report_mode_exits_zero_on_a_red_and_prints_the_report(clone, capsys) -> None:
    log: list[str] = []
    code, out, _err = _main(clone, [_fake("a", s0.CHEAP, False, log), _fake("b", s0.CHEAP, True, log)], capsys=capsys)
    assert code == 0 and "PUSH_STAGE0_RED a" in out and "mode=report" in out


def test_main_with_enforce_exits_one_on_a_red(clone, capsys) -> None:
    log: list[str] = []
    code, out, _err = _main(clone, [_fake("a", s0.CHEAP, False, log)], "--enforce", capsys=capsys)
    assert code == 1 and "mode=enforce" in out


def test_main_with_enforce_and_no_red_exits_zero(clone, capsys) -> None:
    log: list[str] = []
    code, _out, _err = _main(clone, [_fake("a", s0.CHEAP, True, log)], "--enforce", capsys=capsys)
    assert code == 0


def test_only_runs_the_named_legs_and_writes_no_handover(clone, capsys, tmp_path: Path) -> None:
    log: list[str] = []
    path = tmp_path / "handover.json"
    code, out, _err = _main(clone, [_fake("a", s0.CHEAP, False, log), _fake("b", s0.CHEAP, True, log)], "--only", "b", "--handover", str(path), capsys=capsys)
    assert code == 0 and log == ["b"] and "PUSH_STAGE0_RED" not in out and not path.exists()
    code, out, _err = _main(clone, [_fake("a", s0.CHEAP, True, log)], "--only", "nope", capsys=capsys)
    assert code == 2 and "PUSH_STAGE0_ERROR" in out and "nope" in out


def test_main_removes_the_tips_tree_it_made(clone, capsys, tmp_path: Path) -> None:
    work, _tip = clone
    before = _git("worktree", "list", "--porcelain", cwd=work)
    log: list[str] = []
    _main(clone, [_fake("a", s0.CHEAP, True, log)], capsys=capsys)
    assert _git("worktree", "list", "--porcelain", cwd=work) == before


# ── a missing script is a red ────────────────────────────────────────────────

def test_a_leg_whose_script_is_missing_is_a_red_never_a_skip(tmp_path: Path) -> None:
    log: list[str] = []
    leg = _fake("needs-script", s0.CHEAP, True, log, needs=("scripts/not_there.py",))
    results = _run([leg], _ctx(tmp_path))
    assert not results["needs-script"].ok and log == [], "the leg body never ran"
    assert "scripts/not_there.py" in results["needs-script"].detail and "missing" in results["needs-script"].detail


def test_every_real_census_leg_is_selected_and_red_on_a_tree_with_no_scripts(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    legs, skipped = s0.build_legs(ctx)
    names = {leg.name for leg in legs}
    census = {"rdr229-p31-writer-census", "rdr229-p31-move-template-census", "rdr229-p35b-reader-census",
              "rdr229-p35c-java-reader-census", "rdr229-p35c-i8-census"}
    assert census <= names, "all five RDR-229 censuses are legs"
    results = _run([leg for leg in legs if leg.name in census], ctx)
    for name in census:
        assert not results[name].ok and "missing" in results[name].detail, name


def _stub_census(tree: Path, script: str, exit_code: int) -> None:
    path = tree / "scripts" / script
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"import sys\nprint('args', sys.argv[1:])\nsys.exit({exit_code})\n")


def test_a_census_leg_runs_the_script_against_the_tree_with_check_and_reads_its_exit_code(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _stub_census(ctx.tree, "rdr229_p31_writer_census.py", 1)
    _stub_census(ctx.tree, "rdr229_p35b_reader_census.py", 0)
    legs = {leg.name: leg for leg in s0.build_legs(ctx)[0]}
    red = s0.run_leg(legs["rdr229-p31-writer-census"], ctx)
    green = s0.run_leg(legs["rdr229-p35b-reader-census"], ctx)
    assert not red.ok and green.ok
    assert f"'{ctx.tree}', '--check'" in red.detail, "the tree root and --check reach the script"


# ── selection: the Java walkers and the release legs ─────────────────────────

WALKERS = ("TenantKeyedStateGateTest", "CollectionRouteCensusTest", "EgressGuardCensusTest", "RawSqlGateTest",
           "SqlStringLiteralGateTest", "KeyedRoutesCensusTest", "ChildRowLockerCensusTest")


def test_the_java_leg_is_skipped_with_a_reason_unless_service_is_in_the_range(tmp_path: Path) -> None:
    legs, skipped = s0.build_legs(_ctx(tmp_path, paths={"src/nexus/cli.py"}))
    assert "java-walkers" not in {leg.name for leg in legs} and "service/" in skipped["java-walkers"]
    legs, skipped = s0.build_legs(_ctx(tmp_path, paths={"service/src/main/java/dev/nexus/service/A.java"}))
    assert "java-walkers" in {leg.name for leg in legs} and "java-walkers" not in skipped


def test_the_java_command_is_one_leased_maven_run_naming_all_seven_classes(tmp_path: Path) -> None:
    argv = s0.java_command(list(WALKERS), hand=True, lab_class="")
    assert argv[0].endswith("scripts/mvnw-leased.sh") and argv.count("test") == 1
    (dtest,) = [a for a in argv if a.startswith("-Dtest=")]
    assert sorted(dtest.removeprefix("-Dtest=").split(",")) == sorted(WALKERS)
    assert "-Dsurefire.skipAfterFailureCount=5" in argv, "a hand run stops early"
    assert "-Dsurefire.skipAfterFailureCount=5" not in s0.java_command(list(WALKERS), hand=False, lab_class="")
    assert s0.java_command(list(WALKERS), hand=True, lab_class="lab-m")[1:3] == ["--lab-run", "lab-m"]


def test_a_walker_class_the_tree_lacks_is_a_red_naming_it_and_the_others_still_run(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, paths={"service/src/main/java/A.java"})
    for name in WALKERS[1:]:
        (ctx.tree / "service/src/test/java/dev/nexus/service" / f"{name}.java").parent.mkdir(parents=True, exist_ok=True)
        (ctx.tree / "service/src/test/java/dev/nexus/service" / f"{name}.java").write_text("class X {}\n")
    missing, present = s0.java_walker_classes(ctx.tree)
    assert missing == [WALKERS[0]] and sorted(present) == sorted(WALKERS[1:])


def test_release_legs_are_added_only_with_release(tmp_path: Path) -> None:
    plain = {leg.name for leg in s0.build_legs(_ctx(tmp_path))[0]}
    rel = {leg.name for leg in s0.build_legs(_ctx(tmp_path, release=True))[0]}
    extra = {"release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage", "release-plugins-static"}
    assert not (extra & plain) and extra <= rel


def test_step8_greps_flag_a_manifest_that_disagrees_with_pyproject(tmp_path: Path) -> None:
    root = tmp_path / "rel"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / "conexus/.claude-plugin").mkdir(parents=True)
    (root / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "9.9.9"\n')
    (root / ".claude-plugin/marketplace.json").write_text(json.dumps({"plugins": [{"name": "conexus", "version": "9.9.9", "source": {"ref": "v9.9.9"}}]}))
    (root / "conexus/.claude-plugin/plugin.json").write_text(json.dumps({"version": "9.9.8"}))
    problems = s0.step8_version_problems(root)
    assert any("conexus/.claude-plugin/plugin.json" in p and "9.9.8" in p for p in problems)
    (root / "conexus/.claude-plugin/plugin.json").write_text(json.dumps({"version": "9.9.9"}))
    assert [p for p in s0.step8_version_problems(root) if "conexus/.claude-plugin/plugin.json" in p] == []


def test_the_first_run_triage_gate_reads_the_two_closed_statuses_only() -> None:
    good = "F1 | fixed abc1234 | x | r\nF2 | accepted (Sam 2026-11-10, in chat) | x | r\n"
    assert s0.first_run_triage_problem(good) is None
    bad = good + "F3 | fix-8.9.1 | x | r\nF4 | proposed-accept | x | r\n"
    assert "F3" in (s0.first_run_triage_problem(bad) or "") and "F4" in (s0.first_run_triage_problem(bad) or "")
    assert "UNVERIFIED" in (s0.first_run_triage_problem("no finding lines here\n") or "")


# ── the two named spots other beads fill ─────────────────────────────────────

def test_the_staleness_and_livelock_lines_have_their_named_homes_and_print_nothing_yet(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert s0.staleness_line(ctx) is None, "nexus-zzbtl.3 fills this"
    assert s0.livelock_line(ctx) is None, "nexus-zzbtl.4 fills this"
    assert "PUSH_STAGE0_ADVISORY" not in s0.render_report(ctx, {}, {}, 0.0, "report")


def test_an_advisory_line_prints_inside_the_one_report_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s0, "ADVISORIES", (lambda _ctx: "the meta-surface manifest is 31 days old",))
    text = s0.render_report(_ctx(tmp_path), {}, {}, 0.0, "report").splitlines()
    assert text[0].startswith("PUSH_STAGE0_REPORT ") and text[-1] == "PUSH_STAGE0_REPORT_END"
    assert "PUSH_STAGE0_ADVISORY the meta-surface manifest is 31 days old" in text[1:-1]


# ── the hand-over to push_check_gate ─────────────────────────────────────────

def test_a_green_leg_is_handed_over_for_the_same_tree_and_base_and_not_for_another(tmp_path: Path) -> None:
    path = tmp_path / "ho" / "tree.json"
    ho.write(path, "T1", "B1", {"file-size": {"ok": True, "reported": False, "seconds": 0.4},
                                "ruff": {"ok": False, "reported": False, "seconds": 1.0}}, clean=True)
    assert set(ho.green(path, "T1", "B1")) == {"file-size"}, "a red leg is never handed over"
    assert ho.green(path, "T2", "B1") == {} and ho.green(path, "T1", "B2") == {}
    assert ho.green(tmp_path / "absent.json", "T1", "B1") == {}
    path.write_text("not json")
    assert ho.green(path, "T1", "B1") == {}, "an unreadable file hands over nothing"


def test_main_writes_the_handover_with_the_gate_legs_it_ran_green(clone, capsys, tmp_path: Path) -> None:
    work, tip = clone
    log: list[str] = []
    path = tmp_path / "handover.json"
    _main(clone, [_fake("file-size", s0.CHEAP, True, log), _fake("ruff", s0.CHEAP, False, log)], "--handover", str(path), capsys=capsys)
    tree = _git("rev-parse", f"{tip}^{{tree}}", cwd=work)
    base = _git("rev-parse", "refs/remotes/origin/develop", cwd=work)
    assert set(ho.green(path, tree, base)) == {"file-size"}


def test_reuse_green_skips_a_pure_leg_green_on_this_tree_and_reruns_the_reds(clone, capsys, tmp_path: Path) -> None:
    path = tmp_path / "handover.json"
    log: list[str] = []

    def legs() -> list[s0.Leg]:
        return [_fake("pure-green", s0.CHEAP, True, log), _fake("pure-red", s0.CHEAP, False, log)]

    _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    assert sorted(log) == ["pure-green", "pure-red"]
    log.clear()
    _code, out, _err = _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    assert log == ["pure-red"], "the green leg was not run again; the red one was"
    assert "PUSH_STAGE0_REUSED pure-green" in out


def test_a_leg_that_reads_the_working_tree_is_reused_only_while_the_checkout_is_clean(clone, capsys, tmp_path: Path) -> None:
    work, _tip = clone
    path = tmp_path / "handover.json"
    log: list[str] = []

    def legs() -> list[s0.Leg]:
        return [_fake("walks-the-checkout", s0.MEDIUM, True, log, pure=False)]

    _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    log.clear()
    _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    assert log == [], "clean both times: reused"
    (work / "stray.txt").write_text("an untracked file the leg could read")
    _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    assert log == ["walks-the-checkout"], "the working tree changed under it: it runs again"


# ── push_check_gate skips what stage 0 handed over ───────────────────────────

@pytest.fixture()
def gate_repo(tmp_path: Path) -> tuple[Path, str, str, str]:
    """(repo, base sha, tip sha, tip tree): the base carries the arming script, the tip adds a note."""
    repo = tmp_path / "g"
    repo.mkdir()
    _git("init", "-q", "--initial-branch=develop", cwd=repo)
    (repo / "scripts").mkdir()
    (repo / gate.ARMING_SCRIPT).write_text("# the arming script\n")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "base", cwd=repo)
    base = _git("rev-parse", "HEAD", cwd=repo)
    (repo / "note.md").write_text("note")
    _git("add", "note.md", cwd=repo)
    _git("commit", "-q", "-m", "tip", cwd=repo)
    tip = _git("rev-parse", "HEAD", cwd=repo)
    return repo, base, tip, _git("rev-parse", f"{tip}^{{tree}}", cwd=repo)


def _gate_run(repo: Path, base: str, tip: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, results: Path | None) -> tuple[list[str], str]:
    ran: list[str] = []

    def fake_run_check(spec, *_a, **_k):  # noqa: ANN001, ANN002, ANN003
        ran.append(spec.name)
        return gate.Outcome(spec.name, True, seconds=0.1)

    monkeypatch.setattr(gate, "run_check", fake_run_check)
    work = tmp_path / "gw"
    work.mkdir(exist_ok=True)
    err = io.StringIO()
    code = gate.run_gate(repo, base, tip, [], {}, work, "python3", out=io.StringIO(), err=err, stage0_results=results)
    assert code == 0, err.getvalue()
    return ran, err.getvalue()


def test_the_gate_skips_a_light_leg_stage_0_ran_green_on_this_tree(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, tree = gate_repo
    results = tmp_path / "h.json"
    ho.write(results, tree, base, {"file-size": {"ok": True, "reported": False, "seconds": 0.2},
                                   "changelog": {"ok": True, "reported": False, "seconds": 0.2},
                                   "context-budget": {"ok": True, "reported": False, "seconds": 0.2},
                                   "changelog-coverage": {"ok": True, "reported": False, "seconds": 0.2}}, clean=True)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert ran == ["changelog-coverage"], "only a leg stage 0 does not own runs again (coverage is not a stage-0 leg)"
    assert "file-size(stage0)" in err and "changelog(stage0)" in err and "context-budget(stage0)" in err


def test_the_gate_runs_every_leg_when_the_handover_is_for_another_tree(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, _tree = gate_repo
    results = tmp_path / "h.json"
    ho.write(results, "0" * 40, base, {"file-size": {"ok": True, "reported": False, "seconds": 0.2}}, clean=True)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"] and "(stage0)" not in err


def test_the_gate_runs_every_leg_with_no_handover_file(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, _tree = gate_repo
    ran, _err = _gate_run(repo, base, tip, tmp_path, monkeypatch, None)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"]
