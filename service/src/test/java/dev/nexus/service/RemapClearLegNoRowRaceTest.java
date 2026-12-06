// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static dev.nexus.service.jooq.nexus.Tables.CHASH_REMAP;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.datamove.IdUniqueIndexPass;
import dev.nexus.service.db.Chash;
import dev.nexus.service.db.RemapRepository;
import dev.nexus.service.db.RemapRepository.RemapEntry;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.List;

/**
 * RDR-229 row 21 (linda), as P4.0 stage B (nexus-p2m1x.34) leaves it: {@code RemapRepository#clearLeg} for a leg with NO registry row clears
 * nothing. A remap entry keeps the collection's id and, from P4.1, no name, so a label with no registry row has nothing to find the entries of
 * the deleted collection by (before, the stored name did, and a race between the registry read, which takes no lock, and the DELETE could reach
 * the new collection's rows; the leg now issues no DELETE at all). A collection registered under the label afterwards is reached only through
 * its own registry row, and never reaches the old id's entries.
 */
class RemapClearLegNoRowRaceTest extends Rdr229P35cRestFixture {

    private static final Gate3 LATCHED = () -> true;

    /** The id arbiter a latched upsert needs: P3.4's chash_remap index, created from its spec (as {@code Rdr229P35cTaxoFixRoundTest} does). */
    @BeforeAll
    void buildArbiterIndex() throws Exception {
        var spec = IdUniqueIndexPass.SPECS.stream().filter(sp -> sp.table().equals("chash_remap") && sp.unique()).findFirst().orElseThrow();
        List<Field<?>> cols = java.util.Arrays.stream(spec.columns().split(",\\s*")).<Field<?>>map(c -> DSL.field(DSL.name(c))).toList();
        su(ctx -> ctx.createUniqueIndexIfNotExists(spec.index()).on(DSL.table(DSL.name("nexus", "chash_remap")), cols).execute());
    }

    private static RemapEntry fact(String source, String oldId, String target) {
        return new RemapEntry(source, oldId, Chash.ofText("r21-" + oldId).toHex(), target, "p35c");
    }

    private int entries(String oldId) throws Exception {
        return su(ctx -> ctx.fetchCount(CHASH_REMAP, CHASH_REMAP.TENANT_ID.eq(TENANT).and(CHASH_REMAP.OLD_ID.eq(oldId))));
    }

    /** The leg that has no row: {@code source} when {@code sourceLeg}, else {@code target}; the other leg is registered throughout. */
    private void aLegWithNoRow(boolean sourceLeg) throws Exception {
        String other = register(TENANT, "code", "rcl-o");
        String label = register(TENANT, "code", "rcl-l");
        String oldId = "r21-dangling-" + seq.incrementAndGet();
        String newId = "r21-new-" + seq.incrementAndGet();
        var repo = new RemapRepository(tenantScope, LATCHED);
        repo.recordBatch(TENANT, List.of(sourceLeg ? fact(label, oldId, other) : fact(other, oldId, label)));
        deleteRegistryRow(TENANT, label);   // the client deleted the row first: the entry keeps an id no registry row holds
        assertThat(registryId(TENANT, label)).as("setup: no registry row for the label").isNull();

        int cleared = sourceLeg ? repo.clearLeg(TENANT, label, other) : repo.clearLeg(TENANT, other, label);
        assertThat(cleared).as("a leg with no registry row has no id to find its entries by").isZero();
        assertThat(entries(oldId)).as("the dangling entry keeps its id and stays").isEqualTo(1);

        // the label is registered again, and files an entry of its own
        su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, label);
            return null;
        });
        repo.recordBatch(TENANT, List.of(sourceLeg ? fact(label, newId, other) : fact(other, newId, label)));
        int removed = sourceLeg ? repo.clearLeg(TENANT, label, other) : repo.clearLeg(TENANT, other, label);

        assertThat(removed).as("the new collection's own entry").isEqualTo(1);
        assertThat(entries(newId)).isZero();
        assertThat(entries(oldId)).as("the old id's entry is never reached through the new collection").isEqualTo(1);
    }

    @Test
    void aSourceLegWithNoRegistryRow_clearsNothingAndNeverReachesTheLabelsNewCollection() throws Exception {
        aLegWithNoRow(true);
    }

    @Test
    void aTargetLegWithNoRegistryRow_clearsNothingAndNeverReachesTheLabelsNewCollection() throws Exception {
        aLegWithNoRow(false);
    }

    /** What a reader shows for a collection whose registry row is gone: the stand-in that names its id (a client echoes it back). */
    private static String standIn(long id) {
        return "(deleted collection " + id + ")";
    }

    /**
     * A deleted leg stays clearable (linda, nexus-p2m1x.34 review (a)): a client reads the leg's stand-in from the entries and passes it back to
     * clear_leg; the stand-in carries the id, so the entries of the deleted collection are found and cleared, and a collection registered
     * under the old label afterwards is not touched.
     */
    @Test
    void aDeletedTargetLegIsClearedByTheStandInTheEntriesReadShows() throws Exception {
        String other = register(TENANT, "code", "rcs-o");
        String label = register(TENANT, "code", "rcs-l");
        String oldId = "r21-standin-t-" + seq.incrementAndGet();
        var repo = new RemapRepository(tenantScope, LATCHED);
        repo.recordBatch(TENANT, List.of(fact(other, oldId, label)));
        long id = registryId(TENANT, label);
        deleteRegistryRow(TENANT, label);
        su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, label);   // the label is taken again, by a new collection with its own id
            return null;
        });

        String shown = repo.entriesForCollection(TENANT, other).stream()
            .filter(m -> m.get("old_id").equals(oldId)).findFirst().orElseThrow().get("target_collection");
        assertThat(shown).as("setup: the deleted target reads as its stand-in").isEqualTo(standIn(id));

        assertThat(repo.clearLeg(TENANT, other, shown)).as("the stand-in names the deleted leg by its id").isEqualTo(1);
        assertThat(entries(oldId)).isZero();
    }

    @Test
    void aDeletedSourceLegIsListedAndClearedByItsStandIn() throws Exception {
        String other = register(TENANT, "code", "rcs-o2");
        String label = register(TENANT, "code", "rcs-l2");
        String oldId = "r21-standin-s-" + seq.incrementAndGet();
        var repo = new RemapRepository(tenantScope, LATCHED);
        repo.recordBatch(TENANT, List.of(fact(label, oldId, other)));
        long id = registryId(TENANT, label);
        deleteRegistryRow(TENANT, label);

        assertThat(repo.sourceCollections(TENANT)).as("the deleted source is listed under its stand-in").contains(standIn(id));
        assertThat(repo.entriesForCollection(TENANT, standIn(id))).extracting(m -> m.get("old_id")).containsExactly(oldId);
        assertThat(repo.count(TENANT, standIn(id))).isEqualTo(1);

        assertThat(repo.clearLeg(TENANT, standIn(id), other)).isEqualTo(1);
        assertThat(entries(oldId)).isZero();
    }

    /** The id form clears a leg whose collections are both deleted, and only that pair: a sibling leg of the same source stays. */
    @Test
    void clearLegById_clearsADeletedPairByItsIdsAndLeavesTheSiblingLeg() throws Exception {
        String sibling = register(TENANT, "code", "rci-s");
        String src = register(TENANT, "code", "rci-a");
        String tgt = register(TENANT, "code", "rci-b");
        String gone = "r21-byid-g-" + seq.incrementAndGet();
        String kept = "r21-byid-k-" + seq.incrementAndGet();
        var repo = new RemapRepository(tenantScope, LATCHED);
        repo.recordBatch(TENANT, List.of(fact(src, gone, tgt), fact(src, kept, sibling)));
        long srcId = registryId(TENANT, src);
        long tgtId = registryId(TENANT, tgt);
        deleteRegistryRow(TENANT, src);
        deleteRegistryRow(TENANT, tgt);

        assertThat(repo.clearLegById(TENANT, srcId, tgtId)).isEqualTo(1);
        assertThat(entries(gone)).isZero();
        assertThat(entries(kept)).as("the sibling leg of the same source").isEqualTo(1);
        assertThat(repo.clearLegById(TENANT, srcId, tgtId)).as("nothing left to clear").isZero();
    }

    /** A leg that HAS a row clears its current entries, and a dangling old-id entry of a deleted collection with the same label is not among them. */
    @Test
    void aLegWithARegistryRowClearsItsCurrentEntriesAndLeavesTheDanglingOnes() throws Exception {
        String t = register(TENANT, "code", "rcl-t");
        String label = register(TENANT, "code", "rcl-h");
        String oldId = "r21-old-" + seq.incrementAndGet();
        String newId = "r21-cur-" + seq.incrementAndGet();
        var latched = new RemapRepository(tenantScope, LATCHED);
        latched.recordBatch(TENANT, List.of(fact(label, oldId, t)));
        deleteRegistryRow(TENANT, label);
        su(ctx -> {
            PgContainerHelper.insertCollection(ctx, TENANT, label);
            return null;
        });
        latched.recordBatch(TENANT, List.of(fact(label, newId, t)));

        assertThat(latched.clearLeg(TENANT, label, t)).isEqualTo(1);
        assertThat(entries(oldId)).as("the deleted collection's entry has no label to be named by").isEqualTo(1);
        assertThat(entries(newId)).isZero();
    }
}
