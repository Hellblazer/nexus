// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.http.HttpUtil;

import java.util.List;
import java.util.function.Supplier;

/**
 * RDR-229 P4.0 stage A (nexus-p2m1x.34): the engine's boot floor. The engine serves collection-scoped routes only once three things hold: gate 3 has
 * latched, the name-key drop move (P3.7) has {@code completed_at}, and every P3.5b changeset has applied. Until then it serves migration-only: it boots,
 * applies its changesets and runs the move worker and the reconciler, and the route boundary ({@code BootFloorFilter}) refuses every collection-scoped
 * route with a typed 503 that names what is missing. It never exits at boot: the worker and the reconciler start only after {@code service.start()}, so
 * an engine that exited would never run the moves its floor waits for (T2 {@code 229-research-59}).
 *
 * <p>The floor is a read of the completion check's latest sample ({@link CompletionBootWork#bootFloor()}), so it lifts in the running process when the
 * worker records a {@code completed_at} or a reconciler pass ends (RDR-229 item 6): the check re-reads on those events. It is monotone like the facts
 * behind it (a latch that was written stays, a move that completed stays complete, a changeset that applied stays applied), and closed while there is
 * nothing to read ({@link #over}).
 *
 * <p>{@code missing} reuses the vocabulary of the 409 {@code rename_refused} ({@link RenameReadiness.Missing}, spelled as
 * {@code RenameRefusedException.wireValue}), plus {@link #GATE3_LATCH} for the one condition a rename never waits on by name. It names no collection,
 * tenant or index: {@code /v1/status} carries it unauthenticated.
 */
@FunctionalInterface
public interface BootFloor {

    /** The wire value of the floor's first condition: gate 3 has not latched on this install. */
    String GATE3_LATCH = "gate3_latch";

    /** {@code reason} of the 503 a collection-scoped route answers while the floor is closed. Wire contract. */
    String REASON = HttpUtil.BOOT_FLOOR_REASON;

    /** How long a refused client is told to wait before it asks again, in seconds ({@code Retry-After}). */
    int RETRY_AFTER_SECONDS = 5;

    /** The environment variable that turns the floor off, for a store that cannot reach it (below). Only the value {@code off} does. */
    String OFF_ENV = "NX_BOOT_FLOOR";

    /**
     * Whether the engine binds the floor: on unless {@value #OFF_ENV} is {@code off} (case-insensitive); any other value, or none, is on, so a typo
     * never opens the engine. The switch is for the test substrate and for a developer's scratch engine, which boot FRESH stores: a fresh install
     * cannot reach gate 3 in its first process (the CONTINUE changesets its walk skipped apply at the next boot, {@code Rdr229FreshInstallRenameRestartTest}),
     * so with the floor on every collection route of a fresh engine answers 503 {@code boot_floor} until one restart. Production leaves it on.
     */
    static boolean enabled(java.util.function.Function<String, String> env) {
        return !"off".equalsIgnoreCase(env.apply(OFF_ENV));
    }

    /** Where the floor stands now: from memory, never a query. */
    State state();

    /**
     * The floor of an engine whose completion check is built after the listener starts ({@code Main}): it reads {@code check} per call and is closed,
     * never open, while there is no check or the check has not sampled, so no collection route serves in the window with the floor unknown.
     */
    static BootFloor over(Supplier<CompletionBootWork> check) {
        return () -> {
            CompletionBootWork c = check.get();
            return c == null ? State.UNREAD : c.bootFloor();
        };
    }

    /**
     * @param held    every condition holds: collection-scoped routes serve
     * @param missing the conditions that do not, in the order the chain meets them; empty when {@code held}
     */
    record State(boolean held, List<String> missing) {

        public State {
            missing = List.copyOf(missing);
        }

        /** Every condition holds. */
        public static final State HELD = new State(true, List.of());

        /** Nothing to read yet: the check does not exist or has not sampled. */
        public static final State UNREAD = refused(List.of(dev.nexus.service.db.RenameRefusedException.wireValue(RenameReadiness.Missing.READINESS_UNREADABLE)));

        /** A closed floor missing {@code missing}. */
        public static State refused(List<String> missing) {
            return new State(false, missing);
        }

        private String missingJson() {
            StringBuilder b = new StringBuilder(64).append('[');
            for (int i = 0; i < missing.size(); i++) {
                b.append(i == 0 ? "" : ",").append(HttpUtil.jsonString(missing.get(i)));
            }
            return b.append(']').toString();
        }

        /** The {@code boot_floor} field of {@code GET /v1/status}: {@code {"held":bool,"missing":[names]}}. */
        public String statusJson() {
            return "{\"held\":" + held + ",\"missing\":" + missingJson() + "}";
        }

        /** The 503 body: {@code error} in words, {@code reason} {@value BootFloor#REASON} and {@code missing}. */
        public String refusalBody() {
            return "{\"error\":" + HttpUtil.jsonString(
                "the engine is serving migration-only: collection routes are refused until gate 3 has latched, the name-key drop move "
                    + "has completed and every P3.5b changeset has applied (RDR-229); waiting for: " + String.join(", ", missing))
                + ",\"reason\":" + HttpUtil.jsonString(REASON) + ",\"missing\":" + missingJson()
                + ",\"retry_after_seconds\":" + RETRY_AFTER_SECONDS + "}";
        }
    }
}
