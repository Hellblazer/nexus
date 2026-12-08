// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.ReembedJobRepository;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.sql.Connection;
import java.util.function.Function;

/**
 * 8.7.1 (RDR-229 stage B follow-up): a completed re-embed's status names its source by label. A default cutover deletes the source's registry
 * row, and the job keeps the source's id only, so the status read the stand-in {@code (deleted collection <id>)} for the one collection an
 * operator asked about. The job now records the source's label when it starts ({@code reembed_jobs.source_label}, a column of the row, never
 * read from the dropped name columns) and carries it as {@code sourceLabel} where the registry has no row for the source's id.
 */
class ReembedJobSourceLabelTest extends AtomicWriteTestBase {

    private static final String MODEL = "minilm-l6-v2-384";

    private String register(String tag) {
        String c = "code__srclbl" + tag + seq.incrementAndGet() + "__" + MODEL + "__v1";
        registerCollection(c);
        return c;
    }

    private <T> T su(Function<DSLContext, T> body) throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            return body.apply(DSL.using(su, SQLDialect.POSTGRES));
        }
    }

    private void deleteRegistryRow(String name) throws Exception {
        su(ctx -> ctx.deleteFrom(CATALOG_COLLECTIONS).where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT))
            .and(CATALOG_COLLECTIONS.NAME.eq(name)).execute());
    }

    /**
     * The cutover's end state: the source's registry row is gone. The job keeps the stand-in in {@code sourceCollection} (the engine matches jobs by that
     * value, and a stand-in never equals a real label, so a collection that retakes the label is not mistaken for the source) and carries the label it
     * recorded at start in {@code sourceLabel}, which is what a reader prints.
     */
    @Test
    void aJobWhoseSourceWasDeletedCarriesTheLabelItRecordedAtStart() throws Exception {
        var jobs = new ReembedJobRepository(tenantScope);
        String src = register("a"), tgt = register("b");
        var job = jobs.start(TENANT, src, tgt, null, false, false);
        long srcId = job.sourceCollectionId();
        deleteRegistryRow(src);

        var seen = jobs.get(TENANT, job.jobId()).orElseThrow();
        assertThat(seen.sourceLabel()).as("the label the source had when the job started").isEqualTo(src);
        assertThat(seen.sourceCollection()).as("the matching value stays the stand-in").isEqualTo("(deleted collection " + srcId + ")");
        assertThat(seen.sourceGone()).isTrue();
        assertThat(seen.sourceCollectionId()).isEqualTo(srcId);
        assertThat(seen.targetCollection()).isEqualTo(tgt);
        assertThat(jobs.listAll(TENANT)).filteredOn(j -> j.jobId().equals(job.jobId()))
            .extracting(ReembedJobRepository.Job::sourceLabel).containsExactly(src);
    }

    /** A job that recorded no label (it predates the column) keeps the stand-in and carries none: genuinely unknown. */
    @Test
    void aJobThatRecordedNoLabelHasNoneToShow() throws Exception {
        var jobs = new ReembedJobRepository(tenantScope);
        String src = register("g"), tgt = register("h");
        var job = jobs.start(TENANT, src, tgt, null, false, false);
        su(ctx -> ctx.update(REEMBED_JOBS).set(REEMBED_JOBS.SOURCE_LABEL, (String) null).where(REEMBED_JOBS.JOB_ID.eq(job.jobId())).execute());
        deleteRegistryRow(src);

        var seen = jobs.get(TENANT, job.jobId()).orElseThrow();
        assertThat(seen.sourceLabel()).isNull();
        assertThat(seen.sourceCollection()).isEqualTo("(deleted collection " + job.sourceCollectionId() + ")");
    }

    /** The recorded label is a fact about a deleted collection: a collection that retakes the label is not the job's source, and the job still says so. */
    @Test
    void aCollectionThatRetakesTheLabelIsNotTheJobsSource() throws Exception {
        var jobs = new ReembedJobRepository(tenantScope);
        String src = register("i"), tgt = register("j");
        var job = jobs.start(TENANT, src, tgt, null, false, false);
        deleteRegistryRow(src);
        registerCollection(src);

        var seen = jobs.get(TENANT, job.jobId()).orElseThrow();
        assertThat(seen.sourceGone()).isTrue();
        assertThat(seen.sourceCollection()).as("matched by the stand-in, never by the retaken label").startsWith("(deleted collection ");
        assertThat(seen.sourceLabel()).isEqualTo(src);
    }

    /** While the source is registered the registry's label wins, so a rename shows the new label; the recorded one is a fallback only. */
    @Test
    void aLiveSourceShowsTheRegistrysLabelNotTheRecordedOne() throws Exception {
        var jobs = new ReembedJobRepository(tenantScope);
        String src = register("c"), tgt = register("d");
        var job = jobs.start(TENANT, src, tgt, null, false, false);
        String renamed = src + "x";
        su(ctx -> {
            ctx.set(DSL.name("session_replication_role"), DSL.inline("replica")).execute();
            try {
                ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.NAME, renamed)
                    .where(CATALOG_COLLECTIONS.TENANT_ID.eq(TENANT)).and(CATALOG_COLLECTIONS.NAME.eq(src)).execute();
            } finally {
                ctx.set(DSL.name("session_replication_role"), DSL.inline("origin")).execute();
            }
            return null;
        });

        var seen = jobs.get(TENANT, job.jobId()).orElseThrow();
        assertThat(seen.sourceCollection()).isEqualTo(renamed);
        assertThat(seen.sourceLabel()).as("no recorded label is carried while the registry has the row").isNull();
    }

    /** The target is not the subject of this change: a deleted target still reads as the stand-in for its id. */
    @Test
    void aDeletedTargetStillReadsAsTheStandIn() throws Exception {
        var jobs = new ReembedJobRepository(tenantScope);
        String src = register("e"), tgt = register("f");
        var job = jobs.start(TENANT, src, tgt, null, true, false);
        deleteRegistryRow(tgt);

        assertThat(jobs.get(TENANT, job.jobId()).orElseThrow().targetCollection())
            .isEqualTo("(deleted collection " + job.targetCollectionId() + ")");
    }
}
