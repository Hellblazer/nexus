// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * RDR-270 (nexus-w47y6.14): the partitioned search's switches.
 *
 * <p>{@code NX_SEARCH_PARTITION} is the off-switch (Technical Design, Off-switch S4). It is read once, when this class is first used, the
 * way {@code NX_SEARCH_EXACT_MAX_ROWS} is read, so turning the partition off or on takes an engine restart. The value is {@code on} or
 * {@code off} (any case, surrounding space ignored); unset and blank are {@code on}. Any other value refuses to start, as the sibling
 * {@code NX_SEARCH_*} knobs do ({@code event=pg_session_env_invalid}): a typo must not leave the switch silently in the wrong state.
 *
 * <p>The default is on again since 2026-12-22 (nexus-w47y6.19). It was off from 2026-12-18 (nexus-w47y6.16) because RDR-270 Step 4's D4
 * failed its pass bar at 5 arm permits and a pool of 10; a fresh D4 passed criteria 1 to 4 at {@code NX_SEARCH_FANOUT_ARM_PERMITS=10},
 * {@code NX_POOL_SIZE=12} and {@code NX_SEARCH_FANOUT_BUDGET_MS=25000}, and those are now the shipped defaults.
 *
 * <p>The two test seams hold state on this class on purpose: the partition's decision is made deep inside the search statement, where no
 * test can hand a value in. {@link #resetForTests()} puts both back.
 */
public final class SearchPartitionSettings {

    private SearchPartitionSettings() { }

    /** The partition switch (S4): {@code off} turns the partition off, {@code on} or unset leaves it on, anything else is refused at boot. */
    public static final String ENV = "NX_SEARCH_PARTITION";

    private static final boolean ENABLED_FROM_ENV = parseEnabled(System.getenv(ENV));

    private static volatile Boolean enabledOverride;
    private static volatile boolean allArmsExactOverride;

    /**
     * {@code NX_SEARCH_PARTITION} as the engine reads it once at class init: {@code on}, {@code off}, or unset or blank (on).
     *
     * @throws IllegalArgumentException for any other value, naming the variable
     */
    public static boolean parseEnabled(String raw) {
        if (raw == null || raw.isBlank()) {
            return true;
        }
        String v = raw.strip();
        if ("on".equalsIgnoreCase(v)) {
            return true;
        }
        if ("off".equalsIgnoreCase(v)) {
            return false;
        }
        throw new IllegalArgumentException(ENV + " must be on or off (default on), got: " + raw);
    }

    /**
     * Boot-time touch, for the same class-init reason as {@code PgSession.startupSearchExactMaxRows()}: a malformed value must fail at
     * boot, not at the first search.
     *
     * @return the switch as the environment sets it, for the boot log line
     */
    public static boolean startupEnabled() {
        return ENABLED_FROM_ENV;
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
