// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.vectors.EmbedResult;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.Callable;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the catalog reads of {@code CatalogRepository} up to the registry upsert: every read of a column
 * P4.1 drops is id-only, so it runs on the schema P4.1 leaves ("post5": no collection-name column, no {@code superseded_by}).
 *
 * <p><b>How it proves it.</b> A booted, stamped store ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}) is seeded through the
 * writers that still write both columns, every read below runs once on it and its result is kept, the store is shaped {@link Shape#POST5},
 * and each read runs again and must answer what it answered before. A read that still names a dropped column fails 42703 there.
 *
 * <p><b>What a green run here does not prove.</b> The SQL functions {@code chunk_sensitive_many}, {@code manifest_verify} and the
 * statement triggers keep their pre-drop bodies until P4.1 Phase C redefines them (the fixture's class doc says so). A read whose Java
 * statements are id-only but which then calls one fails with 42703 raised inside the function; that outcome is accepted as
 * {@link #BLOCKED_BY_ROUTINE} and only that outcome (a 42703 whose server message names no function is a Java statement and fails the test).
 * {@link #theSweepIsNotVacuous} fails when any read outside {@link #BLOCKED_ALLOWED} ends that way, so a store on which nothing could run proves
 * nothing and says so. Not run here, because their statements also write a dropped column (P4.1 A3b's): {@code completeMove}'s
 * satellite deletes and {@code spanOnConflict}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P40Cat1PostDropReadsIntegrationTest {

    private static final String T = "p40-cat1-tenant";
    private static final Object BLOCKED_BY_ROUTINE = new Object() {
        @Override public String toString() { return "BLOCKED_BY_ROUTINE"; }
    };
    /** A 42703 raised inside a function carries the function in the server's context line; one raised by a Java statement does not. */
    private static final Pattern FROM_A_ROUTINE = Pattern.compile("(?s)Where:.*function");
    /** The only reads Phase C still blocks: each calls {@code chunk_sensitive_many}, whose body names {@code catalog_document_chunks.collection}. */
    private static final Set<String> BLOCKED_ALLOWED = Set.of("resolveSpan", "resolveSpan(exclude)", "resolveChash", "resolveChash(exclude)");

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private TenantScope scope;
    private CatalogRepository seeder;
    private CatalogRepository repo;
    private CatalogRepository unlatched;
    private CombinedWriteService svc;

    private final String collA = "knowledge__p40cata__minilm-l6-v2-384__v1";
    private final String collB = "knowledge__p40catb__minilm-l6-v2-384__v1";
    private String d1, d2, d3, d4, dSensitive, dPurge, dNote, dHolder;
    private String c1, cSensitive;

    private final Map<String, Callable<Object>> reads = new LinkedHashMap<>();
    private final Map<String, Object> before = new LinkedHashMap<>();
    private final Map<String, Object> after = new LinkedHashMap<>();

    @BeforeAll
    void seedShapeAndReadBothWays() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        scope = new TenantScope(ds);
        seeder = new CatalogRepository(scope);
        repo = new CatalogRepository(scope, () -> true, RenameGuard.open());
        unlatched = new CatalogRepository(scope, () -> false, RenameGuard.open());
        svc = new CombinedWriteService(scope, seeder, new EmbedderRouter(new OneHotEmbedder(), "document"));

        scope.withTenant(T, ctx -> {
            PgContainerHelper.insertCollection(ctx, T, collA);
            PgContainerHelper.insertCollection(ctx, T, collB);
            return null;
        });
        c1 = seedDoc(d1 = "p40.d1", collA, "alpha one");
        seedDoc(d2 = "p40.d2", collA, "alpha two");
        seedDoc(d3 = "p40.d3", collA, "alpha three, to be tombstoned");
        seedDoc(d4 = "p40.d4", collB, "beta four");
        cSensitive = seedDoc(dSensitive = "p40.dsens", collA, "alpha sensitive");
        seedDoc(dPurge = "p40.dpurge", collA, "alpha purge one", "alpha purge two");
        seedDoc(dNote = "p40.dnote", collA, "alpha note");
        seedDoc(dHolder = "p40.dholder", collB, "beta holder");

        link(d1, d2);
        link(d1, d4);
        assertThat(seeder.deleteDocument(T, d3)).as("fixture: d3 is tombstoned").isEqualTo(1);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            var dsl = DSL.using(su, org.jooq.SQLDialect.POSTGRES);
            dsl.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SENSITIVE, true)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENTS.TUMBLER.eq(dSensitive)).execute();
            dsl.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SOURCE_URI, "nx-note://" + collA + "/a")
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENTS.TUMBLER.eq(dNote)).execute();
            dsl.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SOURCE_URI, "nx-note://" + collB + "/a")
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(T)).and(CATALOG_DOCUMENTS.TUMBLER.eq(dHolder)).execute();
        }

        defineReads();
        for (var e : reads.entrySet()) {
            before.put(e.getKey(), e.getValue().call());   // pre-drop: nothing is tolerated, a failure here is a real defect
        }
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.applyShapeOnly(Shape.POST5, su);
            // STAND-IN, until the registry package (CollectionIds, CollectionRegistry, CollectionIdReads) reads superseded_by_id alone: every
            // label-to-id statement orders by superseded_by, so with the column gone no read below that takes a label can run. The column
            // is added back empty (all rows live); no collection-name column of this package's tables is.
            DSL.using(su, org.jooq.SQLDialect.POSTGRES).alterTable(DSL.table(DSL.name("nexus", "catalog_collections")))
                .addColumn(DSL.name("superseded_by"), org.jooq.impl.SQLDataType.CLOB.nullable(false).defaultValue("")).execute();
            for (String[] t : new String[][] {
                {"catalog_document_chunks", "trg_catalog_chunks_clear_orphan_on_insert"},
                {"catalog_document_chunks", "trg_catalog_chunks_stamp_on_delete"},
                {"catalog_document_chunks", "trg_catalog_chunks_stamp_on_update"}}) {
                PgContainerHelper.dropTrigger(su, DSL.table(DSL.name("nexus", t[0])), t[1]);   // statement triggers whose bodies Phase C redefines
            }
        }
        for (var e : reads.entrySet()) {
            after.put(e.getKey(), run(e.getValue()));
        }
    }

    @AfterAll
    void stop() {
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    // ── fixture ─────────────────────────────────────────────────────────────────────────────────

    /** A document in {@code coll} holding one chunk per text (one manifest row each); returns the first chunk's chash. */
    private String seedDoc(String docId, String coll, String... texts) {
        seeder.upsertDocument(T, Map.of("tumbler", docId, "title", "p40-" + docId, "content_type", "knowledge", "corpus", "knowledge",
            "physical_collection", coll, "chunk_count", 0));
        List<Map<String, Object>> chunks = new ArrayList<>();
        List<Map<String, Object>> rows = new ArrayList<>();
        for (int i = 0; i < texts.length; i++) {
            String chash = dev.nexus.service.db.Chash.ofText(docId + ":" + texts[i]).toHex();
            chunks.add(Map.of("chash", chash, "text", texts[i], "metadata", Map.of()));
            rows.add(Map.of("position", i, "chash", chash, "chunk_index", i));
        }
        var written = svc.writeManyCombined(T, coll, chunks, List.of(Map.of("doc_id", docId, "rows", rows)), null, false, true);
        assertThat(seeder.getManifest(T, docId)).as("fixture: " + docId + " holds its manifest rows; " + written.response()).hasSize(texts.length);
        return (String) chunks.get(0).get("chash");
    }

    private void link(String from, String to) {
        seeder.upsertLink(T, Map.of("from_tumbler", from, "to_tumbler", to, "link_type", "cites", "created_by", "p40"));
    }

    private void defineReads() {
        reads.put("purgeTrashPreview", () -> repo.purgeTrashPreview(T, 0));
        reads.put("tombstoneProtectedChunkCount(A)", () -> repo.tombstoneProtectedChunkCount(T, collA));
        reads.put("tombstoneProtectedChunkCount(B)", () -> repo.tombstoneProtectedChunkCount(T, collB));
        reads.put("manifestNullCollectionReport", () -> repo.manifestNullCollectionReport(T));
        reads.put("manifestSectionLabelFillable", () -> repo.manifestSectionLabelFillable(T, 100));
        // the same reads on an install whose gate 3 has not latched: the name arms of the old guards are not rendered
        reads.put("purgeTrashPreview(unlatched)", () -> unlatched.purgeTrashPreview(T, 0));
        reads.put("manifestNullCollectionReport(unlatched)", () -> unlatched.manifestNullCollectionReport(T));
        reads.put("manifestSectionLabelFillable(unlatched)", () -> unlatched.manifestSectionLabelFillable(T, 100));
        reads.put("sampleMissingChashes(unlatched)", () -> scope.withTenant(T, ctx -> unlatched.sampleMissingChashes(ctx, T, d1, 5)));
        reads.put("resolveSpan", () -> repo.resolveSpan(T, collA, c1));
        reads.put("resolveSpan(exclude)", () -> repo.resolveSpan(T, collA, c1, true));
        reads.put("resolveSpan(exclude, sensitive chunk)", () -> repo.resolveSpan(T, collA, cSensitive, true));
        reads.put("resolveChash", () -> repo.resolveChash(T, c1, collB));
        reads.put("resolveChash(exclude)", () -> repo.resolveChash(T, c1, collA, true));
        reads.put("resolveChash(exclude, sensitive chunk)", () -> repo.resolveChash(T, cSensitive, null, true));
        reads.put("graphBFS(scope: collection A)", () -> graph(GraphScopeFilter.ofCollections(Set.of(collA))));
        reads.put("graphBFS(scope: collection B)", () -> graph(GraphScopeFilter.ofCollections(Set.of(collB))));
        reads.put("graphBFS(scope: no collection)", () -> graph(GraphScopeFilter.ofCollections(Set.of())));
        reads.put("graphBFS(scope: subtree)", () -> graph(GraphScopeFilter.ofSubtree("1.2")));
        reads.put("graphBFS(no scope)", () -> graph(null));
        reads.put("moveUriCollisions", () -> scope.withTenant(T, ctx -> CatalogRepository.moveUriCollisions(ctx, T, collA, collB,
            m -> m.TUMBLER.eq(dNote)).stream().map(r -> List.of(r.value1(), r.value2(), r.value3(), r.value4())).toList()));
        reads.put("moveUriHolders", () -> repo.moveUriHolders(T, collA, collB, List.of(dNote)));
        reads.put("sampleMissingChashes", () -> scope.withTenant(T, ctx -> repo.sampleMissingChashes(ctx, T, d1, 5)));
        reads.put("existingRegistration(live)", () -> scope.withTenant(T, ctx -> asList(repo.existingRegistration(ctx, T, collA))));
        reads.put("existingRegistration(absent)", () -> scope.withTenant(T, ctx -> asList(repo.existingRegistration(ctx, T, "knowledge__nope__minilm-l6-v2-384__v1"))));
    }

    /** The graph walk's answer in an order-free form: the nodes' tumblers, the edges' endpoints, the walk's depths. */
    private Object graph(GraphScopeFilter scopeFilter) {
        Map<String, Object> r = repo.graphBFS(T, List.of(d1), List.of(), "both", 2, false, scopeFilter);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("nodes", ((List<?>) r.get("nodes")).stream().map(n -> ((Map<?, ?>) n).get("tumbler").toString()).sorted().toList());
        out.put("edges", ((List<?>) r.get("edges")).stream()
            .map(e -> ((Map<?, ?>) e).get("from_tumbler") + ">" + ((Map<?, ?>) e).get("to_tumbler")).sorted().toList());
        out.put("scope_filter", r.get("scope_filter"));
        out.put("node_walk", r.get("node_walk") == null ? null : new TreeSet<>(((Map<?, ?>) r.get("node_walk")).keySet()));
        return out;
    }

    /** The registry row as a list, with a live row's successor normalised: before P4.0 the text {@code ""}, from it {@code null}. */
    private static List<Object> asList(org.jooq.Record r) {
        if (r == null) return List.of();
        List<Object> out = new ArrayList<>();
        for (int i = 0; i < r.size(); i++) {
            Object v = r.get(i);
            out.add(i == 4 && "".equals(v) ? null : v);
        }
        return out;
    }

    private static Object run(Callable<Object> read) throws Exception {
        try {
            return read.call();
        } catch (DataAccessException e) {
            if ("42703".equals(e.sqlState()) && FROM_A_ROUTINE.matcher(String.valueOf(e.getMessage())).find()) {
                return BLOCKED_BY_ROUTINE;
            }
            throw e;
        }
    }

    private void sameAsBefore(String read) {
        Object a = after.get(read);
        if (a == BLOCKED_BY_ROUTINE) {
            return;   // theSweepIsNotVacuous counts these
        }
        assertThat(a).as("%s on post5, after %s on the booted store", read, before.get(read)).isEqualTo(before.get(read));
    }

    // ── one test per group of reads ────────────────────────────────────────────────────────────────

    @Test @Order(1)
    void thePurgePreviewAndTheProtectedCountReadTheManifestByIdOnPost5() {
        assertThat(before.get("purgeTrashPreview").toString()).as("non-vacuity: the tombstoned document's chunk is stranded")
            .contains("documents_purged=1");
        sameAsBefore("purgeTrashPreview");
        sameAsBefore("purgeTrashPreview(unlatched)");
        assertThat(before.get("tombstoneProtectedChunkCount(A)")).as("non-vacuity").isEqualTo(1L);
        sameAsBefore("tombstoneProtectedChunkCount(A)");
        sameAsBefore("tombstoneProtectedChunkCount(B)");
    }

    @Test @Order(2)
    void theManifestReportsReadByIdOnPost5() {
        assertThat(before.get("manifestNullCollectionReport")).isEqualTo(Map.of("total", 0L, "backfillable", 0L));
        sameAsBefore("manifestNullCollectionReport");
        sameAsBefore("manifestSectionLabelFillable");
        sameAsBefore("manifestNullCollectionReport(unlatched)");
        sameAsBefore("manifestSectionLabelFillable(unlatched)");
    }

    @Test @Order(3)
    void resolveSpanAndResolveChashSelectAndFilterByIdOnPost5() {
        assertThat(before.get("resolveSpan")).as("non-vacuity: the chunk resolves").isNotNull();
        assertThat(before.get("resolveSpan(exclude, sensitive chunk)")).as("non-vacuity: a sensitive chunk is a miss under exclude").isNull();
        for (String r : List.of("resolveSpan", "resolveSpan(exclude)", "resolveSpan(exclude, sensitive chunk)", "resolveChash",
                "resolveChash(exclude)", "resolveChash(exclude, sensitive chunk)")) {
            sameAsBefore(r);
        }
    }

    @Test @Order(4)
    void theGraphWalkScopesByTheDocumentsCollectionIdOnPost5() {
        assertThat(before.get("graphBFS(scope: collection A)").toString()).as("non-vacuity: a scope removes the collection-B node")
            .contains("p40.d2").doesNotContain("p40.d4");
        assertThat(before.get("graphBFS(scope: collection B)").toString()).contains("p40.d4").doesNotContain("p40.d2");
        for (String r : List.of("graphBFS(scope: collection A)", "graphBFS(scope: collection B)", "graphBFS(scope: no collection)",
                "graphBFS(scope: subtree)", "graphBFS(no scope)")) {
            sameAsBefore(r);
        }
    }

    @Test @Order(5)
    void theMoveCollisionCheckNamesTheHoldersCollectionFromTheRegistryOnPost5() {
        assertThat(before.get("moveUriCollisions")).as("non-vacuity: the note collides with the holder, in collection B")
            .isEqualTo(List.of(List.of(dNote, "nx-note://" + collB + "/a", dHolder, collB)));
        sameAsBefore("moveUriCollisions");
        sameAsBefore("moveUriHolders");
    }

    @Test @Order(6)
    void theMissingChashSampleAndTheRegistrationLookupReadByIdOnPost5() {
        sameAsBefore("sampleMissingChashes");
        sameAsBefore("sampleMissingChashes(unlatched)");
        assertThat(((List<?>) before.get("existingRegistration(live)")).get(4)).as("a live row has no successor id").isNull();
        sameAsBefore("existingRegistration(live)");
        assertThat(before.get("existingRegistration(absent)")).isEqualTo(List.of());
        sameAsBefore("existingRegistration(absent)");
    }

    @Test @Order(7)
    void purgingADocumentsManifestFindsItsCollectionByIdOnPost5() throws Exception {
        Object purged;
        try {
            purged = run(() -> repo.purgeManifest(T, dPurge));
        } catch (DataAccessException e) {
            // The one statement of purgeManifest this package does not own: the chunk_count update stamps the document's id through
            // CatalogIdStamps.keepDocumentId, which still reads physical_collection (the stamps' package). Everything before it ran: the
            // held-collections select, the registry lock and the delete returning the departed rows, all on post5.
            assertThat(e.sqlState()).isEqualTo("42703");
            assertThat(e.getMessage()).as("only the stamp's update may fail").contains("update \"nexus\".\"catalog_documents\" set \"chunk_count\"");
            purged = BLOCKED_BY_ROUTINE;
        }
        if (purged != BLOCKED_BY_ROUTINE) {
            assertThat(purged).as("both manifest rows of the document are deleted").isEqualTo(2);
            assertThat(seeder.getManifest(T, dPurge)).isEmpty();
        }
        after.put("purgeManifest", purged);
    }

    @Test @Order(8)
    void theSweepIsNotVacuous() {
        Set<String> blocked = new LinkedHashSet<>();
        reads.keySet().forEach(k -> { if (after.get(k) == BLOCKED_BY_ROUTINE) blocked.add(k); });
        assertThat(after.keySet()).as("every read ran").containsAll(reads.keySet());
        assertThat(blocked).as("reads that ended in a 42703 raised inside a SQL function (Phase C's: chunk_sensitive_many), which prove nothing here")
            .isSubsetOf(BLOCKED_ALLOWED);
    }

    /** A deterministic 384-dimension one-hot embedder (the model token of the collections above). */
    private static final class OneHotEmbedder implements Embedder {
        @Override
        public List<float[]> embed(List<String> texts) {
            List<float[]> out = new ArrayList<>();
            for (String t : texts) {
                float[] v = new float[384];
                v[Math.floorMod(t.hashCode(), 384)] = 1.0f;
                out.add(v);
            }
            return out;
        }

        @Override
        public EmbedResult embedWithUsage(List<String> texts) {
            return new EmbedResult(embed(texts), texts.size());
        }

        @Override
        public String modelToken() {
            return "minilm-l6-v2-384";
        }
    }
}
