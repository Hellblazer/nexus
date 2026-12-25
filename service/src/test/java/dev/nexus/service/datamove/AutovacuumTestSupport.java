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
 * What the swap-autovacuum tests share: the server setting they change ({@code ALTER SYSTEM}, behind {@link PgContainerHelper}'s validating helpers) and
 * the way a REAL autovacuum worker is made to hold a {@code nexus.chunks} leaf.
 *
 * <p><b>How the autovacuum is made to hold a leaf.</b> The server runs {@code autovacuum_naptime=1}. A tenant's 1500 chunks are written into their leaf and
 * deleted (dead tuples) while every leaf's autovacuum is off ({@link #deadTuplesInOneLeaf}), and then every leaf is given {@code autovacuum_vacuum_threshold=0},
 * {@code autovacuum_vacuum_scale_factor=0}, {@code autovacuum_vacuum_cost_delay=100} and {@code autovacuum_vacuum_cost_limit=1} and switched on
 * ({@link #crawlingAutovacuum}): only the leaf with dead tuples qualifies, its worker is launched on the next nap and sleeps after nearly every page, so it
 * keeps the leaf for minutes. {@link #cancelCrawl} switches the leaves' autovacuum off from the superuser: that ALTER TABLE asks for SHARE UPDATE EXCLUSIVE,
 * waits {@code deadlock_timeout} and PostgreSQL cancels the autovacuum that blocks it.
 *
 * <p>Every {@code su} is a superuser connection in autocommit on the database under test.
 */
final class AutovacuumTestSupport {

    private static final int BULK_CHUNKS = 1_500;
    private static final List<String> CRAWL_OPTIONS = List.of("autovacuum_enabled", "autovacuum_vacuum_threshold", "autovacuum_vacuum_scale_factor",
        "autovacuum_vacuum_cost_delay", "autovacuum_vacuum_cost_limit");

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

    private static void setLeaves(Connection su, Map<String, String> options) throws Exception {
        for (String leaf : chunkLeaves(su)) {
            PgContainerHelper.setTableStorageParams(su, DataMoveIntegrationBase.table("nexus", leaf), options);
        }
    }

    /**
     * Writes and deletes {@link #BULK_CHUNKS} chunks of {@code tenant}: dead tuples in that tenant's leaf, whose autovacuum is off until
     * {@link #crawlingAutovacuum}. Returns the leaf: the one the server's statistics count dead tuples in (polled, as the statistics reach the view a moment
     * after the delete).
     */
    static String deadTuplesInOneLeaf(Connection su, String tenant, String tag) throws Exception {
        String collection = StampMoveSeeds.collection(tenant, 0);
        PgContainerHelper.insertCollection(ctx(su), tenant, collection, StampMoveSeeds.BGE);
        List<String> hashes = new ArrayList<>();
        List<String> texts = new ArrayList<>();
        List<float[]> vectors = new ArrayList<>();
        List<Map<String, Object>> metas = new ArrayList<>();
        for (int i = 0; i < BULK_CHUNKS; i++) {
            byte[] h = java.security.MessageDigest.getInstance("SHA-256").digest(("av-" + tag + "-" + i).getBytes());
            hashes.add(HexFormat.of().formatHex(h));
            texts.add("text " + i);
            float[] v = new float[768];
            java.util.Arrays.fill(v, 0.125f);
            v[i % 768] += 0.01f * (1 + i / 768);
            vectors.add(v);
            metas.add(Map.of());
        }
        PgContainerHelper.insertChunks(ctx(su), tenant, collection, hashes, texts, vectors, metas);
        setLeaves(su, Map.of("autovacuum_enabled", "false"));
        ctx(su).deleteFrom(DSL.table(DSL.name("nexus", "chunks"))).where(DSL.field(DSL.name("tenant_id"), String.class).eq(tenant)).execute();
        var dead = DSL.field(DSL.name("n_dead_tup"), Long.class);
        long end = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        while (System.nanoTime() < end) {
            var leaf = ctx(su).select(DSL.field(DSL.name("relname"), String.class)).from(DSL.table(DSL.name("pg_catalog", "pg_stat_all_tables")))
                .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus")).and(DSL.field(DSL.name("relname"), String.class).in(chunkLeaves(su)))
                .and(dead.gt(0L)).orderBy(dead.desc()).fetchAny(0, String.class);
            if (leaf != null) {
                return leaf;
            }
            Thread.sleep(250);
        }
        throw new AssertionError("the server counted no dead tuples in any leaf after the delete");
    }

    /** {@code leaf}'s autovacuum on and crawling (the other leaves have nothing to vacuum); returns the worker's pid once it holds the leaf (fails the test when none does within two minutes). */
    static int crawlingAutovacuum(Connection su, String leaf) throws Exception {
        alterSystemSet(su, "autovacuum_naptime", 1);
        var options = new LinkedHashMap<String, String>();
        options.put("autovacuum_enabled", "true");
        options.put("autovacuum_vacuum_threshold", "0");
        options.put("autovacuum_vacuum_scale_factor", "0");
        options.put("autovacuum_vacuum_cost_delay", "100");
        options.put("autovacuum_vacuum_cost_limit", "1");
        setLeaves(su, options);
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
    static Set<Integer> autovacuumPidsOn(Connection su, String leaf) {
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

    /** Ends the crawl: every leaf's autovacuum off, which cancels the worker that holds one (see the class note). */
    static void cancelCrawl(Connection su) throws Exception {
        setLeaves(su, Map.of("autovacuum_enabled", "false"));
    }

    /** The naptime and the leaves' storage parameters back to the server's defaults: a test's {@code @AfterEach}, safe when it set none. */
    static void restore(Connection su) throws Exception {
        alterSystemReset(su, "autovacuum_naptime");
        for (String leaf : chunkLeaves(su)) {
            PgContainerHelper.resetTableStorageParams(su, DataMoveIntegrationBase.table("nexus", leaf), CRAWL_OPTIONS.toArray(String[]::new));
        }
    }
}
