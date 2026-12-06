// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNK_ORPHANED_AT;

import dev.nexus.service.db.CollectionIds;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.testcontainers.containers.PostgreSQLContainer;

import java.net.http.HttpResponse;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.OffsetDateTime;

/**
 * RDR-229 P4.1 Phase 0 (nexus-p2m1x.35, P41-0): a store at P4.1's real starting state, reached by the real engine, for
 * {@code Rdr229PostDropSchemaFixture} and the stage B boot ITs that use it. Public wrapper over the package-private {@link Rdr229RenameEngine}
 * (the rename tests' engine harness, which is {@code Main}'s boot in one JVM) and {@link Rdr229RenameRestartPrecondition#reach}: boot, wait for
 * the stamp moves, restart (the second walk applies the P3.5b changesets), wait for gate 3 to latch ({@code nexus.rdr229_gate_latch}) and for
 * the name-key drop move ({@code rdr229-name-key-drop}) to complete. Nothing is written by hand: the latch row and the completed move are the
 * engine's. The one simulated clause is the harness's (gate 3's PCI coverage, answered at its input; {@link Rdr229RenameEngine}).
 *
 * <p>The order a stage B IT follows: {@link #reach}, seed ({@link #seedWorld}), {@link #stopEngine}, shape the store with
 * {@code Rdr229PostDropSchemaFixture.apply(shape, superuser())}, {@link #restartEngine}, then wait for the completion check's result
 * ({@link #awaitCompletion}) and the boot floor to hold ({@link #awaitBootFloorHeld}) and assert on those. A 2xx of {@code /v1/status} proves nothing
 * here: the status route answers 200 whether or not the completion check could read the schema (a 42703 in the check leaves its result null and
 * the floor closed behind a healthy-looking status).
 */
public final class Rdr229LatchedStore implements AutoCloseable {

    private final Rdr229RenameEngine engine;
    private final java.util.Map<String, String> tokens = new java.util.concurrent.ConcurrentHashMap<>();

    private Rdr229LatchedStore(Rdr229RenameEngine engine) {
        this.engine = engine;
    }

    /** The harness engine, for a test in this package that calls routes ({@code call}) or reads {@code boot_work}. */
    Rdr229RenameEngine engine() {
        return engine;
    }

    /** The bearer token {@link #seedWorld} minted for {@code tenant}; it stays valid across {@link #restartEngine}. */
    public String tokenOf(String tenant) {
        String t = tokens.get(tenant);
        if (t == null) {
            throw new IllegalStateException("no token for tenant " + tenant + ": seedWorld mints it");
        }
        return t;
    }

    /** The seeded rows' names and ids. */
    public record World(String tenant, String live, long liveId, String tombstone, long tombstoneId) { }

    /** Boots the harness engine to P4.1's starting state: gate 3 latched, the name-key drop move complete. Fails (never returns a half state) when it does not get there. */
    public static Rdr229LatchedStore reach() throws Exception {
        return reach(new Rdr229RenameEngine());
    }

    /**
     * {@link #reach()} for the RDR-229 P4.0 stage B gate ITs (nexus-p2m1x.34): the boot floor wired as {@code Main} wires it (collection-scoped
     * routes answer 503 {@code boot_floor} until it holds, and {@code GET /v1/status} reports {@code boot_floor} and {@code rdr229_completion}), and
     * a vector repository behind {@code /v1/vectors} (a fake 384-wide embedder over the latched gate 3), so the vector routes serve instead of
     * answering 503 "not configured".
     */
    public static Rdr229LatchedStore reachServing() throws Exception {
        return reach(new Rdr229RenameEngine().bootFloor(true).vectorServing(true));
    }

    /** {@link #reachServing()} with the tuple space bound, so the engine's drains of the retired aspect queue can move rows onto the {@code aspects} subspace. */
    public static Rdr229LatchedStore reachServingWithTuples() throws Exception {
        return reach(new Rdr229RenameEngine().bootFloor(true).vectorServing(true).tupleSpace(true));
    }

    private static Rdr229LatchedStore reach(Rdr229RenameEngine engine) throws Exception {
        try {
            Rdr229RenameRestartPrecondition.reach(engine).reached().require();
            if (!engine.moveCompleted(Rdr229RenameEngine.DROP_LABEL)) {
                throw new AssertionError("the engine reached readiness NONE but the " + Rdr229RenameEngine.DROP_LABEL + " move is not complete");
            }
        } catch (Throwable t) {
            engine.close();
            throw t;
        }
        return new Rdr229LatchedStore(engine);
    }

    /** The engine's own admin connection (the role the data-move worker and the registering passes use), for a test that runs a worker of its own on the stopped store. */
    public dev.nexus.service.db.AdminConnection admin() {
        return engine.admin;
    }

    /** The installer the engine's walk marked installed: a worker of the test's own needs it, or its preflight says "the library install has not run". */
    public dev.nexus.service.db.DmlUtilsInstaller installer() {
        return engine.installer;
    }

    public PostgreSQLContainer<?> container() {
        return engine.pg;
    }

    /** A new superuser connection to the store, in autocommit (the caller closes it). */
    public Connection superuser() throws SQLException {
        Connection c = engine.pg.createConnection("");
        c.setAutoCommit(true);
        return c;
    }

    /**
     * Seeds one tenant, with the engine up: a live registry row with its document, chunks, manifest row, topics, assignments, taxonomy rows and
     * aspects ({@link Rdr229RenameSeeds#full}), a TOMBSTONED registry row (superseded_by and superseded_by_id naming the live one), and a
     * {@code chunk_orphaned_at} row on one of the live collection's chunks that no manifest row names.
     */
    public World seedWorld(String tenant, String live, String tombstone) throws Exception {
        tokens.put(tenant, engine.newTenant(tenant));
        return engine.su(ctx -> {
            // the tombstone first: the live-tuple UNIQUE admits one live row per tuple, so it is retired (superseded_by set) before the live row exists,
            // and names its successor's id once that exists
            PgContainerHelper.insertCollection(ctx, tenant, tombstone);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, live).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, 1L)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(tombstone)).execute();
            Rdr229RenameSeeds.full(ctx, tenant, live);
            long liveId = CollectionIds.require(ctx, tenant, live);
            long tombstoneId = CollectionIds.require(ctx, tenant, tombstone);
            ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, liveId)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(tombstone)).execute();
            byte[] orphan = ctx.select(CHUNKS.CHASH).from(CHUNKS)
                .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(live))
                .andNotExists(ctx.selectOne().from(CATALOG_DOCUMENT_CHUNKS)
                    .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(CHUNKS.TENANT_ID)).and(CATALOG_DOCUMENT_CHUNKS.CHASH.eq(CHUNKS.CHASH)))
                .limit(1).fetchOne(CHUNKS.CHASH);
            if (orphan == null) {
                throw new IllegalStateException("the seed holds no chunk without a manifest row to orphan");
            }
            ctx.insertInto(CHUNK_ORPHANED_AT, CHUNK_ORPHANED_AT.TENANT_ID, CHUNK_ORPHANED_AT.COLLECTION, CHUNK_ORPHANED_AT.CHASH,
                    CHUNK_ORPHANED_AT.ORPHANED_AT, CHUNK_ORPHANED_AT.EMBEDDING_MODEL, CHUNK_ORPHANED_AT.COLLECTION_ID)
                .values(tenant, live, orphan, OffsetDateTime.now(), PgContainerHelper.collectionModel(ctx, tenant, live), liveId)
                .execute();
            return new World(tenant, live, liveId, tombstone, tombstoneId);
        });
    }

    /**
     * Stops the id-unique-index pass first, waiting for a tick in flight to end (so no {@code CREATE INDEX CONCURRENTLY} is running when this
     * returns, which would deadlock a DROP COLUMN that follows), then the engine, its worker, the completion check and the other passes. The
     * database and its container stay up.
     */
    public void stopEngine() throws InterruptedException {
        engine.stop();
    }

    /** Boots the engine again on the same database (a second {@link #stopEngine} is not needed first). */
    public void restartEngine() throws Exception {
        engine.restart();
    }

    /**
     * The completion check's result, read now (a new sample), or null when the check could not read the store: a sample that throws (a statement
     * naming a column the shape dropped raises 42703) publishes nothing.
     */
    public dev.nexus.service.datamove.CompletionCheck.Result completion() {
        return engine.completion();
    }

    /** Samples the completion check every 200 ms until it answers a result or {@code timeout} passes; the result, or null when it never did. */
    public dev.nexus.service.datamove.CompletionCheck.Result awaitCompletion(java.time.Duration timeout) throws InterruptedException {
        long deadline = System.nanoTime() + timeout.toNanos();
        while (true) {
            var r = completion();
            if (r != null || System.nanoTime() >= deadline) {
                return r;
            }
            Thread.sleep(200);
        }
    }

    /** Whether the boot floor holds now, from the check's latest sample (the latch plus the drop move and changeset records). */
    public boolean bootFloorHeld() {
        engine.completion();
        return engine.floorState().held();
    }

    /** Polls {@link #bootFloorHeld} every 200 ms until it holds or {@code timeout} passes; whether it held. */
    public boolean awaitBootFloorHeld(java.time.Duration timeout) throws InterruptedException {
        return Rdr229RenameEngine.await(timeout, this::bootFloorHeld);
    }

    /**
     * RDR-229 P4.0 stage B: from the next {@link #restartEngine}, the engine reads gate 3's PCI clause from {@code source} (a real
     * {@code PciReconciler#gate3Source()}), not the harness's simulation of it. {@code null} goes back to the simulation.
     */
    public void useGate3Source(dev.nexus.service.datamove.CompletionCheck.Gate3Source source) {
        engine.gate3Source(source);
    }

    /** {@code GET /v1/status} (unauthenticated), parsed: {@code boot_floor}, {@code rdr229_completion}, {@code boot_work} and the rest. */
    public com.fasterxml.jackson.databind.JsonNode status() throws Exception {
        return engine.status();
    }

    /** {@code GET /v1/status} (unauthenticated): the HTTP status the engine answers now. */
    public int statusCode() throws Exception {
        HttpResponse<String> r = engine.call("GET", "/v1/status", null, null);
        return r.statusCode();
    }

    /**
     * Polls {@code GET /v1/status} every 200 ms until it answers 2xx or {@code timeout} passes, and returns the last status seen (-1 when the
     * engine was not reachable): a boot IT waits for the engine here before it asserts, so it does not race the listener.
     */
    public int awaitStatus2xx(java.time.Duration timeout) throws InterruptedException {
        long deadline = System.nanoTime() + timeout.toNanos();
        int last = -1;
        while (true) {
            try {
                last = statusCode();
                if (last >= 200 && last < 300) {
                    return last;
                }
            } catch (Exception e) {
                last = -1;
            }
            if (System.nanoTime() >= deadline) {
                return last;
            }
            Thread.sleep(200);
        }
    }

    @Override
    public void close() {
        engine.close();
    }

    /** A typed context over {@code su}, for a test that reads the store. */
    public static DSLContext ctx(Connection su) {
        return DSL.using(su, SQLDialect.POSTGRES);
    }
}
