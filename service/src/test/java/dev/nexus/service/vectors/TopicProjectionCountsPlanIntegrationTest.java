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
 * name index {@code idx_ta_tenant_by_source (tenant_id, assigned_by, source_collection)} goes with the name column at P4.1 step 2.
 *
 * <p><b>The baseline is production after step 2 without the twin</b>: every Spec of {@link IdUniqueIndexPass} built but the twin
 * {@code idx_ta_tenant_by_source_id}, so the foreign key's index {@code idx_ta_tenant_source_collection_id} (which gate 3 requires) is there, and the name
 * index gone. Its plan is what the test pins, and it is a seq scan, not a bitmap scan on the foreign key's index: that index leads with tenant_id, and a table
 * that one tenant holds (here, and the cloud's: one tenant) gives it no selectivity, so the planner reads the table (tamsin, 324k rows: 26.4 ms, against 5.4 ms
 * for the index-only scan on the twin). The 12.0 ms bitmap scan she measured is the pre-step-2 shape, where the name index still stands and serves the
 * (tenant_id, assigned_by) prefix; a baseline with the name index present measures that, not this. With several comparable tenants the planner would take the
 * foreign key's index by a bitmap scan; the twin is an index-only scan either way.
 *
 * <p>The reader reads the id key today, once gate 3 holds ({@code CollectionKey.of}); this test pins that form with gate 3 true, which is the form it keeps after
 * step 2. The plan is read as the engine reads it: the service role under row-level security, the tenant bound.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TopicProjectionCountsPlanIntegrationTest extends PciIdIndexSupport {

    private static final Logger log = LoggerFactory.getLogger(TopicProjectionCountsPlanIntegrationTest.class);
    private static final String TWIN = "idx_ta_tenant_by_source_id";
    private static final String NAME_INDEX = "idx_ta_tenant_by_source";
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

    private static final String FK_INDEX = "idx_ta_tenant_source_collection_id";
    private static final java.util.regex.Pattern TOP_COST = java.util.regex.Pattern.compile("cost=[0-9.]+\\.\\.([0-9.]+)");

    private boolean indexExists(String index) throws Exception {
        return asSuperuser(su -> dev.nexus.service.PgCatalogProbes.indexExists(su, "nexus", index));
    }

    /** The planner's total cost of the plan's top node. */
    private static double totalCost(String plan) {
        var m = TOP_COST.matcher(plan);
        assertThat(m.find()).as("the plan has a cost:%n%s", plan).isTrue();
        return Double.parseDouble(m.group(1));
    }

    @Test
    void theProjectionCountsByIdRead_isAnIndexOnlyScanOnTheTwin_andWithoutItAScanOfTheTable() throws Exception {
        String tenant = newTenant("tabysrc");
        try {
            seed(tenant);
            // production after gate 3 and P4.1 step 2, without the twin: every Spec of the pass is there, the foreign key's index among them, the name index gone with its
            // column (idx_ta_tenant_by_source, which the id-key read would otherwise still use by its (tenant_id, assigned_by) prefix), the twin not
            var pass = new IdUniqueIndexPass(new AdminConnection(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS), new BootWorkRegistry(Clock.systemUTC()), () -> true);
            pass.runOnce();
            asSuperuser(su -> {
                su.set(DSL.name("search_path"), DSL.inline("nexus")).execute();   // jOOQ renders an index name without its schema
                su.dropIndexIfExists(DSL.name(TWIN)).execute();
                su.dropIndex(DSL.name(NAME_INDEX)).execute();
                return null;
            });
            assertThat(indexExists(FK_INDEX)).as("premise: the foreign key's index is there").isTrue();
            assertThat(indexExists(TWIN)).as("premise: the twin is not").isFalse();
            assertThat(indexExists(NAME_INDEX)).as("premise: nor is the name index").isFalse();
            analyze();

            String before = plan(tenant);
            log.info("event=projection_counts_plan_pin shape=without_twin total_cost={}\n{}", totalCost(before), before);
            assertThat(before).as("the baseline, with the foreign key's index there and the name index gone, reads the table: the tenant holds every row:%n%s", before)
                .contains("Seq Scan on topic_assignments").doesNotContain(TWIN).doesNotContain("Index Only Scan");

            pass.runOnce();
            assertThat(indexExists(TWIN)).as("non-vacuity: the pass built the twin").isTrue();
            analyze();

            String after = plan(tenant);
            log.info("event=projection_counts_plan_pin shape=with_twin total_cost={}\n{}", totalCost(after), after);
            assertThat(after).as("the id-key read is an index-only scan on the twin:%n%s", after)
                .contains("Index Only Scan using " + TWIN + " on topic_assignments");
            assertThat(after).as("and reads no heap scan of the table:%n%s", after).doesNotContain("Seq Scan on topic_assignments").doesNotContain("Bitmap Heap Scan");
            log.info("event=projection_counts_plan_cost_ratio without_twin={} with_twin={} ratio={}", totalCost(before), totalCost(after), totalCost(before) / totalCost(after));
            assertThat(totalCost(after)).as("the twin is cheaper than the foreign key's index, by the planner's own cost").isLessThan(totalCost(before));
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
