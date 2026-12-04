# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-146xx.18, RDR-186; src/nexus
# class: A
"""NO-SQLITE terminal ratchet (Hal directive 2026-07-18; RDR-186 P4,
bead nexus-146xx.18).

Nexus migrated from SQLite to PG in EVERY mode, and the migration is
COMPLETE on the client: RDR-158 P4 (nexus-i711w) deleted the SQLite
stores, schema, and migration chain; RDR-155 P4b deleted Chroma; RDR-186
P1-P3 retired the opt-out and the stray substrates. This suite is the
closing ratchet — it no longer freezes a census of known debt, it
asserts the debt is ZERO:

* NO inline SQLite DDL (``CREATE [VIRTUAL] TABLE``) anywhere in ``src/``.
* NO per-line ``# epsilon-allow:`` escape tokens anywhere in ``src/`` —
  the self-service exemption mechanism is retired with the last SQLite
  site (RDR-186 D1/D6). Surviving legitimate sites are enumerated in
  EXPLICIT NAMED allowlists in ``storage_boundary_lint.py`` (per-file
  exact counts, reason beside each entry) — growing one is a reviewed
  edit to that file, never a comment.
* NO ``sqlite3.connect`` anywhere in ``src/`` beyond the two READ-ONLY
  frozen-migration-source diagnostics named in
  ``storage_boundary_lint.SQLITE_CONNECT_ALLOWLIST`` (down from three at
  nexus-ay18d — health.py's write-shaped PRAGMA/FTS5 probe was ported off
  SQLite onto the engine's GET /version instead).
* ``ALTER TABLE`` text appears only at the named PG/Liquibase sites in
  :data:`PG_ALTER_TABLE_ALLOWLIST` — every survivor is Postgres DDL
  prose (changeset recipes, admin-SQL allowlist patterns), not SQLite.

A NEW SQLite site is a HARD TEST FAILURE, not a number to bump: there is
no census left to edit and no escape token left to write. Directive of
record: T2 ``nexus/directive-no-sqlite-pg-everywhere``; AGENTS.md hot
rule; retirement epic nexus-146xx.

Scanner is deliberately dumb (regex, per file) for the DDL and token
axes: the goal is a tripwire that cannot be silently satisfied.
``storage_boundary_lint.py`` remains the AST-precise boundary check
(``sqlite3.connect`` incl. aliased forms — a different axis than DDL
statements). NOTE (zero-review Sig-3): the ``sqlite3.connect`` arm scans
the whole of ``src/`` UNCONDITIONALLY — ``allowlist_prefixes`` gates only
the ``voyageai.Client`` arm; the connect assertion below passes ``()``
merely so the voyageai arm is also prefix-free in that scan, not because
the connect arm needs it.

REPORT MODE (RDR-258 Phase 0 step 5, nexus-2jomg.1), for the PG side only. The count of ``ALTER TABLE`` mentions in the named PG sites was
an exact per-file ledger (no red run in the 2026-09-23..11-23 window; 6 mentions in 4 files, flat; T2
``nexus/rdr258-phase0-first-report-2026-12-03`` section 4, item 16). It now fails only above ``PG_ALTER_TABLE_ALARM_LINE`` (8: today's 6
plus 2; T2 ``nexus/sam-ruling-rdr258-phase0-first-report-2026-12-04``, line 16); below it each run prints one report line and lists every
file whose count differs from ``PG_ALTER_TABLE_ALLOWLIST`` (growth, a file with no entry, a stale entry). The SQLite side is NOT report
mode and stays failing at zero (Sam's hot rule): no inline SQLite DDL, no ``# epsilon-allow:`` token, ``SQLITE_CONNECT_ALLOWLIST`` empty,
no SQLite in ``service/``. ``ALTER TABLE`` text in a file with NO ``PG_ALTER_TABLE_ALLOWLIST`` entry is kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1)
(``test_alter_table_only_in_named_files``), as before this branch: the dumb regex cannot tell PG prose from SQLite, there was no red in
the window, and converting it to a report item is a risk only Sam can accept. Growth inside a listed file still reports.
"""
from __future__ import annotations

import pathlib
import re
import warnings

import pytest

from tests import _count_report as count

pytestmark = pytest.mark.lint

NAME = "no_new_sqlite"
KEY = "alter_table_mentions"
HISTORY_ENV = "NX_NO_NEW_SQLITE_HISTORY"
#: Sam's line (2026-12-04): the count of ``ALTER TABLE`` mentions in ``src/`` fails only above it.
PG_ALTER_TABLE_ALARM_LINE = 8

REPO_ROOT = pathlib.Path(__file__).parent.parent
SRC = REPO_ROOT / "src" / "nexus"

_DDL_RE = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE", re.IGNORECASE)
_ALTER_RE = re.compile(r"ALTER\s+TABLE", re.IGNORECASE)
_EPSILON_RE = re.compile(r"#\s*epsilon-allow\s*:")

_DIRECTIVE = (
    "NO SQLite (Hal directive 2026-07-18): SQLite is DELETED as a storage "
    "substrate — there is no census to bump and no per-line escape token. "
    "New persistent state goes to PG through Liquibase via the engine, in "
    "every mode. A legitimate new PG DDL mention belongs in the named "
    "allowlist in this file (an explicit Hal decision recorded on a bead, "
    "referenced inline); anything SQLite-shaped is forbidden outright. "
    "See T2 nexus/directive-no-sqlite-pg-everywhere and epic nexus-146xx."
)

#: The only files in ``src/`` allowed to contain ``ALTER TABLE`` text — all
#: of it is POSTGRES DDL prose (Liquibase changeset recipes an operator
#: hands to the engine, or the admin-SQL allowlist that recognises PG
#: statements), never an executed SQLite statement. The dumb regex cannot
#: tell dialects apart, so the allowlist names each survivor with its
#: reason; exact counts, both directions (a stale entry is a lie about
#: the ledger).
PG_ALTER_TABLE_ALLOWLIST: dict[str, int] = {
    # PG changeset RECIPE for the retired runtime promotion verb: module
    # docstring template + PROMOTION_RETIRED message (nexus-70x7y).
    "src/nexus/aspect_promotion.py": 2,
    # Comment stating the runtime statement is GONE (nexus-70x7y).
    "src/nexus/commands/enrich.py": 1,
    # RDR-180 .6: PG `ALTER TABLE ... VALIDATE CONSTRAINT` allowlist regex
    # + docstring.
    "src/nexus/db/admin_sql.py": 2,
    # PG/Liquibase RLS syntax in a comment (near _check_rls_present).
    "src/nexus/health.py": 1,
    # RDR-180 .6: PG `ALTER TABLE ... VALIDATE CONSTRAINT` statement text —
    # WAS src/nexus/upgrade_ladder/rungs/chash_rekey.py, deleted whole-file
    # at nexus-lgdel.l1 (the rung it implemented retired with it).
}


def _count_matches(pattern: re.Pattern[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in SRC.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        n = len(pattern.findall(path.read_text(encoding="utf-8")))
        if n:
            counts[path.relative_to(REPO_ROOT).as_posix()] = n
    return counts


def test_zero_inline_sqlite_ddl() -> None:
    """RDR-186 P4 end-state D1: src/ carries ZERO inline SQLite CREATE
    TABLE statements. The last inline-DDL site (db/migrations.py) died in
    RDR-158 P4 Stage 4; this asserts it stays dead."""
    live = _count_matches(_DDL_RE)
    assert not live, (
        f"inline SQLite DDL appeared at {live}: this is a HARD FAILURE, "
        f"not a census to bump. {_DIRECTIVE}"
    )


def test_zero_epsilon_allow_tokens() -> None:
    """RDR-186 P4 end-state D6: the per-line escape token is RETIRED with
    the last SQLite site — with no site left there is nothing to allow.
    Surviving read-only diagnostics are named (file + exact count + reason)
    in storage_boundary_lint.py's explicit allowlists instead."""
    live = _count_matches(_EPSILON_RE)
    assert not live, (
        f"'# epsilon-allow:' token(s) appeared at {live}: the self-service "
        f"per-line exemption is retired. Route through the substrate, or — "
        f"for a genuinely irreducible site — add a named entry to the "
        f"appropriate allowlist in storage_boundary_lint.py with an "
        f"explicit Hal decision recorded on a bead. {_DIRECTIVE}"
    )


def _assess(live: dict[str, int], ledger: dict[str, int], alarm_line: int = PG_ALTER_TABLE_ALARM_LINE,
            env: count.Environment | None = None) -> count.Assessment:
    """The verdict of one run: the live total of ``ALTER TABLE`` mentions against Sam's line, the ledger's sum as the baseline, every
    file whose live count differs from its entry (growth, a file with no entry, a stale entry) as a report item."""
    notes = [
        f"file {f}: {ledger.get(f, 0)} -> {live.get(f, 0)}" + (" (no entry: PG prose needs a named reason; SQLite is forbidden)" if f not in ledger else "")
        for f in sorted(live.keys() | ledger.keys()) if live.get(f, 0) != ledger.get(f, 0)
    ]
    return count.assess(
        name=NAME, key=KEY, live_total=sum(live.values()), pin=sum(ledger.values()), alarm_line=alarm_line, notes=notes,
        previous_runs=env.previous if env else (), label=env.label if env else "", unit="ALTER TABLE mentions",
        context="nexus-146xx.18, RDR-186 P4; alarm line RDR-258 Phase 0 step 5",
        directive="If the text is PG DDL prose, add a named allowlist entry with its reason; if it is SQLite, it is forbidden outright. "
        + _DIRECTIVE,
    )


def test_alter_table_only_in_named_files() -> None:
    """Kept failing by Sam's ruling 2026-12-04 (board ask colophon/alarm-unlisted-hazard-sites, option 1) (RDR-258 Phase 0 step 5): ``ALTER TABLE`` text in a file with no allowlist entry is a hard failure
    below the line too, as before this branch: if it is PG DDL prose add a named entry with its reason; if it is SQLite it is
    forbidden outright."""
    unlisted = sorted(f"{f}: {n}" for f, n in _count_matches(_ALTER_RE).items() if f not in PG_ALTER_TABLE_ALLOWLIST)
    assert not unlisted, f"ALTER TABLE text in file(s) with no named allowlist entry: {unlisted}. {_DIRECTIVE}"


def test_alter_table_count_is_within_its_alarm_line() -> None:
    """Every surviving ``ALTER TABLE`` mention is named PG/Liquibase prose. Report mode: the total fails only above
    ``PG_ALTER_TABLE_ALARM_LINE``; growth in a listed file and a stale entry are report items below it (a file with no entry fails:
    ``test_alter_table_only_in_named_files``)."""
    env = count.environment(KEY, HISTORY_ENV)
    outcome = _assess(_count_matches(_ALTER_RE), dict(PG_ALTER_TABLE_ALLOWLIST), env=env)
    count.publish(outcome, env, KEY, "no-new-sqlite: PG ALTER TABLE mentions", "no-new-sqlite")
    if outcome.failed:
        pytest.fail(outcome.failure())
    warnings.warn(outcome.report(), stacklevel=1)  # tests/_report_mode_plugin.py prints the line again at line start


def test_no_unallowlisted_sqlite_connect_anywhere() -> None:
    """RDR-186 P4 end-state D1/D6, connect axis: the AST scan (aliased
    forms included) over ALL of src/ — path prefixes disabled, so db/ is
    in scope too — finds NO sqlite3.connect at all. The allowlist is empty
    since 2026-08-29 (there is no path back to the Chroma/SQLite era)."""
    from nexus.storage_boundary_lint import (
        SQLITE_CONNECT_ALLOWLIST,
        scan_repo,
    )

    result = scan_repo(repo_root=REPO_ROOT, allowlist_prefixes=())
    sqlite_violations = [
        (v.file, v.line) for v in result.violations if v.symbol == "sqlite3.connect"
    ]
    assert sqlite_violations == [], (
        f"sqlite3.connect outside the named allowlist at {sqlite_violations}: "
        f"this is a HARD FAILURE — SQLite is deleted as a storage substrate "
        f"and there is no escape token. {_DIRECTIVE}"
    )
    # Exact-ledger discipline: the live allowlisted population equals the
    # allowlist sum. A survivor being deleted must lower its named entry.
    assert result.sqlite_allowlisted_connects == sum(
        SQLITE_CONNECT_ALLOWLIST.values()
    ), (
        f"live allowlisted-connect count "
        f"({result.sqlite_allowlisted_connects}) != allowlist sum "
        f"({sum(SQLITE_CONNECT_ALLOWLIST.values())}): a named survivor was "
        "removed (good!) — lower its SQLITE_CONNECT_ALLOWLIST entry so the "
        "ledger stays exact."
    )
    # The terminal survivor set is exactly the two read-only diagnostics
    # (3 -> 2 at nexus-ay18d).
    # RETIRED EMPTY 2026-08-29 (Hal: "there is no path back to chromadb
    # sqlite"): the two frozen-source probes went with their RDR-176 Gap-2
    # rationale. 3 -> 2 at nexus-ay18d, 2 -> 0 here; never up again without a
    # fresh Hal decision on a bead.
    assert sum(SQLITE_CONNECT_ALLOWLIST.values()) == 0
    # Liveness: an allowlist entry naming a dead file is a free slot a
    # future connect could squat in without review.
    dead = sorted(
        f for f in SQLITE_CONNECT_ALLOWLIST if not (REPO_ROOT / f).is_file()
    )
    assert not dead, (
        f"SQLITE_CONNECT_ALLOWLIST entr(y/ies) name no live file: {dead} — "
        "delete the entry with the file."
    )


def test_scanner_is_nonvacuous() -> None:
    """The empty-asserts above must FAIL when debt exists — prove the
    scanner still sees the tree and the regexes still bite, so an
    all-clean result means clean, not broken scan (path drift, encoding)."""
    # The tree is substantial: rglob must see hundreds of files.
    n_files = sum(
        1 for p in SRC.rglob("*.py") if "__pycache__" not in p.parts
    )
    assert n_files > 200, f"scan saw only {n_files} files under {SRC}"
    # The regexes still match their targets (synthetic positives).
    assert _DDL_RE.search("CREATE TABLE t (id INTEGER)")
    assert _DDL_RE.search("create virtual table t using fts5(x)")
    assert _ALTER_RE.search("ALTER TABLE t ADD COLUMN c")
    assert _EPSILON_RE.search("conn = f()  # epsilon-allow: some old reason")
    # _count_matches reads real file content end-to-end: a pattern every module matches finds hundreds of files. (Not the ALTER scan:
    # a fall is a report item, so every named PG survivor may die without this floor failing.)
    assert len(_count_matches(re.compile(r"^import ", re.MULTILINE))) > 200, "_count_matches read no real file content"


# ── Act 3 (service/ half): the Java engine tree carries NO SQLite ────────────
#
# nexus-146xx.18's end state is verbatim "no sqlite3.connect / CREATE TABLE
# outside the allowlist across src/ AND service/" — the zero-critique
# Critical: a one-time clean grep is a point-in-time claim, not a ratchet.
# This mechanizes the service/ half. Allowed, by name:
#   * Liquibase changelogs (service/src/main/resources/db/changelog/**) —
#     the ONLY sanctioned DDL home (ALL-DDL-through-Liquibase directive).
#   * the test-scoped sqlite-jdbc dependency in service/pom.xml — the
#     deliberate FTS5 unicode61 parity comparand (RDR-155 P3). Its scope
#     must STAY test; a scope change is a violation, not a bump.

_SERVICE = REPO_ROOT / "service" / "src"
_SERVICE_CHANGELOG = REPO_ROOT / "service" / "src" / "main" / "resources" / "db" / "changelog"
_SERVICE_TEST = _SERVICE / "test"
# The vendored ddl_utils and dml_utils libraries (RDR-246, nexus-f3yqd.2.10): those libraries' own Liquibase
# sqlFile bodies, copied byte for byte at a pinned revision by scripts/vendor_dml_utils.py. Sam ruled on
# 2026-11-16 (linda's session) to exempt db/vendor narrowly from the DDL-lives-in-Liquibase scan. Narrow
# means: only a file that PIN.manifest lists is exempt, so an unlisted file dropped in there is scanned
# like any other.
_SERVICE_VENDOR = REPO_ROOT / "service" / "src" / "main" / "resources" / "db" / "vendor"
_VENDOR_MANIFEST = "PIN.manifest"

_JAVA_SQLITE_RE = re.compile(r"org\.sqlite|jdbc:sqlite", re.IGNORECASE)
_JAVA_DDL_RE = re.compile(r"CREATE\s+TABLE", re.IGNORECASE)


def _service_files():
    for ext in ("*.java", "*.xml", "*.sql", "*.properties"):
        yield from _SERVICE.rglob(ext)


def test_service_tree_has_no_sqlite():
    """No SQLite JDBC surface anywhere under service/src except the
    test-scoped parity comparand (which lives in pom.xml, not src/)."""
    assert _SERVICE.is_dir(), "service/src moved — update the Act-3 scan"
    offenders = []
    for path in _service_files():
        rel = path.relative_to(REPO_ROOT)
        text = path.read_text(errors="replace")
        for m in _JAVA_SQLITE_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            # The FTS5-parity comparand lives in TEST scope: Java test
            # sources may reference the sqlite JDBC driver; main must not.
            if _SERVICE_TEST in path.parents:
                continue
            offenders.append(f"{rel}:{line}")
    assert not offenders, (
        "SQLite JDBC surface in the engine MAIN tree: "
        + ", ".join(offenders)
        + "\nThe engine is PG-only (T2 nexus/directive-no-sqlite-pg-everywhere); "
        "this is a hard failure, not a number to bump (nexus-146xx.18 Act 3)."
    )


def _vendored_manifest_files() -> set[pathlib.Path]:
    """Every file a vendored library's PIN.manifest lists, as an absolute path (the exempted set)."""
    listed: set[pathlib.Path] = set()
    for manifest in sorted(_SERVICE_VENDOR.glob(f"*/{_VENDOR_MANIFEST}")):
        for line in manifest.read_text().splitlines():
            m = re.match(r"^[0-9a-f]{40} (.+)$", line)
            if m:
                entry = (manifest.parent / m.group(1)).resolve()
                # An absolute or escaping manifest path must never exempt a file outside the vendor tree.
                assert manifest.parent.resolve() in entry.parents, f"{manifest}: {m.group(1)!r} leaves its library"
                listed.add(manifest.parent / m.group(1))
    return listed


def test_service_ddl_lives_only_in_liquibase():
    """CREATE TABLE under service/src/main appears ONLY in Liquibase
    changelogs; Java test sources may build PG fixtures.

    Exempt: the vendored ddl_utils / dml_utils files listed in their PIN.manifest. They are those libraries' own
    Liquibase sqlFile bodies, and Sam ruled on 2026-11-16 to exempt db/vendor narrowly. The exemption carries a
    non-vacuity check below: it must exempt files that exist, are listed, and carry DDL, or it is dead weight."""
    offenders = []
    exempt_seen: set[pathlib.Path] = set()
    ddl_in_exempt = 0
    vendored = _vendored_manifest_files()
    main_tree = _SERVICE / "main"
    for path in main_tree.rglob("*"):
        if not path.is_file() or path.suffix not in (".java", ".xml", ".sql", ".properties"):
            continue
        if _SERVICE_CHANGELOG in path.parents:
            continue
        if path in vendored:
            exempt_seen.add(path)
            ddl_in_exempt += bool(_JAVA_DDL_RE.search(path.read_text(errors="replace")))
            continue
        text = path.read_text(errors="replace")
        for m in _JAVA_DDL_RE.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            offenders.append(f"{path.relative_to(REPO_ROOT)}:{line}")
    assert not offenders, (
        "DDL outside Liquibase changelogs in the engine main tree: "
        + ", ".join(offenders)
        + "\nALL DDL goes through Liquibase (standing directive); hard "
        "failure, not a number to bump (nexus-146xx.18 Act 3)."
    )
    # Non-vacuity (nexus-moht0): an exemption that exempts nothing is a gate that checked nothing.
    assert len(vendored) > 100, f"PIN.manifests list only {len(vendored)} vendored files; the exemption has nothing to stand on"
    missing = sorted(str(p.relative_to(REPO_ROOT)) for p in vendored if not p.is_file())
    assert not missing, f"PIN.manifest lists files that are not in the vendor tree: {missing[:5]}"
    assert exempt_seen == {p for p in vendored if p.suffix in (".java", ".xml", ".sql", ".properties")}, (
        "the scan did not visit every scannable vendored file it exempts"
    )
    assert ddl_in_exempt >= 2, (
        f"only {ddl_in_exempt} exempted vendored files carry CREATE TABLE; the exemption is meant for dml_utils' 006 and "
        "ddl_utils' 003 table scripts, so a count below 2 means it no longer covers what it was made for"
    )


def test_service_sqlite_jdbc_dependency_stays_test_scoped():
    """pom.xml's sqlite-jdbc (the FTS5 parity comparand) must keep
    <scope>test</scope> — a scope promotion would put a SQLite driver on
    the engine's runtime classpath."""
    pom = (REPO_ROOT / "service" / "pom.xml").read_text(errors="replace")
    m = re.search(
        r"<artifactId>sqlite-jdbc</artifactId>.*?(<scope>(\w+)</scope>|</dependency>)",
        pom, re.DOTALL,
    )
    assert m is not None, (
        "sqlite-jdbc dependency not found in service/pom.xml — if it was "
        "removed entirely, delete this test WITH it; if renamed, re-point."
    )
    assert m.group(2) == "test", (
        f"sqlite-jdbc scope is {m.group(2)!r}, not 'test' — the FTS5 parity "
        "comparand must never reach the engine runtime classpath "
        "(nexus-146xx.18 Act 3)."
    )
