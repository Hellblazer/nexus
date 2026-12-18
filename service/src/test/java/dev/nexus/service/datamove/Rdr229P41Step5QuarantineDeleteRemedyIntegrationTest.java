// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS;
import static dev.nexus.service.jooq.nexus.Tables.GC_QUARANTINE_ORPHANS_BOUNDED;
import static dev.nexus.service.jooq.nexus.Tables.REAPER_QUARANTINE_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.TenantScope;
import org.jooq.exception.DataAccessException;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

/**
 * RDR-229 P4.G (nexus-p2m1x.39 round 5, T1): on the store the RDR-229 P4.1 name-column drop has left, the delete the first refusal names for a row that holds no chunks works. The squatter is
 * refused by the move, deleted with the real {@code CatalogRepository#deleteCollectionById} on a gate-3-held repository (the route's call), and the same move then registers a fresh quarantine sibling under the name and moves the orphan into it.
 * A bystander collection's chunk is untouched. Its own class because {@link Rdr229P41Step5NameLookupQuarantineIntegrationTest} drops the manifest chunk foreign key the delete verb defers.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5QuarantineDeleteRemedyIntegrationTest {

    private static final String TENANT = "s5nl-qd";
    private static final String TS = "2026-12-18T00:00:00Z";
    private static final int DIM = 768;

    private Step5NameLookupEnv env;
    private String model;
    private int worlds;

    @BeforeAll
    void start() throws Exception {
        env = Step5NameLookupEnv.start();
        env.partitions(TENANT);
        env.tenant(TENANT);
        model = env.model(DIM);
    }

    @AfterAll
    void stop() throws Exception {
        if (env != null) env.close();
    }

    @ParameterizedTest(name = "{0}: refused by a chunkless live squatter, goes through once the squatter is deleted")
    @ValueSource(strings = {"gc_quarantine_orphans", "gc_quarantine_orphans_bounded", "reaper_quarantine_chunks"})
    void aMove_refusedByAChunklessSquatter_goesThroughOnceTheSquatterIsDeleted(String fn) {
        int n = ++worlds;
        String label = "qd-lab-" + n;
        String sibling = "quarantine-" + label;
        long base = 9_700_000L + n * 100L;
        long origin = base + 1;
        long squatter = base + 2;
        long bystander = base + 3;
        env.row(TENANT, origin, label, model, "o-live-" + n, null);
        env.row(TENANT, squatter, sibling, model, "o-squat-" + n, null, "live");
        env.row(TENANT, bystander, "qd-by-" + n, model, "o-by-" + n, null, "live");
        byte[] orphan = Step5NameLookupEnv.chash("p4g-qd-" + fn + "-" + n);
        env.chunk(TENANT, origin, model, DIM, orphan, 0.1f, 90, "{}");
        byte[] byHash = Step5NameLookupEnv.chash("p4g-qd-by-" + n);
        env.chunk(TENANT, bystander, model, DIM, byHash, 0.1f, 90, "{}");

        assertThatThrownBy(() -> move(fn, label, sibling)).as("%s refuses while the squatter bears the name", fn)
            .satisfies(t -> assertThat(t instanceof DataAccessException e ? e.sqlState() : null).isEqualTo("22023"))
            .hasMessageContaining("is not a quarantine collection");
        assertThat(env.holds(TENANT, origin, orphan)).as("the refusal moved nothing").isTrue();

        var cfg = new HikariConfig();
        cfg.setJdbcUrl(env.pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(2);
        cfg.setAutoCommit(true);
        try (var svc = new HikariDataSource(cfg)) {
            // The remedy the message names, the real verb, on the route's path: a repository whose gate 3 holds (production's shape after the latch, not Gate3.never()) deleting the row by id with
            // keepQuarantine false, as CollectionDeleteRoute does (round 7, R5).
            new CatalogRepository(new TenantScope(svc), () -> true, RenameGuard.open()).deleteCollectionById(TENANT, sibling, squatter, false);
        }
        assertThat(env.ctx.fetchCount(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(squatter))))
            .as("the squatter's registry row is gone").isZero();

        move(fn, label, sibling);

        Long fresh = env.liveId(TENANT, sibling);
        assertThat(fresh).as("the move registered a fresh sibling under the name").isNotNull().isNotEqualTo(squatter);
        assertThat(env.holds(TENANT, fresh, orphan)).as("%s: the orphan is in the fresh sibling", fn).isTrue();
        assertThat(env.holds(TENANT, origin, orphan)).as("%s: and out of the origin", fn).isFalse();
        assertThat(env.holds(TENANT, bystander, byHash)).as("%s: the bystander is untouched", fn).isTrue();
    }

    private void move(String fn, String label, String sibling) {
        switch (fn) {
            case "gc_quarantine_orphans" -> env.ctx.selectFrom(GC_QUARANTINE_ORPHANS.call(DIM, TENANT, label, sibling, TS, 20)).fetch();
            case "gc_quarantine_orphans_bounded" -> env.ctx.selectFrom(GC_QUARANTINE_ORPHANS_BOUNDED.call(DIM, TENANT, label, sibling, TS, 20, 100)).fetch();
            default -> env.ctx.selectFrom(REAPER_QUARANTINE_CHUNKS.call(TENANT, label, sibling, TS, 100, null, 1.0, 0, false)).fetch();
        }
    }
}
