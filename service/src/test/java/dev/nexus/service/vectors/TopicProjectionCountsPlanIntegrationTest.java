// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.IdUniqueIndexPass;
import dev.nexus.service.db.AdminConnection;
import dev.nexus.service.db.CollectionKey;
import dev.nexus.service.db.TaxonomyRepository;
import dev.nexus.service.db.TenantScope;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Clock;

import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.1 step 0, A1 (nexus-p2m1x.35; linda's ruling 2026-12-05): the plan of {@code GET /v1/taxonomy/projection_counts}
 * ({@link TaxonomyRepository#projectionCountsQuery}) on the id key it reads once gate 3 holds, over a topic_assignments table of 300k rows, ANALYZEd. The
 * name index {@code idx_ta_tenant_by_source (tenant_id, assigned_by, source_collection)} goes with the name column at P4.1 step 2; without its id twin
 * {@code idx_ta_tenant_by_source_id} (IdUniqueIndexPass) the statement reads the table (tamsin, 324k rows: 26.4 ms as a seq scan, 5.4 ms as an index-only scan).
 *
 * <p>The reader reads the id key today, once gate 3 holds ({@code CollectionKey.of}); this test pins that form with gate 3 true, which is the form it keeps after
 * step 2. The plan is read as the engine reads it: the service role under row-level security, the tenant bound.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TopicProjectionCountsPlanIntegrationTest extends PciIdIndexSupport {

    private static final Logger log = LoggerFactory.getLogger(TopicProjectionCountsPlanIntegrationTest.class);
    private static final String TWIN = "idx_ta_tenant_by_source_id";
    private static final int ROWS = 300_000;
    private static final int COLLECTIONS = 5;
    private static final long FIRST_ID = 770_001L;

    /** ROWS rows over COLLECTIONS ids, a third of them 'projection' rows, the rest the clustering writers' ('hdbscan'). Every row has its name and its id (the id CHECK is on). */
    private void seed(String tenant) throws Exception {
        asSuperuser(su -> {
            // no registry or topics rows are made: the foreign keys are off (replica), the CHECKs still hold, so every row carries name and id
            su.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
            var i = DSL.field(DSL.name("i"), Integer.class);
            var series = DSL.generateSeries(1, ROWS).as("g", "i");
            var projection = i.mod(3).eq(0);
            su.insertInto(TOPIC_ASSIGNMENTS, TOPIC_ASSIGNMENTS.TENANT_ID, TOPIC_ASSIGNMENTS.DOC_ID, TOPIC_ASSIGNMENTS.TOPIC_ID, TOPIC_ASSIGNMENTS.ASSIGNED_BY,
                    TOPIC_ASSIGNMENTS.SIMILARITY, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION, TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID, TOPIC_ASSIGNMENTS.EMBEDDING_MODEL)
                .select(su.select(DSL.inline(tenant), DSL.function("sha256", byte[].class, DSL.function("convert_to", byte[].class, i.cast(String.class), DSL.inline("UTF8"))), DSL.inline(1L),
                        DSL.when(projection, DSL.inline("projection")).otherwise(DSL.inline("hdbscan")), DSL.inline(0.5d),
                        DSL.inline("docs__p41twin-").concat(i.mod(COLLECTIONS).cast(String.class)),
                        DSL.inline(FIRST_ID).plus(i.mod(COLLECTIONS).cast(Long.class)), DSL.inline(M384))
                    .from(series))
                .execute();
            return null;
        });
        analyze();
    }

    /**
     * VACUUM then ANALYZE: an index-only scan costs its heap fetches, and the rows seeded a moment ago are on pages the visibility map has not marked all-visible, so
     * without the VACUUM the planner prices the twin like the name index and keeps the bitmap scan (measured here). A table that has seen autovacuum is in the VACUUMed state.
     */
    private void analyze() throws Exception {
        try (java.sql.Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.vacuumTable(su, "nexus", "topic_assignments");
            PgContainerHelper.analyzeTable(su, TOPIC_ASSIGNMENTS);
        }
    }

    private String plan(String tenant) {
        return new TenantScope(svcDs).withTenant(tenant, ctx -> {
            dev.nexus.service.db.PgSession.disableJit(ctx);
            return PgContainerHelper.explainPlan(ctx, TaxonomyRepository.projectionCountsQuery(ctx, tenant, CollectionKey.of(() -> true)));
        });
    }

    @Test
    void theProjectionCountsByIdRead_isAnIndexOnlyScanOnTheTwin_notAScanOfTheTable() throws Exception {
        String tenant = newTenant("tabysrc");
        try {
            seed(tenant);
            String before = plan(tenant);
            log.info("event=projection_counts_plan_pin shape=without_twin\n{}", before);
            assertThat(before).as("control: with no twin the plan cannot use it:%n%s", before).doesNotContain(TWIN);

            var pass = new IdUniqueIndexPass(new AdminConnection(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS), new BootWorkRegistry(Clock.systemUTC()), () -> true);
            pass.runOnce();
            boolean built = asSuperuser(su -> dev.nexus.service.PgCatalogProbes.indexExists(su, "nexus", TWIN));
            assertThat(built).as("non-vacuity: the pass built the twin").isTrue();
            analyze();

            String after = plan(tenant);
            log.info("event=projection_counts_plan_pin shape=with_twin\n{}", after);
            assertThat(after).as("the id-key read is an index-only scan on the twin:%n%s", after)
                .contains("Index Only Scan using " + TWIN + " on topic_assignments");
            assertThat(after).as("and reads no heap scan of the table:%n%s", after).doesNotContain("Seq Scan on topic_assignments");
        } finally {
            asSuperuser(su -> {
                su.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
                return su.deleteFrom(TOPIC_ASSIGNMENTS).where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(tenant)).execute();
            });
        }
    }

    /**
     * The endpoint's reader is the statement this test explains (F1, nexus-p2m1x.35 review). A static method cannot be intercepted, and a behavioural pin would need the
     * whole endpoint, so this is a source-level pin on the one call: {@code getProjectionCountsByCollection} must read through {@code projectionCountsQuery} with {@code ck()}.
     */
    @Test
    void theProjectionCountsReader_goesThroughTheStatementThisPlanExplains() throws Exception {
        String src = java.nio.file.Files.readString(java.nio.file.Path.of("src/main/java/dev/nexus/service/db/TaxonomyRepository.java"));
        int at = src.indexOf("public List<Map<String, Object>> getProjectionCountsByCollection(String tenant)");
        assertThat(at).as("the reader exists").isGreaterThanOrEqualTo(0);
        int end = src.indexOf("\n    }\n", at);
        assertThat(end).as("the reader's body closes").isGreaterThan(at);
        assertThat(src.substring(at, end)).as("the reader calls the statement the plan explains, with the id key")
            .contains("projectionCountsQuery(ctx, tenant, ck())");
    }
}
