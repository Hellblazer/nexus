// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.TenantScope;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-lyfv5: every pooled backend is terminated, and the next read and the next write through
 * {@link TenantScope} still succeed.
 *
 * <p>The failure needs HikariCP to hand out a dead connection without validating it, which it does for one
 * returned within {@code aliveBypassWindowMs} (500 ms by default). The pool here is built with that window
 * widened to ten minutes, so the dead connections are handed out unvalidated however slow the machine is.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TenantScopeTerminatedBackendIntegrationTest {

    private static final String BYPASS_PROPERTY = "com.zaxxer.hikari.aliveBypassWindowMs";
    private static final String TENANT = "lyfv5-stale";
    private static final String PROJECT = "stale-connection";
    private static final OffsetDateTime WRITTEN = OffsetDateTime.of(2026, 1, 1, 0, 0, 0, 0, ZoneOffset.UTC);
    private static final int POOL = 4;

    PostgreSQLContainer<?> pg;
    HikariDataSource ds;
    TenantScope scope;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(POOL);
        cfg.setMinimumIdle(POOL);
        cfg.setAutoCommit(true);
        // The window is read once, as the pool is built.
        String previous = System.getProperty(BYPASS_PROPERTY);
        System.setProperty(BYPASS_PROPERTY, "600000");
        try {
            ds = new HikariDataSource(cfg);
        } finally {
            if (previous == null) {
                System.clearProperty(BYPASS_PROPERTY);
            } else {
                System.setProperty(BYPASS_PROPERTY, previous);
            }
        }
        scope = new TenantScope(ds);
        scope.withTenant(TENANT, ctx -> insert(ctx, "seed"));
    }

    @AfterAll
    void stopAll() {
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    @Test
    void aReadAfterEveryBackendIsTerminatedSucceeds() throws Exception {
        terminateEveryPooledBackend();

        int seeded = scope.withTenant(TENANT,
            ctx -> ctx.fetchCount(MEMORY, MEMORY.PROJECT.eq(PROJECT).and(MEMORY.TITLE.eq("seed"))));

        assertThat(seeded).isEqualTo(1);
    }

    @Test
    void aWriteAfterEveryBackendIsTerminatedIsAppliedOnce() throws Exception {
        terminateEveryPooledBackend();
        var runs = new AtomicInteger();

        int inserted = scope.withTenant(TENANT, ctx -> {
            runs.incrementAndGet();
            return insert(ctx, "written-after-termination");
        });

        assertThat(inserted).isEqualTo(1);
        assertThat(runs).hasValue(1);
        try (Connection su = pg.createConnection("")) {
            assertThat(DSL.using(su, SQLDialect.POSTGRES).fetchCount(MEMORY,
                    MEMORY.TENANT_ID.eq(TENANT).and(MEMORY.TITLE.eq("written-after-termination"))))
                .isEqualTo(1);
        }
    }

    private static int insert(DSLContext ctx, String title) {
        return ctx.insertInto(MEMORY)
            .set(MEMORY.TENANT_ID, TENANT)
            .set(MEMORY.PROJECT, PROJECT)
            .set(MEMORY.TITLE, title)
            .set(MEMORY.CONTENT, "once")
            .set(MEMORY.TAGS, "")
            .set(MEMORY.TIMESTAMP, WRITTEN)
            .set(MEMORY.ACCESS_COUNT, 0)
            .execute();
    }

    /**
     * Open every pooled connection, return them all, then end their backends from a superuser session and
     * wait for each to be gone. The pool still holds the dead connections when this returns.
     */
    private void terminateEveryPooledBackend() throws Exception {
        List<Integer> pids = new ArrayList<>();
        List<Connection> held = new ArrayList<>();
        try {
            for (int i = 0; i < POOL; i++) {
                Connection c = ds.getConnection();
                held.add(c);
                pids.add(DSL.using(c, SQLDialect.POSTGRES)
                    .select(DSL.function("pg_backend_pid", Integer.class)).fetchSingle().value1());
            }
        } finally {
            for (Connection c : held) {
                c.close();
            }
        }
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            for (Integer pid : pids) {
                assertThat(dsl.select(DSL.function("pg_terminate_backend", Boolean.class,
                        DSL.val(pid), DSL.val(5_000L))).fetchSingle().value1())
                    .as("backend %d is gone", pid).isTrue();
            }
        }
        assertThat(ds.getHikariPoolMXBean().getTotalConnections())
            .as("the pool has not noticed: it still holds the dead connections").isEqualTo(POOL);
    }
}
