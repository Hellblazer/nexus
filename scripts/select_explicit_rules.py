# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: scripts/select_affected_tests.py
"""The explicit file-to-test rules of ``scripts/select_affected_tests.py``: censuses, the codex render tests, manifest readers
and the console-script test. A change to a named path selects named tests, whatever the import closure says. Split from the
selector (the 1,500-line source cap); the selector re-exports every name here. ``sel`` is the selector's ``Selection`` (anything
with ``.add(file, why)``), ``idx`` its ``Index``."""
from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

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


def _console_scripts(repo: Path, changed: list[str], sel: Any) -> None:
    named = {"pyproject.toml"} | _console_script_files(repo)
    hit = next((c for c in changed if c in named), None)
    if hit:
        for test in CONSOLE_SCRIPT_TESTS:
            sel.add(test, f"console scripts: {hit} changed and this test starts each [project.scripts] entry in a child process")


def _census(changed: list[str], sel: Any) -> None:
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


def _manifest_readers(repo: Path, idx: Any, changed: list[str], tbl: Any, is_test: Callable[[str], bool]) -> None:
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
            if is_test(f):
                tbl.add(f, f"reads {manifest} and scans its hook files; {hit} changed and may not be classified there")
