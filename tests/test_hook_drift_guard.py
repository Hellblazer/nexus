# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: RDR-095; src/nexus/hook_registry.py,src/nexus/aspect_worker.py,src/nexus/mcp/core.py
# class: A
"""RDR-095 drift guard: registered batch hooks must only be referenced
inside their definition modules and the single registration site
(``src/nexus/hook_registry.py``'s ``install_default_hooks``).

The guard catches the original debt-accretion pattern from RDR-070 + RDR-086:
new per-document batch enrichment landing as hardcoded calls in five CLI
indexer files. Every other module fires through ``HookRegistry.fire_batch``;
no third file imports or calls the hooks directly.

If this test fails on a future commit, the fix is almost always to register
a new batch hook via ``install_default_hooks`` rather than importing the
hook function in the new module.

Post-RDR-118-successor refactor: the chain dispatchers are method calls
on per-invocation ``HookRegistry`` instances rather than module-level
function calls. The AST guards below count method-call invocations
(``hooks.fire_batch(...)``, ``hooks.fire_single(...)``,
``hooks.fire_document(...)``) by attribute name.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1). The per-module ``fire_document`` counts (``DOCUMENT_HOOK_FIRE_SITES``) were pinned
exactly (no red run in the 2026-09-23..11-23 window; 8 calls in 6 files, flat; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4,
item 15). The total of calls now fails only above ``ALARM_LINE`` (10: today's 8 plus 2; T2
``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 15); below it each run prints one report line and lists every module whose
live count differs from its pin (a dropped or an extra fire site). The other guards here (symmetric fire, the MCP store_put boundary,
the allowed-files drift guards) are not counts and keep failing.
"""
from __future__ import annotations

import ast
import pathlib
import warnings

import pytest

from tests import _count_report as count

pytestmark = pytest.mark.lint

NAME = "hook_drift_guard"
KEY = "fire_document_calls"
HISTORY_ENV = "NX_HOOK_DRIFT_GUARD_HISTORY"
#: Sam's line (2026-12-04): the total of ``fire_document`` calls fails only above it.
ALARM_LINE = 10

PROJECT_ROOT = pathlib.Path(__file__).parent.parent
SRC_ROOT = PROJECT_ROOT / "src" / "nexus"

GUARDED_NAMES = frozenset({
    "taxonomy_assign_batch_hook",
})

# RDR-187 (nexus-piwya.4): the chash dual-write hook is RETIRED — the chunks
# tables ARE the chash-keyed store, so there is no derived copy left to
# dual-write. The name must not reappear anywhere in src (a reintroduction
# would silently resurrect the orphan-leak class the RDR closed). String
# literals are allowed (dropped-writes / hook_failures records carry the
# historical hook name as data).
RETIRED_HOOK_NAMES = frozenset({
    "chash_dual_write_batch_hook",
})


def test_retired_chash_dual_write_hook_is_gone_from_src() -> None:
    offenders: list[str] = []
    for path in sorted(SRC_ROOT.rglob("*.py")):
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        for name in RETIRED_HOOK_NAMES:
            for ref in _scan_file_for_hook_refs(
                    path, guarded_names=frozenset({name})):
                offenders.append(f"{rel}: {ref}")
    assert offenders == [], (
        "RDR-187 retired the chash dual-write hook — the chunks tables are "
        "the chash store; do not reintroduce a derived-copy writer: "
        + ", ".join(offenders)
    )

ALLOWED_FILES = frozenset({
    "src/nexus/mcp_infra.py",      # the definitions
    "src/nexus/hook_registry.py",  # the single registration site (install_default_hooks)
})


# RDR-089 follow-up (nexus-qeo8): the aspect-extraction enqueue hook
# is the document-grain analogue of the batch-chain guard above. The
# hook lives in `nexus.aspect_worker` (not in mcp_infra, to keep the
# infra module dependency-light), so the allow-list differs.
DOCUMENT_HOOK_GUARDED_NAMES = frozenset({
    "aspect_extraction_enqueue_hook",
})

DOCUMENT_HOOK_ALLOWED_FILES = frozenset({
    "src/nexus/aspect_worker.py",  # the definition
    "src/nexus/hook_registry.py",  # the single registration site (install_default_hooks)
})


def _scan_file_for_hook_refs(
    path: pathlib.Path,
    *,
    guarded_names: frozenset[str] = GUARDED_NAMES,
    source_module: str = "nexus.mcp_infra",
) -> list[str]:
    """Return semantic references to guarded hook names in *path*.

    Counts:
      * ``from <source_module> import <hook>``
      * ``import <source_module> ... ; <source_module>.<hook>`` attribute access
      * Bare-name references where the hook was already imported

    Excludes docstrings, comments, and string literals (which can mention
    the hook by name without coupling to it).
    """
    try:
        source = path.read_text()
    except (UnicodeDecodeError, OSError):
        return []
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return []

    refs: list[str] = []

    for node in ast.walk(tree):
        # from <source_module> import <hook>[, ...]
        if isinstance(node, ast.ImportFrom) and node.module == source_module:
            for alias in node.names:
                if alias.name in guarded_names:
                    refs.append(
                        f"line {node.lineno}: from {source_module} import {alias.name}"
                    )
        # <module>.<hook> attribute access
        elif isinstance(node, ast.Attribute) and node.attr in guarded_names:
            refs.append(f"line {node.lineno}: ...{node.attr} attribute access")
        # Bare-name reference (e.g. after `import <hook>`)
        elif isinstance(node, ast.Name) and node.id in guarded_names:
            refs.append(f"line {node.lineno}: bare reference to {node.id}")

    return refs


def test_batch_hooks_not_called_outside_allowed_files() -> None:
    """RDR-095 drift guard: no source file outside the allowlist may
    semantically reference taxonomy_assign_batch_hook or
    chash_dual_write_batch_hook. Every other module fires through
    HookRegistry.fire_batch.
    """
    offenders: dict[str, list[str]] = {}
    for py in SRC_ROOT.rglob("*.py"):
        rel = py.relative_to(PROJECT_ROOT).as_posix()
        if rel in ALLOWED_FILES:
            continue
        refs = _scan_file_for_hook_refs(py)
        if refs:
            offenders[rel] = refs

    if offenders:
        formatted = "\n".join(
            f"  {path}:\n    " + "\n    ".join(refs)
            for path, refs in sorted(offenders.items())
        )
        raise AssertionError(
            "RDR-095 drift guard: registered batch hooks may only be "
            "referenced inside src/nexus/mcp_infra.py (definitions) and "
            "src/nexus/hook_registry.py (install_default_hooks). New "
            "consumers should register via install_default_hooks in "
            "hook_registry.py and fire through HookRegistry.fire_batch. "
            f"Offenders:\n{formatted}"
        )


def test_drift_guard_catches_synthetic_offender(tmp_path: pathlib.Path) -> None:
    """The drift guard's scanner correctly flags an ImportFrom of a
    guarded hook in an arbitrary file. Pinned so the guard cannot
    regress to a no-op.
    """
    offender = tmp_path / "offender.py"
    offender.write_text(
        "from nexus.mcp_infra import taxonomy_assign_batch_hook\n"
        "taxonomy_assign_batch_hook([], 'c', [], None, None)\n"
    )
    refs = _scan_file_for_hook_refs(offender)
    assert refs, "scanner must flag a direct ImportFrom of a guarded hook"
    assert any("taxonomy_assign_batch_hook" in r for r in refs)


def test_drift_guard_ignores_docstring_mentions(tmp_path: pathlib.Path) -> None:
    """The drift guard's scanner ignores string-literal mentions of hook
    names (so docstrings, comments, and log keys cannot trigger false
    positives).
    """
    benign = tmp_path / "benign.py"
    benign.write_text(
        '"""Mentions taxonomy_assign_batch_hook in a docstring."""\n'
        "# also chash_dual_write_batch_hook in a comment\n"
        "MSG = 'see chash_dual_write_batch_hook for details'\n"
    )
    refs = _scan_file_for_hook_refs(benign)
    assert refs == [], (
        "scanner must ignore docstring/comment/string-literal mentions"
    )


# ── Symmetric-fire invariant: every CLI ingest site calls BOTH chains ────────


CLI_SITE_FILES = [
    "src/nexus/indexer.py",
    "src/nexus/code_indexer.py",
    "src/nexus/prose_indexer.py",
    "src/nexus/pipeline_stages.py",
    "src/nexus/doc_indexer.py",
]


def _count_method_calls(tree: ast.AST, attr_name: str) -> int:
    """Count Call nodes invoking ``something.<attr_name>(...)`` — i.e. the
    callee is an ``ast.Attribute`` whose ``.attr`` equals *attr_name*.

    Used to count method invocations like ``hooks.fire_batch(...)`` /
    ``ctx.hooks.fire_single(...)`` where the receiver may be a bare
    name or a chained attribute access.
    """
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr == attr_name:
            count += 1
    return count


def test_every_cli_ingest_site_fires_both_chains() -> None:
    """Both `HookRegistry.fire_batch` AND `HookRegistry.fire_single` must
    be invoked from every CLI indexer module. Pins the symmetric-fire
    coverage: a single-doc consumer registered via ``register_single``
    (e.g. RDR-089 aspect extraction) is visible from MCP store_put AND
    from every CLI ingest path.

    The test asserts a Call node count rather than text presence so
    docstring or comment mentions do not satisfy the invariant. A future
    contributor who removes either fire on a CLI site fails CI here.

    nexus-duoak.7 exemption: indexer.py's flush-grain aggregate call
    (``fire_batch(..., grain="flush")`` in ``_fire_flush_grain_hooks``)
    deliberately has NO fire_single counterpart — it re-fires only the
    flush-grain consumers (taxonomy/chash) once per upload batch; the
    per-document single chain already fired at file grain. Only calls
    passing the literal ``grain="flush"`` are excluded from the
    symmetric count; file-grain and default calls still count.
    """
    offenders: dict[str, list[str]] = {}
    for rel in CLI_SITE_FILES:
        path = PROJECT_ROOT / rel
        tree = ast.parse(path.read_text(), filename=str(path))
        batch_calls = 0
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "fire_batch"
                and not any(
                    k.arg == "grain"
                    and isinstance(k.value, ast.Constant)
                    and k.value.value == "flush"
                    for k in node.keywords
                )
            ):
                batch_calls += 1
        single_calls = _count_method_calls(tree, "fire_single")
        problems: list[str] = []
        if batch_calls == 0:
            problems.append("missing fire_batch call")
        if single_calls == 0:
            problems.append("missing fire_single call")
        if batch_calls != single_calls:
            problems.append(
                f"chain-call mismatch: {batch_calls} batch fires vs "
                f"{single_calls} single-doc fires (must match)"
            )
        if problems:
            offenders[rel] = problems

    assert not offenders, (
        "RDR-095 symmetric-fire invariant: every CLI indexer site must "
        "call both HookRegistry.fire_batch and HookRegistry.fire_single "
        "the same number of times. Offenders:\n  "
        + "\n  ".join(f"{p}: {ps}" for p, ps in sorted(offenders.items()))
    )


# ── RDR-089 document-chain call-site presence ───────────────────────────────


# Expected fire counts per module for the document-grain chain.
# Total: 9 fire-statement instances across 6 modules —
# doc_indexer.py:index_pdf has two branch tails, and indexer.py has the
# legacy PDF path plus the duoak-2C deferred-hook closure (a file
# traverses exactly one of the two).
# Mirrors CLI_SITE_FILES above plus note_write.py:fire_note_chains.
DOCUMENT_HOOK_FIRE_SITES: dict[str, int] = {
    "src/nexus/indexer.py": 1,             # _index_pdf_file (legacy path) only.
                                           # nexus-nj4ch: _fire_deferred_hooks's
                                           # fire_document call (the duoak 2C
                                           # ChunkBatcher path) was removed —
                                           # aspect_extraction_enqueue_hook is
                                           # the only default document-grain
                                           # consumer, and its enqueue is now
                                           # BATCHED once per upload batch in
                                           # _fire_flush_grain_hooks instead of
                                           # firing per file here (eliminated
                                           # ~34.7s across ~250 real T2 inserts
                                           # in this repo's own shakeout).
    "src/nexus/doc_indexer.py": 3,         # _index_document + index_pdf x2
    "src/nexus/code_indexer.py": 1,        # index_code_file
    "src/nexus/prose_indexer.py": 1,       # index_prose_file
    "src/nexus/pipeline_stages.py": 1,     # pipeline_index_pdf (post _catalog_pdf_hook)
    "src/nexus/catalog/note_write.py": 1,  # fire_note_chains: the one firing
                                           # MCP store_put, nx store put, nx memory
                                           # promote and the recovery import share
                                           # (RDR-223 Phase 2; store_put used to
                                           # fire it inline in mcp/core.py)
}


def _assess(live: dict[str, int], ledger: dict[str, int], alarm_line: int = ALARM_LINE, env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: the live total of ``fire_document`` calls against Sam's line, the pins' sum as the baseline, every module
    whose live count differs from its pin (a dropped or an extra fire site) as a report item."""
    notes = [f"file {f}: {ledger.get(f, 0)} -> {live.get(f, 0)}" for f in sorted(live.keys() | ledger.keys()) if live.get(f, 0) != ledger.get(f, 0)]
    return count.assess(
        name=NAME, key=KEY, live_total=sum(live.values()), pin=sum(ledger.values()), alarm_line=alarm_line, notes=notes,
        previous_runs=env.previous if env else (), label=env.label if env else "", unit="fire_document calls",
        context="RDR-089 P0.2, RDR-095; alarm line RDR-258 Phase 0 step 5",
        directive="Each ingest module fires HookRegistry.fire_document the documented number of times; if the wiring drifted from the "
        "P0.2 fire-site map, fix the module, or update DOCUMENT_HOOK_FIRE_SITES to the live counts above once reviewed.",
    )


def test_every_cli_ingest_site_fires_document_hook() -> None:
    """RDR-089 P0.2 wiring: each CLI ingest module + the MCP store_put boundary calls ``HookRegistry.fire_document`` the documented number
    of times (``DOCUMENT_HOOK_FIRE_SITES``). Report mode: the total fails only above ``ALARM_LINE``; a dropped or an extra fire site is a
    report item per module."""
    live = {rel: _count_method_calls(ast.parse((PROJECT_ROOT / rel).read_text(), filename=rel), "fire_document") for rel in DOCUMENT_HOOK_FIRE_SITES}
    assert sum(live.values()) > 0, "the scan found no fire_document call in any ingest module: the scan is vacuous"
    env = count.environment(KEY, HISTORY_ENV)
    outcome = _assess(live, dict(DOCUMENT_HOOK_FIRE_SITES), env=env)
    count.publish(outcome, env, KEY, "hook drift guard: fire_document sites", "hook-drift-guard")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_mcp_store_put_calls_document_hook_synchronously() -> None:
    """RDR-089 load-bearing contract (audit F1): the call to
    ``HookRegistry.fire_document`` from ``mcp/core.py:store_put`` must
    be a *plain sync* invocation. No ``await``, no ``asyncio.to_thread``
    wrapping. ``store_put`` is ``def``, not ``async def``; MCPServer
    wraps sync ``@mcp.tool()`` bodies in worker threads at the
    framework level. Routing through ``async`` here would silently
    drop the returned coroutine — exactly the original RDR-089 defect.

    Pin via AST inspection: walk every ``Call`` node whose callee
    targets ``fire_document`` (the method attr), then assert no
    enclosing parent is an ``await`` or an ``asyncio.to_thread`` call.
    """
    # RDR-223 Phase 2: store_put's document chain fires inside
    # note_write.fire_note_chains now (the one firing every note producer
    # shares), so the contract is pinned at both ends: the fire_document
    # call there, and store_put's call of fire_note_chains in mcp/core.py.
    rels = ("src/nexus/catalog/note_write.py", "src/nexus/mcp/core.py")
    trees = {
        rel: ast.parse((PROJECT_ROOT / rel).read_text(), filename=rel) for rel in rels
    }

    # Build child→parent map for ancestry checks.
    parents: dict[int, ast.AST] = {}
    for tree in trees.values():
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[id(child)] = parent

    def _is_doc_hook_call(node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        # hooks.fire_document(...) — Attribute access on a name/attribute receiver
        if isinstance(node.func, ast.Attribute):
            return node.func.attr in {"fire_document", "fire_note_chains"}
        # fire_note_chains(...) — the shared firing, called by name
        return isinstance(node.func, ast.Name) and node.func.id == "fire_note_chains"

    def _is_to_thread_call(node: ast.AST) -> bool:
        if not isinstance(node, ast.Call):
            return False
        # asyncio.to_thread(...) — Attribute access
        if isinstance(node.func, ast.Attribute) and node.func.attr == "to_thread":
            return True
        if isinstance(node.func, ast.Name) and node.func.id == "to_thread":
            return True
        return False

    doc_hook_calls = [
        (rel, node)
        for rel, tree in trees.items()
        for node in ast.walk(tree)
        if _is_doc_hook_call(node)
    ]
    # Non-vacuity: the firing exists at both ends, so this cannot pass by
    # having found nothing to check.
    for rel in rels:
        assert any(r == rel for r, _n in doc_hook_calls), (
            f"no fire_document / fire_note_chains call found in {rel}"
        )

    offending_calls: list[str] = []
    for rel, node in doc_hook_calls:
        # Walk up from this call to ensure no ancestor is await or to_thread.
        cur: ast.AST | None = node
        line = getattr(node, "lineno", 0)
        depth = 0
        while cur is not None and depth < 20:
            cur = parents.get(id(cur))
            if cur is None:
                break
            if isinstance(cur, ast.Await):
                offending_calls.append(
                    f"{rel} line {line}: document chain wrapped in await"
                )
                break
            if _is_to_thread_call(cur):
                offending_calls.append(
                    f"{rel} line {line}: document chain routed through "
                    f"asyncio.to_thread"
                )
                break
            depth += 1

    assert not offending_calls, (
        "RDR-089 sync-all-the-way-down contract (audit F1): "
        "HookRegistry.fire_document at MCP store_put must be a plain "
        "synchronous call. await / asyncio.to_thread wrapping silently "
        "drops the dispatch (store_put is `def`, not `async def`). "
        "Offenders:\n  " + "\n  ".join(offending_calls)
    )


# ── Document-chain GUARDED_NAMES wave 2 (nexus-qeo8) ─────────────────────────


def test_document_hook_not_called_outside_aspect_worker_and_install_default() -> None:
    """RDR-089 follow-up drift guard: the document-grain hook
    ``aspect_extraction_enqueue_hook`` may only be referenced inside
    its definition module (``src/nexus/aspect_worker.py``) and the
    single registration site (``src/nexus/hook_registry.py``). Every
    other module fires through ``HookRegistry.fire_document`` — the
    framework dispatches.

    The same anti-pattern caught by the batch-chain guard above:
    a future contributor who imports the hook directly to call it
    inline (e.g. to "make extraction synchronous in this one path")
    re-introduces the synchronous-extraction bottleneck the P1.3
    spike specifically retired. The fix is always to fire through
    the chain dispatcher, not to import the hook.
    """
    offenders: dict[str, list[str]] = {}
    for py in SRC_ROOT.rglob("*.py"):
        rel = py.relative_to(PROJECT_ROOT).as_posix()
        if rel in DOCUMENT_HOOK_ALLOWED_FILES:
            continue
        refs = _scan_file_for_hook_refs(
            py,
            guarded_names=DOCUMENT_HOOK_GUARDED_NAMES,
            source_module="nexus.aspect_worker",
        )
        if refs:
            offenders[rel] = refs

    if offenders:
        formatted = "\n".join(
            f"  {path}:\n    " + "\n    ".join(refs)
            for path, refs in sorted(offenders.items())
        )
        raise AssertionError(
            "RDR-089 follow-up drift guard: "
            "aspect_extraction_enqueue_hook may only be referenced "
            "inside src/nexus/aspect_worker.py (definition) and "
            "src/nexus/hook_registry.py (registration). New consumers "
            "should fire through HookRegistry.fire_document. "
            "Offenders:\n" + formatted
        )


def test_document_hook_drift_guard_catches_synthetic_offender(
    tmp_path: pathlib.Path,
) -> None:
    """The drift-guard scanner correctly flags an ImportFrom of the
    aspect-worker hook in an arbitrary file. Pinned so this guard
    cannot regress to a no-op."""
    offender = tmp_path / "offender.py"
    offender.write_text(
        "from nexus.aspect_worker import aspect_extraction_enqueue_hook\n"
        "aspect_extraction_enqueue_hook('/p', 'knowledge__delos', '')\n"
    )
    refs = _scan_file_for_hook_refs(
        offender,
        guarded_names=DOCUMENT_HOOK_GUARDED_NAMES,
        source_module="nexus.aspect_worker",
    )
    assert refs, "scanner must flag a direct ImportFrom of the guarded hook"
    assert any("aspect_extraction_enqueue_hook" in r for r in refs)


# ── nexus-9099 + nexus-jgzl: T3-write CLI parity guard ─────────────────────
#
# RDR-095 established symmetric-fire for the bulk indexer modules
# (test_every_cli_ingest_site_fires_both_chains above). nexus-9099
# discovered that ``nx store put``, ``nx memory promote``, and
# ``nx store import`` shipped without firing any chain — three CLI
# T3-write paths that the bulk-indexer guard couldn't reach because
# they live in ``commands/`` and ``exporter.py``, not the indexer
# files. The fix wires those three paths through ``fire_store_chains``
# (now ``HookRegistry.fire_store_chains``). This guard ensures any
# future CLI T3-write path also fires the chains: a function that
# calls ``X.put(collection=...)`` or
# ``X.upsert_chunks_with_embeddings(collection_name=...)`` in
# ``src/nexus/commands/`` or ``src/nexus/exporter.py`` must also call
# ``fire_store_chains`` (the method) in the same function body.
#
# The kwarg-shape heuristic is what distinguishes T3 writes from T2
# writes:
#   * ``T3Database.put`` is always called with ``collection=`` (T3
#     ChromaDB collection name).
#   * ``T2Database.put`` is called with ``project=`` (project namespace).
#   * ``T3Database.upsert_chunks_with_embeddings`` always takes
#     ``collection_name=``.
# So matching on ``X.put(collection=...)`` plus the upsert variant
# catches every T3 write and skips T2 writes without an allow-list.

T3_WRITE_PARITY_FILES: list[str] = [
    # All commands/*.py modules can host CLI T3 writes; scan them all
    # so a future contributor adding a new write command is caught.
    *sorted(
        str(p.relative_to(PROJECT_ROOT))
        for p in (SRC_ROOT / "commands").glob("*.py")
        if p.name != "__init__.py"
    ),
    # Library module that backs ``nx store import``.
    "src/nexus/exporter.py",
    # RDR-223 Phase 2: the note producers that are not command modules. MCP
    # ``store_put`` and the recovery-bundle import write through ``put_note``
    # like ``nx store put`` and ``nx memory promote`` do.
    "src/nexus/mcp/core.py",
    "src/nexus/catalog/recovery_bundle.py",
    # RDR-209 Phase 3 (nexus-1gdv0.2): gate-rollup writes its archives and pointer through put_note.
    "src/nexus/memory_curate/gate_rollup.py",
]


def _function_writes_to_t3(func: ast.AST) -> bool:
    """True if *func* contains a call shaped like a T3 write.

    Recognised shapes:

    * ``X.put(collection=…)`` — the T3Database.put signature.
      T2Database.put uses ``project=…`` and is correctly skipped.
    * ``X.upsert_chunks_with_embeddings(collection_name=…)`` — bulk
      import write; the only caller is exporter.import_collection.
    * ``put_note(…)`` — the note writer (RDR-223 Phase 2, nexus-z0o2p.12):
      the one function ``nx store put``, ``nx memory promote``, MCP
      ``store_put`` and the recovery import write a note through. It
      replaced the ``X.put(collection=…)`` shape in all four, so without
      this shape a note producer that fires nothing is invisible here.
    """
    for sub in ast.walk(func):
        if not isinstance(sub, ast.Call):
            continue
        if isinstance(sub.func, ast.Name) and sub.func.id == "put_note":
            return True
        if not isinstance(sub.func, ast.Attribute):
            continue
        attr = sub.func.attr
        if attr == "put_note":
            return True
        kwarg_names = {kw.arg for kw in sub.keywords if kw.arg}
        if attr == "put" and "collection" in kwarg_names:
            return True
        if (
            attr == "upsert_chunks_with_embeddings"
            and "collection_name" in kwarg_names
        ):
            return True
    return False


#: nexus-8g79.1 helpers that wrap ``fire_store_chains`` so the AST
#: guard recognises an indirect call as parity-compliant. Add the
#: wrapper's bare name here when extracting a new helper.
_FIRE_STORE_CHAINS_WRAPPERS: frozenset[str] = frozenset({
    "fire_store_chains",
    # exporter.py: groups by meta["doc_id"] then fires per-group (4.32.5).
    "_fire_store_chains_grouped_by_doc",
    # catalog/note_write.py (RDR-223 Phase 2): the note producers' one firing of
    # the three chains for a stored note.
    "fire_note_chains",
})


def _function_calls_fire_store_chains(func: ast.AST) -> bool:
    """True if *func* contains a Call to ``fire_store_chains`` or a
    recognised wrapper from ``_FIRE_STORE_CHAINS_WRAPPERS``.
    """
    for sub in ast.walk(func):
        if not isinstance(sub, ast.Call):
            continue
        if isinstance(sub.func, ast.Name) and sub.func.id in _FIRE_STORE_CHAINS_WRAPPERS:
            return True
        if (
            isinstance(sub.func, ast.Attribute)
            and sub.func.attr in _FIRE_STORE_CHAINS_WRAPPERS
        ):
            return True
    return False


def test_every_cli_t3_write_function_fires_store_chains() -> None:
    """Every function in commands/*.py and exporter.py that writes to T3
    must also call ``fire_store_chains`` in the same function body.

    nexus-9099 (RDR-095 follow-up): the bulk-indexer drift guard
    (``test_every_cli_ingest_site_fires_both_chains``) doesn't cover
    CLI command modules. This guard closes that gap so any future
    write path gets caught at CI time, not at silent-corruption time.
    """
    offenders: list[str] = []
    for rel in T3_WRITE_PARITY_FILES:
        path = PROJECT_ROOT / rel
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not _function_writes_to_t3(node):
                continue
            if not _function_calls_fire_store_chains(node):
                offenders.append(f"{rel}::{node.name}")

    assert not offenders, (
        "nexus-9099 + RDR-095 invariant: every CLI/library function that writes "
        "to T3 (via X.put(collection=...) or X.upsert_chunks_with_embeddings) "
        "must call fire_store_chains in the same function so the post-store "
        "hook chains fire from CLI ingest paths. Offenders:\n  "
        + "\n  ".join(offenders)
    )


def test_t3_write_helper_detects_known_shapes() -> None:
    """Sanity: the helper recognises the canonical T3-write call shapes
    and skips T2-write call shapes. If this test ever flips, the
    parity guard above silently stops catching regressions.
    """
    snippets = {
        # Should be detected (T3 write):
        "t3_put_kw": ("def f():\n    db.put(collection=c, content=x)\n", True),
        "t3_put_self_kw": (
            "def f():\n    self._t3.put(collection=c, content=x)\n", True,
        ),
        "upsert_kw": (
            "def f():\n    db.upsert_chunks_with_embeddings("
            "collection_name=c, ids=ids, documents=docs)\n",
            True,
        ),
        # Should NOT be detected (T2 write or unrelated):
        "t2_put_kw": (
            "def f():\n    db.put(project=p, title=t, content=x)\n", False,
        ),
        "no_call": ("def f():\n    pass\n", False),
        "positional_put": (
            "def f():\n    db.put(c, x)\n", False,
        ),
        # RDR-223 Phase 2: the note writer is a T3 write shape too.
        "put_note_name": (
            "def f():\n    out = put_note(content=c, collection=col)\n", True,
        ),
        "put_note_attr": (
            "def f():\n    out = note_write.put_note(content=c, collection=col)\n", True,
        ),
        "put_note_mention_only": (
            "def f():\n    # put_note(content=c)\n    return 'put_note'\n", False,
        ),
    }
    for name, (src, expected) in snippets.items():
        tree = ast.parse(src)
        func = tree.body[0]
        actual = _function_writes_to_t3(func)
        assert actual is expected, (
            f"_function_writes_to_t3 mis-classified {name!r}: "
            f"expected {expected}, got {actual}"
        )


def test_a_note_producer_that_fires_nothing_is_an_offender() -> None:
    """RDR-223 Phase 2: a function that writes a note through ``put_note`` and
    never fires the chains fails the parity guard above; one that fires them
    through ``fire_note_chains`` passes. Applied here to synthetic functions
    with the same two predicates the guard uses."""
    silent = ast.parse(
        "def producer():\n    out = put_note(content=c, collection=col)\n    return out\n"
    ).body[0]
    firing = ast.parse(
        "def producer():\n    out = put_note(content=c, collection=col)\n"
        "    fire_note_chains(out, c)\n"
    ).body[0]
    assert _function_writes_to_t3(silent) and not _function_calls_fire_store_chains(silent)
    assert _function_writes_to_t3(firing) and _function_calls_fire_store_chains(firing)


def test_the_parity_guard_reaches_every_note_producer() -> None:
    """Non-vacuity for the put_note shape: the four note producers are all inside
    the files the parity guard scans, each is seen as a T3 write, and each fires
    through a recognised wrapper."""
    seen: dict[str, bool] = {}
    for rel in T3_WRITE_PARITY_FILES:
        path = PROJECT_ROOT / rel
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            uses_put_note = any(
                isinstance(c, ast.Call)
                and ((isinstance(c.func, ast.Name) and c.func.id == "put_note")
                     or (isinstance(c.func, ast.Attribute) and c.func.attr == "put_note"))
                for c in ast.walk(node)
            )
            if uses_put_note:
                assert _function_writes_to_t3(node)
                seen[f"{rel}::{node.name}"] = _function_calls_fire_store_chains(node)
    assert seen == {
        "src/nexus/commands/memory.py::promote_cmd": True,
        "src/nexus/commands/store.py::put_cmd": True,
        "src/nexus/mcp/core.py::store_put": True,
        "src/nexus/catalog/recovery_bundle.py::_default_import_doc": True,
        "src/nexus/memory_curate/gate_rollup.py::store_note": True,  # RDR-209 Phase 3 (nexus-1gdv0.2)
    }, seen
