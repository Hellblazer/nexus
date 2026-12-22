#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.1; scripts/git-push-develop.sh,scripts/push_check_gate.py
# class: A
# REPORT MODE (AGENTS.md hot rule, RDR-258 rule (h)): owner release. The incident it answers: the seconds-scale checks (the census
# --check scripts, the push gate's light legs, the meta-tests, the Java source walkers) were run one at a time, late, after a long
# run had started, so one develop push surfaced one red per 20 to 86 minute CI run (four on 2026-12-15) and Sam asked many times for
# them to run first and together. Promotion to --enforce in the push script is the owner's decision, made after the first live runs.
# It has no count or ratchet value to alarm on. Its only numbers are the per-leg time bounds in TIMEOUT_S, which stop a wedged leg from
# holding a push; they are bounds, not alarm lines.
"""Stage 0: the fast pre-push checks, run first and together (nexus-zzbtl.1).

One runner, usable by hand and as the first step of ``scripts/git-push-develop.sh``. It runs every leg whatever an earlier one
found and lists every red in one ``PUSH_STAGE0_REPORT`` block. A leg whose script is missing is a red, never a skip.

The legs, cheap first (the seconds-scale ones run together; the medium ones start when those are done; the heavy one last):

* the five RDR-229 censuses in drift-check mode (``--check``): p31 writer, p31 move-template, p35b reader, p35c Java reader, p35c i8;
* the light legs of ``scripts/push_check_gate.py`` the outbound range selects (file-size, changelog, context-budget, ruff,
  wire-ledger), built from its ``select`` and ``SPECS`` and run by its ``run_check``, so the two cannot disagree;
* ``scripts/meta_tests.py run --base <base> -- -n 4`` (the lint and census meta-tests the diff reaches; with no ``lab-run`` on PATH and no
  ``NX_LOCAL_HEAVY`` it goes through ``lab-remote -c lab-m ... -- -n auto``, see below). While the meta-surface manifest is
  stale (every meta-test is listed as "run whatever the diff") a hand run's inline leg reports UNVERIFIED and runs nothing, naming the
  cause, and the push's detached job runs every meta-test instead; a rebuild
  (``scripts/meta_tests.py build``, a lab run) clears it. An empty outbound range skips it (``PUSH_STAGE0_SKIPPED``); a docs-only one does not
  (lint and census meta-tests read docs/ and CI's docs-only lane runs neither). A hand run runs it inline on this checkout (on a laptop through lab-remote, as the detached job does: from this checkout when it is clean
  and at the tip, else from the job's worktree of the tip; a lab-remote that did not run it is UNVERIFIED, never red). With
  ``--meta-background --launch-note FILE`` (the push passes both) it is not run here: the leg runs ``meta_tests.py select`` on the TIP's tree
  (a pure leg, so a tip that is not HEAD is judged too), reports the leg as ``deferred`` (neither green nor red; ``--enforce`` does not refuse
  on it) and writes ``tip=``, ``tree=`` and ``base=`` lines to the note. ``git-push-develop.sh`` starts the detached job
  (``stage0_meta_bg.py launch``) only after PUSH_OK; there the job runs ``-n 4`` on a lab host or with ``NX_LOCAL_HEAVY=1``, and through
  ``lab-remote -c lab-m ... -- -n auto`` on a laptop (a lab-remote that did not run it is an ``unverified`` verdict). Every stage 0 prints a ``PUSH_STAGE0_LAST_BACKGROUND`` advisory for the newest job in the
  private directory, which is the only place a red verdict is announced besides CI;
* when ``service/`` is in the range, the seven Java source-walker classes in one ``scripts/mvnw-leased.sh`` run. Green needs a surefire
  ``Tests run`` line for each of the seven, none with zero tests or a skip. The run waits for the build lease for a sixth of the leg's bound
  (``NX_BUILD_LEASE_WAIT`` if smaller); a lease still held then is ``UNVERIFIED`` (neither green nor red, not refused by ``--enforce``: a busy box
  says nothing about the code). Where ``lab-run`` is not on PATH (a laptop) the run goes through ``lab-remote -c <class> -- env
  NX_BUILD_LEASE_WAIT=<n> scripts/mvnw-leased.sh ...`` from the checkout, never as local Maven; a lab-remote exit of 75, 97, 98 or 255 or no lab-remote on
  PATH is UNVERIFIED, and ``NX_LOCAL_HEAVY=1`` runs Maven here as before. A walker whose every test is tagged ``@Tag("class_a")`` (report
  mode, RDR-258) still runs, but when only such classes fail and surefire's ``There are test failures`` is the only error Maven printed (no crashed or timed-out fork, no other goal failure) the leg is reported (``PUSH_STAGE0_REPORTED``), never red;
* with ``--release``: the release Step 0 floor check, Step 8's greps and pytest lines, the first-run triage gate,
  ``plugin-out-of-repo-gate.sh --static-only`` (``.claude/skills/release/SKILL.md``) and the go-freeze report
  (``scripts/check_release_go.py`` on ``--go-tag-sha`` and ``--go-client-sha``, release rule 1). The go-freeze leg is report mode
  (owner release, nexus-zzbtl.17): its finding is reported and never red, so ``--enforce`` does not refuse on it.

Report mode (the default) exits 0 whatever the legs found; ``--enforce`` exits 1 on any red. Exit 2 is stage 0's own failure to run. A SIGINT
or SIGTERM stops the legs' children and exits 128 + the signal (130, 143): a caller reads that as "the user stopped it", never as a failure to
run (``git-push-develop.sh`` aborts the push on it).

The pure legs judge the TIP's tree, materialised as a detached worktree as the push gate does. The others (the meta-tests run inline on a lab host or with ``NX_LOCAL_HEAVY=1``, the
Java run, the release legs) read this checkout, so they say the same thing as the tip only when the tip is HEAD: when it is not, each is red
(UNVERIFIED) and does not run.

HAND-OVER (``--handover FILE``): stage 0 writes what each leg did, keyed by the tip commit, its tree and the base commit
(``scripts/stage0_handover.py``: the file is trusted only from a private directory this user owns).
``scripts/push_check_gate.py --stage0-results FILE`` then skips a light leg green there, so one push does not run it twice.
``--reuse-green`` makes stage 0 itself skip a leg green in the same file (the two-step ``--allowed-paths-from-range`` push runs it
twice); a leg that reads the checkout is reused only while the checkout was clean and the tip was HEAD both times.

Early abort, hand runs only: the Maven line carries ``-Dsurefire.skipAfterFailureCount=5`` unless ``GITHUB_ACTIONS`` is set.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import push_check_gate as gate
import stage0_handover as handover
import stage0_meta_bg as meta_bg
from _check_review_java import java_class_a_tests

EXIT_OK = 0
EXIT_RED = 1
EXIT_ERROR = 2
EXIT_SIGNAL_BASE = 128

CHEAP, MEDIUM, HEAVY = 0, 1, 2
#: How long one leg may run, by cost; ``NX_STAGE0_TIMEOUT_S`` (a positive whole number) replaces all three. These are bounds, not alarm lines:
#: a seconds-scale leg that has run five minutes is wedged (the push gate's own bound is the same 300 s), the medium legs (the meta-tests,
#: the release pytest lines) take minutes, and the one Maven run may need a cold build. A leg past its bound is stopped alone and is a red.
TIMEOUT_S = {CHEAP: 300, MEDIUM: 900, HEAVY: 1800}
MAX_DETAIL_LINES = meta_bg.MAX_DETAIL_LINES
#: How long the main thread waits for the legs before it looks at pending signals again (see run_legs).
SIGNAL_SLICE_S = 0.05
#: A leg that reports (green, with a finding the push gate lists) is shown in full by that leg's own command; the block keeps its first lines.
MAX_REPORTED_LINES = 6
MAX_DETAIL_CHARS = meta_bg.MAX_DETAIL_CHARS
#: How much of a reported finding the hand-over file keeps for a reused leg (the report shows MAX_REPORTED_LINES lines of it).
MAX_HANDOVER_DETAIL_CHARS = 4000

#: The RDR-229 censuses, each with a ``<tree-root> --check`` command. The move-template census's violations are also the writer census's
#: ``template_violations`` red (the writer census imports it); both legs run, so a violation shows under each name.
CENSUSES = (
    ("rdr229-p31-writer-census", "scripts/rdr229_p31_writer_census.py"),
    ("rdr229-p31-move-template-census", "scripts/rdr229_p31_move_template_census.py"),
    ("rdr229-p35b-reader-census", "scripts/rdr229_p35b_reader_census.py"),
    ("rdr229-p35c-java-reader-census", "scripts/rdr229_p35c_java_reader_census.py"),
    ("rdr229-p35c-i8-census", "scripts/rdr229_p35c_i8_census.py"),
)

#: The Java classes that walk source trees and run in seconds (nexus-zzbtl.1), run as one Maven invocation.
JAVA_WALKERS = ("TenantKeyedStateGateTest", "CollectionRouteCensusTest", "EgressGuardCensusTest", "RawSqlGateTest",
                "SqlStringLiteralGateTest", "KeyedRoutesCensusTest", "ChildRowLockerCensusTest")
JAVA_TEST_ROOT = "service/src/test/java"
#: The pom's default excluded groups without ``class_a``: a walker demoted by ``@Tag("class_a")`` (RDR-258) is named by -Dtest here and must still run.
JAVA_EXCLUDED_GROUPS = "-Dtest.excluded.groups=integration,measurement"
#: Hand Maven lines stop scheduling after about this many failures (surefire's count is not exact across forks); never CI (no pom change).
SUREFIRE_SKIP_AFTER = 5
#: One surefire per-class line: ``Tests run: 12, Failures: 0, Errors: 0, Skipped: 0, Time elapsed: 1.2 s -- in dev.nexus.service.db.RawSqlGateTest``
#: (after a failure ``<<< FAILURE!`` stands before ``-- in``). The class is the last dotted name.
_SUREFIRE_CLASS = re.compile(r"Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)(?:, Time elapsed: [\d.,]+ s)?(?: <<< [A-Z!]+)? -- in ([\w.$]+)")
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
#: Any surefire/Maven line that carries a counted result: ``[ERROR] Tests run: 76, Failures: 1, ...`` (a module total has nothing after Skipped).
_TESTS_RUN_LINE = re.compile(r"Tests run: \d+, Failures: (\d+), Errors: (\d+), Skipped: \d+(.*)$")
#: Surefire's own words for a run that did not finish: a fork that died, a hang, a timeout. A failure count beside them is not the whole story.
_SUREFIRE_BROKEN_RUN = ("Crashed tests", "terminated without properly saying goodbye", "There was a timeout")
#: The one goal failure a plain test failure prints; any other ``Failed to execute goal`` line is a different build error.
_TEST_FAILURES_GOAL = re.compile(r"Failed to execute goal org\.apache\.maven\.plugins:maven-surefire-plugin:\S+ \(\S+\) on project \S+: There are test failures\.")
#: ``scripts/mvnw-leased.sh`` exits 75 after it gave up waiting for the build lease another build holds (it ran no Maven at all).
LEASE_HELD_EXIT = 75
#: The Maven run gives up waiting for the build lease after this share of the leg's time bound, so a lease wait can never use the whole bound
#: (the lease's own default is an hour, twice the leg's 1800 s). ``NX_BUILD_LEASE_WAIT``, when the caller set a smaller one, wins.
LEASE_WAIT_SHARE = 6

FIRST_RUN_TRIAGE_TITLE = "first-run-ux-triage"
_TRIAGE_LINE = re.compile(r"^F\d+ \| ", re.M)
_TRIAGE_CLOSED = re.compile(r"^F\d+ \| (fixed [0-9a-f]{7,}|accepted \(Sam \d{4}-\d{2}-\d{2}(, [^)]*)?\)) \|")

STEP8_PLUGIN_JSONS = ("conexus/.claude-plugin/plugin.json", "sn/.claude-plugin/plugin.json", "tool-spill/.claude-plugin/plugin.json",
                      "prose-edit/.claude-plugin/plugin.json")
STEP8_PYTEST_LINES = (
    ("tests/test_install_constraints_pin.py", "tests/test_engine_version.py", "-q"),
    ("tests/test_plugin_structure.py", "-q", "-m", "", "-k", "TestMarketplaceVersion"),
)


@dataclass
class LegResult:
    ok: bool
    detail: str = ""             # why it is red, or (reported) what it reported
    seconds: float = 0.0
    reported: bool = False       # green, and the leg reported a finding that does not block (the push gate's PUSH_CHECK_REPORT)
    deferred: bool = False       # the leg's work starts after the push lands (the detached meta-tests job): not green, not red, nothing judged yet
    unverified: bool = False     # the leg could not run for a reason that is not about the code (the build lease was held): not green, not red; --enforce does not refuse on it
    note: str = ""
    reproduce: str = ""


@dataclass(frozen=True)
class Leg:
    name: str
    cost: int
    run: Callable[["Ctx"], LegResult]
    needs: tuple[str, ...] = ()  # files that must exist (in the tip's tree for a pure leg, else in this checkout), or the leg is red
    pure: bool = True            # judges the tip's tree only; False reads this checkout
    reproduce: str = ""


@dataclass
class Ctx:
    repo: Path                   # the checkout
    tree: Path                   # the tip's tree, a detached worktree
    base: str                    # the ref the push replaces
    tip: str
    base_sha: str
    tree_sha: str
    paths: set[str]              # every path the outbound range touches
    python: str
    release: bool = False
    enforce: bool = False
    clean: bool = True           # the checkout holds nothing but the tip
    head_is_tip: bool = True
    hand: bool = True            # a hand run (not CI): Maven stops early
    with_java: bool = False
    paired_deploy: str = ""
    paired_tag_max_age_hours: str = ""     # hours, forwarded to the --paired-deploy floor leg only when given (the floor check's own default is 72)
    require_windows: str = ""
    go_tag_sha: str = ""                   # --release: the engine TAG_SHA the go froze (the go-freeze report leg)
    go_client_sha: str = ""                # --release: the develop sha the release branch is cut from (the go-freeze report leg)
    java_lab_class: str = ""
    meta_background: bool = False          # the meta-tests leg is deferred to a detached job the push script launches after PUSH_OK (a hand run: inline)
    artifact_dir: Path | None = None       # the hand-over file's private directory, where the detached job's files are (the last-job advisory reads it)
    selection_staleness: dict | None = None  # the "staleness" object of the meta-tests leg's ``select --json`` on the tip's tree (alarm, line); the advisory reuses it


# ── running a command ───────────────────────────────────────────────────────

def timeout_s(cost: int) -> int:
    text = os.environ.get("NX_STAGE0_TIMEOUT_S", "")
    return int(text) if text.isdigit() and int(text) > 0 else TIMEOUT_S[cost]


def _exec(command: list[str], cwd: Path, cost: int, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
    """Run *command* in its own session (the gate's runner: a TERM to stage 0 stops it); (exit code, stdout + stderr).
    ``subprocess.TimeoutExpired`` past the leg's time, after killing it and what it started."""
    env = gate._env()
    env.update(extra_env or {})
    return gate._run_child(command, cwd, env, timeout_s(cost))


_clip = meta_bg.clip


def _red(detail: str, reproduce: str = "") -> LegResult:
    return LegResult(False, detail, reproduce=reproduce)


# ── the legs ────────────────────────────────────────────────────────────────

def _gate_leg(name: str, ruff_files: tuple[str, ...]) -> Leg:
    spec = gate.SPECS[name]

    def run(ctx: Ctx) -> LegResult:
        out = gate.run_check(spec, ctx.tree, [ctx.python], [ctx.python], "", ctx.base, ctx.tip, ruff_files)
        return LegResult(out.ok, out.detail, reported=out.reported, note=out.note, reproduce=spec.reproduce)

    return Leg(name, CHEAP, run, reproduce=spec.reproduce)


_CENSUS_STALE = re.compile(r"CENSUS_(?:LINES_STALE|SIDECAR_STALE) \d+$|CENSUS_LINES_STALE_ALARM \d+ ")


def _census_leg(name: str, script: str) -> Leg:
    reproduce = f"python3 {script} <tree-root> --check"

    def run(ctx: Ctx) -> LegResult:
        code, out = _exec([ctx.python, script, str(ctx.tree), "--check"], ctx.tree, CHEAP)
        if code == 0:
            # Green, but the census may have said that rows only MOVED (CENSUS_LINES_STALE n, CENSUS_SIDECAR_STALE m: scripts/_census_rows.py,
            # report mode, nexus-zzbtl.2). This report is the only place those lines reach a person, so they are the leg's reported finding.
            stale = [ln.strip() for ln in out.splitlines() if _CENSUS_STALE.match(ln.strip())]
            return LegResult(True, "\n".join(stale), reported=bool(stale), reproduce=reproduce)
        return _red(f"{script} --check exited {code}: the committed census differs from a fresh run (regenerate it with --write).\n{_clip(out)}", reproduce)

    return Leg(name, CHEAP, run, needs=(script,), reproduce=reproduce)


DEFERRED_DETAIL = "the detached job starts after the push lands"


def _unusable_selection_detail(picked: dict) -> str | None:
    """Why ``meta_tests.py select`` offers nothing to select by (every known meta-test is listed as "run whatever the diff"), else None.
    meta_tests gives the same reason text for a stale build and for a changed shared helper or conftest, so the cause is named by what it
    counted: tests absent from the manifest, and tests whose recorded surface no longer matches."""
    known, always = picked.get("known"), picked.get("always")
    if not isinstance(known, int) or not isinstance(always, dict) or known == 0 or len(always) < known:
        return None
    absent = sum(1 for why in always.values() if "not in the manifest" in str(why))
    moved = sum(1 for why in always.values() if "surface may have moved" in str(why))
    other = len(always) - absent - moved
    return (f"UNVERIFIED: {len(always)} of {known} meta-tests would run whatever the diff, so nothing is selectable by it: "
            f"{absent} absent from the manifest (new since it was built), {moved} whose recorded surface no longer matches "
            f"(a stale build, or a changed shared helper or conftest), {other} for other reasons. Rebuild the manifest with "
            f"scripts/meta_tests.py build (a lab run) and commit it. Nothing was run.")


def _meta_leg(ctx: Ctx) -> Leg:
    """The meta-tests leg. Deferred (the push): ``select`` on the tip's tree, so a tip that is not HEAD is judged too (the leg is pure), and the
    run itself left to the detached job. Inline (a hand run): select and run on this checkout, locally at ``-n 4`` on a lab host or with
    ``NX_LOCAL_HEAVY=1``; anywhere else (a laptop) through ``lab-remote`` by the job's rules (``stage0_meta_bg.meta_route``): from this checkout
    when it is clean and at the tip, else from a worktree of the tip, and then the leg reads only the tip's tree like the deferred one."""
    reproduce = "uv run python scripts/meta_tests.py run --base <base>"
    deferred = ctx.meta_background
    route, lab_remote = meta_bg.meta_route()
    remote = not deferred and route != "local"
    reads_tip = deferred or remote

    def run(ctx: Ctx) -> LegResult:
        root = ctx.tree if reads_tip else ctx.repo
        code, out = _exec([ctx.python, "scripts/meta_tests.py", "select", "--base", ctx.base, "--repo", str(root), "--json"], root, CHEAP)
        try:
            picked = json.loads(out) if code == 0 else None
        except ValueError:
            picked = None
        if not isinstance(picked, dict):
            return _red(f"UNVERIFIED: scripts/meta_tests.py select gave no readable selection (exit {code}).\n{_clip(out)}", reproduce)
        if reads_tip or (ctx.clean and ctx.head_is_tip):      # the selection read the tip's tree: the staleness advisory need not select again
            reading = picked.get("staleness")
            ctx.selection_staleness = reading if isinstance(reading, dict) else None
        unusable = _unusable_selection_detail(picked)
        if unusable and not deferred:
            return _red(unusable, reproduce)
        if deferred:
            # A manifest that selects nothing by the diff (every test is listed as run-all) is not a reason to run nothing: the detached job runs
            # all of them, as ``meta_tests.py run`` does for tests whose surface it cannot trace. The staleness advisory carries the alarm.
            detail = DEFERRED_DETAIL if not unusable else (f"the manifest selects nothing by the diff: all {picked.get('known')} meta-tests are run-all, "
                                                            "so the detached job runs all of them (rebuild with scripts/meta_tests.py build)")
            return LegResult(False, detail, deferred=True, reproduce=reproduce)
        if remote:
            return _meta_remote(ctx, route, lab_remote, reproduce)
        code, out = _exec([ctx.python, "scripts/meta_tests.py", "run", "--base", ctx.base, "--repo", str(ctx.repo), *meta_bg.META_ARGS], ctx.repo, MEDIUM)
        problem = meta_bg.run_problem(code, out)
        return _red(problem, reproduce) if problem else LegResult(True, reproduce=reproduce)

    return Leg("meta-tests", MEDIUM, run, needs=("scripts/meta_tests.py",), pure=reads_tip, reproduce=reproduce)


def _meta_remote(ctx: Ctx, route: str, lab_remote: str, reproduce: str) -> LegResult:
    """The inline meta-tests run through lab-remote, mapped as the detached job maps it (``stage0_meta_bg.run_remote_inline``): UNVERIFIED, neither
    green nor red, when lab-remote is missing or did not run it, within the leg's own bound."""
    if route == "missing":
        return LegResult(False, "UNVERIFIED: this machine has no lab-run and lab-remote is not on PATH, so the meta-tests were not run (an -n run is not run on a "
                                "laptop). Run the line below from a lab-remote machine, or set NX_LOCAL_HEAVY=1 to run them here: "
                                f"{meta_bg.remote_reproduce(ctx.base_sha)}", unverified=True, reproduce=reproduce)
    result, detail = meta_bg.run_remote_inline(lambda argv, cwd: _exec(argv, cwd, MEDIUM), ctx.repo, ctx.tip, ctx.base_sha, lab_remote, timeout_s(MEDIUM),
                                               in_place=ctx.clean and ctx.head_is_tip, directory=ctx.artifact_dir or meta_bg.default_dir())
    if result == "green":
        return LegResult(True, reproduce=reproduce)
    return LegResult(False, f"UNVERIFIED: {detail}" if result == "unverified" else detail, unverified=result == "unverified", reproduce=reproduce)


def java_walker_classes(root: Path) -> tuple[list[str], list[str]]:
    """(missing, present): which of the seven walker classes the tree under *root* has a test source for."""
    base = root / JAVA_TEST_ROOT
    present = [c for c in JAVA_WALKERS if base.is_dir() and next(base.rglob(f"{c}.java"), None) is not None]
    return [c for c in JAVA_WALKERS if c not in present], present


def java_command(classes: list[str], *, hand: bool, lab_class: str) -> list[str]:
    """The one Maven run: leased (one builder per box), the surefire selection of *classes*, and on a hand run an early stop."""
    argv = ["scripts/mvnw-leased.sh"]
    if lab_class:
        argv += ["--lab-run", lab_class]
    argv += ["test", "-Dnexus.ddl.suite=main", "-Dsurefire.failIfNoSpecifiedTests=false", JAVA_EXCLUDED_GROUPS, f"-Dtest={','.join(classes)}"]
    if hand:
        argv.append(f"-Dsurefire.skipAfterFailureCount={SUREFIRE_SKIP_AFTER}")
    return argv


def demoted_walkers(root: Path, classes: list[str]) -> set[str]:
    """The walker *classes* whose every test is tagged ``@Tag("class_a")`` (a class in report mode, RDR-258 Phase 1). A class tagged on only some of
    its methods is not here: its untagged tests still block, and surefire's per-class line cannot say which test failed."""
    base = root / JAVA_TEST_ROOT
    out: set[str] = set()
    for name in classes:
        path = next(base.rglob(f"{name}.java"), None) if base.is_dir() else None
        try:
            tagged, untagged = java_class_a_tests(path.read_text(encoding="utf-8", errors="replace")) if path else ([], [])
        except (OSError, ValueError):
            continue
        if tagged and not untagged:
            out.add(name)
    return out


def failing_walkers(out: str) -> set[str]:
    """The simple class names surefire's per-class lines show with a failure or an error."""
    return {fqcn.rsplit(".", 1)[-1] for _run, failures, errors, _skipped, fqcn in _SUREFIRE_CLASS.findall(out) if int(failures) or int(errors)}


def only_test_failures(out: str) -> bool:
    """True when the one thing Maven reports as wrong is a plain surefire test failure: exactly one ``Failed to execute goal`` line and it is
    surefire's ``There are test failures.``, no crashed or timed-out fork, and every ``Tests run`` line that counts a failure is one the per-class
    reader reads (or a module total). A crashed fork, a timeout, another plugin's failure or a failure in a line format the reader does not know
    leaves the leg red: the walkers named in the classes' lines are then not the whole reason Maven exited 1."""
    text = _ANSI.sub("", out)
    if any(word in text for word in _SUREFIRE_BROKEN_RUN):
        return False
    goals = [ln for ln in text.splitlines() if "Failed to execute goal" in ln]
    if len(goals) != 1 or not _TEST_FAILURES_GOAL.search(goals[0]):
        return False
    for ln in text.splitlines():
        found = _TESTS_RUN_LINE.search(ln)
        if found and (int(found.group(1)) or int(found.group(2))) and found.group(3).strip() and not _SUREFIRE_CLASS.search(ln):
            return False
    return True


def demoted_failure_detail(out: str, failing: set[str]) -> str:
    """What the reported leg shows for demoted walkers that failed: the classes, then Maven's own failure lines that name one of them."""
    mine = [ln.strip() for ln in out.splitlines() if ln.lstrip().startswith("[ERROR]") and any(name in ln for name in failing)]
    head = (f"report mode (class_a): {', '.join(sorted(failing))} failed; a walker whose every test is tagged class_a does not refuse the push "
            "(Service CI's 'Report the class-A Java gates' step lists it too)")
    return "\n".join([head, *mine[:MAX_REPORTED_LINES]])


def lease_wait_s() -> int:
    """How long the Maven run may wait for the build lease: a share of the leg's bound, or the caller's own ``NX_BUILD_LEASE_WAIT`` when smaller."""
    ours = timeout_s(HEAVY) // LEASE_WAIT_SHARE
    mine = os.environ.get("NX_BUILD_LEASE_WAIT", "")
    return min(ours, int(mine)) if mine.isdigit() else ours


def walker_problems(out: str, classes: list[str]) -> list[str]:
    """Why a Maven run that exited 0 did not walk every class in *classes*, from surefire's per-class ``Tests run`` lines: a class with no line, a
    class that ran no test, and any class that skipped one are problems (a walker that did not walk is vacuous, not green). ``[]`` when all ran."""
    seen: dict[str, tuple[int, int, int, int]] = {}
    for run, failures, errors, skipped, fqcn in _SUREFIRE_CLASS.findall(out):
        seen[fqcn.rsplit(".", 1)[-1]] = (int(run), int(failures), int(errors), int(skipped))
    problems = []
    for name in classes:
        counts = seen.get(name)
        if counts is None:
            problems.append(f"surefire printed no 'Tests run' line for {name}: it did not run (a walker that did not walk is vacuous, not green)")
        elif counts[0] == 0:
            problems.append(f"{name} ran no test (a walker that did not walk is vacuous, not green)")
        elif counts[3] > 0:
            problems.append(f"{name} skipped {counts[3]} of {counts[0]} test(s) (a skipped walker did not walk)")
    if problems:
        problems.append(_clip(out))
    return problems


#: ``lab-remote`` exits that mean the run never reached Maven: 75 its preflight refused, 97 the host's copy is missing, 98 another run holds the
#: copy, 255 ssh or the sync failed. The leg is UNVERIFIED on them, never red.
LAB_REMOTE_NOT_RUN = (75, 97, 98, 255)
DEFAULT_LAB_CLASS = "lab-m"


def _java_reproduce(lab_class: str = DEFAULT_LAB_CLASS) -> str:
    tail = f"test -Dnexus.ddl.suite=main {JAVA_EXCLUDED_GROUPS} -Dtest=<the seven walker classes>"
    return (f"on a lab host: scripts/mvnw-leased.sh --lab-run {lab_class} {tail}; from the laptop: lab-remote -c {lab_class} -- scripts/mvnw-leased.sh {tail} "
            "(NX_LOCAL_HEAVY=1 runs it here)")


def java_route(ctx: Ctx) -> str:
    """Where the Maven run happens: ``local`` (lab-run is on PATH, so a lab host, or ``NX_LOCAL_HEAVY=1`` says this machine may), else ``lab-remote``
    (a laptop has no lab-run, and AGENTS.md sends its Maven through lab-remote)."""
    return "local" if shutil.which("lab-run") or meta_bg.local_heavy() else "lab-remote"


def _java_leg() -> Leg:
    reproduce = _java_reproduce()

    def run(ctx: Ctx) -> LegResult:
        missing, present = java_walker_classes(ctx.repo)
        problems = [f"walker class {c} has no source under {JAVA_TEST_ROOT} (a leg whose class is missing is a red, never a skip)" for c in missing]
        if not present:
            return _red("\n".join(problems), reproduce)
        wait = str(lease_wait_s())
        remote = java_route(ctx) == "lab-remote"
        cls = ctx.java_lab_class or DEFAULT_LAB_CLASS
        reproduce_here = _java_reproduce(cls)
        if remote:
            lab_remote = shutil.which("lab-remote")
            if lab_remote is None:
                return LegResult(False, "UNVERIFIED: this machine has no lab-run and lab-remote is not on PATH, so the Java walkers were not run (Maven is "
                                        "not run on a laptop). Run the line below from a lab-remote machine, or set NX_LOCAL_HEAVY=1 to run it here.",
                                 unverified=True, reproduce=reproduce_here)
            # lab-remote copies the directory it is run from and does not forward the environment: the lease wait is on the remote command line.
            argv = [lab_remote, "-c", cls, "--", "env", f"NX_BUILD_LEASE_WAIT={wait}", *java_command(present, hand=ctx.hand, lab_class="")]
            code, out = _exec(argv, ctx.repo, HEAVY)
            if code in LAB_REMOTE_NOT_RUN and not (code == LEASE_HELD_EXIT and "build lease" in out) and not problems:
                return LegResult(False, f"UNVERIFIED: lab-remote exited {code} before any Maven result (75 preflight refused, 97 the host's copy is missing, "
                                        f"98 another run holds the copy, 255 ssh or the sync failed), so no walker was walked.\n{_clip(out)}",
                                 unverified=True, reproduce=reproduce_here)
        else:
            code, out = _exec(java_command(present, hand=ctx.hand, lab_class=ctx.java_lab_class), ctx.repo, HEAVY, {"NX_BUILD_LEASE_WAIT": wait})
        if code == LEASE_HELD_EXIT and "build lease" in out and not problems:
            return LegResult(False, f"UNVERIFIED: another build holds the build lease on this box and the wait ended; no Maven ran, so no walker was walked. "
                                    f"Rerun when it is free, or on a lab host (--java-lab-class).\n{_clip(out)}", unverified=True, reproduce=reproduce_here)
        out = _ANSI.sub("", out)
        failing = failing_walkers(out) if code == 1 else set()
        if (code == 1 and failing and not problems and failing <= demoted_walkers(ctx.repo, present) and not walker_problems(out, present)
                and only_test_failures(out)):
            return LegResult(True, demoted_failure_detail(out, failing), reported=True, reproduce=reproduce_here)   # report mode: only demoted walkers failed
        if code != 0:
            problems.append(f"the Maven run exited {code}.\n{_clip(out)}")
        else:
            problems += walker_problems(out, present)
        return LegResult(not problems, "\n".join(problems), reproduce=reproduce_here)

    return Leg("java-walkers", HEAVY, run, pure=False, reproduce=reproduce)


def step8_version_problems(root: Path) -> list[str]:
    """Release Step 8's greps: every version string the release carries equals pyproject's, every marketplace ref is ``v<version>``."""
    try:
        version = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, KeyError, ValueError) as exc:
        return [f"pyproject.toml has no readable [project].version: {exc}"]
    problems: list[str] = []

    def read_json(rel: str) -> dict | None:
        try:
            return json.loads((root / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            problems.append(f"{rel} is missing or not JSON")
            return None

    market = read_json(".claude-plugin/marketplace.json")
    for plugin in (market or {}).get("plugins", []):
        entry = plugin.get("name", "?")
        if plugin.get("version") != version:
            problems.append(f".claude-plugin/marketplace.json plugin {entry}: version {plugin.get('version')!r}, pyproject says {version}")
        if (plugin.get("source") or {}).get("ref") != f"v{version}":
            problems.append(f".claude-plugin/marketplace.json plugin {entry}: ref {(plugin.get('source') or {}).get('ref')!r}, expected v{version}")
    for rel in (*STEP8_PLUGIN_JSONS, "mcpb/manifest.json"):
        data = read_json(rel)
        if data is not None and data.get("version") != version:
            problems.append(f"{rel}: version {data.get('version')!r}, pyproject says {version}")
    try:
        mcpb = tomllib.loads((root / "mcpb/pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        if mcpb != version:
            problems.append(f"mcpb/pyproject.toml: version {mcpb!r}, pyproject says {version}")
    except (OSError, KeyError, ValueError) as exc:
        problems.append(f"mcpb/pyproject.toml has no readable [project].version: {exc}")
    return problems


def first_run_triage_problem(text: str) -> str | None:
    """Release Step 8's first-run gate over the triage record's text: None when every finding line is closed (``fixed <sha>`` or
    ``accepted (Sam <date>...)``), else why the cut is blocked. A record with no finding line is UNVERIFIED, which is red."""
    lines = [ln for ln in text.splitlines() if _TRIAGE_LINE.match(ln)]
    if not lines:
        return "UNVERIFIED: no finding lines in the triage record"
    open_ = [ln for ln in lines if not _TRIAGE_CLOSED.match(ln)]
    return None if not open_ else "CUT BLOCKED, first-run findings not fixed or accepted:\n" + "\n".join(open_)


def _release_floor_leg(name: str, flag: str, tag: str, extra: tuple[str, ...] = ()) -> Leg:
    reproduce = f"uv run python scripts/check_engine_release_floor.py{f' {flag} {tag}' if flag else ''}{''.join(f' {a}' for a in extra)}"

    def run(ctx: Ctx) -> LegResult:
        code, out = _exec([ctx.python, "scripts/check_engine_release_floor.py", *([flag, tag, *extra] if flag else [])], ctx.repo, CHEAP)
        return LegResult(True, reproduce=reproduce) if code == 0 else _red(f"the engine floor check exited {code}.\n{_clip(out)}", reproduce)

    return Leg(name, CHEAP, run, needs=("scripts/check_engine_release_floor.py",), pure=False, reproduce=reproduce)


def installed_tool_which(name: str, repo: Path) -> str | None:
    """``shutil.which`` without this project's virtualenv on PATH. Under ``uv run`` the venv's bin comes first, so a plain ``which("nx")``
    finds the worktree's editable ``nx``, which already carries the new version, and not the tool the user has installed (nexus-wdst1)."""
    venvs = [repo / ".venv", os.environ.get("VIRTUAL_ENV"), sys.prefix if sys.prefix != sys.base_prefix else None]
    bins = {os.path.realpath(os.path.join(venv, "Scripts" if os.name == "nt" else "bin")) for venv in venvs if venv}
    path = os.environ.get("PATH", os.defpath).split(os.pathsep)
    return shutil.which(name, path=os.pathsep.join(d for d in path if os.path.realpath(d or os.curdir) not in bins))


def _step8_greps_leg() -> Leg:
    reproduce = "uv run python scripts/stage0_checks.py --release --only release-step8-greps   (the leg is described in Step 8 of .claude/skills/release/SKILL.md)"

    def run(ctx: Ctx) -> LegResult:
        problems = step8_version_problems(ctx.repo)
        nx = installed_tool_which("nx", ctx.repo)
        if nx is None:
            problems.append("UNVERIFIED: nx is not on PATH outside this project's virtualenv, so Step 8's `nx --version must not yet print X.Y.Z` could not be read")
        else:
            version = tomllib.loads((ctx.repo / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
            code, out = _exec([nx, "--version"], ctx.repo, CHEAP)
            if code == 0 and re.search(rf"\b{re.escape(version)}\b", out):
                problems.append(f"nx --version already prints {version}: the reinstall happens after the tag (Step 8)")
        return LegResult(not problems, "\n".join(problems), reproduce=reproduce)

    return Leg("release-step8-greps", CHEAP, run, needs=("pyproject.toml",), pure=False, reproduce=reproduce)


def _step8_pytest_leg() -> Leg:
    reproduce = "uv run python scripts/stage0_checks.py --release --only release-step8-pytest   (runs tests/test_install_constraints_pin.py, tests/test_engine_version.py and the TestMarketplaceVersion class of tests/test_plugin_structure.py)"

    def run(ctx: Ctx) -> LegResult:
        uv = shutil.which("uv")
        if uv is None:
            return _red("UNVERIFIED: uv is not on PATH", reproduce)
        problems = []
        for args in STEP8_PYTEST_LINES:
            code, out = _exec([uv, "run", "pytest", *args], ctx.repo, MEDIUM, {"NX_TEST_T2_SUBSTRATE": "none"})
            counts = gate.summary_counts(next((ln for ln in reversed(out.splitlines()) if gate._SUMMARY.search(ln)), ""))
            if code != 0:
                problems.append(f"pytest {' '.join(args)} exited {code}.\n{_clip(out)}")
            elif not counts.get("passed"):
                problems.append(f"pytest {' '.join(args)} exited 0 with no test passed: vacuous, not green.\n{_clip(out)}")
        return LegResult(not problems, "\n".join(problems), reproduce=reproduce)

    return Leg("release-step8-pytest", MEDIUM, run, pure=False, reproduce=reproduce)


def _first_run_triage_leg() -> Leg:
    reproduce = f"nx memory get -p nexus -t {FIRST_RUN_TRIAGE_TITLE}   (Step 8's first-run gate in the release skill)"

    def run(ctx: Ctx) -> LegResult:
        nx = shutil.which("nx")
        if nx is None:
            return _red("UNVERIFIED: nx is not on PATH, so the triage record could not be read", reproduce)
        code, out = _exec([nx, "memory", "get", "-p", "nexus", "-t", FIRST_RUN_TRIAGE_TITLE], ctx.repo, CHEAP)
        if code != 0:
            return _red(f"UNVERIFIED: the triage record could not be read (exit {code}).\n{_clip(out)}", reproduce)
        problem = first_run_triage_problem(out)
        return LegResult(True, reproduce=reproduce) if problem is None else _red(problem, reproduce)

    return Leg("release-first-run-triage", CHEAP, run, pure=False, reproduce=reproduce)


def _plugins_static_leg() -> Leg:
    script = "tests/e2e/plugin-out-of-repo-gate.sh"
    reproduce = f"{script} --static-only"

    def run(ctx: Ctx) -> LegResult:
        code, out = _exec(["bash", script, "--static-only"], ctx.repo, MEDIUM)
        return LegResult(True, reproduce=reproduce) if code == 0 else _red(f"{script} --static-only exited {code}.\n{_clip(out)}", reproduce)

    return Leg("release-plugins-static", MEDIUM, run, needs=(script,), pure=False, reproduce=reproduce)


GO_FREEZE_MARKER = re.compile(r"^RELEASE_GO_FREEZE_(OK|REPORT) ", re.M)


def _go_freeze_leg(tag_sha: str, client_sha: str) -> Leg:
    """Release rule 1's freeze reading of the two shas the go named. Report mode (owner release, nexus-zzbtl.17): always green; a REPORT
    line, a run with no marker or no sha named is the leg's reported finding. Promotion past report mode is the release owner's later call."""
    flags = [*(["--tag-sha", tag_sha] if tag_sha else []), *(["--client-sha", client_sha] if client_sha else [])]
    reproduce = "uv run python scripts/check_release_go.py " + (" ".join(flags) or "--tag-sha <TAG_SHA> --client-sha <develop-sha>")

    def run(ctx: Ctx) -> LegResult:
        if not flags:
            return LegResult(True, "unchecked: name the go's shas with --go-tag-sha and/or --go-client-sha", reported=True, reproduce=reproduce)
        try:
            code, out = _exec([ctx.python, "scripts/check_release_go.py", *flags], ctx.repo, CHEAP)
        except subprocess.TimeoutExpired:
            return LegResult(True, f"unchecked: check_release_go.py ran past {timeout_s(CHEAP)} s (report mode: never red)", reported=True,
                             reproduce=reproduce)
        found = GO_FREEZE_MARKER.search(out)
        if code != 0 or not found:
            return LegResult(True, f"unchecked: check_release_go.py exited {code} with no RELEASE_GO_FREEZE_ line.\n{_clip(out)}", reported=True,
                             reproduce=reproduce)
        line = out[found.start():].splitlines()[0]
        return LegResult(True, "" if found.group(1) == "OK" else line, reported=found.group(1) != "OK", reproduce=reproduce)

    return Leg("release-go-freeze", CHEAP, run, needs=("scripts/check_release_go.py",), pure=False, reproduce=reproduce)


def build_legs(ctx: Ctx) -> tuple[list[Leg], dict[str, str]]:
    """(the legs this range and mode call for, a reason for each leg that is not selected)."""
    legs: list[Leg] = []
    skipped: dict[str, str] = {}
    try:
        selected = gate.select(ctx.paths, gate._load_wire_predicates(ctx.tree, ctx.repo, ctx.tip), gate._load_context_predicate(ctx.tree))
    except gate.GateError as exc:
        selected = {}
        why = f"the push gate's selection could not be read from the tip: {exc}"     # read now: `exc` is gone when the leg runs
        legs.append(Leg("push-gate-selection", CHEAP, lambda _c, _why=why: _red(_why)))
    ruff_files = gate.ruff_targets(ctx.repo, ctx.tip, ctx.paths)
    for name in handover.HANDOVER_LEGS:
        if name in selected:
            legs.append(_gate_leg(name, ruff_files))
        elif selected or not any(leg.name == "push-gate-selection" for leg in legs):
            skipped[name] = "no path of the outbound range selects it (scripts/push_check_gate.py select)"
    legs.extend(_census_leg(name, script) for name, script in CENSUSES)
    if reason := meta_bg.skip_reason(ctx.paths):
        skipped["meta-tests"] = reason
    else:
        legs.append(_meta_leg(ctx))
    if ctx.with_java or any(p.startswith("service/") for p in ctx.paths):
        legs.append(_java_leg())
    else:
        skipped["java-walkers"] = "no service/ path in the outbound range (--with-java runs it anyway)"
    if ctx.release:
        window = ("--paired-tag-max-age-hours", ctx.paired_tag_max_age_hours) if ctx.paired_deploy and ctx.paired_tag_max_age_hours else ()
        legs.append(_release_floor_leg("release-floor", "--paired-deploy" if ctx.paired_deploy else "", ctx.paired_deploy, window))
        if ctx.require_windows:
            legs.append(_release_floor_leg("release-floor-windows", "--require-windows", ctx.require_windows))
        legs += [_step8_greps_leg(), _step8_pytest_leg(), _first_run_triage_leg(), _plugins_static_leg(),
                 _go_freeze_leg(ctx.go_tag_sha, ctx.go_client_sha)]
    return legs, skipped


# ── running the legs ────────────────────────────────────────────────────────

def run_leg(leg: Leg, ctx: Ctx) -> LegResult:
    """One leg's result, never an exception: a missing file, a timeout and a crash are reds."""
    started = time.monotonic()
    root = ctx.tree if leg.pure else ctx.repo
    missing = [n for n in leg.needs if not (root / n).exists()]
    if not leg.pure and not ctx.head_is_tip:
        # A leg that reads this checkout judges HEAD and the working tree. When the tip is some other commit that is the wrong tree, and a
        # green from it would be recorded in the hand-over as the tip's.
        result = _red("UNVERIFIED: this leg reads this checkout's HEAD and working tree, and the tip is not HEAD; run it from a checkout of the tip",
                      leg.reproduce)
    elif missing:
        result = _red(f"missing from {'the tip tree' if leg.pure else 'this checkout'}: {', '.join(missing)}; a leg whose script is missing is a "
                      "red, never a skip", leg.reproduce)
    else:
        try:
            result = leg.run(ctx)
        except subprocess.TimeoutExpired as exc:
            result = _red(f"ran past {exc.timeout:.0f}s and was stopped (only this leg was stopped)", leg.reproduce)
        except Exception as exc:  # noqa: BLE001 -- a leg that raises is a red; the other legs still run
            result = _red(f"crashed: {type(exc).__name__}: {exc}", leg.reproduce)
    result.seconds = time.monotonic() - started
    result.reproduce = result.reproduce or leg.reproduce
    return result


#: Set while the main thread is inside the pool's own code, where an exception raised by a signal handler is unsafe; the handler then only
#: records the signal in _PENDING and run_legs raises at its next safe point. A one-element list so the handler reads it without a lock.
_DEFER = [False]
_PENDING: list[int] = []


def signal_exit(signum: int) -> int:
    """The exit code of a run stopped by *signum*: 128 + the signal, as a shell reports a process the signal killed. It is never 2 (stage 0's
    own failure to run), because the push script goes on after that in report mode and must not after a Ctrl-C."""
    return EXIT_SIGNAL_BASE + int(signum)


def _stop(signum: int, _frame: object) -> None:
    """The SIGINT and SIGTERM handler (it runs in the main thread): kill what the legs started, then exit with ``signal_exit``, or, while
    the main thread is in the pool's code, leave the exit to run_legs (``_check_interrupt``), which does it at a point where no lock is held."""
    gate.stop_children()
    if _DEFER[0]:
        _PENDING.append(signum)
        return
    raise SystemExit(signal_exit(signum))


def _check_interrupt() -> None:
    if _PENDING:
        raise SystemExit(signal_exit(_PENDING[0]))


def run_legs(legs: list[Leg], ctx: Ctx, *, reuse: dict[str, dict] | None = None, out=sys.stderr) -> dict[str, LegResult]:
    """Run every leg, cheap first: each cost level starts when the one before it is done, and the legs of a level run together.
    A leg named in *reuse* (a hand-over entry green for this tree) is not run. Results come back in cost order, then given order."""
    reuse = reuse or {}
    lock = threading.Lock()
    results: dict[str, LegResult] = {}

    for cost in sorted({leg.cost for leg in legs}):
        level = [leg for leg in legs if leg.cost == cost]
        todo = [leg for leg in level if leg.name not in reuse]
        # The legs' threads record that they are done in `finished`, and the main thread waits by sleeping in short slices (a list append
        # takes no lock and time.sleep holds none). Both are about the signal handler, which runs in the main thread (see _stop):
        # (1) a Ctrl-C can be delivered to a leg's thread, and a main thread blocked in an untimed lock wait is not woken by a signal
        # another thread took, so the handler, which kills the children, would run only when the leg ended, up to half an hour later;
        # (2) a SystemExit raised from inside the pool's own code (submit, start, join: they take locks) can leave one half-taken ("release
        # unlocked lock", or a join that never ends), so there the handler only records the signal and this loop raises at its own safe point.
        finished: list[str] = []

        def one(leg: Leg, finished: list[str] = finished) -> LegResult:
            try:
                result = run_leg(leg, ctx)
                with lock:
                    state = "green" if result.ok else "deferred" if result.deferred else "UNVERIFIED" if result.unverified else "RED"
                    print(f"PUSH_STAGE0_LEG {leg.name} {state} ({result.seconds:.1f}s)", file=out, flush=True)
                return result
            finally:
                finished.append(leg.name)

        _check_interrupt()
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(todo)))
        _DEFER[0] = True
        try:
            futures = {leg.name: pool.submit(one, leg) for leg in todo}
            while len(finished) < len(todo):
                _DEFER[0] = False
                time.sleep(SIGNAL_SLICE_S)       # a handler that fires here raises at once: nothing is held
                _DEFER[0] = True
                _check_interrupt()
            _check_interrupt()
            ran = {name: future.result() for name, future in futures.items()}
        finally:
            _DEFER[0] = True                     # the join below runs with signals deferred; the children are already killed
            if _PENDING or sys.exc_info()[0] is not None:
                gate.kill_children()             # one that started between the handler's kill and now
            pool.shutdown(wait=True)
            _DEFER[0] = False
        for leg in level:
            if leg.name in reuse:
                entry = reuse[leg.name]
                results[leg.name] = LegResult(True, str(entry.get("detail") or ""), seconds=float(entry.get("seconds", 0.0)),
                                              reported=bool(entry.get("reported")), note="reused", reproduce=leg.reproduce)
            else:
                results[leg.name] = ran[leg.name]
    _check_interrupt()
    return results


# ── the two spots other beads fill ──────────────────────────────────────────

def staleness_line(ctx: Ctx) -> str | None:
    """The meta-surface staleness line (nexus-zzbtl.3), read from ``scripts/meta_tests.py staleness --json`` on the tip's tree. One line
    while the manifest is over an alarm line (too many tests fall to run-all, or it is too old or undatable), None while it is under both
    or the tree has no meta_tests.py. Report mode: an alarm prints, it never refuses."""
    if not (ctx.tree / "scripts" / "meta_tests.py").is_file():
        return None
    cached = ctx.selection_staleness
    if isinstance(cached, dict) and isinstance(cached.get("alarm"), bool):      # the meta-tests leg's selection already carried it (about 13 s saved)
        return str(cached.get("line") or "meta-surfaces staleness: ALARM (no report line)") if cached["alarm"] else None
    code, out = _exec([ctx.python, "scripts/meta_tests.py", "staleness", "--repo", str(ctx.tree), "--json"], ctx.tree, CHEAP)
    report = _first_json_object(out)
    if report is None or not isinstance(report.get("alarm"), bool):
        return f"UNVERIFIED: scripts/meta_tests.py staleness --json gave no readable report (exit {code}): {' | '.join(_clip(out).splitlines())}"
    return str(report.get("line") or "meta-surfaces staleness: ALARM (no report line)") if report["alarm"] else None


def _first_json_object(text: str) -> dict | None:
    """The first JSON object in *text*, which may carry stderr (a warning with a brace in it) before or after it; None if there is none."""
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start >= 0:
        try:
            found, _ = decoder.raw_decode(text[start:])
        except ValueError:
            found = None
        if isinstance(found, dict):
            return found
        start = text.find("{", start + 1)
    return None


LIVELOCK_MARKER = "SERVICE_CI_LIVELOCK"


def livelock_line(ctx: Ctx, *, fetch: Callable[[str], list | None] | None = None, now: datetime | None = None) -> str:
    """The develop Service CI livelock line (nexus-zzbtl.4, ``nexus.ci_service_verdict.livelock_line``): fired=yes when a develop push run has waited
    longer than four hours for a verdict, fired=no with the counts it read otherwise. One line every run, so a stage 0 that read nothing is
    visible. Report mode: it never refuses. Bounded by the module's own 30 s gh read; an unreadable listing or a Python without ``nexus`` is an
    ``unchecked`` line, never a quiet one. *fetch* and *now* are for tests; ``NX_STAGE0_NO_LIVELOCK_READ=1`` (the tests set it) skips the GitHub read
    and says so in the line."""
    if fetch is None and os.environ.get("NX_STAGE0_NO_LIVELOCK_READ"):
        return f"{LIVELOCK_MARKER} mode=report owner=release unchecked: the GitHub read is off (NX_STAGE0_NO_LIVELOCK_READ)"
    try:
        from nexus import ci_service_verdict as verdicts  # noqa: PLC0415 -- optional dep: the push script's Python may lack nexus
    except ImportError as exc:     # the push script's Python may be a system one without the package's dependencies
        return f"{LIVELOCK_MARKER} mode=report owner=release unchecked: the nexus package is not importable here ({type(exc).__name__}: {exc})"
    return verdicts.livelock_line(verdicts.DEFAULT_REPO, now or datetime.now(timezone.utc), fetch or verdicts.fetch_develop_runs)


def last_background_line(ctx: Ctx) -> str | None:
    """The newest detached meta-tests job in the private directory, whatever its tree (``PUSH_STAGE0_LAST_BACKGROUND result=...``). The push never
    waits for a job's verdict and no mode refuses on one, so this line, on the next stage 0, and CI are where a red announces itself."""
    return meta_bg.last_background_line(ctx.artifact_dir or meta_bg.default_dir())


def class_a_unmailed_line(ctx: Ctx) -> str | None:
    """The newest class-A report job whose result was not mailed (``PUSH_CLASS_A_UNMAILED``): its mail never left (no identity, a failed send), so
    this line, on the next stage 0, is where the pusher learns there is a report in the job's log."""
    return meta_bg.last_class_a_unmailed_line(ctx.artifact_dir or meta_bg.default_dir())


def class_a_at_base_line(ctx: Ctx) -> str | None:
    """``N class-A items at base, last mailed <age> ago``: the items the class-A job last mailed in files the pushes did not change, still there."""
    return meta_bg.class_a_at_base_line(ctx.artifact_dir or meta_bg.default_dir(), ctx.repo)


ADVISORIES: tuple[Callable[[Ctx], str | None], ...] = (staleness_line, livelock_line, last_background_line, class_a_unmailed_line, class_a_at_base_line)


# ── the report ──────────────────────────────────────────────────────────────

def verdict(results: dict[str, LegResult], enforce: bool) -> int:
    return EXIT_RED if enforce and any(not r.ok and not r.deferred and not r.unverified for r in results.values()) else EXIT_OK


def advisory_lines(ctx: Ctx) -> list[str]:
    """Each advisory's line, read while the tip's tree still exists (``main`` removes it before the report prints)."""
    lines = []
    for advisory in ADVISORIES:
        try:
            line = advisory(ctx)
        except Exception as exc:  # noqa: BLE001 -- an advisory never takes the report down
            line = f"advisory {getattr(advisory, '__name__', 'hook')} crashed: {type(exc).__name__}: {exc}"
        if line:
            lines.append(line)
    return lines


def render_report(ctx: Ctx, results: dict[str, LegResult], skipped: dict[str, str], elapsed: float, mode: str,
                  advisories: list[str] | None = None) -> str:
    """The one ``PUSH_STAGE0_REPORT`` block: its header counts, every red with its detail and how to reproduce it, what was reported, reused and
    skipped, then the advisory lines other beads own."""
    reds = {n: r for n, r in results.items() if not r.ok and not r.deferred and not r.unverified}
    deferred = [n for n, r in results.items() if r.deferred]
    unverified = {n: r for n, r in results.items() if r.unverified}
    reused = [n for n, r in results.items() if r.note == "reused"]
    lines = [f"PUSH_STAGE0_REPORT tree={ctx.tree_sha[:12]} base={ctx.base_sha[:12]} mode={mode} examined={len(results)} red={len(reds)} "
             f"reused={len(reused)} skipped={len(skipped)}{f' deferred={len(deferred)}' if deferred else ''}{f' unverified={len(unverified)}' if unverified else ''} in {elapsed:.1f}s"]
    for name, result in reds.items():
        lines.append(f"PUSH_STAGE0_RED {name} ({result.seconds:.1f}s)")
        lines += [f"  {ln}" for ln in result.detail.splitlines()] or ["  (no detail)"]
        if result.reproduce:
            lines.append(f"  reproduce: {result.reproduce}")
    for name, result in unverified.items():
        lines.append(f"PUSH_STAGE0_UNVERIFIED {name} ({result.seconds:.1f}s): not green, not red; nothing judged")
        lines += [f"  {ln}" for ln in result.detail.splitlines()]
        if result.reproduce:
            lines.append(f"  reproduce: {result.reproduce}")
    for name, result in results.items():
        if result.ok and result.reported:
            lines.append(f"PUSH_STAGE0_REPORTED {name} ({result.seconds:.1f}s): a finding the leg reports and does not refuse")
            shown = [ln.rstrip()[:MAX_DETAIL_CHARS] for ln in result.detail.splitlines() if ln.strip()]
            lines += [f"  {ln}" for ln in shown[:MAX_REPORTED_LINES]]
            if len(shown) > MAX_REPORTED_LINES:
                lines.append(f"  +{len(shown) - MAX_REPORTED_LINES} more line(s); reproduce: {result.reproduce}")
    greens = [f"{n}({r.seconds:.1f}s)" for n, r in results.items() if r.ok and r.note != "reused"]
    if greens:
        lines.append("PUSH_STAGE0_GREEN " + " ".join(greens))
    lines += [f"PUSH_STAGE0_DEFERRED {n}: the detached job starts after PUSH_OK (git-push-develop.sh); a refused or print-only push starts none"
              + (f" ({results[n].detail})" if results[n].detail and results[n].detail != DEFERRED_DETAIL else "") for n in deferred]
    lines += [f"PUSH_STAGE0_REUSED {n} (green earlier on this tree)" for n in reused]
    lines += [f"PUSH_STAGE0_SKIPPED {n} reason={why}" for n, why in skipped.items()]
    lines += [line if line.startswith("PUSH_STAGE0_") else f"PUSH_STAGE0_ADVISORY {line}"       # a line with its own token (the last-job line) stands alone
              for line in (advisory_lines(ctx) if advisories is None else advisories)]
    lines.append("PUSH_STAGE0_REPORT_END")
    return "\n".join(lines)


# ── the command ─────────────────────────────────────────────────────────────

def _build_ctx(args: argparse.Namespace, tree: Path) -> Ctx:
    repo = args.repo.resolve()
    tip = gate._git(repo, "rev-parse", f"{args.tip}^{{commit}}").strip()
    return Ctx(
        repo=repo, tree=tree, base=args.base, tip=tip, base_sha=gate._git(repo, "rev-parse", f"{args.base}^{{commit}}").strip(),
        tree_sha=gate._git(repo, "rev-parse", f"{tip}^{{tree}}").strip(), paths=gate.outbound_paths(repo, args.base, tip),
        python=args.python, release=args.release, enforce=args.enforce,
        clean=not gate._git(repo, "status", "--porcelain").strip(), head_is_tip=gate._git(repo, "rev-parse", "HEAD").strip() == tip,
        hand=not os.environ.get("GITHUB_ACTIONS"), with_java=args.with_java, paired_deploy=args.paired_deploy,
        paired_tag_max_age_hours="" if args.paired_tag_max_age_hours is None else f"{args.paired_tag_max_age_hours:g}",
        require_windows=args.require_windows, go_tag_sha=args.go_tag_sha, go_client_sha=args.go_client_sha, java_lab_class=args.java_lab_class, meta_background=args.meta_background,
        artifact_dir=args.handover.parent if args.handover else None)


def _handover_entries(legs: list[Leg], results: dict[str, LegResult]) -> dict[str, dict]:
    pure = {leg.name: leg.pure for leg in legs}
    entries = {n: {"ok": r.ok, "reported": r.reported, "seconds": round(r.seconds, 2), "pure": pure.get(n, True)} for n, r in results.items()}
    for n, r in results.items():
        if r.ok and r.reported and r.detail:     # what a reused leg shows again in the next report (the first lines: a report shows only those)
            entries[n]["detail"] = "\n".join(ln.rstrip()[:MAX_DETAIL_CHARS] for ln in r.detail.splitlines() if ln.strip())[:MAX_HANDOVER_DETAIL_CHARS]
    return entries


def _write_launch_note(path: Path | None, ctx: Ctx, results: dict[str, LegResult]) -> None:
    """When a leg was deferred, tell the push script what to launch after PUSH_OK: ``tip=``, ``tree=`` and ``base=`` lines (the base is the commit
    this stage 0 judged against; the remote ref moves when the push lands). Best effort: no note, no job."""
    if path is None or not any(r.deferred for r in results.values()):
        return
    try:
        path.write_text(f"tip={ctx.tip}\ntree={ctx.tree_sha}\nbase={ctx.base_sha}\n", encoding="utf-8")
    except OSError:
        pass


def main(argv: list[str] | None = None, *, legs_factory: Callable[[Ctx], tuple[list[Leg], dict[str, str]]] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=Path("."), help="the checkout (default: the current directory)")
    parser.add_argument("--base", default="origin/develop", help="the ref the push replaces (default origin/develop)")
    parser.add_argument("--tip", default="HEAD", help="the commit to judge (default HEAD)")
    parser.add_argument("--release", action="store_true", help="add the release legs: floor check, Step 8 greps and pytest lines, first-run triage, plugins --static-only, go-freeze report")
    parser.add_argument("--enforce", action="store_true", help="exit 1 on any red (the default reports and exits 0)")
    parser.add_argument("--paired-deploy", default="", metavar="TAG", help="--release: run the floor check as --paired-deploy TAG")
    parser.add_argument("--paired-tag-max-age-hours", type=float, default=None, metavar="H",
                        help="--release, with --paired-deploy: forward the floor check's tag-age window (hours; its default is 72), for a paired cut that slipped past it and still pins the tag")
    parser.add_argument("--require-windows", default="", metavar="TAG", help="--release: also run the floor check as --require-windows TAG")
    parser.add_argument("--go-tag-sha", default="", metavar="SHA", help="--release: the engine TAG_SHA the go froze (go-freeze report leg)")
    parser.add_argument("--go-client-sha", default="", metavar="SHA",
                        help="--release: the develop sha the release branch is cut from (go-freeze report leg)")
    parser.add_argument("--with-java", action="store_true", help="run the Java walker leg although no service/ path is in the range")
    parser.add_argument("--java-lab-class", default="", metavar="CLASS", help="on a lab host: pass --lab-run CLASS to scripts/mvnw-leased.sh")
    parser.add_argument("--only", action="append", default=[], metavar="LEG", help="run only the named leg (repeatable; no hand-over is written)")
    parser.add_argument("--handover", type=Path, default=None, metavar="FILE", help="write what each leg did here, for the push gate (scripts/stage0_handover.py)")
    parser.add_argument("--reuse-green", action="store_true", help="with --handover: skip a leg the file records green for this tree and base")
    parser.add_argument("--meta-background", action="store_true",
                        help="defer the meta-tests to a detached job the caller launches after the push lands (the push script passes it); "
                             "needs --launch-note. Without it they run inline")
    parser.add_argument("--launch-note", type=Path, default=None, metavar="FILE",
                        help="with --meta-background: write the tip, tree and base the job is to judge here")
    parser.add_argument("--workdir", type=Path, default=None, help="a directory for the tip's tree (default: a temp dir)")
    parser.add_argument("--python", default=sys.executable, help="the interpreter the legs run under")
    args = parser.parse_args(argv)
    if args.paired_tag_max_age_hours is not None and not (args.release and args.paired_deploy):
        parser.error("--paired-tag-max-age-hours is the window of the --paired-deploy floor check: it needs --release and --paired-deploy TAG")
    if args.meta_background and args.launch_note is None:
        parser.error("--meta-background defers the meta-tests to a job somebody launches: it needs --launch-note FILE to say what to launch")

    # Ctrl-C and a TERM both end the run the same way: the legs' children (each in its own session, so the terminal's INT never reaches
    # them) are killed first, then stage 0 exits. The previous handlers come back when main returns, so a caller keeps its own.
    _PENDING.clear()
    _DEFER[0] = False
    previous = {sig: signal.signal(sig, _stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        return _run_main(args, legs_factory)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _DEFER[0] = False
        _PENDING.clear()


def _run_main(args: argparse.Namespace, legs_factory: Callable[[Ctx], tuple[list[Leg], dict[str, str]]] | None) -> int:
    own_workdir = args.workdir is None
    started = time.monotonic()
    try:
        workdir = args.workdir or Path(tempfile.mkdtemp(prefix="stage0."))
        try:
            with gate.Tree(args.repo.resolve(), gate._git(args.repo.resolve(), "rev-parse", f"{args.tip}^{{commit}}").strip(), workdir) as tree:
                ctx = _build_ctx(args, tree)
                legs, skipped = (legs_factory or build_legs)(ctx)
                if args.only:
                    unknown = sorted(set(args.only) - {leg.name for leg in legs})
                    if unknown:
                        raise gate.GateError(f"--only names no leg of this range and mode: {', '.join(unknown)} (legs: {', '.join(leg.name for leg in legs)})")
                    legs = [leg for leg in legs if leg.name in args.only]
                reuse: dict[str, dict] = {}
                if args.handover and args.reuse_green:
                    by_name = {leg.name: leg for leg in legs}
                    key = (ctx.tree_sha, ctx.base_sha, ctx.tip)
                    # A leg that reads the checkout is reused only when the checkout was clean with HEAD at the tip both times.
                    checkout_same = ctx.clean and ctx.head_is_tip and handover.checkout_matched(args.handover, *key)
                    reuse = {n: v for n, v in handover.green(args.handover, *key).items()
                             if n in by_name and (by_name[n].pure or checkout_same)}
                results = run_legs(legs, ctx, reuse=reuse, out=sys.stderr)
                advisories = advisory_lines(ctx)
                if args.handover and not args.only:
                    handover.write(args.handover, ctx.tree_sha, ctx.base_sha, ctx.tip, _handover_entries(legs, results),
                                   clean=ctx.clean, head_is_tip=ctx.head_is_tip)
        finally:
            if own_workdir:
                shutil.rmtree(workdir, ignore_errors=True)
    except gate.GateError as exc:
        sys.stdout.write(f"PUSH_STAGE0_ERROR stage 0 could not run: {exc}\n")
        return EXIT_ERROR
    except Exception as exc:  # noqa: BLE001 -- stage 0's own failure is exit 2 with a line, never a traceback and exit 1 (which --enforce reads as a red)
        sys.stdout.write(f"PUSH_STAGE0_ERROR stage 0 could not run: {type(exc).__name__}: {exc}\n")
        return EXIT_ERROR
    sys.stdout.write(render_report(ctx, results, skipped, time.monotonic() - started, "enforce" if args.enforce else "report", advisories) + "\n")
    _write_launch_note(args.launch_note, ctx, results)
    return verdict(results, args.enforce)


if __name__ == "__main__":
    sys.exit(main())
