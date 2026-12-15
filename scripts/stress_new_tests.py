#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.8; tests/_signal_fence.py, scripts/assert_integration_affected_ran.py
# class: A
"""Stress the test files a range adds or changes before they are pushed (nexus-zzbtl.8, Sam 2026-12-15).

    lab-remote -c lab-4c8g --fetch stress.json -- uv run python scripts/stress_new_tests.py --base origin/develop --tip HEAD --proof stress.json

On the 8.9.0 cut four release-PR CI restarts cost two hours. Each was a new or changed test that passed on the author's laptop:
an integration test that was vacuous in CI without its optional tool (codex), a stderr race that failed 1 run in 25 under 16 busy
loops, a stdin EOF under CI load, and the Linux-only signal fence (``tests/_signal_fence.py``) counting a test's own grandchild
kill as foreign. This reproduces those conditions before the push:

1. The ``test_*.py`` files added or changed in ``base..tip`` (``git diff --name-status``; deleted files are not run) run ``--runs``
   times (default 25) under ``-n`` while ``--burners`` (default 16) busy-loop processes load the host, with
   ``NX_TEST_SIGNAL_FENCE=fail`` in the environment. They run on the repository's default markers, the shape of CI's unit shards.
2. The CI-shaped pass: the files that hold integration-marked tests run once with CI's integration marker expression and the
   ``--strip-tool`` tools (default ``codex``) off ``PATH``, writing JUnit XML that ``scripts/assert_integration_affected_ran.py``
   checks for non-vacuity, as CI's affected-integration job does.

A run that collects no test is red (a vacuous run), and so is a range whose files collect nothing at all.

It writes a proof (``--proof``, default ``stress.json``) in the style of ``scripts/watched_pytest.py``: ``tree`` (``<tip>^{tree}``),
``tree_dirty``, ``runs``, ``failures``, ``per_file`` results and the CI-shape pass. ``scripts/push_check_gate.py`` takes it with
``--proof`` (the ``stress-new-tests`` leg, ``scripts/_push_check_stress.py``): report mode, it never refuses a push. Exit 0 passed (or
nothing to stress), 1 red, 2 bad arguments, a host that is not Linux, or a range git cannot read.

The fence reads ``/proc``, so the stress mode is refused off Linux (exit 2, nothing run) unless ``--allow-non-linux`` says the run is a
rehearsal. ``lab-remote -c lab-4c8g`` can place the run on hellmini (macOS); then add ``--host qwent`` or ``--host chas``. The test runs
inherit this environment: a host with no built engine jar needs ``env NX_TEST_T2_SUBSTRATE=none`` before ``uv run`` (listing the tests
never needs an engine), or ``scripts/build-gate-jar.sh --lab-run <class>`` first. Run it through ``lab-remote`` (AGENTS.md rule 13),
never as a full local run. Stdlib only.
"""
from __future__ import annotations

import argparse
import json
import os
import platform as platform_module
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

PROOF_KIND = "stress-new-tests"
DEFAULT_RUNS = 25
DEFAULT_BURNERS = 16
DEFAULT_STRIP = ("codex",)
FENCE_ENV = "NX_TEST_SIGNAL_FENCE"
FENCE_MODE = "fail"
#: ci.yml's INTEGRATION_MARK_EXPR (the affected-integration job's marker expression).
INTEGRATION_MARK_EXPR = "integration and not lived_in and not keyed_voyage and not mandatory_regression_pin and not pg_bundle_artifact"
NON_VACUITY_SCRIPT = "scripts/assert_integration_affected_ran.py"
#: Variables that change what pytest runs: the proof says what ran, so a caller's ambient ``-k nothing`` must not reach it.
_SCRUBBED = ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTEST_DISABLE_PLUGIN_AUTOLOAD", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")
_TAIL_LINES = 15
_NAMED_TAILS = 3
DEFAULT_RUN_TIMEOUT_S = 1800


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
    return name.startswith("test_") and name.endswith(".py")


def select_test_files(repo: Path, base: str, tip: str) -> list[str]:
    """The ``test_*.py`` files ``base..tip`` adds or modifies and *tip* still has, sorted. Renames are read as a delete and an add
    (``--no-renames``), so a moved test file is run at its new path; deleted files and non-test files are not selected."""
    out = _git(repo, "diff", "--name-status", "--no-renames", "-z", base, tip).split("\0")
    picked: set[str] = set()
    for status, path in zip(out[0::2], out[1::2]):
        if status[:1] in ("A", "M") and is_test_file(path):
            picked.add(path)
    return sorted(picked)


# ── commands and environment ────────────────────────────────────────────────

def stress_env(base: Mapping[str, str]) -> dict[str, str]:
    """*base* with the fence in fail mode and no ambient pytest option."""
    env = {k: v for k, v in base.items() if k not in _SCRUBBED}
    env[FENCE_ENV] = FENCE_MODE
    return env


def unit_command(files: list[str], junit: Path, workers: str, python: str | None = None) -> list[str]:
    """The stress run: the repository's default markers (``addopts`` in pyproject.toml), xdist, a JUnit file."""
    return [python or sys.executable, "-m", "pytest", "-n", workers, "-p", "no:cacheprovider", "-q", "-rs", "--color=no",
            f"--junit-xml={junit}", *files]


def collect_command(files: list[str], integration: bool, python: str | None = None) -> list[str]:
    command = [python or sys.executable, "-m", "pytest", "-p", "no:cacheprovider"]
    if integration:
        command += ["-o", "addopts=", "-m", INTEGRATION_MARK_EXPR]
    return [*command, "--collect-only", "-q", "--color=no", *files]


def ci_command(files: list[str], junit: Path, python: str | None = None) -> list[str]:
    """CI's affected-integration run (ci.yml): ``-o addopts= -m <INTEGRATION_MARK_EXPR>`` over the integration files."""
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


# ── the load ────────────────────────────────────────────────────────────────

def start_burners(count: int) -> list[object]:
    """*count* processes that spin until killed, each in its own session so :func:`stop_burners` ends the whole group."""
    return [subprocess.Popen([sys.executable, "-c", "while True: pass"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True) for _ in range(count)]


def stop_burners(procs: list[object]) -> None:
    for proc in procs:
        if not isinstance(proc, subprocess.Popen):
            continue
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.SubprocessError:
            pass


class RealBurners:
    start = staticmethod(start_burners)
    stop = staticmethod(stop_burners)


def make_runner(timeout_s: int) -> Runner:
    """Run a command in its own session, output merged; past *timeout_s* the whole group is killed and the exit is 124."""
    def run(command: list[str], env: dict[str, str], cwd: Path) -> Result:
        child = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, errors="replace", start_new_session=True)
        try:
            out, _ = child.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
            out, _ = child.communicate()
            return Result(124, (out or "") + f"\nstress_new_tests: killed after {timeout_s}s\n")
        except BaseException:                       # SIGTERM (SystemExit) or Ctrl+C: the run's group must not outlive this script
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except OSError:
                pass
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
    per_file: dict[str, dict[str, int]] | None = None
    failed: list[str] | None = None


def read_junit(path: Path, files: list[str]) -> JunitRead:
    """Cases, executed (not skipped) cases, per-file passed/failed/skipped and the failing node ids of one JUnit file. A missing or
    unreadable file reads as no cases."""
    read = JunitRead(per_file={f: {"passed": 0, "failed": 0, "skipped": 0} for f in files}, failed=[])
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return read
    modules = sorted(((_module(f), f) for f in files), key=lambda m: -len(m[0]))
    for case in root.iter("testcase"):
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
            read.per_file[owner[1]][key] += 1  # type: ignore[index]
            if bad:
                cls = classname[len(owner[0]) + 1:]
                read.failed.append(f"{owner[1]}::{cls + '::' if cls else ''}{name}")  # type: ignore[union-attr]
    return read


def _tail(output: str) -> list[str]:
    return [ln.rstrip() for ln in output.splitlines() if ln.strip()][-_TAIL_LINES:]


def _tree_state(repo: Path, ignore: tuple[Path, ...]) -> tuple[str | None, bool | None]:
    import watched_pytest  # noqa: PLC0415 -- only a real run needs it; the gate leg imports this module without it

    return watched_pytest.tree_state(str(repo), ignore)


# ── the run ─────────────────────────────────────────────────────────────────

def run_stress(repo: Path, base: str, tip: str, *, runs: int, burners: int, workers: str, strip: Iterable[str], ci_env: Mapping[str, str],
               runner: Runner, workdir: Path, burner_start: Callable[[int], list[object]], burner_stop: Callable[[list[object]], None],
               env: Mapping[str, str], proof_path: Path | None = None, python: str | None = None,
               log: Callable[[str], None] = lambda _line: None) -> dict:
    """Run the stress and CI-shape passes over the files ``base..tip`` adds or changes and return the proof (a JSON-able dict)."""
    started, t0 = time.time(), time.monotonic()
    files = select_test_files(repo, base, tip)
    tip_sha, base_sha = _git(repo, "rev-parse", tip).strip(), _git(repo, "rev-parse", base).strip()
    tree = _git(repo, "rev-parse", f"{tip}^{{tree}}").strip()
    head_tree, dirty = _tree_state(repo, (proof_path,) if proof_path else ())
    if dirty is False and head_tree != tree:
        dirty = True                                    # the checkout is not the tip: what ran is not what the tree names
    proof: dict = {
        "kind": PROOF_KIND, "state": "passed", "detail": "", "base": base_sha, "tip": tip_sha, "tree": tree, "tree_dirty": dirty,
        "host": platform_module.node() or "unknown", "started_at": started, "elapsed_s": 0.0, "runs": runs, "burners": burners,
        "fence": FENCE_MODE, "workers": workers, "files": files, "failures": 0, "failed_runs": [], "flaky": {}, "failure_tails": [],
        "per_file": {f: {"passed": 0, "failed": 0, "skipped": 0} for f in files},
        "command": unit_command(files, Path("<junit>"), workers, "python"),
        "ci_shape": {"state": "skipped", "reason": "not reached", "stripped": {}, "files": [], "collected": 0, "problems": []},
    }

    def finish() -> dict:
        proof["elapsed_s"] = time.monotonic() - t0
        return proof

    if not files:
        proof["state"], proof["detail"] = "empty", f"no test file is added or changed in {base}..{tip}: nothing to stress"
        proof["ci_shape"].update(reason="no test files")
        return finish()
    run_env = stress_env(env)
    collect_env = {**run_env, "NX_TEST_T2_SUBSTRATE": "none"}       # as ci.yml's collect step: listing tests needs no engine
    counts: dict[bool, dict[str, int]] = {}
    for integration in (False, True):
        done = runner(collect_command(files, integration, python), collect_env, repo)
        if done.returncode not in (0, 5):
            proof["state"], proof["detail"] = "error", f"pytest --collect-only exited {done.returncode}: " + " | ".join(_tail(done.output)[-5:])
            return finish()
        counts[integration] = collect_counts(done.output, files)
    unit_n, integ_n = sum(counts[False].values()), sum(counts[True].values())
    proof["collected"] = {"default": unit_n, "integration": integ_n}
    if unit_n == 0 and integ_n == 0:
        proof["state"], proof["detail"] = "vacuous", (f"the {len(files)} selected file(s) collected 0 tests under the default markers and 0 under "
                                                      f"the integration expression: nothing ran, which is no proof")
        return finish()

    # Phase 1: the stress runs, under load.
    unit_report: dict = {"state": "skipped", "reason": "the default markers collect no test from these files (integration or slow only)"}
    if unit_n:
        unit_report = {"state": "ran", "collected": unit_n}
        procs = burner_start(burners)
        try:
            vacuous_runs = 0
            for number in range(1, runs + 1):
                junit = workdir / f"unit-{number}.xml"
                t_run = time.monotonic()
                done = runner(unit_command(files, junit, workers, python), run_env, repo)
                read = read_junit(junit, files)
                for name, stats in read.per_file.items():  # type: ignore[union-attr]
                    for key, n in stats.items():
                        proof["per_file"][name][key] += n
                vacuous = read.executed == 0
                ok = done.returncode == 0 and not vacuous
                log(f"stress run {number}/{runs}: {'ok' if ok else 'RED'} (exit {done.returncode}, {read.executed} executed) in {time.monotonic() - t_run:.1f}s")
                if ok:
                    continue
                proof["failed_runs"].append(number)
                vacuous_runs += vacuous and done.returncode in (0, 5)
                for node in read.failed:  # type: ignore[union-attr]
                    proof["flaky"][node] = proof["flaky"].get(node, 0) + 1
                if len(proof["failure_tails"]) < _NAMED_TAILS:
                    proof["failure_tails"].append({"run": number, "exit": done.returncode, "tail": _tail(done.output)})
        finally:
            burner_stop(procs)
        proof["failures"] = len(proof["failed_runs"])
        if proof["failures"]:
            proof["state"] = "vacuous" if vacuous_runs == proof["failures"] else "failed"
            proof["detail"] = f"{proof['failures']} of {runs} stress run(s) red"
    proof["unit"] = unit_report

    # Phase 2: the CI shape, without the optional tools, not under load.
    ci = proof["ci_shape"]
    integ_files = [f for f in files if counts[True][f]]
    if not integ_files:
        ci.update(state="skipped", reason="no integration-marked test among the selected files")
        return finish()
    shadow_env = dict(run_env)
    shadow_env.update(ci_env)
    new_path, where = stripped_path(shadow_env.get("PATH", ""), tuple(strip), workdir / "shadow")
    shadow_env["PATH"] = new_path
    for tool in strip:
        shadow_env.pop(f"NX_{tool.upper().replace('-', '_')}_BIN", None)
    ci.update(state="ran", reason="", stripped=where, files=integ_files, collected=sum(counts[True][f] for f in integ_files), problems=[])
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
    if proof.get("state") != "passed":
        return f"state {proof.get('state')!r}: the stress run did not pass"
    if proof.get("tree") != tree_sha:
        return f"it ran on tree {str(proof.get('tree'))[:12]}, the tip's tree is {tree_sha[:12]}"
    if proof.get("tree_dirty") is not False:
        return "the checkout it ran on was not clean (tree_dirty is not false): commit first, then run"
    if not isinstance(proof.get("runs"), int) or proof["runs"] < DEFAULT_RUNS:
        return f"it made {proof.get('runs')!r} runs, the floor is {DEFAULT_RUNS}"
    if not isinstance(proof.get("burners"), int) or proof["burners"] < DEFAULT_BURNERS:
        return f"it ran under {proof.get('burners')!r} busy-loop burners, the floor is {DEFAULT_BURNERS}"
    if proof.get("fence") != FENCE_MODE:
        return f"its signal fence was {proof.get('fence')!r}, the leg asks for {FENCE_MODE!r}"
    if proof.get("failures") != 0:
        return f"it records {proof.get('failures')!r} failure(s)"
    covered = proof.get("files")
    missing = [f for f in files if not isinstance(covered, list) or f not in covered]
    if missing:
        return f"it does not cover {len(missing)} of the {len(files)} changed test file(s) (first: {missing[0]})"
    ci = proof.get("ci_shape")
    if not isinstance(ci, dict) or ci.get("state") not in ("passed", "skipped"):
        return f"its CI-shape pass is {ci.get('state') if isinstance(ci, dict) else None!r}"
    return None


# ── the command line ────────────────────────────────────────────────────────

def _env_pair(text: str) -> tuple[str, str]:
    key, sep, value = text.partition("=")
    if not sep or not key:
        raise argparse.ArgumentTypeError("--ci-env takes KEY=VALUE")
    return key, value


def main(argv: list[str] | None = None, *, runner: Runner | None = None, burners: Burners | None = None, platform: str | None = None,
         stdout=None) -> int:
    out = stdout or sys.stdout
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
                        help="an environment variable for the CI-shape pass only (repeatable), e.g. one CI's job sets")
    parser.add_argument("--proof", type=Path, default=Path("stress.json"), help="where to write the proof (default stress.json)")
    parser.add_argument("--workdir", type=Path, default=None, help="a directory for JUnit files and PATH shadows (default: a temp dir, removed)")
    parser.add_argument("--run-timeout", type=int, default=DEFAULT_RUN_TIMEOUT_S, help="seconds one pytest run may take (default 1800)")
    parser.add_argument("--allow-non-linux", action="store_true", help="run on a host that is not Linux (a rehearsal: the signal fence is Linux-only)")
    args = parser.parse_args(argv)
    here = platform if platform is not None else sys.platform
    if here != "linux" and not args.allow_non_linux:
        print(f"stress_new_tests: this host is {here}, not Linux. The signal fence (tests/_signal_fence.py) reads /proc and is Linux-only, "
              "and the stress run exists to meet it. Run it on a lab host: lab-remote -c lab-4c8g --fetch stress.json -- uv run python "
              "scripts/stress_new_tests.py ...  (--allow-non-linux for a rehearsal)", file=out)
        return 2
    if args.runs < 1 or args.burners < 0:
        parser.error("--runs must be at least 1 and --burners at least 0")
    own_workdir = args.workdir is None
    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="stress-new-tests."))
    previous = signal.signal(signal.SIGTERM, lambda _s, _f: sys.exit(143))      # so the burners are stopped when the run is told to end
    try:
        proof = run_stress(
            args.repo, args.base, args.tip, runs=args.runs, burners=args.burners, workers=args.workers,
            strip=tuple(args.strip_tool or DEFAULT_STRIP), ci_env=dict(args.ci_env), runner=runner or make_runner(args.run_timeout),
            workdir=workdir, burner_start=(burners or RealBurners).start, burner_stop=(burners or RealBurners).stop, env=os.environ,
            proof_path=args.proof, log=lambda line: print(line, file=out, flush=True))
    except StressError as exc:
        print(f"stress_new_tests: {exc}", file=out)
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)
        if own_workdir:
            shutil.rmtree(workdir, ignore_errors=True)
    tmp = args.proof.with_name(args.proof.name + ".tmp")
    tmp.write_text(json.dumps(proof, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, args.proof)
    per_file = ", ".join(f"{f} {s['passed']}p/{s['failed']}f/{s['skipped']}s" for f, s in proof["per_file"].items())
    print(f"stress_new_tests: {proof['state']}: {len(proof['files'])} file(s), {proof['runs']} run(s), {proof['failures']} failure(s), "
          f"tree {proof['tree'][:12]}{' (dirty)' if proof['tree_dirty'] else ''}; {per_file}", file=out)
    if proof["detail"]:
        print(f"stress_new_tests: {proof['detail']}", file=out)
    for node, n in sorted(proof["flaky"].items()):
        print(f"  failed {n}x: {node}", file=out)
    print(f"stress_new_tests: proof written to {args.proof}", file=out)
    return 0 if proof["state"] in ("passed", "empty") else 1


if __name__ == "__main__":
    sys.exit(main())
