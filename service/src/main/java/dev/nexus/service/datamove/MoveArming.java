// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;

import java.util.Locale;
import java.util.function.Function;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35; Sam 2026-12-05, ask rdr229-p41-arming, option 2): the arming of an irreversible data move. A move that drops data
 * with no way back but a point-in-time restore registers by itself on an install where nothing stands in its way, and waits for an operator on an
 * install that says so: the deploy sets {@link #ENV}, and with it on the registering pass also requires an arm row in
 * {@value #TABLE} for the move's label. The operator writes the row, by SQL on the operator connection, after taking the restore point
 * ({@code docs/runbooks/rdr-229-p41-arm.md}); there is no CLI verb for it.
 *
 * <p>The setting is generic on purpose (it names no feature and no product text): it is a deploy value read from the environment like the engine's
 * other {@code NX_} settings, and any later irreversible move uses the same table and setting. <b>Default off</b>: unset or blank means automatic.
 * Because off is the dangerous direction, a value that is neither on nor off is refused ({@link IllegalArgumentException}) and the pass that reads it
 * fails instead of reading a typo as "automatic" (the status route answers with the key omitted).
 */
public final class MoveArming {

    /** The deploy setting: {@code 1}, {@code true}, {@code on} or {@code yes} requires an arm row; unset, blank, {@code 0}, {@code false}, {@code off} or {@code no} does not. */
    public static final String ENV = "NX_IRREVERSIBLE_MOVE_ARM_REQUIRED";

    /** The arm table in schema {@code nexus} (changeset {@value #CHANGESET_ID}): one row per armed move label. */
    public static final String TABLE = "irreversible_move_arms";

    /** The changeset that creates {@value #TABLE}; released inert; the hold on {@code NamePathRetired.PRESENT=true} in {@code scripts/release-holds.txt} guards the drop. */
    public static final String CHANGESET_ID = "vectors-093-1";

    private MoveArming() { /* static */ }

    /** {@link #armRequired(Function)} over the process environment. */
    public static boolean armRequired() {
        return armRequired(System::getenv);
    }

    /**
     * Whether {@code env} says an arm row is required.
     *
     * @throws IllegalArgumentException when {@link #ENV} is set to something that is neither on nor off
     */
    public static boolean armRequired(Function<String, String> env) {
        String raw = env.apply(ENV);
        if (raw == null || raw.isBlank()) {
            return false;
        }
        return switch (raw.strip().toLowerCase(Locale.ROOT)) {
            case "1", "true", "on", "yes" -> true;
            case "0", "false", "off", "no" -> false;
            default -> throw new IllegalArgumentException(ENV + " must be on (1, true, on, yes) or off (0, false, off, no); got '" + raw + "'");
        };
    }

    /** Whether {@code nexus.}{@value #TABLE} holds a row for {@code moveLabel}. */
    public static boolean armed(DSLContext ctx, String moveLabel) {
        return ctx.fetchExists(DSL.table(DSL.name("nexus", TABLE)),
            DSL.field(DSL.name("move_label"), String.class).eq(moveLabel));
    }
}
