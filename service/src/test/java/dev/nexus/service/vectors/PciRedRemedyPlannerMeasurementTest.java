// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.JSONB;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-enew7 fix round: does the planner use a partial HNSW index built at a given (m, ef_construction) for the canary's query shape, at the sizes
 * where the router sends a collection to the index (above {@code NX_SEARCH_EXACT_MAX_ROWS}, 20,000 rows by default)? One leaf
 * per dimension, grown through {@code enew7.planner.sizes}; at each size and each parameter pair an index is built, the
 * canary ({@link PciCanary}, the same EXPLAIN check production runs) reads it at ef 600, and the index is dropped. Output is
 * {@code ENEW7-PLANNER} lines: rows, dimensions, (m, ef_construction), build seconds, the canary's reading.
 *
 * <p>Planner assertions apply to the fixtures the pairs the engine builds were verified on, and to nothing else. The build is
 * 16/200 and the red remedy 16/400 (nexus-w47y6.1); 16/64 is the legacy pair. At 1024 dimensions on the fixtures in
 * {@code nexus/pci-partial-index-planner-measurement-2026-12-15} (three 115,000-row filler collections and a target measured at
 * 29,000 then 110,000 rows, or directly at 110,000 rows) 16/64 and 16/200 must be used. Given 16/400 as well, it must be used at
 * 30,000 rows in a leaf of 125,000 or 50,000 rows at 1024 dimensions and in a leaf of 50,000 rows at 768 dimensions (the cells it was
 * measured in). A larger m is not asserted either way: the planner skipped 24/200 and 32/200 in some cells and used them in others,
 * so a run that includes them reports the choice. All distributions report planner choice and recall.
 */
@Tag("measurement")
class PciRedRemedyPlannerMeasurementTest extends PciIdIndexSupport {

    static final String ADMIN_ROLE = PgContainerHelper.TEMPLATE_OWNER;
    static final String ADMIN_PASS = PgContainerHelper.TEMPLATE_OWNER_PASSWORD;
    static final long SEED = 7;
    static final double OFF_SHARE = 0.05;
    static final int EF = 600;
    static final int QUERIES = 32;
    static final String SIZES = System.getProperty("enew7.planner.sizes", "20000,50000,110000");
    static final String DIMS = System.getProperty("enew7.planner.dims", "768,1024");
    /**
     * Rows in the whole leaf, 0 for the harness's one collection per leaf. Above the largest size, other collections of the
     * same tenant and model fill the leaf to this count first, so the measured index is partial over a share of the leaf, as
     * production's {@code code__1-87} is (about 110,847 of about 455,000 rows, 24%; T2 {@code conexus/recall-canary-held-red-indexes-2026-12-15}).
     */
    static final int LEAF_ROWS = Integer.getInteger("enew7.planner.leaf.rows", 0);
    /** Rows in one filler collection. */
    static final int FILLER_ROWS = Integer.getInteger("enew7.planner.filler.rows", 115_000);
    /** A partial-index run includes the legacy pair and the pairs the engine builds by default. */
    static final String PARAMS = System.getProperty("enew7.planner.params", LEAF_ROWS > 0 ? "16:64,16:200,16:400" : "16:64,16:400");
    static final PciSettings ON = new PciSettings(true, B, EF, 16);

    @Override
    org.testcontainers.containers.PostgreSQLContainer<?> startContainer() throws Exception {
        var c = PgContainerHelper.startDedicated("8g", 12L * 1024 * 1024 * 1024);
        try (Connection su = c.createConnection("")) {
            PgContainerHelper.bootstrapNonSuperuserOwner(su, ADMIN_ROLE, ADMIN_PASS);
            var cfg = new com.zaxxer.hikari.HikariConfig();
            cfg.setJdbcUrl(c.getJdbcUrl());
            cfg.setUsername(ADMIN_ROLE);
            cfg.setPassword(ADMIN_PASS);
            cfg.setMaximumPoolSize(2);
            try (var owner = new com.zaxxer.hikari.HikariDataSource(cfg)) {
                dev.nexus.service.db.SchemaMigrator.migrate(owner);
                try (Connection oc = owner.getConnection()) {
                    PgContainerHelper.installTestObjectsAfterProductSchema(oc);
                }
            }
        }
        return c;
    }

    /** The container is discarded; dropping a 110,000 row tenant's partitions waited out five lock retries after a clean run. */
    @Override
    void removeTenants() { }

    @Test
    void measure() throws Exception {
        withSearchOverrides(100, EF, () -> {
            for (String d : DIMS.split(",")) {
                measureDim(Integer.parseInt(d.trim()));
            }
        });
    }

    private void measureDim(int dim) throws Exception {
        String model = dim == 768 ? PciCatalogIntegrationTest.M768 : PciCatalogIntegrationTest.M1024;
        String column = "embedding_" + dim;
        String tenant = newTenant("planner" + dim);
        String collection = "code__" + tenant + "__" + model + "__v1";
        String leaf = PciCatalogIntegrationTest.leafName(model, tenant);
        var data = new PciRedFixtureData(dim, SEED);
        var queries = data.offManifoldQueries(QUERIES, SEED + 1, OFF_SHARE);
        asSuperuser(su -> {
            PgContainerHelper.insertCollection(su, tenant, collection, model);
            return null;
        });
        // RDR-229 P4.0 stage B: the search selects by id, so the index measured is the id-predicate one the builder builds
        long collectionId;
        try (Connection su = pg.createConnection("")) {
            collectionId = DSL.using(su, org.jooq.SQLDialect.POSTGRES).select(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.COLLECTION_ID)
                .from(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
                .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
                .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME.eq(collection))
                .fetchOne(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.COLLECTION_ID);
        }
        String index = PciCatalog.indexNameById(model, tenant, collectionId);
        var sweep = PciIndexSweep.create(svcDs, ON);
        var embedder = new PciRedRemedyIntegrationTest.QueryEmbedder();
        var repo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder, sweep,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
        List<Integer> sizes = Arrays.stream(SIZES.split(",")).map(String::trim).map(Integer::parseInt).toList();
        int largest = sizes.stream().mapToInt(Integer::intValue).max().orElse(0);
        int filler = Math.max(0, LEAF_ROWS - largest);
        if (filler > 0) {
            long t0 = System.nanoTime();
            int k = 2;
            for (int left = filler; left > 0; left -= FILLER_ROWS, k++) {
                String other = "code__" + tenant + "__" + model + "__v" + k;
                asSuperuser(su -> {
                    PgContainerHelper.insertCollection(su, tenant, other, model);
                    return null;
                });
                insert(new PciRedFixtureData(dim, SEED + 100 + k), dim, tenant, other, model, 0, Math.min(FILLER_ROWS, left));
            }
            out("filler rows=%d collections=%d dim=%d insert=%.1fs", filler, k - 2, dim, secs(t0));
        }
        int have = 0;
        for (int step = 0; step < sizes.size(); step++) {
            int size = sizes.get(step);
            long t0 = System.nanoTime();
            insert(data, dim, tenant, collection, model, have, size);
            have = size;
            try (Connection su = pg.createConnection("")) {
                su.setAutoCommit(true);
                for (String table : List.of("chunks", "catalog_documents", "catalog_document_chunks", "catalog_collections")) {
                    PgContainerHelper.analyzeTable(su, DSL.table(DSL.name("nexus", table)));
                }
            }
            out("rows=%d dim=%d model=%s leaf_rows=%d share=%.3f insert=%.1fs", size, dim, model, size + filler,
                (double) size / (size + filler), secs(t0));
            var readings = new java.util.LinkedHashMap<String, PciCanary.Result>();
            for (String pair : PARAMS.split(",")) {
                int m = Integer.parseInt(pair.split(":")[0]);
                int efc = Integer.parseInt(pair.split(":")[1]);
                long t = System.nanoTime();
                try (Connection su = pg.createConnection("")) {
                    PgContainerHelper.createBuilderHnswIdIndexConcurrently(su, "nexus", leaf, index, column, collectionId, m, efc);
                }
                double build = secs(t);
                sweep.refresh();
                var ring = queries.stream().limit(PciCanaryPolicy.MAX_QUERIES)
                    .map(v -> new PciQueryRingReader.RingEntry(model, v, java.time.OffsetDateTime.now())).toList();
                var canary = new PciCanary((tg, c) -> ring, repo.canaryStatements(PciRedRemedyIntegrationTest.LATCHED));
                var reading = canary.run(new PciCanary.Target("nexus." + leaf, tenant, model, collection, index, collectionId), "probe");
                out("rows=%d dim=%d m=%d efc=%d build=%.1fs ef=%d %s", size, dim, m, efc, build, EF, PciCanary.line(reading));
                readings.put(pair.trim(), reading);
                PciRedRemedyIntegrationTest.dropIndexNamed(this, index);
                sweep.refresh();
            }
            checkPartialIndexChoice(dim, sizes.subList(0, step + 1), filler, FILLER_ROWS, readings);
        }
    }

    @FunctionalInterface
    interface Measurement {
        void run() throws Exception;
    }

    static void withSearchOverrides(int exactMaxRows, int ef, Measurement measurement) throws Exception {
        PgSession.overrideSearchExactMaxRowsForTests(exactMaxRows);
        PgSession.overrideEfSearchFloorForTests(ef);
        try {
            measurement.run();
        } finally {
            PgSession.resetEfSearchFloorForTests();
            PgSession.resetSearchExactMaxRowsForTests();
        }
    }

    static void checkPartialIndexChoice(int dim, List<Integer> growth, int totalFillerRows, int rowsPerFillerCollection,
                                        Map<String, PciCanary.Result> readings) {
        // Each insertion stage restarts batching, so a different growth history can change the vectors at the same final size.
        boolean calibratedGrowth = growth.equals(List.of(29_000)) || growth.equals(List.of(29_000, 110_000))
            || growth.equals(List.of(110_000));
        if (dim == 1024 && totalFillerRows == 345_000 && rowsPerFillerCollection == 115_000 && calibratedGrowth
            && readings.keySet().containsAll(List.of("16:64", "16:200"))) {
            assertUsed(readings, List.of("16:64", "16:200"), growth.getLast(), dim);
        }
        boolean measured400 = growth.equals(List.of(30_000))
            && (dim == 1024 && (totalFillerRows == 95_000 || totalFillerRows == 20_000) || dim == 768 && totalFillerRows == 20_000);
        if (measured400 && readings.keySet().containsAll(List.of("16:64", "16:200", "16:400"))) {
            assertUsed(readings, List.of("16:64", "16:200", "16:400"), growth.getLast(), dim);
        }
    }

    /** The recorded planner choices for the verified fixtures: each pair's canary reading carries a recall, so the planner used the index. */
    private static void assertUsed(Map<String, PciCanary.Result> readings, List<String> pairs, int size, int dim) {
        String at = "rows=" + size + " dim=" + dim;
        for (String used : pairs) {
            var r = readings.get(used);
            assertThat(r.meanRecall()).as(used + " is used, " + at + ": " + PciCanary.line(r)).isNotNull();
        }
    }

    private void insert(PciRedFixtureData data, int dim, String tenant, String collection, String model, int from, int to)
        throws Exception {
        final int batch = 2000;
        for (int at = from; at < to; at += batch) {
            int n = Math.min(batch, to - at);
            List<float[]> docs = data.documents(n, 1000 + at / batch, 0.5, 0.05);
            final int base = at;
            asSuperuser(su -> {
                String[] hex = new String[n];
                for (int s = 0; s < n; s += 250) {
                    var step = su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL,
                        CHUNKS.CHUNK_TEXT, dim == 768 ? CHUNKS.EMBEDDING_768 : CHUNKS.EMBEDDING_1024, CHUNKS.METADATA);
                    for (int i = s; i < Math.min(n, s + 250); i++) {
                        hex[i] = Chash.ofText(tenant + "/" + collection + "/" + (base + i)).toHex();
                        step = step.values(tenant, collection, Chash.fromHex(hex[i]).toBytes(), model, "row " + (base + i),
                            Vector.of(docs.get(i)), JSONB.jsonb("{}"));
                    }
                    step.onConflictDoNothing().execute();
                }
                for (int s = 0; s < n; s += 1000) {
                    PgContainerHelper.ownChunks(su, tenant, collection, Arrays.copyOfRange(hex, s, Math.min(n, s + 1000)));
                }
                return null;
            });
        }
        stamp(tenant, collection);
    }

    private static double secs(long start) {
        return (System.nanoTime() - start) / 1e9;
    }

    private static void out(String fmt, Object... args) {
        System.out.println("ENEW7-PLANNER " + String.format(Locale.ROOT, fmt, args));
    }
}
