// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.reembed;

import static dev.nexus.service.db.ReembedJobRepository.DONE;
import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.RegistryRenameSupport;
import dev.nexus.service.db.ReembedJobRepository.Job;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; linda's A5 review, D6): the RUNNER's cutover delete takes the source it stored, with the retired rows that name that source, when a new live row has
 * taken the source's label. Driven through {@link ReembedRunner#tick}, so a runner that deletes by the LABEL (the call the cutover made before D6) goes red here: it would delete the label's new holder
 * and the retired row that names the holder, and leave the source and ITS retired row.
 *
 * <p>The new holder is registered after the job crashed at {@code before_delete}, with no documents or chunks of its own, so the cutover's reads and guards (still by label on a tree without A5, by id with it) are
 * not what this class tests: the delete's choice of row is. Its own data cases (chunks, quarantine rows, aspect tasks) are {@code A5ReembedSharedLabelTest}'s and the by-id catalog tests'.
 */
class Rdr229P41Step5ReembedCutoverReuseTest extends ReembedFixture {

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

    /** A live registry row under {@code label} of another owner than the source's; its id. */
    private long liveHolder(Fx fx, String label, String owner) {
        return su(ctx -> ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, fx.tenant()).set(CATALOG_COLLECTIONS.NAME, label)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, CONTENT_TYPE).set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, BGE).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live").set(CATALOG_COLLECTIONS.SUPERSEDED_BY, "")
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId());
    }

    /** A retired row, named {@code name}, that names the row {@code successorId} (labelled {@code successorLabel}) as its successor; its id. It holds nothing. */
    private long retiredNaming(Fx fx, String name, String owner, String successorLabel, long successorId) {
        return su(ctx -> ctx.insertInto(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.TENANT_ID, fx.tenant()).set(CATALOG_COLLECTIONS.NAME, name)
            .set(CATALOG_COLLECTIONS.CONTENT_TYPE, CONTENT_TYPE).set(CATALOG_COLLECTIONS.OWNER_ID, owner)
            .set(CATALOG_COLLECTIONS.EMBEDDING_MODEL, BGE).set(CATALOG_COLLECTIONS.MODEL_VERSION, "v1")
            .set(CATALOG_COLLECTIONS.LIFECYCLE_STATE, "live")
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY, successorLabel).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successorId)
            .returning(CATALOG_COLLECTIONS.COLLECTION_ID).fetchOne().getCollectionId());
    }

    private boolean registered(Fx fx, long id) {
        return su(ctx -> ctx.fetchExists(CATALOG_COLLECTIONS, CATALOG_COLLECTIONS.TENANT_ID.eq(fx.tenant()), CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)));
    }

    @Test
    void theRunnersCutoverDeleteTakesTheSourceItStoredAndItsOwnRetiredRows_notTheLabelsNewHolderOrTheRowsThatNameIt() {
        Fx fx = pair("f6a");
        seedDocs(fx, 2, 3);
        Job started = startJob(fx, null, false);
        long sourceId = started.sourceCollectionId();
        ReembedRunner first = runner(fx, ONE_DOC_PER_BATCH);
        first.setPhaseHookForTests(p -> {
            if (p.equals("before_delete")) {
                throw new IllegalStateException("simulated crash at " + p);
            }
        });
        first.tick();
        assertThat(job(fx, started.jobId()).state()).as("setup: crashed in the cutover, the source is superseded and not yet deleted").isEqualTo(dev.nexus.service.db.ReembedJobRepository.CUTOVER);
        assertThat(registered(fx, sourceId)).as("setup: the source's row is still there").isTrue();

        // the source is retired, so its label is free to reuse: a new live row takes it, and each of the two rows has a retired row that names it
        long holderId = liveHolder(fx, fx.src(), "f6new" + fx.tag());
        long sourcePredecessor = retiredNaming(fx, fx.src() + "-old-of-source", "f6ps" + fx.tag(), fx.src(), sourceId);
        long holderPredecessor = retiredNaming(fx, fx.src() + "-old-of-holder", "f6pl" + fx.tag(), fx.src(), holderId);

        runner(fx, ONE_DOC_PER_BATCH).tick();

        Job done = job(fx, started.jobId());
        assertThat(done.state()).as("the cutover finished (" + done.failureReason() + ", " + done.lastError() + ")").isEqualTo(DONE);
        assertThat(done.disposition()).isEqualTo("deleted");
        assertThat(registered(fx, sourceId)).as("the source the job stored is deleted").isFalse();
        assertThat(registered(fx, sourcePredecessor)).as("with the retired row that names it").isFalse();
        assertThat(registered(fx, holderId)).as("the label's new holder is not deleted").isTrue();
        assertThat(registered(fx, holderPredecessor)).as("nor the retired row that names the holder").isTrue();
        assertThat(registered(fx, started.targetCollectionId())).as("nor the target").isTrue();
    }
}
