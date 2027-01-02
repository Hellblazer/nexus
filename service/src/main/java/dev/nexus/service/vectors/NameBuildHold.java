// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.function.BooleanSupplier;

/**
 * Whether {@link PciReconciler} starts the next name build, read before each one (nexus-hnpy4; owned by {@link PciIdBuilds}). Two things skip it. Gate 2 holds and the name family
 * is stopped ({@link PciIdBuilds#stopNameBuildsHolds}, nexus-zzbtl). Or a data move that gate 2 stands on is waiting for a build in flight and ends
 * none: while it waits no new name build starts, so a serial name pass cannot keep it waiting build after build. A skipped build is planned again by a
 * later pass and never started twice. An id build is never held: the moves gate 2 stands on are complete before one is planned.
 */
final class NameBuildHold {

    /** The skip reasons, as {@code event=pci_build_skipped reason=...} logs them. */
    static final String STOPPED = "name_family_stopped";
    static final String COMPLETION_WAITING = "completion_waiting";

    private volatile BooleanSupplier hold = () -> false;

    /** What is read before each name build; null clears it. {@code Main} wires {@code DataMoveWorker#completionWaitingOnBuilds}. */
    void when(BooleanSupplier hold) {
        this.hold = hold == null ? () -> false : hold;
    }

    /** The reason to skip a name build that is about to start, or null to start it. {@code gate2} is gate 2 as read as this build begins. */
    String skip(PciIdBuilds ids, boolean gate2) {
        if (gate2 && ids.stopNameBuildsHolds()) {
            return STOPPED;
        }
        try {
            return hold.getAsBoolean() ? COMPLETION_WAITING : null;
        } catch (RuntimeException e) {   // an unknown wait does not hold the builds
            return null;
        }
    }
}
