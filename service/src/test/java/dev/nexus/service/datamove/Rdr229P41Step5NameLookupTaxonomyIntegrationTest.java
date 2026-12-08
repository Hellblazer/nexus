// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;
import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.Record;
import org.jooq.Result;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; bob's review, 2026-12-06): the taxonomy SQL functions that look the registry up by LABEL, on the store the real path leaves
 * (step 5 applied), where a tombstone and a live row share tenant, label and model. Each function is called for real, at every dimension, and must act on the LIVE row of the label.
 * Before the name-lookup functions changeset they read the label with no live predicate: a scalar sub-select raised 21000 (taxonomy_coverage_counts, taxonomy_unassigned_chashes, the
 * persist of assign_from_chashes) or a plain {@code SELECT INTO} took whichever row the heap gave first, the tombstone (assign_from_chashes and cross_preview read the empty
 * tombstone and answered nothing).
 *
 * <p>The label's tombstone T is inserted before its live row L, so a heap-order pick is the tombstone; T also holds a chunk of its own, so a call that reads T answers differently.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5NameLookupTaxonomyIntegrationTest {

    private static final String TENANT = "s5nl-tax";

    private Step5NameLookupEnv env;
    private int fixtures;

    @BeforeAll
    void start() throws Exception {
        env = Step5NameLookupEnv.start();
        env.partitions(TENANT);
        env.tenant(TENANT);
    }

    @AfterAll
    void stop() throws Exception {
        if (env != null) env.close();
    }

    /** One shared-label world: S (live), T (tombstone of {@code label}, naming S), L (live, took the label), M (another live collection with a centroid). */
    private final class World {
        final int dim;
        final String tenant;   // one tenant a world: the centroids of the other worlds are not candidates of this one
        final String model;
        final String label;
        final long s, t, l, m;
        final byte[] owned;     // a chunk of L, listed in a live document's manifest
        final byte[] unlisted;  // a chunk of L no manifest names
        final byte[] ofTombstone;
        final long topicOfL, topicOfM;

        World(int dim) {
            this.dim = dim;
            int n = ++fixtures;
            tenant = TENANT + "-" + n;
            env.partitions(tenant);
            env.tenant(tenant);
            long base = 9_000_000L + n * 100L;
            model = env.model(dim);
            label = "tx-lab-" + n + "-" + dim;
            s = base + 1;
            t = base + 2;
            l = base + 3;
            m = base + 4;
            env.row(tenant, s, "tx-succ-" + n + "-" + dim, model, "o-succ-" + n, null);
            env.row(tenant, t, label, model, "o-old-" + n, s);
            env.row(tenant, l, label, model, "o-live-" + n, null);
            env.row(tenant, m, "tx-other-" + n + "-" + dim, model, "o-other-" + n, null);
            owned = Step5NameLookupEnv.chash("owned-" + n + "-" + dim);
            unlisted = Step5NameLookupEnv.chash("unlisted-" + n + "-" + dim);
            ofTombstone = Step5NameLookupEnv.chash("of-tombstone-" + n + "-" + dim);
            env.chunk(tenant, l, model, dim, owned, 0.1f);
            env.chunk(tenant, l, model, dim, unlisted, 0.1f);
            env.chunk(tenant, t, model, dim, ofTombstone, 0.1f);
            String doc = "1.1." + (base + 5);
            env.document(tenant, doc, l);
            env.manifest(tenant, doc, l, model, owned);
            topicOfL = env.topic(tenant, l, "topic-of-l-" + n + "-" + dim);
            topicOfM = env.topic(tenant, m, "topic-of-m-" + n + "-" + dim);
            env.centroid(tenant, l, model, dim, topicOfL, 0.1f);
            env.centroid(tenant, m, model, dim, topicOfM, 0.1f);
        }
    }

    @ParameterizedTest
    @ValueSource(ints = {384, 768, 1024})
    void taxonomyCoverageCounts_countsTheLiveRowsChunks(int dim) {
        World w = new World(dim);
        Result<Record> r = env.call("coverage" + dim, w.label);   // 21000 on the sub-select before the rewrite
        assertThat(r).hasSize(1);
        assertThat(r.get(0).get(0, Boolean.class)).as("the live row has a centroid").isTrue();
        assertThat(r.get(0).get(1, Long.class)).as("its one chunk a live document owns, not the tombstone's").isEqualTo(1L);
        assertThat(r.get(0).get(2, Long.class)).as("and that chunk has no assignment").isEqualTo(1L);
    }

    @ParameterizedTest
    @ValueSource(ints = {384, 768, 1024})
    void taxonomyUnassignedChashes_listsTheLiveRowsChunk(int dim) {
        World w = new World(dim);
        Result<Record> r = env.call("unassigned" + dim, w.label, 10, null);
        assertThat(r).hasSize(1);
        assertThat(r.get(0).get(0, Boolean.class)).isTrue();
        assertThat(r.get(0).get(1, String[].class)).as("the live row's manifest-owned chunk, and no other").containsExactly(Step5NameLookupEnv.hex(w.owned));
    }

    @ParameterizedTest
    @ValueSource(ints = {384, 768, 1024})
    void crossPreview_readsTheLiveRowsChunksAndNamesTheOtherCollectionsTopic(int dim) {
        World w = new World(dim);
        Result<Record> r = env.call("preview" + dim, w.label, new String[] {Step5NameLookupEnv.hex(w.owned)}, w.model, w.tenant);
        assertThat(r).as("the batch is the live row's chunk; the tombstone has none of it").hasSize(1);
        assertThat(r.get(0).get("chash", String.class)).isEqualTo(Step5NameLookupEnv.hex(w.owned));
        assertThat(r.get(0).get("topic_id", Long.class)).as("the nearest centroid outside the label's own rows is M's").isEqualTo(w.topicOfM);
    }

    @ParameterizedTest
    @ValueSource(ints = {384, 768, 1024})
    void assignFromChashes_ownPass_assignsTheLiveRowsChunkAndStampsItsId(int dim) {
        World w = new World(dim);
        Result<Record> r = env.call("assign" + dim, w.label, new String[] {Step5NameLookupEnv.hex(w.owned)}, false, w.model, w.tenant);
        assertThat(r).as("the chunk is the live row's: the pick of the tombstone found nothing").hasSize(1);
        assertThat(r.get(0).get("topic_id", Long.class)).isEqualTo(w.topicOfL);
        assertThat(env.ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).and(TOPIC_ASSIGNMENTS.DOC_ID.eq(w.owned)).fetch(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID))
            .as("the assignment's source collection is the live row's id").containsExactly(w.l);
    }

    @ParameterizedTest
    @ValueSource(ints = {384, 768, 1024})
    void assignFromChashes_crossPass_projectsTheLiveRowsChunkAndStampsItsId(int dim) {
        World w = new World(dim);
        Result<Record> r = env.call("assign" + dim, w.label, new String[] {Step5NameLookupEnv.hex(w.owned)}, true, w.model, w.tenant);
        assertThat(r).hasSize(1);
        assertThat(r.get(0).get("topic_id", Long.class)).as("the projection lands on the other collection's topic").isEqualTo(w.topicOfM);
        assertThat(env.ctx.select(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant)).and(TOPIC_ASSIGNMENTS.DOC_ID.eq(w.owned)).fetch(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID))
            .as("the projection's source collection is the live row's id").containsExactly(w.l);
    }
}
