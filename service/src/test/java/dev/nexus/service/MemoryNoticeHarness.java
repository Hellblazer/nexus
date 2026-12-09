// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.MemoryImports;
import dev.nexus.service.db.MemoryNotices;
import dev.nexus.service.db.MemoryRepository;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.db.TupleRepository;
import dev.nexus.service.tuples.TemplateRegistry;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;
import java.util.function.BiConsumer;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static dev.nexus.service.jooq.nexus.Tables.TUPLES;

/**
 * RDR-264 Step 4 fixture: a real PostgreSQL, the real {@link TupleRepository} over the shipped templates, and a
 * {@link MemoryNotices} poster whose {@link MemoryNotices.Probe} the test steers. Each test takes a tenant of its own
 * ({@link #tenant()}), so a test sees only its own notices and a cap test starts from an empty subspace. The log
 * lines of the poster are captured for the test to count.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
abstract class MemoryNoticeHarness {

    static final ObjectMapper MAPPER = new ObjectMapper();
    static final DateTimeFormatter TS = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'").withZone(ZoneOffset.UTC);

    /** One notice as the subspace holds it. */
    record Notice(String id, String project, String op, String title, String ts, boolean titleOmitted,
                  OffsetDateTime createdAt, OffsetDateTime expiresAt, JsonNode body) {
    }

    /** The probe the poster runs: a test sets {@link #before} to force a failure, or collects the signals. */
    static final class RecordingProbe implements MemoryNotices.Probe {
        volatile BiConsumer<DSLContext, MemoryNotices.Change> before;
        volatile java.util.function.Consumer<String> afterCap;
        volatile BiConsumer<String, String> onSignal;
        final List<String> signals = Collections.synchronizedList(new ArrayList<>());
        final List<MemoryNotices.Change> attempts = Collections.synchronizedList(new ArrayList<>());

        @Override
        public void beforeInsert(DSLContext ctx, MemoryNotices.Change change) {
            attempts.add(change);
            if (before != null) {
                before.accept(ctx, change);
            }
        }

        @Override
        public void afterCapRefusal(String subspace) {
            if (afterCap != null) {
                afterCap.accept(subspace);
            }
        }

        @Override
        public void onSignal(String tenant, String subspace) {
            signals.add(tenant + "|" + subspace);
            if (onSignal != null) {
                onSignal.accept(tenant, subspace);
            }
        }

        void reset() {
            before = null;
            afterCap = null;
            onSignal = null;
            signals.clear();
            attempts.clear();
        }
    }

    protected PostgreSQLContainer<?> pg;
    protected HikariDataSource ds;
    protected TenantScope scope;
    protected TemplateRegistry registry;
    protected TupleRepository tuples;
    protected MemoryNotices notices;
    protected MemoryRepository repo;
    protected MemoryImports imports;
    protected final RecordingProbe probe = new RecordingProbe();
    private ListAppender<ILoggingEvent> appender;

    /** The template registry the engine under test boots with; a cap test lowers {@code max_live_rows}. */
    protected TemplateRegistry registry() throws Exception {
        return TemplateRegistry.loadAtBoot(null, null, NexusService.SWEEP_INTERVAL_HOURS * 3600L);
    }

    @BeforeAll
    void startHarness() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(12);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        scope = new TenantScope(ds);
        registry = registry();
        tuples = TupleRepository.fromEnv(scope, registry);
        notices = new MemoryNotices(() -> tuples, probe);
        repo = new MemoryRepository(scope, notices);
        imports = new MemoryImports(scope, notices);
        var logger = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(MemoryNotices.class);
        logger.setLevel(Level.ALL);
        appender = new ListAppender<>();
        appender.start();
        logger.addAppender(appender);
    }

    @AfterAll
    void stopHarness() {
        if (tuples != null) tuples.shutdown();
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void clearProbe() {
        probe.reset();
        appender.list.clear();
    }

    // ── helpers ──────────────────────────────────────────────────────────────

    static String tenant() {
        return "nt-" + UUID.randomUUID().toString().substring(0, 12);
    }

    static String title(String stem) {
        return stem + "-" + UUID.randomUUID().toString().substring(0, 8);
    }

    /** The captured poster log lines that carry {@code event}, as formatted messages. */
    List<String> logLines(String event) {
        List<String> out = new ArrayList<>();
        for (ILoggingEvent e : new ArrayList<>(appender.list)) {
            String m = e.getFormattedMessage();
            if (m.contains("event=" + event)) {
                out.add(m);
            }
        }
        return out;
    }

    /** The notices of {@code project} in {@code tenant}, oldest first by (created_at, id). */
    List<Notice> notices(String tenant, String project) {
        return scope.withTenant(tenant, ctx -> ctx
            .select(TUPLES.ID, TUPLES.BODY, TUPLES.CREATED_AT, TUPLES.EXPIRES_AT)
            .from(TUPLES).where(TUPLES.TENANT_ID.eq(tenant)).and(TUPLES.SUBSPACE.eq("notice/memory/" + project))
            .orderBy(TUPLES.CREATED_AT, TUPLES.ID).fetch().map(r -> {
                try {
                    JsonNode b = MAPPER.readTree(r.get(TUPLES.BODY));
                    return new Notice(HexFormat.of().formatHex(r.get(TUPLES.ID)), b.get("project").asText(),
                        b.get("op").asText(), b.get("title").isNull() ? null : b.get("title").asText(),
                        b.get("ts").isNull() ? null : b.get("ts").asText(),
                        b.has("title_omitted") && b.get("title_omitted").asBoolean(),
                        r.get(TUPLES.CREATED_AT), r.get(TUPLES.EXPIRES_AT), b);
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            }));
    }

    /** The notices of one title (reconcile notices have none), as (op, ts) pairs in order. */
    List<Notice> noticesOf(String tenant, String project, String title) {
        return notices(tenant, project).stream().filter(n -> title.equals(n.title())).toList();
    }

    /** The stored {@code timestamp} of a row, as the notice would render it. */
    String rowTs(String tenant, String project, String title) {
        OffsetDateTime t = scope.withTenant(tenant, ctx -> ctx.select(MEMORY.TIMESTAMP).from(MEMORY)
            .where(MEMORY.TENANT_ID.eq(tenant)).and(MEMORY.PROJECT.eq(project)).and(MEMORY.TITLE.eq(title))
            .fetchOne(MEMORY.TIMESTAMP));
        return t == null ? null : TS.format(t);
    }

    long liveNotices(String tenant, String project) {
        return notices(tenant, project).size();
    }

    /** The server's {@code lock_timeout} on the transaction's connection. */
    static String lockTimeout(DSLContext ctx) {
        return ctx.select(DSL.function("current_setting", String.class, DSL.val("lock_timeout"))).fetchOne(0, String.class);
    }
}
