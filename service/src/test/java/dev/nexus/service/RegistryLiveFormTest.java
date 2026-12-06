// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.datamove.BootedSchema;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.RegistryLive;
import dev.nexus.service.db.RenameGuard;
import dev.nexus.service.db.ReembedJobRepository;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.nexus.tables.CatalogCollections;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.UUID;
import java.util.function.Function;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34, cat2; linda's correction of the unconditional id predicate): the registry's "live" is {@link RegistryLive}'s
 * form, the id alone from gate 3's latch and {@code superseded_by = '' AND superseded_by_id IS NULL} before it. The boot floor is HTTP-only, so the
 * workers (the re-embed runner, the ghost sweep, the registry's cache-miss reads) read this predicate on a store that has not latched, where a
 * tombstone the stamp has not reached (superseded_by set, superseded_by_id NULL) must not read live. On the schema P4.1 leaves ({@code superseded_by}
 * gone) the id form is the only one that runs.
 *
 * <p>The store: the registry's name keys and the CHECK on its two columns are dropped (the state before the stamp and the P3.7 key drop), and the label
 * {@code SHARED} is held by a live row and by a NEWER tombstone with no id, so a reader that takes the newest row of the label, or that calls the
 * unstamped tombstone live, answers the wrong row. Nothing is bound: the form comes from the database, so the store is moved through its states. Ordered:
 * unlatched first; the latch row with no CHECK; the latch row with the CHECK not valid; the latch row with the CHECK valid (the id form, reached by the
 * bounded re-read, not a reset); then POST5 ({@link RegistryLivePost5Test}, a stamped store). Every assertion reads a row.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class RegistryLiveFormTest {

    private static final String TENANT = "reg-live-form";
    private static final String SVC_ROLE = "svc_reg_live_form";
    private static final String SVC_PASS = "svc_reg_live_form_pass";
    private static final String SHARED = "knowledge__rlfshared__minilm-l6-v2-384__v1";
    private static final String OTHER = "knowledge__rlfother__minilm-l6-v2-384__v1";
    private static final String DEAD = "knowledge__rlfdead__minilm-l6-v2-384__v1";

    private static final org.jooq.Table<?> LATCH = DSL.table(DSL.name("nexus", "rdr229_gate_latch"));
    private static final org.jooq.Field<String> LATCH_GATE = DSL.field(DSL.name("gate"), String.class);

    private PostgreSQLContainer<?> pg;
    private HikariDataSource svcDs;
    private TenantScope scope;
    private long liveId;
    private long tombstoneId;
    private long otherId;
    private final UUID job = UUID.nameUUIDFromBytes("rlf-job".getBytes());

    @BeforeAll
    void start() throws Exception {
        pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            PgContainerHelper.installTestObjectsAfterProductSchema(su);
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
        }
        su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            // the state before the stamp is done and the name keys are replaced: a label may be held by two rows, and a row may name its
            // successor by label alone
            RegistryRenameSupport.dropForeignKeysOntoTheRegistry(ctx);
            for (String con : List.of("catalog_collections_pk", "catalog_collections_tenant_name_model_uq", "catalog_collections_superseded_by_id_check")) {
                ctx.alterTable(DSL.table(DSL.name("nexus", "catalog_collections"))).dropConstraintIfExists(DSL.name(con)).execute();
            }
            for (String con : List.of("reembed_jobs_source_collection_id_check", "reembed_jobs_target_collection_id_check",
                    "reembed_jobs_source_collection_id_not_null")) {
                ctx.alterTable(DSL.table(DSL.name("nexus", "reembed_jobs"))).dropConstraintIfExists(DSL.name(con)).execute();
            }
            PgContainerHelper.insertCollection(ctx, TENANT, SHARED);
            liveId = CollectionIds.require(ctx, TENANT, SHARED);
            PgContainerHelper.insertCollection(ctx, TENANT, OTHER);
            otherId = CollectionIds.require(ctx, TENANT, OTHER);
            // the tombstone: a second row of the label, newer, retired by label text with no id
            ctx.insertInto(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                    CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                    CATALOG_COLLECTIONS.LIFECYCLE_STATE, CATALOG_COLLECTIONS.DIMENSION, CATALOG_COLLECTIONS.SUPERSEDED_BY)
                .select(DSL.select(CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME, CATALOG_COLLECTIONS.CONTENT_TYPE,
                        CATALOG_COLLECTIONS.OWNER_ID, CATALOG_COLLECTIONS.EMBEDDING_MODEL, CATALOG_COLLECTIONS.MODEL_VERSION,
                        CATALOG_COLLECTIONS.LIFECYCLE_STATE, CATALOG_COLLECTIONS.DIMENSION, DSL.val(DEAD))
                    .from(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(liveId)))
                .execute();
            tombstoneId = ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(SHARED))
                .and(CATALOG_COLLECTIONS.SUPERSEDED_BY.ne("")).fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
            OffsetDateTime now = OffsetDateTime.now();
            ctx.insertInto(REEMBED_JOBS).set(REEMBED_JOBS.TENANT_ID, TENANT).set(REEMBED_JOBS.JOB_ID, job).set(REEMBED_JOBS.STATE, "planned")
                .set(REEMBED_JOBS.STARTED_AT, now).set(REEMBED_JOBS.UPDATED_AT, now)
                .set(REEMBED_JOBS.SOURCE_COLLECTION, SHARED).set(REEMBED_JOBS.TARGET_COLLECTION, OTHER).execute();
            return null;
        });
        assertThat(tombstoneId).as("setup: the label is held by a second, newer row").isGreaterThan(liveId);
        var config = new HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(4);
        config.setAutoCommit(true);
        svcDs = new HikariDataSource(config);
        scope = new TenantScope(svcDs);
        RegistryLive.resetForTest();
    }

    @AfterEach
    void evict() {
        CollectionRegistry.evictAll();
    }

    @AfterAll
    void stop() {
        if (svcDs != null) svcDs.close();
        if (pg != null) pg.stop();
    }

    /** {@code pg_constraint.convalidated} of the registry CHECK (typed DDL cannot say NOT VALID or VALIDATE; a superuser may write the catalog). */
    private static void setValidated(DSLContext ctx, boolean validated) {
        ctx.update(DSL.table(DSL.name("pg_catalog", "pg_constraint"))).set(DSL.field(DSL.name("convalidated"), Boolean.class), validated)
            .where(DSL.field(DSL.name("conname"), String.class).eq("catalog_collections_superseded_by_id_check")).execute();
    }

    private <T> T su(Function<DSLContext, T> work) {
        try (Connection c = pg.createConnection("")) {
            c.setAutoCommit(true);
            return work.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    private List<Long> liveIds() {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CollectionRegistry.notSuperseded())
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private List<Long> liveIdsByAlias() {
        return su(ctx -> {
            CatalogCollections c = CATALOG_COLLECTIONS.as("rlf");
            return ctx.select(c.COLLECTION_ID).from(c).where(c.TENANT_ID.eq(TENANT)).and(CollectionIds.live(c)).orderBy(c.COLLECTION_ID).fetch(c.COLLECTION_ID);
        });
    }

    // ---- unlatched ----------------------------------------------------------------------------------------------------

    @Test @Order(1)
    void unlatched_theUnstampedTombstoneIsNotLive_underEitherForm() {
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).as("no latch row, no CHECK: the two-column form").isFalse();
        assertThat(liveIds()).as("notSuperseded").containsExactly(liveId, otherId);
        assertThat(liveIdsByAlias()).as("CollectionIds.live over an alias").containsExactly(liveId, otherId);
    }

    @Test @Order(2)
    void unlatched_registryLookupResolvesTheLiveRow() {
        CollectionRegistry.evictAll();
        var row = CollectionRegistry.lookup(scope, TENANT, SHARED);
        assertThat(row.collectionId()).as("the live row, not the newer unstamped tombstone").isEqualTo(liveId);
        assertThat(row.supersededBy()).isEmpty();
    }

    @Test @Order(3)
    void unlatched_getCollectionResolvesTheLiveRow() {
        var repo = new CatalogRepository(scope, Gate3.never(), RenameGuard.open());
        var got = repo.getCollection(TENANT, SHARED);
        assertThat(got).isNotNull();
        assertThat(((Number) got.get("collection_id")).longValue()).as("the live row of the label").isEqualTo(liveId);
        assertThat(String.valueOf(got.get("superseded_by")).replace("null", "")).isEmpty();
    }

    /**
     * A job's UPDATE never changes a stored id (chash 8ae74df363; 7e28b840c8: the runner skips a job with a NULL end until the data
     * move rdr229-stamp-reembed_jobs stamps it), so an end that is NULL stays NULL here, under the two-column form too. The move's own
     * fill is asserted by Rdr229AspOpsUnstampedUpdateTest; this label is held by two rows, which a by-name stamp would refuse.
     */
    @Test @Order(4)
    void unlatched_aJobRowWithNoStoredId_staysUnstampedAfterAnUpdate() {
        var jobs = new ReembedJobRepository(scope, Gate3.never());
        assertThat(jobs.setLastError(TENANT, job, "planned", "stamp me")).isTrue();
        var ids = su(ctx -> ctx.select(REEMBED_JOBS.SOURCE_COLLECTION_ID, REEMBED_JOBS.TARGET_COLLECTION_ID).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(REEMBED_JOBS.JOB_ID.eq(job)).fetchOne());
        assertThat(ids.value1()).as("source: an update does not stamp it").isNull();
        assertThat(ids.value2()).as("target: an update does not stamp it").isNull();
    }

    /** The reason for the two-column form: the id alone calls that tombstone live, and the newer row wins the label. */
    @Test @Order(5)
    void theIdAloneWouldGetItWrong_untilTheStampIsDone() {
        var idAlone = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID.isNull())
            .orderBy(CATALOG_COLLECTIONS.COLLECTION_ID).fetch(CATALOG_COLLECTIONS.COLLECTION_ID));
        assertThat(idAlone).as("the id form on an unstamped store").containsExactly(liveId, otherId, tombstoneId);
        assertThat(liveIds()).as("what the engine reads here").containsExactly(liveId, otherId);
    }

    // ---- the latch, then the CHECK ------------------------------------------------------------------------------------

    /** The latch row alone does not switch the form: the CHECK is what makes the id column exact. */
    @Test @Order(6)
    void aLatchRowWithNoCheck_keepsTheTwoColumnForm() {
        su(ctx -> ctx.insertInto(LATCH).columns(LATCH_GATE, DSL.field(DSL.name("latched_at"), OffsetDateTime.class), DSL.field(DSL.name("engine_version"), String.class))
            .values("gate3", OffsetDateTime.now(), "test").execute());
        RegistryLive.resetForTest();
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).isFalse();
        assertThat(liveIds()).containsExactly(liveId, otherId);
        assertThat(CollectionRegistry.lookup(scope, TENANT, SHARED).collectionId()).isEqualTo(liveId);
    }

    @Test @Order(7)
    void aLatchRowAndACheckNotValid_keepsTheTwoColumnForm() {
        su(ctx -> {
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, liveId)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tombstoneId)).execute();   // the stamp reaches it
            // typed DDL has no NOT VALID: add it (it holds, the stamp has reached every row), then mark it not validated as the migration leaves it
            Field<String> supersededBy = DSL.field(DSL.name("superseded_by"), String.class);
            Field<Long> supersededById = DSL.field(DSL.name("superseded_by_id"), Long.class);
            ctx.alterTable(DSL.table(DSL.name("nexus", "catalog_collections")))
                .add(DSL.constraint(DSL.name("catalog_collections_superseded_by_id_check"))
                    .check(supersededBy.eq("").and(supersededById.isNull()).or(supersededBy.ne("").and(supersededById.isNotNull())))).execute();
            setValidated(ctx, false);
            return null;
        });
        RegistryLive.resetForTest();
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).isFalse();
        assertThat(liveIds()).containsExactly(liveId, otherId);
    }

    /** The latch row and the CHECK valid: the id alone decides. Reached by the bounded re-read, with no reset. */
    @Test @Order(8)
    void fromTheLatchWithAValidCheck_theIdAloneDecides() throws Exception {
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).as("read just now, and false").isFalse();
        su(ctx -> {
            setValidated(ctx, true);   // what VALIDATE CONSTRAINT leaves
            return null;
        });
        long deadline = System.nanoTime() + java.util.concurrent.TimeUnit.SECONDS.toNanos(5);
        while (!this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx)) && System.nanoTime() < deadline) {
            Thread.sleep(100);
        }
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).as("the re-read of a false answer finds the valid CHECK within the bound").isTrue();
        assertThat(this.<Boolean>su(ctx -> RegistryLive.writeIdOnly(ctx))).as("reads go by the id, but the column and its CHECK are still there: writers keep writing both").isFalse();
        assertThat(liveIds()).containsExactly(liveId, otherId);
        assertThat(liveIdsByAlias()).containsExactly(liveId, otherId);
        assertThat(CollectionRegistry.lookup(scope, TENANT, SHARED).collectionId()).isEqualTo(liveId);
        String sql = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(CollectionRegistry.notSuperseded()).getSQL());
        assertThat(sql).as("the rendered predicate no longer names the column").doesNotContain("\"superseded_by\"");
    }

    /** Once true it stays true: the latch never unsets, so a lost latch row does not send the statements back to a column P4.1 drops. */
    @Test @Order(9)
    void onceTrueItStaysTrue() {
        su(ctx -> ctx.deleteFrom(LATCH).execute());
        assertThat(this.<Boolean>su(ctx -> RegistryLive.readIdOnly(ctx))).isTrue();
        assertThat(this.<Boolean>su(ctx -> RegistryLive.writeIdOnly(ctx))).as("still: the column is there").isFalse();
    }
}
