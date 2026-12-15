# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-20890, nexus-v6za0; service/src/main/java/dev/nexus/service/db/CatalogRepository.java
# class: U
"""``COLLECTION_SCOPED_TABLES`` must equal the SCHEMA, not merely equal itself (nexus-20890).

WHAT THIS GATES, AND WHY IT IS NOT WHERE YOU WOULD EXPECT IT
------------------------------------------------------------
``CatalogRepository.COLLECTION_SCOPED_TABLES`` is the single list driving BOTH
``renameCollectionTxn`` step 2 (re-home every child row X->Y) and ``collectionIsEmpty``
(may this retired name be revived?). Sharing one list makes those two operations
equal BY CONSTRUCTION, which killed the drift that shipped a silent two-collection
merge (nexus-v6za0: the re-home covered 17 tables, the emptiness check covered 5).

It does NOT protect against the list being incomplete against the SCHEMA. A new table
with a denormalized collection column that nobody registers is un-re-homed AND
invisible to the emptiness check *simultaneously* — consistent, and wrong. No test
could catch that, because both consumers agree with each other.

That is not hypothetical. It was realized within 24 hours: ``nexus.gc_audit`` landed
2026-07-30 (catalog-018-gc-audit.xml) carrying an indexed ``collection`` column, and
the nexus-v6za0 fix written the next day did not list it. Two human reviewers caught
it by reading the changelogs. This test is that reading, mechanized.

WHY IT LIVES IN PYTEST AND QUERIES A LIVE DATABASE
--------------------------------------------------
Two placement facts, both verified rather than assumed:

1. When this was written ``service-ci`` was NOT a required check on
   develop or main (nexus-hq9na), so a Java test of this invariant would have been
   ADVISORY at merge — which, for a class that has now recurred three times and
   shipped a P0 twice, is not a gate at all. The Java job is required on both
   branches now (nexus-rjk2a, 2026-09-30); this file stays in pytest for the
   reason in point 2, and because it rides ``pytest-gate``, which is required too.

2. The obvious cheap implementation — regex the Liquibase changelogs — would make
   this gate a PROXY FOR THE SCHEMA. That is precisely the failure shape of the three
   attempts that preceded it (liveness proxied emptiness; identity proxied
   provenance; a 5-table list proxied "holds no data"). It would also be wrong today:
   ``gc_audit``'s column is declared inside a raw ``<sql>`` block, not as a Liquibase
   ``<column name=...>`` attribute, so an attribute-scanning parser reports it absent.

   So this asks POSTGRES, via the engine substrate — which boots a real PG and lets
   the engine apply every changelog. What columns EXIST is then ground truth: it
   cannot drift from the schema, because it *is* the schema.

SCOPE — WHAT "PARITY" MEANS HERE, AND WHAT IT DOES NOT
-------------------------------------------------------
The *existence* of columns is ground truth; WHICH of them count as collection
references is still decided by a name pattern (``LIKE '%collection%'``). So this
gate closes the case that actually bit us — a table added with a conventionally
named collection column and never registered — and does NOT close the case of a
collection reference that is named unconventionally or buried in JSONB. The
residual is enumerated on ``_COLLECTION_COLUMN_PREDICATE``; read it before relying
on a green run here as proof that rename re-homes everything, because it is not
that proof.

Non-vacuity is asserted explicitly in each direction; see ``test_parser_is_not_vacuous``.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from tests._engine_substrate import ensure_engine

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CATALOG_REPOSITORY = (
    _REPO_ROOT / "service" / "src" / "main" / "java" / "dev" / "nexus"
    / "service" / "db" / "CatalogRepository.java"
)

#: SQL predicate identifying a column that denormalizes a collection name.
#:
#: DELIBERATELY A PATTERN, NOT A LIST. The first draft of this gate enumerated
#: ``('collection', 'source_collection', 'physical_collection')`` — and that
#: enumeration immediately reproduced the exact defect the gate exists to catch: it
#: could not see ``chash_remap.target_collection``, a column that plainly exists, so
#: the gate reported a documented exclusion as "no longer in the schema" while the
#: real answer was that the query was blind to it.
#:
#: An enumerated vocabulary standing in for a universal is the failure shape behind
#: every attempt in this arc (liveness for emptiness, identity for provenance, five
#: tables for seventeen). A pattern is strictly weaker evidence than an enumeration
#: is, but it is still NAME-BASED, and honesty about that matters more than the
#: rhetorical win of calling this "asking the schema".
#:
#: WHAT THIS GATE STILL CANNOT SEE — the residual, stated so nobody reads the
#: assertions as broader than they are:
#:   * a scalar column holding a collection name WITHOUT "collection" in its name
#:     (``corpus``, ``store``, ``owner_scope``, a bare ``name`` on a child table);
#:   * a collection name nested inside JSONB, which is not a column at all — this
#:     was not theoretical: ``migration_jobs`` (dropped 2026-08-20,
#:     nexus-tk070.p5b, dead code) was the one concrete instance, tracked as
#:     nexus-rvr1n, which stays open as a class-level gap even with that
#:     instance gone;
#:   * a collection referenced indirectly, via an id that resolves to a name.
#: The first class is the dangerous one, because it looks exactly like the columns
#: this gate DOES catch. Closing it needs a value-shaped check (does any column hold
#: a string matching a live collection name?) rather than a name-shaped one, which is
#: a bigger and slower piece of work — not attempted here, and not pretended away.
#:
#: The cost of the pattern is that unrelated ``%collection%`` columns surface here and
#: must be documented in ``_DOCUMENTED_EXCLUSIONS``. That is the correct direction to
#: fail: a spurious entry is loud and cheap, a missed column is silent and corrupting.
_COLLECTION_COLUMN_PREDICATE = "c.column_name LIKE '%collection%'"

#: The list is deliberately smaller than the schema in exactly these places, and each
#: entry states WHY. An exclusion that is not written down is indistinguishable from
#: an omission — which is the whole defect class this file exists for, so an
#: undocumented one must fail here rather than be tolerated.
#:
#: Every entry is LIVENESS-CHECKED below: an allowlist that outlives the table it
#: names silently pre-approves whatever lands at that name next.
_DOCUMENTED_EXCLUSIONS: dict[tuple[str, str], str] = {
    ("pdf_pipeline", "collection"): (
        "Transient per-job work queue, not collection-scoped storage. Rows are "
        "consumed and deleted; a rename mid-job is out of scope and re-homing them "
        "would mutate in-flight work."
    ),
    ("catalog_reconcile_rows", "physical_collection"): (
        "RDR-193 Step 2 (catalog-048): the landing rows of one staged reconcile run, not "
        "collection-scoped storage. They live only until catalog_reconcile_commit applies "
        "them to catalog_documents in one transaction or catalog_reconcile_reap drops the "
        "stale run; nothing reads them as a collection's contents, so collectionIsEmpty "
        "must not count them, and re-homing them would rewrite a run the client staged "
        "under the name it walked. Same class as pdf_pipeline."
    ),
    ("chash_remap", "source_collection"): (
        "RULING (nexus-4nll0, decided): chash_remap is RF-186-1 raw-fact substrate -- "
        "append-only, no verdict surface, audit outlives the collection it describes -- "
        "and raw facts are NOT collection-lifecycle-scoped, so exclusion from BOTH "
        "collection-scoped cascades (re-home AND emptiness) is correct. Mechanically: "
        "source_collection is INSIDE the primary key (tenant_id, source_collection, "
        "old_id), so re-homing would rewrite a PK and can collide 23505; and because "
        "the ledger is permanent, counting it as live data would block a legitimate "
        "undo rename FOREVER. This is option (b) of nexus-4nll0's three options "
        "(exclude, accept the rename-detach consequence, file the detach separately) "
        "-- NOT gc_audit's treatment (gc_audit IS re-homed): the raw-fact "
        "classification settles the EMPTINESS axis the same way for both tables, but "
        "gc_audit's collection column is not inside its primary key, so it re-homes "
        "safely where chash_remap cannot. The accepted consequence -- a rename does "
        "not re-home chash_remap, so its ledger detaches from the renamed collection's "
        "current name -- is tracked as its own bug: nexus-lgef3."
    ),
    ("chunk_orphaned_at", "collection"): (
        "RDR-192 reapable(c) (nexus-wbfpw.15, vectors-021-1): the side table of orphaning "
        "times, one row per chunk, keyed (tenant_id, collection, chash) with a foreign key "
        "to nexus.chunks (four columns since RDR-225, embedding_model last) that is ON UPDATE "
        "CASCADE ON DELETE CASCADE. It is carried by "
        "nexus.chunks, which IS registered: renameCollectionTxn's UPDATE of chunks.collection "
        "rewrites these rows through the cascade (pinned through the real rename route by "
        "ChunkIsReapableIntegrationTest.aRecordFollowsItsChunkThroughTheRenameRoute), and a "
        "row cannot exist unless its chunk does, so collectionIsEmpty is already answered "
        "by the chunks entry. Writing the table directly in a re-home would duplicate work "
        "the cascade does and can conflict with it mid-statement (the "
        "CASCADE_CARRIED_TABLES reasoning). Registering it would add nothing the chunks "
        "entry does not already give."
    ),
    ("reembed_jobs", "source_collection"): (
        "RDR-210 P6.2 (nexus-f98bg, vectors-037): the job's own record of the collection it "
        "re-embedded FROM. Cross-model disposition LEAVE: it is kept after the job deletes the "
        "source, so a rename or delete of the collection must not rewrite or block on it. The "
        "source-lock partial unique index is keyed on it, which is a second reason re-homing "
        "it could collide."
    ),
    ("reembed_jobs", "target_collection"): (
        "Same record and same disposition (LEAVE) as source_collection above: the job's "
        "own record of the collection it re-embedded INTO, kept after the source is deleted. "
        "reembed_job_moves has no collection-named column, so this gate does not see it."
    ),
    ("chash_remap", "target_collection"): (
        "Same ledger and same ruling as source_collection above; the target leg is "
        "historical fact about a completed migration, not a live pointer. See "
        "nexus-4nll0 (ruling) and nexus-lgef3 (the accepted rename-detach consequence)."
    ),
    # RDR-229 P3.1 (nexus-p2m1x.17): the id twins. Each excluded name column above gained a NULL-able ``*_collection_id``
    # column beside it (vectors-068), so the predicate meets the twin too, and a twin has its name column's disposition:
    # what makes the name column not a re-homed or counted collection-scoped column makes its id the same.
    ("pdf_pipeline", "collection_id"): "The id twin of ('pdf_pipeline', 'collection') above: same table, same disposition.",
    ("chash_remap", "source_collection_id"): "The id twin of ('chash_remap', 'source_collection') above: same ledger, same ruling (nexus-4nll0).",
    ("chash_remap", "target_collection_id"): "The id twin of ('chash_remap', 'target_collection') above: same ledger, same ruling (nexus-4nll0).",
    ("chunk_orphaned_at", "collection_id"): "The id twin of ('chunk_orphaned_at', 'collection') above: same table, carried by nexus.chunks, which is registered.",
    ("chunk_pending_sweep", "collection_id"): (
        "Shakedown 880-c (vectors-097): the chunks a failed post-commit sweep left, keyed "
        "(tenant_id, collection_id, chash) with no name column, so a rename or re-home "
        "changes nothing here. Its rows go with their collection (deleteCollectionTxn calls "
        "PendingSweep.removeForCollection; drop_tenant_partitions deletes the tenant's rows), "
        "and a row for a chunk that is gone is cleared as moot by the reaper's drain. A "
        "pending row is not content, so it must not make collectionIsEmpty false."
    ),
    ("reembed_jobs", "source_collection_id"): "The id twin of ('reembed_jobs', 'source_collection') above: same record, same disposition (LEAVE).",
    ("reembed_jobs", "target_collection_id"): "The id twin of ('reembed_jobs', 'target_collection') above: same record, same disposition (LEAVE).",
    ("catalog_collections", "collection_id"): (
        "The registry row's own identity (RDR-229 item 6, vectors-068-1: a generated identity column on the registry table "
        "itself), not a denormalized copy of a collection name in another table. Nothing is re-homed or counted for it: a "
        "rename inserts a new registry row, which draws a new id."
    ),
    # ("migration_jobs", "collections"/"collections_key"/"per_collection_counts")
    # REMOVED (nexus-tk070.p5b, reworked 2026-08-20): the table itself was
    # DROPPED (migration-002-tenant-pk.xml) — dead code, zero producers/
    # consumers, Sam disposition 2026-08-20. These three entries used to
    # document the nexus-rvr1n JSONB-nested-collection-name gap (the
    # "not theoretical, it is migration_jobs below" example above); that
    # gap's illustrating table no longer exists, so the entries would fail
    # test_documented_exclusions_are_live's liveness check (an allowlist
    # that outlives the table it names silently pre-approves whatever lands
    # at that name next — exactly the failure mode this file's own header
    # warns about). nexus-rvr1n itself stays open as a class-level gap;
    # this was only its one concrete instance.
}

_ENTRY_RE = re.compile(
    r"new\s+CollectionScopedTable\(\s*"
    r'"(?P<key>[^"]+)"\s*,\s*'
    r"(?P<table>[A-Z0-9_]+)\s*,\s*"
    # RDR-229 P4.0 stage B: an entry names the registry id column as a jOOQ field (``X.COLLECTION_ID``), the legacy name column as a
    # string, and whether the table keeps that column after P4.1 as a boolean. Both columns are registered: the schema still carries
    # the name column until P4.1's drop completes, and the id column is what every statement of the list now keys on.
    r"[A-Z0-9_]+\.(?P<id_column>[A-Z0-9_]+)\s*,\s*"
    r'"(?P<column>[a-z0-9_]+)"\s*,\s*(?:true|false)\s*\)'
)

#: Floor for the parsed-entry count. Not a magic number: the list held 18 entries when
#: this gate was written and only ever grows. (18, not 17 — the 17 elsewhere in this
#: file is the PRE-FIX count and is correct there; gc_audit had already landed in the
#: preceding commit by the time this gate existed. An earlier draft of this comment
#: said 17, a wrong number stated as verified fact, caught in re-review.)
#: If the regex silently stops matching (a
#: refactor to a builder, a rename of the record) the parse returns a small set, every
#: set-difference assertion below passes vacuously, and the gate reports GREEN while
#: checking nothing. This turns that into a loud failure.
# Post-RDR-191 unify (Phase 4 batch): chunks_384/768/1024 collapsed to one
# ("chunks", "collection") entry and taxonomy_centroids_<dim> to one
# ("taxonomy_centroids", "collection") entry, so the registered list shrank
# 18 -> 14. The floor is a parser-vacuity guard, not a completeness pin --
# the two directional tests above are the real gate.
# 14 -> 13 (nexus-hbnml): aspects-005-2 dropped nexus.aspect_extraction_queue, whose registry entry went
# with it; the unconsumed ``aspects`` tasks are not a table and stay outside this list (AspectTaskRefs).
_MIN_EXPECTED_ENTRIES = 13


def _parse_java_list() -> set[tuple[str, str]]:
    """(table_name, column_name) pairs registered in COLLECTION_SCOPED_TABLES.

    Derived from the jOOQ constants (``CHUNKS_384``, ``.SOURCE_COLLECTION``) rather
    than from the human-written count key, because the constants are what the SQL
    actually touches. The count key is cross-checked against them separately.
    """
    source = _CATALOG_REPOSITORY.read_text(encoding="utf-8")
    body = source.split("COLLECTION_SCOPED_TABLES", 1)
    assert len(body) > 1, (
        f"COLLECTION_SCOPED_TABLES not found in {_CATALOG_REPOSITORY}. If it was "
        f"renamed or restructured, update this gate — do not delete it."
    )
    return {
        (m.group("table").lower(), column.lower())
        for m in _ENTRY_RE.finditer(source)
        for column in (m.group("column"), m.group("id_column"))
        if column
    }


def _parse_java_count_keys() -> list[tuple[str, str]]:
    """(count_key, table_constant_lowercased) for the count-key drift check."""
    source = _CATALOG_REPOSITORY.read_text(encoding="utf-8")
    return [
        (m.group("key"), m.group("table").lower())
        for m in _ENTRY_RE.finditer(source)
    ]


def _psql(state: dict, sql: str) -> list[str]:
    """Run *sql* against the substrate's PG, returning stripped non-empty rows."""
    psql = Path(state["pg_bin"]) / "psql"
    proc = subprocess.run(
        [
            str(psql),
            "-h", "127.0.0.1",
            "-p", str(state["pg_port"]),
            "-U", state["pg_user"],
            "-d", state["pg_dbname"],
            "-tAc", sql,
        ],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, (
        f"psql failed ({proc.returncode}) running:\n{sql}\n"
        f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
    )
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


@pytest.fixture
def schema_pairs(t2_service_env: str) -> set[tuple[str, str]]:
    """Every (table, collection-ish column) in the live ``nexus`` schema.

    Depends on ``t2_service_env`` so the engine substrate is booted and every
    Liquibase changelog has been applied by the engine itself — the same code path
    a real install takes, so this cannot drift from production DDL.
    """
    state = ensure_engine()
    rows = _psql(
        state,
        "SELECT c.table_name || ' ' || c.column_name "
        "FROM information_schema.columns c "
        "JOIN information_schema.tables t "
        "  ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
        "WHERE c.table_schema = 'nexus' "
        f"  AND {_COLLECTION_COLUMN_PREDICATE} "
        "  AND t.table_type = 'BASE TABLE' "
        # RDR-225: chunks and taxonomy_centroids are LIST-partitioned by model then tenant, and
        # information_schema reports every partition (model partitions and per-tenant leaves) as a
        # BASE TABLE of its own. The registry names the parent, so a partition is not a table.
        "  AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class pc "
        "                  JOIN pg_catalog.pg_namespace pn ON pn.oid = pc.relnamespace "
        "                  WHERE pn.nspname = t.table_schema AND pc.relname = t.table_name "
        "                    AND pc.relispartition) "
        "ORDER BY 1",
    )
    pairs = {tuple(r.split(" ", 1)) for r in rows}  # type: ignore[misc]
    # Non-vacuity for the partition filter: the partitioned parents themselves must still be
    # counted, or the filter has swallowed the tables it was meant to leave.
    for parent in ("chunks", "taxonomy_centroids"):
        assert any(t == parent for t, _ in pairs), (
            f"the partition filter dropped the partitioned parent {parent!r}; pairs: {sorted(pairs)}"
        )
    assert len(pairs) >= _MIN_EXPECTED_ENTRIES, (
        f"information_schema returned only {len(pairs)} collection-scoped columns in "
        f"schema 'nexus'. The engine substrate almost certainly did not apply the "
        f"changelogs — this gate would pass vacuously. Rows: {sorted(pairs)}"
    )
    return pairs  # type: ignore[return-value]


def test_parser_is_not_vacuous() -> None:
    """The Java parse must actually find the list.

    Guards the direction every set-difference assertion below is blind to: if the
    regex matches nothing, ``registered`` is empty, and "everything in the schema is
    missing" would be the finding — loud. But if the regex matched a *subset*, the
    schema-side assertion would still fire while the java-side one passed quietly.
    Pin the floor so a partial parse cannot masquerade as a small list.
    """
    registered = _parse_java_list()
    assert len(registered) >= _MIN_EXPECTED_ENTRIES, (
        f"parsed only {len(registered)} entries from COLLECTION_SCOPED_TABLES "
        f"(expected >= {_MIN_EXPECTED_ENTRIES}). The regex has almost certainly "
        f"stopped matching the source. Parsed: {sorted(registered)}"
    )
    assert all(
        "collection" in col for _, col in registered
    ), f"parsed a non-collection column: {sorted(registered)}"


def test_count_keys_match_their_tables() -> None:
    """The human-written count key must name the table it re-homes.

    The count key is what the rename endpoint reports back to the operator. A key
    that disagrees with its table makes the response actively misleading about what
    moved, and is a cheap early signal that an entry was copy-pasted.
    """
    mismatched = [
        (key, table) for key, table in _parse_java_count_keys() if key != table
    ]
    assert not mismatched, (
        "count key does not match its jOOQ table constant: "
        + ", ".join(f"key {k!r} on table {t!r}" for k, t in mismatched)
    )


def test_documented_exclusions_are_live(
    schema_pairs: set[tuple[str, str]],
) -> None:
    """Every allowlisted exclusion must still exist in the schema.

    Without this, a dropped or renamed table leaves a permanent standing exemption,
    and the next table to take that name is pre-approved for exclusion by an entry
    written about something else entirely.
    """
    stale = sorted(set(_DOCUMENTED_EXCLUSIONS) - schema_pairs)
    assert not stale, (
        f"_DOCUMENTED_EXCLUSIONS names {stale}, which no longer exist in schema "
        f"'nexus'. Remove the stale entries — a dead exclusion silently pre-approves "
        f"whatever lands at that name next."
    )


def test_every_collection_scoped_table_is_registered_or_excluded(
    schema_pairs: set[tuple[str, str]],
) -> None:
    """THE GATE. A table with a collection column is re-homed, or documented as not.

    This is the assertion that would have caught ``gc_audit``. Failure here means a
    rename will leave rows behind under the old collection name AND ``collectionIsEmpty``
    will not see them — so the name reads empty and a later rename can merge two
    collections on top of each other, silently.
    """
    registered = _parse_java_list()
    unaccounted = sorted(schema_pairs - registered - set(_DOCUMENTED_EXCLUSIONS))
    assert not unaccounted, (
        "these columns denormalize a collection name but are neither registered in "
        f"COLLECTION_SCOPED_TABLES nor documented as excluded: {unaccounted}\n\n"
        "A rename will not re-home them, and collectionIsEmpty will not see them, so "
        "the collection reads EMPTY while still holding rows — the silent-merge class "
        "(nexus-v6za0). Add each to COLLECTION_SCOPED_TABLES in CatalogRepository, or "
        "to _DOCUMENTED_EXCLUSIONS here WITH a reason."
    )


def test_no_registered_table_is_missing_from_the_schema(
    schema_pairs: set[tuple[str, str]],
) -> None:
    """The other direction: the list must not name something the schema lacks.

    A superset is not harmless. ``collectionIsEmpty`` short-circuits on the first
    table holding a row, and the re-home loop UPDATEs each entry — an entry naming a
    dropped table fails the whole rename transaction, and an entry naming the wrong
    column re-homes nothing while reporting a count. Equality is the invariant, in
    both directions.
    """
    registered = _parse_java_list()
    phantom = sorted(registered - schema_pairs)
    assert not phantom, (
        f"COLLECTION_SCOPED_TABLES registers {phantom}, absent from schema 'nexus'. "
        f"The rename transaction will fail on those entries."
    )
