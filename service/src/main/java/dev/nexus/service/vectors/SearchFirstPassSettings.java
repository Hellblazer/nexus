// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * nexus-qouqu.1.30: the off switch of the forced-index first pass that a filtered search over several collections takes.
 *
 * <p>{@code NX_SEARCH_MULTI_FIRST_PASS} is {@code on} or {@code off} (any case, surrounding space ignored); unset and blank are
 * {@code on}. Off, such a search takes the first pass a search of one collection takes: the planner is left alone, and a short page
 * is counted and then ranked exact or walked again. {@code NX_SEARCH_FILTERED_EXACT_MAX_ROWS=0} is a wider switch, which removes the
 * first pass and its repair for one collection too.
 *
 * <p>Read once, when this class is first used, like {@code NX_SEARCH_PARTITION}, so a change takes an engine restart. Any other
 * value refuses to start.
 */
public final class SearchFirstPassSettings {

    private SearchFirstPassSettings() { }

    public static final String MULTI_ENV = "NX_SEARCH_MULTI_FIRST_PASS";

    private static final boolean MULTI_FROM_ENV = parseMulti(System.getenv(MULTI_ENV));

    private static volatile Boolean multiOverride;

    /**
     * {@code NX_SEARCH_MULTI_FIRST_PASS} as the engine reads it: {@code on}, {@code off}, or unset or blank (on).
     *
     * @throws IllegalArgumentException for any other value, naming the variable
     */
    public static boolean parseMulti(String raw) {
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
        throw new IllegalArgumentException(MULTI_ENV + " must be on or off (default on), got: " + raw);
    }

    /**
     * Boot-time touch, so that a malformed value fails at boot and not at the first search.
     *
     * @return the switch as the environment sets it, for the boot log line
     */
    public static boolean startupMultiEnabled() {
        return MULTI_FROM_ENV;
    }

    /** Whether the forced first pass over several collections is on: the environment's reading, unless a test pinned it. */
    static boolean multiEnabled() {
        Boolean o = multiOverride;
        return o != null ? o : MULTI_FROM_ENV;
    }

    /** TEST SEAM: pin the switch the way a restart with the variable set would. Pair with {@link #resetForTests()}. */
    public static void overrideMultiEnabledForTests(boolean on) {
        multiOverride = on;
    }

    public static void resetForTests() {
        multiOverride = null;
    }
}
