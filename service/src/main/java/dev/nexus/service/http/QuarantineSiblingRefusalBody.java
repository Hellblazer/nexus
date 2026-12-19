// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import dev.nexus.service.db.QuarantineOrigin;

/**
 * The body of the typed 409 a SQL quarantine mover's sibling refusal is answered with (nexus-p2m1x.39, RDR-229 P4.G): a collection that is not a
 * quarantine collection bears the {@code quarantine-<origin>} name, or (pre-drop only) chunks of another collection still carry it, so
 * {@code gc_quarantine_orphans} (and its bounded and floored forms) and {@code reaper_quarantine_chunks} refused with SQLSTATE 22023 and moved nothing. Both
 * refusals share one {@code reason}, since a client does the same for either; the prose and the remedy are the ones true for the refusal in {@code detail}. Built here, not in {@link HttpUtil}, which is at its size cap.
 * {@code error} is the prose, {@code reason} the stable key a client decides on, {@code detail} the engine's own message (it names the row and the
 * origin) and {@code remedy} what an operator does about it ({@link QuarantineOrigin#siblingRefusalRemedy}).
 */
final class QuarantineSiblingRefusalBody {

    /** The stable {@code reason} of the typed 409. Part of the wire contract: clients key on it ({@code nexus.db.engine_reasons}). */
    static final String REASON = "quarantine_sibling_not_quarantine";

    private QuarantineSiblingRefusalBody() {
    }

    static String of(String detail) {
        boolean held = detail != null && detail.contains(QuarantineOrigin.SIBLING_NAME_HELD_MARKER);
        String error = held ? "chunks of another collection still carry the quarantine sibling's name"
            : "a collection that is not a quarantine collection bears the quarantine sibling's name";
        return "{\"error\":" + HttpUtil.jsonString(error)
            + ",\"reason\":\"" + REASON + "\""
            + ",\"sqlstate\":\"22023\""
            + ",\"detail\":" + HttpUtil.jsonString(detail)
            + ",\"remedy\":" + HttpUtil.jsonString(QuarantineOrigin.siblingRefusalRemedy(detail))
            + "}";
    }
}
