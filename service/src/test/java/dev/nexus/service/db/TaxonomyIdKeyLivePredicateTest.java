// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.vectors.TaxonomyCentroidRepository;
import dev.nexus.service.vectors.TaxonomyCentroidRepository.CentroidRecord;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): which registry row a label names, read before the registry's {@code superseded_by_id} CHECK holds.
 * A tombstone is {@code superseded_by <> ''}; the CHECK {@code (superseded_by = '') = (superseded_by_id IS NULL)} is what makes
 * {@code superseded_by_id} alone say so, and until it is present and validated (and the latch holds) a tombstone can carry its successor in
 * {@code superseded_by} with {@code superseded_by_id} still NULL. {@code TaxonomyIdKey}'s live predicate must not read that row as live.
 *
 * <p>The store is the pre-drop boot, so {@code superseded_by} exists. Two things a real pre-P4.1 registry forbids are lifted to make a
 * label held by two rows possible (P4.1 lifts them too): the primary key on {@code (tenant_id, name)} is replaced by one on
 * {@code (tenant_id, collection_id)}, and the registry CHECK is dropped (the state in which the CHECK is not yet there).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class TaxonomyIdKeyLivePredicateTest {

    private static final String TS = "2026-01-01T00:00:00Z";
    private static final String T = "sbtax-livepred";
    private static final String LIVE = "docs__sbtaxlpa__minilm-l6-v2-384__v1";
    private static final String TOMB = "docs__sbtaxlpb__minilm-l6-v2-384__v1";
    private static final String SUCC = "docs__sbtaxlpc__minilm-l6-v2-384__v1";
    /** A collection that holds the chunk a projection is filed from. */
    private static final String SRC = "docs__sbtaxlpd__minilm-l6-v2-384__v1";
    private static final String CHECK = "catalog_collections_superseded_by_id_check";

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private long liveTopic;
    private long tombTopic;
    private long tombId;
    private long succId;
    private String chash;

    @BeforeAll
    void start() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            var registry = DSL.table(DSL.name("nexus", "catalog_collections"));
            ctx.alterTable(registry).dropConstraintIfExists(DSL.name("catalog_collections_superseded_by_id_check")).execute();
            ctx.alterTable(registry).dropConstraintIfExists(DSL.name("catalog_collections_tenant_name_model_uq")).cascade().execute();
            ctx.alterTable(registry).dropConstraintIfExists(DSL.name("catalog_collections_pk")).cascade().execute();
            ctx.alterTable(registry).add(DSL.constraint(DSL.name("catalog_collections_pk"))
                .primaryKey(DSL.name("tenant_id"), DSL.name("collection_id"))).execute();
        }
        try (HikariDataSource seedDs = dataSource()) {
            var scope = new TenantScope(seedDs);
            try (Connection su = pg.createConnection("")) {
                DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
                // registered in this order: TOMB's id is the higher, so a tie between the two rows goes to the tombstone
                for (String c : List.of(LIVE, TOMB, SUCC, SRC)) {
                    PgContainerHelper.insertCollection(ctx, T, c);
                }
                chash = Chash.ofText(T + "-d1").toHex();
                PgContainerHelper.insertChunks(ctx, T, SRC, List.of(chash), List.of("one"), List.of(new float[384]),
                    List.of(java.util.Map.<String, Object>of()));
                tombId = idOf(ctx, TOMB);
                succId = idOf(ctx, SUCC);
            }
            CollectionRegistry.shared().evictTenant(T);
            var repo = new TaxonomyRepository(scope);
            var centroids = new TaxonomyCentroidRepository(scope);
            liveTopic = repo.insertTopic(T, "live-topic", null, LIVE, 0, TS, "live");
            tombTopic = repo.insertTopic(T, "tomb-topic", null, TOMB, 0, TS, "tomb");
            repo.recordDiscoverCount(T, LIVE, 11, TS);
            repo.recordDiscoverCount(T, TOMB, 99, TS);
            float[] a = new float[384];
            a[0] = 1f;
            float[] b = new float[384];
            b[1] = 1f;
            centroids.upsertCentroids(T, List.of(new CentroidRecord(LIVE, liveTopic, a, "live-centroid", 1),
                new CentroidRecord(TOMB, tombTopic, b, "tomb-centroid", 1)));
        }
        try (Connection su = pg.createConnection("")) {
            // TOMB retires in the pre-CHECK way: it names its successor by label, its superseded_by_id still NULL, and it takes LIVE's label
            DSL.using(su, SQLDialect.POSTGRES).update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.NAME, LIVE).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, SUCC).setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(TOMB)).execute();
        }
        CollectionRegistry.shared().evictTenant(T);
        ds = dataSource();
    }

    @AfterAll
    void stop() {
        ds.close();
        pg.stop();
        CollectionRegistry.shared().evictTenant(T);
    }

    private HikariDataSource dataSource() {
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        return new HikariDataSource(cfg);
    }

    /** The latch held or not, the registry CHECK is absent: a row naming a successor by label only is a tombstone either way. */
    @Timeout(300)
    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void aTombstoneThatNamesItsSuccessorOnlyByLabelDoesNotShadowTheLiveRow(boolean latched) {
        Gate3 gate = latched ? () -> true : Gate3.never();
        var scope = new TenantScope(ds);
        var repo = new TaxonomyRepository(scope, gate);
        var centroids = new TaxonomyCentroidRepository(scope, gate);

        assertThat(repo.getAllTopics(T, LIVE)).as("the live row's topic, not the tombstone's").extracting(m -> m.get("id"))
            .containsExactly(liveTopic);
        assertThat(repo.getLastDiscoverDocCount(T, LIVE)).as("the live row's stamp (the tombstone's is 99)").contains(11);
        assertThat(repo.getLastDiscoverStamps(T, List.of(LIVE)).stream().map(m -> m.get("last_discover_doc_count")).toList())
            .as("the batch read resolves the label the same way").containsExactly(11);
        assertThat(centroids.getByCollection(T, LIVE)).extracting(CentroidRecord::topicId).containsExactly(liveTopic);
        assertThat(centroids.count(T, LIVE)).isEqualTo(1);
    }

    // -- the registry CHECK that is present but NOT VALID ----------------------------------------------------------------

    /**
     * The CHECK is there but not validated (the state a skip-upgrade install sits in until the stamp has run): it does not yet say that
     * {@code superseded_by_id} alone names a tombstone, so the predicate stays two-column even with the latch row there. Dropping the
     * {@code convalidated} condition of the rule makes this read the tombstone.
     */
    @Timeout(300)
    @org.junit.jupiter.api.Test
    void aNotValidCheckDoesNotMakeTheIdColumnAloneTheLivePredicate() {
        su(ctx -> {
            addCheck(ctx, false);
            latch(ctx, true);
        });
        RegistryLive.resetForTest();
        try {
            assertThat(render()).as("two-column: superseded_by is still read").contains("\"superseded_by\"");
            var scope = new TenantScope(ds);
            assertThat(new TaxonomyRepository(scope, () -> true).getAllTopics(T, LIVE)).extracting(m -> m.get("id"))
                .as("the live row's topic").containsExactly(liveTopic);
            assertThat(new TaxonomyCentroidRepository(scope, () -> true).getByCollection(T, LIVE)).extracting(CentroidRecord::topicId)
                .containsExactly(liveTopic);
        } finally {
            su(ctx -> {
                dropCheck(ctx);
                latch(ctx, false);
            });
            RegistryLive.resetForTest();
        }
    }

    // -- latch held and CHECK validated: the column-free form --------------------------------------------------------------

    /**
     * The one branch where the id column alone is the predicate: the latch row is there AND the CHECK is validated. The tombstone carries its
     * successor's id (a validated CHECK allows nothing else). Asserted on the rendered predicate (no {@code superseded_by} in it) and on
     * the monotone answer: once chosen, a database stays column-free after the CHECK goes, until the cache is reset; the CHECK alone does not
     * choose it.
     */
    @Timeout(300)
    @org.junit.jupiter.api.Test
    void theColumnFreeFormIsChosenWhenTheLatchHoldsAndTheCheckIsValidatedAndIsRemembered() {
        su(ctx -> {
            setTombstoneSuccessorId(ctx, succId);
            addCheck(ctx, true);
        });
        RegistryLive.resetForTest();
        try {
            assertThat(render()).as("a validated CHECK without the latch row: still two-column").contains("\"superseded_by\"");
            su(ctx -> latch(ctx, true));
            RegistryLive.resetForTest();
            assertThat(render()).as("latch row + validated CHECK: the id column alone").doesNotContain("\"superseded_by\"")
                .contains("superseded_by_id");
            var scope = new TenantScope(ds);
            assertThat(new TaxonomyRepository(scope, () -> true).getAllTopics(T, LIVE)).extracting(m -> m.get("id"))
                .containsExactly(liveTopic);

            su(ctx -> {
                dropCheck(ctx);
                latch(ctx, false);
                setTombstoneSuccessorId(ctx, null);
            });
            assertThat(render()).as("remembered: the database stays column-free once chosen").doesNotContain("\"superseded_by\"");
            RegistryLive.resetForTest();
            assertThat(render()).as("a reset sees no CHECK again").contains("\"superseded_by\"");
        } finally {
            su(ctx -> {
                dropCheck(ctx);
                latch(ctx, false);
                setTombstoneSuccessorId(ctx, null);
            });
            RegistryLive.resetForTest();
        }
    }

    // -- the tombstone tests of the readers ----------------------------------------------------------------------------------

    /** A projection onto a name-only tombstone's topic is skipped as one onto a superseded collection; one onto the live row's topic is not. */
    @Timeout(300)
    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void aProjectionOntoANameOnlyTombstonesTopicIsSkipped(boolean latched) {
        var repo = new TaxonomyRepository(new TenantScope(ds), latched ? () -> true : Gate3.never());

        assertThat(repo.assignTopic(T, chash, tombTopic, "projection", 0.9, SRC, TS)).as("the tombstone's topic: skipped").isFalse();
        assertThat(repo.assignTopic(T, chash, liveTopic, "projection", 0.9, SRC, TS)).as("the live row's topic: written").isTrue();
    }

    /** A name-only tombstone's centroids are not foreign to another collection; the live row's are. */
    @Timeout(300)
    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void aNameOnlyTombstonesCentroidsAreNotForeign(boolean latched) {
        var centroids = new TaxonomyCentroidRepository(new TenantScope(ds), latched ? () -> true : Gate3.never());

        assertThat(centroids.getForeignCentroids(T, SUCC)).extracting(CentroidRecord::topicId)
            .as("outside the successor: the live row's centroid, not the tombstone's").containsExactly(liveTopic);
    }

    // -- helpers -------------------------------------------------------------------------------------------------------------

    private void su(java.util.function.Consumer<DSLContext> work) {
        try (Connection c = pg.createConnection("")) {
            work.accept(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * The registry CHECK as the migration adds it (vectors-068-19, replayed): NOT VALID, then validated in the same changeset when no row violates
     * it. So the name-only tombstone keeps it NOT VALID, and a tombstone stamped with its successor's id lets it validate. {@code validated} is
     * what the caller expects, asserted so a seed that drifts cannot turn one case into the other.
     */
    private static void addCheck(DSLContext ctx, boolean validated) {
        P31CheckReplay.restore(ctx, P31CheckReplay.COLLECTIONS_SUPERSEDED);
        Boolean actual = PgCatalogProbes.constraintValidated(ctx, CHECK);
        assertThat(actual).as("the registry CHECK is present, validated=" + validated).isEqualTo(validated);
    }

    private static void dropCheck(DSLContext ctx) {
        ctx.alterTable(DSL.table(DSL.name("nexus", "catalog_collections"))).dropConstraintIfExists(DSL.name(CHECK)).execute();
    }

    private void setTombstoneSuccessorId(DSLContext ctx, Long id) {
        ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tombId)).execute();
    }

    private static long idOf(DSLContext ctx, String name) {
        return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(T)).and(CATALOG_COLLECTIONS.NAME.eq(name)).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
    }

    /** The latch row of gate 3, there or not. */
    private static void latch(DSLContext ctx, boolean present) {
        var table = DSL.table(DSL.name("nexus", "rdr229_gate_latch"));
        ctx.deleteFrom(table).execute();
        if (present) {
            ctx.insertInto(table).columns(DSL.field(DSL.name("gate"), String.class),
                    DSL.field(DSL.name("latched_at"), java.time.OffsetDateTime.class), DSL.field(DSL.name("engine_version"), String.class))
                .values("gate3", java.time.OffsetDateTime.now(), "test").execute();
        }
    }

    /** The live predicate now, rendered with its values inlined, against the live database (the form is chosen at render). */
    private String render() {
        try (Connection c = pg.createConnection("")) {
            DSLContext ctx = DSL.using(c, SQLDialect.POSTGRES);
            return ctx.renderInlined(TaxonomyIdKey.live(CATALOG_COLLECTIONS.as("x")));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }
}
