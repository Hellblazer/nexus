// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.reembed;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.Rdr229CompleteStamps;
import dev.nexus.service.db.ReembedJobRepository.Job;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.util.List;
import java.util.Set;

import static dev.nexus.service.db.ReembedJobRepository.DONE;
import static dev.nexus.service.db.ReembedJobRepository.FAILED;
import static dev.nexus.service.db.ReembedJobRepository.PLANNED;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), linda's review (b): the re-embed runner is a worker, so it runs before the boot floor lifts, on a
 * store whose gate 3 has not latched and whose id twins may not be stamped yet. A job or a document whose id twin is still NULL must be
 * skipped (and left for a later tick, when the stamp has run), never run against another collection and never failed, moved or deleted for
 * want of an id. The store here is the pre-drop product schema ({@link ReembedFixture}); the id twins are made unstamped by dropping the
 * P3.1 id CHECKs and setting them NULL, the state a store holds before its stamp moves have run.
 */
class ReembedRunnerUnlatchedPickupTest extends ReembedFixture {

    private static final List<String> JOB_TABLES = List.of("reembed_jobs");

    /** The id twins of {@code tables} (every table of the P3.1 list when null) NULLed for the tenant, their CHECKs dropped first. */
    private void unstamp(String tenant, Set<String> tables) throws IOException {
        for (String[] r : Rdr229CompleteStamps.checkRows()) {
            if (!(r[4].equals("NAME_ID") || r[4].equals("NOT_NULL")) || (tables != null && !tables.contains(r[0]))) {
                continue;
            }
            su(ctx -> {
                if (!PgCatalogProbes.tableExists(ctx, "nexus", r[0])) {
                    return null;
                }
                var table = DSL.table(DSL.name("nexus", r[0]));
                ctx.alterTable(table).dropConstraintIfExists(DSL.name(r[3])).execute();
                if (r[0].equals("reembed_jobs")) {   // P3.x's own NOT NULL guards of the two ids, which the list does not carry
                    ctx.alterTable(table).dropConstraintIfExists(DSL.name(r[0] + "_" + r[2] + "_not_null")).execute();
                }
                Field<Long> id = DSL.field(DSL.name("nexus", r[0], r[2]), Long.class);
                ctx.update(table).set(id, DSL.castNull(Long.class))
                    .where(DSL.field(DSL.name("nexus", r[0], "tenant_id"), String.class).eq(tenant)).execute();
                return null;
            });
        }
    }

    /** Documents of the source and where each now lives, plus whether the source collection is still registered. */
    private void assertNothingLost(Fx fx, List<String> docs) {
        boolean srcRegistered = catalog.getCollection(fx.tenant(), fx.src()) != null;
        for (String d : docs) {
            String home = physical(fx, d);
            assertThat(home).as("document %s keeps a home", d).isIn(fx.src(), fx.tgt());
            if (home.equals(fx.src())) {
                assertThat(srcRegistered).as("a document still homed at the source must not outlive the source's registration").isTrue();
            }
        }
    }

    /** A job whose id twins are not stamped has no collection to read by id: the runner leaves it, it is not failed, and nothing is moved. */
    @Test
    void aJobWithUnstampedIdsIsSkippedNotFailedAndMovesNothing() throws Exception {
        Fx fx = pair("unl-job");
        List<String> docs = seedDocs(fx, 3, 2);
        Job started = startJob(fx, null, false);
        unstamp(fx.tenant(), Set.copyOf(JOB_TABLES));

        runner(fx, ONE_DOC_PER_BATCH).tick();

        Job after = job(fx, started.jobId());
        assertThat(after.state()).as("a skipped job keeps its state for a later tick (failure reason: %s, %s)", after.failureReason(), after.lastError())
            .isIn(PLANNED, "running");
        assertThat(after.state()).isNotEqualTo(FAILED);
        assertThat(after.documentsMoved()).isZero();
        for (String d : docs) {
            assertThat(physical(fx, d)).isEqualTo(fx.src());
        }
        assertThat(catalog.getCollection(fx.tenant(), fx.src())).as("the source is not deleted").isNotNull();
    }

    /**
     * Nothing is stamped yet (job, documents, manifest rows, chunks): whatever the runner does, no document is lost, and a job that
     * finishes has moved every document it reports.
     */
    @Test
    void aStoreWithNothingStampedYetNeverLosesADocument() throws Exception {
        Fx fx = pair("unl-all");
        List<String> docs = seedDocs(fx, 3, 2);
        Job started = startJob(fx, null, false);
        unstamp(fx.tenant(), null);

        runner(fx, ONE_DOC_PER_BATCH).tick();

        Job after = job(fx, started.jobId());
        assertThat(after.state()).as("state after the tick (documents moved %d, last error %s)", after.documentsMoved(), after.lastError())
            .isNotEqualTo(FAILED);
        if (DONE.equals(after.state())) {
            assertThat(after.documentsMoved()).as("a finished job moved what it says").isEqualTo(3);
            for (String d : docs) {
                assertThat(physical(fx, d)).isEqualTo(fx.tgt());
            }
        } else {
            assertThat(after.documentsMoved()).isZero();
        }
        assertNothingLost(fx, docs);
    }
}
