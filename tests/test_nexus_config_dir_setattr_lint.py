# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
# owner: test-harness
# guards: nexus-78blw; src/nexus
# class: A
"""Repo-wide lint: no NEW ``monkeypatch.setattr``/``mock.patch`` on
``nexus_config_dir`` in ``tests/``, and a tracked count of the ``from
nexus.config import nexus_config_dir`` by-value imports in ``src/nexus/``.

THE DEFECT CLASS (nexus-78blw, T2 ``nexus/gc-purge-marker-xdist-leak-
2026-08-20``): a consumer module that does ``from nexus.config import
nexus_config_dir`` AT MODULE LEVEL captures the function BY VALUE, once,
at first import. ``nexus_config_dir()`` itself just reads
``NEXUS_CONFIG_DIR`` from the environment each call (``config.py:492``)
-- so patching the real attribute has no lasting effect on a module-level
import UNLESS that consumer happens to be first-imported while the patch
is active. When a test does::

    monkeypatch.setattr("nexus.config.nexus_config_dir", lambda: tmp_path)

and, inside that patched window, some OTHER module is first-imported
(directly or via a deferred/lazy import chain), that module's own
module-level copy of ``nexus_config_dir`` is bound to the TEST's lambda
forever after -- ``monkeypatch`` teardown restores ``nexus.config``'s
attribute, but has no idea the lambda leaked into a second module's
namespace. Every later call in that worker process, from ANY test,
resolves against the dead test's ``tmp_path``. Hit twice: ``tests/
test_false_clean_diagnostics_service_mode.py:395-407`` (v7.11.0, PR
#1467) and ``tests/test_doctor_cmd.py:33`` -> ``src/nexus/
gc_purge_marker.py`` (fixed 2026-08-20).

THE FIX, applied to 48 test sites in the nexus-78blw sweep (45
``monkeypatch.setattr`` + 3 ``unittest.mock.patch`` sites) plus 5 more in
the nexus-grg79 follow-up (1 ``monkeypatch.setattr`` + 4
``unittest.mock.patch`` sites, once their consumers' own src/ module-level
imports were converted -- see below): replace the ``setattr``/``patch``
with ``monkeypatch.setenv("NEXUS_CONFIG_DIR", str(X))`` (or, for a bare
context-manager ``patch(...)`` with no ``monkeypatch`` fixture in scope,
``patch.dict(os.environ, {"NEXUS_CONFIG_DIR": str(X)})``, the equivalent
for that idiom). ``nexus_config_dir()`` reads the env var fresh on every
call regardless of which module's namespace holds the reference, so
env-based patching is immune to the by-value-capture class entirely --
there is no "module.copy" to poison. The sites that remain as
``setattr``/``patch`` on ``nexus_config_dir`` are exempted for one
reason -- see ``_SETATTR_EXEMPT`` below for the per-entry detail: each is
a deliberate regression pin for the leak mechanism ITSELF (proving a
consumer resolves through ``nexus.config`` at call time, not a frozen
import). Converting these to ``setenv`` would make them incapable of
ever catching the bug they exist to catch, since ``setenv`` cannot
distinguish a correctly-resolving consumer from one whose module-level
import already captured the REAL (unpoisoned) function -- this is also
why nexus-grg79's own 4 new regression pins (one src/ module apiece) had
to add exactly ONE new exempted site: every genuine reproduction of this
defect class necessarily patches ``nexus.config.nexus_config_dir`` at
least once, so the 4 pins share ONE physical ``monkeypatch.setattr`` call
site (a context-manager helper) rather than exempting four.

nexus-grg79 (T2 ``nexus/78blw-dev-notes-2026-08-21``) converted the 4
formerly-exempted CONSUMER-side sites (``nexus.commands.daemon.
nexus_config_dir`` x4 / ``aw.nexus_config_dir`` x1) to ``setenv``/
``patch.dict`` now that Sweep 2's 4 module-level by-value imports are
fixed (module-attribute access via ``_config.nexus_config_dir()``) --
env-based patching now reaches every consumer regardless of import
order, so the consumer-attribute seam is no longer needed.

TWO SEPARATE SWEEPS in this file:

1. ``test_no_new_nexus_config_dir_setattr`` -- a ratchet over every
   ``monkeypatch.setattr``/``mock.patch``/``mock.patch.object`` call in
   ``tests/`` that targets ``nexus_config_dir`` (dotted-string form or
   two-arg attribute form). Exact-equality ceiling, mirroring
   ``tests/test_pipefail_early_exit_consumer_lint.py`` /
   ``tests/test_mode_declarations_are_explicit.py``: this set may only
   SHRINK (a site gets converted to ``setenv``) or grow with a new,
   individually-documented entry AND a conscious ceiling bump in the
   same diff.
2. ``test_module_level_by_value_import_count`` /
   ``test_module_level_by_value_imports_are_tracked`` -- an AST census
   of ``from nexus.config import nexus_config_dir`` in ``src/nexus/``,
   split by MODULE-LEVEL (the genuinely vulnerable shape -- captured
   once at import time, exactly the ``gc_purge_marker.py`` bug class)
   vs. function-scoped/deferred (safe: Python re-executes a
   function-local import statement, and therefore re-resolves the
   CURRENT ``nexus.config.nexus_config_dir``, on every call -- this repo
   marks these ``# noqa: PLC0415`` throughout, and the census confirms
   they are not the same defect). Both counts are tracked ratchets so a
   NEW module-level by-value import cannot land silently. The 4 that
   were in the tree when this lint was authored (fix pattern: ``from
   nexus import config as _config`` + ``_config.nexus_config_dir()``,
   the pattern ``gc_purge_marker.py`` / ``commands/t3.py`` /
   ``commands/_helpers.py`` already use) were converted by the
   nexus-grg79 follow-up -- the allowlist is now EMPTY (ceiling 0);
   converting them had been OUT OF SCOPE for the dispatch that authored
   this lint only (fenced to test files
   + this new lint file only; see nexus-78blw comment thread) and is
   left for a follow-up bead.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1). Incident answered: the exact totals made +/-1 churn a red develop run (4 in the
2026-09-23..11-23 window, 87 vs 86; the total moved 12 times, net 0; T2 ``nexus/rdr258-phase0-first-report-2026-12-03`` section 4,
item 5). Two counts now fail only above their line (T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 5): the total
of by-value imports above ``TOTAL_ALARM_LINE`` (88, its window high; baseline ``_TOTAL_BY_VALUE_IMPORT_BASELINE``) and the setattr
exemptions above ``EXEMPT_ALARM_LINE`` (5; baseline ``_SETATTR_EXEMPT_CEILING``). Below its line each prints a report line with the move.
A stale exemption (an anchor that no longer resolves or names a live call) is a report item on the exemptions line. Kept failing, as defects and not counts: an unexempted setattr site and a module-level by-value import.
"""

from __future__ import annotations

import ast
import warnings
from pathlib import Path

import pytest

from tests import _count_report as count
from tests._lint_line_anchor import resolve_anchor, resolve_ledger

pytestmark = [pytest.mark.lint, pytest.mark.class_a]

TOTAL_NAME = "nexus_config_dir_by_value_imports"
EXEMPT_NAME = "nexus_config_dir_setattr_exemptions"
TOTAL_HISTORY_ENV = "NX_CONFIG_DIR_BY_VALUE_HISTORY"
EXEMPT_HISTORY_ENV = "NX_CONFIG_DIR_SETATTR_EXEMPT_HISTORY"
#: Sam's lines (2026-12-04): each count fails only above its own.
TOTAL_ALARM_LINE = 88
EXEMPT_ALARM_LINE = 5

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src" / "nexus"
TESTS_ROOT = REPO_ROOT / "tests"

_TARGET = "nexus_config_dir"


def _iter_py_files(root: Path) -> list[Path]:
    """Every tracked ``*.py`` under *root*, skipping the stale captured-log
    snapshot directory (``tests/containers/out/``) -- those files are CI
    output artifacts checked into the tree, not live pytest sources, and
    a stale ``monkeypatch.setattr`` string inside a log line is not a
    violation of anything.
    """
    return sorted(
        p for p in root.rglob("*.py") if "containers/out" not in p.as_posix()
    )


# ── Sweep 1: tests/ setattr/patch targeting nexus_config_dir ───────────────


def _setattr_hits(path: Path) -> list[tuple[int, str]]:
    """Return ``(1-based lineno, source snippet)`` for every site in *path*
    that patches ``nexus_config_dir``, in any recognized shape:

    - dotted-string target: ``monkeypatch.setattr("nexus.config.
      nexus_config_dir", ...)`` / ``mock.patch("...nexus_config_dir", ...)``
    - two-arg attribute target: ``monkeypatch.setattr(TARGET,
      "nexus_config_dir", ...)`` / ``mock.patch.object(TARGET,
      "nexus_config_dir", ...)`` -- regardless of what ``TARGET`` is,
      since the two-arg form is exactly the shape used both by sites that
      alias ``nexus.config`` (``init_mod._config``) and by sites that
      patch a CONSUMER module's own by-value-captured copy directly
      (``aw.nexus_config_dir``) -- both are in scope for this sweep; the
      legitimate uses are individually allowlisted below, not exempted
      by shape.
    - direct attribute ASSIGNMENT: ``nexus.config.nexus_config_dir = ...``
      (nexus-grg79 comment thread) -- the non-context-manager form of the
      same by-value-capture hazard; ``monkeypatch``/``mock.patch`` at
      least restore the original attribute on teardown, a bare assignment
      restores nothing at all, so this shape is strictly worse and must
      not become a silent escape hatch from Sweep 1.
    - ``mock.patch.multiple(TARGET, nexus_config_dir=...)`` kwarg form
      (nexus-grg79 comment thread) -- the multi-attribute cousin of
      ``patch.object``; a ``nexus_config_dir=`` keyword here is the exact
      same hazard as the two-arg ``patch.object`` form above, just spread
      across ``patch.multiple``'s kwargs instead of positional args.

    Neither of the last two shapes existed anywhere in the tree as of
    nexus-grg79 -- detection is proven via the synthetic-input
    falsification tests below (``test_setattr_detector_catches_direct_
    assignment`` / ``test_setattr_detector_catches_patch_multiple_kwarg``),
    not via any real hit in this repo.
    """
    try:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    hits: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Attribute) and target.attr == _TARGET:
                    snippet = (ast.get_source_segment(text, node) or "").splitlines()[0]
                    hits.append((node.lineno, snippet.strip()))
                    break
            continue
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        call_name = func.attr if isinstance(func, ast.Attribute) else (
            func.id if isinstance(func, ast.Name) else None
        )
        if call_name == "multiple":
            if any(kw.arg == _TARGET for kw in node.keywords):
                snippet = (ast.get_source_segment(text, node) or "").splitlines()[0]
                hits.append((node.lineno, snippet.strip()))
            continue
        if call_name not in ("setattr", "patch", "object"):
            continue
        args = node.args
        if not args:
            continue
        first = args[0]
        matched = False
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            if first.value == _TARGET or first.value.endswith(f".{_TARGET}"):
                matched = True
        if not matched and len(args) >= 2:
            second = args[1]
            if isinstance(second, ast.Constant) and second.value == _TARGET:
                matched = True
        if matched:
            snippet = (ast.get_source_segment(text, node) or "").splitlines()[0]
            hits.append((node.lineno, snippet.strip()))
    return hits


def _all_setattr_hits() -> dict[str, list[tuple[int, str]]]:
    out: dict[str, list[tuple[int, str]]] = {}
    for path in _iter_py_files(TESTS_ROOT):
        hits = _setattr_hits(path)
        if hits:
            out[path.relative_to(REPO_ROOT).as_posix()] = hits
    return out


# Ratchet exemption set (mirrors tests/test_pipefail_early_exit_consumer_
# lint.py's `_PIPEFAIL_EARLY_EXIT_EXEMPT` / tests/
# test_mode_declarations_are_explicit.py's `_MODE_LINT_EXCLUDE_NODEIDS`):
# (relative/path.py, content-anchor) -> may only SHRINK (site converted
# to `monkeypatch.setenv("NEXUS_CONFIG_DIR", ...)`) or grow with a new,
# individually-documented entry AND a conscious ceiling bump in the same
# diff. Every entry below is a REAL, confirmed instance deliberately NOT
# converted, because it deliberately tests the by-value-capture mechanism
# itself -- nexus-grg79 converted the OTHER reason this set used to carry
# entries for (a consumer's own unfixed module-level by-value import,
# see `_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT` below, now empty), so every
# remaining entry here is a genuine mechanism regression pin.
#
# CONTENT-KEYED, not line-keyed (nexus-vkpr3): the anchor is the exempted
# call's own stripped source text PLUS its nearest preceding non-blank
# line (the mandatory two-line convention -- see
# `tests._lint_line_anchor`'s MANDATORY TWO-LINE MINIMUM section),
# resolved to its CURRENT line number by
# `tests._lint_line_anchor.resolve_anchor` on every run -- see that
# module's docstring for the defect this closes and why a line number is
# the wrong key. An insertion above one of these three sites no longer
# requires retargeting anything.
_SETATTR_EXEMPT: frozenset[tuple[str, tuple[str, ...]]] = frozenset({
    # test_marker_path_resolves_config_dir_at_call_time: the regression pin
    # for the ORIGINAL gc_purge_marker.py incident. It deliberately patches
    # nexus.config.nexus_config_dir, importlib.reload()s the consumer
    # INSIDE that patched window (simulating a first-import-under-patch),
    # then asserts the consumer follows NEXUS_CONFIG_DIR again once the
    # patch is undone. Converting to setenv would make this test incapable
    # of ever catching a by-value-capture regression -- setenv cannot
    # distinguish a consumer that resolves through nexus.config at call
    # time from one whose module-level import already captured the real
    # (unpoisoned) function; only literally replacing the function object
    # and observing whether the replacement propagates proves the shape.
    (
        "tests/test_health_service_checks.py",
        (
            "with pytest.MonkeyPatch.context() as mp:",
            'mp.setattr("nexus.config.nexus_config_dir", lambda: poisoned)',
        ),
    ),
    # test_backfill_state_path_uses_config_module_attr_not_frozen_import:
    # same class, for nexus.commands.t3._backfill_state_path(). Proves the
    # consumer reads nexus.config.nexus_config_dir via module-attribute
    # access (`_config.nexus_config_dir()`) rather than a `from nexus.config
    # import nexus_config_dir` binding captured once at t3.py's own import
    # time -- same reasoning as the entry above.
    (
        "tests/commands/test_t3_backfill_state_path.py",
        (
            'fake_dir = tmp_path / "patched-config-dir"',
            'monkeypatch.setattr(nexus_config_mod, "nexus_config_dir", lambda: fake_dir)',
        ),
    ),
    # tests/test_nexus_config_dir_call_time_resolution.py's
    # `_poisoned_then_reloaded` helper (nexus-grg79): the SAME regression-
    # pin mechanism as the two entries above, applied to the 4 consumers
    # nexus-78blw's census found with an unfixed MODULE-LEVEL by-value
    # import (aspect_worker.py, commands/daemon.py, migration/state.py,
    # console/routes/health.py). Deliberately factored to ONE shared
    # context-manager call site instead of one per consumer -- every
    # genuine reproduction of this defect class necessarily patches
    # nexus.config.nexus_config_dir at least once, so sharing the helper
    # keeps this ratchet's growth to +1 for 4 new regression pins instead
    # of +4.
    (
        "tests/test_nexus_config_dir_call_time_resolution.py",
        (
            "with pytest.MonkeyPatch.context() as mp:",
            'mp.setattr("nexus.config.nexus_config_dir", lambda: poisoned)',
        ),
    ),
})
_SETATTR_EXEMPT_CEILING = 3


def _resolve_setattr_exempt() -> tuple[dict[str, dict[int, tuple[str, ...]]], list[str]]:
    """Resolve every ``_SETATTR_EXEMPT`` content anchor to its CURRENT
    live line number (nexus-vkpr3). Returns ``(by_file, problems)`` --
    see ``tests._lint_line_anchor.resolve_anchor``'s docstring for STALE
    vs AMBIGUOUS."""
    items = [(rel, content, content) for (rel, content) in _SETATTR_EXEMPT]
    resolved, problems = resolve_ledger(REPO_ROOT, items)
    by_file: dict[str, dict[int, tuple[str, ...]]] = {}
    for rel, lineno, content in resolved:
        by_file.setdefault(rel, {})[lineno] = content
    return by_file, problems


def test_no_new_nexus_config_dir_setattr() -> None:
    exempt_by_file, _problems = _resolve_setattr_exempt()
    hits = _all_setattr_hits()
    flat: list[str] = []
    for rel, entries in sorted(hits.items()):
        exempt_linenos = set(exempt_by_file.get(rel, {}))
        for lineno, snippet in entries:
            if lineno in exempt_linenos:
                continue
            flat.append(f"{rel}:{lineno}  {snippet}")
    assert not flat, (
        "The following test sites patch `nexus_config_dir` via setattr/"
        "patch rather than `monkeypatch.setenv(\"NEXUS_CONFIG_DIR\", "
        "str(...))` (nexus-78blw -- by-value imports elsewhere in src/ "
        "capture a setattr'd lambda across the rest of the worker "
        "process; setenv is immune since it reads fresh every call):\n  "
        + "\n  ".join(flat)
        + "\n\nFix: convert to `monkeypatch.setenv(\"NEXUS_CONFIG_DIR\", "
        "str(X))`. If the site deliberately tests the by-value-capture "
        "mechanism itself (proving a consumer resolves nexus_config_dir "
        "at call time rather than import time), add it to `_SETATTR_"
        "EXEMPT` above with a documented reason and bump `_SETATTR_"
        "EXEMPT_CEILING` in the same diff."
    )


def _assess(name: str, live: int, baseline: int, alarm_line: int, unit: str, directive: str,
            env: count.Environment | None = None, stale: list[str] = ()) -> count.Assessment:
    """One count's verdict: *live* against Sam's line, *baseline* as the pin, the move (a rise or a fall) as the report item."""
    return count.assess(
        name=name, key=name, live_total=live, pin=baseline, alarm_line=alarm_line, unit=unit,
        notes=[*count.moves("count", {name: live}, {name: baseline}), *stale], previous_runs=env.previous if env else (),
        label=env.label if env else "", context="nexus-78blw; alarm line RDR-258 Phase 0 step 5", directive=directive,
    )


def _settle(name: str, history_env: str, live: int, baseline: int, alarm_line: int, unit: str, directive: str,
            stale: list[str] = ()) -> None:
    env = count.environment(name, history_env)
    outcome = _assess(name, live, baseline, alarm_line, unit, directive, env, stale)
    count.publish(outcome, env, name, unit, "config-dir-setattr-lint")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_setattr_exempt_count_is_within_its_alarm_line() -> None:
    """Fails only above ``EXEMPT_ALARM_LINE``; a rise or a fall against ``_SETATTR_EXEMPT_CEILING`` and every stale exemption are
    report items."""
    _settle(EXEMPT_NAME, EXEMPT_HISTORY_ENV, len(_SETATTR_EXEMPT), _SETATTR_EXEMPT_CEILING, EXEMPT_ALARM_LINE, "setattr exemptions",
            "Each exemption is a deliberate regression pin of the leak mechanism; review the new ones, then set "
            "_SETATTR_EXEMPT_CEILING to the live count.", stale=_stale_exemptions())


def _stale_exemptions() -> list[str]:
    """Each ``_SETATTR_EXEMPT`` entry that no longer matches the tree (nexus-vkpr3: its content anchor is STALE or AMBIGUOUS, or it
    resolves to a line that no longer names a live setattr/patch call on ``nexus_config_dir``). A stale entry is a free,
    unrationalised exclusion slot: a report item below the line (RDR-258)."""
    by_file, problems = _resolve_setattr_exempt()
    live_keys = {f"{rel}:{lineno}" for rel, entries in _all_setattr_hits().items() for lineno, _ in entries}
    dead = sorted(f"{rel}:{n}" for rel, linenos in by_file.items() for n in linenos if f"{rel}:{n}" not in live_keys)
    return [f"stale exemption: {p}" for p in problems] + [f"stale exemption {d}: no longer names a live setattr/patch call" for d in dead]


def test_setattr_exempt_anchor_survives_insertion_above_it(tmp_path: Path) -> None:
    """nexus-vkpr3 regression, against THIS file's real scanner
    (``_setattr_hits``): inserting a line above an exempted setattr call
    must not silently move the exemption onto a different, unreviewed
    setattr call that happens to shift into the old stored line number."""
    sample = tmp_path / "sample.py"
    original = (
        "def test_decoy(mp):\n"
        '    mp.setattr("nexus.config.nexus_config_dir", lambda: decoy_dir)\n'
        "\n"
        "def test_exempted(mp):\n"
        '    mp.setattr("nexus.config.nexus_config_dir", lambda: poisoned)\n'
    )
    sample.write_text(original, encoding="utf-8")

    exempted_content = (
        'mp.setattr("nexus.config.nexus_config_dir", lambda: poisoned)',
    )
    lineno, err = resolve_anchor(tmp_path, "sample.py", exempted_content)
    assert (lineno, err) == (5, "")

    hits_before = _setattr_hits(sample)
    assert [ln for ln, _ in hits_before] == [2, 5]

    # Insert exactly enough lines above both calls to shift the decoy
    # call (originally line 2) onto the exempted entry's OLD stored line
    # number (5) -- the shift is derived from the fixture's own line
    # numbers, never hardcoded, since a hardcoded offset is exactly the
    # arithmetic hazard this whole ledger conversion exists to avoid.
    shift = lineno - hits_before[0][0]
    assert shift > 0
    modified = "\n".join(f"# inserted {i}" for i in range(shift)) + "\n" + original
    sample.write_text(modified, encoding="utf-8")

    hits_after = _setattr_hits(sample)
    linenos_after = [ln for ln, _ in hits_after]
    assert linenos_after[0] == 5, (
        "fixture stopped demonstrating the hazard -- the decoy call must "
        "now sit at the exempted entry's old stored line number (5)"
    )

    # A stale line-number key (5) would now silently exempt the DECOY
    # call. The content anchor instead resolves to the real, shifted
    # exempted call and nothing else.
    lineno, err = resolve_anchor(tmp_path, "sample.py", exempted_content)
    assert err == ""
    assert lineno == 5 + shift
    assert lineno != 5  # never the decoy's (post-shift) line


# ── Sweep 2: src/nexus/ module-level by-value imports ──────────────────────


def _classify_import_sites(path: Path) -> tuple[list[int], list[int]]:
    """Return ``(module_level_linenos, function_scoped_linenos)`` for every
    site in *path* that captures ``nexus_config_dir`` BY VALUE, in either
    of two shapes:

    1. ``from nexus.config import ... nexus_config_dir ...`` -- the
       ORIGINAL nexus-78blw shape.
    2. A module-attribute ALIAS ASSIGNMENT -- ``X = <alias>.nexus_config_dir``
       where ``<alias>`` is a local name bound, at MODULE level, to the
       ``nexus.config`` module object itself (``from nexus import config
       [as <alias>]`` / ``import nexus.config as <alias>``). Found by the
       nexus-grg79 critic (T2 ``nexus/grg79-critique-2026-08-21``): that
       bead's OWN diff made ``from nexus import config as _config`` the
       canonical fix pattern across four MORE files, which is exactly the
       context that invites someone to later write ``X = _config.
       nexus_config_dir`` as a convenience alias -- binding the FUNCTION
       OBJECT once, at whatever it resolved to at assignment time, and
       reintroducing the identical by-value-capture hazard wearing the
       new convention's clothes. Only the ``_config.nexus_config_dir()``
       CALL form -- module-attribute access AT THE CALL SITE, never bound
       to a name first -- is actually safe.

       Scope: covers the ``_config``-alias and plain ``from nexus import
       config`` spellings the critic demonstrated, plus ``import
       nexus.config as X`` for free (identical single-hop attribute shape
       once the alias set is collected). Does NOT cover the bare ``import
       nexus.config`` two-hop chain (``nexus.config.nexus_config_dir``,
       no ``as``) -- that needs a second attribute-chain shape and
       resolving whether ``nexus`` itself is bound, which is a
       restructuring rather than an added case; nothing in the tree uses
       that form today. Also does not follow imports nested inside a
       module-level ``if``/``try`` block (matches this file's existing
       simplicity level; nothing in the tree does that either), and does
       not chase a SECOND-ORDER alias (``_real = _config`` followed by
       ``_CACHED = _real.nexus_config_dir``) -- the alias set is collected
       from import statements only, not from name-to-name rebinding, so
       that chain evades detection. Confirmed empirically during the
       nexus-grg79 round-2 review; same complexity-vs-value tradeoff as
       the two-hop gap above, and likewise unused in the tree. Shadowing
       in the other direction (rebinding the alias to something else
       before the grab) still FLAGS, which is the safe failure direction.

    A single depth-first pass tracking whether the current node is nested
    inside any ``FunctionDef``/``AsyncFunctionDef`` -- deliberately NOT
    ``ast.walk`` per function (which double-counts an import nested inside
    TWO enclosing functions once per enclosing level). A function-scoped
    alias assignment is SAFE for the same reason a function-scoped
    by-value import is: the attribute access re-executes, and therefore
    re-resolves the CURRENT ``nexus.config.nexus_config_dir``, every time
    that line runs.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return [], []
    module_level: list[int] = []
    function_scoped: list[int] = []

    # Local names bound, at MODULE level ONLY, to the `nexus.config` module
    # object -- shape 2's prerequisite. Only top-level statements count.
    config_aliases: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "nexus":
            for alias in stmt.names:
                if alias.name == "config":
                    config_aliases.add(alias.asname or alias.name)
        elif isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "nexus.config" and alias.asname:
                    config_aliases.add(alias.asname)

    def _is_import_target(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.ImportFrom)
            and node.module == "nexus.config"
            and any(alias.name == _TARGET for alias in node.names)
        )

    def _is_alias_assign_target(node: ast.AST) -> bool:
        if not isinstance(node, ast.Assign):
            return False
        value = node.value
        return (
            isinstance(value, ast.Attribute)
            and value.attr == _TARGET
            and isinstance(value.value, ast.Name)
            and value.value.id in config_aliases
        )

    def _visit(node: ast.AST, in_function: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if _is_import_target(child) or _is_alias_assign_target(child):
                (function_scoped if in_function else module_level).append(
                    child.lineno
                )
            _visit(
                child,
                in_function or isinstance(
                    child, ast.FunctionDef | ast.AsyncFunctionDef
                ),
            )

    _visit(tree, False)
    return module_level, function_scoped


def _all_import_sites() -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    module_level: dict[str, list[int]] = {}
    function_scoped: dict[str, list[int]] = {}
    for path in _iter_py_files(SRC_ROOT):
        ml, fs = _classify_import_sites(path)
        rel = path.relative_to(REPO_ROOT).as_posix()
        if ml:
            module_level[rel] = ml
        if fs:
            function_scoped[rel] = fs
    return module_level, function_scoped


# Ratchet exemption set for the genuinely vulnerable shape: a MODULE-LEVEL
# `from nexus.config import nexus_config_dir` is captured ONCE at first
# import and never re-resolves -- exactly the gc_purge_marker.py bug
# class. Fix pattern (already used by src/nexus/gc_purge_marker.py,
# src/nexus/commands/t3.py, src/nexus/commands/_helpers.py): `from nexus
# import config as _config` + call `_config.nexus_config_dir()` at each
# use site, so a patch applied AFTER this module is imported still takes
# effect. The 4 sites that were in the tree when the nexus-78blw sweep
# authored this lint (fenced to test files + this new lint file only;
# converting src/ was left for a follow-up bead) were ALL converted by
# the nexus-grg79 follow-up -- this set is now EMPTY. It may only shrink
# further (there is nothing left to shrink) or grow with a documented
# per-entry rationale plus a conscious ceiling bump in the same diff, if
# a new module-level by-value import lands.
_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT: frozenset[str] = frozenset()
_MODULE_LEVEL_BY_VALUE_IMPORT_CEILING = 0

# Informational ratchet on the TOTAL by-value-import count (module-level +
# function-scoped/deferred). The function-scoped majority is SAFE (Python
# re-executes a function-local import statement -- and therefore
# re-resolves the CURRENT nexus.config.nexus_config_dir -- on every call;
# this repo marks these `# noqa: PLC0415` throughout), so this ratchet is
# not a "must fix" gate the way the module-level one is. It exists so a
# NEW site (of either shape) is a conscious, reviewed addition rather than
# a silent one -- growth is expected and fine as the codebase grows;
# bump the ceiling in the same diff. Dropped from 81 to 77 by nexus-grg79:
# the 4 module-level sites it converted no longer match this census at
# all (`from nexus import config as _config` is a different import shape
# than `from nexus.config import nexus_config_dir`), so the total shrank
# by exactly the 4 it fixed rather than shifting into the function-scoped
# bucket.
# nexus-lgdel: src/nexus/remediation/consent.py's function-scoped
# `from nexus.config import nexus_config_dir` import (inside
# remediation_opt_in()) was deleted with the whole file, shrinking the
# total by 1.
_TOTAL_BY_VALUE_IMPORT_BASELINE = 84  # -1: mcp/core.py's tuple_subscribe helper no longer leases a name, so its deferred site is gone (nexus-hczdo.2.1)  # -1: init._start_service_step takes its config dir as an argument (nexus-5yn9c)  # -1: mcp/core.py _t1_session_shutdown reads the config dir through the module attribute (nexus-g5mir)  # -1: preconditions.py's lockstep-marker read moved into nexus.lockstep_marker, which uses the module attribute (nexus-sv2wx.28)  # +1: upgrade_ladder/preconditions.py's lockstep-marker precondition (nexus-f9bgu), function-scoped deferred  # +1: health.py `_check_tenant_model_partitions` (RDR-225 nexus-3wh8d.16), function-scoped deferred  # -1: a function-scoped site deleted with the unused wheel routing library (cleanup step A5, nexus-0r1uz)  # -1: a function-scoped site deleted with the ledger/projection/census stack (cleanup step A1, nexus-0r1uz)  # -1: load_service_credentials_into_env deleted (d667cebdd, no callers)  # +1: nexus.hooks.mcp_connect_check (nexus-veh77), function-scoped deferred; -1: that site deleted with the warning (nexus-qxyqz)  # +3: nexus.hooks.mcp_connect_wait and two mcp/core.py _t1_lifespan connect-marker sites (nexus-veh77), each function-scoped deferred  # +1: nexus.hooks._routing_lib._default_config_dir (nexus-t9klx), function-scoped deferred -- the routing guards mirrored this resolution in a plugin-side stdlib copy until they moved into the wheel  # +1: mcp/core.py's tuple_subscribe helper (nexus-rplay.11), function-scoped deferred  # +1: _session_end_launcher._sweep_local_garbage (nexus-fjwk7), deferred  # -1: _session_end_census.capability_census_log_path deleted at nexus-gjv9b PART 3; +1: upgrade_finish.py aspect-worker respawn (nexus-06fu4/restart-stale fix); the 3o4lt bump to 79 was reverted by switching doc_indexer to a module import  # +2: health.py's two new RDR-205 tuple doctor rows (nexus-em75s.10), each a function-scoped deferred `from nexus.config import nexus_config_dir`  # +2: RDR-211 Phase 1 Step 3 channel-delivery doctor row (nexus-rplay.13) -- health.py's `_check_tuple_channel_delivery` and mcp/core.py's `_start_channel_waiter`, each a function-scoped deferred `from nexus.config import nexus_config_dir`  # +1: installer.py's `_render_for_service` (nexus-cd1k0.3 review round 3 finding 4b), function-scoped deferred -- resolves the config dir a generated unit's `--config-dir` argv carries  # +1: nexus.hooks.tuple_ledger_project.project (bead nexus-b5ugt, the in-process RDR-205 ledger tuple projector port), function-scoped deferred  # +1: beads_prime.manage_status (nexus-i4odo follow-up, T2 review-wave2-daemon-2026-09-23), function-scoped deferred -- resolves config.yml's path so the "could not read <path>" message names it


def test_module_level_by_value_import_ratchet() -> None:
    module_level, _ = _all_import_sites()
    flat = [
        f"{rel}:{lineno}"
        for rel, linenos in sorted(module_level.items())
        for lineno in linenos
    ]
    unexempted = [e for e in flat if e not in _MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT]
    assert not unexempted, (
        "The following src/nexus/ modules import `nexus_config_dir` BY "
        "VALUE at MODULE LEVEL (nexus-78blw / gc_purge_marker.py bug "
        "class -- captured once at first import, permanently blind to a "
        "later patch of nexus.config.nexus_config_dir if this module was "
        "first-imported inside another test's patched window):\n  "
        + "\n  ".join(unexempted)
        + "\n\nFix: `from nexus import config as _config` + call "
        "`_config.nexus_config_dir()` at each use site. If genuinely "
        "deferred out of scope for this change, add to "
        "`_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT` with a documented reason "
        "and bump `_MODULE_LEVEL_BY_VALUE_IMPORT_CEILING` in the same diff."
    )
    assert len(_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT) == (
        _MODULE_LEVEL_BY_VALUE_IMPORT_CEILING
    ), (
        f"_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT has "
        f"{len(_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT)} entries, expected "
        f"exactly {_MODULE_LEVEL_BY_VALUE_IMPORT_CEILING}. Shrink by "
        "converting a site to the module-attribute pattern; grow only "
        "with a documented rationale plus a conscious ceiling bump."
    )


def test_module_level_by_value_import_exempt_entries_are_live() -> None:
    module_level, _ = _all_import_sites()
    live_keys = {
        f"{rel}:{lineno}" for rel, linenos in module_level.items() for lineno in linenos
    }
    dead = sorted(e for e in _MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT if e not in live_keys)
    assert not dead, (
        f"{len(dead)} `_MODULE_LEVEL_BY_VALUE_IMPORT_EXEMPT` entries no "
        f"longer resolve to a live module-level nexus_config_dir "
        f"by-value import:\n  " + "\n  ".join(dead)
        + "\n\nRetarget if the line moved, or delete the entry and lower "
        "`_MODULE_LEVEL_BY_VALUE_IMPORT_CEILING` if the site was fixed."
    )


def test_total_by_value_import_count_is_within_its_alarm_line() -> None:
    """Fails only above ``TOTAL_ALARM_LINE``. Most of these are safe function-scoped ``# noqa: PLC0415`` deferred imports, so a
    rise or a fall against ``_TOTAL_BY_VALUE_IMPORT_BASELINE`` is a report item; a MODULE-LEVEL one fails its own test."""
    module_level, function_scoped = _all_import_sites()
    total = sum(len(v) for v in module_level.values()) + sum(len(v) for v in function_scoped.values())
    assert total > 0, "the census found no by-value import at all: the scan is vacuous"
    _settle(TOTAL_NAME, TOTAL_HISTORY_ENV, total, _TOTAL_BY_VALUE_IMPORT_BASELINE, TOTAL_ALARM_LINE, "by-value imports",
            "Set _TOTAL_BY_VALUE_IMPORT_BASELINE to the live count once the new site is reviewed; a module-level "
            "site also needs the module-attribute fix (test_module_level_by_value_import_ratchet).")


# ── falsification controls (non-vacuity) ────────────────────────────────


def test_setattr_detector_catches_dotted_string_form(tmp_path: Path) -> None:
    bad = tmp_path / "test_bad_dotted.py"
    bad.write_text(
        'def test_x(monkeypatch, tmp_path):\n'
        '    monkeypatch.setattr("nexus.config.nexus_config_dir", '
        'lambda: tmp_path)\n'
    )
    hits = _setattr_hits(bad)
    assert [h[0] for h in hits] == [2]


def test_setattr_detector_catches_two_arg_attribute_form(tmp_path: Path) -> None:
    bad = tmp_path / "test_bad_attr.py"
    bad.write_text(
        'def test_x(monkeypatch, tmp_path):\n'
        '    monkeypatch.setattr(some_mod, "nexus_config_dir", '
        'lambda: tmp_path)\n'
    )
    hits = _setattr_hits(bad)
    assert [h[0] for h in hits] == [2]


def test_setattr_detector_catches_mock_patch_object(tmp_path: Path) -> None:
    bad = tmp_path / "test_bad_patch_object.py"
    bad.write_text(
        'from unittest import mock\n'
        'def test_x():\n'
        '    with mock.patch.object(some_mod, "nexus_config_dir"):\n'
        '        pass\n'
    )
    hits = _setattr_hits(bad)
    assert [h[0] for h in hits] == [3]


# ── nexus-grg79 comment thread: two new patterns, PROVEN via synthetic
# input since neither exists anywhere in the tree today (a real hit would
# be the ratchet's own job to catch; these prove the DETECTOR itself
# works, which a ceiling of zero real hits cannot demonstrate on its own).


def test_setattr_detector_catches_direct_attribute_assignment(
    tmp_path: Path,
) -> None:
    """``nexus.config.nexus_config_dir = ...`` -- a bare assignment, never
    restored on teardown, is strictly worse than the context-manager forms
    above and must not be a silent escape hatch from this ratchet."""
    bad = tmp_path / "test_bad_direct_assign.py"
    bad.write_text(
        'import nexus.config\n'
        'def test_x():\n'
        '    nexus.config.nexus_config_dir = lambda: "/poisoned"\n'
    )
    hits = _setattr_hits(bad)
    assert [h[0] for h in hits] == [3]


def test_setattr_detector_catches_patch_multiple_kwarg(tmp_path: Path) -> None:
    """``mock.patch.multiple(TARGET, nexus_config_dir=...)`` -- the
    multi-attribute cousin of ``patch.object``; a ``nexus_config_dir=``
    keyword here is the same hazard spread across ``patch.multiple``'s
    kwargs instead of a positional two-arg form."""
    bad = tmp_path / "test_bad_patch_multiple.py"
    bad.write_text(
        'from unittest import mock\n'
        'def test_x():\n'
        '    with mock.patch.multiple(\n'
        '        some_mod, nexus_config_dir=lambda: "/poisoned",\n'
        '    ):\n'
        '        pass\n'
    )
    hits = _setattr_hits(bad)
    assert [h[0] for h in hits] == [3]


def test_setattr_detector_ignores_unrelated_attribute_assignment(
    tmp_path: Path,
) -> None:
    """An assignment to some OTHER attribute must not be flagged -- proves
    the direct-assignment detector matches on the target attribute name,
    not on every module-level ``Attribute = ...`` statement."""
    benign = tmp_path / "test_benign_assign.py"
    benign.write_text(
        'import nexus.config\n'
        'def test_x():\n'
        '    nexus.config.is_local_mode = lambda: True\n'
        '    some_mod.other_attr = 1\n'
    )
    assert _setattr_hits(benign) == []


def test_setattr_detector_ignores_unrelated_patch_multiple_kwarg(
    tmp_path: Path,
) -> None:
    """A ``patch.multiple(...)`` call with unrelated kwargs must not be
    flagged -- proves the detector matches on the ``nexus_config_dir=``
    keyword specifically, not on every ``patch.multiple`` call."""
    benign = tmp_path / "test_benign_patch_multiple.py"
    benign.write_text(
        'from unittest import mock\n'
        'def test_x():\n'
        '    with mock.patch.multiple(some_mod, is_local_mode=lambda: True):\n'
        '        pass\n'
    )
    assert _setattr_hits(benign) == []


def test_setattr_detector_ignores_unrelated_setattr(tmp_path: Path) -> None:
    benign = tmp_path / "test_benign.py"
    benign.write_text(
        'def test_x(monkeypatch, tmp_path):\n'
        '    monkeypatch.setattr("nexus.config.is_local_mode", '
        'lambda: True)\n'
        '    monkeypatch.setattr(some_mod, "other_attr", 1)\n'
    )
    assert _setattr_hits(benign) == []


def test_setattr_detector_ignores_setenv(tmp_path: Path) -> None:
    """The fix shape itself must never be flagged."""
    benign = tmp_path / "test_fixed.py"
    benign.write_text(
        'def test_x(monkeypatch, tmp_path):\n'
        '    monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))\n'
    )
    assert _setattr_hits(benign) == []


def test_import_classifier_distinguishes_module_level_from_function_scoped(
    tmp_path: Path,
) -> None:
    mixed = tmp_path / "mixed.py"
    mixed.write_text(
        "from nexus.config import nexus_config_dir\n"  # module-level, line 1
        "\n"
        "\n"
        "def helper() -> None:\n"
        "    from nexus.config import nexus_config_dir  # noqa: PLC0415\n"
        "    return nexus_config_dir()\n"
    )
    module_level, function_scoped = _classify_import_sites(mixed)
    assert module_level == [1]
    assert function_scoped == [5]


def test_import_classifier_ignores_unrelated_imports(tmp_path: Path) -> None:
    benign = tmp_path / "benign.py"
    benign.write_text(
        "from nexus.config import is_local_mode\n"
        "from pathlib import Path\n"
    )
    module_level, function_scoped = _classify_import_sites(benign)
    assert module_level == []
    assert function_scoped == []


def test_import_classifier_handles_nested_function_once(tmp_path: Path) -> None:
    """A doubly-nested function-local import must be counted exactly once,
    not once per enclosing function level -- the failure mode a naive
    `ast.walk(fn)`-per-FunctionDef implementation would produce.
    """
    nested = tmp_path / "nested.py"
    nested.write_text(
        "def outer():\n"
        "    def inner():\n"
        "        from nexus.config import nexus_config_dir  # noqa: PLC0415\n"
        "        return nexus_config_dir()\n"
        "    return inner\n"
    )
    module_level, function_scoped = _classify_import_sites(nested)
    assert module_level == []
    assert function_scoped == [3]


# ── nexus-grg79 critique: module-attribute ALIAS ASSIGNMENT, shape 2 above.
# Neither spelling below exists anywhere in the tree today (confirmed via
# the live census, same as the Sweep 1 additions) -- proven via synthetic
# input, matching the falsification pattern used throughout this file.


def test_import_classifier_catches_alias_assignment_via_config_alias(
    tmp_path: Path,
) -> None:
    """``X = _config.nexus_config_dir`` after ``from nexus import config as
    _config`` -- the exact shape nexus-grg79's own diff made canonical
    across four more src/ files, and the exact shape the critic
    demonstrated was invisible to the pre-extension detector."""
    bad = tmp_path / "bad_config_alias.py"
    bad.write_text(
        "from nexus import config as _config\n"
        "\n"
        "_CACHED = _config.nexus_config_dir\n"
    )
    module_level, function_scoped = _classify_import_sites(bad)
    assert module_level == [3]
    assert function_scoped == []


def test_import_classifier_catches_alias_assignment_via_plain_config_binding(
    tmp_path: Path,
) -> None:
    """``X = config.nexus_config_dir`` after a plain ``from nexus import
    config`` (no ``as``) -- the second spelling the critic named."""
    bad = tmp_path / "bad_plain_config.py"
    bad.write_text(
        "from nexus import config\n"
        "\n"
        "_CACHED = config.nexus_config_dir\n"
    )
    module_level, function_scoped = _classify_import_sites(bad)
    assert module_level == [3]
    assert function_scoped == []


def test_import_classifier_catches_alias_assignment_via_import_as(
    tmp_path: Path,
) -> None:
    """``X = ncfg.nexus_config_dir`` after ``import nexus.config as ncfg``
    -- the same single-hop-attribute shape as the ``_config`` alias case,
    reached through the other Python import statement that can produce it."""
    bad = tmp_path / "bad_import_as.py"
    bad.write_text(
        "import nexus.config as ncfg\n"
        "\n"
        "_CACHED = ncfg.nexus_config_dir\n"
    )
    module_level, function_scoped = _classify_import_sites(bad)
    assert module_level == [3]
    assert function_scoped == []


def test_import_classifier_ignores_unrelated_alias_assignment(
    tmp_path: Path,
) -> None:
    """An alias assignment to some OTHER config attribute must not be
    flagged -- proves the detector matches on the target attribute name,
    not on every assignment sourced from a ``nexus.config`` alias."""
    benign = tmp_path / "benign_alias.py"
    benign.write_text(
        "from nexus import config as _config\n"
        "\n"
        "_CACHED = _config.is_local_mode\n"
    )
    module_level, function_scoped = _classify_import_sites(benign)
    assert module_level == []
    assert function_scoped == []


def test_import_classifier_ignores_alias_assignment_from_unrelated_module(
    tmp_path: Path,
) -> None:
    """``X = some_other_module.nexus_config_dir`` where
    ``some_other_module`` was never bound to ``nexus.config`` must not be
    flagged -- proves the detector requires the alias to actually resolve
    to the config module, not just a matching attribute name anywhere."""
    benign = tmp_path / "benign_unrelated_module.py"
    benign.write_text(
        "import other_module\n"
        "\n"
        "_CACHED = other_module.nexus_config_dir\n"
    )
    module_level, function_scoped = _classify_import_sites(benign)
    assert module_level == []
    assert function_scoped == []


def test_import_classifier_treats_function_scoped_alias_assignment_as_safe(
    tmp_path: Path,
) -> None:
    """A module-level ``_config`` alias combined with a FUNCTION-scoped
    assignment of ``_config.nexus_config_dir`` to a local name is SAFE --
    the assignment re-executes, and therefore re-resolves the CURRENT
    ``nexus.config.nexus_config_dir``, every time the function runs. Must
    land in ``function_scoped``, not ``module_level``."""
    safe = tmp_path / "safe_alias.py"
    safe.write_text(
        "from nexus import config as _config\n"
        "\n"
        "def helper():\n"
        "    cached = _config.nexus_config_dir\n"
        "    return cached()\n"
    )
    module_level, function_scoped = _classify_import_sites(safe)
    assert module_level == []
    assert function_scoped == [4]
