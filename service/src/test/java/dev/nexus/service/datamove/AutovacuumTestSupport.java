// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.IdKeyIndexProbe;
import dev.nexus.service.PgContainerHelper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;

/**
 * What the swap-autovacuum tests share: the server setting they change ({@code ALTER SYSTEM}, behind {@link PgContainerHelper}'s validating helpers), the
 * way a REAL autovacuum worker is made to hold a {@code nexus.chunks} leaf or {@code nexus.topic_assignments}, and the client transactions that hold a
 * lock beside it.
 *
 * <p><b>How the autovacuum is made to hold a leaf.</b> The server runs {@code autovacuum_naptime=1}. A tenant's 1500 chunks are written into their leaf and
 * deleted (dead tuples) while every leaf's autovacuum is off ({@link #deadTuplesInOneLeaf}), and then every leaf is given {@code autovacuum_vacuum_threshold=0},
 * {@code autovacuum_vacuum_scale_factor=0}, {@code autovacuum_vacuum_cost_delay=100} and {@code autovacuum_vacuum_cost_limit=1} and switched on
 * for that one relation ({@link #crawlingAutovacuum}): its worker is launched on the next nap and sleeps after nearly every page, so it
 * keeps the relation for a long while. {@link #cancelCrawl} switches its autovacuum off from the superuser: that ALTER TABLE asks for SHARE UPDATE EXCLUSIVE,
 * waits {@code deadlock_timeout} and PostgreSQL cancels the autovacuum that blocks it.
 *
 * <p>Every {@code su} is a superuser connection in autocommit on the database under test.
 */
public final class AutovacuumTestSupport {

    private static final int BULK_CHUNKS = 1_500;
    /** Assignment rows written at {@code fillfactor=10}: a few rows a page, so the vacuum has enough pages to stay on the table. */
    private static final int BULK_ASSIGNMENTS = 300;
    private static final String ASSIGNMENTS = "topic_assignments";
    private static final List<String> CRAWL_OPTIONS = List.of("autovacuum_enabled", "autovacuum_vacuum_threshold", "autovacuum_vacuum_scale_factor",
        "autovacuum_vacuum_cost_delay", "autovacuum_vacuum_cost_limit", "fillfactor");

    private AutovacuumTestSupport() { /* static */ }

    static void alterSystemSet(Connection su, String setting, int value) throws Exception {
        PgContainerHelper.alterSystemSet(su, setting, value);
    }

    static void alterSystemReset(Connection su, String setting) throws Exception {
        PgContainerHelper.alterSystemReset(su, setting);
    }

    private static DSLContext ctx(Connection su) {
        return DSL.using(su, SQLDialect.POSTGRES);
    }

    private static List<String> chunkLeaves(Connection su) {
        return IdKeyIndexProbe.leaves(ctx(su), IdKeyIndexProbe.CHUNKS).stream().map(Rdr229SwapMovesFixtures::bare).toList();
    }

    private static void setOptions(Connection su, String relation, Map<String, String> options) throws Exception {
        PgContainerHelper.setTableStorageParams(su, DataMoveIntegrationBase.table("nexus", relation), options);
    }

    private static void setLeaves(Connection su, Map<String, String> options) throws Exception {
        for (String leaf : chunkLeaves(su)) {
            setOptions(su, leaf, options);
        }
    }

    private static List<String> hashes(String tag, int count) throws Exception {
        List<String> hashes = new ArrayList<>(count);
        for (int i = 0; i < count; i++) {
            hashes.add(HexFormat.of().formatHex(java.security.MessageDigest.getInstance("SHA-256").digest(("av-" + tag + "-" + i).getBytes())));
        }
        return hashes;
    }

    /** One chunk per hash for {@code tenant} under one new collection, which is returned. */
    private static String writeChunks(Connection su, String tenant, List<String> hashes) {
        String collection = StampMoveSeeds.collection(tenant, 0);
        PgContainerHelper.insertCollection(ctx(su), tenant, collection, StampMoveSeeds.BGE);
        insertInto(su, tenant, collection, hashes);
        return collection;
    }

    private static void insertInto(Connection su, String tenant, String collection, List<String> hashes) {
        List<String> texts = new ArrayList<>();
        List<float[]> vectors = new ArrayList<>();
        List<Map<String, Object>> metas = new ArrayList<>();
        for (int i = 0; i < hashes.size(); i++) {
            texts.add("text " + i);
            float[] v = new float[768];
            java.util.Arrays.fill(v, 0.125f);
            v[i % 768] += 0.01f * (1 + i / 768);
            vectors.add(v);
            metas.add(Map.of());
        }
        PgContainerHelper.insertChunks(ctx(su), tenant, collection, hashes, texts, vectors, metas);
    }

    /** Waits until the server's statistics count dead tuples in {@code relation}: they reach the view a moment after the delete. */
    private static void awaitDeadTuples(Connection su, String relation) throws Exception {
        var dead = DSL.field(DSL.name("n_dead_tup"), Long.class);
        long end = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        while (System.nanoTime() < end) {
            if (ctx(su).fetchExists(DSL.table(DSL.name("pg_catalog", "pg_stat_all_tables")),
                    DSL.field(DSL.name("schemaname"), String.class).eq("nexus")
                        .and(DSL.field(DSL.name("relname"), String.class).eq(relation)).and(dead.gt(0L)))) {
                return;
            }
            Thread.sleep(250);
        }
        throw new AssertionError("the server counted no dead tuples in nexus." + relation + " after the delete");
    }

    /**
     * Writes and deletes {@link #BULK_CHUNKS} chunks of {@code tenant}: dead tuples in that tenant's leaf, whose autovacuum is off until
     * {@link #crawlingAutovacuum}. Returns the leaf.
     */
    public static String deadTuplesInOneLeaf(Connection su, String tenant, String tag) throws Exception {
        writeChunks(su, tenant, hashes(tag, BULK_CHUNKS));
        setLeaves(su, Map.of("autovacuum_enabled", "false"));
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var t = DSL.table(DSL.name("nexus", "chunks")).as("t");
        String leaf = ctx(su).select(DSL.field(DSL.name("c", "relname"), String.class)).from(t)
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("t", "tableoid"))))
            .where(DSL.field(DSL.name("t", "tenant_id"), String.class).eq(tenant)).limit(1).fetchOne(0, String.class);
        ctx(su).deleteFrom(DSL.table(DSL.name("nexus", "chunks"))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).execute();
        awaitDeadTuples(su, leaf);
        return leaf;
    }

    /**
     * Dead tuples again in the leaf {@link #deadTuplesInOneLeaf} made for {@code tenant}, under the collection it made: {@link #BULK_CHUNKS} new chunks
     * written and deleted, with every leaf's autovacuum off. For a scenario whose leaf must exist, keyed, before the swap and still be dirty when the
     * crawl starts after it (the swap's and the validations' reads prune the first dead tuples; nexus-hnpy4).
     */
    public static void deadTuplesAgain(Connection su, String tenant, String tag, String leaf) throws Exception {
        setLeaves(su, Map.of("autovacuum_enabled", "false"));
        insertInto(su, tenant, StampMoveSeeds.collection(tenant, 0), hashes(tag, BULK_CHUNKS));
        ctx(su).deleteFrom(DSL.table(DSL.name("nexus", "chunks"))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).execute();
        awaitDeadTuples(su, leaf);
    }

    /**
     * Writes and deletes {@link #BULK_ASSIGNMENTS} assignment rows of {@code tenant}: dead tuples in {@code nexus.topic_assignments}, a table both drop
     * moves lock that is not in the chunk tree. Its autovacuum, and every leaf's, is off until {@link #crawlingAutovacuum}. Returns the table's name.
     */
    static String deadTuplesInAssignments(Connection su, String tenant, String tag) throws Exception {
        setOptions(su, ASSIGNMENTS, Map.of("autovacuum_enabled", "false", "fillfactor", "10"));
        List<String> hashes = hashes(tag, BULK_ASSIGNMENTS);
        String collection = writeChunks(su, tenant, hashes);
        setLeaves(su, Map.of("autovacuum_enabled", "false"));
        Long collectionId = StampMoveSeeds.id(ctx(su), tenant, collection);
        var topics = dev.nexus.service.jooq.nexus.Tables.TOPICS;
        long topic = ctx(su).insertInto(topics).set(topics.TENANT_ID, tenant).set(topics.LABEL, "av " + tag)
            .set(topics.COLLECTION, collection).set(topics.COLLECTION_ID, collectionId)
            .set(topics.CREATED_AT, java.time.OffsetDateTime.parse("2026-11-12T10:15:30Z")).returning(topics.ID).fetchOne(topics.ID);
        for (String hash : hashes) {
            ctx(su).insertInto(DSL.table(DSL.name("nexus", ASSIGNMENTS)))
                .set(DSL.field(DSL.name("tenant_id"), String.class), tenant)
                .set(DSL.field(DSL.name("doc_id"), byte[].class), HexFormat.of().parseHex(hash))
                .set(DSL.field(DSL.name("topic_id"), Long.class), topic)
                .set(DSL.field(DSL.name("source_collection"), String.class), collection)
                .set(DSL.field(DSL.name("source_collection_id"), Long.class), collectionId)
                .set(DSL.field(DSL.name("embedding_model"), String.class), StampMoveSeeds.BGE)
                .execute();
        }
        ctx(su).deleteFrom(DSL.table(DSL.name("nexus", ASSIGNMENTS))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).execute();
        awaitDeadTuples(su, ASSIGNMENTS);
        return ASSIGNMENTS;
    }

    /** {@code leaf}'s autovacuum on and crawling; returns the worker's pid once it holds the relation (fails the test when none does within two minutes). */
    public static int crawlingAutovacuum(Connection su, String leaf) throws Exception {
        alterSystemSet(su, "autovacuum_naptime", 1);
        var options = new LinkedHashMap<String, String>();
        options.put("autovacuum_enabled", "true");
        options.put("autovacuum_vacuum_threshold", "0");
        options.put("autovacuum_vacuum_scale_factor", "0");
        options.put("autovacuum_vacuum_cost_delay", "100");
        options.put("autovacuum_vacuum_cost_limit", "1");
        setOptions(su, leaf, options);
        long end = System.nanoTime() + Duration.ofMinutes(2).toNanos();
        while (System.nanoTime() < end) {
            var pids = autovacuumPidsOn(su, leaf);
            if (!pids.isEmpty()) {
                return pids.iterator().next();
            }
            Thread.sleep(250);
        }
        throw new AssertionError("no autovacuum worker held nexus." + leaf + " within two minutes: the crawl could not be made");
    }

    /** The pids of the autovacuum workers that hold a granted lock on {@code leaf} now. */
    public static Set<Integer> autovacuumPidsOn(Connection su, String leaf) {
        var l = DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l");
        var a = DSL.table(DSL.name("pg_catalog", "pg_stat_activity")).as("a");
        var c = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var pid = DSL.field(DSL.name("l", "pid"), Integer.class);
        return new TreeSet<>(ctx(su).select(pid).from(l)
            .join(a).on(DSL.field(DSL.name("a", "pid")).eq(DSL.field(DSL.name("l", "pid"))))
            .join(c).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("l", "relation"))))
            .where(DSL.field(DSL.name("l", "granted"), Boolean.class).isTrue())
            .and(DSL.field(DSL.name("a", "backend_type"), String.class).eq("autovacuum worker"))
            .and(DSL.field(DSL.name("c", "relname"), String.class).eq(leaf)).fetch(pid));
    }

    /** Ends the crawl on {@code relation}: its autovacuum off, which cancels the worker that holds it (see the class note). */
    public static void cancelCrawl(Connection su, String relation) throws Exception {
        setOptions(su, relation, Map.of("autovacuum_enabled", "false"));
    }

    /** The naptime and the storage parameters back to the server's defaults: a test's {@code @AfterEach}, safe when it set none. */
    public static void restore(Connection su) throws Exception {
        alterSystemReset(su, "autovacuum_naptime");
        List<String> relations = new ArrayList<>(chunkLeaves(su));
        relations.add(ASSIGNMENTS);
        for (String relation : relations) {
            PgContainerHelper.resetTableStorageParams(su, DataMoveIntegrationBase.table("nexus", relation), CRAWL_OPTIONS.toArray(String[]::new));
        }
    }

    // ── the client transactions that hold a lock: {@code c} is a session of the caller's, not in autocommit ─────────────

    /** A plain read of {@code nexus.relation}: ACCESS SHARE on it (and, of a partitioned table, on its partitions) until the transaction ends. */
    static void read(Connection c, String relation) {
        ctx(c).select(DSL.one()).from(DSL.table(DSL.name("nexus", relation))).limit(1).fetch();
    }

    /** A locking read of {@code nexus.relation}: ROW SHARE until the transaction ends. */
    static void readForShare(Connection c, String relation) {
        ctx(c).select(DSL.one()).from(DSL.table(DSL.name("nexus", relation))).limit(1).forShare().fetch();
    }

    /** A write to {@code nexus.relation} that matches no row: ROW EXCLUSIVE until the transaction ends. */
    static void write(Connection c, String relation) {
        var tenant = DSL.field(DSL.name("tenant_id"), String.class);
        ctx(c).update(DSL.table(DSL.name("nexus", relation))).set(tenant, tenant).where(tenant.eq("av-no-such-tenant")).execute();
    }

    /**
     * Runs {@code lock} (a client's first statement: a read or a write) {@code into} the wait, once {@code poll} has seen a session waiting for ACCESS
     * EXCLUSIVE: its transaction starts after the drop has asked for its locks, its lock queues behind that request and is granted when the drop gives
     * up. The future ends when the statement returns.
     */
    static java.util.concurrent.CompletableFuture<Void> onceADropWaits(Connection poll, Duration into, Runnable lock) {
        return java.util.concurrent.CompletableFuture.runAsync(() -> {
            var waiting = DSL.field(DSL.name("granted"), Boolean.class).isFalse()
                .and(DSL.field(DSL.name("mode"), String.class).eq("AccessExclusiveLock"));
            long end = System.nanoTime() + Duration.ofSeconds(30).toNanos();
            while (!ctx(poll).fetchExists(DSL.table(DSL.name("pg_catalog", "pg_locks")), waiting)) {
                if (System.nanoTime() > end) {
                    throw new AssertionError("no session ever waited for ACCESS EXCLUSIVE");
                }
                try {
                    Thread.sleep(5);
                } catch (InterruptedException e) {
                    throw new IllegalStateException(e);
                }
            }
            try {
                Thread.sleep(into);
            } catch (InterruptedException e) {
                throw new IllegalStateException(e);
            }
            lock.run();
        });
    }

    /** The {@code nexus} tables and views on which {@code c}'s own open transaction holds ACCESS EXCLUSIVE. */
    static List<String> lockedExclusively(Connection c) {
        var l = DSL.table(DSL.name("pg_catalog", "pg_locks")).as("l");
        var k = DSL.table(DSL.name("pg_catalog", "pg_class")).as("c");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        return ctx(c).select(DSL.field(DSL.name("c", "relname"), String.class)).from(l)
            .join(k).on(DSL.field(DSL.name("c", "oid")).eq(DSL.field(DSL.name("l", "relation"))))
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("c", "relnamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq("nexus"))
            .and(DSL.field(DSL.name("l", "pid")).eq(DSL.function("pg_backend_pid", Integer.class)))
            .and(DSL.field(DSL.name("l", "mode"), String.class).eq("AccessExclusiveLock"))
            .and(DSL.field(DSL.name("c", "relkind"), String.class).in("r", "p", "v", "m"))
            .fetch(0, String.class);
    }
}
