// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.LeafRequiredSet;
import dev.nexus.service.vectors.PciCatalog;
import dev.nexus.service.vectors.PciIndexSet;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.SearchPartitionSettings;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;

/**
 * RDR-270 Phase 1 Step 2 (nexus-w47y6.13): the substrate the partition's engine tests share. A real PostgreSQL, a tenant of small
 * collections, a {@link PgVectorRepository} over a {@link SlowStatementDataSource} (so a statement can be made to run past its bound
 * for real and the {@code statement_timeout} each statement carries is recorded), a stub per-collection index set that holds the
 * required-set snapshot the way the sweep's read half will, and a capture of the engine's log lines.
 *
 * <p>The router threshold T is {@link #T} rows. {@code P0..P7} hold {@link #SMALL} rows each (at most T alone, over T together),
 * {@code L0..L2} hold {@link #LARGE} rows each (each over T alone), {@code Q} is a small collection set to {@code quarantine}.
 *
 * <p>The log vocabulary the tests read is pinned here, in one place, for Step 3 to produce (RDR Technical Design):
 * <ul>
 *   <li>{@code event=search_partition_decision outcome=<word> start_ms=<epoch ms> elapsed_ms=<ms> collections=<N>}, one per trigger
 *       search, in a {@code finally} (nexus-w47y6.7);</li>
 *   <li>{@code event=search_partitioned p=<P> l=<L> o=<O> arms=<N>}, one per partitioned search;</li>
 *   <li>{@code event=search_partition_arm collection=<name> exact=<bool> walked_wide=<bool>}, one per arm (the arm's phases).</li>
 * </ul>
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
abstract class PartitionSearchFixture {

    static final String TOKEN = "tok-rdr270-0123456789abcdef000000";
    static final String TENANT = "rdr270part";
    static final String QUERY = "rdr270 partition query";
    static final String MODEL = "minilm-l6-v2-384";

    /** The router threshold the fixture pins: a selection of more than this many rows walks. */
    static final int T = 20;
    static final int SMALL = 12;
    static final int LARGE = 30;
    /** The fixed clock reading every snapshot and anchor the tests build carries (the stub never ages them). */
    static final Instant NOW = Instant.parse("2026-12-16T00:00:00Z");

    /**
     * The SQL of an arm's own search statement: it names the per-model search table, and it is not an {@code EXPLAIN} of it. The plan
     * check ({@code PciPlanCheck.sample}) runs {@code EXPLAIN} on the arm's connection, and that statement names the same table, so a
     * hook that matched on the name alone would be spent on the first plan check of an index and the arm's own statement would escape
     * it: the test would then depend on which test of the class touched an index first.
     */
    static boolean isArmStatement(String sql) {
        return sql.contains("plain_search_384") && !sql.stripLeading().regionMatches(true, 0, "explain", 0, "explain".length());
    }

    static String col(String tag) {
        return "knowledge__rdr270-" + tag + "__" + MODEL + "__v1";
    }

    /** P0..P7. */
    static final List<String> P = new ArrayList<>();
    /** L0..L2. */
    static final List<String> L = new ArrayList<>();
    static final String Q = col("q");

    static {
        for (int i = 0; i < 8; i++) P.add(col("p" + i));
        for (int i = 0; i < 3; i++) L.add(col("l" + i));
    }

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    SlowStatementDataSource slow;
    TenantScope scope;
    PgVectorRepository repo;
    PgVectorRepositoryContractTest.FakeEmbedder embedder;
    final StubPci pci = new StubPci();
    final Map<String, Long> ids = new LinkedHashMap<>();
    private int nextSlot;
    private ListAppender<ILoggingEvent> appender;
    private Level savedLevel;

    /** The per-collection index set of a test: validity and anchors by registry id, and the leaf's snapshot as the read half would serve it. */
    static final class StubPci implements PciIndexSet {
        final Set<Long> valid = ConcurrentHashMap.newKeySet();
        final Map<Long, PciCatalog.Anchor> anchors = new ConcurrentHashMap<>();
        /** The build the anchor of a valid index records (nexus-w47y6.19's gate reads it); an index not named here is a 16/200 build. */
        final Map<Long, PciCatalog.BuildParams> builds = new ConcurrentHashMap<>();
        /** Valid indexes whose anchor records no build: a legacy index. */
        final Set<Long> unrecorded = ConcurrentHashMap.newKeySet();
        volatile Optional<LeafRequiredSet> snapshot = Optional.empty();

        void reset() {
            valid.clear();
            anchors.clear();
            builds.clear();
            unrecorded.clear();
            snapshot = Optional.empty();
        }

        @Override public boolean hasValidIndex(String model, String tenant, String collection) {
            return false;
        }

        @Override public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
            return valid.contains(collectionId);
        }

        @Override public Optional<PciCatalog.Anchor> anchorById(String model, String tenant, long collectionId) {
            PciCatalog.Anchor anchor = anchors.get(collectionId);
            if (!valid.contains(collectionId)) {
                return Optional.ofNullable(anchor);
            }
            if (anchor == null) {
                anchor = new PciCatalog.Anchor(NOW, 0, 0, PciCatalog.ORIGIN_BUILT);
            }
            return Optional.of(anchor.withBuildParams(unrecorded.contains(collectionId) ? null
                : builds.getOrDefault(collectionId, new PciCatalog.BuildParams(16, 200))));
        }

        @Override public Optional<LeafRequiredSet> requiredSet(String model, String tenant) {
            return snapshot;
        }
    }

    @BeforeAll
    void startFixture() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.seedServiceToken(DSL.using(su, SQLDialect.POSTGRES), TOKEN, TENANT, "rdr270");
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(12);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);
        slow = new SlowStatementDataSource(svcDs);
        embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        embedder.register(QUERY, 1f, 0f);
        scope = new TenantScope(slow.dataSource());
        repo = new PgVectorRepository(scope, embedder, embedder, pci);
        for (String c : P) seed(c, SMALL);
        for (String c : L) seed(c, LARGE);
        seed(Q, SMALL);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "quarantine")
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(Q)).execute();
        }
    }

    @AfterAll
    void stopFixture() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    @BeforeEach
    void resetFixture() {
        pci.reset();
        slow.reset();
        PgSession.overrideSearchExactMaxRowsForTests(T);
        PgVectorRepository.resetSearchBoundMsForTests();
        SearchPartitionSettings.resetForTests();
        // The engine's default is on (nexus-w47y6.19); a partition test pins it on anyway so the test does not follow the default,
        // and a test of the off route overrides it back to false.
        SearchPartitionSettings.overrideEnabledForTests(true);
        repo.overrideFanoutBudgetMsForTests(0);
        scope.replaceFanoutArmGateForTests(5);
        var root = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        // DEBUG, so a per-arm line logged at either level is captured.
        var engine = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger("dev.nexus.service.vectors");
        savedLevel = engine.getLevel();
        engine.setLevel(Level.DEBUG);
        appender = new ListAppender<>();
        appender.start();
        root.addAppender(appender);
    }

    @AfterEach
    void unpinFixture() {
        var root = (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        root.detachAppender(appender);
        ((ch.qos.logback.classic.Logger) LoggerFactory.getLogger("dev.nexus.service.vectors")).setLevel(savedLevel);
        slow.reset();
        PgSession.resetSearchExactMaxRowsForTests();
        PgVectorRepository.resetSearchBoundMsForTests();
        SearchPartitionSettings.resetForTests();
        repo.overrideFanoutBudgetMsForTests(0);
        scope.replaceFanoutArmGateForTests(5);
    }

    // ---- seeding --------------------------------------------------------------------------------------------------

    /** Registers {@code name} under the tenant and seeds {@code rows} owned rows at distinct angles; records its registry id. */
    void seed(String name, int rows) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            PgContainerHelper.insertCollection(DSL.using(su, SQLDialect.POSTGRES), TENANT, name);
            ids.put(name, DSL.using(su, SQLDialect.POSTGRES).select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(name))
                .fetchOne(0, Long.class));
        }
        int base = nextSlot++ * 40;
        List<String> chashes = new ArrayList<>();
        List<String> texts = new ArrayList<>();
        List<Map<String, Object>> metas = new ArrayList<>();
        for (int i = 0; i < rows; i++) {
            double theta = (base + i) * 0.003;
            String text = TENANT + "|" + name + "|" + i;
            embedder.register(text, (float) Math.cos(theta), (float) Math.sin(theta));
            chashes.add(chash(text));
            texts.add(text);
            metas.add(Map.of());
        }
        repo.upsertChunks(TENANT, name, chashes, texts, metas);
        scope.withTenant(TENANT, ctx -> {
            PgContainerHelper.ownChunks(ctx, TENANT, name, chashes.toArray(new String[0]));
            return null;
        });
    }

    static String chash(String text) {
        try {
            var md = java.security.MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(md.digest(text.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    // ---- the per-collection index set --------------------------------------------------------------------------------

    long id(String name) {
        return ids.get(name);
    }

    /** Every named collection has a valid index and is in the leaf's snapshot (cap 16): the gate is open for any selection of them. */
    void open(List<String> names) {
        open(names, 16);
    }

    /** As {@link #open(List)} with the leaf's cap {@code cap} (the per-leaf maximum is 1000, {@code PgSession.java:883}). */
    void open(List<String> names, int cap) {
        Set<Long> set = new HashSet<>();
        for (String n : names) {
            pci.valid.add(id(n));
            set.add(id(n));
        }
        pci.snapshot = Optional.of(new LeafRequiredSet(set, set.size(), cap, NOW));
    }

    // ---- searching and reading the log ------------------------------------------------------------------------------

    List<Map<String, Object>> search(List<String> names) {
        return repo.searchWithTokens(TENANT, QUERY, names, 10, null, false).value();
    }

    List<String> lines(String eventPrefix) {
        return appender.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.startsWith(eventPrefix)).toList();
    }

    List<String> decisions() {
        return lines("event=search_partition_decision ");
    }

    List<String> partitioned() {
        return lines("event=search_partitioned ");
    }

    List<String> arms() {
        return lines("event=search_partition_arm ");
    }

    /** {@code key=value} pairs of a log line, in order. */
    static Map<String, String> kv(String line) {
        Map<String, String> out = new LinkedHashMap<>();
        for (String tok : line.split(" ")) {
            int eq = tok.indexOf('=');
            if (eq > 0) out.putIfAbsent(tok.substring(0, eq), tok.substring(eq + 1));
        }
        return out;
    }

    /** The arm line of {@code name}; fails if the search logged none for it. */
    Map<String, String> arm(String name) {
        return arms().stream().map(PartitionSearchFixture::kv).filter(m -> name.equals(m.get("collection"))).findFirst()
            .orElseThrow(() -> new AssertionError("no event=search_partition_arm line for " + name + " in " + arms()));
    }

    void clearLog() {
        appender.list.clear();
    }
}
