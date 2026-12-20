#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the census and lint meta-tests a diff can turn red, before the push.

A meta-test checks the repo's shape rather than a behaviour: it scans files
(every module under src/nexus, every test, every doc) and fails on a new one
that breaks a rule. 42% of develop's failed CI runs from 10-19 to 11-17 failed
only on these (T2 nexus/observability-lookback-2026-11-17, item 1), mostly
because the whole lint bucket is a lab run that a push skipped. This script
picks the few a diff reaches and runs them in seconds.

The meta-tests (``known``):

* every test file under tests/ that carries ``pytest.mark.lint`` or
  ``pytest.mark.census`` (a census that stays in the default loop);
* the engine's Java tests that walk source trees (``Files.walk``, ``list``,
  ``find`` or ``newDirectoryStream``), except ``*IntegrationTest``.

Each Python meta-test's surface is derived, never declared: ``build`` runs
each test file in its own pytest process under ``tests/_surface_trace.py``
and writes what it read to ``tests/meta_surfaces.json.gz``, with a hash of the
file and the tests/ modules it imports. A conftest above a test is not in that hash (an edit to one
would stale every test below it until the next build); it is a per-diff dependency instead: a diff that
names a conftest selects every meta-test below it, and so does one that names a module the conftest
imports or lists in ``pytest_plugins``, and so does one that deletes or moves it away (matched against the paths a
conftest could sit at, not the files on disk). The cost: a read or import a conftest gains after the manifest
build is missing from the surfaces until the next ``build``, and the release's per-release rebuild (release
skill, Step 11d) bounds that. A changed path
selects a test when the test opened or statted it, listed its directory and the
path was added or deleted (for a new directory, its first ancestor that exists
at the base), ran a subprocess
that enumerates a subtree holding it, or imports it directly (a ``src/nexus``
or ``tests`` module). A test runs whatever the diff when the manifest does not
hold it, that hash changed since the build, its traced run failed or skipped,
the trace recorded no read, or it ran a subprocess whose reads the trace
cannot see and declared no ``META_SCANS`` (the roots those subprocesses read).
Every such test is listed by reason, so a new meta-test cannot fall out unseen. A Java meta-test's surface is ``service/src/``.

Usage::

    scripts/meta_tests.py select --base origin/develop      # what would run, and why
    scripts/meta_tests.py run --base origin/develop         # run the Python ones
    scripts/meta_tests.py build                             # rewrite the manifest (a lab run)
    scripts/meta_tests.py staleness [--json]                # manifest age and the run-all count (report mode)
"""
from __future__ import annotations

import argparse
import ast
import gzip
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import warnings
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

#: Gzipped: a binary file, so the repo-wide text censuses it records (route names, retired
#: library names, paths) do not read their own findings back out of it, and a tenth the size.
MANIFEST = "tests/meta_surfaces.json.gz"
MARKS = ("lint", "census")
JAVA_TEST_ROOT = "service/src/test/java"
JAVA_WALK = re.compile(r"Files\.(walk|list|find|newDirectoryStream)\(")
JAVA_SURFACE = "service/src/"
#: The two invocations, as the shell lines they are (files follow). The meta-tests in a selected
#: file only: a file may hold behaviour tests beside its census. ``not class_a``: a class-A check in report mode (RDR-258
#: Phase 1) does not refuse here where it no longer fails develop; CI's advisory test-class-a-report job lists it, and
#: ``uv run pytest -m class_a`` runs it by hand.
META_RUN = "uv run pytest -q -rfEs -p no:randomly --color=no -o addopts= -m '(lint or census) and not class_a and not integration and not slow'"
#: The tracing run keeps class_a tests in: a class-A check in report mode is deselected from META_RUN, but its surface
#: must still be recorded, or selection never picks its file for a diff that reaches what it scans (the manifest then
#: shows a test as complete that never ran its repo scan; nexus-zzbtl.3). A report-mode check that fails when traced
#: makes its file's trace incomplete, so the file runs whatever the diff.
TRACE_RUN = META_RUN.replace(" and not class_a", "")
#: Meta-tests read files; none needs the engine, so no gate jar is built or checked for them, and
#: no suite lease is taken (tests/conftest.py takes one only for a substrate that boots the engine).
#: NX_WIRE_PAIRING_MODE=report (RDR-258 Phase 2, nexus-2jomg.3): this is the pre-push sweep of a develop push, so the wire-pairing
#: lint reports a finding there as the push gate does, and does not fail. Every other caller of that lint (a hand run, the release
#: PR into main) leaves it unset and blocks.
ENV = {"NX_TEST_T2_SUBSTRATE": "none", "NX_WIRE_PAIRING_MODE": "report"}
#: What a green run of this script does not cover, printed at the end of every run.
NOT_COVERED = (
    "not covered here: the rest of the -m lint bucket (develop CI runs it; push-train rule 1 no longer asks for it by"
    " hand, Sam 2026-11-23), census-style tests that carry neither mark, and the Java source walkers (printed above"
    " when selected)"
)


#: Manifest staleness (nexus-zzbtl.3), a report-mode check owned by release. The incident it answers: the manifest
#: went unbuilt from 2026-11-18 for four weeks and selection degraded to run-all for 267 tests, so a push ran far
#: more meta-tests than its diff reached and nobody saw why. It never fails a run. Alarm lines (RDR-258 rule (h)):
#: more than this many tests falling to run-all (for any reason; the line splits stale from by-design), or a
#: manifest older than this many days. Only Sam's alarm
#: lines move; promotion out of report mode is a later owner decision.
STALE_RUN_ALL_LINE = 30
STALE_AGE_DAYS_LINE = 14
STALENESS_OWNER = "release"
#: A ``built_at`` this many days ahead of the clock is not a build time.
FUTURE_SKEW_DAYS = 1


def trace_version(repo: Path) -> str:
    """A hash of everything that decides what a trace records: the tracing command, its environment and the
    tracer module. ``build`` stamps it into the manifest; a manifest whose stamp differs was traced by another
    recipe, so every entry is stale (a recipe change moves surfaces without moving any test file's hash)."""
    h = hashlib.sha256()
    h.update(TRACE_RUN.encode() + b"\0")
    h.update(json.dumps(ENV, sort_keys=True).encode() + b"\0")
    tracer = repo / "tests/_surface_trace.py"
    h.update(sha256(tracer).encode() if tracer.is_file() else b"absent")
    return h.hexdigest()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def git_names(repo: Path, *args: str) -> set[str]:
    """Paths from a git listing run with -z: a name may hold spaces, and -z leaves it unquoted."""
    return {n for n in git(repo, *args, "-z").split("\0") if n}


#: Per-test lists of paths, inverted on disk: path -> id of the set of tests that read it.
_INVERTED = ("opened", "statted", "listed")


def load_manifest(path: Path) -> dict:
    """The manifest as {"tests": {test: {"sha256", "opened", "statted", "listed", "prefixes", ...}}}."""
    disk = json.loads(gzip.decompress(path.read_bytes()))
    names = disk["names"]
    tests = {n: {**disk["tests"][n], **{k: [] for k in _INVERTED}} for n in names}
    for kind in _INVERTED:
        for p, sid in disk[kind].items():
            for i in disk["sets"][sid]:
                tests[names[i]][kind].append(p)
    for entry in tests.values():
        for kind in _INVERTED:
            entry[kind].sort()
    return {**{k: v for k, v in disk.items() if k not in ("names", "sets", "tests", *_INVERTED)}, "tests": tests}


def write_manifest(path: Path, manifest: dict) -> None:
    """Deterministic bytes (no name or mtime in the gzip header). Most paths are read by one of a
    few hundred groups of tests, so each path names its group's id instead of the tests."""
    tests = manifest["tests"]
    names = sorted(tests)
    index = {n: i for i, n in enumerate(names)}
    sets: dict[tuple[int, ...], int] = {}
    disk: dict = {k: v for k, v in manifest.items() if k != "tests"}
    disk["names"] = names
    disk["tests"] = {n: {k: v for k, v in e.items() if k not in _INVERTED} for n, e in tests.items()}
    for kind in _INVERTED:
        readers: dict[str, list[int]] = {}
        for n in names:
            for p in tests[n].get(kind, ()):
                readers.setdefault(p, []).append(index[n])
        disk[kind] = {p: sets.setdefault(tuple(v), len(sets)) for p, v in sorted(readers.items())}
    disk["sets"] = [list(s) for s, _ in sorted(sets.items(), key=lambda kv: kv[1])]
    raw = json.dumps(disk, separators=(",", ":"), sort_keys=True).encode()
    path.write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ── discovery ────────────────────────────────────────────────────────────────


def _marks_in(tree: ast.AST) -> set[str]:
    """The pytest marks among MARKS this module applies anywhere (pytest.mark.X)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr in MARKS
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "mark"
        ):
            found.add(node.attr)
    return found


def python_meta_tests(repo: Path) -> dict[str, set[str]]:
    """Test file -> its kinds ('lint', 'census')."""
    out: dict[str, set[str]] = {}
    for path in sorted((repo / "tests").rglob("*.py")):
        rel = path.relative_to(repo).as_posix()
        if "__pycache__" in rel or not (path.name.startswith("test_") or path.name.endswith("_test.py")):
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        if not any(f"mark.{m}" in text for m in MARKS):
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                marks = _marks_in(ast.parse(text, filename=rel))
        except (SyntaxError, UnicodeDecodeError):
            continue
        if marks:
            out[rel] = marks
    return out


def java_meta_tests(repo: Path) -> list[str]:
    out = []
    root = repo / JAVA_TEST_ROOT
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*Test.java")):
        if path.name.endswith("IntegrationTest.java"):
            continue
        if JAVA_WALK.search(path.read_text(errors="replace")):
            out.append(path.relative_to(repo).as_posix())
    return out


def declared_scans(repo: Path, test: str) -> list[str]:
    """``META_SCANS``, a module-level tuple of repo paths a test file may declare: the roots it reads
    that the trace cannot see, through a subprocess or through the import system (a module loaded by
    importlib or a sys.path insert). A declared root counts as a subtree the test enumerates."""
    try:
        tree = ast.parse((repo / test).read_text())
    except (SyntaxError, UnicodeDecodeError, FileNotFoundError):
        return []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(x, ast.Name) and x.id == "META_SCANS" for x in targets) and node.value is not None:
                return sorted(c.value.rstrip("/") for c in ast.walk(node.value)
                              if isinstance(c, ast.Constant) and isinstance(c.value, str))
    return []


# ── imports (the half of a surface the trace leaves out) ────────────────────


ImportsMemo = dict[tuple[str, str], set[str]]


def module_files(repo: Path, test: str, memo: ImportsMemo | None = None) -> set[str]:
    """Repo files the test file imports directly: src/nexus, tests and bare scripts/ or tests/
    modules, with package __init__s. *memo* ((repo, file) -> result) is for a caller that reads one tree
    state many times, as a selection does: a result in it is not recomputed, and must not be mutated.
    The repo is in the key, so one memo can serve two checkouts that share a relative path."""
    key = (str(repo), test)
    if memo is not None and key in memo:
        return memo[key]
    found = _module_files(repo, test)
    if memo is not None:
        memo[key] = found
    return found


def _plugin_modules(tree: ast.AST) -> set[str]:
    """The module names a file lists in ``pytest_plugins``: the strings of ``pytest_plugins = [...]`` and of
    ``pytest_plugins.insert(i, "...")`` / ``.append`` / ``.extend``. pytest imports them by name, so no import
    statement names them; each is a dependency of every test below the conftest that lists it."""
    out: set[str] = set()

    def strings(node: ast.AST | None) -> None:
        if node is not None:
            out.update(c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str))

    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "pytest_plugins" for t in targets):
                strings(node.value)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in ("insert", "append", "extend")
              and isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest_plugins"):
            for arg in node.args:
                strings(arg)
    return out


def _module_files(repo: Path, test: str) -> set[str]:
    try:
        tree = ast.parse((repo / test).read_text())
    except (SyntaxError, UnicodeDecodeError, FileNotFoundError):
        return set()
    names: set[str] = set()
    relative: set[str] = set()
    names.update(_plugin_modules(tree))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level > 0:
            # Relative: from the package directory, `level` dots up.
            pkg = (repo / test).parent
            for _ in range(node.level - 1):
                pkg = pkg.parent
            for a in node.names:
                parts = [*(node.module.split(".") if node.module else []), a.name]
                for i in range(1, len(parts) + 1):
                    stem = pkg.joinpath(*parts[:i])
                    for cand in (stem.with_suffix(".py"), stem / "__init__.py"):
                        if cand.is_file() and cand.resolve().is_relative_to(repo.resolve()):
                            relative.add(cand.relative_to(repo).as_posix())
    # A bare name may resolve through scripts/ (pyproject pythonpath), the test's own directory
    # or tests/.
    bare_roots = [repo / "scripts", (repo / test).parent, repo / "tests"]
    out: set[str] = set(relative)
    for name in names:
        top = name.split(".", 1)[0]
        if top == "nexus":
            bases = [repo / "src"]
        elif top == "tests":
            bases = [repo]
        else:
            bases = bare_roots
        parts = name.split(".")
        # Every root that holds the name: which one pytest picks depends on the import mode and
        # the directory, and taking all of them can only over-select.
        for base in bases:
            for i in range(1, len(parts) + 1):
                stem = base.joinpath(*parts[:i])
                for cand in (stem.with_suffix(".py"), stem / "__init__.py"):
                    # A pytest_plugins string can be an absolute path: a file outside the repo is no dependency.
                    if cand.is_file() and cand.resolve().is_relative_to(repo.resolve()):
                        out.add(cand.relative_to(repo).as_posix())
    return out


def tests_closure(repo: Path, test: str, memo: ImportsMemo | None = None) -> list[str]:
    """The test file and every tests/ module it imports transitively: what can change its scan while the
    file itself stays put, and what the surface hash covers. A conftest is not here, whether it sits above the
    test or the test imports it (``from tests.conftest import ...``), and neither is anything only a conftest
    pulls in (its ``pytest_plugins`` modules): conftests are per-diff dependencies (``conftest_chain``), so
    an edit to one stales nothing."""
    seen: set[str] = set()
    todo = [test]
    while todo:
        cur = todo.pop()
        if cur in seen:
            continue
        seen.add(cur)
        todo.extend(m for m in module_files(repo, cur, memo)
                    if m.startswith("tests/") and m not in seen and m.rsplit("/", 1)[-1] != "conftest.py")
    return sorted(seen)


def conftest_chain(test: str) -> list[str]:
    """Every path a conftest.py could sit at for the test, from tests/ down to the test's directory, whether or
    not the file exists. A diff that deletes or moves one names a path that is not in the tree, so a diff is
    matched against this chain and never against the files on disk."""
    parts = test.split("/")[:-1]
    return ["/".join([*parts[:i], "conftest.py"]) for i in range(1, len(parts) + 1)]


def conftests_above(repo: Path, test: str) -> list[str]:
    """The conftest.py files that exist from tests/ down to the test's directory: the ones whose imports are
    read. Kept out of the surface hash: an edit to one staled every meta-test below it, against the manifest's
    build time and not the push base, until someone rebuilt (74996a32de staled 269). ``select`` treats them as
    per-diff dependencies instead (matching ``changed`` against ``conftest_chain``)."""
    return [c for c in conftest_chain(test) if (repo / c).is_file()]


def surface_hash(repo: Path, test: str, memo: ImportsMemo | None = None) -> str:
    h = hashlib.sha256()
    for rel in tests_closure(repo, test, memo):
        h.update(rel.encode() + b"\0")
        h.update(sha256(repo / rel).encode() + b"\0")
    return h.hexdigest()


# ── selection ────────────────────────────────────────────────────────────────


@dataclass
class Selection:
    known: dict[str, set[str]]
    java_known: list[str]
    selected: dict[str, str] = field(default_factory=dict)  # test file -> reason
    always: dict[str, str] = field(default_factory=dict)  # test file -> why it runs whatever the diff
    #: The subset of ``always`` the manifest's age caused: not in it, or its hash moved since the build.
    #: A rebuild clears these; the rest (an incomplete trace, an opaque subprocess) run whatever the diff by design.
    stale: set[str] = field(default_factory=set)
    java: dict[str, str] = field(default_factory=dict)
    changed: list[str] = field(default_factory=list)


def changed_paths(repo: Path, base: str) -> list[str]:
    names = git_names(repo, "diff", "--no-renames", "--name-only", f"{base}...HEAD")
    names |= git_names(repo, "diff", "--no-renames", "--name-only", "HEAD")
    names |= git_names(repo, "ls-files", "--others", "--exclude-standard")
    return sorted(names)


@dataclass
class BaseTree:
    """What existed at the base: a changed path absent here was added; one absent from the
    worktree now was deleted. Only those two change a directory's listing."""
    dirs: set[str]
    files: set[str]
    #: Paths that exist now; None reads the worktree. A replay of a past push sets it.
    now: set[str] | None = None

    def added_or_deleted(self, repo: Path, path: str) -> str | None:
        exists = (repo / path).exists() if self.now is None else path in self.now
        if path not in self.files:
            return "gaining" if exists else None
        return None if exists else "losing"

    def dir_exists_now(self, repo: Path, d: str) -> bool:
        if self.now is None:
            return (repo / d).is_dir() if d else True
        return d == "" or any(p.startswith(d + "/") for p in self.now)


def base_tree(repo: Path, base: str) -> BaseTree:
    try:
        at = git(repo, "merge-base", base, "HEAD").strip()
    except subprocess.CalledProcessError:
        at = base
    files = git_names(repo, "ls-tree", "-r", "--name-only", at)
    dirs = {""} | {d for f in files for d in _ancestors(f)}
    return BaseTree(dirs=dirs, files=files)


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")[:-1]
    return ["/".join(parts[:i]) for i in range(len(parts), -1, -1)]


def _listed_hit(path: str, listed: set[str], existing: set[str]) -> bool:
    for anc in _ancestors(path):
        if anc in existing:
            return anc in listed
    return "" in listed


def _prefix_hit(path: str, prefixes: list[str]) -> bool:
    return any(p == "" or path == p or path.startswith(p + "/") for p in prefixes)


def select(repo: Path, changed: list[str], base: str, manifest: dict | None = None,
           tree: BaseTree | None = None, imports_memo: ImportsMemo | None = None) -> Selection:
    """*imports_memo* is ``module_files``' memo: one is made per call (every test file's imports are read once, not
    once per test whose closure holds it); a caller that selects several times over one unchanged tree may pass one in."""
    memo = {} if imports_memo is None else imports_memo
    if manifest is None:
        mpath = repo / MANIFEST
        manifest = load_manifest(mpath) if mpath.is_file() else {}
    surfaces: dict = (manifest or {}).get("tests", {})
    known = python_meta_tests(repo)
    sel = Selection(known=known, java_known=java_meta_tests(repo), changed=changed)
    existing = tree or (base_tree(repo, base) if changed else BaseTree(dirs={""}, files=set()))
    recipe_moved = bool(surfaces) and manifest.get("trace_version") != trace_version(repo)

    for test in known:
        entry = surfaces.get(test)
        path = repo / test
        if entry is not None and recipe_moved:
            sel.always[test] = ("the trace recipe (tracing command, environment or tests/_surface_trace.py) changed"
                                " since the manifest was built: surfaces may have moved")
            sel.stale.add(test)
            continue
        if entry is None:
            sel.always[test] = "not in the manifest (new since the build): surface unknown"
            sel.stale.add(test)
            continue
        if not path.is_file() or entry.get("sha256") != surface_hash(repo, test, memo):
            sel.always[test] = ("it or a tests/ module it imports changed since the manifest"
                                " was built: surface may have moved")
            sel.stale.add(test)
            continue
        if entry.get("incomplete"):
            sel.always[test] = "its traced run did not complete cleanly: " + entry["incomplete"]
            continue
        declared = declared_scans(repo, test)
        if entry.get("opaque") and not declared:
            sel.always[test] = "runs a subprocess whose reads the trace cannot see: " + entry["opaque"][0]
            continue
        if declared:
            entry = {**entry, "prefixes": [*entry.get("prefixes", ()), *declared]}
        if not any(entry.get(k) for k in ("opened", "statted", "listed", "prefixes")):
            sel.always[test] = "the trace recorded no read (a cached or shared scan?): surface unknown"
            continue
        # Imports of the test file and of the tests/ helpers and conftests it pulls in (a conftest's
        # imports include the modules it lists in pytest_plugins).
        conftests = conftests_above(repo, test)
        imports = set().union(*(module_files(repo, m, memo) for m in [*tests_closure(repo, test, memo), *conftests]))
        edited = next((c for c in conftest_chain(test) if c in changed), None)  # a deleted or moved one is in the diff, not the tree
        if edited:
            sel.selected[test] = f"a conftest above it changed: {edited}"
            continue
        hit = _hit(test, entry, changed, existing, imports, repo)
        if hit:
            sel.selected[test] = hit
    if any(p.startswith(JAVA_SURFACE) for p in changed):
        first = next(p for p in changed if p.startswith(JAVA_SURFACE))
        for test in sel.java_known:
            sel.java[test] = f"walks the engine source tree; {first} changed"
    return sel


def _hit(test: str, entry: dict, changed: list[str], existing: BaseTree, imports: set[str], repo: Path) -> str | None:
    opened = set(entry.get("opened", ())) | set(entry.get("statted", ()))
    listed = set(entry.get("listed", ()))
    prefixes = list(entry.get("prefixes", ()))
    for p in changed:
        if p == test:
            return "the test file itself changed"
        if p in opened:
            return f"reads {p}"
        if p in imports:
            return f"imports {p}"
        if _prefix_hit(p, prefixes):
            return f"enumerates a subtree holding {p}"
        # A listing changes only when an entry comes or goes; an edit to a file the test only
        # listed does not reach it (an edit to a file it read is caught above).
        change = existing.added_or_deleted(repo, p)
        if change == "gaining" and _listed_hit(p, listed, existing.dirs):
            return f"lists the directory gaining {p}"
        if change == "losing":
            # The parent loses the entry; a directory the deletion empties vanishes from its own parent.
            for anc in _ancestors(p):
                if anc in listed:
                    return f"lists the directory losing {p}"
                if existing.dir_exists_now(repo, anc):
                    break
    return None


def java_class(test: str) -> str:
    return Path(test).stem


def report(sel: Selection, out=None) -> None:
    out = out or sys.stdout
    kinds = [k for v in sel.known.values() for k in v]
    print(
        f"meta-tests known: {len(sel.known)} Python ({kinds.count('lint')} lint, {kinds.count('census')} census),"
        f" {len(sel.java_known)} Java; changed paths: {len(sel.changed)}",
        file=out,
    )
    print(f"selected by the diff: {len(sel.selected)}", file=out)
    for test, why in sorted(sel.selected.items()):
        print(f"  {test}: {why}", file=out)
    print(f"run whatever the diff: {len(sel.always)}", file=out)
    for test, why in sorted(sel.always.items()):
        print(f"  {test}: {why}", file=out)
    if sel.java:
        print(f"Java meta-tests selected: {len(sel.java)} (a heavy engine run; see the command below)", file=out)


def java_command(sel: Selection) -> str | None:
    if not sel.java:
        return None
    classes = ",".join(sorted(java_class(t) for t in sel.java))
    return (
        "scripts/mvnw-leased.sh --lab-run lab-m -q test -Dnexus.ddl.suite=main"
        " -Dsurefire.failIfNoSpecifiedTests=false -Dsurefire.skipAfterFailureCount=5"
        f" -Dtest.excluded.groups=integration,measurement -Dtest={shlex.quote(classes)}"
    )


# ── staleness (report mode) ─────────────────────────────────────────────────


def built_at_now() -> str:
    """The build stamp: when the manifest was written, as an aware ISO-8601 UTC time."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass(frozen=True)
class Staleness:
    """How far the manifest has fallen behind: its age and the tests selection runs whatever the diff."""
    built_from: str | None
    built_at: datetime | None
    age_days: float | None  # None: no manifest, or no way to date it
    known: int
    run_all_tests: dict[str, str]  # test file -> why it runs whatever the diff
    stale_tests: frozenset[str]  # the part of run_all_tests a rebuild would clear
    over_run_all: bool
    over_age: bool

    @property
    def run_all(self) -> int:
        return len(self.run_all_tests)

    @property
    def stale(self) -> int:
        return len(self.stale_tests)

    @property
    def alarm(self) -> bool:
        return self.over_run_all or self.over_age

    def line(self) -> str:
        """The one report line. Names the count of tests falling to run-all and the manifest age."""
        if self.age_days is None:
            age = "built at an unknown time (no manifest, or no build date to read)"
        else:
            age = f"built {self.built_at:%Y-%m-%d} ({self.age_days:.1f} days ago"
            age += f", from {self.built_from[:10]})" if self.built_from else ")"
        head = f"meta-surfaces staleness (report mode, owner {STALENESS_OWNER}): "
        body = f"manifest {age}; {self.run_all} of {self.known} meta-tests fall to run-all"
        body += f" ({self.stale} stale or missing from the manifest, {self.run_all - self.stale} by design)"
        lines = f"alarm lines: more than {STALE_RUN_ALL_LINE} tests or {STALE_AGE_DAYS_LINE} days"
        if not self.alarm:
            return f"{head}{body}; {lines}; ok"
        why = []
        if self.over_run_all:
            why.append(f"{self.run_all} tests fall to run-all")
        if self.over_age:
            why.append("age unknown" if self.age_days is None else f"{self.age_days:.1f} days old")
        return (f"{head}{body}; {lines}; ALARM ({', '.join(why)}): rebuild with"
                " `scripts/meta_tests.py build` on a lab host (a report, it does not fail the run)")

    def as_json(self) -> dict:
        return {
            "built_from": self.built_from,
            "built_at": self.built_at.isoformat() if self.built_at else None,
            "age_days": self.age_days,
            "known": self.known,
            "run_all": self.run_all,
            "stale": self.stale,
            "run_all_tests": self.run_all_tests,
            "over_run_all": self.over_run_all,
            "over_age": self.over_age,
            "alarm": self.alarm,
            "alarm_lines": {"run_all": STALE_RUN_ALL_LINE, "age_days": STALE_AGE_DAYS_LINE},
            "owner": STALENESS_OWNER,
            "mode": "report",
            "line": self.line(),
        }


def _built_at(repo: Path, manifest: dict) -> datetime | None:
    """When the manifest was built: its own ``built_at`` stamp; else (a manifest older than the
    stamp) the commit date of the commit it was built from; else the date of the last commit that
    touched the manifest file (a build on a lab copy records a sha the repo may never hold)."""
    raw = manifest.get("built_at")
    for args in (("show", "-s", "--format=%cI", manifest.get("built_from") or ""),
                 ("log", "-1", "--format=%cI", "--", MANIFEST)):
        if raw:
            break
        if args[-1] == "":
            continue
        try:
            raw = git(repo, *args).strip()
        except subprocess.CalledProcessError:
            raw = ""
    try:
        when = datetime.fromisoformat(raw or "")
    except (ValueError, TypeError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _aware(when: datetime) -> datetime:
    """A naive timestamp is UTC: comparing it with the aware ones the module holds raises TypeError."""
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def staleness(repo: Path, manifest: dict | None = None, now: datetime | None = None,
              sel: Selection | None = None) -> Staleness:
    """Manifest age and the tests that fall to run-all, against the alarm lines. The run-all alarm counts every
    test selection runs whatever the diff; the report splits those the manifest's age caused (stale hash, absent,
    or another trace recipe) from those that run by design (an incomplete trace, a subprocess the trace cannot
    see). ``sel`` is a Selection the caller already computed over this manifest (an empty diff reaches no
    test, so ``sel.always`` is what runs whatever the diff regardless); without it one is computed. Public so the
    stage-0 runner (nexus-zzbtl.1) prints it. ``now`` is injectable; the age is None for a missing
    manifest or one that cannot be dated, which counts as over the age line."""
    if manifest is None:
        mpath = repo / MANIFEST
        manifest = load_manifest(mpath) if mpath.is_file() else {}
    now = _aware(now) if now else datetime.now(timezone.utc)
    if sel is None:
        # An empty diff reaches no test, so what remains in ``always`` is every test that runs whatever the diff.
        sel = select(repo, [], "", manifest)
    built_at = _built_at(repo, manifest) if manifest else None
    if built_at is not None and built_at > now + timedelta(days=FUTURE_SKEW_DAYS):
        built_at = None  # a stamp from the future (a skewed clock, a wrong value) dates nothing
    age = max((now - built_at).total_seconds() / 86400, 0.0) if built_at else None
    return Staleness(
        built_from=manifest.get("built_from"),
        built_at=built_at,
        age_days=age,
        known=len(sel.known),
        run_all_tests=dict(sel.always),
        stale_tests=frozenset(sel.stale),
        over_run_all=len(sel.always) > STALE_RUN_ALL_LINE,
        over_age=age is None or age > STALE_AGE_DAYS_LINE,
    )


def cmd_staleness(args: argparse.Namespace) -> int:
    s = staleness(Path(args.repo).resolve(), now=datetime.fromisoformat(args.now) if args.now else None)
    if args.json:
        json.dump(s.as_json(), sys.stdout, indent=1, sort_keys=True)
        print()
    else:
        print(s.line())
    return 0  # report mode: an alarm is printed, never failed on


# ── commands ─────────────────────────────────────────────────────────────────


def cmd_select(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    if args.names_from_stdin:
        data = sys.stdin.read()
        changed = sorted({n.strip("\n") for n in (data.split("\0") if "\0" in data else data.splitlines()) if n.strip()})
    else:
        changed = changed_paths(repo, args.base)
    t0 = time.monotonic()
    sel = select(repo, changed, args.base)
    if args.json:
        json.dump(
            {"selected": sel.selected, "always": sel.always, "java": sel.java, "changed": sel.changed,
             "known": len(sel.known), "java_known": len(sel.java_known),
             # the staleness report over the same selection, so stage 0 prints its alarm without selecting a second time
             "staleness": {"alarm": (st := staleness(repo, sel=sel)).alarm, "line": st.line()}},
            sys.stdout, indent=1, sort_keys=True,
        )
        print()
    else:
        report(sel)
        print(f"selection took {time.monotonic() - t0:.1f}s")
        print(staleness(repo, sel=sel).line())
        cmd = java_command(sel)
        if cmd:
            print(cmd)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    t0 = time.monotonic()
    changed = changed_paths(repo, args.base)
    sel = select(repo, changed, args.base)
    t_select = time.monotonic() - t0
    report(sel)
    picked = sorted(set(sel.selected) | set(sel.always))
    files = [f for f in picked if (repo / f).is_file()]
    print(f"selection took {t_select:.1f}s")
    print(staleness(repo, sel=sel).line())
    rc = 0
    runs = []
    if files:
        runs.append(("meta-tests", [*shlex.split(META_RUN), *args.pytest_args, *files]))
    if not runs:
        print("no Python meta-test selected")
    for label, argv in runs:
        print("$ " + shlex.join(argv), flush=True)
        t1 = time.monotonic()
        code, _passed = _run_streaming(argv, repo, {})
        print(f"{label} ran in {time.monotonic() - t1:.1f}s (exit {code})")
        if code == 5:
            # Every meta-test in the picked files is integration- or slow-marked: nothing to judge here.
            print("no meta-test collected from the picked files (all deselected by -m)")
            code = 0
        rc = rc or code
    cmd = java_command(sel)
    if cmd:
        print("Java meta-tests to run (heavy, not run here; the engine class's full suite also covers them):")
        print(cmd)
    print(NOT_COVERED)
    return rc


def _run_streaming(argv: list[str], repo: Path, extra_env: dict[str, str]) -> tuple[int, set[str]]:
    """Run pytest, echoing its output; also return the node ids its summary reports PASSED."""
    proc = subprocess.Popen(argv, cwd=repo, env={**os.environ, **ENV, **extra_env},
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    passed: set[str] = set()
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        word, _, rest = line.partition(" ")
        if word == "PASSED" and rest.split():
            passed.add(rest.split()[0])
    return proc.wait(), passed


def _trace_one(repo: Path, test: str, out: Path, extra: list[str]) -> tuple[dict, str | None]:
    """Trace one test file in its own pytest process, so a cache or session fixture another file
    warmed cannot hide this file's reads. Returns its reads and, when the run was not clean, why."""
    out.mkdir(parents=True)
    # -p loads the plugin before pytest puts the rootdir on sys.path.
    path = os.pathsep.join(p for p in (str(repo), os.environ.get("PYTHONPATH", "")) if p)
    env = dict(os.environ, **ENV, NX_SURFACE_TRACE_OUT=str(out), PYTHONPATH=path, TMPDIR=str(out.parent))
    argv = [*shlex.split(TRACE_RUN), "-p", "tests._surface_trace", *extra, test]
    proc = subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, errors="replace")
    merged: dict[str, set[str]] = {}
    for frag in out.glob("trace-*.json"):
        for kind, items in json.loads(frag.read_text()).get(test, {}).items():
            merged.setdefault(kind, set()).update(items)
    tail = [ln for ln in proc.stdout.splitlines() if ln.strip()][-1:] or ["no output"]
    why = None
    if proc.returncode != 0:
        failed = [ln for ln in proc.stdout.splitlines() if ln.startswith(("FAILED", "ERROR"))][:1]
        why = f"pytest exit {proc.returncode}: {tail[0][:120]}" + (f"; {failed[0][:200]}" if failed else "")
    elif re.search(r"\b\d+ skipped\b", tail[0]):
        why = f"a skip, so part of it never ran: {tail[0][:160]}"
    return merged, why


def _outside(repo: Path) -> str:
    tmp = os.path.realpath(tempfile.gettempdir())
    root = os.path.realpath(repo)
    return "/tmp" if tmp == root or tmp.startswith(root + os.sep) else tmp


#: Set to 1 to trace on a host that is not Linux (a test of the build itself on a fixture repo, never a manifest to commit).
BUILD_ANY_HOST_ENV = "NX_META_BUILD_ANY_HOST"


def build_host_problem(platform: str = sys.platform, env: dict[str, str] | None = None) -> str | None:
    """Why this host must not build the committed manifest, else None. On macOS Python starts a subprocess with a cwd
    through a /bin/sh trampoline, so every test that runs git reads as an opaque subprocess, and some tests fail or skip
    there: a manifest built on hellmini put 20 tests in run-all where chas puts 2."""
    env = os.environ if env is None else env
    if platform.startswith("linux") or env.get(BUILD_ANY_HOST_ENV) == "1":
        return None
    return (f"refusing to build {MANIFEST} on {platform}: trace on Linux, where CI runs the meta-tests "
            f"(lab-remote --host chas or --host qwent); {BUILD_ANY_HOST_ENV}=1 overrides for a fixture repo")


def build_tree_problem(repo: Path) -> str | None:
    """Why *repo*'s tree must not be traced, else None. The manifest names the commit it was built from, so an untracked
    or modified file (a lab copy carries both) would be traced into it: a class_a lint once failed on a run's own status
    file and put its test in run-all."""
    dirty = [ln for ln in git(repo, "status", "--porcelain", "--untracked-files=normal").splitlines() if ln.strip()]
    if not dirty:
        return None
    shown = "; ".join(ln.strip() for ln in dirty[:5]) + (f"; +{len(dirty) - 5} more" if len(dirty) > 5 else "")
    return (f"refusing to build {MANIFEST} from a tree with {len(dirty)} untracked or modified file(s) ({shown}): "
            "commit or remove them, so the manifest describes the commit it names")


def cmd_build(args: argparse.Namespace) -> int:
    from concurrent.futures import ThreadPoolExecutor

    problem = build_host_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    repo = Path(args.repo).resolve()
    problem = build_tree_problem(repo)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    known = python_meta_tests(repo)
    files = sorted(known)
    jobs = args.jobs or int(os.environ.get("LAB_CPUS") or os.cpu_count() or 2)
    print(f"tracing {len(files)} meta-test files, {jobs} at a time", flush=True)
    t0 = time.monotonic()
    # Outside the repo: a lab copy's TMPDIR is under it, where a whole-repo scan would read the
    # temporary trees of the tests traced beside it.
    scratch = _outside(repo)
    with tempfile.TemporaryDirectory(prefix="meta-surface-", dir=scratch) as out:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = dict(zip(files, pool.map(
                lambda ij: _trace_one(repo, ij[1], Path(out) / str(ij[0]), args.pytest_args), enumerate(files))))
    # A whole-repo scan can read another test's temporary files while the two run side by side
    # (inside a lab copy TMPDIR is under the repo); a file whose trace failed is traced again alone.
    retry = [f for f in files if results[f][1] and not results[f][1].startswith("a skip")]
    for i, test in enumerate(retry):
        with tempfile.TemporaryDirectory(prefix="meta-surface-retry-", dir=scratch) as out:
            again = _trace_one(repo, test, Path(out) / str(i), args.pytest_args)
        if not again[1]:
            print(f"  {test}: clean when traced alone", flush=True)
            results[test] = again
    tests = {}
    for test in files:
        reads, why = results[test]
        entry = {"sha256": surface_hash(repo, test), **compact(reads)}
        entry["opaque"] = sorted({scrub_opaque(repo, o) for o in entry["opaque"]})
        if why:
            entry["incomplete"] = why
        tests[test] = entry
    manifest = {
        "about": "Generated by scripts/meta_tests.py build; do not edit. What each meta-test read, per file.",
        "built_from": git(repo, "rev-parse", "HEAD").strip(),
        "built_at": built_at_now(),
        "trace_version": trace_version(repo),
        "tests": tests,
    }
    write_manifest(repo / MANIFEST, manifest)
    incomplete = sorted(t for t, e in tests.items() if e.get("incomplete"))
    print(f"wrote {MANIFEST}: {len(tests)} meta-tests in {time.monotonic() - t0:.0f}s;"
          f" {len(incomplete)} with an incomplete trace (they run whatever the diff):")
    for test in incomplete:
        print(f"  {test}: {tests[test]['incomplete']}")
    return 0


#: A temporary root, with or without what follows it (a reason string is cut at 200 characters, mid-path).
_TMP_PATH = re.compile(r"/(?:dev/shm|tmp|private/var|var/folders)(?![\w.-])(?:/[^\s'\"]*)?")


def scrub_opaque(repo: Path, text: str) -> str:
    """A reason string without the host it was recorded on: the repo root becomes ``<repo>`` and a
    temporary path ``<tmp>``, so a rebuild on another host or copy does not rewrite the manifest."""
    for root in sorted({str(repo), os.path.realpath(repo)}, key=len, reverse=True):
        text = text.replace(root, "<repo>")
    return _TMP_PATH.sub("<tmp>", text)


def compact(kinds: dict) -> dict[str, list[str]]:
    """One test's traced reads, less what selects nothing more: a path under a recorded
    prefix, a stat of a path it opened."""
    prefixes = sorted(_minimal_prefixes(kinds.get("prefixes", ())))

    def free(p: str) -> bool:
        return not _prefix_hit(p, prefixes)

    listed = sorted(p for p in kinds.get("listed", ()) if free(p))
    opened = sorted(p for p in kinds.get("opened", ()) if free(p))
    statted = sorted(p for p in kinds.get("statted", ()) if free(p) and p not in opened)
    return {"opened": opened, "statted": statted, "listed": listed, "prefixes": prefixes,
            "opaque": sorted(kinds.get("opaque", ()))}


def _minimal_prefixes(prefixes) -> set[str]:
    keep: set[str] = set()
    for p in sorted(set(prefixes), key=len):
        if not _prefix_hit(p, list(keep)):
            keep.add(p)
    return keep


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n", 1)[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("select", "run"):
        p = sub.add_parser(name)
        p.add_argument("--base", default="origin/develop")
        p.add_argument("--repo", default=".")
        if name == "run":
            p.add_argument("pytest_args", nargs="*",
                           help="extra pytest arguments for the meta-test run, e.g. -n 4 inside a lab grant"
                                " (an -n run is heavy on a laptop)")
        if name == "select":
            p.add_argument("--json", action="store_true")
            p.add_argument("--names-from-stdin", action="store_true",
                           help="read the changed paths from stdin instead of git (a replay)")
    b = sub.add_parser("build")
    b.add_argument("--repo", default=".")
    b.add_argument("--jobs", type=int, default=0, help="files traced at once (default: the grant's or host's cores)")
    b.add_argument("pytest_args", nargs="*", help="extra pytest arguments, e.g. -n auto")
    st = sub.add_parser("staleness", help="manifest age and the run-all count against the alarm lines (report mode)")
    st.add_argument("--repo", default=".")
    st.add_argument("--json", action="store_true")
    st.add_argument("--now", help="the clock as an ISO-8601 time, a naive one read as UTC (a replay or a test); default: now")
    args = parser.parse_args(argv)
    return {"select": cmd_select, "run": cmd_run, "build": cmd_build, "staleness": cmd_staleness}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
