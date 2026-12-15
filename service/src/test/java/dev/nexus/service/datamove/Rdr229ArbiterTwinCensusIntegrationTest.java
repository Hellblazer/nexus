// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.PgCatalogProbes;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;

/**
 * RDR-229 P3.4 (nexus-p2m1x.22, linda's ruling 2026-11-22): every name-holding PRIMARY KEY or UNIQUE index that an upsert uses as its
 * ON CONFLICT arbiter has a VALID id twin, so P3.5c's id-keyed upserts have an arbiter to infer and P3.7's one-row rename cannot make a
 * duplicate. The arbiters come from elsinore's P3.5c mapping (the op=on_conflict rows of her reader census, 16 Java sites and the
 * vectors-069 SQL bodies): chunks and taxonomy_centroids (P3.3b/c's parent UNIQUE on the id key), document_aspects, chash_remap,
 * taxonomy_meta and topics ({@link IdUniqueIndexPass}); chunk_orphaned_at and canary_query_ring, the two SQL arbiters
 * (vectors-069's stamp_chunks_on_manifest_delete/_update and canary_query_ring_upsert) this census found beside the mapping, also
 * {@link IdUniqueIndexPass}'s; and catalog_collections, whose upserts keep the label (G15: ON CONFLICT (tenant_id,
 * name) WHERE superseded_by_id IS NULL infers P3.6's live-label index), so it needs no id twin.
 *
 * <p>Completeness: every name-holding unique index in the live catalog (a unique index with a collection-name column) is either an arbiter
 * above or exempt with its reason, so a new one fails here until someone says which it is.
 */
class Rdr229ArbiterTwinCensusIntegrationTest extends Rdr229SwapMovesFixtures {

    /** An arbiter: its table, the name key's columns (and predicate), and the id twin's columns (and predicate); null twin = label kept. */
    record Arbiter(String table, String nameColumns, String idColumns, String predicate) { }

    /** The checked list in main code ({@link ArbiterTwins}), and the registry, whose upserts keep the label (G15). */
    static final List<Arbiter> ARBITERS = java.util.stream.Stream.concat(
        ArbiterTwins.ALL.stream().map(a -> new Arbiter(a.table(), a.nameColumns(), a.idColumns(), a.predicate())),
        java.util.stream.Stream.of(new Arbiter("catalog_collections", "tenant_id, name", null, null))).toList();

    /** Name-holding unique indexes no upsert arbitrates on (elsinore's P3.5c census, op=on_conflict), by "table(columns)". */
    static final Map<String, String> EXEMPT = new LinkedHashMap<>();
    static {
        EXEMPT.put("catalog_collections(tenant_id, name, embedding_model)",
            "the registry: its upserts keep the label (G15), and this key carries no ON CONFLICT; the id twins are vectors-068's UNIQUE keys");
        EXEMPT.put("catalog_collections(tenant_id, name) WHERE superseded_by = ''::text",
            "P3.6's live-label index: the arbiter G15's upserts infer by label (ON CONFLICT (tenant_id, name) WHERE ...); label kept by design");
        EXEMPT.put("search_telemetry(tenant_id, ts, query_hash, collection)",
            "a duplicate telemetry row is harmless (linda 2026-11-22); TelemetryRepository's upserts are target-less ON CONFLICT DO NOTHING");
    }

    static String key(String table, String columns, String predicate) {
        return table + "(" + columns + ")" + (predicate == null ? "" : " WHERE " + predicate);
    }

    /** Column names whose presence in an index makes it name-holding; on catalog_collections the label column is {@code name}. */
    static final List<String> NAME_COLUMNS = List.of("collection", "source_collection", "target_collection", "physical_collection",
        "origin_collection", "quarantine_collection");

    /** Every VALID unique index in schema nexus on a top-level table (not a partition) whose key includes a collection-name column. */
    TreeSet<String> nameHoldingUniques() {
        var out = new TreeSet<String>();
        for (var index : IdIndexCatalogReads.uniqueIndexes(ctx())) {
            boolean holdsName = index.coveredColumns().stream()
                .anyMatch(c -> NAME_COLUMNS.contains(c) || (index.table().equals("catalog_collections") && c.equals("name")));
            if (holdsName) {
                out.add(key(index.table(), index.keyColumns(), index.predicate()));
            }
        }
        return out;
    }

    @Test
    void everyArbiterOnANameKeyHasAValidIdTwinAndEveryNameKeyIsAccountedFor() throws Exception {
        seed("arbiters");
        registerSwaps();
        runSwaps(new VerifyingFinisher());
        assertThat(completedAt(CHUNKS_SWAP)).as("precondition: the chunks swap completed").isNotNull();
        assertThat(completedAt(CENTROIDS_SWAP)).as("precondition: the centroids swap completed").isNotNull();
        IdIndexCatalogReads.recordWaitedChangesets(ctx());   // the state after P3.5b's form-A boot (the canary twin waits for it)
        new IdUniqueIndexPass(adminConnection, new BootWorkRegistry(Clock.systemUTC()), () -> true).runOnce();

        TreeSet<String> live = nameHoldingUniques();
        for (Arbiter a : ARBITERS) {
            assertThat(nameKeyProblems(a, live, nameColumnExists(a))).as(a.table() + ": the name key it arbitrates on, per shape").isEmpty();
            if (a.idColumns() != null) {
                assertThat(idUniques(a.table())).as(a.table() + ": a VALID unique index on the id key, the predicate the upsert names")
                    .contains(key(a.table(), a.idColumns(), a.predicate()));
            }
        }
        var accounted = new TreeSet<String>(EXEMPT.keySet());
        ARBITERS.forEach(a -> accounted.add(key(a.table(), a.nameColumns(), a.predicate())));
        assertThat(live).as("every name-holding unique index is an arbiter with its twin or exempt with a reason").isSubsetOf(accounted);
        assertThat(EXEMPT.keySet()).as("no stale exemption").isSubsetOf(live);
    }

    /**
     * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35): the id columns whose table's name column is NOT NULL carry a {@code CHECK (<id> IS NOT NULL)}, which is
     * what keeps a NULL id out of the id twin once the NAME_ID CHECK goes with the name (a plain UNIQUE treats two NULLs as distinct). Table to
     * "name column, id column"; the CHECK is {@code <table>_<id column>_not_null} (vectors-068 for the two P3.1 ones, vectors-088 for the rest).
     */
    static final Map<String, String[]> ID_GUARDED = new LinkedHashMap<>();
    /** Id columns with no id-only CHECK, each with the reason: a nullable name column, or an id that is not a collection's own key. */
    static final Map<String, String> ID_UNGUARDED = new LinkedHashMap<>();
    static {
        ID_GUARDED.put("chunks", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("taxonomy_centroids", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("chunk_orphaned_at", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("catalog_document_chunks", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("document_aspects", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("topics", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("taxonomy_meta", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("canary_query_ring", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("chash_remap", new String[] {"source_collection", "source_collection_id"});
        ID_GUARDED.put("pdf_pipeline", new String[] {"collection", "collection_id"});
        ID_GUARDED.put("reembed_jobs", new String[] {"source_collection", "source_collection_id"});
        ID_UNGUARDED.put("document_highlights.collection_id", "the name column is nullable (aspects-001): no guard, as no NOT NULL name was there to keep");
        ID_UNGUARDED.put("topic_assignments.source_collection_id", "the name column is nullable (taxonomy-001)");
        ID_UNGUARDED.put("chash_remap.target_collection_id", "the target name is nullable (remap-001)");
        ID_UNGUARDED.put("reembed_jobs.target_collection_id", "the target name is nullable (vectors-037)");
        ID_UNGUARDED.put("catalog_documents.physical_collection_id", "the name column is nullable; its id indexes are IdUniqueIndexPass's");
        ID_UNGUARDED.put("catalog_collections.collection_id", "the registry's own id: NOT NULL by its column and its PK-to-be, not by a CHECK");
        ID_UNGUARDED.put("chunk_pending_sweep.collection_id", "id-only from birth (vectors-097): no name column exists to keep a NULL id out against; the column is NOT NULL and in the primary key");
        ID_UNGUARDED.put("gc_audit.collection_id", "an audit log: a row without a collection is legitimate");
        ID_UNGUARDED.put("hook_failures.collection_id", "a failure log: a row without a collection is legitimate");
        ID_UNGUARDED.put("relevance_log.collection_id", "telemetry: a row without a collection is legitimate");
        ID_UNGUARDED.put("search_telemetry.collection_id", "telemetry: a row without a collection is legitimate");
    }

    @Test
    void everyTableWhoseNameColumnIsNotNullHasItsIdNotNullCheck_andEveryIdColumnIsAccountedFor() {
        var defs = PgCatalogProbes.constraintDefinitionsIn(ctx(), List.of("nexus"));
        for (var e : ID_GUARDED.entrySet()) {
            String table = e.getKey();
            String name = e.getValue()[0];
            String id = e.getValue()[1];
            assertThat(PgCatalogProbes.columnNotNull(ctx(), "nexus", table, name)).as(table + "." + name + " is NOT NULL: the premise of the guard").isTrue();
            assertThat(defs).as(table + " carries " + table + "_" + id + "_not_null")
                .anyMatch(d -> d.table().equals(table) && d.conname().equals(table + "_" + id + "_not_null")
                    && d.definition().startsWith("CHECK ((" + id + " IS NOT NULL))"));
        }
        // completeness: a new id column on a table is a decision (a guard or a reason), never a silent default
        Field<String> table = DSL.field(DSL.name("c", "table_name"), String.class);
        Field<String> column = DSL.field(DSL.name("c", "column_name"), String.class);
        var seen = new TreeSet<String>();
        ctx().select(table, column)
            .from(DSL.table(DSL.name("information_schema", "columns")).as("c"))
            .join(DSL.table(DSL.name("information_schema", "tables")).as("t"))
            .on(DSL.field(DSL.name("t", "table_schema"), String.class).eq(DSL.field(DSL.name("c", "table_schema"), String.class)))
            .and(DSL.field(DSL.name("t", "table_name"), String.class).eq(table))
            .where(DSL.field(DSL.name("c", "table_schema"), String.class).eq("nexus"))
            .and(column.like("%collection\\_id")).and(DSL.field(DSL.name("c", "data_type"), String.class).eq("bigint"))
            .and(DSL.field(DSL.name("t", "table_type"), String.class).eq("BASE TABLE"))
            .forEach(r -> {
                String t = r.get(table);
                boolean leaf = t.startsWith("chunks_") || t.startsWith("taxonomy_centroids_");
                if (!leaf) seen.add(t + "." + r.get(column));
            });
        var accounted = new TreeSet<String>(ID_UNGUARDED.keySet());
        ID_GUARDED.forEach((t, nc) -> accounted.add(t + "." + nc[1]));
        assertThat(seen).as("every id column of a base table is guarded or exempt with a reason").isSubsetOf(accounted);
        assertThat(seen).as("non-vacuous: the census read the guarded tables").containsAll(
            ID_GUARDED.entrySet().stream().map(e -> e.getKey() + "." + e.getValue()[1]).toList());
    }

    /**
     * RDR-229 P4.1 step 0, A2 (nexus-p2m1x.35): the name-key half of the census is per shape. While the table has its name column the name key an
     * upsert arbitrates on must be there; once P4.1's step 4 (or the chunk-family move's on_complete) has dropped the column the key is gone with it,
     * and its presence would be a stale census, so the half asks for absence there. The id-twin half (the arbiter's id key is VALID) is the same in
     * both shapes.
     */
    static List<String> nameKeyProblems(Arbiter a, java.util.Set<String> live, boolean nameColumnExists) {
        boolean present = live.contains(key(a.table(), a.nameColumns(), a.predicate()));
        if (nameColumnExists && !present) {
            return List.of("the name key of " + a.table() + " is missing while its name column exists");
        }
        if (!nameColumnExists && present) {
            return List.of("the name key of " + a.table() + " is present with no name column: the census is stale");
        }
        return List.of();
    }

    /** Whether the table still has the collection-name column its name key is on. */
    boolean nameColumnExists(Arbiter a) {
        String column = java.util.Arrays.stream(a.nameColumns().split(",\\s*")).filter(c -> NAME_COLUMNS.contains(c) || (a.table().equals("catalog_collections") && c.equals("name"))).findFirst().orElseThrow();
        return PgCatalogProbes.columnExists(ctx(), "nexus", a.table(), column);
    }

    @Test
    void theNameKeyHalfIsPerShape_presentWhileTheNameColumnExistsAndAbsentOnceItIsGone() {
        var a = new Arbiter("taxonomy_meta", "tenant_id, collection", "tenant_id, collection_id", null);
        var withKey = new TreeSet<String>(List.of(key("taxonomy_meta", "tenant_id, collection", null)));
        var withoutKey = new TreeSet<String>();
        assertThat(nameKeyProblems(a, withKey, true)).as("the shape before step 4: key present, column present").isEmpty();
        assertThat(nameKeyProblems(a, withoutKey, false)).as("the shape after step 4: key absent, column absent").isEmpty();
        assertThat(nameKeyProblems(a, withoutKey, true)).as("a key lost while the column stands is a finding").hasSize(1);
        assertThat(nameKeyProblems(a, withKey, false)).as("a key standing with no column is a stale census").hasSize(1);
        assertThat(nameColumnExists(a)).as("on today's schema the column exists, so the live half asks for the key").isTrue();
    }

    TreeSet<String> idUniques(String table) {
        var out = new TreeSet<String>();
        for (var index : IdIndexCatalogReads.uniqueIndexes(ctx())) {
            if (index.table().equals(table)) {
                out.add(key(table, index.keyColumns(), index.predicate()));
            }
        }
        return out;
    }
}
