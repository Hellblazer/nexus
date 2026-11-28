// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.sun.net.httpserver.HttpExchange;
import dev.nexus.service.vectors.ChunkKeyAllowlistCheck;

import java.io.IOException;
import java.util.Collection;

/**
 * The route side of the chunk-metadata allow-list (RDR-236 Phase 4 Step 2c, nexus-6pfgb.66), shared by the vector and
 * catalog handlers: runs the check with the request's client identity and, in ENFORCE mode, answers the typed 422
 * {@code chunk_metadata_key_refused}. The caller returns at once on true, before any write, embed or ledger effect.
 */
final class ChunkKeyGate {

    private ChunkKeyGate() {
    }

    /** @return true when the 422 was sent; the check itself never throws */
    static boolean refused(HttpExchange ex, ChunkKeyAllowlistCheck check, String tenant, String collection,
                           String route, Collection<?> metadatas, int requested) throws IOException {
        var headers = ex.getRequestHeaders();
        var refusal = check.observe(tenant, collection, route, metadatas, requested,
            headers.getFirst("User-Agent"), headers.getFirst(VectorHandler.CLIENT_VERSION_HEADER));
        if (refusal == null) {
            return false;
        }
        HttpUtil.sendChunkKeyRefused(ex, refusal);
        return true;
    }
}
