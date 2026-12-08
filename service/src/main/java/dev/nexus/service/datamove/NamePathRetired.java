// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the build constant P4.1's drop pass ({@code P41DropPass}, nexus-p2m1x.35) checks before it registers
 * the drop move (design section 6, B1 and B3): this engine no longer reads a name column or the registry's {@code superseded_by} on any boot or
 * serving path, and its completion check, floor and index passes run over the post-drop schemas. An engine without it fails with 42703 on the first
 * statement that names a dropped column, so the drop must never register on one.
 *
 * <p>Set by the merge commit that lands the last stage B package. It is {@code false} on any build where a read of a drop-list column remains, and
 * {@code Rdr229NamePathRetiredPinTest} (stage B's pin) holds the value to the census: it fails while this is {@code true} and a name-column read
 * remains. Read through {@link #present()}, so a caller compiled against an older value never holds an inlined copy (as {@code IdReaders}).
 */
public final class NamePathRetired {

    private NamePathRetired() { }

    /**
     * True once this engine's readers and completion check work on the post-drop schemas (stage B, nexus-p2m1x.34). False until the merge commit that
     * lands every stage B package flips it: one package's branch cannot say the others have landed.
     */
    public static final boolean PRESENT = false;

    /** {@link #PRESENT}, read through a method. */
    public static boolean present() {
        return PRESENT;
    }

    /**
     * True once the B3 requirements on the completion check and the floor hold in this engine (P4.1 design section 6, "The completion check and the floor after
     * the drop"): the check reads column-aware and does not throw on a post-step-2 or post-step-5 schema; a stamp label whose name column is absent reads complete;
     * the floor reads the gate 3 latch and the move and changeset records and never a live gate; the index-build gates read "the gate holds now, or gate 3 has
     * latched". {@code NamePathRetiredWiringTest} reports (report mode) whether the tests that prove each exist and can run ({@code CompletionBootWorkLatchedGatesTest},
     * {@code CompletionCheckPostDropBootTest}, {@code BootFloorReadsLatchAndRecordsTest}, {@code PciReconcilerPostDropBootTest}).
     */
    public static final boolean B3_PRESENT = true;

    /** {@link #B3_PRESENT}, read through a method. */
    public static boolean b3Present() {
        return B3_PRESENT;
    }

    /**
     * What this engine's build declares, in one place: the registration pass ({@link P41DropPass}) reads it and so does the data-move worker
     * ({@link DataMoveWorker#create}, which grants the drop move's {@code on_complete} its setting only when both facts are true). Main's {@code startDataMoves} reads
     * it once (through {@code Main.buildsSource}) and gives that value to both, and starts neither any other way; {@code MainDataMoveWorkerBuildsTest} flips the source and checks that both act on
     * the flipped value, and {@code NamePathRetiredWiringTest.theOneBuildsIsTheConstants} that this is the two constants. It does not read Main's text.
     */
    public static P41DropPass.Builds builds() {
        return new P41DropPass.Builds(present(), b3Present());
    }
}
