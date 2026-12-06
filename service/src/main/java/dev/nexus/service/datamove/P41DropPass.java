// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.AdminConnection;

import java.util.List;
import java.util.Objects;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35), Phase B step 1: the engine pass that registers the irreversible drop move ({@link P41DropMove#LABEL}) once every
 * condition of the plan holds, and says which one does not when it refuses. <b>SKELETON, written only so that {@code P41DropPassIntegrationTest}
 * compiles: it never registers and never refuses.</b> linda replaces the body; the names below ({@link Outcome}, {@link Cause}, {@link Refusal},
 * {@link Builds}, the constructor, {@link #runOnce}, {@link #lastRefusals}) are the contract the test pins, and she changes them in the same commit as the
 * test if the real shape differs.
 *
 * <p>The contract the tests pin:
 * <ul>
 *   <li>{@link #runOnce()} is one tick: {@link Outcome#REGISTERED} when it inserted the row, {@link Outcome#PRESENT} when the row was already there,
 *       {@link Outcome#REFUSED} when a condition fails, {@link Outcome#FINISHED} once the row has been seen.</li>
 *   <li>Every failing condition of a tick is a {@link Refusal} in {@link #lastRefusals()} (all of them are evaluated; the first one found does not end the
 *       list), and each names its cause ({@link Cause}) and the thing at fault ({@link Refusal#detail()}: a changeset id, an index, a constraint, a table,
 *       a move label), so an operator reads what to fix.</li>
 *   <li>Every condition is read from the database on the admin connection, except the two build facts of {@link Builds} (constants compiled into the
 *       engine, injected so a test can plant their absence) and the arming setting ({@code armRequired}, {@link MoveArming}).</li>
 * </ul>
 */
public final class P41DropPass {

    /** The backend's {@code application_name}. */
    public static final String APPLICATION_NAME = "nexus-rdr229-p41-drop-pass";

    /** What one tick did. */
    public enum Outcome { WAITING, MIGRATING, REFUSED, REGISTERED, PRESENT, FINISHED, FAILED }

    /** Why a tick registered nothing: one value per condition of the plan (design section 6 step 1 and the amendments that name Phase B). */
    public enum Cause {
        /** {@code nexus.rdr229_gate_latch} has no gate 3 row. */
        GATE3_NOT_LATCHED,
        /** {@code rdr229-name-key-drop} has no row, or none with {@code completed_at}. */
        NAME_KEY_DROP_INCOMPLETE,
        /** A changeset of {@code p35b-continue-changesets.txt} is not in {@code databasechangelog}; the detail names it. */
        P35B_CHANGESET_UNRECORDED,
        /** The engine does not carry P4.0 stage B ({@code NamePathRetired.PRESENT} is false). */
        NAME_PATH_NOT_RETIRED,
        /** The engine lacks the .34 B3 requirements (the completion check and the floor read column-aware): the build constant is absent. */
        B3_CONSTANT_ABSENT,
        /** The arming changeset is not in {@code databasechangelog}. */
        ARMING_CHANGESET_UNRECORDED,
        /** The deploy setting requires an arm row and {@code nexus.irreversible_move_arms} has none for the move. */
        ARM_ROW_ABSENT,
        /** {@code IdUniqueIndexPass.allValid} is false; the detail names the spec. */
        ID_UNIQUE_INDEX_NOT_VALID,
        /** {@code IdKeyIndexCensus.unsupported} is not empty; the detail names the key. */
        ID_KEY_INDEX_UNSUPPORTED,
        /** {@code NonUniqueTwinCensus.unsupported(P41_FULL)} is not empty; the detail names the index. */
        NON_UNIQUE_TWIN_MISSING,
        /** {@code idx_ta_tenant_by_source_id} is absent or not VALID. */
        TOPIC_ASSIGNMENTS_SOURCE_TWIN_NOT_VALID,
        /** A {@code pci_} index whose predicate names the collection by name has no VALID id-predicate index of the same collection. */
        PCI_NAME_INDEX_WITHOUT_ID_TWIN,
        /** The registry CHECK, or a P3.1 id CHECK of {@code p31-checks.tsv}, is not validated. */
        P31_CHECK_NOT_VALIDATED,
        /** A vectors-088 id CHECK of {@code p41-idnn-checks.tsv} is absent or NOT VALID. */
        IDNN_CHECK_ABSENT_OR_NOT_VALID,
        /** A W-B name-from-id trigger of one of the 15 tables is missing. */
        W_B_TRIGGER_MISSING,
        /** {@code rdr229-reembed-source-model} is not complete (it reads the columns step 4 drops). */
        REEMBED_MOVE_INCOMPLETE
    }

    /** One failing condition: its cause, and the changeset, index, constraint, trigger, table or move that is at fault. */
    public record Refusal(Cause cause, String detail) { }

    /**
     * The two facts about the running build that are constants of the engine: {@code NamePathRetired.PRESENT} (P4.0 stage B, nexus-p2m1x.34) and the
     * .34 B3 requirements. Production passes the constants; a test passes false to plant their absence.
     */
    public record Builds(boolean namePathRetired, boolean b3Present) { }

    private final String engineVersion;

    /**
     * @param builds the build constants
     * @param armRequired the deploy setting ({@link MoveArming#armRequired()}): when true the pass also requires an arm row for {@link P41DropMove#LABEL}
     */
    public P41DropPass(AdminConnection admin, String engineVersion, Builds builds, boolean armRequired) {
        Objects.requireNonNull(admin, "admin");
        Objects.requireNonNull(builds, "builds");
        P41DropMove.changesetId(engineVersion);   // refused now, not at the first tick
        this.engineVersion = engineVersion;
    }

    /** One tick, now. SKELETON: registers nothing. */
    public Outcome runOnce() {
        return Outcome.WAITING;
    }

    /** The conditions that failed on the last tick, in {@link Cause} order; empty after a tick that registered or found the row. SKELETON: always empty. */
    public List<Refusal> lastRefusals() {
        return List.of();
    }
}
