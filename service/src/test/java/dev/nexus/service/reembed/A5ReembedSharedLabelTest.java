// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.reembed;

import static dev.nexus.service.db.ReembedJobRepository.DONE;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENTS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.RegistryRenameSupport;
import dev.nexus.service.db.ReembedJobRepository.Job;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.List;

/**
 * RDR-229 P4.1 A5 (nexus-p2m1x.35), critique C1: the re-embed cutover addresses a source it has already retired. After the supersede a new live collection
 * can register under the source's old label (step 5 allows it), so every read and the delete of the cutover go by the {@code source_collection_id} the job
 * row carries, never the label, which names the new row (live first).
 *
 * <p>The new row has a document and chunks of its own. The cutover must finish by deleting the TOMBSTONE's data and leave the new row, its document and its
 * chunks as they are, whether the runner crashed right after the supersede (the resumed cutover reads the source again) or right before the delete (the
 * marker is set, and the delete looks again).
 */
class A5ReembedSharedLabelTest extends ReembedFixture {

    @BeforeAll
    void dropTheNameKeys() {
        su(ctx -> {
            RegistryRenameSupport.dropForeignKeysOntoTheRegistry(ctx);
            ctx.connection(c -> {
                PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, "catalog_collections_pk");
                PgContainerHelper.dropConstraint(c, CATALOG_COLLECTIONS, "catalog_collections_tenant_name_model_uq");
            });
            return null;
        });
    }

    /** A new live registry row under {@code label}, of another owner than the retired row; its id. */
    private long registerNewHolder(Fx fx, String label) {
        return su(ctx -> ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, fx.tenant()).set(CATALOG_COLLECTIONS.NAME, label)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, CONTENT_TYPE).set(CATALOG_COLLECTIONS.OWNER_ID, "a5new" + fx.tag())
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, BGE).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "")
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId());
    }

    private int chunksOf(Fx fx, long collectionId) {
        return su(ctx -> ctx.fetchCount(CHUNKS, CHUNKS.TENANT_ID.eq(fx.tenant()), CHUNKS.COLLECTION_ID.eq(collectionId)));
    }

    private Long physicalId(Fx fx, String docId) {
        return su(ctx -> ctx.select(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID).from(CATALOG_DOCUMENTS)
            .where(CATALOG_DOCUMENTS.TENANT_ID.eq(fx.tenant())).and(CATALOG_DOCUMENTS.TUMBLER.eq(docId))
            .fetchOne(CATALOG_DOCUMENTS.PHYSICAL_COLLECTION_ID));
    }

    private boolean registered(Fx fx, long id) {
        return su(ctx -> ctx.fetchExists(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant()),
            CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)));
    }

    /**
     * Runs the job until the runner crashes at {@code crashAt}, registers a new live holder of the source's label with a document of its own, then
     * resumes with a runner that does not crash. Asserts the tombstone's data is gone and the new row's is intact.
     */
    private void resumeAfterTheLabelIsTaken(String tag, String crashAt) {
        Fx fx = pair(tag);
        List<String> docs = seedDocs(fx, 2, 3);
        Job started = startJob(fx, null, false);
        long retiredId = started.sourceCollectionId();
        ReembedRunner first = runner(fx, ONE_DOC_PER_BATCH);
        first.setPhaseHookForTests(p -> {
            if (p.equals(crashAt)) {
                throw new IllegalStateException("simulated crash at " + p);
            }
        });
        first.tick();
        assertThat(job(fx, started.jobId()).state()).as("crashed in cutover").isEqualTo(dev.nexus.service.db.ReembedJobRepository.CUTOVER);
        assertThat(chunksOf(fx, retiredId)).as("setup: the retired source still holds its chunks").isEqualTo(6);

        long newId = registerNewHolder(fx, fx.src());
        String newDoc = seedDoc(fx, "newholder", List.of("the new holder of the label chunk a " + fx.tag(),
            "the new holder of the label chunk b " + fx.tag()));
        assertThat(physicalId(fx, newDoc)).as("setup: the new document is homed at the new row, not the retired one").isEqualTo(newId);
        assertThat(chunksOf(fx, newId)).as("setup: the new row holds its own chunks").isEqualTo(2);

        runner(fx, ONE_DOC_PER_BATCH).tick();

        Job done = job(fx, started.jobId());
        assertThat(done.state()).as("the cutover finished (failure_reason " + done.failureReason() + ", " + done.lastError() + ")").isEqualTo(DONE);
        assertThat(done.disposition()).isEqualTo("deleted");
        assertThat(registered(fx, retiredId)).as("the retired source's registry row is deleted").isFalse();
        assertThat(chunksOf(fx, retiredId)).as("the tombstone's chunks went with it").isZero();
        assertThat(registered(fx, newId)).as("the new holder of the label is registered").isTrue();
        assertThat(chunksOf(fx, newId)).as("the new holder's chunks are untouched").isEqualTo(2);
        assertThat(physicalId(fx, newDoc)).as("the new holder's document is still homed there").isEqualTo(newId);
        for (String d : docs) {
            assertThat(physical(fx, d)).as("the moved documents are in the target").isEqualTo(fx.tgt());
        }
    }

    @Test
    void aSourceRetiredByTheJobWhoseLabelANewCollectionTook_isDeletedByItsId_whenTheCutoverResumesAfterTheSupersede() {
        resumeAfterTheLabelIsTaken("c1a", "after_supersede");
    }

    @Test
    void aSourceRetiredByTheJobWhoseLabelANewCollectionTook_isDeletedByItsId_whenTheDeleteLooksAgainPastTheMarker() {
        resumeAfterTheLabelIsTaken("c1b", "before_delete");
    }

    /**
     * The delete by itself, with a quarantine sibling: rows tagged for the NEW holder of the label (by its id) sit in {@code quarantine-<label>}, and the
     * tombstone's delete must not take them as the origin's quarantine rows.
     */
    @Test
    void theJobsDeleteOfARetiredSourceLeavesTheNewHoldersQuarantineRows() {
        Fx fx = pair("c1q");
        long retiredId = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.NAME.eq(fx.src()))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
        String quarantine = "quarantine-" + fx.src();
        register(fx.tenant(), quarantine);
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "retired-" + retiredId)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, retiredId)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(retiredId)).execute());
        long newId = registerNewHolder(fx, fx.src());
        String hex = ch("a5 quarantine row of the new holder " + fx.tag());
        su(ctx -> {
            PgContainerHelper.insertChunks(ctx, fx.tenant(), quarantine, List.of(hex), List.of("quarantined"), List.of(new float[768]),
                List.of(java.util.Map.<String, Object>of("origin_collection", fx.src(), "origin_collection_id", newId)));
            return null;
        });
        long quarantineId = su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.NAME.eq(quarantine))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));

        catalog.deleteJobSourceById(fx.tenant(), fx.src(), retiredId);

        assertThat(registered(fx, retiredId)).as("the retired row is deleted").isFalse();
        assertThat(registered(fx, newId)).as("the new holder is registered").isTrue();
        assertThat(chunksOf(fx, quarantineId)).as("the new holder's quarantine row is still there").isEqualTo(1);
    }

    /**
     * The two pieces of the delete that find rows by the label alone: the aspect tasks whose body names the label, and the untagged rows of
     * {@code quarantine-<label>}. With the label held by a new live row they are its own, so the delete of the retired row leaves them (and says so in the
     * log, event=reembed_source_delete_label_reused). With no other holder the same delete takes them, as before.
     */
    @Test
    void theJobsDeleteOfARetiredSourceLeavesTheNewHoldersAspectTasksAndUntaggedQuarantineRows() {
        Fx fx = pair("c1t");
        long retiredId = idOfLabel(fx, fx.src());
        String quarantine = "quarantine-" + fx.src();
        register(fx.tenant(), quarantine);
        retire(fx, retiredId);
        long newId = registerNewHolder(fx, fx.src());
        // the quarantine collection belongs to the NEW holder by its attributes too (an untagged row is derived to the origin whose owner it bears)
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.OWNER_ID, "a5new" + fx.tag())
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.NAME.eq(quarantine)).execute());
        String hex = ch("a5 untagged quarantine row of the new holder " + fx.tag());
        su(ctx -> {
            PgContainerHelper.insertChunks(ctx, fx.tenant(), quarantine, List.of(hex), List.of("untagged"), List.of(new float[768]),
                List.of(java.util.Map.<String, Object>of()));
            return null;
        });
        long quarantineId = idOfLabel(fx, quarantine);
        tuples().out(fx.tenant(), "aspects", java.util.Map.of("queue", "aspects"), java.util.Map.of(),
            "{\"collection\":\"" + fx.src() + "\",\"source_path\":\"p/t.md\",\"doc_id\":\"t-" + fx.tag() + "\",\"content_hash\":\"h\"}",
            "t-" + fx.tag(), null);
        assertThat(tasksNaming(fx, fx.src())).as("setup: one task names the label").isEqualTo(1);
        assertThat(chunksOf(fx, quarantineId)).as("setup: one untagged row in quarantine-<label>").isEqualTo(1);

        catalog.deleteJobSourceById(fx.tenant(), fx.src(), retiredId);

        assertThat(registered(fx, retiredId)).as("the retired row is deleted").isFalse();
        assertThat(registered(fx, newId)).isTrue();
        assertThat(tasksNaming(fx, fx.src())).as("the new holder's pending aspect task is left").isEqualTo(1);
        assertThat(chunksOf(fx, quarantineId)).as("the new holder's untagged quarantine row is left").isEqualTo(1);
    }

    /** The control: no other holder of the label, so the same delete takes the tasks and untagged rows that name it, as it always did. */
    @Test
    void theJobsDeleteOfARetiredSourceWithNoOtherHolderStillTakesTheTasksAndUntaggedQuarantineRows() {
        Fx fx = pair("c1u");
        long retiredId = idOfLabel(fx, fx.src());
        String quarantine = "quarantine-" + fx.src();
        register(fx.tenant(), quarantine);
        String hex = ch("a5 untagged quarantine row of the source " + fx.tag());
        su(ctx -> {
            PgContainerHelper.insertChunks(ctx, fx.tenant(), quarantine, List.of(hex), List.of("untagged"), List.of(new float[768]),
                List.of(java.util.Map.<String, Object>of()));
            return null;
        });
        long quarantineId = idOfLabel(fx, quarantine);
        retire(fx, retiredId);
        tuples().out(fx.tenant(), "aspects", java.util.Map.of("queue", "aspects"), java.util.Map.of(),
            "{\"collection\":\"" + fx.src() + "\",\"source_path\":\"p/u.md\",\"doc_id\":\"u-" + fx.tag() + "\",\"content_hash\":\"h\"}",
            "u-" + fx.tag(), null);

        catalog.deleteJobSourceById(fx.tenant(), fx.src(), retiredId);

        assertThat(tasksNaming(fx, fx.src())).as("the source's own task goes with it").isZero();
        assertThat(chunksOf(fx, quarantineId)).as("and its untagged quarantine row").isZero();
    }

    private dev.nexus.service.db.TupleRepository tuples() {
        return new dev.nexus.service.db.TupleRepository(scope,
            dev.nexus.service.tuples.TemplateRegistry.loadAtBoot(null, null, dev.nexus.service.NexusService.SWEEP_INTERVAL_HOURS * 3600L));
    }

    private int tasksNaming(Fx fx, String label) {
        return scope.withTenant(fx.tenant(), ctx -> dev.nexus.service.db.AspectTaskRefs.countNaming(ctx, fx.tenant(), label));
    }

    private long idOfLabel(Fx fx, String label) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.NAME.eq(label))
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID));
    }

    private void retire(Fx fx, long id) {
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "retired-" + id)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, id)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute());
    }

    /**
     * The residue and delete counts the cutover reads before it deletes: a retired source whose label a new holder bears must not count the new holder's
     * aspect tasks or untagged quarantine rows, or the cutover would end kept_residue on rows the delete leaves. The same counts with no other holder
     * still count them.
     */
    @Test
    void theResidueAndDeleteCountsLeaveOutTheNewHoldersLabelFoundRows() {
        Fx fx = pair("c1r");
        long retiredId = idOfLabel(fx, fx.src());
        String quarantine = "quarantine-" + fx.src();
        register(fx.tenant(), quarantine);
        retire(fx, retiredId);
        registerNewHolder(fx, fx.src());
        su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.OWNER_ID, "a5new" + fx.tag())
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.NAME.eq(quarantine)).execute());
        su(ctx -> {
            PgContainerHelper.insertChunks(ctx, fx.tenant(), quarantine, List.of(ch("a5 residue untagged " + fx.tag())), List.of("u"),
                List.of(new float[768]), List.of(java.util.Map.<String, Object>of()));
            return null;
        });
        tuples().out(fx.tenant(), "aspects", java.util.Map.of("queue", "aspects"), java.util.Map.of(),
            "{\"collection\":\"" + fx.src() + "\",\"source_path\":\"p/r.md\",\"doc_id\":\"r-" + fx.tag() + "\",\"content_hash\":\"h\"}",
            "r-" + fx.tag(), null);

        assertThat(reader.residue(fx.tenant(), fx.src(), retiredId).aspectTasks()).as("the task is the new holder's").isZero();
        assertThat(reader.deleteCounts(fx.tenant(), fx.src(), retiredId).quarantineRows()).as("the untagged row is the new holder's").isZero();
        assertThat(reader.deleteCounts(fx.tenant(), fx.src(), retiredId).unmatchedSatelliteRows()).isZero();
        // the control: by the label alone (no job id) the same rows are counted, as before
        assertThat(reader.residue(fx.tenant(), fx.src()).aspectTasks()).isEqualTo(1);
    }

    /**
     * A resume with the supersede already recorded (cutover_step superseded) re-runs the supersede step, which used to supersede BY LABEL: the label's
     * live holder is then the new row, and the label supersede's live branch retired it onto the target. The step goes by the job's stored source id now.
     * The crash is placed at before_delete so the retired row is still there to read: it must still point at the target, and the new holder must not.
     */
    @Test
    void aResumedCutoverDoesNotRetireTheNewHolderOfTheSourcesLabel() {
        Fx fx = pair("c1s");
        seedDocs(fx, 2, 3);
        Job started = startJob(fx, null, false);
        long retiredId = started.sourceCollectionId();
        long targetId = started.targetCollectionId();
        ReembedRunner first = runner(fx, ONE_DOC_PER_BATCH);
        first.setPhaseHookForTests(p -> {
            if (p.equals("after_supersede")) throw new IllegalStateException("simulated crash at " + p);
        });
        first.tick();
        assertThat(job(fx, started.jobId()).cutoverStep()).as("setup: the supersede is recorded").isEqualTo("superseded");
        long newId = registerNewHolder(fx, fx.src());
        ReembedRunner second = runner(fx, ONE_DOC_PER_BATCH);
        second.setPhaseHookForTests(p -> {
            if (p.equals("before_delete")) throw new IllegalStateException("simulated crash at " + p);
        });

        second.tick();

        assertThat(supersededById(fx, newId)).as("the new holder of the label is not retired").isNull();
        assertThat(supersededById(fx, retiredId)).as("the source is still retired to the job's target").isEqualTo(targetId);
        runner(fx, ONE_DOC_PER_BATCH).tick();
        assertThat(job(fx, started.jobId()).state()).isEqualTo(DONE);
        assertThat(registered(fx, newId)).isTrue();
        assertThat(supersededById(fx, newId)).isNull();
    }

    private Long supersededById(Fx fx, long id) {
        return su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant())).and(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id))
            .fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }
}
