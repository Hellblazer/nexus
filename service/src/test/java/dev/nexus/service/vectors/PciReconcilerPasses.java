// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * Test access to one reconciler pass from another package's test (nexus-hnpy4): {@link PciReconciler#reconcileOnce} is package-private, and the
 * data-move tests that run a real name build under a completing move need the pass the engine runs, not a copy of its statements.
 */
public final class PciReconcilerPasses {

    private PciReconcilerPasses() { }

    /** What one pass did: whether it ran to its end, and its builds and failed builds. */
    public record Pass(boolean ranToEnd, int builds, int failedBuilds) { }

    /** Runs one pass of {@code reconciler} on the calling thread. */
    public static Pass runOnce(PciReconciler reconciler) {
        PciReconciler.PassReport report = reconciler.reconcileOnce();
        return new Pass(report.ranToEnd(), report.builds(), report.failedBuilds());
    }
}
