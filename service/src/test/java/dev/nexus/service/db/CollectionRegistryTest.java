// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.LatchedRename;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.vectors.Embedder;
import dev.nexus.service.vectors.EmbedderRouter;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatCode;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * Bead nexus-h8rf6.2 (pure-cache semantics) + RDR-204 Phase 1 bead nexus-ft04v.7
 * ({@link CollectionRegistry#requireRegistered} fail-loud contract) + RDR-204
 * Phase 2 bead nexus-ft04v.14 (the cache holds the {@link CollectionRow}, not
 * presence — {@link #require_cachesFullRow_andHitAvoidsCatalogRead()} through
 * {@link #supersedeCollection_doesNotLeaveAStaleRowInTheCache()} below).
 *
 * <p><strong>Retired by nexus-ft04v.7:</strong> the lock-contention tests this class used
 * to carry (a held, uncommitted lock on a {@code catalog_collections} row, racing {@code
 * ensureCollectionRegistered}'s {@code INSERT ... ON CONFLICT DO NOTHING} on another
 * thread) tested a mechanism that no longer exists. {@code ChashRepository
 * .ensureCollectionRegistered} — like the other six stub-insert paths this bead retires —
 * no longer writes a row at all; it calls {@link CollectionRegistry#requireRegistered},
 * a read-only existence check that never contends for a row lock, cached or not. The
 * contention story survives only for the FOUR write paths that carry real, client-supplied
 * attributes ({@code CatalogRepository.upsertCollection} and siblings), which this bead does
 * not touch and this class does not exercise.
 *
 * <p>This class now proves: the {@link CollectionRegistry#requireRegistered} contract
 * (throws {@link UnregisteredCollectionException} and writes nothing when the pair is
 * absent; succeeds and marks the cache when the row exists — driven through {@link
 * ChashRepository#renameCollection}, the surviving production caller after RDR-187
 * retired the upsert write path); the pure in-process cache semantics
 * (isKnown/markKnown/evict/evictTenant) unaffected by nexus-ft04v.7; and, as of
 * nexus-ft04v.14, the ROW-cache contract — {@link CollectionRegistry#require} returns
 * every attribute and a hit never re-queries, and all four invalidation points (DELETE,
 * canonical RENAME, {@code embedding_profile} write, and supersede's deliberate
 * non-invalidation) leave no stale row readable.
 *
 * <p>Hermetic: Testcontainers pgvector/pgvector:pg17, {@code nexus_svc} role (full DML via
 * {@code grants-nexus-svc.xml}), PER_CLASS. {@link CollectionRegistry#clearForTests()} runs
 * after each test so the process-static cache never leaks state between test methods —
 * each method also uses a distinct collection name as defense-in-depth.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class CollectionRegistryTest {

    private static final String TENANT = "cr-contention-tenant";

    /** A stand-in for {@code Bge768Embedder} that needs no model file (mirrors EmbedderRouterEmbeddingProfileSeedTest). */
    private static final class FakeBge implements Embedder {
        @Override public List<float[]> embed(List<String> texts) {
            return texts.stream().map(t -> new float[768]).toList();
        }
        @Override public String modelToken() {
            return "bge-base-en-v15-768";
        }
    }

    PostgreSQLContainer<?> pg;
    HikariDataSource svcDs;
    TenantScope tenantScope;
    ChashRepository repo;
    CatalogRepository catalogRepo;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }

        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername("nexus_svc");
        cfg.setPassword("nexus_svc_pass");
        // Pool sized 2: one connection for the blocker, one for the repo call under test —
        // proves the mechanism without needing a big pool or wall-clock racing.
        cfg.setMaximumPoolSize(2);
        cfg.setConnectionTimeout(15000);
        cfg.setAutoCommit(true);
        svcDs = new HikariDataSource(cfg);

        tenantScope = new TenantScope(svcDs);
        repo = new ChashRepository(tenantScope);
        catalogRepo = new CatalogRepository(tenantScope);
    }

    @AfterAll
    void stopAll() {
        if (svcDs != null) svcDs.close();
        if (pg    != null) pg.stop();
    }

    @AfterEach
    void clearCache() {
        CollectionRegistry.clearForTests();
    }

    // -------------------------------------------------------------------------
    // Helper: seed a real catalog_collections row via the generated jOOQ DSL
    // (never raw SQL) — the "already registered" fixture for the tests below.
    // -------------------------------------------------------------------------

    private void seedRegistered(String collection) {
        tenantScope.withTenant(TENANT, ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, collection);
            return null;
        });
    }

    /**
     * Seed a {@code catalog_collections} row with EXPLICIT, non-default attributes
     * (nexus-ft04v.14) — unlike {@link #seedRegistered}, which never sets {@code
     * dimension} and so cannot distinguish "the column was read" from "the column
     * is always NULL". {@code embeddingModel} must be a real {@code
     * nexus.embedding_models} row (FK) — callers pass {@code "voyage-code-3"} or
     * {@code "bge-base-en-v15-768"}, both seeded by {@code
     * catalog-036-embedding-profile.xml}.
     */
    private void seedRegisteredWithAttributes(String collection, String contentType, String ownerId,
                                               String embeddingModel, int dimension, String lifecycleState) {
        tenantScope.withTenant(TENANT, ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS,
                    CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME,
                    CATALOG_COLLECTIONS.CONTENT_TYPE, CATALOG_COLLECTIONS.OWNER_ID,
                    CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.DIMENSION,
                    CATALOG_COLLECTIONS.LIFECYCLE_STATE)
                .values(TENANT, collection, contentType, ownerId, embeddingModel, dimension, lifecycleState)
                .onConflictDoNothing()
                .execute();
            return null;
        });
    }

    private boolean rowExists(String collection) {
        return tenantScope.withTenant(TENANT, ctx -> ctx.fetchExists(
            ctx.selectOne()
               .from(CATALOG_COLLECTIONS)
               .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)
                   .and(CATALOG_COLLECTIONS.NAME.eq(collection)))));
    }

    // -------------------------------------------------------------------------
    // RDR-204 Phase 1 (bead nexus-ft04v.7): CollectionRegistry.requireRegistered's
    // fail-loud contract, driven through CollectionRegistry.require / requireForWrite
    // (the write path's in-transaction registry check; the chash rename that once
    // drove it is refused before the latch, P4.0 stage B).
    // -------------------------------------------------------------------------

    @Test
    void requireRegistered_throwsAndWritesNoRow_whenCollectionNeverRegistered() {
        String collection = "code__cr-miss__voyage-code-3__v1";
        assertThat(CollectionRegistry.isKnown(TENANT, collection)).isFalse();
        assertThat(rowExists(collection)).isFalse();

        assertThatThrownBy(
                () -> tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.require(ctx, TENANT, collection)))
            .isInstanceOf(UnregisteredCollectionException.class)
            .hasMessageContaining(collection)
            .hasMessageContaining("POST /v1/catalog/collections/upsert");

        assertThat(CollectionRegistry.isKnown(TENANT, collection)).isFalse();
        assertThat(rowExists(collection))
            .as("a write against an unregistered collection must create NO catalog_collections row")
            .isFalse();
    }

    @Test
    void requireRegistered_succeedsAndMarksKnown_whenCollectionAlreadyRegistered() {
        String collection = "code__cr-hit__voyage-code-3__v1";
        seedRegistered(collection);
        assertThat(CollectionRegistry.isKnown(TENANT, collection)).isFalse();

        assertThatCode(() -> tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.require(ctx, TENANT, collection)))
            .doesNotThrowAnyException();

        assertThat(CollectionRegistry.isKnown(TENANT, collection))
            .as("requireRegistered must mark the pair known after confirming the row exists")
            .isTrue();
    }

    @Test
    void renameIntoACachedButUnregisteredTarget_refusesWithTheTypedError() {
        // Retired premise: a cached pair skipped the DB check. RDR-229 P3.1: ids never come from a cache, so a write check resolves the row from the registry in its own transaction.
        String collection = "code__cr-cached__voyage-code-3__v1";
        CollectionRegistry.markKnown(TENANT, collection,
            new CollectionRow("code", "cr-cached", "voyage-code-3", 1024, "live"));
        assertThat(CollectionRegistry.isKnown(TENANT, collection)).isTrue();
        assertThat(rowExists(collection)).isFalse();

        assertThatThrownBy(() -> tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.requireForWrite(ctx, TENANT, collection)))
            .as("a cached (tenant, collection) pair with no registry row must not stand in for the row")
            .isInstanceOf(UnregisteredCollectionException.class)
            .hasMessageContaining(collection);

        assertThat(rowExists(collection))
            .as("the refused write check must create no catalog_collections row").isFalse();
    }

    // -------------------------------------------------------------------------
    // Test 3: pure cache semantics (no DB) — fast sanity on isKnown/markKnown.
    // -------------------------------------------------------------------------

    @Test
    void isKnown_falseByDefault_trueAfterMarkKnown_scopedPerTenantAndCollection() {
        assertThat(CollectionRegistry.isKnown("t1", "c1")).isFalse();
        CollectionRegistry.markKnown("t1", "c1", new CollectionRow("code", "o", "voyage-code-3", 1024, "live"));
        assertThat(CollectionRegistry.isKnown("t1", "c1")).isTrue();
        // Distinct tenant, same collection name — must NOT be known.
        assertThat(CollectionRegistry.isKnown("t2", "c1")).isFalse();
        // Same tenant, distinct collection — must NOT be known.
        assertThat(CollectionRegistry.isKnown("t1", "c2")).isFalse();
    }

    @Test
    void evict_forgetsOnlyTheEvictedPair() {
        // nexus-h8rf6 wave review: deleteCollection / renameCollection remove the
        // catalog_collections row post-commit; a stale cache entry would make
        // later writers silently skip re-registration for a reused name.
        CollectionRow row = new CollectionRow("code", "o", "voyage-code-3", 1024, "live");
        CollectionRegistry.markKnown("t1", "c1", row);
        CollectionRegistry.markKnown("t1", "c2", row);
        CollectionRegistry.markKnown("t2", "c1", row);

        CollectionRegistry.evict("t1", "c1");

        assertThat(CollectionRegistry.isKnown("t1", "c1")).isFalse();
        // Sibling collection and other tenant untouched.
        assertThat(CollectionRegistry.isKnown("t1", "c2")).isTrue();
        assertThat(CollectionRegistry.isKnown("t2", "c1")).isTrue();
        // Evicting an unknown pair is a harmless no-op.
        CollectionRegistry.evict("t1", "never-known");
    }

    @Test
    void evictTenant_forgetsOnlyThatTenantsPairs() {
        // RDR-204 bead nexus-ft04v.6: an embedding_profile write for a tenant
        // evicts every CollectionRegistry entry for that tenant only.
        CollectionRow row = new CollectionRow("code", "o", "voyage-code-3", 1024, "live");
        CollectionRegistry.markKnown("t1", "c1", row);
        CollectionRegistry.markKnown("t1", "c2", row);
        CollectionRegistry.markKnown("t2", "c1", row);

        CollectionRegistry.shared().evictTenant("t1");

        assertThat(CollectionRegistry.isKnown("t1", "c1")).isFalse();
        assertThat(CollectionRegistry.isKnown("t1", "c2")).isFalse();
        // A different tenant's entries are untouched, including one sharing
        // the SAME collection name ("t1x" starting with "t1" must not
        // collide with "t1" — the '|' separator is part of the prefix test).
        assertThat(CollectionRegistry.isKnown("t2", "c1")).isTrue();
        CollectionRegistry.markKnown("t1x", "c9", row);
        CollectionRegistry.shared().evictTenant("t1");
        assertThat(CollectionRegistry.isKnown("t1x", "c9"))
                .as("evictTenant(\"t1\") must not evict tenant \"t1x\" via a bare prefix match")
                .isTrue();
        // Evicting a tenant with no cached entries is a harmless no-op.
        CollectionRegistry.shared().evictTenant("never-known-tenant");
    }

    // -------------------------------------------------------------------------
    // RDR-204 Phase 2 (bead nexus-ft04v.14): the cache holds the ROW, not presence.
    // -------------------------------------------------------------------------

    @Test
    void require_cachesFullRow_andHitAvoidsCatalogRead() {
        String collection = "code__cr-row-cache__voyage-code-3__v1";
        seedRegisteredWithAttributes(collection, "code", "cr-row-cache", "voyage-code-3", 1024, "live");

        CollectionRow row = tenantScope.withTenant(TENANT,
            ctx -> CollectionRegistry.require(ctx, TENANT, collection));

        assertThat(row.contentType()).isEqualTo("code");
        assertThat(row.ownerId()).isEqualTo("cr-row-cache");
        assertThat(row.embeddingModel()).isEqualTo("voyage-code-3");
        assertThat(row.dimension()).isEqualTo(1024);
        assertThat(row.lifecycleState()).isEqualTo("live");

        // A second require() call with a null DSLContext proves the hit is served
        // from the cache without ever touching the database: on a cache MISS this
        // would NPE inside the SELECT; on a HIT the row is returned before ctx is
        // ever dereferenced.
        CollectionRow cachedRow = CollectionRegistry.require(null, TENANT, collection);
        assertThat(cachedRow).isEqualTo(row);
    }

    @Test
    void require_coalescesNullDimensionFromEmbeddingModelsRow_whenCatalogDimensionIsNull() {
        // RDR-204 Phase 2 follow-up (bead nexus-ft04v.16, hygiene-002 finding):
        // catalog_collections.dimension is NULL by design for a walked zero-chunk /
        // dormant / disputed row. A non-conformant name routes insertCollection's
        // fallback branch (content_type "unknown", embedding_model the seeded
        // bge-base-en-v15-768 fallback, dimension left unset — NULL) — exactly the
        // shape ~39 call sites across the tree already produce via this shared helper.
        String collection = "cr-null-dim-fallback";
        seedRegistered(collection);

        CollectionRow row = tenantScope.withTenant(TENANT,
            ctx -> CollectionRegistry.require(ctx, TENANT, collection));

        assertThat(row.embeddingModel()).isEqualTo("bge-base-en-v15-768");
        assertThat(row.dimension())
            .as("catalog_collections.dimension is NULL for this row; require() must COALESCE "
                + "from embedding_models.dimension for bge-base-en-v15-768 (768), never cache "
                + "the retired 0 sentinel")
            .isEqualTo(768);
    }

    @Test
    void require_throwsWithNoRowCached_whenCollectionNeverRegistered() {
        String collection = "code__cr-row-miss__voyage-code-3__v1";
        assertThatThrownBy(() -> tenantScope.withTenant(TENANT,
                ctx -> CollectionRegistry.require(ctx, TENANT, collection)))
            .isInstanceOf(UnregisteredCollectionException.class);
        assertThat(CollectionRegistry.cached(TENANT, collection)).isEmpty();
    }

    @Test
    void deleteCollection_evictsCachedRow() {
        String collection = "code__cr-del-evict__voyage-code-3__v1";
        seedRegisteredWithAttributes(collection, "code", "cr-del-evict", "voyage-code-3", 1024, "live");
        CollectionRegistry.markKnown(TENANT, collection,
            new CollectionRow("code", "cr-del-evict", "voyage-code-3", 1024, "live"));
        assertThat(CollectionRegistry.cached(TENANT, collection)).isPresent();

        catalogRepo.deleteCollection(TENANT, collection);

        assertThat(CollectionRegistry.cached(TENANT, collection))
            .as("delete must evict the cached row so a reused name re-verifies against the database")
            .isEmpty();
    }

    @Test
    void renameCollection_oneRow_evictsOldName_andTheNewNameResolvesTheSameRow() {
        String oldName = "code__cr-ren-old__voyage-code-3__v1";
        String newName = "code__cr-ren-new__voyage-code-3__v1";
        seedRegisteredWithAttributes(oldName, "code", "cr-ren-old", "voyage-code-3", 1024, "live");
        try (Connection c = pg.createConnection("")) {
            LatchedRename.latch(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
        var latched = new CatalogRepository(tenantScope, Gate3.never(), LatchedRename.guard());
        long id = CollectionRegistry.lookup(tenantScope, TENANT, oldName).collectionId();
        CollectionRegistry.markKnown(TENANT, oldName,
            new CollectionRow("code", "cr-ren-old", "voyage-code-3", 1024, "live"));

        latched.renameCollection(TENANT, oldName, newName);

        assertThat(CollectionRegistry.cached(TENANT, oldName))
            .as("the one-row rename evicts the old label: a stale entry would make a LATER reuse of it silently skip re-registration")
            .isEmpty();
        var renamed = CollectionRegistry.lookup(tenantScope, TENANT, newName);
        assertThat(renamed.collectionId()).as("the id survives the rename").isEqualTo(id);
        assertThat(renamed.contentType()).isEqualTo("code");
        assertThat(renamed.ownerId()).isEqualTo("cr-ren-old");
        assertThat(renamed.embeddingModel()).isEqualTo("voyage-code-3");
        assertThat(renamed.dimension()).isEqualTo(1024);
        assertThat(renamed.lifecycleState()).isEqualTo("live");
    }

    @Test
    void profileWrite_evictsCollectionRegistry_forcingSubsequentReadToReVerify() {
        // Non-vacuous per Sam's decision (T2 204-research-17, mirrored from
        // EmbedderRouterEmbeddingProfileSeedTest): asserting the whole cache is
        // empty afterward would be vacuous if it started empty. Pre-populate a
        // KNOWN entry, then observe the flip from present to absent — proving the
        // eviction ITSELF fired, not merely that a re-read happens to agree (a
        // profile write touches nexus.embedding_profile, never catalog_collections,
        // so a value-based assertion here would pass whether or not evictTenant ran).
        String tenant = TENANT + "-profile";
        String collection = "code__" + tenant + "__bge-base-en-v15-768__v1";
        CollectionRegistry.markKnown(tenant, collection,
            new CollectionRow("code", tenant, "bge-base-en-v15-768", 768, "live"));
        assertThat(CollectionRegistry.cached(tenant, collection)).isPresent();

        EmbedderRouter router = new EmbedderRouter(new FakeBge(), "document");
        router.seedEmbeddingProfile(tenantScope, tenant);

        assertThat(CollectionRegistry.cached(tenant, collection))
            .as("a profile write for this tenant must evict every cached CollectionRow, forcing "
                + "the next read to re-verify against the database rather than trusting stale "
                + "in-process state")
            .isEmpty();
    }

    @Test
    void aMissThatReadsBeforeASupersedeCommits_doesNotRecacheTheLiveRow() {
        // nexus-hkh1y: a require() miss reads the live row, then a supersede commits and evicts
        // before the miss caches it. Without the eviction count the miss would put the live row
        // back, with no TTL to age it out, and every later write to the retired name would pass.
        String name = "code__cr-race__voyage-code-3__v1";
        String target = "code__cr-race-target__voyage-code-3__v2";
        seedRegisteredWithAttributes(name, "code", "cr-race", "voyage-code-3", 1024, "live");
        seedRegistered(target);   // RDR-229 P3.1: a tombstone names its successor by registry id
        CollectionRegistry.afterMissReadForTests = () -> catalogRepo.supersedeCollection(TENANT, name, target, "");
        CollectionRow readBeforeTheSupersede;
        try {
            readBeforeTheSupersede = tenantScope.withTenant(TENANT,
                ctx -> CollectionRegistry.require(ctx, TENANT, name));
        } finally {
            CollectionRegistry.afterMissReadForTests = null;
        }
        assertThat(readBeforeTheSupersede.isSuperseded()).as("the read itself ran before the supersede").isFalse();
        assertThat(CollectionRegistry.cached(TENANT, name))
            .as("a fill that raced an evict is dropped, not cached")
            .isEmpty();
        assertThatThrownBy(() -> CollectionRegistry.lookupWritable(tenantScope, TENANT, name))
            .isInstanceOf(CollectionSupersededException.class)
            .hasMessageContaining(target);
    }

    @Test
    void aMissThatRacesATenantEvict_doesNotCache() {
        // nexus-hkh1y: evictTenant (a profile write, the tenant reset route) counts as an evict too.
        String name = "code__cr-race-tenant__voyage-code-3__v1";
        seedRegisteredWithAttributes(name, "code", "cr-race-tenant", "voyage-code-3", 1024, "live");
        CollectionRegistry.afterMissReadForTests = () -> CollectionRegistry.shared().evictTenant(TENANT);
        try {
            tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.require(ctx, TENANT, name));
        } finally {
            CollectionRegistry.afterMissReadForTests = null;
        }
        assertThat(CollectionRegistry.cached(TENANT, name)).as("a fill that raced evictTenant is dropped").isEmpty();
    }

    @Test
    void aMissThatRacesAnEvictAll_doesNotCache() {
        // nexus-5tykh: evictAll (the singleton lock's regain hook) counts as an evict, so a miss whose read began
        // before it caches nothing. Dropping its evictions++ would let the live row back into a cache another
        // engine may have outdated.
        String name = "code__cr-race-all__voyage-code-3__v1";
        seedRegisteredWithAttributes(name, "code", "cr-race-all", "voyage-code-3", 1024, "live");
        CollectionRegistry.afterMissReadForTests = CollectionRegistry::evictAll;
        try {
            tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.require(ctx, TENANT, name));
        } finally {
            CollectionRegistry.afterMissReadForTests = null;
        }
        assertThat(CollectionRegistry.cached(TENANT, name)).as("a fill that raced evictAll is dropped").isEmpty();
    }

    @Test
    void aMissThatRacesAClear_doesNotCache() {
        String name = "code__cr-race-clear__voyage-code-3__v1";
        seedRegisteredWithAttributes(name, "code", "cr-race-clear", "voyage-code-3", 1024, "live");
        CollectionRegistry.afterMissReadForTests = CollectionRegistry::clearForTests;
        try {
            tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.require(ctx, TENANT, name));
        } finally {
            CollectionRegistry.afterMissReadForTests = null;
        }
        assertThat(CollectionRegistry.cached(TENANT, name)).as("a fill that raced clearForTests is dropped").isEmpty();
    }

    @Test
    void aMissWithNoEvictInFlight_stillCaches() {
        String name = "code__cr-race-control__voyage-code-3__v1";
        seedRegisteredWithAttributes(name, "code", "cr-race-control", "voyage-code-3", 1024, "live");
        CollectionRegistry.afterMissReadForTests = () -> { };
        try {
            tenantScope.withTenant(TENANT, ctx -> CollectionRegistry.require(ctx, TENANT, name));
        } finally {
            CollectionRegistry.afterMissReadForTests = null;
        }
        assertThat(CollectionRegistry.cached(TENANT, name)).as("an undisturbed miss caches as before").isPresent();
    }

    @Test
    void supersedeCollection_evictsTheCachedRow_andTheFreshReadCarriesTheSuccessor() {
        // nexus-mp8ys: this test used to pin supersede's DELIBERATE non-invalidation (the cached
        // row held no superseded_by, so it could not go stale). CollectionRow now carries
        // superseded_by and a write path refuses on it, so a cached live row would let a write to
        // the retired name pass; supersede evicts post-commit instead.
        String name = "code__cr-supersede__voyage-code-3__v1";
        String target = "code__cr-supersede-target__voyage-code-3__v2";
        seedRegisteredWithAttributes(name, "code", "cr-supersede", "voyage-code-3", 1024, "live");
        CollectionRow cachedBefore = tenantScope.withTenant(TENANT,
            ctx -> CollectionRegistry.require(ctx, TENANT, name));
        assertThat(cachedBefore.supersededBy()).isEmpty();
        assertThat(CollectionRegistry.cached(TENANT, name)).isPresent();

        seedRegistered(target);   // RDR-229 P3.1: a tombstone names its successor by registry id
        catalogRepo.supersedeCollection(TENANT, name, target, "");

        assertThat(CollectionRegistry.cached(TENANT, name))
            .as("the supersede commit must evict the live row it made stale")
            .isEmpty();
        CollectionRow freshAfter = tenantScope.withTenant(TENANT,
            ctx -> CollectionRegistry.require(ctx, TENANT, name));
        assertThat(freshAfter.supersededBy()).isEqualTo(target);
        assertThat(freshAfter.isSuperseded()).isTrue();
        assertThat(freshAfter.dimension()).isEqualTo(cachedBefore.dimension());
        assertThat(CollectionRegistry.cached(TENANT, name))
            .as("a tombstone read is never cached")
            .isEmpty();
    }

    // -------------------------------------------------------------------------
    // nexus-mp8ys: a chunk write to a retired (superseded) name is refused, naming the successor.
    // -------------------------------------------------------------------------

    @Test
    void markKnown_aSupersededRow_isNeverCached_andDropsAnEarlierLiveEntry() {
        String name = "code__cr-mk-tombstone__voyage-code-3__v1";
        CollectionRegistry.markKnown(TENANT, name,
            new CollectionRow("code", "cr-mk", "voyage-code-3", 1024, "live"));
        assertThat(CollectionRegistry.isKnown(TENANT, name)).isTrue();

        CollectionRegistry.markKnown(TENANT, name,
            new CollectionRow("code", "cr-mk", "voyage-code-3", 1024, "live", "code__cr-mk__voyage-code-3__v2"));

        assertThat(CollectionRegistry.isKnown(TENANT, name))
            .as("a tombstone is never cached, and it must not leave the live entry it replaces readable")
            .isFalse();
    }

    @Test
    void collectionRow_normalisesNullSupersededByToNotSuperseded() {
        var row = new CollectionRow("code", "o", "voyage-code-3", 1024, "live", null);
        assertThat(row.supersededBy()).isEmpty();
        assertThat(row.isSuperseded()).isFalse();
        assertThat(new CollectionRow("code", "o", "voyage-code-3", 1024, "live").isSuperseded()).isFalse();
    }

    @Test
    void requireWritable_aLiveRow_isReturnedAndCached() {
        String name = "code__cr-writable-live__voyage-code-3__v1";
        seedRegisteredWithAttributes(name, "code", "cr-writable-live", "voyage-code-3", 1024, "live");

        CollectionRow row = tenantScope.withTenant(TENANT,
            ctx -> CollectionRegistry.requireWritable(ctx, TENANT, name));

        assertThat(row.embeddingModel()).isEqualTo("voyage-code-3");
        assertThat(CollectionRegistry.lookupWritable(tenantScope, TENANT, name)).isEqualTo(row);
        assertThat(CollectionRegistry.isKnown(TENANT, name)).isTrue();
    }

    @Test
    void requireWritable_aSupersededRow_throwsNamingTheSuccessor_andCachesNothing() {
        String name = "code__cr-writable-dead__voyage-code-3__v1";
        String successor = "code__cr-writable-dead__voyage-code-3__v2";
        seedRegisteredWithAttributes(name, "code", "cr-writable-dead", "voyage-code-3", 1024, "live");
        seedRegistered(successor);   // RDR-229 P3.1: a tombstone names its successor by registry id
        catalogRepo.supersedeCollection(TENANT, name, successor, "");

        assertThatThrownBy(() -> tenantScope.withTenant(TENANT,
                ctx -> CollectionRegistry.requireWritable(ctx, TENANT, name)))
            .isInstanceOfSatisfying(CollectionSupersededException.class, e -> {
                assertThat(e.supersededBy()).isEqualTo(successor);
                assertThat(e.collection()).isEqualTo(name);
                assertThat(e.tenant()).isEqualTo(TENANT);
                assertThat(e.getMessage()).contains(name).contains(successor);
            })
            .isNotInstanceOf(UnregisteredCollectionException.class);
        assertThat(CollectionRegistry.isKnown(TENANT, name)).isFalse();
        assertThatThrownBy(() -> CollectionRegistry.lookupWritable(tenantScope, TENANT, name))
            .isInstanceOf(CollectionSupersededException.class);
    }

    @Test
    void lookupWritable_aLiveRowCachedBeforeTheSupersede_isRefusedAfterIt() {
        // The scenario the engine refusal exists for: the registry already holds the live row
        // (an earlier write warmed it), then the name is retired. Served from the cache this
        // would pass and strand the chunk. Fails if supersedeCollection stops evicting.
        String name = "code__cr-warm-then-dead__voyage-code-3__v1";
        String successor = "code__cr-warm-then-dead__voyage-code-3__v2";
        seedRegisteredWithAttributes(name, "code", "cr-warm-then-dead", "voyage-code-3", 1024, "live");
        CollectionRegistry.lookupWritable(tenantScope, TENANT, name);
        assertThat(CollectionRegistry.isKnown(TENANT, name)).isTrue();

        seedRegistered(successor);   // RDR-229 P3.1: a tombstone names its successor by registry id
        catalogRepo.supersedeCollection(TENANT, name, successor, "");

        assertThatThrownBy(() -> CollectionRegistry.lookupWritable(tenantScope, TENANT, name))
            .isInstanceOfSatisfying(CollectionSupersededException.class,
                e -> assertThat(e.supersededBy()).isEqualTo(successor));
    }

    @Test
    void lookupWritable_aRevivedName_isWritableAgain_becauseTheTombstoneWasNeverCached() {
        String name = "code__cr-revive__voyage-code-3__v1";
        seedRegisteredWithAttributes(name, "code", "cr-revive", "voyage-code-3", 1024, "live");
        seedRegistered("code__cr-revive__voyage-code-3__v2");   // RDR-229 P3.1: a tombstone names its successor by registry id
        catalogRepo.supersedeCollection(TENANT, name, "code__cr-revive__voyage-code-3__v2", "");
        assertThatThrownBy(() -> CollectionRegistry.lookupWritable(tenantScope, TENANT, name))
            .isInstanceOf(CollectionSupersededException.class);

        // An explicit registration clears superseded_by without touching the cache.
        tenantScope.withTenant(TENANT, ctx -> ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "").setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT).and(CATALOG_COLLECTIONS.NAME.eq(name)))
            .execute());

        assertThat(CollectionRegistry.lookupWritable(tenantScope, TENANT, name).isSuperseded()).isFalse();
    }

    @Test
    void requireWritable_anUnregisteredName_isStillTheUnregisteredRefusal_notTheSupersededOne() {
        assertThatThrownBy(() -> tenantScope.withTenant(TENANT,
                ctx -> CollectionRegistry.requireWritable(ctx, TENANT, "code__cr-never__voyage-code-3__v1")))
            .isInstanceOf(UnregisteredCollectionException.class);
    }
}
