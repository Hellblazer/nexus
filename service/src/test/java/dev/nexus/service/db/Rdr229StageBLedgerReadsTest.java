// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import dev.nexus.service.db.ReembedJobRepository.BatchResult;
import dev.nexus.service.db.ReembedJobRepository.Job;
import dev.nexus.service.db.ReembedJobRepository.Transition;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

import static dev.nexus.service.db.StageBSeeds.A;
import static dev.nexus.service.db.StageBSeeds.B;
import static dev.nexus.service.db.StageBSeeds.C;
import static dev.nexus.service.db.StageBSeeds.D;
import static dev.nexus.service.db.StageBSeeds.E;
import static dev.nexus.service.db.StageBSeeds.JOB_DONE_B_TO_A;
import static dev.nexus.service.db.StageBSeeds.JOB_DONE_C_TO_D;
import static dev.nexus.service.db.StageBSeeds.JOB_RUNNING_A_TO_B;
import static dev.nexus.service.db.StageBSeeds.JOB_RUNNING_E_TO_C;
import static dev.nexus.service.db.StageBSeeds.TENANT;
import static dev.nexus.service.db.StageBSeeds.c;
import static dev.nexus.service.jooq.nexus.Tables.REEMBED_JOBS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the chash remap and re-embed job readers on the schema after P4.1 step 5, where
 * {@code chash_remap.source_collection/target_collection} and {@code reembed_jobs.source_collection/target_collection} are gone.
 * A ledger row names its collections by id; a label is the registry's current one for that id, and a collection whose registry row is
 * deleted has no label (its id and a gone flag say so).
 *
 * <p>The rows are seeded before the shape drops the names (see {@link StageBSeeds}); {@code sbs-delta} is deleted from the registry
 * first, so one remap fact and two jobs name an id with no registry row. A statement that still names a dropped column fails here
 * with 42703. The writes that still name the name columns ({@code start}, {@code reenter}, {@code recordBatch}) are P4.1 A3b's and are
 * not exercised here.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229StageBLedgerReadsTest {

    private static final List<Gate3> GATES = List.of(Gate3.never(), () -> true);

    private PostDropStore store;
    private Map<String, Long> id;

    @BeforeAll
    void reachPost5() throws Exception {
        store = PostDropStore.reach(Shape.POST5, ctx -> {
            StageBSeeds.ledgers(ctx);
            id = StageBSeeds.ids(ctx);
            StageBSeeds.deleteDelta(ctx);
        });
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    // -- chash_remap -----------------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void remapEntriesAreOneSourcesFactsWithTheTargetsLabelIdAndGoneFlag() {
        for (Gate3 g : GATES) {
            var rows = new RemapRepository(store.scope(), g).entriesForCollection(TENANT, A);
            assertThat(rows).extracting(r -> r.get("old_id")).containsExactly("o1", "o2", "o5");
            assertThat(rows).extracting(r -> r.get("new_chash")).containsExactly(c(1).toHex(), c(2).toHex(), c(5).toHex());
            assertThat(rows).extracting(r -> r.get("target_collection")).as("a deleted target has no label: the stand-in names its id")
                .containsExactly(B, B, deleted(D));
            assertThat(rows).extracting(r -> r.get("target_collection_id"))
                .containsExactly(String.valueOf(id.get(B)), String.valueOf(id.get(B)), String.valueOf(id.get(D)));
            assertThat(rows).extracting(r -> r.get("target_gone")).containsExactly("false", "false", "true");
        }
    }

    @Test
    @Order(1)
    void remapPairsPageInSourceIdOrderThenOldId() {
        for (Gate3 g : GATES) {
            var repo = new RemapRepository(store.scope(), g);
            // source ids: A, B before D (registered in that order); old ids o1 o2 o5 (A), o3 (B), o6 (D)
            assertThat(repo.pairs(TENANT, 10, 0)).containsExactly(
                List.of("o1", c(1).toHex()), List.of("o2", c(2).toHex()), List.of("o5", c(5).toHex()),
                List.of("o3", c(3).toHex()), List.of("o6", c(6).toHex()));
            assertThat(repo.pairs(TENANT, 2, 3)).containsExactly(List.of("o3", c(3).toHex()), List.of("o6", c(6).toHex()));
        }
    }

    @Test
    @Order(1)
    void remapCountIsTheTenantsOrOneSourcesFactRows() {
        for (Gate3 g : GATES) {
            var repo = new RemapRepository(store.scope(), g);
            assertThat(repo.count(TENANT, null)).isEqualTo(5);
            assertThat(repo.count(TENANT, A)).isEqualTo(3);
            assertThat(repo.count(TENANT, B)).isEqualTo(1);
            assertThat(repo.count(TENANT, C)).isZero();
            assertThat(repo.count(TENANT, "sbs-unregistered")).isZero();
        }
    }

    @Test
    @Order(1)
    void remapSourceCollectionsAreTheLabelsOfTheDistinctSourceIdsAndTheStandInForAGoneSource() {
        for (Gate3 g : GATES) {
            assertThat(new RemapRepository(store.scope(), g).sourceCollections(TENANT))
                .as("D is gone, so its facts are listed under the stand-in for its id").containsExactly(deleted(D), A, B);
        }
    }

    // -- reembed_jobs ---------------------------------------------------------------------------------------------------

    @Test
    @Order(1)
    void aJobIsReadWithTheLabelsOfItsEndsAndTheirIds() {
        for (Gate3 g : GATES) {
            Job job = new ReembedJobRepository(store.scope(), g).get(TENANT, JOB_RUNNING_A_TO_B).orElseThrow();
            assertThat(job.sourceCollection()).isEqualTo(A);
            assertThat(job.targetCollection()).isEqualTo(B);
            assertThat(job.sourceCollectionId()).isEqualTo(id.get(A));
            assertThat(job.targetCollectionId()).isEqualTo(id.get(B));
            assertThat(job.sourceGone()).isFalse();
            assertThat(job.targetGone()).isFalse();
            assertThat(job.state()).isEqualTo("running");
        }
    }

    @Test
    @Order(1)
    void aJobWhoseTargetWasDeletedHasNoTargetLabelAndIsFlaggedGone() {
        for (Gate3 g : GATES) {
            Job job = new ReembedJobRepository(store.scope(), g).get(TENANT, JOB_DONE_C_TO_D).orElseThrow();
            assertThat(job.sourceCollection()).isEqualTo(C);
            assertThat(job.targetCollection()).isEqualTo(deleted(D));
            assertThat(job.targetCollectionId()).isEqualTo(id.get(D));
            assertThat(job.sourceGone()).isFalse();
            assertThat(job.targetGone()).isTrue();
        }
    }

    @Test
    @Order(1)
    void listAllIsNewestFirstAndListByStatesIsOldestFirst() {
        for (Gate3 g : GATES) {
            var repo = new ReembedJobRepository(store.scope(), g);
            assertThat(repo.listAll(TENANT)).extracting(Job::jobId)
                .containsExactly(JOB_RUNNING_E_TO_C, JOB_DONE_B_TO_A, JOB_DONE_C_TO_D, JOB_RUNNING_A_TO_B);
            assertThat(repo.listByStates(TENANT, Set.of("running"))).extracting(Job::jobId)
                .containsExactly(JOB_RUNNING_A_TO_B, JOB_RUNNING_E_TO_C);
            assertThat(repo.listByStates(TENANT, Set.of("done"))).extracting(Job::sourceCollection).containsExactly(C, B);
        }
    }

    @Test
    @Order(1)
    void aCollectionIsHeldByTheLockStateJobsThatHaveItsIdAsAnEnd() throws Exception {
        for (Gate3 ignored : GATES) {
            // the hold is unconditional (no gate): A is the source of the running A to B job and the target of the done B to A job
            assertThat(held(A, "sbs-none")).containsExactlyInAnyOrder(JOB_RUNNING_A_TO_B, JOB_DONE_B_TO_A);
            assertThat(held("sbs-none", B)).containsExactlyInAnyOrder(JOB_RUNNING_A_TO_B, JOB_DONE_B_TO_A);
            assertThat(held(C, E)).containsExactlyInAnyOrder(JOB_DONE_C_TO_D, JOB_RUNNING_E_TO_C);
            assertThat(held("sbs-none", "sbs-none2")).as("a label with no registry row holds nothing").isEmpty();
            assertThat(held(D, "sbs-none")).as("a deleted collection's label names no id, so its dangling rows hold nothing").isEmpty();
        }
    }

    /** What a reader shows for a collection whose registry row is deleted ({@code LedgerLabels#shown}): never a label, always the id. */
    private String deleted(String label) {
        return "(deleted collection " + id.get(label) + ")";
    }

    private Set<UUID> held(String from, String to) {
        return store.scope().withTenant(TENANT, ctx -> Set.copyOf(ctx.select(REEMBED_JOBS.JOB_ID).from(REEMBED_JOBS)
            .where(REEMBED_JOBS.TENANT_ID.eq(TENANT)).and(ReembedJobHold.holding(ctx, TENANT, from, to))
            .fetch(REEMBED_JOBS.JOB_ID)));
    }

    /** The start's own cross-job reads, called as a start calls them (the registry lock that precedes them is not under test). */
    @Test
    @Order(2)
    void aStartThatMeetsTheOtherSidesJobIsRefusedNamingIt() {
        // B is the target of the running A to B job: it cannot be a new job's source
        assertThatThrownBy(() -> checkStart(B, C))
            .isInstanceOf(ReembedJobRepository.JobLockHeld.class)
            .satisfies(ex -> assertThat(((ReembedJobRepository.JobLockHeld) ex).existingJobId()).isEqualTo(JOB_RUNNING_A_TO_B));
        // A is the source of the running A to B job: it cannot be a new job's target (E is no job's target, so the first check passes)
        assertThatThrownBy(() -> checkStart(E, A))
            .isInstanceOf(ReembedJobRepository.JobLockHeld.class)
            .satisfies(ex -> assertThat(((ReembedJobRepository.JobLockHeld) ex).existingJobId()).isEqualTo(JOB_RUNNING_A_TO_B));
    }

    @Test
    @Order(2)
    void aStartWhoseEndsNoLockStateJobHoldsPassesTheCheck() {
        // A is the target of the finished B to A job and B its source: a finished job holds nothing
        checkStart(A, B);
    }

    private void checkStart(String source, String target) {
        store.scope().withTenant(TENANT, ctx -> {
            new ReembedJobRepository(store.scope(), Gate3.never()).requireNotHeldFromTheOtherSide(ctx, TENANT, source, target);
            return null;
        });
    }

    /** One job (E to C, which no other test reads) through every transition that reads or returns the whole row. */
    @Test
    @Order(3)
    void aJobWalksItsStatesAndEveryTransitionReturnsTheRowWithItsLabels() {
        var repo = new ReembedJobRepository(store.scope(), Gate3.never());

        Job folded = repo.advanceAfterBatch(TENANT, JOB_RUNNING_E_TO_C, new BatchResult(List.of(), 3, 1, 40, "doc-5")).orElseThrow();
        assertThat(folded.chunksEmbedded()).isEqualTo(3);
        assertThat(folded.docCursor()).isEqualTo("doc-5");
        assertLabels(folded);

        Job nextPass = repo.startNextPass(TENANT, JOB_RUNNING_E_TO_C, 1).orElseThrow();
        assertThat(nextPass.passNumber()).isEqualTo(2);
        assertThat(nextPass.docCursor()).isEmpty();
        assertLabels(nextPass);

        Job paused = repo.applyTransition(TENANT, JOB_RUNNING_E_TO_C, "running", null, "paused", Transition.NONE).orElseThrow();
        assertThat(paused.state()).isEqualTo("paused");
        assertLabels(paused);
        Job resumed = repo.applyTransition(TENANT, JOB_RUNNING_E_TO_C, "paused", null, "cutover", Transition.NONE).orElseThrow();
        assertThat(resumed.state()).isEqualTo("cutover");

        assertThat(repo.setCutoverStep(TENANT, JOB_RUNNING_E_TO_C, ReembedJobRepository.CUTOVER_SUPERSEDED)).isTrue();
        assertThat(repo.setLastError(TENANT, JOB_RUNNING_E_TO_C, "cutover", "blocked on a parity check")).isTrue();
        assertThat(repo.get(TENANT, JOB_RUNNING_E_TO_C).orElseThrow().lastError()).isEqualTo("blocked on a parity check");

        Job rescanned = repo.rescan(TENANT, JOB_RUNNING_E_TO_C, ReembedJobRepository.CUTOVER_SUPERSEDED).orElseThrow();
        assertThat(rescanned.state()).isEqualTo("running");
        assertThat(rescanned.passNumber()).isEqualTo(1);
        assertLabels(rescanned);

        Job done = repo.applyTransition(TENANT, JOB_RUNNING_E_TO_C, "running", ReembedJobRepository.CUTOVER_SUPERSEDED, "done",
            Transition.NONE).orElseThrow();
        assertThat(done.state()).isEqualTo("done");
        assertThat(done.finishedAt()).isNotNull();
        assertLabels(done);
    }

    /**
     * The repeat of a marker or an error message (what a runner's every tick does for a cutover that is blocked or already past a step) is
     * answered by an existence read of the job. That read must not select the row whole, which names the dropped name columns (42703).
     */
    @Test
    @Order(4)
    void aRepeatedCutoverMarkerAndLastErrorAreAnsweredWithoutAWholeRowRead() {
        var repo = new ReembedJobRepository(store.scope(), Gate3.never());
        repo.applyTransition(TENANT, JOB_RUNNING_A_TO_B, "running", null, "cutover", Transition.NONE).orElseThrow();

        assertThat(repo.setCutoverStep(TENANT, JOB_RUNNING_A_TO_B, ReembedJobRepository.CUTOVER_SUPERSEDED)).isTrue();
        assertThat(repo.setCutoverStep(TENANT, JOB_RUNNING_A_TO_B, ReembedJobRepository.CUTOVER_SUPERSEDED))
            .as("the marker is already there: the job exists in cutover at that step").isTrue();
        assertThat(repo.setLastError(TENANT, JOB_RUNNING_A_TO_B, "cutover", "blocked on parity")).isTrue();
        assertThat(repo.setLastError(TENANT, JOB_RUNNING_A_TO_B, "cutover", "blocked on parity"))
            .as("the message is already stored: the job exists in cutover").isTrue();
        assertThat(repo.setLastError(TENANT, JOB_RUNNING_A_TO_B, "paused", "x")).as("the job is not paused").isFalse();
        assertThat(repo.setCutoverStep(TENANT, UUID.randomUUID(), ReembedJobRepository.CUTOVER_SUPERSEDED)).as("no such job").isFalse();
    }

    private void assertLabels(Job job) {
        assertThat(job.sourceCollection()).isEqualTo(E);
        assertThat(job.targetCollection()).isEqualTo(C);
        assertThat(job.sourceCollectionId()).isEqualTo(id.get(E));
        assertThat(job.targetCollectionId()).isEqualTo(id.get(C));
    }
}
