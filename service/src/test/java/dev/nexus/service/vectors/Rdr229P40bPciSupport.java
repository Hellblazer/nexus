// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.db.Chash;
import dev.nexus.service.jooq.binding.Vector;
import org.jooq.DSLContext;
import org.jooq.JSONB;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the clustered collection and the ring the two PCI worker ITs share ({@code Rdr229P40StageBPciWorkersIntegrationTest},
 * {@code Rdr229P40StageBPciCanaryTombstoneIntegrationTest}), after {@code PciIdCanaryIntegrationTest}: enough rows, in clusters, that the planner takes
 * the HNSW index and the canary's queries find their neighbours.
 */
final class Rdr229P40bPciSupport {

    static final String M384 = "minilm-l6-v2-384";
    static final int QUERIES = 10;
    /** Enough rows that the planner prefers the HNSW index to a sequential scan of the leaf. */
    static final int ROWS = 12000;
    static final int CLUSTERS = 20;
    private static final float[][] CENTRES = centres();

    private Rdr229P40bPciSupport() { /* static */ }

    private static float[][] centres() {
        var rnd = new java.util.Random(229);
        float[][] out = new float[CLUSTERS][384];
        for (float[] c : out) {
            for (int d = 0; d < c.length; d++) {
                c[d] = (float) rnd.nextGaussian();
            }
        }
        return out;
    }

    /** A unit vector near cluster {@code c}. */
    static float[] near(java.util.Random rnd, int c, double spread) {
        float[] v = new float[384];
        double norm = 0;
        for (int d = 0; d < v.length; d++) {
            v[d] = (float) (CENTRES[c][d] + spread * rnd.nextGaussian());
            norm += (double) v[d] * v[d];
        }
        float scale = (float) (1.0 / Math.sqrt(norm));
        for (int d = 0; d < v.length; d++) {
            v[d] *= scale;
        }
        return v;
    }

    static float[] query(int i) {
        return near(new java.util.Random(7000L + i), i % CLUSTERS, 0.35);
    }

    static List<PciQueryRingReader.RingEntry> ring() {
        List<PciQueryRingReader.RingEntry> out = new ArrayList<>();
        for (int i = 0; i < QUERIES; i++) {
            out.add(new PciQueryRingReader.RingEntry(M384, query(i), OffsetDateTime.now()));
        }
        return out;
    }

    /**
     * Gives the registered collection {@code coll} {@code rows} clustered rows, each owned by a catalog document (the search returns only owned
     * chunks), with {@code collection_id} set when {@code collectionId} is not null (a stamped store refuses a name beside a NULL id).
     */
    static void seedClustered(DSLContext su, String tenant, String coll, Long collectionId, int rows) {
        var rnd = new java.util.Random(31);
        String[] hex = new String[rows];
        for (int from = 0; from < rows; from += 250) {
            var step = su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT,
                CHUNKS.EMBEDDING_384, CHUNKS.METADATA, CHUNKS.COLLECTION_ID);
            for (int i = from; i < Math.min(rows, from + 250); i++) {
                hex[i] = Chash.ofText(tenant + "/" + coll + "/" + i).toHex();
                step = step.values(tenant, coll, Chash.fromHex(hex[i]).toBytes(), M384, "row " + i,
                    Vector.of(near(rnd, i % CLUSTERS, 0.35)), JSONB.jsonb("{}"), collectionId);
            }
            step.onConflictDoNothing().execute();
        }
        if (collectionId != null) {
            // The stamp's own physical state: an upgraded install's rows were each rewritten once when the stamp set their id, so the leaf holds the
            // dead versions too, and the planner prices its sequential scan against the HNSW index as it does there (PciIdCanaryIntegrationTest's
            // rows are inserted unstamped and stamped by an UPDATE, which is why its canary finds the index and a freshly inserted, stamped leaf does not).
            su.update(CHUNKS).set(CHUNKS.COLLECTION_ID, collectionId)
                .where(CHUNKS.TENANT_ID.eq(tenant)).and(CHUNKS.COLLECTION.eq(coll)).execute();
        }
        for (int from = 0; from < rows; from += 4000) {
            PgContainerHelper.ownChunks(su, tenant, coll, Arrays.copyOfRange(hex, from, Math.min(rows, from + 4000)));
        }
    }

    /**
     * Gives the registered collection {@code coll} (a 768-wide model's) {@code rows} owned rows of seeded random unit vectors: the tombstone of the
     * guard, whose leaf (its own model's) is not the live collection's, so the planner's choice for the live collection's statement is the one the
     * control measured.
     */
    static void seedPlain768(DSLContext su, String tenant, String coll, String model, int rows) {
        var rnd = new java.util.Random(77);
        String[] hex = new String[rows];
        for (int from = 0; from < rows; from += 100) {
            var step = su.insertInto(CHUNKS, CHUNKS.TENANT_ID, CHUNKS.COLLECTION, CHUNKS.CHASH, CHUNKS.EMBEDDING_MODEL, CHUNKS.CHUNK_TEXT,
                CHUNKS.EMBEDDING_768, CHUNKS.METADATA);
            for (int i = from; i < Math.min(rows, from + 100); i++) {
                hex[i] = Chash.ofText(tenant + "/" + coll + "/" + i).toHex();
                float[] v = new float[768];
                double norm = 0;
                for (int d = 0; d < v.length; d++) {
                    v[d] = (float) rnd.nextGaussian();
                    norm += (double) v[d] * v[d];
                }
                float scale = (float) (1.0 / Math.sqrt(norm));
                for (int d = 0; d < v.length; d++) {
                    v[d] *= scale;
                }
                step = step.values(tenant, coll, Chash.fromHex(hex[i]).toBytes(), model, "row " + i, Vector.of(v), JSONB.jsonb("{}"));
            }
            step.onConflictDoNothing().execute();
        }
        PgContainerHelper.ownChunks(su, tenant, coll, hex);
    }

    /**
     * The mean recall below which a canary run fails. It is not a pin on this index's recall; {@code PciCanaryTest} and
     * {@code PciPlanAndRecallIntegrationTest} hold recall on other fixtures. Inferred from {@code PciCanary}'s scoring, not observed: a mean near 0 means the
     * HNSW page came back empty while the exact page did not; an error, an unused index and an empty exact page (a wrong schema or target) read UNMEASURED,
     * which fails separately. Observed on this fixture, 130 canary readings on chas (90 from 30 workers-test runs of three shapes each, 40 from 10 runs of the
     * workers and tombstone tests after this change): the lowest mean recall was 0.9946, the lowest single-query recall 0.9333, and none read RED. The one
     * RED seen is CI run 49629198152: queries=10, top1_misses=1, min_recall 0.9750, mean_recall 0.9986, with the plan on the intended id index, 10 hits and
     * ef 600; that run's CONTROL shape read the same min and mean with no top-1 miss, GREEN. 0.9 is a chosen value, below the lowest mean seen and above the
     * weak-graph means measured in nexus-p2m1x.35 (0.30 to 0.82 for m 4, ef_construction 8); it is a judgement, not derived.
     */
    static final double CANARY_RECALL_FLOOR = 0.9;

    /**
     * The most queries of the ring of {@link #QUERIES} that may miss their top-1 in a RED run. The CI red had 1 and no local run had one. 2 is a chosen
     * value resting on that one observation; a run that loses the top-1 of more than a fifth of its queries fails as a broad loss. How often a build
     * gives 3 or more such misses is unmeasured, so this cap can itself fail on a rare build.
     */
    static final int CANARY_MAX_TOP1_MISSES = 2;

    /**
     * The failures of a canary run that matter to a test whose subject is that the workers run on a schema: the run measured (not UNMEASURED, whose reason
     * says an error, an unused index or too few queries), it ran queries, its mean recall is at or above {@link #CANARY_RECALL_FLOOR}, and it has at most
     * {@link #CANARY_MAX_TOP1_MISSES} top-1 misses. GREEN and RED are both accepted: the policy's red line (any top-1 miss, or a mean under 0.99) is
     * the canary's own tests' subject. On a RED the reconciler does not REINDEX a fresh index ({@code PciReindexPolicy.RED_REINDEX_MIN_INTERVAL} is
     * 24 hours from the build), so the result the caller reads is the one measured after the build ({@link #afterBuildCanaryFailures} checks it).
     */
    static List<String> canaryFailures(String what, PciCanary.Result result) {
        List<String> out = new ArrayList<>();
        if (result.state() == PciCanary.State.UNMEASURED) {
            out.add(what + ": the canary did not measure: " + PciCanary.line(result));
        } else if (result.meanRecall() == null || result.meanRecall() < CANARY_RECALL_FLOOR) {
            out.add(what + ": the canary's recall is below " + CANARY_RECALL_FLOOR + ": " + PciCanary.line(result));
        } else if (result.top1Misses() > CANARY_MAX_TOP1_MISSES) {
            out.add(what + ": the canary missed the top-1 of more than " + CANARY_MAX_TOP1_MISSES + " queries: " + PciCanary.line(result));
        }
        if (result.queries() < 1) {
            out.add(what + ": the canary ran no queries (the ring reader read none)");
        }
        return out;
    }

    /** {@link #canaryFailures}, and the result is the one measured right after the build, not a later re-measure that replaced it. */
    static List<String> afterBuildCanaryFailures(String what, PciCanary.Result result) {
        List<String> out = canaryFailures(what, result);
        if (!"after_build".equals(result.trigger())) {
            out.add(what + ": the result read is not the one measured after the build (a re-measure replaced it): " + PciCanary.line(result));
        }
        return out;
    }

    /** What the canary's statement does for {@code target}: routed exact or HNSW, the ef, and the plan, for the message of a failure that is a defect of the harness. */
    static String diagnose(PciCanary.Statements statements, PciCanary.Target target) {
        try {
            PciCanary.Leg leg = statements.hnsw(target, query(0), 10, true);
            return "routedExact=" + leg.routedExact() + " ef=" + leg.efSearch() + " hits=" + leg.hits().size() + " plan=" + leg.plan();
        } catch (RuntimeException e) {
            return "the statement threw " + e;
        }
    }

    /** The definitions of the chunk leaves' indexes, for the message of a failure that is a defect of the harness. */
    static String leafIndexes(java.sql.Connection su) {
        try {
            return org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES)
                .select(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("indexname"), String.class), org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("indexdef"), String.class))
                .from(org.jooq.impl.DSL.table(org.jooq.impl.DSL.name("pg_catalog", "pg_indexes")))
                .where(org.jooq.impl.DSL.field(org.jooq.impl.DSL.name("tablename"), String.class).like("chunks\\_%"))
                .fetch().map(r -> r.value1() + " :: " + r.value2()).toString();
        } catch (RuntimeException e) {
            return "the index list threw " + e;
        }
    }

    /** The server log lines, from {@code offset} on, that say a column or function the SQL names is not there (SQLSTATE 42703 and 42883). */
    static List<String> missingNameErrors(String serverLog, int offset) {
        List<String> out = new ArrayList<>();
        for (String line : serverLog.substring(Math.min(offset, serverLog.length())).split("\n")) {
            if (line.contains("ERROR:") && line.contains("does not exist") && (line.contains("column") || line.contains("function"))) {
                out.add(line.strip());
            }
        }
        return out;
    }
}
