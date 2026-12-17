#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pick the test files a change can affect, so a lane runs them in minutes (RDR-258 (f)).

One entry point over three selectors that already exist, plus the two rules they lack::

    pytest -n auto $(scripts/select_affected_tests.py --base origin/develop)
    scripts/select_affected_tests.py --range <before>..<after> --explain
    git diff --name-only A B | scripts/select_affected_tests.py --files-from -

A test file is selected when ANY of these holds (over-selecting is fine, under-selecting is the failure):

1. **Import closure.** It imports a changed ``src/nexus`` module (or a changed script, conexus module or
   tests/ helper) directly or through any chain of imports. The graph is built with ``ast`` over
   ``src/nexus``, ``tests``, ``scripts`` and ``conexus``: ``import``, ``from .. import``, relative imports,
   function-local imports, the parent packages an import executes, and dotted-module strings
   (``patch("nexus.x.y")``, ``-m nexus.x``, ``pytest_plugins``), and ``importlib.import_module`` / ``__import__``
   with a spelled-out name (a literal, a ``+`` of literals, an f-string with no field, a literal ``fromlist``).
   Not followed: a name with a placeholder, one that comes from a variable or constant, a relative name,
   ``importlib.util.find_spec`` and ``runpy``. A test that spawns ``nx`` depends on the
   console-script entry modules in pyproject.toml.
2. **File reads.** It names a changed non-Python file (toml, ledger, doc, workflow yml, fixture, shell script)
   by path, by basename, by a pathlib chain (``ROOT / "docs" / "x.md"``), by a directory literal that holds it
   or by a glob that matches it. Only code counts: a comment or docstring names nothing. A non-test module
   that names the file is treated as changed (so its importers are selected) only when the name is a whole
   string or a joined path the code can open; a file named inside a sentence (an error message) selects the
   test file that says it and nothing more. A glob must pick files by name
   (``docs/*.md``, ``rdr-*.md``); a bare extension glob (``*.py``) counts only in a test that walks the tree
   (``rglob``, ``**``), which is a lint over every file of that type; a regex is not a glob.
3. **Meta-tests.** ``scripts/meta_tests.py``'s selection (the lint and census tests the diff reaches), and
   ``scripts/select_docs_reader_tests.py``'s (the tests that read ``docs/``) when a ``docs/`` path changed. A file only
   the meta-tests rule picked is not printed (``Selection.meta_run``): ``scripts/meta_tests.py run --base <ref>`` runs
   it, develop CI's lint job runs every lint-marked test and its shards every census test (pinned in
   tests/scripts/test_select_affected_tests_fanout.py). Not on a docs-only diff: develop CI runs neither then
   (``ci_docs_only``, ci.yml's ``code=false``), so they stay in the list. ``--include-meta-always`` prints them.
4. **Run-everything.** A change to ``tests/conftest.py``, ``pyproject.toml`` or ``uv.lock``, or to a helper that
   a conftest imports (so every test loads it), prints ``tests`` and says why on stderr. A nested conftest
   selects the tests below its directory. This narrows the blunt "any ``tests/_*.py`` selects everything" to the
   helpers a conftest reaches: the rest go by the import closure above, which is exact for imports.
5. **service/.** A change under ``service/`` prints the ``scripts/mvnw-leased.sh`` line for the touched engine
   test classes (stderr) and selects the Python tests and modules that name a ``/v1/...`` wire route the
   changed Java files serve. With no route to derive it says so; the engine classes are the real check.
6. **Censuses.** The RDR-229 census tests run a script over the engine tree in a subprocess, so no import or path
   literal in the test reaches what the script scans. ``CENSUS_TESTS`` maps each to the paths its script reads
   (``service/src/main/java/``, ``service/src/main/resources/``, the script, its helpers, its committed census);
   a changed path under one selects that test, in both tiers.
   ``RENDER_TESTS`` does the same for the two tests that render ``codex/`` (the sources ``build_codex_plugins.py`` reads).

7. **Naming scans.** A test that walks every tracked file and holds an allowed set of engine source files (the
   ``*_no_trigger`` scans: only these classes may name a route, a table or a key) reads the files it scans, not by
   import or by path, so a new file that names the thing fails it with no edit to the test: a Java class, but as
   likely a Python verb, a hook, a doctor row or a deploy file. It is found by shape (``walks_engine_sources`` in
   ``extract_facts``), not by name. A changed path selects it unless the scan skips that path: a ``.md`` file, or a
   directory in the scan's own ``SKIP_DIRS`` (read from the scan's source, never copied here). Selected in both
   tiers and left out of the size the cutoff judges (nexus-kp0xx: develop red on 78a8b679c5).

8. **Manifest readers.** A checker that opens, by name, the files a manifest lists (``tests/plugin-audience.yaml`` and its hook
   modules) is reached by no import or path literal: a changed path the manifest names selects the tests that import the checker
   (``MANIFEST_READERS``), in both tiers, left out of the size the cutoff judges.

9. **Directory and glob readers are left to develop CI under the cap too.** Tests that name a changed path only through a
   directory or a glob are printed only by ``--full-closure``; the cap no longer decides whether they are in (it did: a small
   non-src diff selected more than a larger one, 5264eb0f1e). The src scans (rule 5), the table readers, the engine-booting set
   and every explicit rule are as before.

**Cutoff (Sam 2026-11-23).** When that selection is more than ``DEFAULT_CAP_PCT`` (30%) of the suite's test files,
the direct tier is printed instead and stderr says so: the changed test files, the tests that import a changed
module themselves (one hop, not through a conftest), the tests that name a changed file by path or basename, the
docs readers and the wire-route readers. Left to develop CI, which runs the whole suite after every push: the
transitive importers, the run-everything triggers, the lints that glob a directory and, on a ``service/`` main
change, the engine-booting set. ``--full-closure`` prints the whole closure as before; ``--cap-pct N`` moves the cutoff.

Selected paths go to stdout, one per line; every note goes to stderr, so ``pytest $(...)`` is clean. An empty
stdout means nothing was selected (do not run a bare ``pytest``, which runs everything). The index is cached
per file (path, size, mtime) in ``.pytest_cache/``. pytest's default ``-m`` deselects integration, slow and
lint tests: a selected file runs only its default-marker tests, and the lint tests need the
``scripts/meta_tests.py run`` invocation.

Stdlib only.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
import warnings
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:  # a replay loads this file by path: its siblings must import as when run as a script
    sys.path.insert(0, str(SCRIPTS_DIR))
import select_scan_roots  # noqa: E402
SCAN_ROOTS = ("src/nexus", "tests", "scripts", "conexus")
SKIP_DIRS = {"__pycache__", ".venv", "node_modules", ".git", "output", ".pytest_cache", "fixtures_big"}
CACHE_REL = ".pytest_cache/select_affected_index.json"
CACHE_VERSION = 17
#: Paths whose change selects every test.
RUN_EVERYTHING = ("tests/conftest.py", "pyproject.toml", "uv.lock", "pytest.ini", "tox.ini", "setup.cfg")
#: A single-segment directory literal selects only for these (a bare ``"docs"`` or ``"src"`` is a collection
#: name or a tmp_path subdirectory in too many tests; docs have their own selector).
#: Single-segment directory names a bare string literal may name (``"service"``). ``scripts`` and ``conexus`` are not in it:
#: ``pyproject["project"]["scripts"]`` or a ``"conexus"`` plugin name is not a read of the directory, and with them in, any change
#: under ``scripts/`` or ``conexus/`` selected every test that spelled the word (a codex render edit selected 723 files).
SINGLE_DIRS = {"service", "changelog", ".github", "mcpb", "infra", "third_party"}
#: A change under one of these wakes the docs readers (``select_docs_reader_tests.py``). ``changelog/`` is not one: its
#: readers name it by path, so the file-read rule finds them (a fragment alone woke 49 to 71 docs readers on a src push).
DOCS_TRIGGERS = ("docs/",)
#: A directory a non-test module reads whole, whose change makes that module changed (its importers are selected, in both
#: tiers). Every other directory a helper names stays a plain name (a helper that scans ``docs/`` would seed its whole closure
#: on every docs edit). ``tests/_changelog.py`` reads every fragment, and the doc-pin tests that import it were found only by the
#: ``changelog/`` docs trigger that step 4 took away.
DIR_READER_SEEDS = ("changelog/unreleased/",)
DOCS_FILES = ("README.md", "CHANGELOG.md", "LICENSE", "LICENSING.md")
#: ci.yml's ``changes`` job sets ``code=false`` when EVERY changed path matches one of these arms, first match wins (the ``case``
#: in its "Compute the doc-only predicate" step; tests/scripts/test_select_affected_tests_fanout.py runs that step's arms against
#: this list). With ``code=false`` neither the lint job nor the pytest shards run, so a lint or census file only the meta rule picked
#: would run in no develop job: the list keeps it then.
CI_DOC_ARMS: tuple[tuple[str, bool], ...] = (
    ("docs/*", True), ("web/install.*", False), ("web/*", True), ("conexus/CHANGELOG.md", True),
    ("changelog/unreleased/*/*", False), ("changelog/unreleased/*.md", True), ("*/*", False),
    ("README.md", True), ("CHANGELOG*", True), ("LICENSE*", True), ("*", False),
)


def ci_docs_only(changed: list[str]) -> bool:
    """True when develop CI reads this diff as docs-only (``code=false``): every path matches a doc arm of ``CI_DOC_ARMS``."""
    return bool(changed) and all(next(doc for pat, doc in CI_DOC_ARMS if fnmatch.fnmatchcase(c, pat)) for c in changed)
#: The recorded per-test seconds, for the time estimate.
DURATIONS = ".test_durations.json"
#: CI's wall minutes for a selection of ``m`` recorded minutes: ``a + b * m`` (2.65 + 0.277 * m, so a run goes about 3.6 times
#: faster than its serial time, not 8 times). A fit of develop CI's pytest shards, which run ``-n 4`` on 6 CPUs with the times of
#: .test_durations.json (refreshed dd3161f332, 2026-11-19, from those shards). The fit was handed over as the two constants; the
#: number of runs behind it was not recorded, so treat the second digit as unearned. It is CI's figure, and a lower bound for
#: anything else: a test with no recorded time counts at the suite mean, and the engine substrate, a ``-m`` override or a lab host
#: make a run longer (``LAB_RUN_MULTIPLE``).
CI_WALL_FIT = (2.65, 0.277)
#: What three measured lab-remote runs took against this estimate's wall time, all on chas lab-m with the engine substrate on
#: and ``-n 8`` clamped to 4 workers (2026-12-16): pyrrho's two, with ``-o addopts= -m "not class_a"`` (estimates 10.3 and 13.1 min,
#: actual 42.8 and 28.1 min: 4.15x and 2.14x), and baton's 520 files (base 5591670541, tip f02cd9639b; 23,238 tests; estimate
#: 21.1 min, actual 2645 s = 44.1 min: 2.09x). Three points, one host: a range to be read as a lower bound, not a model. It is
#: not the 124-push replay, which ran the selector and no tests.
LAB_RUN_MULTIPLE = (2.09, 4.15)
LAB_RUNS = 3
#: Tests that scan the engine tree from a subprocess (RDR-229 censuses): the test names its script and its
#: committed census, never the Java or SQL the script walks, so neither the import closure nor the file-read
#: rule reaches them (nexus-bocft). test -> path patterns: a trailing "/" is a directory prefix, anything else
#: an exact file. Taken from each script's own roots; tests/scripts/test_select_affected_tests.py fails when a
#: script names a ``service/`` path or imports a sibling script that no pattern covers.
_CENSUS_OUT = "service/src/test/resources/rdr229/"
CENSUS_TESTS: dict[str, tuple[str, ...]] = {
    "tests/test_rdr229_p31_writer_census.py": (
        "service/src/main/java/",
        "service/src/main/resources/",
        "scripts/rdr229_p31_writer_census.py",
        "scripts/_census_rows.py",
        "scripts/rdr229_p31_move_template_census.py",
        "scripts/changelog_text.py",
        _CENSUS_OUT + "p31-writer-census.tsv",
    ),
    "tests/test_rdr229_p35b_reader_census.py": (
        "service/src/main/resources/",
        "scripts/rdr229_p35b_reader_census.py",
        "scripts/_census_rows.py",
        "scripts/changelog_text.py",
        _CENSUS_OUT + "p35b-reader-census.tsv",
    ),
    "tests/test_rdr229_p35c_java_reader_census.py": (
        "service/src/main/java/",
        "service/src/main/resources/db/rdr229/p31-checks.tsv",
        "scripts/rdr229_p35c_java_reader_census.py",
        "scripts/_census_rows.py",
        _CENSUS_OUT + "p35c-java-reader-census.tsv",
        _CENSUS_OUT + "p35c-java-reader-census-excluded.tsv",
        _CENSUS_OUT + "p35c-java-reader-census-anchors.tsv",
    ),
    # Derived from the committed writer census, so it drifts whenever that one does: the writer census's roots too
    # (a regenerated p31-writer-census.tsv failed it on develop 392ea5e528).
    "tests/test_rdr229_p35c_i8_census.py": (
        "service/src/main/java/",
        "service/src/main/resources/",
        "scripts/rdr229_p35c_i8_census.py",
        "scripts/_census_rows.py",
        _CENSUS_OUT + "p31-writer-census.tsv",
        _CENSUS_OUT + "p35c-i8-stored-label-census.tsv",
    ),
}
#: Tests that render ``codex/`` with ``scripts/build_codex_plugins.py`` and compare or walk the result (nexus-47zbg:
#: develop went red on 9e6ebf8c2e, a ``conexus/resources/agent-shared/`` edit that left ``codex/`` stale). The tests name
#: the builder and ``codex/``, never the source trees it renders, so neither the import closure nor the file-read rule
#: reaches them. Taken from ``build()`` and ``_roles()``: per plugin in ``DESCRIPTIONS`` the files ``git ls-files`` lists
#: under ``skills commands agents resources mcp registry.yaml`` of its marketplace ``source.path`` (``conexus``, ``prose-edit``),
#: ``conexus/launch/_stdio_loop.py``, ``sn/.mcp.json``, the adapters in ``scripts/codex/``, the Claude marketplace and
#: ``pyproject.toml`` (version); ``src/nexus/mcp/`` is the Nexus server tool list the reviewer rule is read from. The
#: rendered ``codex/`` and ``.agents/plugins/marketplace.json`` are what the tests compare against. A sibling of
#: CENSUS_TESTS, not an entry in it: that map's invariant reads each test's census script for ``service/`` paths.
_CODEX_PLUGIN_SOURCES = ("skills/", "commands/", "agents/", "resources/", "mcp/")
RENDER_TESTS: dict[str, tuple[str, ...]] = {
    test: (
        "codex/",
        ".agents/plugins/marketplace.json",
        ".claude-plugin/marketplace.json",
        "scripts/build_codex_plugins.py",
        "scripts/codex/",
        "src/nexus/mcp/",
        "pyproject.toml",
        "conexus/.mcp.json",
        "conexus/registry.yaml",
        "conexus/launch/_stdio_loop.py",
        "prose-edit/registry.yaml",
        "sn/.mcp.json",
        *(f"{plugin}/{sub}" for plugin in ("conexus", "prose-edit") for sub in _CODEX_PLUGIN_SOURCES),
    )
    for test in ("tests/test_codex_residue.py", "tests/test_codex_distribution.py")
}
#: A manifest a checker reads, the checker, and the paths the checker scans whole. ``tests/plugin-audience.yaml`` classifies every
#: hook module, constant and registration, and ``tests/_audience_manifest.py`` opens those files by the names the yaml holds and
#: walks ``HOOK_DIRS`` (``conexus/hooks/scripts``, ``src/nexus/hooks``) with ``rglob``, ``conexus/hooks`` for yaml and json, and
#: ``EXTRA_MODULES``: no import and no path literal in ``test_plugin_audience_lint.py`` reaches them (a hook text edit went red at
#: 3ce55ad157, and a NEW constant or file the manifest does not list yet at a378f091fa). A changed path the manifest names, or
#: anything under what the checker scans (a trailing ``/`` is a directory), selects the test files that import the checker, in both
#: tiers. The manifest spellings read as repo paths: ``hooks/...`` is ``conexus/hooks/...``, ``nexus.x.y`` is ``src/nexus/x/y.py``.
MANIFEST_READERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "tests/plugin-audience.yaml",
        "tests._audience_manifest",
        (
            "conexus/hooks/", "src/nexus/hooks/",  # tests/_audience_manifest.py HOOK_DIRS; _audience_rules.py walks conexus/hooks
            "src/nexus/session_start_guidance.py", "src/nexus/codex_doctor.py", "src/nexus/_hook_runtime/codex_adapter.py",  # EXTRA_MODULES
        ),
    ),
)
_MANIFEST_PATH_RE = re.compile(r"(?<![\w/.])(hooks/[\w./\-]+\.(?:py|sh|json)|nexus(?:\.\w+)+)")
#: An engine source file as a scan's allowed set names it, and how many of them make a set an allowed set (a dict of
#: fixture files or a lone pinned path is not one).
_ENGINE_SOURCE_RE = re.compile(r"service/src/(?:main|test)/\S+\.java")
ALLOWED_SET_MIN = 3
#: Prose is not scanned: every naming scan skips ``*.md`` (the ``path.suffix == ".md"`` test in its ``_scan``). The
#: skipped directories are read from each scan's own ``SKIP_DIRS`` (``scan_skip_dirs`` in its facts).
NAMING_SCAN_PROSE = ".md"
#: How a scan lists the tracked tree. ``rglob`` and ``walk`` are the recursive calls (``walk`` on ``ast`` visits syntax
#: nodes, not files); ``glob`` and ``iglob`` count only for a ``**`` pattern or a pattern the code does not spell, since a
#: flat ``glob("x_*.py")`` lists one directory. A command counts as a whole string (``git ls-files -z``) or as a word of
#: an argv list, never as text inside a longer string (a fixture's source code names it without running it).
_WALK_FROM = {"os": {"walk"}, "glob": {"glob", "iglob"}}
_NOT_FILE_WALKERS = {"ast"}
_GIT_LIST_RE = re.compile(r"git\s+(?:ls-files|grep)\b")
#: A closure larger than this share of the suite's test files is not printed: the direct tier is (Sam 2026-11-23,
#: "why would we do the expensive horrible thing"). Develop CI runs the whole suite after every push, so the hand
#: run is a smoke run of what the diff most likely breaks. ``--full-closure`` turns the cap and the clumping off.
DEFAULT_CAP_PCT = 30.0

_TOKEN_RE = re.compile(
    r"[\w.\-*]+(?:/[\w.\-*]+)+|[\w\-]+\.(?:toml|json|ya?ml|md|sh|sql|xml|txt|py|lock|cfg|ini|tsv|csv|gz|tmpl|j2|html|js|gz)\b"
)
_ROUTE_RE = re.compile(r'"(/v1/[^"\s]*)"')
_DOTTED_RE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
#: a module name as ``import_module`` takes it: one segment or more (``_DOTTED_RE`` wants a dot)
_MODULE_NAME_RE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")
#: A test file that asks for the engine substrate: the tenant marker or fixtures, or the substrate helpers.
_SUBSTRATE_RE = re.compile(r"t2_tenant|t2_service_env|_engine_substrate|fresh_tenant|substrate_env|ensure_engine")
_WORD_RE = re.compile(r"[A-Za-z][\w-]{1,40}")
_CREATE_TABLE_RE = re.compile(r"create\s+table(?:\s+if\s+not\s+exists)?\s+(?:nexus\.)?([a-z][a-z0-9_]*)", re.I)
#: a Java string literal or a comment, in the order a scan meets them: a comment is dropped, a string is kept
_JAVA_LEX_RE = re.compile(r'"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*.*?\*/', re.S)
_IDENT_RE = re.compile(r"[A-Za-z_]\w*")
_SNAKE_RE = re.compile(r"[a-z][a-z0-9_]*")
#: a table that more test files than this name is skipped: a name that common says nothing about the change
TABLE_READERS_MAX = 100
#: A file with this many ``add_command`` calls registers a CLI: it imports every command at top level, so a
#: plain import closure through it reaches every test that imports the CLI.
REGISTRAR_MIN = 10
_JOIN_FUNCS = {"joinpath", "join", "Path", "PurePath", "PurePosixPath"}


# ── per-file facts ───────────────────────────────────────────────────────────


def is_test_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return rel.startswith("tests/") and rel.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def module_names(rel: str) -> list[str]:
    """The names a file answers to in an import statement."""
    if not rel.endswith(".py"):
        return []
    parts = rel[:-3].split("/")
    stem = parts[-1]
    names: list[str] = []
    if rel.startswith("src/"):
        mod = parts[1:]
        if stem == "__init__":
            mod = mod[:-1]
        names.append(".".join(mod))
    elif rel.startswith("tests/"):
        mod = parts[:-1] if stem == "__init__" else parts
        names.append(".".join(mod))
        if stem not in ("__init__", "conftest") and not stem.startswith("test_"):
            names.append(stem)
    else:  # scripts/ and conexus/ are put on sys.path, so they import by bare stem
        if stem != "__init__":
            names.append(stem)
            if rel.startswith("scripts/"):
                names.append(".".join(parts))
    return [n for n in names if n]


def _package_of(rel: str) -> str:
    names = module_names(rel)
    dotted = next((n for n in names if "." in n or rel.startswith(("src/", "tests/"))), names[0] if names else "")
    if rel.endswith("/__init__.py"):
        return dotted
    return dotted.rsplit(".", 1)[0] if "." in dotted else ""


def _is_path_literal(text: str) -> bool:
    """True when the whole string is one path-like token (``"docs/x.md"``), not a sentence that mentions one."""
    return len(text) <= 300 and not any(c.isspace() for c in text)


def _tokens_of(text: str) -> list[str]:
    if _is_path_literal(text):
        return [text]
    return _TOKEN_RE.findall(text[:20000])


_GLOB_CHARS_RE = re.compile(r"[\w.\-*/]+")
_BARE_EXT_GLOB_RE = re.compile(r"(?:\*\*/)?\*+\.\w+")
_GLOB_LEAF_RE = re.compile(r"[\w\-*]*\*[\w\-*]*\.\w+$|[\w\-]+\.\w+$|\*$")


def _names_something(glob: str) -> bool:
    """True for a glob that picks out files by name: path characters and ``*`` only (a regex or a URL query
    is not a glob), whose last segment is ``stem*.ext``, ``name.ext`` or a bare ``*`` under a directory, and is
    not only wildcards and an extension. ``*.py`` and ``**/*.md`` name no file in particular: any changed file
    of that type would select every test that globs it."""
    if not _GLOB_CHARS_RE.fullmatch(glob) or "?" in glob:
        return False
    head, _, leaf = glob.rpartition("/")
    if not _GLOB_LEAF_RE.fullmatch(leaf):
        return False
    if leaf == "*":
        return bool(head.replace("*", "").replace("/", ""))
    stem = re.sub(r"\.\w+$", "", leaf)
    return bool(stem.replace("*", "")) or bool(head.replace("*", "").replace("/", ""))


def _clean_token(tok: str) -> str | None:
    t = tok.strip().strip("\"'")
    while t.startswith("./"):
        t = t[2:]
    t = t.lstrip("/").rstrip("/")
    if len(t) < 3 or "://" in t or "{" in t or "%" in t or t.startswith("-"):
        return None
    if "/" in t or "*" in t or "?" in t:
        return t
    if "." in t or t in SINGLE_DIRS:
        return t
    return None


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _runs(parts: list[ast.Constant | None]) -> list[tuple[str, list[int]]]:
    """Joined runs of two or more adjacent string parts, each with the ids of the constants it joins."""
    out: list[tuple[str, list[int]]] = []
    cur: list[ast.Constant] = []
    for p in [*parts, None]:
        if p is not None:
            cur.append(p)
        else:
            if len(cur) >= 2:
                out.append(("/".join(c.value.strip("/") for c in cur), [id(c) for c in cur]))
            cur = []
    return out


def _const_str(node: ast.AST) -> ast.Constant | None:
    return node if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _literal_text(node: ast.AST) -> str | None:
    """The text of a string the source spells out whole: a literal, a ``+`` of literals, an f-string with no field."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal_text(node.left), _literal_text(node.right)
        return left + right if left is not None and right is not None else None
    if isinstance(node, ast.JoinedStr) and all(isinstance(v, ast.Constant) for v in node.values):
        return "".join(v.value for v in node.values)
    return None


def _div_parts(node: ast.AST, acc: list[ast.Constant | None], skip: set[int]) -> None:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        skip.add(id(node))
        _div_parts(node.left, acc, skip)
        _div_parts(node.right, acc, skip)
    else:
        acc.append(_const_str(node))


def _static_text(node: ast.AST, consts: dict[str, str]) -> str:
    """The text of a string expression, its unknown parts as ``*``: a constant, a module constant by name, a ``+`` of
    those, or an f-string (its fields are the unknown parts)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return consts.get(node.id, "*")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _static_text(node.left, consts) + _static_text(node.right, consts)
    if isinstance(node, ast.JoinedStr):
        return "".join(_static_text(v, consts) if isinstance(v, ast.Constant) else "*" for v in node.values)
    return "*"


def _module_strings(tree: ast.AST) -> dict[str, str]:
    """``NAME = "text"`` (or a ``+`` of such) assignments, for a path a scan builds from a prefix constant."""
    consts: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            text = _static_text(node.value, consts)
            if "*" not in text and isinstance(node.value, (ast.Constant, ast.BinOp, ast.Name)):
                consts[node.targets[0].id] = text
    return consts


def _is_tree_walk(call: ast.Call, bare: dict[str, str]) -> bool:
    """``os.walk``, ``Path.walk``, ``rglob``, or a ``glob`` that recurses; never ``ast.walk``. ``bare`` maps a name
    imported from ``os`` or ``glob`` to what it is."""
    fn = call.func
    if isinstance(fn, ast.Name):
        attr = bare.get(fn.id)
    elif isinstance(fn, ast.Attribute):
        attr = fn.attr
    else:
        return False
    if attr == "rglob":
        return True
    if attr == "walk":
        return not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id in _NOT_FILE_WALKERS)
    if attr in ("glob", "iglob"):
        pattern = call.args[0] if call.args else None
        spelled = isinstance(pattern, ast.Constant) and isinstance(pattern.value, str)
        return not spelled or "**" in pattern.value
    return False


def _walks_engine_sources(tree: ast.AST) -> bool:
    """True for a naming scan: the file lists every tracked file (``git ls-files``, ``git grep``, ``os.walk``,
    ``rglob``, ``glob``) and holds an allowed set (a set, list or tuple display, never a dict) of at least
    ``ALLOWED_SET_MIN`` engine source paths, however it spells them (a constant, a ``+``, an f-string)."""
    consts = _module_strings(tree)
    bare: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _WALK_FROM:
            bare.update({a.asname or a.name: a.name for a in node.names if a.name in _WALK_FROM[node.module]})
    walks = allowed = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            walks = walks or bool(_GIT_LIST_RE.match(node.value))
        elif isinstance(node, ast.Call):
            walks = walks or _is_tree_walk(node, bare)
        if isinstance(node, (ast.Set, ast.List, ast.Tuple)):
            words = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
            walks = walks or "ls-files" in words or ("git" in words and "grep" in words)
            named = sum(1 for e in node.elts if _ENGINE_SOURCE_RE.fullmatch(_static_text(e, consts)))
            allowed = allowed or named >= ALLOWED_SET_MIN
    return walks and allowed


def _scan_skip_dirs(tree: ast.AST) -> list[str]:
    """The directory names a scan skips: every ``SKIP_DIRS = {...}`` in it (a module or class attribute)."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any((isinstance(t, ast.Name) and t.id == "SKIP_DIRS") or (isinstance(t, ast.Attribute) and t.attr == "SKIP_DIRS") for t in node.targets):
            continue
        val = node.value
        if isinstance(val, ast.Call) and val.args:  # set([...]), frozenset({...})
            val = val.args[0]
        if isinstance(val, (ast.Set, ast.List, ast.Tuple)):
            out.update(e.value for e in val.elts if isinstance(e, ast.Constant) and isinstance(e.value, str))
    return sorted(out)


def extract_facts(text: str, rel: str) -> dict:
    """Imports, dotted-module strings and path-ish tokens of one Python file."""
    facts: dict = {"imports": [], "modrefs": [], "tokens": [], "mentions": [], "scans": False, "spawns_nx": False, "words": [], "idents": [], "registrar": {}, "substrate": False, "walks_engine_sources": False, "scan_skip_dirs": [], "scan_globs": []}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text, filename=rel)
    except (SyntaxError, ValueError, RecursionError):
        return facts
    pkg = _package_of(rel)
    imports: set[str] = set()
    modrefs: set[str] = set()
    tokens: set[str] = set()
    prose: set[str] = set()  # tokens fished out of a sentence (an error message)
    literal_tokens: set[str] = set()  # tokens that are a whole string or a joined path: what the code can open
    doc = _docstring_ids(tree)
    skip: set[int] = set()
    # constants a joined path (``ROOT / "scripts" / "x.py"``) is made of: the run names the file, so a lone
    # "scripts" in it is a path segment, not a literal naming the whole directory
    in_run: set[int] = set()
    words: set[str] = set()
    #: snake_case names a test uses, lower-cased: a name, an attribute, a keyword, or a word of any string (no length
    #: cap, any case: a table named in a long SQL text or in upper case). A table reached by attribute is named here.
    idents: set[str] = set()
    is_test = rel.startswith("tests/")
    symmod: dict[str, str] = {}
    adds: list[tuple[str, str | None]] = []
    uses_subprocess = "subprocess" in text
    #: a bare-extension scan whose root the source spells out: its pattern constant -> the root-scoped patterns
    scoped: dict[int, list[str]] = {}
    if is_test:
        try:
            scoped = select_scan_roots.scan_globs(tree, rel)
        except Exception:  # noqa: BLE001 - a root the reader chokes on (a deep expression, a bug) leaves the scan repo-wide
            scoped = {}
    scan_tokens: set[str] = set()
    for node in ast.walk(tree):
        if is_test and isinstance(node, (ast.Name, ast.Attribute, ast.keyword)):
            ident = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else node.arg
            if ident and "_" in ident[1:-1]:
                idents.add(ident.lower())
        if isinstance(node, ast.Import):
            imports.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = pkg.split(".") if pkg else []
                base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
                mod = ".".join([*base, *(node.module.split(".") if node.module else [])])
            else:
                mod = node.module or ""
            if mod:
                imports.add(mod)
                imports.update(f"{mod}.{a.name}" for a in node.names if a.name != "*")
                for a in node.names:
                    symmod[a.asname or a.name] = mod
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc:
            s = node.value
            if is_test:
                idents.update(w for w in _SNAKE_RE.findall(s.lower()) if "_" in w[1:-1] and len(w) <= 60)
            if is_test and len(s) <= 300:
                words.update(_WORD_RE.findall(s))
            if s in ("nx", "nx-mcp", "nx-mcp-catalog") and uses_subprocess:
                facts["spawns_nx"] = True
            if _DOTTED_RE.match(s) and s.split(".", 1)[0] in ("nexus", "tests", "conexus"):
                modrefs.add(s)
            literal = _is_path_literal(s)
            if id(node) in scoped:
                tokens.update(scoped[id(node)])
                literal_tokens.update(scoped[id(node)])
                scan_tokens.update(scoped[id(node)])
            for tok in () if id(node) in in_run or id(node) in scoped else _tokens_of(s):
                ct = _clean_token(tok)
                if ct:
                    tokens.add(ct)
                    (literal_tokens if literal else prose).add(ct)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div) and id(node) not in skip:
            parts: list[ast.Constant | None] = []
            _div_parts(node, parts, skip)
            for run, ids in _runs(parts):
                ct = _clean_token(run)
                if ct:
                    tokens.add(ct)
                    literal_tokens.add(ct)
                    in_run.update(ids)
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if name == "add_command" and node.args and isinstance(node.args[0], ast.Name):
                kw = next((k.value.value for k in node.keywords if k.arg == "name" and isinstance(k.value, ast.Constant)), None)
                adds.append((node.args[0].id, kw if isinstance(kw, str) else None))
            if name in ("import_module", "__import__"):
                # a module loaded by name is an import when the name is spelled out; a relative one needs ``package=``
                arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "name"), None)
                dyn = _literal_text(arg) if arg is not None else None
                if dyn and _MODULE_NAME_RE.match(dyn):
                    imports.add(dyn)
                    fl = node.args[3] if len(node.args) > 3 else next((k.value for k in node.keywords if k.arg == "fromlist"), None)
                    if isinstance(fl, (ast.List, ast.Tuple)):  # like ImportFrom: the names may be submodules
                        imports.update(f"{dyn}.{e.value}" for e in fl.elts if isinstance(e, ast.Constant) and isinstance(e.value, str) and e.value.isidentifier())
            if name in _JOIN_FUNCS:
                for run, ids in _runs([_const_str(a) for a in node.args]):
                    ct = _clean_token(run)
                    if ct:
                        tokens.add(ct)
                        literal_tokens.add(ct)
                        in_run.update(ids)
    if len(adds) >= REGISTRAR_MIN:
        reg: dict[str, set[str]] = {}
        for sym, cmd in adds:
            mod = symmod.get(sym)
            if mod:
                reg.setdefault(mod, set()).update({sym, sym.replace("_", "-"), *([cmd] if cmd else [])})
        facts["registrar"] = {m: sorted(w | {m.rsplit(".", 1)[-1], m.rsplit(".", 1)[-1].replace("_", "-")}) for m, w in reg.items()}
    facts["words"] = sorted(words)[:4000]
    facts["idents"] = sorted(idents)
    facts["substrate"] = is_test and bool(_SUBSTRATE_RE.search(text))
    facts["walks_engine_sources"] = is_test and _walks_engine_sources(tree)
    facts["scan_skip_dirs"] = _scan_skip_dirs(tree) if facts["walks_engine_sources"] else []
    facts["scan_globs"] = sorted(scan_tokens)
    facts["imports"] = sorted(imports)
    facts["modrefs"] = sorted(modrefs)
    # a scan's root-scoped pattern is kept whatever the cap: it is what selects the scan
    facts["tokens"] = [*sorted(tokens - scan_tokens)[:600], *sorted(scan_tokens)]
    # a token seen only inside sentences: it selects a test file that names it, but a helper that merely mentions
    # a file reads nothing, so it must not count as changed and drag in every importer
    facts["mentions"] = sorted(prose - literal_tokens)
    facts["scans"] = "rglob(" in text or "**" in text
    return facts


# ── the index ────────────────────────────────────────────────────────────────


def _prefixes(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:k]) for k in range(1, len(parts) + 1)]


@dataclass
class Index:
    files: dict[str, dict]
    #: dotted/bare module name -> files answering to it
    modules: dict[str, list[str]] = field(default_factory=dict)
    #: name (and every parent package of it) -> files that import or name it
    importers: dict[str, set[str]] = field(default_factory=dict)
    #: path-ish token -> files naming it
    by_token: dict[str, set[str]] = field(default_factory=dict)
    by_last: dict[str, set[str]] = field(default_factory=dict)
    globs: list[tuple[str, str]] = field(default_factory=list)
    nx_spawners: set[str] = field(default_factory=set)
    #: (pattern, test file) of a whole-tree scan whose root the test's source spells out (``SRC.rglob("*.py")``)
    scan_globs: set[tuple[str, str]] = field(default_factory=set)
    substrate: set[str] = field(default_factory=set)
    #: registrar file -> {command module -> words that name its commands}
    registrars: dict[str, dict[str, set[str]]] = field(default_factory=dict)
    entry_modules: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)

    def link(self) -> None:
        pyproject = self.entry_modules
        for rel, f in self.files.items():
            for n in module_names(rel):
                self.modules.setdefault(n, []).append(rel)
            names = set(f["imports"]) | set(f["modrefs"])
            if f.get("substrate"):
                self.substrate.add(rel)
            if f["registrar"]:
                self.registrars[rel] = {m: set(w) for m, w in f["registrar"].items()}
            if f["spawns_nx"]:
                self.nx_spawners.add(rel)
                names.update(pyproject)
            for n in names:
                for p in _prefixes(n):
                    self.importers.setdefault(p, set()).add(rel)
            self.scan_globs.update((tok, rel) for tok in f.get("scan_globs", ()))
            for tok in f["tokens"]:
                if "*" in tok or "?" in tok:
                    # a bare extension glob (``*.py``) names no file, but a test that walks the whole tree for
                    # that extension (rglob, ``**``) is a lint over every such file: any of them can break it
                    if _names_something(tok) or (f.get("scans") and _BARE_EXT_GLOB_RE.fullmatch(tok)):
                        self.globs.append((tok, rel))
                else:
                    self.by_token.setdefault(tok, set()).add(rel)
                    self.by_last.setdefault(tok.rsplit("/", 1)[-1], set()).add(tok)


def _entry_modules(repo: Path) -> list[str]:
    try:
        text = (repo / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return []
    m = re.search(r"^\[project\.scripts\]\s*\n(.*?)(?=^\[|\Z)", text, re.S | re.M)
    if not m:
        return []
    return sorted(set(re.findall(r'^[\w-]+\s*=\s*"([\w.]+):\w+"', m.group(1), re.M)))


def _walk_py(repo: Path) -> list[str]:
    found: list[str] = []
    for root in SCAN_ROOTS:
        top = repo / root
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                if fn.endswith(".py"):
                    found.append((Path(dirpath) / fn).relative_to(repo).as_posix())
    return sorted(found)


def build_index(repo: Path, use_cache: bool = True) -> Index:
    cache_path = repo / CACHE_REL
    cached: dict[str, list] = {}
    if use_cache and cache_path.is_file():
        try:
            blob = json.loads(cache_path.read_text(encoding="utf-8"))
            if blob.get("version") == CACHE_VERSION:
                cached = blob["files"]
        except (OSError, ValueError, KeyError):
            cached = {}
    files: dict[str, dict] = {}
    entries: dict[str, list] = {}
    parsed = reused = 0
    for rel in _walk_py(repo):
        try:
            st = (repo / rel).stat()
        except OSError:
            continue
        hit = cached.get(rel)
        if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            facts = hit[2]
            reused += 1
        else:
            try:
                text = (repo / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            facts = extract_facts(text, rel)
            parsed += 1
        files[rel] = facts
        entries[rel] = [st.st_size, st.st_mtime_ns, facts]
    if use_cache and parsed:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps({"version": CACHE_VERSION, "files": entries}), encoding="utf-8")
            os.replace(tmp, cache_path)
        except OSError:
            pass
    idx = Index(files=files, entry_modules=_entry_modules(repo))
    idx.link()
    idx.stats = {"parsed": parsed, "cached": reused, "files": len(files)}
    return idx


# ── selection ────────────────────────────────────────────────────────────────


@dataclass
class Selection:
    files: dict[str, list[str]] = field(default_factory=dict)
    everything: str | None = None
    notes: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    #: set when the full closure was over the cap and the direct tier was returned in its place
    capped: str | None = None
    #: lint/census tests that scripts/meta_tests.py runs whatever the diff (its manifest cannot place them).
    #: They carry marks pytest's default -m deselects, so a bare ``pytest <files>`` would run none of them;
    #: ``scripts/meta_tests.py run`` runs them, and ``--include-meta-always`` lists them here.
    meta_always: dict[str, str] = field(default_factory=dict)
    #: lint/census files that only the meta-tests rule picked for this diff: left out of ``files``, because
    #: ``scripts/meta_tests.py run`` runs them (and develop CI's lint job and shards run every one of them)
    meta_run: dict[str, str] = field(default_factory=dict)

    def add(self, rel: str, why: str) -> None:
        reasons = self.files.setdefault(rel, [])
        if why not in reasons and len(reasons) < 6:
            reasons.append(why)


def _display(rel: str) -> str:
    names = module_names(rel)
    return names[0] if names and rel.endswith(".py") and not rel.startswith("tests/test_") else rel


def _load_sibling(repo: Path, name: str):
    """scripts/<name>.py of the repo under analysis (a replay checks out an old tree), else ours."""
    for base in (repo / "scripts", SCRIPTS_DIR):
        path = base / f"{name}.py"
        if path.is_file():
            spec = importlib.util.spec_from_file_location(f"_sat_{name}", path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            return mod
    raise FileNotFoundError(name)


def _command_words(idx: Index, registrar: str, cur_names: list[str]) -> set[str] | None:
    """The words naming the commands a registrar registers from the module cur answers to; None when the
    edge into the registrar is not a registration."""
    reg = idx.registrars.get(registrar)
    if not reg:
        return None
    words: set[str] = set()
    for m, w in reg.items():
        if m in cur_names:
            words |= w
    return words or None


def _specific(tok: str) -> bool:
    """True for a token naming one file (a path or a basename), not a directory or a glob."""
    return not tok.endswith("/") and "*" not in tok and "?" not in tok


def _file_references(idx: Index, p: str) -> list[tuple[str, str]]:
    """(file, matched token) for every indexed file that names the path p."""
    out: list[tuple[str, str]] = []
    base = p.rsplit("/", 1)[-1]
    for tok in idx.by_last.get(base, ()):
        if tok == p or p.endswith("/" + tok):
            out.extend((f, tok) for f in idx.by_token[tok])
    comps = p.split("/")[:-1]
    for i in range(len(comps)):
        for j in range(i + 1, len(comps) + 1):
            run = comps[i:j]
            key = "/".join(run)
            if len(run) == 1 and key not in SINGLE_DIRS:
                continue
            if len(run) == 1 and i != 0:
                continue
            for f in idx.by_token.get(key, ()):
                out.append((f, key + "/"))
    suffixes = ["/".join(comps[i:] + [base]) for i in range(len(comps) + 1)]
    for pat, f in idx.globs:
        if fnmatch.fnmatchcase(base, pat) or any(fnmatch.fnmatchcase(s, pat) for s in suffixes):
            out.append((f, pat))
    return out


def _norm_route(r: str) -> str | None:
    r = re.split(r"[{.]", r, maxsplit=1)[0].rstrip("/")
    return r.lstrip("/") if r.count("/") >= 1 and len(r) > 3 else None


def _service_routes(repo: Path, java: list[str]) -> dict[str, str]:
    routes: dict[str, str] = {}
    for rel in java:
        try:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _ROUTE_RE.finditer(text):
            n = _norm_route(m.group(1))
            if n:
                routes.setdefault(n, rel)
    return routes


def _engine_tables(repo: Path) -> set[str]:
    """The snake_case tables the engine's changesets create. A one-word name (``chunks``, ``tuples``) is left out:
    it is an ordinary identifier in any Python file, so naming it links nothing to the Java that reads it."""
    found: set[str] = set()
    for x in sorted((repo / "service/src/main/resources/db/changelog").rglob("*.xml")):
        try:
            found.update(_CREATE_TABLE_RE.findall(x.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    return {t for t in found if "_" in t[1:-1]}


_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


def _service_tables(repo: Path, sources: list[str], tables: set[str]) -> dict[str, str]:
    """table -> the changed engine file that names it. A Java file names it in code or in a string (a jOOQ constant
    ``DOCUMENT_ASPECTS``, ``"nexus.document_aspects"`` in raw SQL); a changeset (xml, sql) names it in its
    statements. A comment names nothing."""
    found: dict[str, str] = {}
    for rel in sources:
        try:
            text = (repo / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if rel.endswith(".java"):
            code = _JAVA_LEX_RE.sub(lambda m: m.group(0) if m.group(0).startswith('"') else " ", text)
        else:
            code = _XML_COMMENT_RE.sub(" ", text)
        for name in set(_IDENT_RE.findall(code)):
            if name.lower() in tables:
                found.setdefault(name.lower(), rel)
    return found


def census_covers(patterns: tuple[str, ...], path: str) -> bool:
    """True when ``path`` is one of ``patterns`` (an exact file) or sits under one (a pattern ending in "/")."""
    return any(path.startswith(p) if p.endswith("/") else path == p for p in patterns)


#: Tests that start each console script's real entry in a child process (``importlib.import_module(mod)``, so no import edge) and
#: read ``[project.scripts]`` from ``pyproject.toml``: a change to the file or to a console script's module selects them. Found
#: by the replay: test_stranded_install was kept only because it spells the word ``scripts``.
CONSOLE_SCRIPT_TESTS = ("tests/test_stranded_install.py",)


def _console_script_files(repo: Path) -> set[str]:
    """The repo files of the modules ``[project.scripts]`` names (``nexus.codex_mcp:main`` is ``src/nexus/codex_mcp.py``)."""
    try:
        scripts = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8")).get("project", {}).get("scripts", {})
    except (OSError, tomllib.TOMLDecodeError):
        return set()
    out: set[str] = set()
    for target in scripts.values():
        mod = str(target).split(":", 1)[0].replace(".", "/")
        out.update((f"src/{mod}.py", f"src/{mod}/__init__.py"))
    return out


def _console_scripts(repo: Path, changed: list[str], sel: Selection) -> None:
    named = {"pyproject.toml"} | _console_script_files(repo)
    hit = next((c for c in changed if c in named), None)
    if hit:
        for test in CONSOLE_SCRIPT_TESTS:
            sel.add(test, f"console scripts: {hit} changed and this test starts each [project.scripts] entry in a child process")


def _census(changed: list[str], sel: Selection) -> None:
    for test, patterns in CENSUS_TESTS.items():
        for c in changed:
            if census_covers(patterns, c):
                sel.add(test, f"census: {c} changed and this test's script scans it from a subprocess")
                break
    for test, patterns in RENDER_TESTS.items():
        for c in changed:
            if census_covers(patterns, c):
                sel.add(test, f"render: {c} changed and scripts/build_codex_plugins.py renders it into codex/")
                break


def _manifest_paths(text: str) -> set[str]:
    """The repo paths a manifest names (see ``MANIFEST_READERS``)."""
    out: set[str] = set()
    for name in _MANIFEST_PATH_RE.findall(text):
        out.add("src/" + name.replace(".", "/") + ".py" if name.startswith("nexus.") else "conexus/" + name)
    return out


def _manifest_readers(repo: Path, idx: Index, changed: list[str], tbl: Selection) -> None:
    """Rule 8: a changed path a manifest names, the manifest itself, or a path its checker scans selects the test files that
    import the checker."""
    for manifest, checker, scanned in MANIFEST_READERS:
        try:
            text = (repo / manifest).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        named = _manifest_paths(text) | {manifest}
        hit = next((c for c in changed if c in named or census_covers(scanned, c)), None)
        if hit is None:
            continue
        for f in sorted(idx.importers.get(checker, ())):
            if is_test_file(f):
                tbl.add(f, f"reads {manifest} and scans its hook files; {hit} changed and may not be classified there")


def _naming_scans(idx: Index, changed: list[str], tbl: Selection) -> None:
    """Rule 7: a changed path a naming scan reads (not ``.md``, not under its own SKIP_DIRS) selects that scan."""
    for f, facts in sorted(idx.files.items()):
        if not (is_test_file(f) and facts.get("walks_engine_sources")):
            continue
        skip = set(facts.get("scan_skip_dirs", ()))
        hit = next((c for c in changed if not c.endswith(NAMING_SCAN_PROSE) and not skip.intersection(c.split("/")[:-1])), None)
        if hit is not None:
            tbl.add(f, f"walks every tracked file and holds an allowed set of engine files; {hit} changed and may name what it forbids")


def _service(
    repo: Path, idx: Index, changed: list[str], sel: Selection, seeds: dict[str, str], service_substrate: bool, wide: Selection,
    tbl: Selection,
) -> None:
    svc = [c for c in changed if c.startswith("service/")]
    if not svc:
        return
    main_java = [c for c in svc if c.startswith("service/src/main/java/") and c.endswith(".java")]
    classes: list[str] = []
    for c in svc:
        if not c.endswith(".java"):
            continue
        stem = c.rsplit("/", 1)[-1][:-5]
        if "/src/test/java/" in c:
            classes.append(stem)
            continue
        for suffix in ("Test", "IntegrationTest"):
            found = list((repo / "service/src/test/java").rglob(f"{stem}{suffix}.java")) if (repo / "service/src/test/java").is_dir() else []
            classes.extend(f.stem for f in found)
    # A test resource (a shared case table) is read by the Java test classes that name it: the class is the one to run.
    test_java = repo / "service/src/test/java"
    for c in svc:
        if "/src/test/resources/" in c and test_java.is_dir():
            base = c.rsplit("/", 1)[-1]
            for f in test_java.rglob("*.java"):
                try:
                    if base in f.read_text(encoding="utf-8", errors="replace"):
                        classes.append(f.stem)
                except OSError:
                    continue
    classes = sorted(set(classes))
    if classes:
        sel.notes.append(
            "service/ changed: run the touched engine classes (never a heavy run unwrapped): "
            "scripts/mvnw-leased.sh --lab-run lab-m -q test -Dsurefire.failIfNoSpecifiedTests=false "
            f"-Dsurefire.skipAfterFailureCount=5 -Dtest={shlex.quote(','.join(classes))}"
        )
    else:
        sel.notes.append(
            "service/ changed with no engine test class matching a changed file by name: run the engine class for "
            "the area through scripts/mvnw-leased.sh --lab-run lab-m (no Python selection can stand in for it)"
        )
    main_changed = [c for c in svc if c.startswith("service/src/main/")]
    if main_changed:
        subs = sorted(f for f in idx.files if is_test_file(f) and f in idx.substrate)
        if service_substrate:
            for f in subs:
                wide.add(f, f"boots the engine substrate; {main_changed[0]} changed (--service-substrate)")
        else:
            sel.notes.append(
                f"service/ main changed: {len(subs)} Python test file(s) boot the engine substrate and run against the "
                "changed engine; not selected (--no-service-substrate; the routes below are the cheap derivation)"
            )
    table_sources = main_java + [c for c in svc if c.startswith("service/src/main/resources/db/") and c.endswith((".xml", ".sql"))]
    _service_table_readers(repo, idx, table_sources, sel, tbl)
    routes = _service_routes(repo, main_java)
    if not routes:
        sel.notes.append("service/ change names no wire route in a changed Java source: no Python route readers selected")
        return
    for route, java in sorted(routes.items()):
        for tok, files in idx.by_token.items():
            if tok == route or tok.startswith(route + "/"):
                for f in files:
                    why = f"names wire route /{route}, served by {java}"
                    if is_test_file(f):
                        sel.add(f, why)
                    else:
                        seeds.setdefault(f, why)


def _service_table_readers(repo: Path, idx: Index, sources: list[str], sel: Selection, tbl: Selection) -> None:
    """A repository or DB-layer Java file serves no route, and the tests that exercise its tables often name none
    (``T2Database(...).document_aspects``): select the test files that name a table the changed Java or changeset
    reads or writes (a name or a word of a string, any case), and the test files that import a src module whose file
    name carries the table. They go in ``tbl``: kept in both tiers, left out of the size the cutoff judges."""
    if not sources:
        sel.notes.append("service/ change has no main Java source or db changeset: the table rule has nothing to read")
        return
    tables = _service_tables(repo, sources, _engine_tables(repo))
    if not tables:
        sel.notes.append("service/ change names no table of the engine schema in a changed Java source or changeset: no Python table readers selected")
        return
    modules = sorted(f for f in idx.files if f.startswith("src/") and not is_test_file(f))
    for table, src in sorted(tables.items()):
        readers = sorted(f for f, facts in idx.files.items() if is_test_file(f) and table in facts.get("idents", ()))
        if len(readers) > TABLE_READERS_MAX:
            sel.notes.append(f"service/ table {table} is named by too many test files ({len(readers)} over {TABLE_READERS_MAX}): not used to select")
            continue
        for f in readers:
            tbl.add(f, f"names table {table}, read or written by {src}")
        for mod in modules:
            if table not in mod.rsplit("/", 1)[-1][:-3]:
                continue
            name = module_names(mod)[0]
            for imp in sorted(idx.importers.get(name, ())):
                if is_test_file(imp):
                    tbl.add(imp, f"imports {name}, named for table {table}, read or written by {src}")
    sel.notes.append(f"service/ change names table(s) {', '.join(sorted(tables))}: the Python test files naming them are selected")


def closure(idx: Index, seeds: dict[str, str], max_depth: int | None = None) -> dict[str, str | None]:
    """Import closure, breadth first over reverse edges: file -> the file it was reached from (None for a seed).

    A CLI registrar imports every command at top level; an edge from a command module into it is a
    registration, not a dependency of whoever imports the CLI, so a test that imports the CLI is reached only
    when it names that command (a word of the command, as in ["search", ...]); a tests/ helper is reached
    unconditionally; a src importer of the registrar is not reached through the registration."""
    pred: dict[str, str | None] = {s: None for s in seeds}
    depth: dict[str, int] = {s: 0 for s in seeds}
    queue = deque(seeds)
    while queue:
        cur = queue.popleft()
        if max_depth is not None and depth[cur] >= max_depth:
            continue
        names = module_names(cur)
        for n in names:
            for imp in idx.importers.get(n, ()):
                if imp in pred:
                    continue
                words = _command_words(idx, imp, names)
                if words is None:
                    pred[imp] = cur
                    depth[imp] = depth[cur] + 1
                    queue.append(imp)
                    continue
                for t in idx.importers.get(module_names(imp)[0], ()):
                    if t in pred or t == imp or not t.startswith("tests/"):
                        continue
                    if is_test_file(t) and not (set(idx.files[t]["words"]) & words):
                        continue
                    pred[t] = cur
                    depth[t] = depth[cur] + 1
                    queue.append(t)
    return pred


def select(
    repo: Path,
    changed: list[str],
    base: str | None = None,
    use_meta: bool = True,
    use_docs: bool = True,
    use_cache: bool = True,
    index: Index | None = None,
    include_always: bool = False,
    max_depth: int | None = None,
    service_substrate: bool = False,
    cap_pct: float | None = None,
) -> Selection:
    repo = Path(repo)
    changed = sorted({c.strip() for c in changed if c.strip()})
    sel = Selection(changed=changed)
    idx = index or build_index(repo, use_cache=use_cache)

    for c in changed:
        if c in RUN_EVERYTHING:
            sel.everything = sel.everything or f"{c} changed"

    #: tests the full selection keeps and the direct tier leaves to develop CI: every test that boots the engine substrate
    #: when service/src/main changed (a few hundred files; the wire-route readers stay in the direct tier)
    wide = Selection()
    #: the tests that name a changed path only through a directory or a glob (rule 9): printed by ``--full-closure`` alone
    globs = Selection()
    #: the tests that name a table a changed engine file reads or writes (nexus-8ps97), and the naming scans (rule 7):
    #: in both tiers, and not part of the size the cutoff judges, or a few of them tip a selection over it and drop the whole engine-booting set
    tbl = Selection()
    #: the tests that scan ``src/`` whole (``SRC.rglob("*.py")``, the root read from their source) when a changed file lies
    #: under it: the lints a src change breaks (a new ``lock_fd`` the flock allowlist does not know). In both tiers; they are
    #: in ``globs`` too
    src_scans = Selection()
    seeds: dict[str, str] = {}
    #: the seeds that are themselves changed (a changed module, a module beside changed package data). The rest
    #: of ``seeds`` are non-test modules that read a changed file or serve a changed route: changed for the full
    #: closure, but their importers are not in the direct tier (a route named by a hub client would pull in its
    #: whole fan-in)
    own: dict[str, str] = {}
    for c in changed:
        if is_test_file(c) and (repo / c).is_file():
            sel.add(c, "the test file itself changed")
        if c.endswith(".py"):
            seeds[c] = own[c] = "changed"
        elif c.startswith("src/nexus/"):
            # Package data (a toml, sql, lua or json beside the code) is read by the package's own modules,
            # often by scanning the directory, so the modules of that directory are changed.
            d = c.rsplit("/", 1)[0] + "/"
            for f in idx.files:
                if f.startswith(d) and "/" not in f[len(d):]:
                    own.setdefault(f, f"package data {c} changed")
                    seeds.setdefault(f, f"package data {c} changed")
        # non-Python files: whoever names them
        for f, tok in _file_references(idx, c):
            if f == c:
                continue
            why = f'names "{tok}" ({c} changed)'
            if is_test_file(f):
                (sel if _specific(tok) else globs).add(f, why)
                if tok.startswith("src/") and (tok, f) in idx.scan_globs:
                    src_scans.add(f, why)
            elif _specific(tok) and tok not in idx.files[f].get("mentions", ()) and ("/" in tok or c.startswith(f.rsplit("/", 1)[0] + "/")):
                # A module that reads the exact file (by path, or by basename from its own directory tree) is
                # itself changed. One that scans a directory, a glob or a bare "README.md" is not: that would
                # seed its whole import closure on every docs or plugin edit.
                seeds.setdefault(f, why)
            elif tok in DIR_READER_SEEDS and f.startswith("tests/"):  # a scripts/ module that names the dir would seed its fan-in
                own.setdefault(f, why)
                seeds.setdefault(f, why)

    _service(repo, idx, changed, sel, seeds, service_substrate, wide, tbl)
    _census(changed, sel)
    _console_scripts(repo, changed, sel)
    _naming_scans(idx, changed, tbl)
    _manifest_readers(repo, idx, changed, tbl)

    cl_files, cl_everything = _closure_tier(idx, seeds, max_depth, direct=False)

    late = Selection()
    if use_docs and any(c.startswith(DOCS_TRIGGERS) or c in DOCS_FILES for c in changed):
        try:
            mod = _load_sibling(repo, "select_docs_reader_tests")
            for f in mod.select(repo.resolve()):
                late.add(f, "docs reader: a docs/ path changed and this test reads docs/")
        except Exception as e:  # noqa: BLE001 - a broken selector must read as a note, never as "nothing"
            late.notes.append(f"docs-reader selection failed ({type(e).__name__}: {e}); run scripts/select_docs_reader_tests.py")

    if use_meta:
        _meta(repo, changed, base, late, include_always)

    def assemble(
        tier: dict[str, list[str]], everything: str | None, with_wide: bool, with_tables: bool = True, with_globs: bool = False
    ) -> Selection:
        out = Selection(files={f: list(w) for f, w in sel.files.items()}, everything=sel.everything or everything,
                        notes=list(sel.notes), changed=changed)
        for f, whys in tbl.files.items() if with_tables else ():
            for why in whys:
                out.add(f, why)
        for f, whys in src_scans.files.items():
            for why in whys:
                out.add(f, why)
        for f, whys in wide.files.items() if with_wide else ():
            for why in whys:
                out.add(f, why)
        for f, whys in globs.files.items() if with_globs else ():
            for why in whys:
                out.add(f, why)
        for f, whys in tier.items():
            for why in whys:
                out.add(f, why)
        for f, whys in late.files.items():
            for why in whys:
                out.add(f, why)
        out.notes.extend(late.notes)
        out.meta_always = dict(late.meta_always)
        # only tests that exist now can run
        for f in list(out.files):
            if not (repo / f).is_file():
                del out.files[f]
        return out

    def finish(out: Selection) -> Selection:
        """Rule 3: a file only the meta-tests rule picked is not printed (``include_always`` prints it); the cap has judged
        the size with it in, so a selection does not move under the cap because they left the list. A docs-only diff (develop CI's
        ``code=false``: no lint job, no shards) keeps them: nothing else would run them."""
        if include_always:
            return out
        only = [f for f, whys in out.files.items() if all(w.startswith("meta-test: ") for w in whys)]
        if only and ci_docs_only(changed):
            out.notes.append(
                f"docs-only diff (develop CI runs neither its lint job nor its shards): {len(only)} meta-test file(s) selected only by "
                f"the lint/census rule stay in the list; pytest's default -m deselects their lint-marked tests, so "
                f"`scripts/meta_tests.py run --base {base or 'origin/develop'}` is the run that covers them"
            )
            return out
        for f in only:
            out.meta_run[f] = out.files.pop(f)[0].removeprefix("meta-test: ")
        if only:
            out.notes.append(
                f"{len(only)} meta-test file(s) selected only by the lint/census rule are not in the list: "
                f"`scripts/meta_tests.py run --base {base or 'origin/develop'}` runs them; develop CI's lint job runs every "
                "lint test and its shards every census test"
            )
        return out

    #: Rule 9: the tests that name a changed path only through a directory or a glob are printed only by ``--full-closure``
    #: (no cap): under the cap they were kept and over it dropped, so a small non-src diff selected more than a larger one
    #: (5264eb0f1e: 898 files against 292). Develop CI runs them either way. The engine-booting set (``wide``) still goes by size.
    keep_globs = cap_pct is None
    full = assemble(cl_files, cl_everything, True, with_globs=keep_globs)
    if not keep_globs:
        n = sum(1 for f in globs.files if f not in full.files and (repo / f).is_file())
        if n:
            full.notes.append(
                f"{n} file(s) that name a changed path only through a directory or a glob are left to develop CI "
                "(--full-closure prints them)"
            )
    total = sum(1 for f in idx.files if is_test_file(f))
    # the cutoff judges the selection without the table readers: they are chosen by name, not by reach
    # the cutoff still counts the directory and glob readers (they are what makes a closure large), so dropping them from the
    # printed list never moves a selection from the capped tier to a bigger one: the engine-booting set rides the full tier
    size = total if full.everything else len(assemble(cl_files, cl_everything, True, with_tables=False, with_globs=True).files)
    if cap_pct is None or not total or size * 100 <= cap_pct * total:
        return finish(full)
    d_files, _ = _closure_tier(idx, own, 1, direct=True)
    # The run-everything triggers (a root conftest, pyproject.toml, uv.lock) are not honoured in the direct tier.
    direct = assemble(d_files, None, False)
    direct.everything = None
    finish(direct)
    direct.capped = (
        f"closure is {size * 100 / total:.0f}% of the suite ({size} of {total} test files), over the {cap_pct:g}% cap; "
        f"printing the direct tier ({len(direct.files)} files); develop CI runs the full suite "
        "(--full-closure prints the whole closure)"
    )
    return direct


def _closure_tier(
    idx: Index, seeds: dict[str, str], max_depth: int | None, direct: bool
) -> tuple[dict[str, list[str]], str | None]:
    """The tests the import closure of the seeds reaches (file -> reasons), and the run-everything reason when
    a tests/ helper the root conftest loads is reached. ``direct`` is the smoke tier: nothing is carried through
    a conftest, and a run-everything reason is not raised."""
    pred = closure(idx, seeds, max_depth)
    # A deleted file still answers to its module name, so its importers are found by name above.
    tier = Selection()
    everything: str | None = None

    def chain(f: str) -> str:
        hops = [f]
        while pred.get(hops[-1]) is not None:
            hops.append(pred[hops[-1]])  # type: ignore[arg-type]
        seed = hops[-1]
        path = " -> ".join(_display(h) if i else h for i, h in enumerate(hops))
        return f"{path} ({seeds[seed]})" if len(hops) > 1 else seeds[seed]

    def _root(f: str) -> str:
        while pred.get(f) is not None:
            f = pred[f]  # type: ignore[assignment]
        return f

    conftests = [f for f in pred if f.endswith("/conftest.py") and f.startswith("tests/")]
    for f in pred:
        if is_test_file(f) and pred[f] is not None:
            tier.add(f, "imports " + chain(f))
    for cf in conftests:
        d = cf.rsplit("/", 1)[0]
        why = f"{cf} is reached by the change ({chain(cf)}); it applies to every test below {d}/"
        if d == "tests":
            # A tests/ helper the root conftest loads selects everything. A src module the root conftest
            # imports does not: that is every src change, and the backstop run covers fixtures that use it.
            if not direct and pred[cf] is not None and _root(cf).startswith("tests/"):
                everything = everything or f"{_root(cf)} changed and {cf} loads it ({chain(cf)})"
            continue
        if direct and pred[cf] is not None:
            continue
        for f in idx.files:
            if is_test_file(f) and f.startswith(d + "/"):
                tier.add(f, why)
    return tier.files, everything


def _meta(repo: Path, changed: list[str], base: str | None, sel: Selection, include_always: bool) -> None:
    if base is None:
        sel.notes.append("no base ref: meta-test selection skipped (scripts/meta_tests.py select --base <ref>)")
        return
    if not (repo / "tests/meta_surfaces.json.gz").is_file():
        sel.notes.append("tests/meta_surfaces.json.gz absent: meta-test selection skipped")
        return
    try:
        mt = _load_sibling(repo, "meta_tests")
        ms = mt.select(repo, changed, base)
    except BaseException as e:  # noqa: BLE001 - SystemExit included: meta_tests exits when conftest moves
        if isinstance(e, KeyboardInterrupt):
            raise
        sel.notes.append(f"meta_tests selection failed ({type(e).__name__}: {e}); run scripts/meta_tests.py select --base {base}")
        return
    for f, why in ms.selected.items():
        sel.add(f, f"meta-test: {why}")
    for f, why in ms.always.items():
        if include_always:
            sel.add(f, f"meta-test, runs whatever the diff: {why}")
        else:
            sel.meta_always[f] = why
    if ms.java:
        cmd = mt.java_command(ms)
        sel.notes.append(f"{len(ms.java)} Java meta-test(s) selected (engine source walkers): {cmd}")
    sel.notes.append(
        f"{len(ms.always)} lint/census test(s) run whatever the diff (a stale or missing manifest entry, an incomplete trace, or a subprocess the trace cannot see) and "
        f"carry marks pytest's default -m deselects: run `scripts/meta_tests.py run --base {base}` beside the list"
    )


# ── cost estimate ────────────────────────────────────────────────────────────


#: The marks pytest's default ``-m`` deselects (pyproject.toml ``addopts``): their tests have no recorded time and a default run
#: does not collect them.
_DESELECTED_MARKS = tuple(f"mark.{m}" for m in ("integration", "slow", "lint", "quarantine"))


def _deselected(nodes: list[ast.AST]) -> bool:
    return any(m in ast.unparse(n) for n in nodes for m in _DESELECTED_MARKS)


def _test_ids(path: Path) -> set[str]:
    """The test functions a file defines that a default run collects (``test_x``, ``TestC::test_y``), without parametrization."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return set()
    fns = (ast.FunctionDef, ast.AsyncFunctionDef)
    module_marks: list[ast.AST] = [
        n.value for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)
    ]
    if _deselected(module_marks):
        return set()
    ids: set[str] = set()
    for node in tree.body:
        if isinstance(node, fns) and node.name.startswith("test") and not _deselected(list(node.decorator_list)):
            ids.add(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test") and not _deselected(list(node.decorator_list)):
            ids.update(
                f"{node.name}::{m.name}" for m in node.body
                if isinstance(m, fns) and m.name.startswith("test") and not _deselected(list(m.decorator_list))
            )
    return ids


def estimate(repo: Path, files: list[str], everything: bool) -> dict[str, float]:
    """Recorded seconds of the selected files, the tests with no recorded time at the suite mean, and CI's wall time for it.

    ``missing`` counts the test functions a default run collects that the durations file has no entry for (a new file's
    functions, or a function added since the file was last recorded), each once whatever its parametrization: a lower bound
    for a parametrized test; it can count a test that a ``conftest`` hook or a ``-k`` deselects."""
    per_file: dict[str, list[float]] = {}
    known: dict[str, set[str]] = {}
    try:
        data = json.loads((repo / DURATIONS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    for node, secs in data.items():
        f, _, rest = node.partition("::")
        e = per_file.setdefault(f, [0.0, 0])
        e[0] += float(secs)
        e[1] += 1
        known.setdefault(f, set()).add(rest.split("[", 1)[0])
    total_n = sum(v[1] for v in per_file.values())
    mean = sum(v[0] for v in per_file.values()) / total_n if total_n else 0.0
    pick = per_file if everything else {f: per_file[f] for f in files if f in per_file}
    missing = 0 if everything else sum(len(_test_ids(repo / f) - known.get(f, set())) for f in files)
    serial = sum(v[0] for v in pick.values())
    total_s = serial + missing * mean
    return {
        "files": float(len(files)),
        "tests": float(sum(v[1] for v in pick.values())),
        "serial_s": serial,
        "missing": float(missing),
        "mean_s": mean,
        "total_s": total_s,
        "wall_min": CI_WALL_FIT[0] + CI_WALL_FIT[1] * total_s / 60,
    }


# ── CLI ──────────────────────────────────────────────────────────────────────


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def changed_from_range(repo: Path, rng: str) -> list[str]:
    out = _git(repo, "diff", "--no-renames", "--name-only", "-z", rng)
    return sorted(n for n in out.split("\0") if n)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("files", nargs="*", help="changed paths (repo-relative); otherwise --range, --files-from or --base")
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--base", help="diff base ref: base...HEAD plus the working tree and untracked files (default origin/develop)")
    ap.add_argument("--range", dest="rng", help="a git revision range, e.g. <before>..<after>")
    ap.add_argument("--files-from", help="a file of changed paths, one per line (- for stdin)")
    ap.add_argument("--explain", action="store_true", help="print why each file was picked")
    ap.add_argument("--cap-pct", type=float, default=DEFAULT_CAP_PCT,
                    help="when the closure is more than this %% of the suite's test files, print the direct tier "
                         f"(changed tests, direct importers, file/docs/route hits) instead (default {DEFAULT_CAP_PCT:g})")
    ap.add_argument("--full-closure", action="store_true",
                    help="print the whole closure however large: no cap, run-everything honoured "
                         "(the full suite belongs on lab-remote or develop CI)")
    ap.add_argument("--max-depth", type=int, help="follow imports at most N hops from a changed module (a smoke tier; default: the full closure)")
    ap.add_argument("--service-substrate", action=argparse.BooleanOptionalAction, default=True,
                    help="on a service/src/main change, also select every Python test that boots the engine substrate "
                         "(default on: the 124-run replay's one diff-caused miss was missed only without it, "
                         "nexus_rdr/258-research-17; --no-service-substrate takes the cheap route derivation instead)")
    ap.add_argument("--no-meta", action="store_true")
    ap.add_argument("--include-meta-always", action="store_true",
                    help="also list the lint/census files meta_tests.py picks, those selected only by it and those that run whatever "
                         "the diff (default: left to meta_tests.py run)")
    ap.add_argument("--no-docs", action="store_true")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--workers", type=int, help="accepted and ignored: the time estimate is CI's fit (CI_WALL_FIT), not a division by workers")
    args = ap.parse_args(argv)
    repo = args.repo.resolve()

    base = args.base
    if args.files:
        changed = args.files
    elif args.files_from:
        data = sys.stdin.read() if args.files_from == "-" else Path(args.files_from).read_text()
        changed = data.splitlines()
    elif args.rng:
        changed = changed_from_range(repo, args.rng)
        base = base or re.split(r"\.{2,3}", args.rng)[0] or None
    else:
        base = base or "origin/develop"
        try:
            mt = _load_sibling(repo, "meta_tests")
            changed = mt.changed_paths(repo, base)
        except (subprocess.CalledProcessError, FileNotFoundError) as e:
            sys.stderr.write(f"select_affected_tests: cannot diff against {base}: {e}\n")
            return 2
    sel = select(repo, changed, base=base, use_meta=not args.no_meta, use_docs=not args.no_docs,
                 use_cache=not args.no_cache, include_always=args.include_meta_always,
                 max_depth=args.max_depth, service_substrate=args.service_substrate,
                 cap_pct=None if args.full_closure else args.cap_pct)

    files = sorted(sel.files)
    if args.explain:
        sys.stdout.write(f"changed: {len(sel.changed)} path(s)\n")
        if sel.everything:
            sys.stdout.write(f"EVERYTHING: {sel.everything}\n")
        if sel.capped:
            sys.stdout.write(f"CAPPED: {sel.capped}\n")
        for f in files:
            sys.stdout.write(f"{f}\n")
            for why in sel.files[f]:
                sys.stdout.write(f"    {why}\n")
    elif sel.everything:
        sys.stdout.write("tests\n")
    else:
        for f in files:
            sys.stdout.write(f + "\n")
    if sel.everything:
        sys.stderr.write(
            f"select_affected_tests: selecting everything (prints `tests`): {sel.everything}. "
            "Run the full suite via lab-remote/lab-run, not here.\n"
        )
    if sel.capped:
        sys.stderr.write(f"select_affected_tests: {sel.capped}\n")
    for n in sel.notes:
        sys.stderr.write(f"select_affected_tests: {n}\n")
    est = estimate(repo, files, bool(sel.everything))
    if est:
        sys.stderr.write(
            f"select_affected_tests: {len(files)} file(s), ~{int(est['tests'])} recorded test(s) + {int(est['missing'])} with no "
            f"recorded time (counted at the suite mean {est['mean_s']:.2f}s each; a new parametrized test counts once); "
            f"{est['total_s']:.0f}s serial, at least {est['wall_min']:.0f} min on CI's runners (lower bound: CI's fit {CI_WALL_FIT[0]} + "
            f"{CI_WALL_FIT[1]} x serial minutes at -n 4; {LAB_RUNS} measured lab runs (n={LAB_RUNS}) took "
            f"{LAB_RUN_MULTIPLE[0]:.1f}-{LAB_RUN_MULTIPLE[1]:.1f}x this with the engine substrate on, pyrrho and baton 2026-12-16, not the replay)\n"
        )
    if files and not sel.everything:
        sys.stderr.write(
            f"select_affected_tests: run: uv run pytest -n auto <the {len(files)} path(s) on stdout> "
            "(a heavy run on a shared host goes through lab-run / lab-remote)\n"
        )
    if not files and not sel.everything:
        sys.stderr.write("select_affected_tests: nothing selected; do not run a bare pytest\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
