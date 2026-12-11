// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.CollectionTupleLock;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;

import java.sql.Connection;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * RDR-229 P4.1 step 5 (nexus-p2m1x.35): while the registry still has its name key, the label-reuse guard is a no-op and a named registration takes no tuple
 * lock ahead of it; it behaves as it did before the early lock. The lock is observed by its effect: a hand session holds the tuple's advisory lock, and a
 * registration that a LATER rule refuses (a user label of the minted form, judged after the guard and before the registration's own tuple lock) either
 * waits for the hand session (an early lock was taken) or is refused at once (none was).
 *
 * <p>The control runs on the store without the name key, where the guard is live and the early lock is taken: the same request waits. So the immediate refusal
 * of the name-key case is the absence of the lock and not a registration that never reaches the point.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41GuardTupleLockNameKeyTest {

    private static final String TENANT = "guard-namekey";
    private static final String MODEL = "bge-base-en-v15-768";
    private static final String NAME_KEY = "guard_namekey_test_uq";
    private static final String OWNER = "namekey-owner";
    /** Of the minted form, so a client registration of it is refused by {@code validateUserLabel}, after the guard. */
    private static final String MINTED_FORM = "c987654321";

    private PostDropWriterEnv env;
    private CatalogRepository repo;
    private ExecutorService pool;

    @BeforeAll
    void start() throws Exception {
        env = PostDropWriterEnv.startLatched();
        repo = new CatalogRepository(env.scope, () -> true, LatchedRename.guard());
        pool = Executors.newCachedThreadPool();
        env.su(ctx -> {
            PgContainerHelper.ensureTenantPartitions(ctx, TENANT);
            return null;
        });
    }

    @AfterAll
    void stop() {
        if (pool != null) pool.shutdownNow();
        if (env != null) env.close();
    }

    @BeforeEach
    void indexAbsentNameKeyAbsent() {
        env.su(ctx -> {
            CollectionMintSupport.dropIndex(ctx);
            dropNameKey(ctx);
            return null;
        });
    }

    @AfterEach
    void removeTheNameKey() {
        env.su(ctx -> {
            dropNameKey(ctx);
            return null;
        });
    }

    private static void dropNameKey(DSLContext ctx) {
        ctx.setSchema("nexus").execute();   // see CollectionMintSupport#dropIndex: the unqualified name must resolve on this connection
        ctx.dropIndexIfExists(DSL.name(NAME_KEY)).execute();
    }

    private static Map<String, Object> registration() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", MINTED_FORM);
        m.put("content_type", "knowledge");
        m.put("owner_id", OWNER);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        return m;
    }

    /** Holds the tuple's advisory lock on a hand session until it is closed; the registration's tuple is (knowledge, OWNER, MODEL, v1). */
    private Connection holdTheTupleLock() throws Exception {
        Connection hand = env.superuserConnection();
        hand.setAutoCommit(false);
        CollectionTupleLock.lockTuple(DSL.using(hand, SQLDialect.POSTGRES), new CollectionTupleLock.Tuple(TENANT, "knowledge", OWNER, MODEL, "v1"));
        return hand;
    }

    @Timeout(120)
    @Test
    void control_withoutTheNameKey_aRegistrationTakesTheTupleLockAheadOfTheRuleThatRefusesIt() throws Exception {
        assertThat(nameKeyStands()).as("non-vacuity: the name key is absent").isFalse();
        Future<?> registration;
        try (Connection hand = holdTheTupleLock()) {
            registration = pool.submit(() -> repo.upsertCollection(TENANT, registration(), true));
            assertThat(PgActivityProbe.waitsOnALock(env.env.pg, "%pg_advisory_xact_lock%"))
                .as("the registration waits for the tuple lock before it is refused: the early lock is taken").isTrue();
            assertThat(registration.isDone()).isFalse();
            hand.rollback();
        }
        assertThatThrownBy(() -> registration.get(60, TimeUnit.SECONDS)).hasRootCauseInstanceOf(IllegalArgumentException.class)
            .hasStackTraceContaining("minted form");
    }

    @Timeout(120)
    @Test
    void withTheNameKey_aRegistrationTakesNoTupleLockAheadOfTheRuleThatRefusesIt() throws Exception {
        env.su(ctx -> {
            ctx.createUniqueIndex(DSL.name(NAME_KEY)).on(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID, CATALOG_COLLECTIONS.NAME).execute();
            return null;
        });
        assertThat(nameKeyStands()).as("non-vacuity: the name key stands").isTrue();
        try (Connection hand = holdTheTupleLock()) {
            Future<?> registration = pool.submit(() -> repo.upsertCollection(TENANT, registration(), true));
            try {
                registration.get(30, TimeUnit.SECONDS);
                throw new AssertionError("the registration of a minted-form label was accepted");
            } catch (TimeoutException waitedForTheLock) {
                throw new AssertionError("the registration waited for the tuple lock: an early lock was taken with the name key present", waitedForTheLock);
            } catch (java.util.concurrent.ExecutionException refused) {
                assertThat(refused).hasRootCauseInstanceOf(IllegalArgumentException.class).hasStackTraceContaining("minted form");
            }
            hand.rollback();
        }
    }

    private boolean nameKeyStands() {
        return env.su(ctx -> ctx.fetchExists(ctx.selectOne().from(DSL.table(DSL.name("pg_catalog", "pg_indexes")))
            .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("indexname"), String.class).eq(NAME_KEY))));
    }
}
