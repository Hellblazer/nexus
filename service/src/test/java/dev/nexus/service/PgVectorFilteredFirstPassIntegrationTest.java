// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.PciIndexSet;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.SearchFirstPassSettings;
import dev.nexus.service.vectors.SearchStatementTimeoutException;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.slf4j.LoggerFactory;
import org.testcontainers.containers.PostgreSQLContainer;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Predicate;
import java.util.stream.Collectors;
import java.util.stream.IntStream;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * nexus-qouqu.1.30 -- a filtered search walks the HNSW index's first pass before anything else.
 *
 * <p>The metadata filter is applied after the index returns a row. Under a rare filter the iterative walk goes on until
 * the page fills or the index is spent, and under an absent one it visits the whole index before the empty page is
 * repaired by a second, exact statement. With {@code hnsw.iterative_scan} off the index returns only the
 * {@code hnsw.ef_search} candidates it found first. A page they fill is the page the iterative walk would have served.
 * A short page is repaired at once: a collection of at most {@code NX_SEARCH_FILTERED_EXACT_MAX_ROWS} rows is ranked
 * exact, a larger one is walked again, iteratively.
 *
 * <p>Over several collections the first pass also takes the index whatever the planner would choose, but only for a filter
 * common enough that the forty candidates can be expected to hold two pages: the planner's row estimate for a metadata
 * filter is low, so it can rank a selection of tens of thousands of rows exact at several times the walk's cost. The
 * share is read from a sample of the leaf, which here is the whole leaf of 422 rows, so a page of five needs 106 of them.
 * A short page under a forced walk then runs the statement as it ran before, under the session's own planner settings; a
 * rarer filter takes the one-collection form under those settings, except that a first page already a quarter full, under
 * a filter the sample expects to fill within four passes, walks on without a count and is counted only if it stays short.
 * The tests of the forced walk use {@link #free}, a pool whose planner is not steered, where these few rows would be
 * ranked exact.
 *
 * <p>The collection is above the cardinality router's threshold and the ef floor is 40, so the first pass sees only the
 * forty rows nearest the query. A filter whose rows sit farther out tells the two walks apart: the iterative one fills
 * the page with no exact statement, the first pass does not.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class PgVectorFilteredFirstPassIntegrationTest {

    static final String TENANT = "qouqu130-first-pass";
    static final String OTHER = "qouqu130-other";
    static final String C = "knowledge__qouqu130-c__minilm-l6-v2-384__v1";
    static final String D = "knowledge__qouqu130-d__minilm-l6-v2-384__v1";
    /** Far from the query, and its nearest rows have no manifest owner: its unfiltered first pass holds none of it. */
    static final String E = "knowledge__qouqu130-e__minilm-l6-v2-384__v1";
    static final String QUERY = "qouqu130 filtered query";
    static final int ROWS = 300;
    /** Every physical row of C: {@link #ROWS} plus the ownerless one. */
    static final int C_ROWS = ROWS + 1;
    static final int ROUTER_MAX = 10;
    static final int EF_FLOOR = 40;
    static final int K = 5;
    static final String SECRET_DOC = "qouqu130-secret";

    PostgreSQLContainer<?> pg;
    HikariDataSource ds;
    SlowStatementDataSource slow;
    PgVectorRepository repo;
    /** As {@link #repo}, over a pool whose sessions leave every planner setting at its default. */
    PgVectorRepository free;
    HikariDataSource freeDs;
    SlowStatementDataSource freeSlow;
    /** As {@link #free}, over one connection, so what a search leaves on its session can be read back. */
    PgVectorRepository single;
    HikariDataSource singleDs;
    /** {@code enable_seqscan} as each ranking statement found it, in order. */
    private final List<String> seqscan = new ArrayList<>();
    final Map<String, Double> angleOf = new LinkedHashMap<>();
    final Map<String, Map<String, Object>> metaOf = new LinkedHashMap<>();
    final Map<String, String> collectionOf = new LinkedHashMap<>();
    /** Seeded with a matching filter value but no live manifest owner: never returned. */
    String orphan;
    /** A "far" row of C whose only owner is a sensitive document. */
    String secret;
    private final ListAppender<ILoggingEvent> logs = new ListAppender<>();

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(6);
        cfg.setAutoCommit(true);
        // As in PgVectorCardinalityRouterIntegrationTest: penalise every non-HNSW plan so the walk is what an
        // index-ordered statement takes. The exact routes re-enable what they need.
        cfg.addDataSourceProperty("options",
            "-c enable_seqscan=off -c enable_bitmapscan=off -c enable_sort=off");
        ds = new HikariDataSource(cfg);
        slow = new SlowStatementDataSource(ds);
        PgSession.overrideEfSearchFloorForTests(EF_FLOOR);
        var scope = new TenantScope(slow.dataSource());
        var embedder = new PgVectorRepositoryContractTest.FakeEmbedder(384);
        var indexed = new PciIndexSet() {
            @Override
            public boolean hasValidIndex(String model, String tenant, String collection) {
                return true;
            }

            @Override
            public boolean hasValidIdIndex(String model, String tenant, long collectionId) {
                return true;
            }
        };
        repo = new PgVectorRepository(scope, embedder, embedder, indexed);
        cfg.getDataSourceProperties().remove("options");
        freeDs = new HikariDataSource(cfg);
        freeSlow = new SlowStatementDataSource(freeDs);
        free = new PgVectorRepository(new TenantScope(freeSlow.dataSource()), embedder, embedder, indexed);
        cfg.setMaximumPoolSize(1);
        cfg.setConnectionTimeout(10_000);
        singleDs = new HikariDataSource(cfg);
        single = new PgVectorRepository(new TenantScope(singleDs), embedder, embedder, indexed);
        embedder.register(QUERY, 1f, 0f);
        try (Connection su = pg.createConnection("")) {
            var dsl = DSL.using(su, SQLDialect.POSTGRES);
            PgContainerHelper.insertCollection(dsl, TENANT, C);
            PgContainerHelper.insertCollection(dsl, TENANT, D);
            PgContainerHelper.insertCollection(dsl, TENANT, E);
            PgContainerHelper.insertCollection(dsl, OTHER, C);
        }
        // C: 300 rows fanned out from the query, nearest first. "near" = the first 30; "far" = rows 200..249, beyond
        // the first pass; "rare" = rows 2, 250 and 290; the rest "common".
        seed(scope, embedder, TENANT, C, "c", ROWS, 0.001, 0.005, i -> {
            if (i == 2 || i == 250 || i == 290) {
                return "rare";
            }
            if (i < 30) {
                return "near";
            }
            if (i >= 200 && i < 250) {
                return "far";
            }
            return "common";
        });
        seed(scope, embedder, TENANT, D, "d", 40, 1.2, 0.005, i -> i < 3 ? "far" : "common");
        // E: 60 ownerless rows, then 20 owned ones, all farther from the query than C's first rows.
        seedOwnerless(embedder, E, "e-dead", 60, 2.0, 0.0005, "common");
        seed(scope, embedder, TENANT, E, "e", 20, 2.2, 0.005, i -> "common");
        // Another tenant's collection of the same name, full of "rare" rows nearer than two of ours, but beyond the
        // rows the first pass reads.
        seed(scope, embedder, OTHER, C, "o", 60, 0.3, 0.0001, i -> "rare");
        orphan = seedOwnerless(embedder, C, "orphan", 1, 0.0, 0.0, "rare").get(0);
        secret = seedSecret(scope, embedder);
    }

    private void seed(TenantScope scope, PgVectorRepositoryContractTest.FakeEmbedder embedder, String tenant,
                      String collection, String prefix, int count, double from, double step,
                      java.util.function.IntFunction<String> cohortOf) {
        List<String> ids = new ArrayList<>(count);
        List<String> texts = new ArrayList<>(count);
        List<Map<String, Object>> metas = new ArrayList<>(count);
        for (int i = 0; i < count; i++) {
            double theta = from + i * step / 2;
            String text = tenant + "|" + collection + "|" + prefix + "-" + i;
            embedder.register(text, (float) Math.cos(theta), (float) Math.sin(theta));
            String chash = chash(text);
            Map<String, Object> meta = Map.of("cohort", cohortOf.apply(i), "rank", i);
            ids.add(chash);
            texts.add(text);
            metas.add(meta);
            if (tenant.equals(TENANT)) {
                angleOf.put(chash, theta);
                metaOf.put(chash, meta);
                collectionOf.put(chash, collection);
            }
        }
        repo.upsertChunks(tenant, collection, ids, texts, metas);
        scope.withTenant(tenant, ctx -> {
            PgContainerHelper.ownChunks(ctx, tenant, collection, ids.toArray(new String[0]));
            return null;
        });
    }

    private List<String> seedOwnerless(PgVectorRepositoryContractTest.FakeEmbedder embedder, String collection,
                                       String prefix, int count, double from, double step, String cohort) {
        List<String> ids = new ArrayList<>(count);
        List<String> texts = new ArrayList<>(count);
        List<Map<String, Object>> metas = new ArrayList<>(count);
        for (int i = 0; i < count; i++) {
            double theta = from + i * step / 2;
            String text = collection + "|" + prefix + "-" + i;
            embedder.register(text, (float) Math.cos(theta), (float) Math.sin(theta));
            ids.add(chash(text));
            texts.add(text);
            metas.add(Map.of("cohort", cohort, "rank", -1 - i));
        }
        repo.upsertChunks(TENANT, collection, ids, texts, metas);
        return ids;
    }

    /** One "far" row of C, nearer than the other far rows, owned only by a sensitive document. */
    private String seedSecret(TenantScope scope, PgVectorRepositoryContractTest.FakeEmbedder embedder) {
        String text = C + "|secret";
        double theta = 0.001 + 199 * 0.005 / 2;
        embedder.register(text, (float) Math.cos(theta), (float) Math.sin(theta));
        String chash = chash(text);
        Map<String, Object> meta = Map.of("cohort", "far", "rank", 199);
        repo.upsertChunks(TENANT, C, List.of(chash), List.of(text), List.of(meta));
        scope.withTenant(TENANT, ctx -> {
            CollectionIdSeeds.ownerDocument(ctx, TENANT, SECRET_DOC, C);
            CollectionIdSeeds.manifestRows(ctx, TENANT, SECRET_DOC, C, 0, chash);
            ctx.update(CATALOG_DOCUMENTS).set(CATALOG_DOCUMENTS.SENSITIVE, true)
                .where(CATALOG_DOCUMENTS.TENANT_ID.eq(TENANT)).and(CATALOG_DOCUMENTS.TUMBLER.eq(SECRET_DOC))
                .execute();
            return null;
        });
        angleOf.put(chash, theta);
        metaOf.put(chash, meta);
        collectionOf.put(chash, C);
        return chash;
    }

    private static String chash(String text) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                .digest(text.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    @BeforeEach
    void pin() {
        PgSession.overrideSearchExactMaxRowsForTests(ROUTER_MAX);
        slow.reset();
        freeSlow.reset();
        seqscan.clear();
        logs.list.clear();
        logs.start();
        ((Logger) LoggerFactory.getLogger(PgVectorRepository.class)).addAppender(logs);
    }

    @AfterEach
    void unpin() {
        ((Logger) LoggerFactory.getLogger(PgVectorRepository.class)).detachAppender(logs);
        PgSession.resetSearchExactMaxRowsForTests();
        PgSession.resetSearchFilteredExactMaxRowsForTests();
        PgVectorRepository.resetSearchBoundMsForTests();
        SearchFirstPassSettings.resetForTests();
        PgSession.resetScanBudgetForTests();
    }

    @AfterAll
    void stopAll() {
        PgSession.resetEfSearchFloorForTests();
        if (ds != null) {
            ds.close();
        }
        if (freeDs != null) {
            freeDs.close();
        }
        if (singleDs != null) {
            singleDs.close();
        }
        if (pg != null) {
            pg.stop();
        }
    }

    private record Counters(long exact, long hnsw, long fallback) {
        static Counters now() {
            return new Counters(PgVectorRepository.routedExactCount(), PgVectorRepository.routedHnswCount(),
                                PgVectorRepository.exactFallbackCount());
        }

        Counters since(Counters before) {
            return new Counters(exact - before.exact, hnsw - before.hnsw, fallback - before.fallback);
        }
    }

    /** The walk alone: no exact statement. */
    private static final Counters WALK = new Counters(0, 1, 0);
    /** The walk, then one exact statement. */
    private static final Counters WALK_THEN_EXACT = new Counters(0, 1, 1);

    private List<Map<String, Object>> search(List<String> collections, int k, Map<String, Object> where) {
        return repo.searchWithTokens(TENANT, QUERY, collections, k, where, false).value();
    }

    private static List<String> idsOf(List<Map<String, Object>> rows) {
        return rows.stream().map(r -> (String) r.get("id")).toList();
    }

    /** The exact top-k over the owned rows of {@code collections} that pass {@code filter}. */
    private List<String> bruteForce(List<String> collections, Predicate<Map<String, Object>> filter, int k) {
        return angleOf.keySet().stream()
            .filter(c -> collections.contains(collectionOf.get(c)) && filter.test(metaOf.get(c)))
            .sorted(Comparator.comparingDouble(c -> 1.0 - Math.cos(angleOf.get(c))))
            .limit(k).toList();
    }

    private static Predicate<Map<String, Object>> cohort(String name) {
        return m -> name.equals(m.get("cohort"));
    }

    /** The decisions logged for short first passes, in order. */
    private List<String> decisions() {
        return logs.list.stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.startsWith("event=search_first_pass_short "))
            .map(m -> m.replaceAll(".* decision=(\\S+).*", "$1")).toList();
    }

    @Test
    void aPageTheFirstPassFillsIsServedFromTheWalk() {
        Counters before = Counters.now();
        List<Map<String, Object>> rows = search(List.of(C), K, Map.of("cohort", "near"));

        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(decisions()).isEmpty();
        assertThat(idsOf(rows)).isEqualTo(bruteForce(List.of(C), cohort("near"), K));
    }

    @Test
    void aShortFirstPassOnASmallCollectionRanksExact() {
        Counters before = Counters.now();
        List<Map<String, Object>> rows = search(List.of(C), K, Map.of("cohort", "far"));

        assertThat(Counters.now().since(before)).as("the walk stopped after its first pass").isEqualTo(WALK_THEN_EXACT);
        assertThat(decisions()).containsExactly("exact");
        assertThat(idsOf(rows)).isEqualTo(bruteForce(List.of(C), cohort("far"), K));
        assertThat(rows.stream().map(r -> (Double) r.get("distance")).toList()).isSorted();
    }

    @Test
    void aRareFilterReturnsEveryQualifyingRowOfThisTenant() {
        Counters before = Counters.now();
        List<Map<String, Object>> rows = search(List.of(C), K, Map.of("cohort", "rare"));

        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(idsOf(rows)).isEqualTo(bruteForce(List.of(C), cohort("rare"), K)).hasSize(3);
        assertThat(idsOf(rows)).as("the ownerless row stays hidden").doesNotContain(orphan);
        assertThat(rows).allSatisfy(r -> assertThat(r.get("collection")).isEqualTo(C));
    }

    @Test
    void anAbsentFilterReturnsNothingAfterOneExactStatement() {
        Counters before = Counters.now();
        assertThat(search(List.of(C), K, Map.of("cohort", "absent"))).isEmpty();
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(decisions()).containsExactly("exact");
    }

    @Test
    void operatorFiltersTakeTheSameRoute() {
        Counters before = Counters.now();
        List<Map<String, Object>> in = search(List.of(C), K, Map.of("cohort", Map.of("$in", List.of("rare", "gone"))));
        assertThat(idsOf(in)).isEqualTo(bruteForce(List.of(C), cohort("rare"), K));
        List<Map<String, Object>> ne = search(List.of(C), K,
            Map.of("rank", Map.of("$gte", 298), "cohort", Map.of("$ne", "near")));
        assertThat(idsOf(ne)).isEqualTo(bruteForce(List.of(C),
            m -> (Integer) m.get("rank") >= 298 && !"near".equals(m.get("cohort")), K)).hasSize(2);
        assertThat(Counters.now().since(before)).isEqualTo(new Counters(0, 2, 2));
    }

    @Test
    void theExactStatementHonoursSensitivityExclude() {
        List<String> all = idsOf(repo.searchWithTokens(TENANT, QUERY, List.of(C), K, Map.of("cohort", "far"), false,
                                                       null, false).value());
        Counters before = Counters.now();
        List<String> excluded = idsOf(repo.searchWithTokens(TENANT, QUERY, List.of(C), K, Map.of("cohort", "far"),
                                                            false, null, true).value());

        assertThat(all).contains(secret);
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(excluded).doesNotContain(secret)
            .isEqualTo(bruteForce(List.of(C), m -> "far".equals(m.get("cohort")) && (Integer) m.get("rank") != 199, K));
    }

    @Test
    void theBoundCountsThisTenantsRowsAndIsInclusive() {
        PgSession.overrideSearchFilteredExactMaxRowsForTests(C_ROWS + 1);   // C also holds the secret row
        Counters before = Counters.now();
        search(List.of(C), K, Map.of("cohort", "far"));
        assertThat(decisions()).as("as many rows as the bound: exact, whatever another tenant holds")
            .containsExactly("exact");
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);

        logs.list.clear();
        PgSession.overrideSearchFilteredExactMaxRowsForTests(C_ROWS);
        before = Counters.now();
        List<Map<String, Object>> rows = search(List.of(C), K, Map.of("cohort", "far"));
        assertThat(decisions()).as("one row over the bound").containsExactly("rewalk");
        assertThat(Counters.now().since(before)).as("the second walk is iterative again and fills the page")
            .isEqualTo(WALK);
        assertThat(idsOf(rows)).isEqualTo(bruteForce(List.of(C), cohort("far"), K));
    }

    @Test
    void zeroTurnsTheFirstPassOff() {
        PgSession.overrideSearchFilteredExactMaxRowsForTests(0);
        Counters before = Counters.now();
        List<Map<String, Object>> rows = search(List.of(C), K, Map.of("cohort", "far"));
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(decisions()).isEmpty();
        assertThat(idsOf(rows)).isEqualTo(bruteForce(List.of(C), cohort("far"), K));
    }

    @Test
    void theFirstPassIsOffWhileTheRouterIs() {
        PgSession.overrideSearchExactMaxRowsForTests(0);
        Counters before = Counters.now();
        search(List.of(C), K, Map.of("cohort", "far"));
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(decisions()).isEmpty();
    }

    @Test
    void anUnfilteredSearchKeepsTheIterativeWalk() {
        Counters before = Counters.now();
        List<Map<String, Object>> rows = search(List.of(E), K, null);

        // E's rows are beyond the first pass, so a walk cut there would be short and ranked exact.
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(decisions()).isEmpty();
        assertThat(idsOf(rows)).isEqualTo(bruteForce(List.of(E), m -> true, K));
    }

    @Test
    void aManifestLabelBesideAChunkKeyKeepsTheIterativeWalk() throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_DOCUMENT_CHUNKS)
                .set(CATALOG_DOCUMENT_CHUNKS.SECTION_TYPE, "body").set(CATALOG_DOCUMENT_CHUNKS.LABELS_WRITTEN, true)
                .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(TENANT))
                .and(CATALOG_DOCUMENT_CHUNKS.DOC_ID.eq("own-" + C))
                .execute();
        }
        Counters before = Counters.now();
        // "far" lies beyond the first pass, so a walk cut there would be short and ranked exact.
        List<Map<String, Object>> rows = search(List.of(C), K, Map.of("cohort", "far", "section_type", "body"));

        assertThat(decisions()).isEmpty();
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        // The label is on the owner document of C's seeded rows; the secret row's owner carries none.
        assertThat(idsOf(rows))
            .isEqualTo(bruteForce(List.of(C), m -> "far".equals(m.get("cohort")) && (Integer) m.get("rank") != 199, K));
    }

    @Test
    void perCollectionArmsKeepTheIterativeWalk() {
        Counters before = Counters.now();
        var arms = repo.searchPerCollection(TENANT, QUERY, List.of(C), K, K, null, Map.of("cohort", "far"), false);

        assertThat(idsOf(arms.rows())).isEqualTo(bruteForce(List.of(C), cohort("far"), K));
        assertThat(Counters.now().since(before).fallback()).isZero();
        assertThat(decisions()).isEmpty();
    }

    /** Record {@code enable_seqscan} as every ranking statement on {@code pool} finds it. */
    private void watchPlanner(SlowStatementDataSource pool) {
        // Not the plan check's EXPLAIN of the statement, which a single indexed collection's first arm is sampled for.
        pool.slowWhen = sql -> sql.contains("plain_search_384") && !sql.regionMatches(true, 0, "explain", 0, 7);
        pool.onMatched = conn -> seqscan.add(settingOn(conn, "enable_seqscan"));
    }

    private List<String> searchFree(List<String> collections, Map<String, Object> where) {
        return idsOf(free.searchWithTokens(TENANT, QUERY, collections, K, where, false).value());
    }

    /** Rows of C nearer the query than rank 100 fill the first pass, so this is common in the leaf and absent from it. */
    private static final Map<String, Object> BEYOND_THE_PASS = Map.of("rank", Map.of("$gte", 100));

    private static Predicate<Map<String, Object>> rankAtLeast(int rank) {
        return m -> (Integer) m.get("rank") >= rank;
    }

    @Test
    void aCommonFilterOverSeveralCollectionsTakesTheForcedWalk() {
        watchPlanner(freeSlow);
        Counters before = Counters.now();
        // Left to itself the planner would rank these few rows exact: "off" says the walk was forced.
        List<String> ids = searchFree(List.of(C, D), Map.of("cohort", "common"));

        assertThat(seqscan).as("one statement, its sequential scan off").containsExactly("off");
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(decisions()).isEmpty();
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), cohort("common"), K));
    }

    @Test
    void aRareFilterOverSeveralCollectionsRunsOneStatementUnderThePlannersOwnSettings() {
        watchPlanner(freeSlow);
        Counters before = Counters.now();
        List<String> ids = idsOf(free.searchWithTokens(TENANT, QUERY, List.of(C, D), 3, Map.of("cohort", "rare"), false)
            .value());

        assertThat(seqscan).as("one statement, the planner left alone").containsExactly("on");
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(decisions()).as("no short page: no replan and no exact statement").isEmpty();
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), cohort("rare"), 3)).hasSize(3);
    }

    /** "far" is 54 of the leaf's 422 rows: two pages of one are expected among forty candidates, two of five are not. */
    @Test
    void theWalkIsForcedWhenTheCandidatesCanBeExpectedToHoldTwoPages() {
        watchPlanner(freeSlow);
        free.searchWithTokens(TENANT, QUERY, List.of(C, D), 1, Map.of("cohort", "far"), false);
        assertThat(seqscan.get(0)).as("a page of one").isEqualTo("off");

        seqscan.clear();
        searchFree(List.of(C, D), Map.of("cohort", "far"));
        assertThat(seqscan).as("a page of five").containsExactly("on");
    }

    @Test
    void theShareAppliesBothKindsOfPredicate() {
        watchPlanner(freeSlow);
        searchFree(List.of(C, D), Map.of("cohort", "near"));          // containment: 29 rows
        searchFree(List.of(C, D), Map.of("rank", Map.of("$lt", 0)));  // jsonpath: 61 rows

        assertThat(seqscan).doesNotContain("off");
    }

    /** "far" is in C above all: over D and E it is 3 of the leaf's rows, which forty candidates will not hold. */
    @Test
    void theShareCountsOnlyTheSelectedCollections() {
        watchPlanner(freeSlow);
        free.searchWithTokens(TENANT, QUERY, List.of(D, E), 1, Map.of("cohort", "far"), false);

        assertThat(seqscan.get(0)).isEqualTo("on");
    }

    @Test
    void aShortForcedPageOverSeveralCollectionsRunsTheStatementAsThePlannerWould() {
        watchPlanner(freeSlow);
        Counters before = Counters.now();
        Map<String, Object> where = Map.of("cohort", "common", "rank", Map.of("$gte", 100));
        List<String> ids = searchFree(List.of(C, D), where);

        assertThat(decisions()).containsExactly("replan");
        assertThat(seqscan).as("the index forced, then the session's own setting").containsExactly("off", "on");
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), cohort("common").and(rankAtLeast(100)), K));
    }

    @Test
    void theSecondStatementKeepsASteeredSessionsPlannerSettings() {
        watchPlanner(slow);
        List<String> ids = idsOf(search(List.of(C, D), K, BEYOND_THE_PASS));

        assertThat(decisions()).containsExactly("replan");
        assertThat(seqscan).as("the session had its sequential scan off before the first pass")
            .containsExactly("off", "off");
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), rankAtLeast(100), K));
    }

    @Test
    void anAbsentFilterOverSeveralCollectionsIsStillRepairedExact() {
        Counters before = Counters.now();

        assertThat(searchFree(List.of(C, D), Map.of("cohort", "absent"))).isEmpty();
        assertThat(decisions()).containsExactly("exact");
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
    }

    @Test
    void theSecondStatementOverSeveralCollectionsRunsUnderWhatTheFirstPassLeft() {
        int boundMs = 20_000;
        PgVectorRepository.overrideSearchBoundMsForTests(boundMs);
        List<Integer> effective = new ArrayList<>();
        freeSlow.slowWhen = sql -> sql.contains("plain_search_384");
        freeSlow.onMatched = conn -> effective.add(statementTimeoutOn(conn));
        freeSlow.sleepsMs = new long[] {400};

        assertThat(searchFree(List.of(C, D), BEYOND_THE_PASS)).hasSize(K);

        assertThat(effective).as("the first pass and the statement after it").hasSize(2);
        assertThat(effective.get(0)).isEqualTo(boundMs);
        // Read from the server: the rollback to the savepoint puts the first statement's bound back, so a rebind made
        // before it would be lost.
        assertThat(effective.get(1)).isLessThanOrEqualTo(boundMs - 400);
    }

    /** {@code statement_timeout} in milliseconds, as the server holds it on {@code conn}. */
    private static int statementTimeoutOn(Connection conn) {
        return Integer.parseInt(DSL.using(conn, SQLDialect.POSTGRES)
            .select(DSL.field(DSL.name("setting"), String.class))
            .from(DSL.table(DSL.name("pg_catalog", "pg_settings")))
            .where(DSL.field(DSL.name("name"), String.class).eq("statement_timeout"))
            .fetchSingle().value1());
    }

    @Test
    void aFullFirstPageLeavesThePlannerSettingsOfTheSessionAsTheyWere() throws Exception {
        var ids = idsOf(single.searchWithTokens(TENANT, QUERY, List.of(C, D), K, Map.of("cohort", "common"), false).value());

        assertThat(ids).hasSize(K);
        assertThat(decisions()).as("the page was full: no rollback to the savepoint ran").isEmpty();
        assertPlannerSettingsAsTheyWere();
    }

    @Test
    void aFilterTooRareToForceLeavesThePlannerSettingsOfTheSessionAsTheyWere() throws Exception {
        single.searchWithTokens(TENANT, QUERY, List.of(C, D), K, Map.of("cohort", "rare"), false);

        assertPlannerSettingsAsTheyWere();
    }

    private void assertPlannerSettingsAsTheyWere() throws Exception {
        // The pool holds one connection: this is the session the search ran on.
        try (Connection conn = singleDs.getConnection()) {
            assertThat(List.of(settingOn(conn, "enable_seqscan"), settingOn(conn, "enable_bitmapscan"),
                               settingOn(conn, "enable_sort"))).containsExactly("on", "on", "on");
        }
    }

    private static String settingOn(Connection conn, String name) {
        return DSL.using(conn, SQLDialect.POSTGRES)
            .select(DSL.function("current_setting", String.class, DSL.inline(name)))
            .fetchSingle().value1();
    }

    /** Rank 37 and beyond over C and D: a few rows inside the first pass, so the first page is short, not empty. */
    @Test
    void aPartFilledFirstPageOverSeveralCollectionsIsNotServed() {
        List<String> ids = searchFree(List.of(C, D), Map.of("rank", Map.of("$gte", 37)));

        assertThat(logs.list.stream().map(ILoggingEvent::getFormattedMessage))
            .anyMatch(m -> m.matches("event=search_first_pass_short decision=replan first_rows=[1-4] n_results=" + K));
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), rankAtLeast(37), K)).hasSize(K);
    }

    /** As above under a session that may only walk the index: the second statement must walk on past its first pass. */
    @Test
    void theSecondStatementOfASteeredSessionWalksOnPastAPartFilledPage() {
        List<String> ids = idsOf(search(List.of(C, D), K, Map.of("rank", Map.of("$gte", 37))));

        assertThat(decisions()).containsExactly("replan");
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), rankAtLeast(37), K)).hasSize(K);
    }

    private static Map<String, Object> ranks(IntStream ranks) {
        return Map.of("rank", Map.of("$in", ranks.boxed().toList()));
    }

    private static Predicate<Map<String, Object>> rankIn(IntStream ranks) {
        var wanted = ranks.boxed().collect(Collectors.toSet());
        return m -> wanted.contains((Integer) m.get("rank"));
    }

    private void assertLogged(String pattern) {
        assertThat(logs.list.stream().map(ILoggingEvent::getFormattedMessage)).anyMatch(m -> m.matches(pattern));
    }

    /** 31 of the leaf's 422 rows: too few to force a page of five, enough to fill one within four passes. */
    @Test
    void aFirstPageAQuarterFullWalksOnWithoutACount() {
        Counters before = Counters.now();
        List<String> ids = idsOf(search(List.of(C, D), K, ranks(IntStream.rangeClosed(35, 60))));

        assertLogged("event=search_first_pass_short decision=walk_on first_rows=[2-4] n_results=" + K);
        assertThat(decisions()).containsExactly("walk_on");
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), rankIn(IntStream.rangeClosed(35, 60)), K)).hasSize(K);
    }

    /** The sample says walk on in both cases; the page itself, empty or under a quarter full, says no. */
    @Test
    void aFirstPageUnderAQuarterFullIsCountedAndRankedExact() {
        Counters before = Counters.now();
        List<String> none = idsOf(search(List.of(C, D), K, Map.of("cohort", "far")));   // 54 rows, none in the first pass
        assertThat(decisions()).containsExactly("exact");
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(none).isEqualTo(bruteForce(List.of(C, D), cohort("far"), K)).hasSize(K);

        logs.list.clear();
        before = Counters.now();
        List<String> few = idsOf(search(List.of(C, D), 20, ranks(IntStream.rangeClosed(36, 90))));
        assertLogged("event=search_first_pass_short decision=exact first_rows=[1-4] n_results=20 .*");
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(few).isEqualTo(bruteForce(List.of(C, D), rankIn(IntStream.rangeClosed(36, 90)), 20)).hasSize(20);
    }

    /** Three rows inside the first pass, the others far beyond what a walk stopped at its scan budget has visited. */
    private static IntStream nearAndFarRanks() {
        return IntStream.concat(IntStream.rangeClosed(36, 38), IntStream.rangeClosed(250, 270));
    }

    @Test
    void aWalkOnThatStaysShortIsRankedExact() {
        PgSession.overrideScanBudgetForTests(1, 1);
        Counters before = Counters.now();
        List<String> ids = idsOf(search(List.of(C, D), K, ranks(nearAndFarRanks())));

        assertLogged("event=search_first_pass_short decision=walk_on_exact walked_rows=[2-4] n_results=" + K + " .*");
        assertThat(decisions()).containsExactly("walk_on", "walk_on_exact");
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), rankIn(nearAndFarRanks()), K)).hasSize(K);
    }

    @Test
    void aShortWalkOnPageOverTheExactBoundIsServed() {
        PgSession.overrideScanBudgetForTests(1, 1);
        PgSession.overrideSearchFilteredExactMaxRowsForTests(100);   // C and D hold more rows than this
        Counters before = Counters.now();
        List<String> ids = idsOf(search(List.of(C, D), K, ranks(nearAndFarRanks())));

        assertThat(decisions()).containsExactly("walk_on", "walk_on_short");
        assertThat(Counters.now().since(before)).isEqualTo(WALK);
        assertThat(ids).hasSizeBetween(2, K - 1);
    }

    /** Ownerless rows pass this filter, so it is common in the leaf and no row of it is ever returned. */
    @Test
    void aTimeoutInTheExactRepairOfTheSecondStatementSaysSoInItsRoute() {
        PgVectorRepository.overrideSearchBoundMsForTests(1_500);
        freeSlow.slowWhen = sql -> sql.contains("plain_search_384");
        freeSlow.sleepsMs = new long[] {0, 0, 4_000};   // the first pass, the second statement, its exact repair

        assertThatThrownBy(() -> free.searchWithTokens(TENANT, QUERY, List.of(C, D, E), 1,
                                                       Map.of("rank", Map.of("$lt", 0)), false))
            .isInstanceOfSatisfying(SearchStatementTimeoutException.class,
                e -> assertThat(e.route()).startsWith("first-pass-replan@ef").endsWith("+exact"));
        assertThat(freeSlow.matched.get()).isEqualTo(3);
    }

    @Test
    void theSwitchOffLeavesThePlannerAloneOverSeveralCollections() {
        SearchFirstPassSettings.overrideMultiEnabledForTests(false);
        watchPlanner(freeSlow);
        List<String> ids = searchFree(List.of(C, D), Map.of("cohort", "far"));

        // Left to itself the planner ranks these few rows exact, so the one statement fills the page.
        assertThat(seqscan).containsExactly("on");
        assertThat(decisions()).isEmpty();
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), cohort("far"), K));
    }

    @Test
    void theSwitchOffRepairsAShortPageOverSeveralCollectionsAsForOne() {
        SearchFirstPassSettings.overrideMultiEnabledForTests(false);
        Counters before = Counters.now();
        // The steered session walks the index, so the first pass comes back short.
        List<String> ids = idsOf(search(List.of(C, D), K, Map.of("cohort", "far")));

        assertThat(decisions()).containsExactly("exact");
        assertThat(Counters.now().since(before)).isEqualTo(WALK_THEN_EXACT);
        assertThat(ids).isEqualTo(bruteForce(List.of(C, D), cohort("far"), K));
    }

    @Test
    void theSwitchReadsOnOrOffAndRefusesAnythingElse() {
        assertThat(SearchFirstPassSettings.parseMulti(null)).isTrue();
        assertThat(SearchFirstPassSettings.parseMulti("  ")).isTrue();
        assertThat(SearchFirstPassSettings.parseMulti("ON")).isTrue();
        assertThat(SearchFirstPassSettings.parseMulti(" off ")).isFalse();
        assertThatThrownBy(() -> SearchFirstPassSettings.parseMulti("false"))
            .isInstanceOf(IllegalArgumentException.class).hasMessageContaining("NX_SEARCH_MULTI_FIRST_PASS");
    }

    @Test
    void thePlannerIsLeftAloneWithoutAFilterForOneCollectionAndWhenTheFirstPassIsOff() {
        watchPlanner(freeSlow);
        searchFree(List.of(C, D), null);
        searchFree(List.of(C), Map.of("cohort", "near"));
        PgSession.overrideSearchFilteredExactMaxRowsForTests(0);
        searchFree(List.of(C, D), Map.of("cohort", "far"));

        assertThat(seqscan).containsExactly("on", "on", "on");
        assertThat(decisions()).isEmpty();
    }

    @Test
    void theExactStatementRunsUnderWhatTheWalkLeftOfTheRequestBound() {
        int boundMs = 20_000;
        PgVectorRepository.overrideSearchBoundMsForTests(boundMs);
        slow.slowWhen = sql -> sql.contains("plain_search_384");
        slow.sleepsMs = new long[] {400};

        assertThat(search(List.of(C), K, Map.of("cohort", "rare"))).hasSize(3);

        assertThat(slow.matched.get()).as("the walk and the exact statement").isEqualTo(2);
        assertThat(slow.statementTimeouts.get(0)).isEqualTo(boundMs);
        assertThat(slow.statementTimeouts.get(slow.statementTimeouts.size() - 1))
            .as("the exact statement's bound is what the slow walk left").isLessThanOrEqualTo(boundMs - 400);
    }

    @Test
    void theCountAndTheSecondWalkEachRunUnderWhatIsLeftOfTheRequestBound() {
        int boundMs = 20_000;
        PgVectorRepository.overrideSearchBoundMsForTests(boundMs);
        PgSession.overrideSearchFilteredExactMaxRowsForTests(C_ROWS);   // one row under what C holds
        // Matches the router's probe, the walk, the filtered count (the probe's statement again) and the second walk.
        slow.slowWhen = sql -> sql.contains("plain_search_384") || sql.contains("\"probe\"");
        slow.sleepsMs = new long[] {0, 300, 300};

        assertThat(search(List.of(C), K, Map.of("cohort", "far"))).hasSize(K);

        assertThat(decisions()).containsExactly("rewalk");
        assertThat(slow.matched.get()).isEqualTo(4);
        List<Integer> afterTheWalk = slow.statementTimeouts.stream().filter(ms -> ms <= boundMs - 300).toList();
        assertThat(afterTheWalk).as("one rebind before the count and one before the second walk").hasSize(2);
        assertThat(afterTheWalk.get(1)).as("the second walk's bound is what the slow count left")
            .isLessThanOrEqualTo(afterTheWalk.get(0) - 300);
    }
}
