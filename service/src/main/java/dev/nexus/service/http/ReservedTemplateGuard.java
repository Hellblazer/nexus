// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import java.util.Set;

/**
 * The templates only the engine writes (RDR-264 Step 3). A client {@code out}, the {@code reply} of a client
 * {@code ack}, and a {@code wait} spec carrying {@code announce} (which stamps the rows it returns), whose subspace
 * resolves to one is refused 403 {@code reserved_template}, whatever the credential. The engine posts through
 * {@code TupleRepository}, never through the route, so the refusal sits here and the repository stays open to it (the same split as {@link BoardCiGuard}'s {@code reserved_dim}).
 *
 * <p>The judgment is by the RESOLVED template name, never the subspace's spelling or a key's value, so a third
 * project value (which resolves to the template and would fail its schema) is refused as reserved, not as a schema
 * error. The other routes cannot reach such a subspace: {@code in} and {@code inp} are refused by the template's
 * {@code take.enabled: false}, and {@code nack}, {@code renew} and {@code release} need a claim id only a take mints.
 */
final class ReservedTemplateGuard {

    /** RDR-264: the write notices of the T2 memory projects the board reads. */
    static final String NOTICE_MEMORY = "notice/memory/<project>";
    /** The error code a refused write carries. */
    static final String RESERVED_TEMPLATE = "reserved_template";

    private static final Set<String> ENGINE_ONLY = Set.of(NOTICE_MEMORY);

    private ReservedTemplateGuard() {
    }

    /** True when {@code resolvedTemplate} (from {@code TupleRepository.resolveTemplateName}, null for none) is the engine's alone. */
    static boolean isReserved(String resolvedTemplate) {
        return resolvedTemplate != null && ENGINE_ONLY.contains(resolvedTemplate);
    }

    /**
     * The 403 body: the typed {@code error}/{@code detail} pair every other tuple refusal carries, plus the {@code code}
     * field {@code reserved_dim} uses, so a client reads the code from either.
     */
    static String refusalBody(String resolvedTemplate) {
        return "{\"error\":" + HttpUtil.jsonString(RESERVED_TEMPLATE)
            + ",\"code\":" + HttpUtil.jsonString(RESERVED_TEMPLATE)
            + ",\"detail\":" + HttpUtil.jsonString("the template " + resolvedTemplate
                + " is written by the engine alone; a client out, an ack reply or a wait with announce to it is refused") + "}";
    }
}
