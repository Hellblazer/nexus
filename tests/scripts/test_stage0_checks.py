# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stage0_checks.py (nexus-zzbtl.1): the fast pre-push runner, with seeded fake legs.

The legs run in cost order (seconds-scale ones together, concurrently, then the medium ones, then the heavy one), every leg runs
whatever an earlier one found, and every red is listed in one ``PUSH_STAGE0_REPORT`` block. Report mode exits 0, ``--enforce`` exits 1
on any red, and a leg whose script is missing is a red, never a skip. The hand-over file lets ``scripts/push_check_gate.py`` skip a
light leg that stage 0 already ran green on the same tree (the push script half is test_git_push_develop_sh_stage0.py).
"""
from __future__ import annotations

import concurrent.futures
import dataclasses
import io
import os
import json
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import push_check_gate as gate
import stage0_checks as s0
import stage0_handover as ho
from tests._module_seam import setattr_in

REPO = Path(__file__).resolve().parents[2]

_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]


@pytest.fixture(autouse=True)
def _checks_may_start_again():
    """stop_children() refuses new checks for the rest of the process (production never resets it), and a run that ends on a signal can leave
    the handler's deferral state set; every test starts and ends with both cleared."""
    gate._STOPPING[0] = False
    s0._DEFER[0] = False
    s0._PENDING.clear()
    yield
    gate._STOPPING[0] = False
    s0._DEFER[0] = False
    s0._PENDING.clear()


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


# ── the meta-tests leg ───────────────────────────────────────────────────────

def _meta_leg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, select: tuple[int, str], run: tuple[int, str] = (0, "")) -> tuple[s0.LegResult, list[str]]:
    """The real meta-tests leg with ``scripts/meta_tests.py`` faked: (its result, which verbs ran)."""
    verbs: list[str] = []

    def fake_exec(argv, cwd, cost):  # noqa: ANN001
        verbs.append(argv[2])
        return select if argv[2] == "select" else run

    monkeypatch.setattr(s0, "_exec", fake_exec)
    ctx = _ctx(tmp_path, paths={"src/nexus/cli.py"})   # a docs-only range skips the leg (tests/scripts/test_stage0_meta_background.py)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "meta-tests")
    return s0.run_leg(dataclasses.replace(leg, needs=()), ctx), verbs


def _picked(*, always: dict[str, str] | None = None, selected: dict[str, str] | None = None, known: int = 5) -> tuple[int, str]:
    return 0, json.dumps({"always": always or {}, "selected": selected or {}, "known": known, "changed": ["x"], "java": {}, "java_known": 0})


NEW = "not in the manifest (new since the build): surface unknown"
MOVED = "it, a tests/ module it imports or a conftest above it changed since the manifest was built: surface may have moved"


def test_meta_tests_leg_is_unverified_and_runs_nothing_when_no_meta_test_is_selectable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    always = {f"tests/t{i}.py": (NEW if i < 2 else MOVED) for i in range(5)}
    result, verbs = _meta_leg(tmp_path, monkeypatch, _picked(always=always, known=5))
    assert not result.ok and verbs == ["select"], "the run never starts"
    assert result.detail.startswith("UNVERIFIED") and "5 of 5" in result.detail
    assert "2 absent from the manifest" in result.detail and "3 whose recorded surface no longer matches" in result.detail
    assert "meta_tests.py build" in result.detail and "shared helper or conftest" in result.detail


def test_meta_tests_leg_runs_a_large_selection_that_is_not_the_whole_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """There is no threshold: only a selection of every known test is unusable. 100 of 267 runs, under the leg's time bound."""
    always = {f"tests/t{i}.py": MOVED for i in range(100)}
    result, verbs = _meta_leg(tmp_path, monkeypatch, _picked(always=always, known=267), (0, "selection took 1s\nmeta-tests ran in 5.0s (exit 0)\n"))
    assert result.ok and verbs == ["select", "run"]


def test_meta_tests_leg_is_green_when_the_diff_reaches_none_and_the_tool_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, verbs = _meta_leg(tmp_path, monkeypatch, _picked(known=267), (0, "selection took 1s\nno Python meta-test selected\n"))
    assert result.ok and verbs == ["select", "run"]


def test_meta_tests_leg_is_red_when_the_run_ends_without_a_verdict_line(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _verbs = _meta_leg(tmp_path, monkeypatch, _picked(selected={"tests/a.py": "x"}), (0, "selection took 1s\n"))
    assert not result.ok and "verdict" in result.detail


def test_meta_tests_leg_is_red_when_the_run_exits_nonzero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, _verbs = _meta_leg(tmp_path, monkeypatch, _picked(selected={"tests/a.py": "x"}), (1, "selection took 1s\n1 failed\n"))
    assert not result.ok and "exited 1" in result.detail


@pytest.mark.parametrize("select", [(2, "boom"), (0, "not json"), (0, "[1, 2]")])
def test_meta_tests_leg_is_unverified_when_the_selection_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, select: tuple[int, str]) -> None:
    result, verbs = _meta_leg(tmp_path, monkeypatch, select)
    assert not result.ok and result.detail.startswith("UNVERIFIED") and verbs == ["select"]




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


def test_the_move_template_leg_runs_the_census_script_with_check_like_the_other_four(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    _stub_census(ctx.tree, "rdr229_p31_move_template_census.py", 1)
    leg = {leg.name: leg for leg in s0.build_legs(ctx)[0]}["rdr229-p31-move-template-census"]
    red = s0.run_leg(leg, ctx)
    assert not red.ok and f"'{ctx.tree}', '--check'" in red.detail
    _stub_census(ctx.tree, "rdr229_p31_move_template_census.py", 0)
    assert s0.run_leg(leg, ctx).ok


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
    extra = {"release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage", "release-plugins-static",
             "release-go-freeze"}
    assert not (extra & plain) and extra <= rel


def _floor_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **over: object) -> dict[str, list[str]]:
    """The command each release floor leg builds, through the module's own seam (_exec), with no floor check run."""
    seen: dict[str, list[str]] = {}
    ctx = _ctx(tmp_path, release=True, **over)

    def recorder(name: str):
        def fake(command: list[str], cwd: Path, cost: int, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
            seen[name] = command
            return 0, ""
        return fake

    for leg in s0.build_legs(ctx)[0]:
        if leg.name.startswith("release-floor"):
            monkeypatch.setattr(s0, "_exec", recorder(leg.name))
            assert leg.run(ctx).ok
            seen[leg.name + ":reproduce"] = [leg.reproduce]
    return seen


def test_the_paired_deploy_floor_leg_forwards_the_tag_age_window_only_when_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    given = _floor_commands(tmp_path, monkeypatch, paired_deploy="engine-service-v0.1.9", paired_tag_max_age_hours="120")
    assert given["release-floor"][-4:] == ["--paired-deploy", "engine-service-v0.1.9", "--paired-tag-max-age-hours", "120"], given["release-floor"]
    assert "--paired-tag-max-age-hours 120" in given["release-floor:reproduce"][0], "the reproduce line carries it too"
    plain = _floor_commands(tmp_path, monkeypatch, paired_deploy="engine-service-v0.1.9")
    assert "--paired-tag-max-age-hours" not in plain["release-floor"] and "--paired-tag-max-age-hours" not in plain["release-floor:reproduce"][0]
    assert plain["release-floor"][-2:] == ["--paired-deploy", "engine-service-v0.1.9"]
    bare = _floor_commands(tmp_path, monkeypatch)
    assert bare["release-floor"][-1] == "scripts/check_engine_release_floor.py", "no paired tag, no flag"


def test_the_tag_age_window_does_not_reach_the_windows_leg_and_needs_a_paired_tag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    both = _floor_commands(tmp_path, monkeypatch, paired_deploy="engine-service-v0.1.9", paired_tag_max_age_hours="120", require_windows="engine-service-v0.1.9")
    assert "--paired-tag-max-age-hours" not in both["release-floor-windows"], "the window belongs to --paired-deploy"
    assert both["release-floor-windows"][-2:] == ["--require-windows", "engine-service-v0.1.9"]
    with pytest.raises(SystemExit):
        s0.main(["--release", "--paired-tag-max-age-hours", "120"])  # a window with no paired tag to apply it to is a usage error


TAG_SHA, CLIENT_SHA = "a" * 40, "b" * 40


def _go_leg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: tuple[int, str] | None, **over: str) -> tuple[s0.LegResult, list[list[str]]]:
    """The go-freeze leg's result and the commands it ran, through the module's own seam (_exec); no GitHub read."""
    ctx = _ctx(tmp_path, release=True, **over)
    ran: list[list[str]] = []

    def fake(command: list[str], cwd: Path, cost: int, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
        ran.append(command)
        assert reply is not None, "no sha named: nothing is run"
        return reply

    monkeypatch.setattr(s0, "_exec", fake)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "release-go-freeze")
    return leg.run(ctx), ran


def test_the_go_freeze_leg_forwards_only_the_shas_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ok = (0, f"RELEASE_GO_FREEZE_OK owner=release --tag-sha {TAG_SHA} green\n")
    _, ran = _go_leg(tmp_path, monkeypatch, ok, go_tag_sha=TAG_SHA, go_client_sha=CLIENT_SHA)
    assert ran[0][1:] == ["scripts/check_release_go.py", "--tag-sha", TAG_SHA, "--client-sha", CLIENT_SHA]
    _, ran = _go_leg(tmp_path, monkeypatch, ok, go_client_sha=CLIENT_SHA)
    assert ran[0][1:] == ["scripts/check_release_go.py", "--client-sha", CLIENT_SHA], "a client-only cut names one sha"


def test_the_go_freeze_leg_is_report_mode_a_report_is_green_and_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ok, _ = _go_leg(tmp_path, monkeypatch, (0, "RELEASE_GO_FREEZE_OK owner=release --tag-sha x green\n"), go_tag_sha=TAG_SHA)
    assert ok.ok and not ok.reported and not ok.detail
    line = f"RELEASE_GO_FREEZE_REPORT owner=release --tag-sha {TAG_SHA} CodeQL cancelled"
    found, _ = _go_leg(tmp_path, monkeypatch, (0, f"noise\n{line}\n"), go_tag_sha=TAG_SHA)
    assert found.ok and found.reported and found.detail == line, "report mode (rule (h)): the finding is reported, never red"


@pytest.mark.parametrize("reply", [(1, "Traceback (most recent call last):\nImportError: nexus"), (0, "no marker at all")])
def test_the_go_freeze_leg_with_no_marker_is_reported_unchecked_never_green_silently(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                   reply: tuple[int, str]) -> None:
    result, _ = _go_leg(tmp_path, monkeypatch, reply, go_tag_sha=TAG_SHA)
    assert result.ok and result.reported and result.detail.startswith("unchecked:") and "RELEASE_GO_FREEZE_" in result.detail


def test_the_go_freeze_leg_past_its_time_is_reported_unchecked_never_red(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(tmp_path, release=True, go_tag_sha=TAG_SHA)

    def slow(command: list[str], cwd: Path, cost: int, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
        raise subprocess.TimeoutExpired(command, 300)

    monkeypatch.setattr(s0, "_exec", slow)
    leg = dataclasses.replace(next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "release-go-freeze"), needs=())
    result = s0.run_leg(leg, ctx)  # through run_leg, which turns an uncaught TimeoutExpired into a red
    assert result.ok and result.reported and result.detail.startswith("unchecked:") and "ran past" in result.detail


def test_the_go_freeze_leg_with_no_sha_reports_unchecked_and_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, ran = _go_leg(tmp_path, monkeypatch, None)
    assert ran == [] and result.ok and result.reported and "--go-tag-sha" in result.detail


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


def _fake_nx(bin_dir: Path, version: str) -> Path:
    bin_dir.mkdir(parents=True)
    nx = bin_dir / "nx"
    nx.write_text(f"#!/bin/sh\necho 'nx, version {version}'\n")
    nx.chmod(0o755)
    return bin_dir


def _greps_detail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: list[Path]) -> str:
    """The step8 greps leg's detail for a tree at 9.9.9 with exactly *path* on PATH."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "9.9.9"\n')
    monkeypatch.setenv("PATH", os.pathsep.join(str(p) for p in path))
    return s0._step8_greps_leg().run(_ctx(tmp_path, repo=tmp_path)).detail


@pytest.mark.skipif(os.name == "nt", reason="the fake nx is a sh script; the release cut runs on macOS")
@pytest.mark.parametrize("named_by", ["repo_dot_venv", "VIRTUAL_ENV", "sys_prefix"])
def test_step8_greps_read_the_installed_nx_not_the_project_venvs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named_by: str) -> None:
    """nexus-wdst1: under ``uv run`` the venv's bin leads PATH, so the editable nx (already the new version) was read as the installed one."""
    venv = tmp_path / (".venv" if named_by == "repo_dot_venv" else "elsewhere")
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    if named_by == "VIRTUAL_ENV":
        monkeypatch.setenv("VIRTUAL_ENV", str(venv))
    if named_by == "sys_prefix":
        setattr_in(monkeypatch, s0, "sys.prefix", str(venv))
        setattr_in(monkeypatch, s0, "sys.base_prefix", str(tmp_path / "base"))
    venv_bin = _fake_nx(venv / "bin", "9.9.9")
    tool_bin = _fake_nx(tmp_path / "tool" / "bin", "9.9.8")

    assert "already prints" not in _greps_detail(tmp_path, monkeypatch, [venv_bin, tool_bin])

    (tool_bin / "nx").write_text("#!/bin/sh\necho 'nx, version 9.9.9'\n")
    assert "nx --version already prints 9.9.9" in _greps_detail(tmp_path, monkeypatch, [venv_bin, tool_bin]), "the installed tool is still read"

    (tool_bin / "nx").unlink()
    assert "UNVERIFIED: nx is not on PATH outside this project's virtualenv" in _greps_detail(tmp_path, monkeypatch, [venv_bin, tool_bin]), "the venv's nx never stands in"


def test_the_first_run_triage_gate_reads_the_two_closed_statuses_only() -> None:
    good = "F1 | fixed abc1234 | x | r\nF2 | accepted (Sam 2026-11-10, in chat) | x | r\n"
    assert s0.first_run_triage_problem(good) is None
    bad = good + "F3 | fix-8.9.1 | x | r\nF4 | proposed-accept | x | r\n"
    assert "F3" in (s0.first_run_triage_problem(bad) or "") and "F4" in (s0.first_run_triage_problem(bad) or "")
    assert "UNVERIFIED" in (s0.first_run_triage_problem("no finding lines here\n") or "")


# ── the two named spots other beads fill ─────────────────────────────────────

def test_the_staleness_advisory_has_nothing_to_say_on_a_tree_with_no_meta_tests(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    assert s0.staleness_line(ctx) is None, "a tree with no scripts/meta_tests.py has no staleness to report"


def test_the_staleness_line_prints_the_alarm_and_stays_silent_under_the_lines(tmp_path: Path) -> None:
    """The real meta_tests.py on a scratch tree: a manifest that cannot be dated is over the age line, so stage 0 prints the alarm read
    from the JSON report (not the UNVERIFIED fallback); a corrupt manifest, unreadable output, or a report with no alarm field is an
    UNVERIFIED line, never silence; a report under both lines prints nothing."""
    ctx = _ctx(tmp_path, python=sys.executable)
    script = ctx.tree / "scripts" / "meta_tests.py"
    script.parent.mkdir()
    shutil.copy(REPO / "scripts" / "meta_tests.py", script)
    line = s0.staleness_line(ctx)
    assert line is not None and line.startswith("meta-surfaces staleness") and "ALARM (age unknown)" in line, line
    assert f"PUSH_STAGE0_ADVISORY {line}" in s0.render_report(ctx, {}, {}, 0.0, "report")

    manifest = ctx.tree / "tests" / "meta_surfaces.json.gz"
    manifest.parent.mkdir()
    manifest.write_bytes(b"not gzip")
    assert (s0.staleness_line(ctx) or "").startswith("UNVERIFIED: scripts/meta_tests.py staleness --json gave no readable report (exit 1)")
    manifest.unlink()

    argv_log = tmp_path / "argv.json"
    script.write_text(f'import json, sys; open({str(argv_log)!r}, "w").write(json.dumps(sys.argv[1:]))\n'
                      'print("warn {not json}", file=sys.stderr); print(json.dumps({"alarm": True, "line": "the alarm"}))\n')
    assert s0.staleness_line(ctx) == "the alarm"
    assert json.loads(argv_log.read_text()) == ["staleness", "--repo", str(ctx.tree), "--json"]
    script.write_text('import json; print(json.dumps({"alarm": False, "line": "ok"}))\n')
    assert s0.staleness_line(ctx) is None
    for body in ('import json; print(json.dumps({"error": "x"}))\n', 'import sys; print("boom"); sys.exit(2)\n'):
        script.write_text(body)
        assert (s0.staleness_line(ctx) or "").startswith("UNVERIFIED: scripts/meta_tests.py staleness --json gave no readable report"), body


def test_main_reads_the_advisories_while_the_tips_tree_still_exists(clone, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    """main removes the tip's tree before it prints the report, so an advisory that reads the tree must run before that."""
    monkeypatch.setattr(s0, "ADVISORIES", (lambda ctx: f"tree present={ctx.tree.is_dir()}",))
    _code, out, _err = _main(clone, [_fake("a", s0.CHEAP, True, [])], capsys=capsys)
    assert "PUSH_STAGE0_ADVISORY tree present=True" in out, out


def test_an_advisory_line_prints_inside_the_one_report_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s0, "ADVISORIES", (lambda _ctx: "the meta-surface manifest is 31 days old",))
    text = s0.render_report(_ctx(tmp_path), {}, {}, 0.0, "report").splitlines()
    assert text[0].startswith("PUSH_STAGE0_REPORT ") and text[-1] == "PUSH_STAGE0_REPORT_END"
    assert "PUSH_STAGE0_ADVISORY the meta-surface manifest is 31 days old" in text[1:-1]


# ── the hand-over to push_check_gate ─────────────────────────────────────────

def test_main_writes_the_handover_with_the_gate_legs_it_ran_green(clone, capsys, tmp_path: Path) -> None:
    work, tip = clone
    log: list[str] = []
    path = tmp_path / "handover.json"
    _main(clone, [_fake("file-size", s0.CHEAP, True, log), _fake("ruff", s0.CHEAP, False, log)], "--handover", str(path), capsys=capsys)
    tree = _git("rev-parse", f"{tip}^{{tree}}", cwd=work)
    base = _git("rev-parse", "refs/remotes/origin/develop", cwd=work)
    assert set(ho.green(path, tree, base, tip)) == {"file-size"}
    body = json.loads(path.read_text())
    assert body["tip"] == tip and body["head_is_tip"] is True and body["clean"] is True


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


_GREEN_LEGS = {n: {"ok": True, "reported": False, "seconds": 0.2} for n in ("file-size", "changelog", "context-budget", "changelog-coverage")}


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
    ho.write(results, tree, base, tip, _GREEN_LEGS, clean=True, head_is_tip=True)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert ran == ["changelog-coverage"], "only a leg stage 0 does not own runs again (coverage is not a stage-0 leg)"
    assert "file-size(stage0)" in err and "changelog(stage0)" in err and "context-budget(stage0)" in err


def test_the_gate_runs_every_leg_when_the_handover_is_for_another_tree(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, _tree = gate_repo
    results = tmp_path / "h.json"
    ho.write(results, "0" * 40, base, tip, _GREEN_LEGS, clean=True, head_is_tip=True)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"] and "(stage0)" not in err


def test_the_gate_runs_every_leg_when_the_handover_is_for_another_base(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, tree = gate_repo
    results = tmp_path / "h.json"
    ho.write(results, tree, "1" * 40, tip, _GREEN_LEGS, clean=True, head_is_tip=True)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"] and "(stage0)" not in err


def test_the_gate_runs_every_leg_when_the_handover_is_for_another_tip_with_the_same_tree(gate_repo, tmp_path: Path,
                                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """The wire ledger reads commit history, so a rewritten tip whose tree is unchanged must not inherit its greens."""
    repo, base, tip, tree = gate_repo
    results = tmp_path / "h.json"
    ho.write(results, tree, base, "2" * 40, _GREEN_LEGS, clean=True, head_is_tip=True)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"] and "(stage0)" not in err


def test_the_gate_ignores_a_handover_file_in_a_directory_others_can_write(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, tree = gate_repo
    results = tmp_path / "ho" / "h.json"
    ho.write(results, tree, base, tip, _GREEN_LEGS, clean=True, head_is_tip=True)
    results.parent.chmod(0o777)
    ran, err = _gate_run(repo, base, tip, tmp_path, monkeypatch, results)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"] and "(stage0)" not in err


def test_the_gate_runs_every_leg_with_no_handover_file(gate_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, base, tip, _tree = gate_repo
    ran, _err = _gate_run(repo, base, tip, tmp_path, monkeypatch, None)
    assert sorted(ran) == ["changelog", "changelog-coverage", "context-budget", "file-size"]

# ── a leg that reads the checkout must not judge another tree ────────────────

CODE_PATHS = {"src/nexus/cli.py"}   # a range with a code path: the meta-tests leg is not skipped as docs-only


def _checkout_legs(ctx: s0.Ctx) -> dict[str, s0.Leg]:
    return {leg.name: leg for leg in s0.build_legs(ctx)[0] if not leg.pure}


CHECKOUT_LEGS = ["meta-tests", "java-walkers", "release-floor", "release-step8-greps", "release-step8-pytest", "release-first-run-triage",
                 "release-plugins-static", "release-go-freeze"]


@pytest.mark.parametrize("name", CHECKOUT_LEGS)
def test_a_leg_that_reads_the_checkout_is_unverified_when_the_tip_is_not_head(tmp_path: Path, name: str) -> None:
    ctx = _ctx(tmp_path, head_is_tip=False, release=True, with_java=True, paths=CODE_PATHS)
    ran: list[str] = []
    leg = dataclasses.replace(_checkout_legs(ctx)[name], run=lambda _c: ran.append(name) or s0.LegResult(True))
    result = s0.run_leg(leg, ctx)
    assert not result.ok and result.detail.startswith("UNVERIFIED") and "tip is not HEAD" in result.detail
    assert ran == [], "the leg body never ran against the wrong tree"


@pytest.mark.parametrize("name", CHECKOUT_LEGS)
def test_the_same_leg_runs_when_the_tip_is_head(tmp_path: Path, name: str) -> None:
    ctx = _ctx(tmp_path, head_is_tip=True, release=True, with_java=True, paths=CODE_PATHS)
    ran: list[str] = []
    leg = dataclasses.replace(_checkout_legs(ctx)[name], needs=(), run=lambda _c: ran.append(name) or s0.LegResult(True))
    assert s0.run_leg(leg, ctx).ok and ran == [name]


def test_every_non_pure_leg_is_one_of_the_guarded_kinds(tmp_path: Path) -> None:
    """A new checkout-reading leg must join CHECKOUT_LEGS (and so get a guard test), not slip in unguarded."""
    assert sorted(_checkout_legs(_ctx(tmp_path, release=True, with_java=True, paths=CODE_PATHS))) == sorted(CHECKOUT_LEGS)


def test_a_pure_leg_does_not_care_where_head_is(tmp_path: Path) -> None:
    log: list[str] = []
    assert s0.run_leg(_fake("pure", s0.CHEAP, True, log), _ctx(tmp_path, head_is_tip=False)).ok and log == ["pure"]


def test_a_green_checkout_leg_is_not_reused_when_the_tip_is_no_longer_head(clone, capsys, tmp_path: Path) -> None:
    work, tip = clone
    path = tmp_path / "handover.json"
    log: list[str] = []

    def legs() -> list[s0.Leg]:
        return [_fake("walks-the-checkout", s0.MEDIUM, True, log, pure=False)]

    _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    log.clear()
    (work / "later.txt").write_text("a later commit moves HEAD past the tip")
    _git("add", "later.txt", cwd=work)
    _git("commit", "-q", "-m", "later", cwd=work)
    _code, out, _err = _main(clone, legs(), "--handover", str(path), "--reuse-green", capsys=capsys)
    assert log == [] and "PUSH_STAGE0_REUSED" not in out, "not reused as green"
    assert "PUSH_STAGE0_RED walks-the-checkout" in out and "UNVERIFIED" in out, "and not run against the wrong tree either"
    assert json.loads(path.read_text())["head_is_tip"] is False, "the file records that HEAD was not the tip"


# ── signals and crashes ──────────────────────────────────────────────────────

@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_while_a_run_is_live_the_signal_handler_is_stage_0s_and_it_kills_the_children_then_exits(clone, capsys, monkeypatch: pytest.MonkeyPatch,
                                                                                               sig: signal.Signals) -> None:
    """Deterministic: no signal is sent. The leg reads the handler installed for *sig* while main waits, and the test calls it from the main
    thread; the handler must kill the children, then exit with stage 0's error code. The old handlers are back once main returns."""
    killed: list[int] = []
    monkeypatch.setattr(gate, "kill_children", lambda: killed.append(1))
    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    seen: list[object] = []

    def look(_ctx: s0.Ctx) -> s0.LegResult:
        seen.append(signal.getsignal(sig))
        return s0.LegResult(True)

    _main(clone, [s0.Leg("look", s0.CHEAP, look)], capsys=capsys)
    (handler,) = seen
    assert callable(handler) and handler not in before, "stage 0's own handler is installed while the legs run"
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before, "and the old ones are back after main returns"
    assert killed == []
    with pytest.raises(SystemExit) as stop:
        handler(sig, None)
    assert stop.value.code == 128 + sig and killed == [1], "128 + the signal, as a shell reports a process it killed, never stage 0's error code 2"


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_a_signal_that_lands_on_a_leg_thread_still_stops_the_run_before_the_leg_ends(clone, capsys, monkeypatch: pytest.MonkeyPatch,
                                                                                    sig: signal.Signals) -> None:
    """A real Ctrl-C can be delivered to any thread, and a main thread blocked in an untimed wait is not woken by a signal another thread
    took: the handler would run only when the leg ended (up to half an hour). The run waits in short slices, so the main thread runs the
    handler within one slice. Not a timing test: the leg waits for the handler's kill_children, which only the handler calls."""
    handler_ran = threading.Event()

    def kill() -> None:
        handler_ran.set()

    monkeypatch.setattr(gate, "kill_children", kill)
    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    left_before_the_handler: list[bool] = []

    def interrupted(_ctx: s0.Ctx) -> s0.LegResult:
        time.sleep(0.3)                        # main is in its wait by now: the signal cannot land before the wait begins
        signal.raise_signal(sig)               # taken by this worker thread, not main
        left_before_the_handler.append(not handler_ran.wait(30))
        return s0.LegResult(True)

    with pytest.raises(SystemExit) as stop:
        _main(clone, [s0.Leg("slow", s0.CHEAP, interrupted)], capsys=capsys)
    assert stop.value.code == 128 + sig
    assert left_before_the_handler == [False], "main ran the handler while the leg was still running"
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


def test_a_signal_that_lands_inside_the_pools_own_code_is_recorded_and_acted_on_at_a_safe_point(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A SystemExit raised from a handler while the main thread is in ThreadPoolExecutor's submit or join can leave a lock half-taken
    ("release unlocked lock", seen at about one run in twenty under load). There the handler kills the children and only records the
    signal; run_legs raises at a point where it holds nothing."""
    killed: list[int] = []
    monkeypatch.setattr(gate, "kill_children", lambda: killed.append(1))
    monkeypatch.setattr(s0, "_DEFER", [True])
    monkeypatch.setattr(s0, "_PENDING", [])
    s0._stop(signal.SIGINT, None)
    assert killed == [1] and s0._PENDING == [signal.SIGINT], "recorded, children killed, nothing raised"
    log: list[str] = []
    with pytest.raises(SystemExit) as stop:
        _run([_fake("a", s0.CHEAP, True, log)], _ctx(tmp_path))
    assert stop.value.code == 128 + signal.SIGINT and log == [], "no leg starts once a signal is recorded"


class _SignalInSubmitPool(concurrent.futures.ThreadPoolExecutor):
    """A pool whose first submit is followed by the signal handler, as when a Ctrl-C lands while the main thread is in the submit loop."""
    raised: list[BaseException] = []
    count = 0

    def submit(self, *args, **kwargs):  # noqa: ANN002, ANN003
        future = super().submit(*args, **kwargs)
        type(self).count += 1
        if type(self).count == 1:
            try:
                s0._stop(signal.SIGINT, None)
            except BaseException as exc:  # noqa: BLE001 -- the point of the test: the handler must not raise here
                type(self).raised.append(exc)
        return future


def _pool_class(base: type, **fresh: object) -> type:
    return type(base.__name__, (base,), {"raised": [], "count": 0, **fresh})


def test_a_signal_during_the_submit_loop_starts_no_more_checks_and_leaves_none_alive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler's kill sees only the children running when it fires. A leg submitted after it must not start one, or the join waits for
    it (a heavy leg: half an hour). Two legs run a real child that sleeps 30 s; the handler fires right after the first submit."""
    marker = f"30.{os.getpid()}"
    pool = _pool_class(_SignalInSubmitPool)
    setattr_in(monkeypatch, s0, "concurrent.futures.ThreadPoolExecutor", pool)

    def sleeper(_ctx: s0.Ctx) -> s0.LegResult:
        gate._run_child(["sleep", marker], tmp_path, os.environ.copy(), 60)
        return s0.LegResult(True)

    started = time.monotonic()
    with pytest.raises(SystemExit) as stop:
        _run([s0.Leg("a", s0.CHEAP, sleeper), s0.Leg("b", s0.CHEAP, sleeper)], _ctx(tmp_path))
    assert stop.value.code == 128 + signal.SIGINT and pool.raised == [], "the handler recorded the signal and raised nothing inside submit"
    assert time.monotonic() - started < 5, "the run did not wait for a 30 s child"
    alive = subprocess.run(["pgrep", "-f", f"sleep {marker}"], capture_output=True, text=True).stdout.split()
    assert alive == [] and not gate._CHILDREN, "no child is left running"


def test_a_check_is_refused_once_the_children_are_stopped_and_one_registered_late_is_killed(tmp_path: Path) -> None:
    gate.stop_children()
    with pytest.raises(RuntimeError, match="stopping"):
        gate._run_child(["true"], tmp_path, os.environ.copy(), 10)
    # a stop that lands between Popen and the registration: the child is killed as soon as it is registered
    gate._STOPPING[0] = False
    flag_at_add = []

    class StopOnAdd(set):
        def add(self, child):  # noqa: ANN001
            super().add(child)
            gate._STOPPING[0] = True
            flag_at_add.append(child)

    real = gate._CHILDREN
    gate._CHILDREN = StopOnAdd()
    try:
        started = time.monotonic()
        code, _out = gate._run_child(["sleep", "30"], tmp_path, os.environ.copy(), 60)
    finally:
        gate._CHILDREN = real
    assert flag_at_add and code != 0 and time.monotonic() - started < 5, "killed on registration, not left to run 30 s"


def test_the_handler_only_records_while_the_pool_is_submitting_and_while_it_is_joined(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both are deferral windows (_DEFER): a SystemExit raised from the handler inside submit or shutdown can leave a pool lock half-taken."""
    submit_pool = _pool_class(_SignalInSubmitPool)
    setattr_in(monkeypatch, s0, "concurrent.futures.ThreadPoolExecutor", submit_pool)
    log: list[str] = []
    with pytest.raises(SystemExit) as stop:
        _run([_fake("a", s0.CHEAP, True, log)], _ctx(tmp_path))
    assert stop.value.code == 128 + signal.SIGINT and submit_pool.raised == [], "nothing raised inside submit"


def test_a_second_signal_during_the_join_raises_nothing_inside_shutdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class SignalInShutdownPool(concurrent.futures.ThreadPoolExecutor):
        raised: list[BaseException] = []

        def shutdown(self, *args, **kwargs):  # noqa: ANN002, ANN003
            release.set()
            try:
                s0._stop(signal.SIGINT, None)  # the second Ctrl-C, while the first one's exit joins the legs
            except BaseException as exc:  # noqa: BLE001
                type(self).raised.append(exc)
            return super().shutdown(*args, **kwargs)

    release = threading.Event()
    pool = _pool_class(SignalInShutdownPool)
    setattr_in(monkeypatch, s0, "concurrent.futures.ThreadPoolExecutor", pool)

    def first_signal_in_the_wait(_seconds: float) -> None:
        s0._stop(signal.SIGINT, None)          # the wait is where the handler may raise: nothing is held there

    setattr_in(monkeypatch, s0, "time.sleep", first_signal_in_the_wait)
    legs = [s0.Leg("a", s0.CHEAP, lambda _c: (release.wait(30), s0.LegResult(True))[1])]
    with pytest.raises(SystemExit) as stop:
        _run(legs, _ctx(tmp_path))
    assert stop.value.code == 128 + signal.SIGINT and pool.raised == [], "nothing raised inside shutdown"


def test_a_signal_recorded_while_the_last_leg_ends_still_ends_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s0, "_PENDING", [])

    def last(_ctx: s0.Ctx) -> s0.LegResult:
        s0._PENDING.append(signal.SIGINT)      # what the handler leaves when it fires inside the pool's code
        return s0.LegResult(True)

    with pytest.raises(SystemExit) as stop:
        _run([s0.Leg("last", s0.CHEAP, last)], _ctx(tmp_path))
    assert stop.value.code == 128 + signal.SIGINT


def test_the_handlers_come_back_after_a_normal_run_too(clone, capsys) -> None:
    before = (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM))
    _main(clone, [_fake("a", s0.CHEAP, True, [])], capsys=capsys)
    assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before


def test_an_unexpected_exception_is_stage_0s_own_error_not_a_traceback_exit(clone, capsys) -> None:
    work, tip = clone

    def boom(_ctx: s0.Ctx) -> tuple[list[s0.Leg], dict[str, str]]:
        raise ValueError("the leg table broke")

    code = s0.main(["--repo", str(work), "--tip", tip, "--base", "refs/remotes/origin/develop", "--enforce"], legs_factory=boom)
    out = capsys.readouterr().out
    assert code == s0.EXIT_ERROR and "PUSH_STAGE0_ERROR" in out and "ValueError" in out and "the leg table broke" in out
