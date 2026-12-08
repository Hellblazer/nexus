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
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import java.sql.Connection;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the combined write's chunk upsert, {@code CatalogRepository.upsertManifestChunkVectors}, writes the
 * chunk's registry id and never the name, so the INSERT, its ON CONFLICT arbiter and its DO UPDATE SET run on the schema where the chunk family has
 * lost its name column (RDR-229 P4.1 A3b did the same to {@code PgVectorRepository.upsertChunks}). Pre-drop store (the column exists and the W-B
 * trigger fills it), POST2 and POST5 of {@link Rdr229PostDropSchemaFixture}; each writes a new chunk, then writes it again under other text so
 * the conflict arm runs, and asserts the row, not a bare success.
 *
 * <p>The method is private and is called by reflection, so the result is the upsert's own: the public route also writes the manifest rows, whose
 * insert has its own test ({@code Rdr229P41A3bCatalogRepoWritersTest}). The store takes the drop move's real {@code on_complete} before the shape.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41CatalogChunkUpsertPostDropTest {

    private static final Gate3 LATCHED = () -> true;
    private static final String TENANT = "p41-cat-chunk-upsert";
    private static final String COLL = "knowledge__p41catchunk__minilm-l6-v2-384__v1";

    private record Store(PostgreSQLContainer<?> pg, HikariDataSource ds, CatalogRepository catalog) {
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
            if (shape != null) {
                dev.nexus.service.datamove.P41RealDrop.apply(su);   // the real drop move first (the chunk family's names, the redefined trigger bodies), then the fixture's shape on top, as ImportTestEnv.startPostDrop
                Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
            }
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        var ds = new HikariDataSource(cfg);
        return new Store(pg, ds, new CatalogRepository(new TenantScope(ds), LATCHED, RenameGuard.open()));
    }

    private static String chash(String seed) {
        return Chash.ofText("cat-chunk-upsert-" + seed).toHex();
    }

    private static Map<String, Object> rowOf(String chash) {
        Map<String, Object> row = new LinkedHashMap<>();
        row.put("position", 0);
        row.put("chash", chash);
        row.put("chunk_index", 0);
        return row;
    }

    /** One call of the private upsert, in the transaction the combined write gives it. */
    private static int upsert(Store s, String chash, CatalogRepository.ResolvedChunk chunk) throws Exception {
        Class<?> raced = Class.forName("dev.nexus.service.db.CatalogRepository$RacedEmbeds");
        var ctor = raced.getDeclaredConstructor();
        ctor.setAccessible(true);
        var m = CatalogRepository.class.getDeclaredMethod("upsertManifestChunkVectors", DSLContext.class, String.class, String.class, List.class, Map.class,
            Set.class, List[].class, raced);
        m.setAccessible(true);
        return new TenantScope(s.ds()).withTenant(TENANT, ctx -> {
            try {
                return (Integer) m.invoke(s.catalog(), ctx, TENANT, COLL, List.of(rowOf(chash)), Map.of(chash, chunk), Set.of(), null, ctor.newInstance());
            } catch (java.lang.reflect.InvocationTargetException e) {
                throw e.getCause() instanceof RuntimeException r ? r : new IllegalStateException(e.getCause());
            } catch (ReflectiveOperationException e) {
                throw new IllegalStateException(e);
            }
        });
    }

    /** The chunk's text and registry id, read by the superuser by the id columns only. */
    private static Map.Entry<String, Long> chunkOf(Store s, String chash) throws Exception {
        try (Connection su = s.pg().createConnection("")) {
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            var r = ctx.select(CHUNKS.CHUNK_TEXT, CHUNKS.COLLECTION_ID).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(TENANT)).and(CHUNKS.CHASH.eq(HexFormat.of().parseHex(chash))).fetchOne();
            return r == null ? null : Map.entry(r.value1(), r.value2());
        }
    }

    private void writeTwice(Store s, String seed) throws Exception {
        String hex = chash(seed);
        long id;
        try (Connection su = s.pg().createConnection("")) {
            id = CollectionIds.require(DSL.using(su, SQLDialect.POSTGRES), TENANT, COLL);
        }
        assertThat(upsert(s, hex, new CatalogRepository.ResolvedChunk("first " + seed, new float[384], "{}", true))).as("a new chunk is written").isEqualTo(1);
        assertThat(chunkOf(s, hex)).as("the new chunk is filed under the collection's id").isEqualTo(Map.entry("first " + seed, id));
        upsert(s, hex, new CatalogRepository.ResolvedChunk("second " + seed, new float[384], "{}", false));
        assertThat(chunkOf(s, hex)).as("the conflict arm rewrote the row it reached").isEqualTo(Map.entry("second " + seed, id));
    }

    @Test
    void preDrop_theCombinedWritesChunkUpsertRunsAndTheTriggerFillsTheName() throws Exception {
        writeTwice(pre, "pre");
    }

    @Test
    void post2_theCombinedWritesChunkUpsertRunsWithoutTheNameColumn() throws Exception {
        writeTwice(post2, "post2");
    }

    @Test
    void post5_theCombinedWritesChunkUpsertRunsWithoutTheNameColumn() throws Exception {
        writeTwice(post5, "post5");
    }
}
