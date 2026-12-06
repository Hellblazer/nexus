// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

import dev.nexus.service.datamove.CompletionCheck;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.CollectionIds;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.sql.Connection;
import java.util.function.Function;

/**
 * RDR-229 P4.1 A3b (nexus-p2m1x.35): the store the converted writers run on, the schema P4.1 leaves (every drop-list column gone, POST5, with
 * the fixture's stale statement triggers dropped as {@link ImportTestEnv#startPostDrop} does). A writer that still names a dropped column
 * fails here with 42703 (undefined_column); a converted one writes its row by id. The repositories are built over the service role's pool and
 * a {@link TenantScope}, as the engine builds them, and a test seeds with the superuser's typed jOOQ.
 */
public final class PostDropWriterEnv implements AutoCloseable {

    final ImportTestEnv env;
    public final TenantScope scope;

    private PostDropWriterEnv(ImportTestEnv env) {
        this.env = env;
        this.scope = new TenantScope(env.ds);
    }

    /** POST5 as P4.1 leaves it: the registry's {@code superseded_by} is gone, so a statement that names it fails 42703. No stand-in column, no latch row. */
    public static PostDropWriterEnv start() throws Exception {
        return new PostDropWriterEnv(ImportTestEnv.startPostDrop(Rdr229PostDropSchemaFixture.Shape.POST5));
    }

    /** POST2 as the drop move's real on_complete leaves it: the chunk family has lost its name columns, the registry's {@code superseded_by} and the other eleven remain. */
    public static PostDropWriterEnv startPost2() throws Exception {
        return new PostDropWriterEnv(ImportTestEnv.startPostDrop(Rdr229PostDropSchemaFixture.Shape.POST2));
    }

    /**
     * The stamped PRE-drop store, served: every name column is still there and the drop move's real on_complete has not run, so a test can run it ({@link #superuserConnection}
     * with {@code P41RealDrop.apply}) while the engine's writers are mid-transaction.
     */
    public static PostDropWriterEnv startPreDrop() throws Exception {
        return new PostDropWriterEnv(ImportTestEnv.startStampedPreDrop());
    }

    /**
     * The store the REAL step 4 leaves ({@link ImportTestEnv#startAfterRealStep4}: the ten changesets applied by the migrator, not the fixture's stand-in), with the engine's
     * gate 3 latch row. A writer that names a column step 4 dropped fails 42703 on it.
     */
    public static PostDropWriterEnv startAfterRealStep4() throws Exception {
        PostDropWriterEnv e = new PostDropWriterEnv(ImportTestEnv.startAfterRealStep4());
        e.su(ctx -> {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
            return null;
        });
        return e;
    }

    /** A new superuser connection (autocommit on), the caller's to close. */
    public Connection superuserConnection() throws java.sql.SQLException {
        Connection c = env.pg.createConnection("");
        c.setAutoCommit(true);
        return c;
    }

    /** {@link #start}: kept for the tests that named it for the store with no stand-in column. */
    public static PostDropWriterEnv startBare() throws Exception {
        return start();
    }

    /**
     * {@link #start} with the engine's gate 3 latch row, which the fixture shapes the store without (applyShapeOnly) and the store P4.1 leaves has. The
     * registry's text column is NOT put back: the writers and the registry reads run on the schema as it is, and a read or write of the column fails 42703.
     */
    public static PostDropWriterEnv startLatched() throws Exception {
        PostDropWriterEnv e = start();
        e.su(ctx -> {
            CompletionCheck.insertLatch(ctx, CompletionCheck.GATE3, "test-engine", false);
            return null;
        });
        return e;
    }

    /** A live registry row by id-era columns only, the way a stamped store holds it: its own owner, and no text column to set. */
    public long registry(String tenant, String name, String owner) {
        return su(ctx -> {
            ctx.insertInto(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.TENANT_ID, tenant).set(CATALOG_COLLECTIONS.NAME, name)
                .set(CATALOG_COLLECTIONS.CONTENT_TYPE, "knowledge").set(CATALOG_COLLECTIONS.OWNER_ID, owner)
                .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, "minilm-l6-v2-384").set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
                .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").execute();
            return ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(name))
                .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        });
    }

    /** Runs {@code body} on a superuser connection (autocommit), for seeding and for reading rows past RLS. */
    public <T> T su(Function<DSLContext, T> body) {
        try (Connection c = env.pg.createConnection("")) {
            c.setAutoCommit(true);
            return body.apply(DSL.using(c, SQLDialect.POSTGRES));
        } catch (java.sql.SQLException e) {
            throw new IllegalStateException(e);
        }
    }

    /** Registers {@code name} for {@code tenant} and returns its id. */
    public long collection(String tenant, String name) {
        return su(ctx -> {
            PgContainerHelper.insertCollection(ctx, tenant, name);
            PgContainerHelper.ensureTenantPartitions(ctx, tenant);
            return CollectionIds.require(ctx, tenant, name);
        });
    }

    /**
     * A 768-wide chunk of {@code collectionId} (the registry's model stamped from its row), by id alone: the seed helpers of
     * {@link PgContainerHelper} write the chunk's name column, which this store no longer has.
     */
    public void chunk(String tenant, long collectionId, String chashHex) {
        su(ctx -> {
            String model = ctx.select(CATALOG_COLLECTIONS.EMBEDDING_MODEL).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(collectionId)).fetchOne(CATALOG_COLLECTIONS.EMBEDDING_MODEL);
            return ctx.insertInto(CHUNKS)
                .set(CHUNKS.TENANT_ID, tenant)
                .set(CHUNKS.CHASH, Chash.fromHex(chashHex).toBytes())
                .set(CHUNKS.EMBEDDING_MODEL, model)
                .set(CHUNKS.COLLECTION_ID, collectionId)
                .set(CHUNKS.CHUNK_TEXT, "seed " + chashHex)
                .set(CHUNKS.EMBEDDING_768, Vector.of(new float[768]))
                .execute();
        });
    }

    /** A catalog document {@code tumbler} (the aspect and highlight tables key into it). */
    public void document(String tenant, String tumbler) {
        su(ctx -> ctx.insertInto(CATALOG_DOCUMENTS)
            .set(CATALOG_DOCUMENTS.TENANT_ID, tenant)
            .set(CATALOG_DOCUMENTS.TUMBLER, tumbler)
            .set(CATALOG_DOCUMENTS.TITLE, "fixture " + tumbler)
            .onConflict(CATALOG_DOCUMENTS.TENANT_ID, CATALOG_DOCUMENTS.TUMBLER).doNothing().execute());
    }

    @Override
    public void close() {
        env.close();
    }
}
