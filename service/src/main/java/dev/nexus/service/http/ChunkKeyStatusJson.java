// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import dev.nexus.service.vectors.ChunkKeyAllowlistActivity;

/**
 * The {@code /v1/status} fields of the chunk-metadata allow-list's log mode (RDR-236 Phase 4 Step 2a, nexus-6pfgb.66),
 * all [additive]. One request is counted once per label it carries, so the view's counts need not add up to the total.
 *
 * <ul>
 *   <li>{@code chunk_metadata_key_would_refuse_total}: number, offending requests since boot.</li>
 *   <li>{@code chunk_metadata_key_would_refuse_by_route_class}: array of {@code {route, key_class, count}},
 *       one per route and key class seen; {@code key_class} is document, position, legacy or other.</li>
 *   <li>{@code chunk_metadata_key_refused_total}: number, offending requests since boot that the engine answered with
 *       the 422 {@code chunk_metadata_key_refused} (Step 2c, {@code enforce} mode); zero in log-only mode. Each is
 *       also in the would-refuse total. The mode itself is the separate {@code chunk_key_check_mode} field.</li>
 *   <li>{@code chunk_metadata_key_checked_total}: number, requests since boot the check examined (a non-bypass request
 *       that carried chunk metadata, offending or not): the denominator of the two counts above (Step 2c).</li>
 *   <li>{@code chunk_metadata_key_check_failed_total}: number, requests since boot whose check threw inside the engine
 *       and were let through unexamined (the check fails open, in enforce too, Sam's ruling); non-zero means enforce
 *       let some writes through (Step 2c).</li>
 *   <li>{@code chunk_metadata_key_log_overflow_total}: number, offending requests since boot that the log limiter had
 *       no slot for, so they share one overflow line; non-zero means the log missed writers (Step 2b prep).</li>
 * </ul>
 *
 * <p>Every label here is fixed by the engine (a route name, one of four classes), so the body carries no
 * client-supplied text. That is deliberate: {@code GET /v1/status} has no tenant scope, so any caller sees the whole
 * engine's status, and a key name, {@code User-Agent} or client version would show one tenant's strings to every
 * other tenant. The per-key and per-client detail is in the {@code chunk_metadata_key_would_refuse} log line, which
 * is rate limited per route, tenant, collection, key set and client and so names every distinct writer while the
 * limiter has room (past its 10,000 keys new writers share one overflow line: the log is a sample).
 */
final class ChunkKeyStatusJson {

    private ChunkKeyStatusJson() {
    }

    /** The fields above, each led by a comma, ready to append inside the status object. */
    static String fields() {
        StringBuilder b = new StringBuilder(256);
        b.append(",\"chunk_metadata_key_would_refuse_total\":").append(ChunkKeyAllowlistActivity.wouldRefuseTotal());
        b.append(",\"chunk_metadata_key_would_refuse_by_route_class\":[");
        boolean first = true;
        for (var e : ChunkKeyAllowlistActivity.byRouteClass()) {
            b.append(first ? "" : ",").append("{\"route\":").append(HttpUtil.jsonString(e.route()))
                .append(",\"key_class\":").append(HttpUtil.jsonString(e.keyClass()))
                .append(",\"count\":").append(e.count()).append('}');
            first = false;
        }
        b.append(']');
        b.append(",\"chunk_metadata_key_refused_total\":").append(ChunkKeyAllowlistActivity.refusedTotal());
        b.append(",\"chunk_metadata_key_checked_total\":").append(ChunkKeyAllowlistActivity.checkedTotal());
        b.append(",\"chunk_metadata_key_check_failed_total\":").append(ChunkKeyAllowlistActivity.checkFailedTotal());
        b.append(",\"chunk_metadata_key_log_overflow_total\":").append(ChunkKeyAllowlistActivity.logOverflowTotal());
        return b.toString();
    }
}
