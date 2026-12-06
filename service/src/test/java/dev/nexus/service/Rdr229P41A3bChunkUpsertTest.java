// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PgVectorRepository;
import java.sql.Connection;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Disabled;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.1 A3b, chunk upsert (nexus-p2m1x.35): {@code PgVectorRepository.upsertChunks} writes the chunk's registry id and never the
 * name, so the INSERT, its ON CONFLICT arbiter and its DO UPDATE SET run on the schema where the chunk family has lost its name column.
 * Three stores: the pre-drop store (the column exists, the W-B trigger {@code trg_chunks_name_from_id} fills it, once with gate 3 held
 * and once without), POST2 and POST5 of {@link Rdr229PostDropSchemaFixture}. Each asserts the rows written (the id set and the text the
 * second write put there), not a bare success; the pre-drop store also asserts the name the trigger filled.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41A3bChunkUpsertTest {

    private static final String TENANT = "p41-a3b-upsert";
    private static final String COLL = "knowledge__p41a3bupsert__minilm-l6-v2-384__v1";
    private static final String REGISTRY_BLOCKED =
        "POST5: CollectionRegistry/CollectionIdReads still read catalog_collections.superseded_by (registry package)";

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, TenantScope scope) {
        void close() {
            ds.close();
            pg.stop();
        }
    }

    private Store pre;
    private Store post2;
    private Store post5;

    @BeforeAll
    void startAll() throws Exception {
        pre = start(null);
        post2 = start(Shape.POST2);
        post5 = start(Shape.POST5);
    }

    @AfterAll
    void stopAll() {
        for (Store s : new Store[] {pre, post2, post5}) {
            if (s != null) s.close();
        }
    }

    private static Store start(Shape shape) throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            PgContainerHelper.insertCollection(ctx, TENANT, COLL);
            if (shape != null) Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        var ds = new HikariDataSource(cfg);
        return new Store(pg, ds, new TenantScope(ds));
    }

    private static String chash(String seed) {
        return Chash.ofText("a3b-upsert-" + seed).toHex();
    }

    private static PgVectorRepository repo(Store s, Gate3 gate3) {
        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        return new PgVectorRepository(s.scope(), embedder, embedder, gate3);
    }

    /** chash hex to chunk_text of the collection's chunks, read by the superuser by the id columns only. */
    private static Map<String, String> chunksOf(Store s) throws Exception {
        try (Connection su = s.pg().createConnection("")) {
            su.setAutoCommit(true);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            long id = CollectionIds.require(ctx, TENANT, COLL);
            Map<String, String> out = new TreeMap<>();
            ctx.select(CHUNKS.CHASH, CHUNKS.CHUNK_TEXT).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.COLLECTION_ID.eq(id))
                .forEach(r -> out.put(HexFormat.of().formatHex(r.value1()), r.value2()));
            return out;
        }
    }

    /** The name column the W-B trigger filled on the pre-drop store, by a string name so the test names no typed column. */
    private static List<String> namesOf(Store s) throws Exception {
        try (Connection su = s.pg().createConnection("")) {
            su.setAutoCommit(true);
            return DSL.using(su, SQLDialect.POSTGRES)
                .selectDistinct(DSL.field(DSL.name("collection"), String.class)).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT))
                .fetch(0, String.class);
        }
    }

    private void writeTwice(Store s, Gate3 gate3, String seed) throws Exception {
        PgVectorRepository repo = repo(s, gate3);
        String a = chash(seed + "a");
        String b = chash(seed + "b");
        repo.upsertChunks(TENANT, COLL, List.of(a, b), List.of("first a", "first b"), List.of(Map.of(), Map.of()));
        assertThat(chunksOf(s)).as("the first write: both chunks are filed under the collection's id")
            .containsEntry(a, "first a").containsEntry(b, "first b");
        repo.upsertChunks(TENANT, COLL, List.of(a), List.of("second a"), List.of(Map.of()));
        Map<String, String> rows = chunksOf(s);
        assertThat(rows.get(a)).as("the conflict arm rewrote the row it reached").isEqualTo("second a");
        assertThat(rows.get(b)).isEqualTo("first b");
    }

    @Test
    void preDropWithoutGate3_namesTheChunkByTheTrigger_andConflictsOnTheNameKey() throws Exception {
        writeTwice(pre, Gate3.never(), "pre-never");
        assertThat(namesOf(pre)).as("the W-B trigger filled the name from the registry by id").containsExactly(COLL);
    }

    @Test
    void preDropWithGate3_namesTheChunkByTheTrigger_andConflictsOnTheIdKey() throws Exception {
        writeTwice(pre, () -> true, "pre-latched");
        assertThat(namesOf(pre)).containsExactly(COLL);
    }

    @Test
    void post2_writesTheChunkByIdOnTheSchemaThatLostTheNameColumn() throws Exception {
        writeTwice(post2, () -> true, "post2");
    }

    @Test
    @Disabled(REGISTRY_BLOCKED)
    void post5_writesTheChunkByIdOnTheSchemaThatLostEveryNameColumn() throws Exception {
        writeTwice(post5, () -> true, "post5");
    }
}
