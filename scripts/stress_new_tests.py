#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.8; tests/_signal_fence.py, scripts/assert_integration_affected_ran.py
# class: A
"""Stress the test files a range adds or changes before they are pushed (nexus-zzbtl.8, Sam 2026-12-15).

    lab-remote --host chas! -c lab-4c8g --fetch stress.json -- uv run python scripts/stress_new_tests.py --base origin/develop --tip HEAD --proof stress.json

On the 8.9.0 cut four release-PR CI restarts cost two hours. Each was a new or changed test that passed on the author's laptop:
an integration test that was vacuous in CI without its optional tool (codex), a stderr race that failed 1 run in 25 under 16 busy
loops, a stdin EOF under CI load, and the Linux-only signal fence (``tests/_signal_fence.py``) counting a test's own grandchild
kill as foreign. This reproduces those conditions before the push:

1. The ``test_*.py`` files under ``tests/`` that ``base..tip`` adds or changes (``git diff --name-status``; deleted files are not run;
   a test file outside ``tests/`` is not selected, as pytest's ``testpaths`` and CI never collect it) run ``--runs`` times (default 25)
   under ``-n`` while ``--burners`` (default 16) busy-loop processes load the host, with ``NX_TEST_SIGNAL_FENCE=fail``. Each file runs
   in every loaded command that collects tests from it: the repository's default markers (the shape of CI's unit shards, one pytest
   process a run) and the integration expression (CI's ``INTEGRATION_MARK_EXPR`` with the affected-integration job's non-secret
   environment). The integration files run in one pytest process that repeats every test ``--runs`` times (``scripts/_stress_repeat.py``,
   nexus-zzbtl.26): the engine substrate boots once, not once a run. A run is every test once; its cases carry ``stressrun<N>`` in
   their ids, so the proof counts, names and judges the runs as before. The signal fence prints one verdict a session; a foreign signal
   is placed in the run its test's id names. The verdict is red in every run when any listed event names no run, when the fence cut its
   list of 20 (``... N more distinct``), or when the listed events add up to less than its ``foreign=`` count.

   What one session does not repeat, by design (Sam, 2026-12-16): the engine boot under load, and the cold state of a fresh process
   (module imports, per-process caches such as the one in ``tests/db/test_http_aspects_stores_integration.py``, the first connection)
   are sampled once, in run 1; runs 2 to 25 start warm. Each test still gets its own tenant, so engine state does not carry over. A race
   in the boot, or one that needs a cold process, is seen once in 25, not in each. A test that cannot be repeated (a ``unittest.TestCase``
   or a doctest skips ``pytest_generate_tests``) has one case, in run 1: a run with fewer cases than run 1 is red and the proof's detail
   names the gap.
2. The CI-shaped pass: the integration files run once, not under load, with the ``--strip-tool`` tools (default ``codex``) off
   ``PATH``, writing JUnit XML that ``scripts/assert_integration_affected_ran.py`` checks for non-vacuity, as CI's affected-integration
   job does.

A file that collects no test under either expression and carries a mark that keeps it out of both (lint, slow, quarantine ...) is
exempt: the proof says so per file and the leg names it. A loaded run that executes no test is red whatever pytest exited. A range
whose files collect nothing at all, with no mark to say why, is red.

``--max-minutes`` (default 30, or 60 when a stressed file has integration tests) bounds the whole loop: reaching it writes state
``partial``, which no gate accepts. The unit runs go first. After the first unit run the script prints an estimate of the unit loop and
stops there when the estimate is more than 1.5 times the limit, naming the file that took the most time; the same limit ends the loop
after any later run. The integration session has no estimate and no per-run progress: it is one process whose JUnit file is written at
the end. Measured on chas (lab-4c8g, 16 burners, 2026-12-15): a unit-only range with this repo's heaviest new test file takes
42 s a run (25 runs: 18 min). The integration session boots the engine substrate once (80 s under load, 18 s unloaded; it took 80 s in
every one of 25 runs before nexus-zzbtl.26; a range with one small integration file took 84 s in all on lab-m) and is bounded by what is
left of the limit when it starts: killed there, it writes state ``partial``, names the integration files (not the slowest one: nothing
was read) and none of its runs is counted. A session that leaves no JUnit file, or fails to collect, is ``failed`` with the real exit in
``failure_tails`` (``vacuous`` is a session that exits 0 or 5 and executes nothing).

It writes a proof (``--proof``, default ``stress.json``, resolved against ``--repo``) in the style of ``scripts/watched_pytest.py``:
``platform``, ``tree`` (``<tip>^{tree}``), ``tree_dirty``, ``runs_made`` and per-file ``runs_made``, ``failures``, per-file seconds and
the CI-shape pass. ``integration_session`` (``repeat``, ``seconds``, ``exit`` and, when a run is short of cases, ``case_count_gaps``)
is the one-process integration run; it is absent when no stressed file has integration tests or the session did not start.
``scripts/push_check_gate.py`` takes it with ``--proof`` (the ``stress-new-tests`` leg,
``scripts/_push_check_stress.py``): report mode, it never refuses a push. Exit 0 passed, exempt, empty or rehearsal; 1 red or partial;
2 bad arguments, a host that is not Linux, a host with no engine jar, or a range git cannot read.

The fence reads ``/proc``, so the stress mode is refused off Linux (exit 2, nothing run) unless ``--allow-non-linux`` says the run is a
rehearsal (state ``rehearsal``, never accepted). ``lab-remote`` can place a run on hellmini (macOS): pin a Linux host with ``--host chas!``
or ``--host qwent!``. The tests need the engine jar: a fresh lab copy has none, so build it first with
``scripts/build-gate-jar.sh --lab-run lab-m`` (the leg prints the three steps), or run with ``env NX_TEST_T2_SUBSTRATE=none`` to skip
the engine tests (the script exits 2 with that remedy when neither holds). Run it through ``lab-remote`` (AGENTS.md rule 13), never as
a full local run. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import platform as platform_module
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

PROOF_KIND = "stress-new-tests"
DEFAULT_RUNS = 25
DEFAULT_BURNERS = 16
DEFAULT_STRIP = ("codex",)
DEFAULT_MAX_MINUTES = 30
#: The default when a stressed file has integration tests: the one engine boot (about 80 s under load, measured on chas) and the 25 repetitions of the tests.
DEFAULT_MAX_MINUTES_INTEGRATION = 60
#: When the first run's estimate of the whole loop is this many times the limit, the loop stops there: it cannot finish, and the lab hours are better spent after the limit is raised.
EARLY_STOP_FACTOR = 1.5
FENCE_ENV = "NX_TEST_SIGNAL_FENCE"
FENCE_MODE = "fail"
#: ci.yml's INTEGRATION_MARK_EXPR (the affected-integration job's marker expression).
INTEGRATION_MARK_EXPR = "integration and not lived_in and not keyed_voyage and not mandatory_regression_pin and not pg_bundle_artifact"
#: The affected-integration job's non-secret environment (ci.yml); never VOYAGE_API_KEY or any other secret.
CI_ENV_DEFAULTS = {
    "NX_T2_SUBSTRATE_EXPECTED": "1",
    "NX_ALLOW_PROD_WRITE": "per-push affected-integration job: self-provisioned throwaway engine substrate on the CI runner (nexus-rpaat)",
}
#: The plugin that repeats every test of a session (``scripts/_stress_repeat.py``, copied to the run's own directory) and the id it gives each repetition (``test_x[stressrun3]``).
REPEAT_PLUGIN = "_stress_repeat"
_RUN = re.compile(r"(?<=[\[-])stressrun(\d+)(?=[\]-])")
_RUN_STRIP = re.compile(r"(?<=\[)stressrun\d+-|-?stressrun\d+(?=[\]-])")
_EMPTY_PARAMS = re.compile(r"\[\]$")
NON_VACUITY_SCRIPT = "scripts/assert_integration_affected_ran.py"
GATE_JAR = "service/target/nexus-service-1.0-SNAPSHOT.jar"
#: Marks that keep a file out of both the default and the integration expression; a file that collects nothing is named by these.
EXEMPT_MARKS = ("lint", "slow", "quarantine", "class_a", "lived_in", "keyed_voyage", "mandatory_regression_pin", "pg_bundle_artifact")
#: Variables that change what pytest runs: the proof says what ran, so a caller's ambient ``-k nothing`` must not reach it.
_SCRUBBED = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
_TAIL_LINES = 15
_NAMED_TAILS = 3
DEFAULT_RUN_TIMEOUT_S = 1800
#: Seconds to drain a killed run's output before a stray process that still holds the pipe is left behind.
KILL_DRAIN_S = 10
#: The fence's own lines (tests/_signal_fence.py): ``signal fence (fail mode, ...): signals=4 own=3 foreign=1 ...`` on every run, and
#: ``signal fence FAILED: ...`` when fail mode saw a foreign signal. Only a non-zero foreign count is a red.
_FENCE_RED = re.compile(r"signal fence FAILED|signal fence \([^)]*\): .*\bforeign=[1-9]")


class StressError(Exception):
    """The range or the checkout cannot be read: no proof is possible."""


@dataclass(frozen=True)
class Result:
    returncode: int
    output: str


Runner = Callable[[list[str], dict[str, str], Path], Result]


class Burners(Protocol):
    def start(self, count: int) -> list[object]: ...
    def stop(self, procs: list[object]) -> None: ...


# ── selection ───────────────────────────────────────────────────────────────

def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED}
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=False)
    if done.returncode != 0:
        raise StressError(f"git {' '.join(args[:3])} failed: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and name.startswith("test_") and name.endswith(".py")


def is_test_infrastructure(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith("tests/") and name.endswith(".py") and (name == "conftest.py" or (name.startswith("_") and not name.startswith("__")))


def _changed(repo: Path, base: str, tip: str) -> list[str]:
    """Paths ``base..tip`` adds or modifies and *tip* still has (``--no-renames``: a moved file is its new path), sorted."""
    out = _git(repo, "diff", "--name-status", "--no-renames", "-z", base, tip).split("\0")
    return sorted({path for status, path in zip(out[0::2], out[1::2]) if status[:1] in ("A", "M")})


def select_test_files(repo: Path, base: str, tip: str) -> list[str]:
    """The ``test_*.py`` files under ``tests/`` that ``base..tip`` adds or modifies and *tip* still has, sorted. Deleted files, files
    that are not tests and test files outside ``tests/`` (which ``testpaths`` and CI never collect) are not selected."""
    return [p for p in _changed(repo, base, tip) if is_test_file(p)]


def select_infra_files(repo: Path, base: str, tip: str) -> list[str]:
    """``conftest.py`` and ``tests/_*.py`` files the range changes: they shape every test run but are not themselves stressed."""
    return [p for p in _changed(repo, base, tip) if is_test_infrastructure(p)]


# ── commands and environment ────────────────────────────────────────────────

def stress_env(base: Mapping[str, str]) -> dict[str, str]:
    """*base* with the fence in fail mode and no ambient pytest option."""
    env = {k: v for k, v in base.items() if k not in _SCRUBBED}
    env[FENCE_ENV] = FENCE_MODE
    return env


def unit_command(files: list[str], junit: Path, workers: str, python: str | None = None) -> list[str]:
    """The default-marker stress run: the repository's ``addopts`` (pyproject.toml), xdist, a JUnit file."""
    return [python or sys.executable, "-m", "pytest", "-n", workers, "-p", "no:cacheprovider", "-q", "-rs", "--color=no",
            f"--junit-xml={junit}", *files]


def integration_command(files: list[str], junit: Path, python: str | None = None, repeat: int | None = None) -> list[str]:
    """The loaded integration run: CI's marker expression instead of the default ``addopts``, in one process as the affected-integration
    job runs it. Under xdist every worker would boot its own engine substrate (92 s a run on chas, measured 2026-12-15). With *repeat* the
    one process repeats every test that many times (``scripts/_stress_repeat.py``), so the substrate boots once for all the runs."""
    plugin = ["-p", REPEAT_PLUGIN, f"--stress-repeat={repeat}"] if repeat else []
    return [python or sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *plugin, "-o", "addopts=", "-m", INTEGRATION_MARK_EXPR,
            "-q", "-rs", "--color=no", f"--junit-xml={junit}", *files]


def collect_command(files: list[str], expr: str | None, python: str | None = None) -> list[str]:
    """``--collect-only`` over *files* under the default markers (*expr* None) or ``-o addopts= -m <expr>``."""
    command = [python or sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
    if expr is not None:
        command += ["-o", "addopts=", "-m", expr]
    return [*command, "--collect-only", "-q", "--color=no", *files]


def ci_command(files: list[str], junit: Path, python: str | None = None) -> list[str]:
    """CI's affected-integration run (ci.yml): ``-o addopts= -m <INTEGRATION_MARK_EXPR>`` over the integration files, one process."""
    return [python or sys.executable, "-m", "pytest", "-o", "addopts=", "-m", INTEGRATION_MARK_EXPR, "-p", "no:cacheprovider",
            "-q", "-rs", "--color=no", f"--junit-xml={junit}", *files]


def stripped_path(path: str, tools: Iterable[str], shadow_root: Path) -> tuple[str, dict[str, list[str]]]:
    """*path* with each of *tools* not found on it, and where each was: ``{tool: [directories that held it]}`` (an empty list is a
    tool this host never had). A directory that holds one is replaced by a shadow of symlinks to everything else in it, so the other
    tools in that directory (``uv``, ``python``) stay reachable."""
    names = tuple(tools)
    where: dict[str, list[str]] = {t: [] for t in names}
    parts: list[str] = []
    for index, directory in enumerate(p for p in path.split(os.pathsep) if p):
        held = [t for t in names if os.path.lexists(os.path.join(directory, t))]
        if not held:
            parts.append(directory)
            continue
        for tool in held:
            where[tool].append(directory)
        shadow = shadow_root / str(index)
        shadow.mkdir(parents=True, exist_ok=True)
        try:
            entries = list(os.scandir(directory))
        except OSError:
            entries = []
        for entry in entries:
            if entry.name not in names:
                try:
                    (shadow / entry.name).symlink_to(entry.path)
                except OSError:
                    pass
        parts.append(str(shadow))
    return os.pathsep.join(parts), where


def jar_problem(repo: Path, env: Mapping[str, str]) -> str | None:
    """Why the tests cannot run here: no engine jar and the substrate is not ``none``. None when they can."""
    if env.get("NX_TEST_T2_SUBSTRATE") == "none" or (repo / GATE_JAR).is_file():
        return None
    return (f"no engine jar at {GATE_JAR} in this checkout, and NX_TEST_T2_SUBSTRATE is not 'none', so every engine test would error. "
            "Build it: scripts/build-gate-jar.sh --lab-run lab-m (on a lab host, in the lab copy). For a rehearsal only, run this script as "
            "`env NX_TEST_T2_SUBSTRATE=none uv run python scripts/stress_new_tests.py ...` to skip the engine tests; the push leg refuses a proof made that way.")


def all_skip_allowed() -> set[str]:
    """The integration files CI allows to execute nothing (``ALL_SKIP_ALLOWED`` in the non-vacuity script)."""
    try:
        import assert_integration_affected_ran as check  # noqa: PLC0415 -- scripts/ is on sys.path when this script runs
    except ImportError:
        return set()
    return set(check.ALL_SKIP_ALLOWED)


# ── the load ────────────────────────────────────────────────────────────────

#: A busy loop that ends by itself when its parent does (the parent is told to stop, or killed, and cannot stop it). The parent's pid
#: comes in as an argument: reading it at start would race a parent that died before the interpreter was up.
_BURNER = ("import os, sys\nparent = int(sys.argv[1])\nwhile True:\n    for _ in range(1000000):\n        pass\n"
           "    if os.getppid() != parent:\n        raise SystemExit\n")


def stop_burners(procs: list[object]) -> None:
    for proc in procs:
        pid = getattr(proc, "pid", None)
        if not isinstance(pid, int) or not hasattr(proc, "wait"):
            continue
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=10)  # type: ignore[attr-defined]
        except subprocess.SubprocessError:
            pass


def start_burners(count: int) -> list[object]:
    """*count* processes that spin until killed (or until this one is gone), each in its own session so :func:`stop_burners` ends the
    whole group. When one cannot start, the ones already started are stopped before the error goes on."""
    procs: list[object] = []
    try:
        for _ in range(count):
            procs.append(subprocess.Popen([sys.executable, "-c", _BURNER, str(os.getpid())], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL, start_new_session=True))
    except BaseException:
        stop_burners(procs)
        raise
    return procs


class RealBurners:
    start = staticmethod(start_burners)
    stop = staticmethod(stop_burners)


def install_term_handlers() -> Callable[[], None]:
    """SIGTERM and SIGHUP (a closed ssh session) end the run through ``SystemExit``, so the ``finally`` blocks stop the burners and
    the runs' process groups. Returns the function that puts the previous handlers back."""
    def end(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    previous = {number: signal.signal(number, end) for number in (signal.SIGTERM, signal.SIGHUP)}

    def restore() -> None:
        for number, handler in previous.items():
            signal.signal(number, handler)
    return restore


def make_runner(timeout_s: float) -> Runner:
    """Run a command in its own session, output merged; past *timeout_s* the whole group is killed and the exit is 124."""
    def run(command: list[str], env: dict[str, str], cwd: Path) -> Result:
        child = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, errors="replace", start_new_session=True)

        def kill() -> None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
        try:
            out, _ = child.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            kill()
            try:
                out, _ = child.communicate(timeout=KILL_DRAIN_S)
            except subprocess.TimeoutExpired as late:            # a process in another session still holds the pipe: leave it
                out = late.output if isinstance(late.output, str) else (late.output or b"").decode("utf-8", "replace")
                if child.stdout:
                    child.stdout.close()
            return Result(124, (out or "") + f"\nstress_new_tests: killed after {timeout_s:g}s\n")
        except BaseException:                       # SIGTERM or SIGHUP (SystemExit) or Ctrl+C: the run's group must not outlive this script
            kill()
            raise
        return Result(child.returncode, out or "")
    return run


# ── reading results ─────────────────────────────────────────────────────────

def _module(rel: str) -> str:
    return rel.removesuffix(".py").replace("/", ".")


def collect_counts(output: str, files: list[str]) -> dict[str, int]:
    """Tests per file from a ``--collect-only -q`` listing (``path::name`` lines), as ci.yml counts them."""
    counts = dict.fromkeys(files, 0)
    for line in output.splitlines():
        head, sep, _ = line.partition("::")
        if sep and head in counts:
            counts[head] += 1
    return counts


@dataclass
class JunitRead:
    cases: int = 0
    executed: int = 0
    per_file: dict[str, dict[str, int]] = field(default_factory=dict)
    seconds: dict[str, float] = field(default_factory=dict)
    failed: list[str] = field(default_factory=list)


def _without_run(name: str) -> str:
    """*name* without its repetition id: ``test_x[a-stressrun3]`` is ``test_x[a]``, ``test_x[stressrun3]`` is ``test_x``."""
    return _EMPTY_PARAMS.sub("", _RUN_STRIP.sub("", name))


def _read_cases(cases: Iterable[ET.Element], files: list[str]) -> JunitRead:
    read = JunitRead(per_file={f: {"passed": 0, "failed": 0, "skipped": 0} for f in files}, seconds=dict.fromkeys(files, 0.0))
    modules = sorted(((_module(f), f) for f in files), key=lambda m: -len(m[0]))
    for case in cases:
        classname, name = case.get("classname") or "", case.get("name") or ""
        owner = next(((m, f) for m, f in modules if classname == m or classname.startswith(m + ".")), None)
        read.cases += 1
        skipped = case.find("skipped")
        bad = case.find("failure") is not None or case.find("error") is not None
        if skipped is not None and skipped.get("type") != "pytest.xfail":
            key = "skipped"
        else:
            key = "failed" if bad else "passed"
            read.executed += 1
        if owner is not None:
            read.per_file[owner[1]][key] += 1
            try:
                read.seconds[owner[1]] += float(case.get("time") or 0)
            except ValueError:
                pass
            if bad:
                cls = classname[len(owner[0]) + 1:]
                read.failed.append(f"{owner[1]}::{cls + '::' if cls else ''}{_without_run(name)}")
    return read


def _testcases(path: Path) -> list[ET.Element]:
    try:
        return list(ET.parse(path).getroot().iter("testcase"))
    except (OSError, ET.ParseError):
        return []


def read_junit(path: Path, files: list[str]) -> JunitRead:
    """Cases, executed (not skipped) cases, per-file passed/failed/skipped and seconds, and the failing node ids of one JUnit file. A
    missing or unreadable file reads as no cases."""
    return _read_cases(_testcases(path), files)


def read_junit_runs(path: Path, files: list[str], runs: int) -> list[JunitRead]:
    """One :func:`read_junit` result per run (index 0 is run 1) of a session that repeated every test *runs* times: a case belongs to the
    run its name says (``test_x[stressrun3]``). A case that names no run (a collection error) is counted in run 1, so the red is not lost."""
    grouped: list[list[ET.Element]] = [[] for _ in range(runs)]
    for case in _testcases(path):
        number = _RUN.search(case.get("name") or "")
        grouped[min(int(number.group(1)), runs) - 1 if number else 0].append(case)
    return [_read_cases(cases, files) for cases in grouped]


#: A line the fence prints for a foreign signal: ``  foreign: {"call": ..., "test": "<node id>", "repeats": n, ...}``.
_FENCE_EVENT = re.compile(r"^\s*foreign: (\{.*\})\s*$", re.MULTILINE)
_FENCE_COUNT = re.compile(r"signal fence \([^)]*\): .*\bforeign=(\d+)")
_FENCE_MORE = re.compile(r"^\s*\.\.\. \d+ more distinct", re.MULTILINE)


def fence_red_runs(output: str, runs: int) -> set[int]:
    """The runs of a repeated session in which the signal fence was red. The fence prints one verdict for the whole session, and names the
    test of each foreign signal: that test's repetition id says the run. The verdict is placed in the runs its events name only when it
    can be placed whole: when one listed event names no run (the signal came between tests), the list was cut (``... N more distinct``;
    the fence lists 20), or the listed events add up to fewer than the ``foreign=`` count, every run is red."""
    if not _FENCE_RED.search(output):
        return set()
    named: set[int] = set()
    listed, whole = 0, True
    for line in _FENCE_EVENT.findall(output):
        try:
            event = json.loads(line)
            test, repeats = event.get("test"), int(event.get("repeats", 1))
        except (ValueError, AttributeError, TypeError):
            whole = False
            continue
        listed += repeats
        found = _RUN.search(test) if isinstance(test, str) else None
        if found and 1 <= int(found.group(1)) <= runs:
            named.add(int(found.group(1)))
        else:
            whole = False
    total = _FENCE_COUNT.search(output)
    if _FENCE_MORE.search(output) or (total and listed < int(total.group(1))):
        whole = False
    return named if named and whole else set(range(1, runs + 1))


def case_gaps(reads: list[JunitRead], files: list[str]) -> dict[int, list[str]]:
    """The runs (from 2) of a repeated session in which a file has a different number of cases than in run 1, with the files. A test that
    skips ``pytest_generate_tests`` (a ``unittest.TestCase``, a doctest) is not repeated: it has no run id, so its one case lands in run 1
    and the other runs are one short, a stress of it once and not 25 times."""
    gaps: dict[int, list[str]] = {}
    for number, read in enumerate(reads[1:], 2):
        for name in files:
            now, first = sum(read.per_file[name].values()), sum(reads[0].per_file[name].values())
            if now != first:
                gaps.setdefault(number, []).append(f"{name} ({now} cases in run {number}, {first} in run 1)")
    return gaps


def _tail(output: str) -> list[str]:
    return [ln.rstrip() for ln in output.splitlines() if ln.strip()][-_TAIL_LINES:]


def _dirty_paths(repo: Path, ignore: tuple[Path, ...]) -> list[str]:
    """The paths that make the checkout dirty, as :func:`watched_pytest.tree_state` counts them (a run's own ``*.json`` and ``*.log`` at the
    root or under ``output/`` and ``lab-out/`` do not count), for the message that refuses one."""
    import watched_pytest  # noqa: PLC0415

    done = subprocess.run(["git", "-C", str(repo), "status", "--porcelain=v1", "-z", "--untracked-files=all"], capture_output=True, text=True, check=False)
    root = Path(_git(repo, "rev-parse", "--show-toplevel").strip())
    skip = {p.resolve() for p in ignore} | {p.resolve().with_name(p.name + ".tmp") for p in ignore}
    paths: list[str] = []
    skip_next = False
    for entry in (e for e in done.stdout.split("\0") if e):
        if skip_next:
            skip_next = False
            continue
        if entry[:1] in ("R", "C") or entry[1:2] in ("R", "C"):
            skip_next = True
        path = entry[3:]
        if (root / path).resolve() in skip or (entry[:2] == "??" and watched_pytest._is_run_output(path)):
            continue
        paths.append(path)
    return paths


def merge_base(repo: Path, base: str, tip: str) -> str:
    """The commit where *tip* left *base*: diffing from *base* itself would list a file *base* changed after the fork as the tip's."""
    return _git(repo, "merge-base", base, tip).strip()


def _tree_state(repo: Path, ignore: tuple[Path, ...]) -> tuple[str | None, bool | None]:
    import watched_pytest  # noqa: PLC0415 -- only a real run needs it; the gate leg imports this module without it

    return watched_pytest.tree_state(str(repo), ignore)


# ── the run ─────────────────────────────────────────────────────────────────

def _collect(runner: Runner, files: list[str], expr: str | None, env: dict[str, str], repo: Path, python: str | None) -> dict[str, int]:
    done = runner(collect_command(files, expr, python), env, repo)
    if done.returncode not in (0, 5):
        raise StressError(f"pytest --collect-only {'-m ' + expr if expr else '(default markers)'} exited {done.returncode}: "
                          + " | ".join(_tail(done.output)[-5:]))
    return collect_counts(done.output, files)


def run_stress(repo: Path, base: str, tip: str, *, runs: int, burners: int, workers: str, strip: Iterable[str], ci_env: Mapping[str, str],
               runner: Runner, workdir: Path, burner_start: Callable[[int], list[object]], burner_stop: Callable[[list[object]], None],
               env: Mapping[str, str], proof_path: Path | None = None, python: str | None = None,
               log: Callable[[str], None] = lambda _line: None, platform: str | None = None,
               max_minutes: float | None = None, clock: Callable[[], float] = time.monotonic, allow_dirty: bool = False,
               timeout_runner: Callable[[float], Runner] | None = None) -> dict:
    """Run the stress and CI-shape passes over the files ``base..tip`` adds or changes and return the proof (a JSON-able dict).

    *max_minutes* None means 30, or 60 when a stressed file has integration tests. *timeout_runner* makes a runner for the integration
    session with the time left in the limit as its timeout (default: *runner* is used, with the timeout it has). A checkout that is not clean, or is not the tip,
    raises :class:`StressError` naming the paths unless *allow_dirty*, which makes the result a rehearsal."""
    here = platform if platform is not None else sys.platform
    started, t0 = time.time(), clock()
    files = select_test_files(repo, base, tip)
    tip_sha, base_sha = _git(repo, "rev-parse", tip).strip(), _git(repo, "rev-parse", base).strip()
    tree = _git(repo, "rev-parse", f"{tip}^{{tree}}").strip()
    ignore = (proof_path,) if proof_path else ()
    head_tree, dirty = _tree_state(repo, ignore)
    rehearsal = f"this host is {here}, not linux: the signal fence is Linux-only" if here != "linux" else ""
    if files and (dirty or (dirty is False and head_tree != tree)):
        why = (f"HEAD's tree is not the tip's tree ({tip}): the checkout is not the tip" if not dirty
               else f"the checkout is not clean: {', '.join(_dirty_paths(repo, ignore)[:8]) or 'a file differs from HEAD'}")
        if not allow_dirty:
            raise StressError(f"{why}. A proof of it could not name the tree it ran on. Commit or stash, or pass --allow-dirty for a rehearsal no gate accepts.")
        dirty, rehearsal = True, rehearsal or f"--allow-dirty: {why}"
    proof: dict = {
        "schema": 2, "kind": PROOF_KIND, "state": "passed", "detail": "", "platform": here, "base": base_sha, "tip": tip_sha, "tree": tree,
        "tree_dirty": dirty, "host": platform_module.node() or "unknown", "started_at": started, "elapsed_s": 0.0, "runs": runs,
        "substrate": env.get("NX_TEST_T2_SUBSTRATE") or "default",
        "runs_made": 0, "burners": burners, "fence": FENCE_MODE, "workers": workers, "max_minutes": max_minutes, "files": files,
        "vacuous_files": [],
        "failures": 0, "failed_runs": [], "fence_red_runs": [], "flaky": {}, "failure_tails": [], "exempt": [], "per_file": {},
        "command": unit_command(files, Path("<junit>"), workers, "python"),
        "ci_shape": {"state": "skipped", "reason": "not reached", "stripped": {}, "files": [], "collected": 0, "problems": []},
    }

    def finish() -> dict:
        proof["elapsed_s"] = clock() - t0
        if proof["tree_dirty"] is False and files:
            _, after = _tree_state(repo, ignore)
            if after is not False:
                proof["tree_dirty"] = True              # a test left a file behind, or the checkout moved while the runs went
        if rehearsal and proof["state"] == "passed":
            proof["state"], proof["detail"] = "rehearsal", f"{rehearsal}, so this is a rehearsal and no gate accepts it"
        return proof

    if not files:
        proof["state"], proof["detail"] = "empty", f"no test file under tests/ is added or changed in {base}..{tip}: nothing to stress"
        proof["ci_shape"].update(reason="no test files")
        return finish()
    run_env = stress_env(env)
    collect_env = {**run_env, "NX_TEST_T2_SUBSTRATE": "none"}       # as ci.yml's collect step: listing tests needs no engine
    try:
        default_counts = _collect(runner, files, None, collect_env, repo, python)
        integ_counts = _collect(runner, files, INTEGRATION_MARK_EXPR, collect_env, repo, python)
        silent = [f for f in files if not default_counts[f] and not integ_counts[f]]
        marks: dict[str, list[str]] = {f: [] for f in silent}
        for mark in EXEMPT_MARKS if silent else ():
            for name, n in _collect(runner, silent, mark, collect_env, repo, python).items():
                if n:
                    marks[name].append(mark)
    except StressError as exc:
        proof["state"], proof["detail"] = "error", str(exc)
        return finish()
    stress_files = [f for f in files if f not in marks]
    proof["collected"] = {"default": sum(default_counts.values()), "integration": sum(integ_counts.values())}
    proof["exempt"] = sorted(marks)
    for f in files:
        proof["per_file"][f] = {"mode": "exempt" if f in marks else "stress", "marks": marks.get(f, []), "default": default_counts[f],
                                "integration": integ_counts[f], "passed": 0, "failed": 0, "skipped": 0, "executed": 0, "seconds": 0.0, "runs_made": 0}
    unmarked = sorted(f for f, m in marks.items() if not m)
    if unmarked:                                         # a file that collects nothing and says why not is no proof, whatever the others do
        proof["state"], proof["detail"] = "vacuous", (f"{len(unmarked)} selected file(s) collect no test under the default markers, the integration "
                                                      f"expression or any exempting mark ({', '.join(unmarked[:5])}): nothing ran for them, which is no proof")
        proof["ci_shape"].update(reason="a selected file collects nothing")
        return finish()
    if not stress_files:
        proof["state"], proof["detail"] = "exempt", "every selected file is marked out of both the default and the integration selection: nothing to stress"
        proof["ci_shape"].update(reason="no stressable file")
        return finish()

    ci_full = {**CI_ENV_DEFAULTS, **ci_env}
    unit_files = [f for f in stress_files if default_counts[f]]
    integ_files = [f for f in stress_files if integ_counts[f]]
    allowed = all_skip_allowed()
    if max_minutes is None:
        max_minutes = DEFAULT_MAX_MINUTES_INTEGRATION if integ_files else DEFAULT_MAX_MINUTES
    proof["max_minutes"] = max_minutes
    max_s = max_minutes * 60
    made: dict[str, set[int]] = {f: set() for f in stress_files}   # the runs each file made: a run both groups made counts once
    completed: list[int] = []                                   # runs each group finished; the proof's runs_made is the smallest
    vacuous_runs = 0
    gap_detail = ""

    def tally(read: JunitRead, number: int, *, seen_only: bool) -> None:
        for name, stats in read.per_file.items():
            entry = proof["per_file"][name]
            for key, n in stats.items():
                entry[key] += n
            entry["executed"] += stats["passed"] + stats["failed"]
            entry["seconds"] = round(entry["seconds"] + read.seconds[name], 3)
            if not seen_only or sum(stats.values()):
                made[name].add(number)

    def conclude(number: int, prefix: str, read: JunitRead, group_files: list[str], rc: int, output: str, fence_red: bool, took: str, *,
                 failed: bool | None = None, gap: bool = False) -> None:
        """Judge one run of one group: red when it exited non-zero, executed nothing in a file, or the fence was red in it. *rc* is the exit
        pytest really had (the tail and the vacuous test read it); *failed* says whether this run failed on it, which for one run of a shared
        session is not what the session's exit says. A run is vacuous only when the exit is 0 or 5 and *gap* (a run short of cases) is not why."""
        nonlocal vacuous_runs
        idle = [f for f in group_files if f not in allowed and read.per_file[f]["passed"] + read.per_file[f]["failed"] == 0]
        vacuous = bool(idle)                                    # per file: another file's passes do not stand in for one that ran nothing
        for name in idle:
            if name not in proof["vacuous_files"]:
                proof["vacuous_files"].append(name)
        bad = rc != 0 if failed is None else failed
        ok = not bad and not vacuous and not fence_red and not gap
        log(f"stress run {number}/{runs} ({prefix}): {'ok' if ok else 'RED'} (exit {rc}, {read.executed} executed){took}")
        if ok:
            return
        if number not in proof["failed_runs"]:
            proof["failed_runs"].append(number)
        vacuous_runs += vacuous and not fence_red and not gap and rc in (0, 5)
        for node in read.failed:
            proof["flaky"][node] = proof["flaky"].get(node, 0) + 1
        if len(proof["failure_tails"]) < _NAMED_TAILS:
            proof["failure_tails"].append({"run": number, "group": prefix, "exit": rc, "fence": fence_red, "tail": _tail(output)})
        if fence_red and number not in proof["fence_red_runs"]:
            proof["fence_red_runs"].append(number)

    procs = burner_start(burners)
    try:
        loop_start = clock()
        if unit_files:
            runs_done = 0
            for number in range(1, runs + 1):
                junit = workdir / f"unit-{number}.xml"
                t_run = clock()
                done = runner(unit_command(unit_files, junit, workers, python), run_env, repo)
                if done.returncode == 124:
                    slow = max(unit_files, key=lambda f: proof["per_file"][f]["seconds"])
                    proof["state"] = "partial"
                    proof["detail"] = (f"run {number} of {', '.join(unit_files[:3])}{' ...' if len(unit_files) > 3 else ''} was killed at its time "
                                       f"limit (--run-timeout); the slowest file so far is {slow}. Raise --run-timeout or stress fewer files")
                    break
                read = read_junit(junit, unit_files)
                tally(read, number, seen_only=False)
                conclude(number, "unit", read, unit_files, done.returncode, done.output, bool(_FENCE_RED.search(done.output)),
                         f" in {clock() - t_run:.1f}s")
                runs_done = number
                spent = clock() - loop_start
                if number == 1:
                    total = spent * runs
                    log(f"estimate after run 1: {spent:.0f}s a run, about {total / 60:.1f} min for {runs} runs (limit {max_minutes:g} min"
                        f"{'; the run will stop there as partial' if total > max_s else ''})")
                    if total > max_s * EARLY_STOP_FACTOR and runs > 1:
                        slow = max(stress_files, key=lambda f: proof["per_file"][f]["seconds"])
                        proof["state"] = "partial"
                        proof["detail"] = (f"stopped after run 1: the estimate for {runs} runs is {total / 60:.0f} min, over the --max-minutes limit "
                                           f"({max_minutes:g} min) by more than {EARLY_STOP_FACTOR:g}x, so it cannot finish. The file with the most time is "
                                           f"{slow} ({proof['per_file'][slow]['seconds']:.0f}s). Pass --max-minutes {int(total / 60) + 5} or stress fewer files")
                        break
                if number < runs and spent >= max_s:
                    slow = max(stress_files, key=lambda f: proof["per_file"][f]["seconds"])
                    proof["state"] = "partial"
                    proof["detail"] = (f"stopped after {number} of {runs} runs at the --max-minutes limit ({max_minutes:g} min); the file with the most "
                                       f"time is {slow} ({proof['per_file'][slow]['seconds']:.0f}s). Raise --max-minutes or stress fewer files")
                    break
            completed.append(runs_done)
        if integ_files and proof["state"] != "partial":
            # One pytest session for all the runs: the engine substrate boots once (80 s under load), and the tests repeat inside it
            # (nexus-zzbtl.26). The runs of one file are told apart by the repetition id in each JUnit case name.
            left = max_s - (clock() - loop_start)
            if left <= 0:
                proof["state"] = "partial"
                proof["detail"] = (f"the --max-minutes limit ({max_minutes:g} min) was spent on the unit runs before the integration session began. "
                                   f"Raise --max-minutes or stress fewer files")
                completed.append(0)
            else:
                junit = workdir / "integ-session.xml"
                log(f"integration session: {runs} repetitions in one pytest process, one engine boot (limit {left / 60:.1f} min left)")
                t_run = clock()
                plugins = workdir / "plugins"
                plugins.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(__file__).with_name(f"{REPEAT_PLUGIN}.py"), plugins / f"{REPEAT_PLUGIN}.py")
                session_env = {**run_env, **ci_full, "PYTHONPATH": os.pathsep.join(p for p in (str(plugins), env.get("PYTHONPATH", "")) if p)}
                session = (timeout_runner(left) if timeout_runner else runner)
                done = session(integration_command(integ_files, junit, python, repeat=runs), session_env, repo)
                session_s = clock() - t_run
                proof["integration_session"] = {"repeat": runs, "seconds": round(session_s, 1), "exit": done.returncode}
                if done.returncode == 124:
                    proof["state"] = "partial"
                    proof["detail"] = (f"the integration session ({runs} repetitions of {', '.join(integ_files[:3])}{' ...' if len(integ_files) > 3 else ''}, "
                                       f"one engine boot) was killed at the --max-minutes limit ({max_minutes:g} min, {left / 60:.1f} min left when it began) "
                                       "and its JUnit file is lost with it. Raise --max-minutes or stress fewer files")
                    completed.append(0)
                else:
                    reads = read_junit_runs(junit, integ_files, runs)
                    fenced = fence_red_runs(done.output, runs)
                    gaps = case_gaps(reads, integ_files)
                    explained = any(r.failed or any(r.per_file[f]["passed"] + r.per_file[f]["failed"] == 0 for f in integ_files if f not in allowed)
                                    for r in reads) or bool(fenced) or bool(gaps)
                    unexplained = done.returncode != 0 and not explained      # no run explains the exit (a crash, a collection error): all are red
                    for number, read in enumerate(reads, 1):
                        tally(read, number, seen_only=True)
                        conclude(number, "integ", read, integ_files, done.returncode, done.output, number in fenced, "",
                                 failed=bool(read.failed) or unexplained, gap=number in gaps)
                    if gaps:
                        shown = sorted(gaps)
                        proof["integration_session"]["case_count_gaps"] = {str(n): gaps[n] for n in shown}
                        gap_detail = (f"; {len(gaps)} run(s) had a different number of cases than run 1 ({gaps[shown[0]][0]}"
                                      f"{', ...' if len(gaps) > 1 or len(gaps[shown[0]]) > 1 else ''}): a test that is not repeated (a unittest.TestCase, a doctest) "
                                      "runs once in the session, so it is not stressed 25 times")
                    completed.append(sum(1 for r in reads if any(sum(r.per_file[f].values()) for f in integ_files)))   # runs that have a case of a stressed file
                    log(f"integration session: {session_s:.0f}s for {runs} repetitions (exit {done.returncode})")
    finally:
        burner_stop(procs)
    for name, ran in made.items():
        proof["per_file"][name]["runs_made"] = len(ran)
    proof["runs_made"] = min(completed) if completed else 0
    proof["failed_runs"].sort()
    proof["failures"] = len(proof["failed_runs"])
    if proof["failures"] and proof["state"] != "partial":
        proof["state"] = "vacuous" if vacuous_runs == proof["failures"] else "failed"
        proof["detail"] = (f"{proof['failures']} of {runs} stress run(s) red"
                           + (f"; the signal fence was red in run(s) {sorted(proof['fence_red_runs'])}" if proof["fence_red_runs"] else "")
                           + (f"; executed no test in a run: {', '.join(proof['vacuous_files'][:5])}" if proof["vacuous_files"] else "")
                           + gap_detail)
    proof["fence_red_runs"].sort()
    proof["signal_fence_red"] = bool(proof["fence_red_runs"])

    ci = proof["ci_shape"]
    if proof["state"] == "partial":
        ci.update(state="skipped", reason="the stress run is partial")
        return finish()
    if not integ_files:
        ci.update(state="skipped", reason="no integration-marked test among the selected files")
        return finish()
    shadow_env = {**run_env, **ci_full}
    new_path, where = stripped_path(shadow_env.get("PATH", ""), tuple(strip), workdir / "shadow")
    shadow_env["PATH"] = new_path
    for tool in strip:
        shadow_env.pop(f"NX_{tool.upper().replace('-', '_')}_BIN", None)
    ci.update(state="ran", reason="", stripped=where, files=integ_files, collected=sum(integ_counts[f] for f in integ_files), problems=[])
    junit, selected = workdir / "integration-affected.xml", workdir / "integration-selected.txt"
    selected.write_text("".join(f"{f}\n" for f in integ_files), encoding="utf-8")
    done = runner(ci_command(integ_files, junit, python), shadow_env, repo)
    if done.returncode != 0:
        ci["problems"].append(f"the integration run exited {done.returncode}: " + " | ".join(_tail(done.output)[-5:]))
    if not junit.exists():
        junit.write_text("<testsuites/>", encoding="utf-8")       # as ci.yml does: a run that wrote none is the vacuous case
    check = runner([python or sys.executable, NON_VACUITY_SCRIPT, "--junit", str(junit), "--selected", str(selected), "--collected",
                    str(ci["collected"])], shadow_env, repo)
    if check.returncode != 0:
        ci["problems"].extend(ln.strip() for ln in check.output.splitlines() if ln.strip())
    ci["state"] = "failed" if ci["problems"] else "passed"
    log(f"CI-shape pass: {ci['state']} ({len(integ_files)} file(s), {ci['collected']} collected, stripped {', '.join(where) or 'nothing'})")
    if ci["state"] == "failed":
        proof["failures"] += 1
        if proof["state"] == "passed":
            proof["state"], proof["detail"] = "failed", "the CI-shape pass is red"
    return finish()


# ── what a proof proves ─────────────────────────────────────────────────────

def proof_problem(proof: object, tree_sha: str, files: list[str]) -> str | None:
    """Why *proof* (a parsed JSON file) does not prove the stress of *files* on the tree *tree_sha*, or None when it does."""
    if not isinstance(proof, dict):
        return str(proof) if isinstance(proof, str) else "it is not a JSON object"
    if proof.get("kind") != PROOF_KIND:
        return f"its kind is {proof.get('kind')!r}, not {PROOF_KIND!r}: produce it with scripts/stress_new_tests.py"
    if proof.get("platform") != "linux":
        return f"it ran on {proof.get('platform')!r}, not linux: the signal fence it exists to meet is Linux-only (a rehearsal is never accepted)"
    state = proof.get("state")
    if state not in ("passed", "exempt"):
        return f"state {state!r}: the stress run did not pass"
    if proof.get("tree") != tree_sha:
        return f"it ran on tree {str(proof.get('tree'))[:12]}, the tip's tree is {tree_sha[:12]}"
    if proof.get("tree_dirty") is not False:
        return "the checkout it ran on was not clean (tree_dirty is not false): commit first, then run"
    if proof.get("failures") != 0:
        return f"it records {proof.get('failures')!r} failure(s)"
    if state == "passed" and proof.get("substrate") in (None, "none"):
        return (f"it ran with NX_TEST_T2_SUBSTRATE={proof.get('substrate')!r}: the engine tests were skipped or not recorded, and CI runs them "
                "on the engine substrate. Build the jar (scripts/build-gate-jar.sh --lab-run lab-m) and run without NX_TEST_T2_SUBSTRATE=none")
    covered, per_file = proof.get("files"), proof.get("per_file")
    missing = [f for f in files if not isinstance(covered, list) or f not in covered]
    if missing:
        return f"it does not cover {len(missing)} of the {len(files)} changed test file(s) (first: {missing[0]})"
    if not isinstance(per_file, dict):
        return "it has no per-file results"
    allowed = all_skip_allowed()
    for f in files:
        entry = per_file.get(f)
        if not isinstance(entry, dict):
            return f"it has no result for {f}"
        if entry.get("mode") == "exempt":
            if not entry.get("marks"):
                return f"{f} is recorded exempt but names no mark that keeps it out of both selections: a file that collects nothing is not proven"
            continue
        if state == "exempt":
            return f"state 'exempt' but {f} is not recorded as exempt"
        made = entry.get("runs_made")
        if entry.get("mode") != "stress" or not isinstance(made, int) or made < DEFAULT_RUNS:
            return f"{f} made {made!r} loaded runs, the floor is {DEFAULT_RUNS}"
        ran = entry.get("executed")
        if f not in allowed and (not isinstance(ran, int) or ran < made):
            return f"{f} executed {ran!r} tests over {made} loaded runs, fewer than one a run: a file that ran nothing proves nothing"
    if state == "exempt":
        return None
    if not isinstance(proof.get("runs_made"), int) or proof["runs_made"] < DEFAULT_RUNS:
        return f"it made {proof.get('runs_made')!r} runs, the floor is {DEFAULT_RUNS}"
    if not isinstance(proof.get("burners"), int) or proof["burners"] < DEFAULT_BURNERS:
        return f"it ran under {proof.get('burners')!r} busy-loop burners, the floor is {DEFAULT_BURNERS}"
    if proof.get("fence") != FENCE_MODE:
        return f"its signal fence was {proof.get('fence')!r}, the leg asks for {FENCE_MODE!r}"
    ci = proof.get("ci_shape")
    ci_state = ci.get("state") if isinstance(ci, dict) else None
    if ci_state not in ("passed", "skipped"):
        return f"its CI-shape pass is {ci_state!r}"
    has_integration = any(isinstance(e, dict) and e.get("mode") == "stress" and (e.get("integration") or 0) > 0 for e in per_file.values())
    if has_integration and ci_state != "passed":
        return "it has integration tests but its CI-shape pass did not run"
    if ci_state == "passed":
        hidden = ci.get("stripped") if isinstance(ci, dict) else None
        if not isinstance(hidden, dict) or not set(DEFAULT_STRIP) <= set(hidden):
            return f"its CI-shape pass stripped {sorted(hidden) if isinstance(hidden, dict) else None!r}, the leg asks for {list(DEFAULT_STRIP)}"
    return None


# ── the command line ────────────────────────────────────────────────────────

def _env_pair(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("--ci-env takes KEY=VALUE")
    return key, value


def _console(proof: dict, proof_path: Path, out) -> None:
    per_file = ", ".join(f"{f} {s['runs_made']}x {s['passed']}p/{s['failed']}f/{s['skipped']}s {s['seconds']:.0f}s" for f, s in proof["per_file"].items()
                         if s.get("mode") == "stress")
    print(f"stress_new_tests: {proof['state']}: {len(proof['files'])} file(s), {proof['runs_made']}/{proof['runs']} run(s), "
          f"{proof['failures']} failure(s), tree {proof['tree'][:12]}{' (dirty)' if proof['tree_dirty'] else ''}; {per_file}", file=out)
    if proof["detail"]:
        print(f"stress_new_tests: {proof['detail']}", file=out)
    for f in proof["exempt"]:
        marks = proof["per_file"][f]["marks"]
        print(f"stress_new_tests: not stressable: {f} ({'marked ' + ', '.join(marks) if marks else 'collects no test'})", file=out)
    for node, n in sorted(proof["flaky"].items()):
        print(f"  failed {n}x: {node}", file=out)
    if proof["fence_red_runs"]:
        print(f"stress_new_tests: SIGNAL FENCE red in run(s) {proof['fence_red_runs']}: a signal reached a process the test session did not start "
              "(tests/_signal_fence.py; the lines below it in the first tail name the test and the call site)", file=out)
    if proof["failure_tails"]:
        first = proof["failure_tails"][0]
        print(f"stress_new_tests: first failure (run {first['run']}, {first['group']}, exit {first['exit']}), last lines of its output:", file=out)
        for line in first["tail"]:
            print(f"    {line}", file=out)
    print(f"stress_new_tests: proof written to {proof_path}", file=out)


def main(argv: list[str] | None = None, *, runner: Runner | None = None, burners: Burners | None = None, platform: str | None = None,
         stdout=None, env: Mapping[str, str] | None = None, clock: Callable[[], float] = time.monotonic) -> int:
    out = stdout or sys.stdout
    environ = env if env is not None else os.environ
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=Path("."), help="the checkout (default: the current directory)")
    parser.add_argument("--base", default="origin/develop", help="the range's base (default origin/develop)")
    parser.add_argument("--tip", default="HEAD", help="the commit whose tree is stressed (default HEAD)")
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS, help=f"stress runs (default {DEFAULT_RUNS}; the push leg accepts no fewer)")
    parser.add_argument("--burners", type=int, default=DEFAULT_BURNERS, help=f"busy-loop processes (default {DEFAULT_BURNERS})")
    parser.add_argument("--workers", default="auto", help="xdist workers, the -n value (default auto, which a lab-run grant caps)")
    parser.add_argument("--strip-tool", action="append", default=None, metavar="NAME",
                        help=f"an optional tool the CI-shape pass hides from PATH (repeatable; default {', '.join(DEFAULT_STRIP)})")
    parser.add_argument("--ci-env", action="append", default=[], type=_env_pair, metavar="KEY=VALUE",
                        help="an environment variable for the integration runs on top of the affected-integration job's own (repeatable)")
    parser.add_argument("--proof", type=Path, default=Path("stress.json"), help="where to write the proof (default stress.json, against --repo)")
    parser.add_argument("--workdir", type=Path, default=None, help="a directory for JUnit files and PATH shadows (default: a temp dir, removed)")
    parser.add_argument("--run-timeout", type=int, default=DEFAULT_RUN_TIMEOUT_S, help="seconds one unit pytest run may take (default 1800); the integration session is bounded by --max-minutes instead")
    parser.add_argument("--max-minutes", type=float, default=None,
                        help=f"the whole loop's limit in minutes (default {DEFAULT_MAX_MINUTES}, {DEFAULT_MAX_MINUTES_INTEGRATION} when a stressed file has integration "
                             "tests); reaching it, an estimate over 1.5x of it after the first unit run, or a kill of the integration session at it, writes state partial")
    parser.add_argument("--allow-dirty", action="store_true",
                        help="run on a checkout that is not clean or not the tip (a rehearsal: the proof is marked dirty and no gate accepts it)")
    parser.add_argument("--allow-non-linux", action="store_true", help="run on a host that is not Linux (a rehearsal: the signal fence is Linux-only)")
    args = parser.parse_args(argv)
    here = platform if platform is not None else sys.platform
    if here != "linux" and not args.allow_non_linux:
        print(f"stress_new_tests: this host is {here}, not Linux. The signal fence (tests/_signal_fence.py) reads /proc and is Linux-only, "
              "and the stress run exists to meet it. Run it on a lab host: lab-remote --host chas! -c lab-4c8g --fetch stress.json -- uv run python "
              "scripts/stress_new_tests.py ...  (--allow-non-linux for a rehearsal)", file=out)
        return 2
    if args.runs < 1 or args.burners < 0 or (args.max_minutes is not None and args.max_minutes <= 0):
        parser.error("--runs must be at least 1, --burners at least 0 and --max-minutes above 0")
    try:
        base = merge_base(args.repo, args.base, args.tip)
        if select_test_files(args.repo, base, args.tip):                   # a range with no test file needs no engine
            problem = jar_problem(args.repo, environ)
            if problem:
                print(f"stress_new_tests: {problem}", file=out)
                return 2
    except StressError as exc:
        print(f"stress_new_tests: {exc}", file=out)
        return 2
    proof_path = args.proof if args.proof.is_absolute() else args.repo / args.proof
    own_workdir = args.workdir is None
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="stress-new-tests."))
    restore = install_term_handlers()                       # so the burners are stopped when the run is told to end
    try:
        proof = run_stress(
            args.repo, base, args.tip, runs=args.runs, burners=args.burners, workers=args.workers,
            strip=tuple(args.strip_tool or DEFAULT_STRIP), ci_env=dict(args.ci_env),
            runner=runner or make_runner(args.run_timeout if args.max_minutes is None else min(args.run_timeout, args.max_minutes * 60)), workdir=workdir,
            burner_start=(burners or RealBurners).start, burner_stop=(burners or RealBurners).stop, env=environ, proof_path=proof_path,
            log=lambda line: print(line, file=out, flush=True), platform=here, max_minutes=args.max_minutes, clock=clock,
            allow_dirty=args.allow_dirty, timeout_runner=None if runner else make_runner)
    except StressError as exc:
        print(f"stress_new_tests: {exc}", file=out)
        return 2
    finally:
        restore()
        if own_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
    proof_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = proof_path.with_name(proof_path.name + ".tmp")
    tmp.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, proof_path)
    _console(proof, proof_path, out)
    return 0 if proof["state"] in ("passed", "empty", "exempt", "rehearsal") else 1


if __name__ == "__main__":
    sys.exit(main())
