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
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.stream.Collectors;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

/**
 * nexus-enew7 step 2: the numbers behind {@link PciRedRemedyPolicy}. One leaf of {@code ROWS} (110 thousand by default) rows
 * at production's dimension (1024, {@code voyage-code-3}), the build time and index size at each parameter pair, the recall of
 * an HNSW search at ef 600 against the exact search, and the latency (p50, p95 over one seeded query set) of the exact search
 * against that HNSW search. A measurement: the table is the product, printed as {@code ENEW7-MEASURE} lines. One assertion
 * (nexus-p2m1x.35): at each pair the by-id statement plans the id index at the serving page ({@code K}) and at the canary's widest
 * page; the mid-size check that CI runs is {@code PciIdCanaryIntegrationTest#atAMidSize_theCanarysWidestPage_plansTheIdIndex}.
 *
 * <p><b>Data.</b> {@link PciRedFixtureData} with seed {@value #SEED}: documents near a 24-dimensional subspace of the
 * 1024-dimensional space in 30 clusters, plus a little ambient noise; queries that keep {@value #OFF_SHARE} of their energy in
 * the subspace and the rest orthogonal to it (the shape the production canary read on {@code code__1-87}). Synthetic, so the
 * recall numbers say how the remedy behaves on a hard query shape, not what production's recall is.
 *
 * <p>Both searches are the repository's own statements ({@code searchWithTokens}): the exact one by raising the router's bound
 * above the collection, the HNSW one by lowering it below. Run on the lab host:
 * {@code scripts/mvnw-leased.sh --lab-run lab-m test -Dtest.excluded.groups= -Dgroups=measurement
 * -Dtest=PciRedRemedyMeasurementTest -Dnexus.test.fork.timeout=0}; {@code -Denew7.measure.rows} and
 * {@code -Denew7.measure.params=16:64,32:200} change the size and the pairs.
 */
@Tag("measurement")
class PciRedRemedyMeasurementTest extends PciIdIndexSupport {

    static final String ADMIN_ROLE = PgContainerHelper.TEMPLATE_OWNER;
    static final String ADMIN_PASS = PgContainerHelper.TEMPLATE_OWNER_PASSWORD;
    static final String MODEL = "voyage-code-3";
    static final int DIM = 1024;
    static final long SEED = 7;
    static final double OFF_SHARE = 0.05;
    static final int ROWS = Integer.getInteger("enew7.measure.rows", 110_000);
    static final int QUERIES = Integer.getInteger("enew7.measure.queries", 60);
    static final int K = 100;
    static final int EF = 600;
    static final String PARAMS = System.getProperty("enew7.measure.params", "16:64,16:200,24:100,32:200");
    static final PciSettings ON = new PciSettings(true, B, EF, 16);

    @Override
    org.testcontainers.containers.PostgreSQLContainer<?> startContainer() throws Exception {
        // 110k rows of 1024 dimensions and an HNSW over them outgrow the default tmpfs: a sized container, owner-migrated here.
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

    @Test
    void measure() throws Exception {
        String tenant = newTenant("measure");
        String collection = "code__" + tenant + "__" + MODEL + "__v1";
        String leaf = PciCatalogIntegrationTest.leafName(MODEL, tenant);
        var data = new PciRedFixtureData(DIM, SEED);
        var embedder = new PciRedRemedyIntegrationTest.QueryEmbedder();
        List<float[]> queries = data.offManifoldQueries(QUERIES, SEED + 1, OFF_SHARE);
        for (int i = 0; i < queries.size(); i++) {
            embedder.byText.put("q" + i, queries.get(i));
        }

        long t0 = System.nanoTime();
        insert(data, tenant, collection);
        // RDR-229 P4.0 stage B: the search selects by id, so the index measured is the id-predicate one the builder builds
        long collectionId;
        try (Connection su = pg.createConnection("")) {
            collectionId = DSL.using(su, org.jooq.SQLDialect.POSTGRES).select(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.COLLECTION_ID)
                .from(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS)
                .where(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.TENANT_ID.eq(tenant))
                .and(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.NAME.eq(collection))
                .fetchOne(dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS.COLLECTION_ID);
        }
        String index = PciCatalog.indexNameById(MODEL, tenant, collectionId);
        out("rows=%d dim=%d model=%s seed=%d queries=%d k=%d ef=%d off_share=%.2f insert=%.1fs", ROWS, DIM, MODEL, SEED, QUERIES, K,
            EF, OFF_SHARE, secs(t0));
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            for (String table : List.of("chunks", "catalog_documents", "catalog_document_chunks", "catalog_collections")) {
                PgContainerHelper.analyzeTable(su, DSL.table(DSL.name("nexus", table)));
            }
        }
        var sweep = PciIndexSweep.create(svcDs, ON);
        var repo = new PgVectorRepository(new TenantScope(svcDs), embedder, embedder, sweep,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));

        // exact first: no index yet, the router sends every statement exact
        PgSession.overrideSearchExactMaxRowsForTests(PgSession.SEARCH_EXACT_MAX_ROWS_MAX);
        List<Set<String>> truth = new ArrayList<>();
        double[] exact = timed(repo, tenant, collection, truth, null);
        out("exact      p50=%.1f ms p95=%.1f ms  (no index; every query one sequential scan)", exact[0], exact[1]);

        PgSession.overrideSearchExactMaxRowsForTests(100);
        PgSession.overrideEfSearchFloorForTests(EF);
        for (String pair : PARAMS.split(",")) {
            int m = Integer.parseInt(pair.split(":")[0]);
            int efc = Integer.parseInt(pair.split(":")[1]);
            long t = System.nanoTime();
            try (Connection su = pg.createConnection("")) {
                PgContainerHelper.createBuilderHnswIdIndexConcurrently(su, "nexus", leaf, index, "embedding_1024", collectionId, m, efc);
            }
            double build = secs(t);
            sweep.refresh();
            long bytes = PciRedRemedyIntegrationTest.indexBytes(this, index);
            // the canary's own reading of this index at this size: does the planner use it, and what does the canary read
            var ring = queries.stream().limit(PciCanaryPolicy.MAX_QUERIES)
                .map(v -> new PciQueryRingReader.RingEntry(MODEL, v, java.time.OffsetDateTime.now())).toList();
            var canary = new PciCanary((tg, c) -> ring, repo.canaryStatements(PciRedRemedyIntegrationTest.LATCHED));
            var target = new PciCanary.Target("nexus." + leaf, tenant, MODEL, collection, index, collectionId);
            var reading = canary.run(target, "probe");
            out("canary m=%d efc=%d %s", m, efc, PciCanary.line(reading));
            // The plan pin at this size (nexus-p2m1x.35). On the 3000-row PciPlanAndRecallIntegrationTest fixture the by-id statement reads
            // the canary's widest page (WIDE_PAGE, 1000 rows) exact through the id key (cid_uq) and sorts; on a collection this big it must walk the id index, at the
            // serving page and at the canary's widest page. An exact read here would be a cost-based flip, a performance regression.
            var statements = repo.canaryStatements(PciRedRemedyIntegrationTest.LATCHED);
            PciCanary.Leg serving = statements.hnsw(target, queries.get(0), K, true);
            PciCanary.Leg wide = statements.hnsw(target, queries.get(0), PciCanaryEfDiagnosis.WIDE_PAGE, true);
            out("plan m=%d efc=%d rows=%d page=%d id_index=%s page=%d id_index=%s", m, efc, ROWS, K, serving.plan().contains(index),
                PciCanaryEfDiagnosis.WIDE_PAGE, wide.plan().contains(index));
            org.assertj.core.api.Assertions.assertThat(serving.routedExact()).as("the router walks HNSW at %d rows", ROWS).isFalse();
            org.assertj.core.api.Assertions.assertThat(serving.plan()).as("page %d over %d rows plans the id index", K, ROWS).contains(index);
            org.assertj.core.api.Assertions.assertThat(wide.plan()).as("page %d over %d rows plans the id index", PciCanaryEfDiagnosis.WIDE_PAGE, ROWS)
                .contains(index);
            double[] recall = {0};
            double[] hnsw = timed(repo, tenant, collection, truth, recall);
            out("hnsw m=%d efc=%d build=%.1fs size=%d bytes (%.1f MiB, %.0f B/row) p50=%.1f ms p95=%.1f ms mean_recall@%d=%.4f", m, efc,
                build, bytes, bytes / 1048576.0, (double) bytes / ROWS, hnsw[0], hnsw[1], K, recall[0]);
            PciRedRemedyIntegrationTest.dropIndexNamed(this, index);
            sweep.refresh();
        }
        PgSession.resetEfSearchFloorForTests();
    }

    /** One warm-up pass and one timed pass over the query set; fills {@code truth} when {@code recall} is null, else scores against it. */
    private double[] timed(PgVectorRepository repo, String tenant, String collection, List<Set<String>> truth, double[] recall)
        throws Exception {
        for (int i = 0; i < 5; i++) {
            repo.searchWithTokens(tenant, "q" + i, List.of(collection), K, null, false);
        }
        long[] nanos = new long[QUERIES];
        double sum = 0;
        for (int i = 0; i < QUERIES; i++) {
            long t = System.nanoTime();
            var rows = repo.searchWithTokens(tenant, "q" + i, List.of(collection), K, null, false).value();
            nanos[i] = System.nanoTime() - t;
            Set<String> got = rows.stream().map(r -> (String) r.get("id")).collect(Collectors.toSet());
            if (recall == null) {
                truth.add(got);
            } else {
                sum += (double) got.stream().filter(truth.get(i)::contains).count() / K;
            }
        }
        if (recall != null) {
            recall[0] = sum / QUERIES;
        }
        Arrays.sort(nanos);
        return new double[] {nanos[QUERIES / 2] / 1e6, nanos[(int) Math.ceil(QUERIES * 0.95) - 1] / 1e6};
    }

    private void insert(PciRedFixtureData data, String tenant, String collection) throws Exception {
        asSuperuser(su -> {
            PgContainerHelper.insertCollection(su, tenant, collection, MODEL);
            return null;
        });
        final int batch = 2000;
        for (int from = 0; from < ROWS; from += batch) {
            int n = Math.min(batch, ROWS - from);
            List<float[]> docs = data.documents(n, 1000 + from / batch, 0.5, 0.05);
            final int base = from;
            asSuperuser(su -> {
                String[] hex = new String[n];
                for (int s = 0; s < n; s += 250) {
                    var step = su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL,
                        CHUNKS.CHUNK_TEXT, CHUNKS.EMBEDDING_1024, CHUNKS.METADATA);
                    for (int i = s; i < Math.min(n, s + 250); i++) {
                        hex[i] = Chash.ofText(tenant + "/" + collection + "/" + (base + i)).toHex();
                        step = step.values(tenant, collection, Chash.fromHex(hex[i]).toBytes(), MODEL, "row " + (base + i),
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
        System.out.println("ENEW7-MEASURE " + String.format(Locale.ROOT, fmt, args));
    }
}
