// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * RDR-270 (nexus-w47y6.14): the partitioned search's switches.
 *
 * <p>{@code NX_SEARCH_PARTITION} is the off-switch (Technical Design, Off-switch S4). It is read once, when this class is first used, the
 * way {@code NX_SEARCH_EXACT_MAX_ROWS} is read, so turning the partition off or on takes an engine restart. Only the word {@code off}
 * (any case, surrounding space ignored) turns it off; unset, blank and every other value leave it on.
 *
 * <p>The two test seams hold state on this class on purpose: the partition's decision is made deep inside the search statement, where no
 * test can hand a value in. {@link #resetForTests()} puts both back.
 */
public final class SearchPartitionSettings {

    private SearchPartitionSettings() { }

    /** The off-switch (S4): {@code off} turns the partition off, anything else (or unset) leaves it on. */
    public static final String ENV = "NX_SEARCH_PARTITION";

    private static final boolean ENABLED_FROM_ENV = parseEnabled(System.getenv(ENV));

    private static volatile Boolean enabledOverride;
    private static volatile boolean allArmsExactOverride;

    /** {@code NX_SEARCH_PARTITION} as the engine reads it once at class init; {@code null} and blank are on. */
    public static boolean parseEnabled(String raw) {
        return raw == null || !"off".equalsIgnoreCase(raw.strip());
    }

    /** Whether the partition is on: the environment's reading, unless a test pinned it. */
    static boolean enabled() {
        Boolean o = enabledOverride;
        return o != null ? o : ENABLED_FROM_ENV;
    }

    /** Test-only mode (A5): every arm of a partitioned search runs the exact route, so its page can be compared with one exact statement. */
    static boolean allArmsExact() {
        return allArmsExactOverride;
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
