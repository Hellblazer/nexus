# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-146xx.18, RDR-120; src/nexus
# class: A
"""RDR-120 P0.A: storage-boundary lint — terminal shape (RDR-186 P4).

AST-scan for direct storage opens outside the allowed substrate. Banlist:

- ``sqlite3.connect(...)`` (and module-aliased forms such as
  ``import sqlite3 as _sqlite3; _sqlite3.connect(...)``)
- ``voyageai.Client(...)`` (RDR-152 Seam B)

Allowlist model (RDR-186 P4, bead nexus-146xx.18):

- The per-line ``# epsilon-allow: <reason>`` escape token is RETIRED —
  a comment grants NOTHING. Several tests below pin exactly that.
- Surviving legitimate sites are enumerated in EXPLICIT NAMED allowlists
  (per-file exact counts) in ``storage_boundary_lint.py``.
- ``src/nexus/db/`` path-prefix allowlisting survives for the voyageai
  arm and the constructor arms; the ``sqlite3.connect`` arm honours the
  named allowlist ONLY — a new connect anywhere, ``db/`` included, is a
  hard violation (SQLite is deleted as a storage substrate).
"""
from __future__ import annotations

import ast
import functools
import pathlib

import pytest

from tests import _taxonomy_write_site_report as taxonomy_report

pytestmark = pytest.mark.lint


REPO_ROOT = pathlib.Path(__file__).parent.parent
SRC_ROOT = REPO_ROOT / "src" / "nexus"


@functools.cache
def _default_scan_result():
    """The full-repo AST scan with every ``scan_repo`` override at its
    default (``None``) value — run exactly ONCE per pytest session and
    shared by every truly-bare wrapper call below.

    test-suite-compression P0 (nexus-test-cleanup, T1 scratch 47337851,
    2026-08-05): ~60 tests in this file each called ``scan_repo(REPO_ROOT)``
    fresh (76s total; ~32 of the 60 pass no distinguishing kwargs at all,
    so those calls are provably the identical scan repeated ~32 times —
    ``scan_repo``'s own docstring confirms every override parameter
    defaults to ``None`` and is resolved to the same module-level default
    internally, so a bare call from ANY of the wrapper functions below
    (``_check``, ``_catalog_check``, ``_db_access_check``, etc.) produces
    byte-identical output). Every wrapper funnels a truly bare invocation
    (no ``extra_files``, no allowlist override) through this cache; ANY
    override computes fresh and is NEVER cached — those intentionally scan
    a different input (a synthetic ``tmp_path`` file, or a widened/narrowed
    allowlist) and must not be conflated with the default scan or with each
    other (see this file's docstring risk note: only bare ``_check()``-style
    calls are safe to share).
    """
    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(repo_root=REPO_ROOT)


def _check(extra_files=None, allowlist_prefixes=None,
           construction_allowlist_prefixes=None,
           sqlite_connect_allowlist=None,
           voyageai_client_allowlist=None,
           t2database_construction_allowlist=None):
    """Run the lint and return its result."""
    if (
        extra_files is None
        and allowlist_prefixes is None
        and construction_allowlist_prefixes is None
        and sqlite_connect_allowlist is None
        and voyageai_client_allowlist is None
        and t2database_construction_allowlist is None
    ):
        return _default_scan_result()

    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(
        repo_root=REPO_ROOT,
        allowlist_prefixes=allowlist_prefixes,
        extra_files=extra_files,
        construction_allowlist_prefixes=construction_allowlist_prefixes,
        sqlite_connect_allowlist=sqlite_connect_allowlist,
        voyageai_client_allowlist=voyageai_client_allowlist,
        t2database_construction_allowlist=t2database_construction_allowlist,
    )


# ---------------------------------------------------------------------------
# Baseline against current main
# ---------------------------------------------------------------------------


def test_lint_reports_zero_violations_after_p4_cutover():
    """RDR-120 P4 (nexus-2ngox) + P5.A (nexus-kvn44): after the T2
    cutover and the catalog collapse, the lint reports zero
    violations AND zero catalog-allowlist sites.

    Pre-P4 there were 16 direct opens outside ``db/`` and ``catalog/``;
    P4 migrated mcp_infra to T2Client and epsilon-allowed the
    operator/debug paths. P5.A.2 moved the catalog SQLite layer into
    ``nexus.db.t2.catalog``; P5.A.3 retired the remaining
    ``catalog/synthesizer.py`` site and the two replay-equality gate
    sites in ``commands/catalog.py``. Catalog-allowlist count is now
    explicitly **0** per RDR §Approach Phase 5
    ('``count == 0`` explicitly').
    """
    result = _check()
    assert result.total_violations == 0, (
        f"expected zero violations after P4 cutover; got: "
        f"{[(v.file, v.line, v.symbol) for v in result.violations]}"
    )
    # P5.A.3 explicit assertion (count == 0).
    assert result.catalog_allowlist_count == 0


def test_db_directory_is_allowlisted_by_default():
    """src/nexus/db/ is the daemon-internal substrate; not violations."""
    result = _check()
    for v in result.violations:
        assert "src/nexus/db/" not in v.file, (
            f"db/ should be allowlisted, got violation at {v.file}:{v.line}"
        )


def test_catalog_directory_is_allowlisted_p0_p4():
    """P0-P4: src/nexus/catalog/ allowed; removed at P5 in a follow-on."""
    result = _check()
    for v in result.violations:
        assert "src/nexus/catalog/" not in v.file, (
            f"catalog/ is P0-P4 allowlisted, got violation at {v.file}:{v.line}"
        )


def test_catalog_allowlist_count_metric():
    """The lint reports the count of catalog-allowlist call sites.

    Per the phase-boundary forcing function (RDR-120 §Approach), this
    metric is monotonically non-increasing across phases. P0 baseline
    was 2 (``catalog_db.py`` + ``synthesizer.py``); P5.A.2 (nexus-2t7o5)
    moved the catalog SQLite layer into ``nexus.db.t2.catalog`` and
    dropped to 1; P5.A.3 (nexus-nbsng) retired
    ``catalog/synthesizer.py`` and asserts ``count == 0`` explicitly
    per RDR §Approach Phase 5.
    """
    result = _check()
    assert result.catalog_allowlist_count == 0


# ---------------------------------------------------------------------------
# Synthetic offender + retired-token inversion + named-allowlist budget
# ---------------------------------------------------------------------------


@pytest.fixture
def synthetic_offender(tmp_path):
    """Write a file outside any allowlist with a forbidden call."""
    target = tmp_path / "synthetic_offender.py"
    target.write_text(
        "import sqlite3\n"
        "def bad():\n"
        "    return sqlite3.connect('/tmp/x.db')\n"
    )
    return target


def test_synthetic_offender_caught(synthetic_offender):
    result = _check(extra_files=[synthetic_offender])
    matched = [v for v in result.violations if v.file == str(synthetic_offender)]
    assert len(matched) == 1
    assert matched[0].symbol == "sqlite3.connect"
    assert matched[0].line == 3


def test_epsilon_allow_token_is_retired(tmp_path):
    """RDR-186 P4: a line tagged `# epsilon-allow: <reason>` is a VIOLATION
    like any other — the per-line escape machinery is gone, and a comment
    grants nothing. (This test asserted the opposite until the census-to-zero
    flip; the inversion is the bead's whole subject.)"""
    target = tmp_path / "token_retired.py"
    target.write_text(
        "import sqlite3\n"
        "def bad():\n"
        "    return sqlite3.connect('/tmp/x.db')  # epsilon-allow: a perfectly valid old-style reason\n"
    )
    result = _check(extra_files=[target])
    matched = [v for v in result.violations if v.file == str(target)]
    assert len(matched) == 1, (
        "the retired epsilon-allow token must not suppress a violation"
    )


def test_named_sqlite_allowlist_budget_counts_not_violates(tmp_path):
    """A connect covered by a named per-file allowlist entry is counted into
    ``sqlite_allowlisted_connects`` instead of violating; a site BEYOND the
    file's exact budget is a hard violation."""
    from nexus.storage_boundary_lint import SQLITE_CONNECT_ALLOWLIST

    base = _check()
    target = tmp_path / "named_allowed.py"
    target.write_text(
        "import sqlite3\n"
        "def ok():\n"
        "    return sqlite3.connect('/tmp/x.db')\n"
        "def excess():\n"
        "    return sqlite3.connect('/tmp/y.db')\n"
    )
    result = _check(
        extra_files=[target],
        sqlite_connect_allowlist={**SQLITE_CONNECT_ALLOWLIST, str(target): 1},
    )
    matched = [v for v in result.violations if v.file == str(target)]
    assert len(matched) == 1, "the site beyond the budget must violate"
    assert matched[0].line == 5, "budget applies in line order (first N allowed)"
    assert result.sqlite_allowlisted_connects == base.sqlite_allowlisted_connects + 1


# ---------------------------------------------------------------------------
# Module-aliased imports (the alias-evasion trap from A5)
# ---------------------------------------------------------------------------


def test_aliased_sqlite_import_caught(tmp_path):
    """`import sqlite3 as _sqlite3; _sqlite3.connect(...)` is caught."""
    target = tmp_path / "aliased.py"
    target.write_text(
        "import sqlite3 as _sqlite3\n"
        "def bad():\n"
        "    return _sqlite3.connect('/tmp/x.db')\n"
    )
    result = _check(extra_files=[target])
    matched = [v for v in result.violations if v.file == str(target)]
    assert len(matched) == 1
    # The alias is resolved back to the canonical module name.
    assert matched[0].symbol in ("sqlite3.connect", "_sqlite3.connect")


# ---------------------------------------------------------------------------
# All three chromadb client classes (not just PersistentClient)
# ---------------------------------------------------------------------------


def test_chromadb_arms_retired_from_banlist():
    """RDR-155 P4b P3: the three chromadb client arms are GONE from BANLIST.

    Was test_all_chromadb_classes_in_banlist, which asserted the opposite —
    correct while chromadb was a dependency. It is not one any more, so a call
    to chromadb.PersistentClient() cannot resolve at all and banning it was
    redundant with reality.

    This is NOT a weakened guarantee: the resurrection tripwire moved somewhere
    stronger. tests/test_rdr155_p4b_deletion_gate.py::
    test_no_chromadb_import_anywhere_in_src AST-scans every file under
    src/nexus/ and bans any chromadb import at any nesting depth, which catches
    a re-introduction that these three call-shape bans would have missed
    (e.g. `from chromadb import Client`, or a function-local deferred import).

    ⚠ That claim was FALSE when written and true only since 2026-07-28. The
    named test did not exist: the gate banned ~30 dead ``nexus.*`` modules and
    never ``chromadb`` itself, and the only chromadb-import bans were
    single-file scoped (health.py, stranded_install.py). So this docstring
    traded a real BANLIST guarantee for a test that was not there. Found by the
    p4b-test-validator at the RDR-155 P4b gate; the missing test was written
    rather than this claim softened, and it is mutation-verified against both a
    module-level and a function-local import. If you weaken a guarantee on the
    strength of coverage elsewhere, open that file and confirm it.
    """
    from nexus.storage_boundary_lint import BANLIST

    chroma_entries = [(m, a) for m, a in BANLIST if m == "chromadb"]
    assert chroma_entries == [], (
        f"chromadb arms are back in BANLIST: {chroma_entries}. The dependency "
        "was removed at P4b P3; if it has returned, that is the finding."
    )
    # Non-vacuity: the surviving arms must still be there, or this file is
    # asserting the absence of everything.
    assert ("sqlite3", "connect") in BANLIST
    assert ("voyageai", "Client") in BANLIST


# ---------------------------------------------------------------------------
# Result shape
# ---------------------------------------------------------------------------


def test_result_has_file_line_symbol(tmp_path):
    target = tmp_path / "shape.py"
    target.write_text(
        "import sqlite3\ndef f(): sqlite3.connect('/x')\n"
    )
    result = _check(extra_files=[target])
    matched = [v for v in result.violations if v.file == str(target)]
    assert len(matched) == 1
    v = matched[0]
    assert isinstance(v.file, str)
    assert isinstance(v.line, int)
    assert isinstance(v.symbol, str)
    assert v.line == 2


# ---------------------------------------------------------------------------
# RDR-128 P0c (RF-5): T2Database construction detection + dual baseline
# ---------------------------------------------------------------------------
#
# The lint counts two named-allowlist populations (RDR-186 P4 terminal
# shape — formerly per-line-annotated baselines):
#   * population 1 — ``sqlite3.connect`` sites named in
#     SQLITE_CONNECT_ALLOWLIST (the read-only frozen-source diagnostics);
#   * population 2 — direct ``T2Database(...)`` syntactic constructions
#     named in T2DATABASE_CONSTRUCTION_ALLOWLIST outside the db/
#     construction-allowlist.
#
# RDR-128 RF-1 cited 20 / 53 from a *codebase grep* (RDR §RF-1, line
# "Verified ... codebase grep"). That grep over-counts: ``grep
# 'T2Database('`` substring-matches the 16 ``_T2Database(...)`` wrapper
# call sites in commands/taxonomy_cmd.py plus several doc-comments. The
# AST lint counts true syntactic constructions (the taxonomy_cmd wrapper
# body is one site, reused 16×), giving the authoritative baseline below.


def test_t2database_construction_unannotated_is_violation(tmp_path):
    """RDR-128 P3: a direct un-annotated ``T2Database(...)`` outside the
    construction-allowlist is now a HARD VIOLATION.

    At P0c it was counted-only (baseline metric). P3 flips the lint to
    enforce: an un-annotated construction is a violation exactly like an
    un-annotated ``sqlite3.connect``. It must NOT inflate the documented
    ``t2database_constructions`` population (that population is the
    annotated survivors only)."""
    base = _check().t2database_constructions
    target = tmp_path / "ctor_offender.py"
    target.write_text(
        "from nexus.db.t2 import T2Database\n"
        "def bad():\n"
        "    return T2Database('/tmp/x.db')\n"
    )
    result = _check(extra_files=[target])
    matched = [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "T2Database"
    ]
    assert len(matched) == 1
    assert matched[0].line == 3
    assert result.t2database_constructions == base


def test_t2database_construction_aliased_import_is_violation(tmp_path):
    """``from ... import T2Database as DB; DB(...)`` resolves to a violation."""
    target = tmp_path / "ctor_aliased.py"
    target.write_text(
        "from nexus.db.t2 import T2Database as DB\n"
        "def bad():\n"
        "    return DB('/tmp/x.db')\n"
    )
    result = _check(extra_files=[target])
    matched = [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "T2Database"
    ]
    assert len(matched) == 1


def test_t2database_attribute_form_is_violation(tmp_path):
    """``module.T2Database(...)`` (attribute access) resolves to a violation."""
    target = tmp_path / "ctor_attr.py"
    target.write_text(
        "import nexus.db.t2 as t2mod\n"
        "def bad():\n"
        "    return t2mod.T2Database('/tmp/x.db')\n"
    )
    result = _check(extra_files=[target])
    matched = [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "T2Database"
    ]
    assert len(matched) == 1


def test_t2database_construction_named_allowlisted_is_counted(tmp_path):
    """RDR-186 P4: a ``T2Database(...)`` covered by a named allowlist entry
    is counted into ``t2database_constructions`` and is NOT a hard
    violation. This is how an irreducible direct construction (read-only
    diagnostic, service-routing helper, by-design offline path) survives —
    a reviewed entry in T2DATABASE_CONSTRUCTION_ALLOWLIST, never a comment."""
    from nexus.storage_boundary_lint import T2DATABASE_CONSTRUCTION_ALLOWLIST

    base = _check().t2database_constructions
    target = tmp_path / "ctor_named.py"
    target.write_text(
        "from nexus.db.t2 import T2Database\n"
        "def ok():\n"
        "    return T2Database('/tmp/x.db')\n"
    )
    result = _check(
        extra_files=[target],
        t2database_construction_allowlist={
            **T2DATABASE_CONSTRUCTION_ALLOWLIST, str(target): 1,
        },
    )
    assert result.t2database_constructions == base + 1
    assert [v for v in result.violations if v.file == str(target)] == []


def test_t2database_construction_epsilon_token_does_not_suppress(tmp_path):
    """RDR-186 P4 inversion: an old-style epsilon-allow comment on a
    construction line grants nothing — un-allowlisted means violation."""
    target = tmp_path / "ctor_token_retired.py"
    target.write_text(
        "from nexus.db.t2 import T2Database\n"
        "def bad():\n"
        "    return T2Database('/tmp/x.db')  # epsilon-allow: read-only diagnostic, no WAL writer contention\n"
    )
    result = _check(extra_files=[target])
    assert [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "T2Database"
    ]


# ───────────────────────────────────────────────────────────────────────
# RDR-120 P4.B (nexus-vyqah): T3Database construction detection.
#
# A consumer-side ``T3Database(local_mode=True, ...)`` without an injected
# ``_client`` opens its own ``chromadb.PersistentClient`` on the local
# on-disk store — the T3 analogue of the T2 multi-process WAL contention.
# The ``chromadb.PersistentClient`` call itself lives in the allowlisted
# ``db/t3.py``, so the BANLIST module-attr scan cannot catch it; the
# consumer-side ``T3Database(...)`` construction is the detectable boundary.
# Consumers must call ``make_t3()`` / ``make_t3_client()`` instead.
# ───────────────────────────────────────────────────────────────────────


def test_t3database_construction_unannotated_is_violation(tmp_path):
    """A direct un-annotated ``T3Database(...)`` outside the
    construction-allowlist is a HARD VIOLATION, exactly like T2Database."""
    target = tmp_path / "t3_ctor_offender.py"
    target.write_text(
        "from nexus.db.t3 import T3Database\n"
        "def bad():\n"
        "    return T3Database(local_mode=True, local_path='/tmp/x')\n"
    )
    result = _check(extra_files=[target])
    matched = [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "T3Database"
    ]
    assert len(matched) == 1
    assert matched[0].line == 3


def test_t3database_construction_aliased_import_is_violation(tmp_path):
    """``from ... import T3Database as DB; DB(...)`` resolves to a violation."""
    target = tmp_path / "t3_ctor_aliased.py"
    target.write_text(
        "from nexus.db.t3 import T3Database as DB\n"
        "def bad():\n"
        "    return DB(local_mode=True, local_path='/tmp/x')\n"
    )
    result = _check(extra_files=[target])
    matched = [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "T3Database"
    ]
    assert len(matched) == 1


def test_t3database_construction_named_allowlisted_is_counted(tmp_path):
    """A ``T3Database(...)`` covered by a named allowlist entry is counted
    into the population and is NOT a hard violation — the mirror of the
    T2Database / sqlite3.connect named-allowlist treatment (RDR-186 P4)."""
    from nexus.storage_boundary_lint import T2DATABASE_CONSTRUCTION_ALLOWLIST

    base = _check().t2database_constructions
    target = tmp_path / "t3_ctor_named.py"
    target.write_text(
        "from nexus.db.t3 import T3Database\n"
        "def ok():\n"
        "    return T3Database(local_mode=True, local_path='/tmp/x')\n"
    )
    result = _check(
        extra_files=[target],
        t2database_construction_allowlist={
            **T2DATABASE_CONSTRUCTION_ALLOWLIST, str(target): 1,
        },
    )
    assert result.t2database_constructions == base + 1
    assert [v for v in result.violations if v.file == str(target)] == []


def test_t3database_is_in_banned_constructors():
    """RDR-120 P4.B: the T3 consumer boundary is enforced by listing
    ``T3Database`` alongside ``T2Database`` in BANNED_CONSTRUCTORS — not by
    a separate code path. Lock the membership so a future refactor cannot
    silently drop the T3 boundary."""
    from nexus.storage_boundary_lint import BANNED_CONSTRUCTORS
    assert "T3Database" in BANNED_CONSTRUCTORS
    assert "T2Database" in BANNED_CONSTRUCTORS


def test_doctor_fix_does_not_construct_t3database_directly():
    """RDR-120 P4.B (nexus-vyqah): ``nx doctor --fix`` HNSW tuning was the
    sole consumer-side direct ``T3Database(local_mode=True, ...)`` site. It
    now routes through ``make_t3()`` (daemon-backed in local mode). Assert
    the source carries no direct construction so a regression is caught at
    the file level, independent of the whole-repo scan."""
    import pathlib
    src = (
        pathlib.Path(__file__).resolve().parents[1]
        / "src" / "nexus" / "commands" / "doctor.py"
    )
    result = _check(extra_files=[src])
    direct = [
        v for v in result.violations
        if v.symbol == "T3Database" and "doctor.py" in v.file
    ]
    assert direct == [], f"doctor.py must not construct T3Database directly: {direct}"


def test_sqlite_connect_ignores_path_prefix_allowlist(tmp_path):
    """RDR-186 P4: the ``sqlite3.connect`` arm honours NO path prefix — a
    synthetic connect under ``src/nexus/db/`` is still a hard violation
    (SQLite is deleted as a storage substrate; only the named allowlist
    escapes, and this file is not in it)."""
    from nexus.storage_boundary_lint import scan_repo

    db_dir = tmp_path / "src" / "nexus" / "db"
    db_dir.mkdir(parents=True)
    target = db_dir / "sneaky.py"
    target.write_text(
        "import sqlite3\n"
        "def bad():\n"
        "    return sqlite3.connect('/tmp/x.db')\n"
    )
    result = scan_repo(repo_root=tmp_path)
    matched = [v for v in result.violations if v.symbol == "sqlite3.connect"]
    assert len(matched) == 1, (
        "a new sqlite3.connect under db/ must be a hard violation — the "
        "path prefix grants nothing to the SQLite arm any more"
    )


def test_construction_allowlist_is_load_bearing(tmp_path):
    """The construction allowlist must actually exempt something.

    Was ``test_daemon_construction_is_allowlisted``, asserting that removing
    ``daemon/`` revealed strictly more violations. That premise died with
    t2_daemon.py (nexus-i711w Stage 2 sub-stage B) — no daemon/ file
    constructs a T2Database now, so the prefix exempted nothing and was
    dropped from the allowlist entirely.

    Re-pointed at ``db/``, the one surviving prefix, so this keeps proving the
    allowlist is load-bearing rather than decorative: emptying it must reveal
    strictly more violations. An allowlist that exempts nothing is a lint whose
    exemption logic is never exercised."""
    default = _check().total_violations
    none_allowed = _check(construction_allowlist_prefixes=()).total_violations
    assert none_allowed > default, (
        "the construction allowlist exempts nothing — either the lint's "
        "exemption path is dead, or db/ stopped constructing T2Database"
    )


def test_dual_population_baseline_locked():
    """Terminal baseline lock (RDR-186 P4, bead nexus-146xx.18).

    The counts are no longer pasted literals with a hand-maintained bump
    history (the full ratchet narrative 36 -> ... -> 24 constructions and
    16 -> ... -> 2 connects lives in git history of this test): they DERIVE
    from the named allowlists, so the ledger has one home. Exact equality
    both directions:

    * an un-allowlisted site is a hard violation (``total_violations``);
    * a deleted survivor drops the live metric below the allowlist sum,
      failing here until the named entry is lowered (a stale entry is a
      lie about the debt).
    """
    from nexus.storage_boundary_lint import (
        SQLITE_CONNECT_ALLOWLIST,
        T2DATABASE_CONSTRUCTION_ALLOWLIST,
    )

    result = _check()
    # The default scan path-exempts db/ from nothing on the sqlite arm
    # (RDR-186 P4), so the metric covers ALL of src/: zero connects since
    # 2026-08-29 (the two frozen-source diagnostics went with their
    # downgrade rationale — there is no path back to the Chroma/SQLite era).
    assert result.sqlite_allowlisted_connects == sum(
        SQLITE_CONNECT_ALLOWLIST.values()
    ), (
        f"named sqlite-connect ledger stale: live "
        f"{result.sqlite_allowlisted_connects} != allowlist sum "
        f"{sum(SQLITE_CONNECT_ALLOWLIST.values())}"
    )
    # 3 -> 2 at nexus-ay18d: health.py's PRAGMA integrity_check / FTS5
    # write-shaped probe was ported off SQLite entirely (asks the engine's
    # GET /version for the Liquibase changelog fingerprint instead), not
    # merely relabelled — one fewer sqlite3.connect site in src/.
    # 2 -> 0 on 2026-08-29 (Hal: there is no path back to the Chroma/SQLite
    # era): the two frozen-source diagnostics went with their downgrade
    # rationale. Never up again without a fresh Hal decision on a bead.
    assert sum(SQLITE_CONNECT_ALLOWLIST.values()) == 0
    # ZERO violations: every direct construction / connect outside the
    # named allowlists fails CI here — the enforcement teeth.
    assert result.total_violations == 0, (
        "un-allowlisted construction(s) or connect(s): "
        f"{[(v.file, v.line, v.symbol) for v in result.violations]}"
    )
    # The documented-irreducible construction survivor set, derived from
    # the named allowlist (24 sites across 13 files at the RDR-186 P4 flip;
    # 25 since nexus-mlu3k's aspects-without-catalog census in enrich.py;
    # 26 since nexus-kkumv's --sweep recovery-target existence probe, also
    # in enrich.py; back to 24 -- hygiene-001 (nexus-tk070.p6a follow-on)
    # RETIRED both: document_aspects.doc_id NOT NULL means an aspect row
    # without a live document can no longer exist, so the census/sweep
    # have nothing left to count); 25 since RDR-201 P1.4 (nexus-j9z30.4):
    # `nx rdr set-status` reads the accept gate from T2, a second
    # short-lived construction in commands/rdr.py beside the preamble's);
    # 26 since nexus-vnz3d (Sam decision 2026-09-20): `nx enrich
    # aspects-backfill-uri`, a third construction in enrich.py, repairing
    # the rows the batch aspect builder wrote with an empty source_uri --
    # the key the aspect_sql operators match byte-equal, so those rows
    # matched nothing and the miss surfaced as "does not match" rather than
    # as an error (481 of 2232 rows, all in knowledge__ collections).
    # 28 since nexus-iygza: `nx index repo`'s unassigned-chunk drain lists
    # pages through a third read-only construction in commands/index.py, on
    # the command's shared client; its assigns go through t2_index_write.
    # nexus-du6d0 review round 1 briefly added a fourth construction here
    # (_collections_with_failed_discover, a per-collection T2Database
    # probe); review round 2 replaced it with a direct
    # HttpMemoryStore().get_all(...) call -- ONE round trip, and not a
    # T2Database/T3Database construction at all (BANNED_CONSTRUCTORS is
    # exactly those two names), so the count stays at 28.
    assert result.t2database_constructions == sum(
        T2DATABASE_CONSTRUCTION_ALLOWLIST.values()
    ), (
        f"named construction ledger stale: live "
        f"{result.t2database_constructions} != allowlist sum "
        f"{sum(T2DATABASE_CONSTRUCTION_ALLOWLIST.values())}"
    )
    assert sum(T2DATABASE_CONSTRUCTION_ALLOWLIST.values()) == 28


def test_named_allowlists_point_at_live_files():
    """Liveness: a named allowlist entry naming a dead file is a free slot
    a future site could squat in without review (the same failure class the
    mode-lint exclusion liveness tests closed, nexus-i711w)."""
    from nexus.storage_boundary_lint import (
        SQLITE_CONNECT_ALLOWLIST,
        T2DATABASE_CONSTRUCTION_ALLOWLIST,
        T2_RAW_HANDLE_ALLOWLIST,
        VOYAGEAI_CLIENT_ALLOWLIST,
    )

    dead: list[str] = []
    for allowlist_name, allowlist in (
        ("SQLITE_CONNECT_ALLOWLIST", SQLITE_CONNECT_ALLOWLIST),
        ("VOYAGEAI_CLIENT_ALLOWLIST", VOYAGEAI_CLIENT_ALLOWLIST),
        ("T2DATABASE_CONSTRUCTION_ALLOWLIST", T2DATABASE_CONSTRUCTION_ALLOWLIST),
        ("T2_RAW_HANDLE_ALLOWLIST", T2_RAW_HANDLE_ALLOWLIST),
    ):
        for rel, count in allowlist.items():
            if not (REPO_ROOT / rel).is_file():
                dead.append(f"{allowlist_name}[{rel!r}]")
            if count < 1:
                dead.append(f"{allowlist_name}[{rel!r}] has a zero budget")
    assert not dead, (
        "named allowlist entr(y/ies) grant nothing: "
        + ", ".join(dead)
        + " — delete the entry with the file it named."
    )


# ---------------------------------------------------------------------------
# RDR-146 catalog construction floor (P0.1 baseline -> P1.2 enforced 0)
# ---------------------------------------------------------------------------
#
# P0.1 (nexus-5p2ci.1) seeded a COUNTED baseline of 49 bare ``Catalog(...)``
# construction sites in consumer code (the GH #1046 starvation surface).
# P1.2 (nexus-5p2ci.21) completed the atomic cutover: every consumer site
# now routes reads through ``make_catalog_reader`` and writes through the
# daemon-hosted ``make_catalog_writer``, so the floor is 0 and ENFORCED.
# Acceptance: no bare ``Catalog(...)`` survives outside the substrate
# allowlist (catalog/ db/ daemon/).


def _catalog_check(extra_files=None, catalog_construction_allowlist_prefixes=None):
    if extra_files is None and catalog_construction_allowlist_prefixes is None:
        return _default_scan_result()

    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(
        repo_root=REPO_ROOT,
        extra_files=extra_files,
        catalog_construction_allowlist_prefixes=catalog_construction_allowlist_prefixes,
    )


def test_catalog_construction_baseline_matches_constant():
    """RDR-146 P1.2: the consumer-side ``Catalog(...)`` construction count
    equals the enforced floor (now 0). Locked as ``== CATALOG_CONSTRUCTION_BASELINE``
    (exact, not ``<=``) so any *new* bare construction fails loudly. The
    cutover routed all 49 original sites through the reader/writer factories."""
    from nexus.storage_boundary_lint import CATALOG_CONSTRUCTION_BASELINE

    result = _catalog_check()
    assert result.catalog_constructions == CATALOG_CONSTRUCTION_BASELINE


def test_catalog_construction_never_exceeds_baseline():
    """The acceptance criterion in one assertion: the live count must never
    rise above the recorded baseline. This is the gate ``nx doctor
    --fail-on-violation`` enforces in CI."""
    from nexus.storage_boundary_lint import CATALOG_CONSTRUCTION_BASELINE

    assert _catalog_check().catalog_constructions <= CATALOG_CONSTRUCTION_BASELINE


def test_catalog_construction_in_consumer_is_counted(tmp_path):
    """A direct ``Catalog(...)`` in consumer code (outside catalog/ db/
    daemon/) is counted into the baseline population."""
    base = _catalog_check().catalog_constructions
    target = tmp_path / "consumer.py"
    target.write_text(
        "from nexus.catalog import Catalog\n"
        "def bad(p):\n"
        "    return Catalog(p, p / '.catalog.db')\n"
    )
    result = _catalog_check(extra_files=[target])
    assert result.catalog_constructions == base + 1


def test_catalog_construction_aliased_import_is_counted(tmp_path):
    """``from nexus.catalog.catalog import Catalog as _Catalog; _Catalog(...)``
    resolves through alias tracking (indexer.py uses this form)."""
    base = _catalog_check().catalog_constructions
    target = tmp_path / "consumer_aliased.py"
    target.write_text(
        "from nexus.catalog.catalog import Catalog as _Catalog\n"
        "def bad(p):\n"
        "    return _Catalog(p, p / '.catalog.db')\n"
    )
    result = _catalog_check(extra_files=[target])
    assert result.catalog_constructions == base + 1


def test_catalog_sibling_classes_are_not_matched(tmp_path):
    """``CatalogStore`` / ``CatalogTaxonomy`` / ``CatalogDB`` are distinct
    symbols and must NOT be miscounted as ``Catalog`` constructions."""
    base = _catalog_check().catalog_constructions
    target = tmp_path / "siblings.py"
    target.write_text(
        "from nexus.db.t2.catalog import CatalogStore\n"
        "def ok(p):\n"
        "    return CatalogStore(p)\n"
    )
    result = _catalog_check(extra_files=[target])
    assert result.catalog_constructions == base


def test_catalog_construction_allowlist_includes_catalog_module():
    """nexus-i711w terminal-deletion end-state: ZERO ``Catalog(...)``
    constructions anywhere — allowlisted substrate included.

    Pre-deletion this asserted ``wide > narrow`` (widening the allowlist to
    empty counted the substrate's own legitimate constructions). With the
    local ``Catalog`` class deleted there is no legitimate construction
    site left, so the stronger claim holds and is the tripwire: any
    reappearance of a ``Catalog(...)`` construction — even under the still-
    configured substrate allowlist — is a reintroduction of the deleted
    class. The synthetic-offender tests above keep proving the counter
    itself still fires."""
    from nexus.storage_boundary_lint import (
        CATALOG_CONSTRUCTION_ALLOWLIST_PREFIXES,
    )

    wide = _catalog_check(catalog_construction_allowlist_prefixes=())
    narrow = _catalog_check()
    assert wide.catalog_constructions == 0
    assert narrow.catalog_constructions == 0
    assert "src/nexus/catalog/" in CATALOG_CONSTRUCTION_ALLOWLIST_PREFIXES


# ---------------------------------------------------------------------------
# RDR-151 Phase 3 (nexus-uzay8): taxonomy write boundary lint.
#
# All taxonomy WRITE methods must flow through t2_index_write (the daemon
# RPC boundary). A direct call like ``db.taxonomy.assign_topic(...)`` or
# ``taxonomy.delete_topic(...)`` outside src/nexus/db or src/nexus/daemon
# bypasses the single-writer invariant (RDR-128).
#
# This lint does NOT require inferring which variable holds a
# CatalogTaxonomy instance (that would need dataflow analysis). Instead
# it detects attribute-call AST nodes whose method name is in the banned
# set AND whose call site is NOT inside a lambda body. The lambda check
# handles the canonical routing pattern:
#     t2_index_write(lambda db: db.taxonomy.assign_topic(...))
# where the banned method name is present but correctly routed.
#
# Allowlist:
#   src/nexus/db/     — the taxonomy implementation itself
#   src/nexus/daemon/ — the daemon-side write host
#   _TAXONOMY_WRITE_SITE_ALLOWLIST — named per-file exact counts (RDR-186
#   P4: the per-line epsilon-allow escape token is retired; the two
#   surviving direct-write sites are enumerated here, and each carries a
#   documentation-only ``boundary-allow`` comment at the site).
#
# ---------------------------------------------------------------------------

_TAXONOMY_WRITE_METHODS: frozenset[str] = frozenset({
    "assign_topic",
    "persist_assignments",
    "persist_assignments_counted",
    "persist_discovered_topics",
    "persist_rebuild_topics",
    "persist_cross_links",
    "persist_split",
    "split_topic",
    "generate_cooccurrence_links",
    "refresh_projection_links",
    "update_topic_label",
    "mark_topic_reviewed",
    "rename_topic",
    "merge_topics",
    "delete_topic",
    "upsert_topic_links",
    "record_discover_count",
})

_TAXONOMY_WRITE_ALLOWLIST_PREFIXES: tuple[str, ...] = (
    "src/nexus/db/",
    "src/nexus/daemon/",
)

#: RDR-186 P4 named survivor set: direct taxonomy-write call sites outside
#: db/ + daemon/ that are deliberate. Per-file exact counts; a site beyond
#: a file's budget — or in a file not listed — is a violation.
_TAXONOMY_WRITE_SITE_ALLOWLIST: dict[str, int] = {
    # Deprecated assign_topic shim, no external callers; T2 write routes
    # through the store method.
    "src/nexus/taxonomy.py": 1,
    # `nx taxonomy split` service single-writer persist (split_topic).
    "src/nexus/commands/taxonomy_cmd.py": 1,
}


def _is_inside_t2_index_write_lambda(node: ast.AST, tree: ast.AST) -> bool:
    """True if *node* is inside a lambda that is a DIRECT positional or
    keyword argument of a ``t2_index_write(...)`` call.

    This is intentionally narrow: it only exempts the canonical routing
    pattern::

        t2_index_write(lambda db: db.taxonomy.assign_topic(...))

    A lambda passed to ANY other dispatcher (``bad_dispatcher``, a variable,
    etc.) does NOT get the exemption — the lint flags those as unrouted.

    Algorithm:
    1. Build a child -> parent map for the whole tree.
    2. Walk upward from *node*.
    3. If we encounter a ``Lambda`` node, check whether ITS parent is a
       ``Call`` node whose function name resolves to ``t2_index_write``.
    4. If so, return True; otherwise keep walking (the node may be inside a
       nested lambda that is not itself a t2_index_write argument).
    """
    parent_map: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parent_map[id(child)] = parent

    cur = node
    while id(cur) in parent_map:
        par = parent_map[id(cur)]
        if isinstance(par, ast.Lambda):
            # Check whether this lambda's immediate parent is a t2_index_write call.
            lambda_parent = parent_map.get(id(par))
            if lambda_parent is not None and isinstance(lambda_parent, ast.Call):
                func = lambda_parent.func
                # Direct name: t2_index_write(lambda ...)
                if isinstance(func, ast.Name) and func.id == "t2_index_write":
                    return True
                # Attribute form: module.t2_index_write(lambda ...)
                if isinstance(func, ast.Attribute) and func.attr == "t2_index_write":
                    return True
            # Lambda parent is NOT a t2_index_write call; keep walking upward.
        cur = par
    return False


def _taxonomy_write_violations(
    path: pathlib.Path, allowed: int = 0
) -> list[tuple[int, str]]:
    """Return (lineno, method_name) pairs for unrouted taxonomy write calls.

    Skips calls inside a ``t2_index_write`` lambda (correctly routed), then
    exempts the first *allowed* remaining sites in line order — the named
    per-file budget from ``_TAXONOMY_WRITE_SITE_ALLOWLIST`` (RDR-186 P4:
    the per-line escape token is retired; a comment grants nothing).
    """
    try:
        source = path.read_text()
    except (UnicodeDecodeError, OSError):
        return []
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError:
        return []

    violations: list[tuple[int, str]] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        method = func.attr
        if method not in _TAXONOMY_WRITE_METHODS:
            continue

        # Inside a t2_index_write lambda -> correctly routed, skip
        if _is_inside_t2_index_write_lambda(node, tree):
            continue

        violations.append((node.lineno, method))

    violations.sort()
    return violations[allowed:]


def _taxonomy_allowed(rel_posix: str) -> bool:
    return any(
        rel_posix.startswith(prefix)
        for prefix in _TAXONOMY_WRITE_ALLOWLIST_PREFIXES
    )


def _direct_taxonomy_write_sites() -> tuple[dict[str, int], list[str]]:
    """Per file outside db/ and daemon/, the count of unrouted taxonomy WRITE calls, and each site as ``  file:line: method()``."""
    live: dict[str, int] = {}
    where: list[str] = []
    for py in SRC_ROOT.rglob("*.py"):
        rel = py.relative_to(REPO_ROOT).as_posix()
        if not _taxonomy_allowed(rel) and (hits := _taxonomy_write_violations(py)):
            live[rel] = len(hits)
            where.extend(f"  {rel}:{ln}: {meth}()" for ln, meth in hits)
    return live, sorted(where)


def test_no_direct_taxonomy_write_in_a_file_with_no_entry() -> None:
    """Kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1) (RDR-258 Phase 0 step 5): a taxonomy WRITE outside db/ and daemon/ in a file with no
    ``_TAXONOMY_WRITE_SITE_ALLOWLIST`` entry bypasses the single-writer invariant (RDR-128): a real hazard with no red in the window,
    so it fails below the line as before this branch; converting it to a report item is a risk only Sam can accept. A site beyond
    a listed file's budget is a report item in the total below."""
    live, where = _direct_taxonomy_write_sites()
    unlisted = sorted(w for w in where if w.split(":")[0].strip() not in _TAXONOMY_WRITE_SITE_ALLOWLIST)
    assert not unlisted, taxonomy_report.DIRECTIVE + "\nSites in files with no entry:\n" + "\n".join(unlisted)


def test_taxonomy_write_sites_are_within_their_alarm_line() -> None:
    """RDR-151 Phase 3 (nexus-uzay8): a taxonomy WRITE call outside src/nexus/db/ or src/nexus/daemon/ on a direct handle (not inside a
    t2_index_write lambda) bypasses the single-writer invariant (RDR-128). Report mode (RDR-258, line 17): the total fails only above 4,
    tests/_taxonomy_write_site_report.py; a file whose count differs from _TAXONOMY_WRITE_SITE_ALLOWLIST is a report item (a file
    with no entry fails: test_no_direct_taxonomy_write_in_a_file_with_no_entry)."""
    live, where = _direct_taxonomy_write_sites()
    taxonomy_report.settle(live, dict(_TAXONOMY_WRITE_SITE_ALLOWLIST), "\n".join(where))


def test_taxonomy_write_lint_detects_synthetic_violation(
    tmp_path: pathlib.Path,
) -> None:
    """Self-test: a direct un-routed taxonomy write call must be flagged."""
    fake = tmp_path / "fake_taxonomy_writer.py"
    fake.write_text(
        "def bad(db):\n"
        "    db.taxonomy.assign_topic('doc-1', 42)\n"
    )
    hits = _taxonomy_write_violations(fake)
    assert hits, "lint gate did not detect direct assign_topic call"
    assert hits[0][1] == "assign_topic"


def test_taxonomy_write_lint_allows_lambda_routed_call(
    tmp_path: pathlib.Path,
) -> None:
    """Self-test: a call inside a t2_index_write lambda must NOT be flagged."""
    fake = tmp_path / "fake_taxonomy_routed.py"
    fake.write_text(
        "from nexus.mcp_infra import t2_index_write\n"
        "def ok(_did, _tid):\n"
        "    t2_index_write(lambda db: db.taxonomy.assign_topic(_did, _tid))\n"
    )
    hits = _taxonomy_write_violations(fake)
    assert hits == [], f"routed call inside t2_index_write lambda was flagged: {hits}"


def test_taxonomy_write_lint_flags_lambda_inside_other_dispatcher(
    tmp_path: pathlib.Path,
) -> None:
    """Self-test (tightened gate): a taxonomy write inside a lambda passed to
    ANY dispatcher OTHER than ``t2_index_write`` must be FLAGGED.

    The exemption is t2_index_write-specific: routing through an arbitrary
    ``bad_dispatcher`` does not satisfy the daemon-write-boundary invariant.
    This test proves the exemption is narrow, not a blanket all-lambda allow.
    """
    fake = tmp_path / "fake_taxonomy_wrong_dispatcher.py"
    fake.write_text(
        "def bad_dispatcher(fn): fn(None)\n"
        "def bad():\n"
        "    bad_dispatcher(lambda db: db.taxonomy.assign_topic('x', 1))\n"
    )
    hits = _taxonomy_write_violations(fake)
    assert hits, (
        "lambda inside non-t2_index_write dispatcher must be flagged; "
        "the exemption must be t2_index_write-specific"
    )
    assert any(meth == "assign_topic" for _, meth in hits)


def test_taxonomy_write_lint_epsilon_token_does_not_suppress(
    tmp_path: pathlib.Path,
) -> None:
    """Self-test (RDR-186 P4 inversion): an old-style epsilon-allow comment
    on the call line grants NOTHING — the per-line escape is retired."""
    fake = tmp_path / "fake_taxonomy_token_retired.py"
    fake.write_text(
        "def bad(db):\n"
        "    db.taxonomy.delete_topic(1)  # epsilon-allow: taxonomy CLI factory read-only\n"
    )
    hits = _taxonomy_write_violations(fake)
    assert hits, "the retired epsilon-allow token must not suppress"


def test_taxonomy_write_lint_named_budget_exempts_first_n(
    tmp_path: pathlib.Path,
) -> None:
    """Self-test: a named per-file budget exempts the first N sites in line
    order; the site beyond the budget is still flagged."""
    fake = tmp_path / "fake_taxonomy_budget.py"
    fake.write_text(
        "def a(db):\n"
        "    db.taxonomy.delete_topic(1)\n"
        "def b(db):\n"
        "    db.taxonomy.delete_topic(2)\n"
    )
    hits = _taxonomy_write_violations(fake, allowed=1)
    assert hits == [(4, "delete_topic")], (
        f"budget must exempt line 2 and keep line 4: {hits}"
    )


# ---------------------------------------------------------------------------
# nexus-qnp5s: catalog._db access baseline
#
# All consumer-side ``._db`` accesses outside ``src/nexus/catalog/`` are
# the service-mode migration surface. Baseline seeded at 46 (AST count
# after the nexus-qnp5s 20-site migration; commands/ sites are future work).
# The ratchet asserts ``<= CATALOG_DB_ACCESS_BASELINE`` so new sites fail CI.
# ---------------------------------------------------------------------------


def _db_access_check(extra_files=None, catalog_db_access_allowlist_prefixes=None):
    if extra_files is None and catalog_db_access_allowlist_prefixes is None:
        return _default_scan_result()

    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(
        repo_root=REPO_ROOT,
        extra_files=extra_files,
        catalog_db_access_allowlist_prefixes=catalog_db_access_allowlist_prefixes,
    )


def test_catalog_db_access_never_exceeds_baseline():
    """nexus-qnp5s: the ._db access count outside catalog/ must not exceed
    the seeded baseline. Any new ._db access in consumer code causes CI to
    fail until the baseline is explicitly bumped (monotonic non-increase)."""
    from nexus.storage_boundary_lint import CATALOG_DB_ACCESS_BASELINE

    result = _db_access_check()
    assert result.catalog_db_accesses <= CATALOG_DB_ACCESS_BASELINE, (
        f"catalog._db accesses ({result.catalog_db_accesses}) exceed "
        f"baseline ({CATALOG_DB_ACCESS_BASELINE})"
    )


def test_catalog_db_access_in_consumer_is_counted(tmp_path):
    """A new ``cat._db`` access in consumer code (outside catalog/) is
    counted, pushing the metric above the current floor."""
    base = _db_access_check().catalog_db_accesses
    target = tmp_path / "new_consumer.py"
    target.write_text(
        "def bad(cat):\n"
        "    return cat._db.execute('SELECT 1').fetchone()\n"
    )
    result = _db_access_check(extra_files=[target])
    assert result.catalog_db_accesses == base + 1


def test_catalog_db_access_epsilon_token_does_not_suppress(tmp_path):
    """RDR-186 P4 inversion: a ``._db`` access annotated with the retired
    epsilon-allow token is counted like any other — a comment grants
    nothing."""
    base = _db_access_check().catalog_db_accesses
    target = tmp_path / "guarded_consumer.py"
    target.write_text(
        "def ok(cat):\n"
        "    conn = cat._db._conn  # epsilon-allow: guarded SQLite-only path (service guard above)\n"
    )
    result = _db_access_check(extra_files=[target])
    assert result.catalog_db_accesses == base + 1


def test_catalog_db_access_in_catalog_module_not_counted(tmp_path):
    """``._db`` accesses inside ``src/nexus/catalog/`` are allowlisted
    (they implement the Catalog class itself) and must NOT count."""
    from nexus.storage_boundary_lint import scan_repo

    cat_dir = tmp_path / "src" / "nexus" / "catalog"
    cat_dir.mkdir(parents=True)
    target = cat_dir / "internal.py"
    target.write_text(
        "def _ok(self):\n"
        "    return self._db.execute('SELECT 1')\n"
    )
    # With the allowlist pointing at this tmp tree, the catalog/ file is excluded.
    result = scan_repo(
        repo_root=tmp_path,
        allowlist_prefixes=(),
        catalog_db_access_allowlist_prefixes=("src/nexus/catalog/",),
    )
    assert result.catalog_db_accesses == 0


def test_catalog_db_access_metric_dict_includes_field():
    """The ``as_metric_dict`` helper must include ``catalog_db_accesses``
    so T2 telemetry storage receives the new metric."""
    from nexus.storage_boundary_lint import LintResult

    r = LintResult(catalog_db_accesses=7)
    assert r.as_metric_dict()["catalog_db_accesses"] == 7


# ---------------------------------------------------------------------------
# nexus-9613q.1 (Part 2 of nexus-pyzk7): T2 raw-handle .conn/._lock access lint.
#
# A consumer that reaches ``<x>.<t2_store>.conn`` or ``<x>.<t2_store>._lock``
# (store ∈ taxonomy, document_aspects, telemetry, memory, plans, chash_index,
# aspect_queue, document_highlights) assumes a raw SQLite handle. In service
# mode (the 6.0 default) that store resolves to an Http*Store with no ``.conn``
# / ``._lock`` — the access raises AttributeError, which several call sites
# swallow inside ``try/except``, silently dropping the operation (the exact
# telemetry silent-loss class nexus-pyzk7 fixed). The lint counts raw-handle
# accesses outside src/nexus/db/ + src/nexus/daemon/ beyond the named
# T2_RAW_HANDLE_ALLOWLIST budget (RDR-186 P4: the per-line escape token is
# retired; the one hasattr-guarded survivor pair in catalog_cmds/report.py
# is enumerated by file with an exact count).
# ---------------------------------------------------------------------------


def _raw_handle_check(extra_files=None, t2_raw_handle_access_allowlist_prefixes=None,
                      t2_raw_handle_allowlist=None):
    if (
        extra_files is None
        and t2_raw_handle_access_allowlist_prefixes is None
        and t2_raw_handle_allowlist is None
    ):
        return _default_scan_result()

    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(
        repo_root=REPO_ROOT,
        extra_files=extra_files,
        t2_raw_handle_access_allowlist_prefixes=t2_raw_handle_access_allowlist_prefixes,
        t2_raw_handle_allowlist=t2_raw_handle_allowlist,
    )


def test_t2_raw_handle_conn_in_consumer_is_counted(tmp_path):
    """``db.taxonomy.conn`` in consumer code is counted into the baseline."""
    base = _raw_handle_check().t2_raw_handle_accesses
    target = tmp_path / "raw_conn_consumer.py"
    target.write_text(
        "def bad(db):\n"
        "    return db.taxonomy.conn.execute('SELECT 1').fetchone()\n"
    )
    result = _raw_handle_check(extra_files=[target])
    assert result.t2_raw_handle_accesses == base + 1


def test_t2_raw_handle_lock_is_counted(tmp_path):
    """``db.document_aspects._lock`` (the ``._lock`` attr) is also counted."""
    base = _raw_handle_check().t2_raw_handle_accesses
    target = tmp_path / "raw_lock_consumer.py"
    target.write_text(
        "def bad(db):\n"
        "    with db.document_aspects._lock:\n"
        "        pass\n"
    )
    result = _raw_handle_check(extra_files=[target])
    assert result.t2_raw_handle_accesses == base + 1


def test_t2_raw_handle_epsilon_token_does_not_suppress(tmp_path):
    """RDR-186 P4 inversion: a raw-handle access tagged with the retired
    epsilon-allow token IS counted — a comment grants nothing."""
    base = _raw_handle_check().t2_raw_handle_accesses
    target = tmp_path / "raw_guarded_consumer.py"
    target.write_text(
        "def ok(db):\n"
        "    conn = db.taxonomy.conn  "
        "# epsilon-allow: service handled above via storage_backend_for branch\n"
        "    return conn\n"
    )
    result = _raw_handle_check(extra_files=[target])
    assert result.t2_raw_handle_accesses == base + 1


def test_t2_raw_handle_named_allowlist_exempts(tmp_path):
    """A raw-handle reach covered by a named per-file budget is NOT counted
    (the report.py hasattr-guarded survivor pattern); a reach beyond the
    budget is."""
    from nexus.storage_boundary_lint import T2_RAW_HANDLE_ALLOWLIST

    base = _raw_handle_check().t2_raw_handle_accesses
    target = tmp_path / "raw_named_consumer.py"
    target.write_text(
        "def ok(db):\n"
        "    conn = db.taxonomy.conn\n"
        "    with db.taxonomy._lock:\n"
        "        pass\n"
    )
    result = _raw_handle_check(
        extra_files=[target],
        t2_raw_handle_allowlist={**T2_RAW_HANDLE_ALLOWLIST, str(target): 1},
    )
    assert result.t2_raw_handle_accesses == base + 1, (
        "one site within budget exempt, the second counted"
    )


def test_t2_raw_handle_non_store_attr_not_matched(tmp_path):
    """``foo.bar.conn`` where ``bar`` is not a T2 store name must NOT match —
    the matcher is precise to ``<x>.<t2_store>.conn|._lock`` to avoid the
    generic-attribute-name false positive."""
    base = _raw_handle_check().t2_raw_handle_accesses
    target = tmp_path / "unrelated_conn.py"
    target.write_text(
        "def ok(client):\n"
        "    return client.pool.conn\n"  # pool is not a T2 store
    )
    result = _raw_handle_check(extra_files=[target])
    assert result.t2_raw_handle_accesses == base


# test_t2_raw_handle_short_epsilon_reason_does_not_suppress retired with
# the token machinery (RDR-186 P4): there is no reason-length floor to
# test because there is no per-line escape at all — see
# test_t2_raw_handle_epsilon_token_does_not_suppress.


def test_t2_raw_handle_db_and_daemon_allowlisted(tmp_path):
    """The raw-handle population is ZERO even with the allowlist off.

    This used to assert widening the allowlist (db/ + daemon/) counted
    strictly MORE — those trees legitimately held raw handles while the
    SQLite stores existed. RDR-158 P3 (nexus-7bomn) collapsed the last
    guarded consumer reaches and the stores themselves are gone, so the
    census is empty repo-wide; pin THAT, so any new raw reach — inside
    or outside the allowlist — moves a number somebody must explain."""
    wide = _raw_handle_check(t2_raw_handle_access_allowlist_prefixes=())
    narrow = _raw_handle_check()
    assert wide.t2_raw_handle_accesses == 0, (
        f"new raw-handle reaches appeared: "
        f"{[(v.file, v.line, v.symbol) for v in wide.t2_raw_handle_access_sites]}"
    )
    assert narrow.t2_raw_handle_accesses == 0


def test_t2_raw_handle_never_exceeds_baseline():
    """nexus-9613q.1: the live un-annotated raw-handle count must not exceed
    the recorded baseline. Ratchets to 0 as .3 (hook_registry) and .4
    (collection_health/audit/merge) land in this branch."""
    from nexus.storage_boundary_lint import T2_RAW_HANDLE_BASELINE

    result = _raw_handle_check()
    assert result.t2_raw_handle_accesses <= T2_RAW_HANDLE_BASELINE, (
        f"raw-handle accesses ({result.t2_raw_handle_accesses}) exceed "
        f"baseline ({T2_RAW_HANDLE_BASELINE}): "
        f"{[(v.file, v.line, v.symbol) for v in result.t2_raw_handle_access_sites]}"
    )


def test_t2_raw_handle_metric_dict_includes_field():
    """``as_metric_dict`` must surface ``t2_raw_handle_accesses`` for T2
    telemetry storage."""
    from nexus.storage_boundary_lint import LintResult

    r = LintResult(t2_raw_handle_accesses=5)
    assert r.as_metric_dict()["t2_raw_handle_accesses"] == 5


def test_t2_raw_handle_aliased_access_is_a_documented_blind_spot(tmp_path):
    """nexus-9613q review M3: the matcher catches only the literal two-level
    chain. An aliased access and a getattr() form are NOT counted — this test
    PINS that known limit so the gap is explicit (documented, not silent) and a
    future tightening that closes it will trip this test deliberately."""
    base = _raw_handle_check().t2_raw_handle_accesses
    target = tmp_path / "aliased_raw.py"
    target.write_text(
        "def via_alias(db):\n"
        "    s = db.taxonomy\n"
        "    return s.conn.execute('SELECT 1')\n"   # alias — not matched
        "def via_getattr(db):\n"
        "    return getattr(db.taxonomy, 'conn')\n"  # getattr — not matched
    )
    result = _raw_handle_check(extra_files=[target])
    assert result.t2_raw_handle_accesses == base


# ---------------------------------------------------------------------------
# GH #1373: ._client_for(...) backend-private method reach.
#
# T3Database's ._client_for(collection_name) is a backend-internal helper
# that returns the raw ChromaDB client. HttpVectorClient — production's
# make_t3() return value in both local and cloud mode since RDR-155 P4a.2 —
# has no such method at all, so any consumer-side reach raises
# AttributeError at runtime (the exporter.py / manifest_backfill.py bug).
# Enforced HARD at baseline 0: db/ is the only legitimate owner.
# ---------------------------------------------------------------------------


def _client_for_check(extra_files=None, client_for_allowlist_prefixes=None):
    if extra_files is None and client_for_allowlist_prefixes is None:
        return _default_scan_result()

    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(
        repo_root=REPO_ROOT,
        extra_files=extra_files,
        client_for_allowlist_prefixes=client_for_allowlist_prefixes,
    )


def test_client_for_call_outside_db_is_violation(tmp_path):
    """A consumer-side ``db._client_for(name)`` call is a hard violation."""
    target = tmp_path / "client_for_offender.py"
    target.write_text(
        "def bad(db, name):\n"
        "    return db._client_for(name).get_collection(name)\n"
    )
    result = _client_for_check(extra_files=[target])
    matched = [
        v for v in result.violations
        if v.file == str(target) and v.symbol == "_client_for"
    ]
    assert len(matched) == 1
    assert matched[0].line == 2


def test_client_for_epsilon_token_does_not_suppress(tmp_path):
    """RDR-186 P4 inversion: the retired epsilon-allow token no longer
    suppresses a ``._client_for`` violation — consistent with every other
    rule in this module."""
    target = tmp_path / "client_for_allowed.py"
    target.write_text(
        "def ok(db, name):\n"
        "    return db._client_for(name)  # epsilon-allow: documented exception here\n"
    )
    result = _client_for_check(extra_files=[target])
    matched = [v for v in result.violations if v.file == str(target)]
    assert len(matched) == 1


def test_client_for_allowed_in_db_directory(tmp_path):
    """A ``._client_for(...)`` call inside a file under ``src/nexus/db/`` is
    NOT a violation — db/ is the substrate that legitimately owns it."""
    from nexus.storage_boundary_lint import scan_repo

    db_dir = tmp_path / "src" / "nexus" / "db"
    db_dir.mkdir(parents=True)
    target = db_dir / "internal.py"
    target.write_text(
        "def _ok(self, name):\n"
        "    return self._client_for(name).get_collection(name)\n"
    )
    result = scan_repo(
        repo_root=tmp_path,
        allowlist_prefixes=(),
        client_for_allowlist_prefixes=("src/nexus/db/",),
    )
    assert result.total_violations == 0


def test_client_for_baseline_is_zero_in_repo():
    """The live repo has zero un-annotated ``._client_for(...)`` reaches
    outside ``db/`` (GH #1373 fixed both call sites: exporter.py and
    manifest_backfill.py now route through ``get_collection()``)."""
    result = _client_for_check()
    client_for_violations = [
        v for v in result.violations if v.symbol == "_client_for"
    ]
    assert client_for_violations == [], (
        f"un-annotated ._client_for(...) reach outside db/: "
        f"{[(v.file, v.line) for v in client_for_violations]}"
    )


# ---------------------------------------------------------------------------
# GH #1374 sibling class: Catalog._dir backend-private attribute reach.
#
# Catalog's ._dir is the on-disk catalog directory; HttpCatalogClient (the
# service-mode catalog handle) has no such attribute. NOT yet enforced as a
# hard violation — one known site remains (commands/catalog_cmds/backups.py)
# pending its own cutover. Counted baseline, mirrors catalog_db_accesses.
# ---------------------------------------------------------------------------


def _catalog_dir_check(extra_files=None, catalog_dir_access_allowlist_prefixes=None):
    if extra_files is None and catalog_dir_access_allowlist_prefixes is None:
        return _default_scan_result()

    from nexus.storage_boundary_lint import scan_repo

    return scan_repo(
        repo_root=REPO_ROOT,
        extra_files=extra_files,
        catalog_dir_access_allowlist_prefixes=catalog_dir_access_allowlist_prefixes,
    )


def test_catalog_dir_access_in_consumer_is_counted(tmp_path):
    """A ``cat._dir`` access in consumer code (outside catalog/ + daemon/)
    is counted into the baseline population."""
    base = _catalog_dir_check().catalog_dir_accesses
    target = tmp_path / "dir_consumer.py"
    target.write_text(
        "def bad(cat):\n"
        "    return cat._dir / 'backups'\n"
    )
    result = _catalog_dir_check(extra_files=[target])
    assert result.catalog_dir_accesses == base + 1


def test_catalog_dir_access_epsilon_token_does_not_suppress(tmp_path):
    """RDR-186 P4 inversion: a ``._dir`` access annotated with the retired
    epsilon-allow token IS counted."""
    base = _catalog_dir_check().catalog_dir_accesses
    target = tmp_path / "dir_guarded_consumer.py"
    target.write_text(
        "def ok(cat):\n"
        "    return cat._dir  # epsilon-allow: documented deleted-backups path\n"
    )
    result = _catalog_dir_check(extra_files=[target])
    assert result.catalog_dir_accesses == base + 1


def test_catalog_dir_access_in_catalog_module_not_counted(tmp_path):
    """``._dir`` accesses inside ``src/nexus/catalog/`` are allowlisted
    (the Catalog class itself owns and defines the attribute)."""
    from nexus.storage_boundary_lint import scan_repo

    cat_dir = tmp_path / "src" / "nexus" / "catalog"
    cat_dir.mkdir(parents=True)
    target = cat_dir / "internal.py"
    target.write_text(
        "def _ok(self):\n"
        "    return self._dir / 'owners.jsonl'\n"
    )
    result = scan_repo(
        repo_root=tmp_path,
        allowlist_prefixes=(),
        catalog_dir_access_allowlist_prefixes=("src/nexus/catalog/",),
    )
    assert result.catalog_dir_accesses == 0


def test_catalog_dir_access_db_and_daemon_allowlisted(tmp_path):
    """catalog/ AND daemon/ are allowlisted by default; narrowing the
    allowlist to catalog/-only must count strictly more (daemon/'s own
    unrelated ``self._dir`` — e.g. ServiceRegistry's lease directory —
    stops being excluded)."""
    wide = _catalog_dir_check(
        catalog_dir_access_allowlist_prefixes=("src/nexus/catalog/",)
    ).catalog_dir_accesses
    narrow = _catalog_dir_check().catalog_dir_accesses
    assert wide > narrow, (
        "daemon/'s own self._dir sites (e.g. ServiceRegistry) should be "
        "exempt by default"
    )


def test_catalog_dir_access_never_exceeds_baseline():
    """The live ._dir access count outside catalog/ + daemon/ must not
    exceed the seeded baseline (one known site,
    commands/catalog_cmds/backups.py, pending its own cutover)."""
    from nexus.storage_boundary_lint import CATALOG_DIR_ACCESS_BASELINE

    result = _catalog_dir_check()
    assert result.catalog_dir_accesses <= CATALOG_DIR_ACCESS_BASELINE, (
        f"catalog._dir accesses ({result.catalog_dir_accesses}) exceed "
        f"baseline ({CATALOG_DIR_ACCESS_BASELINE})"
    )


def test_catalog_dir_access_metric_dict_includes_field():
    """``as_metric_dict`` must surface ``catalog_dir_accesses`` for T2
    telemetry storage."""
    from nexus.storage_boundary_lint import LintResult

    r = LintResult(catalog_dir_accesses=3)
    assert r.as_metric_dict()["catalog_dir_accesses"] == 3
