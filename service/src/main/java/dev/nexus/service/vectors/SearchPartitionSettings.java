// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * RDR-270 Step 2 SKELETON (nexus-w47y6.13): the partition's switches. Step 3 (nexus-w47y6.14) reads them; until then the
 * overrides hold a value nothing consumes, so a test that sets one fails at the assertion it was written for.
 */
public final class SearchPartitionSettings {

    private SearchPartitionSettings() { }

    /** The off-switch (S4): {@code off} turns the partition off, anything else (or unset) leaves it on. */
    public static final String ENV = "NX_SEARCH_PARTITION";

    private static volatile Boolean enabledOverride;
    private static volatile boolean allArmsExactOverride;

    /** {@code NX_SEARCH_PARTITION} as the engine reads it once at class init; {@code null} and blank are on. */
    public static boolean parseEnabled(String raw) {
        throw new UnsupportedOperationException("RDR-270 Step 3 (nexus-w47y6.14): SearchPartitionSettings.parseEnabled");
    }

    /** TEST SEAM: pin the switch the way a restart with the variable set would. Pair with {@link #resetForTests()}. */
    public static void overrideEnabledForTests(boolean on) {
        enabledOverride = on;
    }

    /** TEST SEAM (A5, a proposal): every arm of a partitioned search runs the exact route. Pair with {@link #resetForTests()}. */
    public static void overrideAllArmsExactForTests(boolean on) {
        allArmsExactOverride = on;
    }

    public static void resetForTests() {
        enabledOverride = null;
        allArmsExactOverride = false;
    }
}
