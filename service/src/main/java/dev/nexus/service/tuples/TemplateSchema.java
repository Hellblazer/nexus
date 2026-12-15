// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.tuples;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/**
 * A validated RDR-205 tuple template (bead nexus-em75s.3). The document shape
 * mirrors RDR-205 §Technical Design "Registry" — the May format with the
 * substrate keys dropped: {@code tier}, {@code tiers}, {@code content_type},
 * {@code embed_from}, {@code floor}, {@code margin}, the read defaults,
 * {@code match_text}, and retention zero meaning never are not part of this
 * shape and are rejected as unknown fields by {@link TemplateSchemaParser}.
 *
 * @param name            the template's full name, e.g. {@code "mailbox/<address>"}
 * @param nameSegments     {@code name} split on {@code "/"}; a {@code "<param>"} segment
 *                          matches exactly one path segment, everything else must match
 *                          literally
 * @param keys             the pinned key set ({@code in}/{@code inp} match every key by
 *                          equality); required and non-empty
 * @param keyValues         per-key allowed value sets (nexus-em75s.36; RDR:844 —
 *                           the literal {@code aspects}' {@code queue} pinned to {@code
 *                           {aspects}}). A key absent from this map is unconstrained
 *                           (any non-blank string); a key present here must, when out()
 *                           supplies it, be one of the listed values. Declared in the
 *                           document shape via {@code keys}'s mapping form, e.g.
 *                           {@code keys: {queue: {values: [aspects]}}} — the smaller
 *                           change against moving a values-constrained field to {@link
 *                           #dimensions}, which {@link TemplateSchemaParser} also still
 *                           accepts as the flat {@code keys: [a, b]} list form for keys
 *                           needing no constraint. Every name in this map's key set is
 *                           also present in {@link #keys}.
 * @param dimensions        dimension name to schema; may be empty
 * @param idFrom            how the tuple id is formed
 * @param idDims            dimensions that also enter the id; every one named here must
 *                           be declared {@code required: true} in {@link #dimensions}
 * @param take              claim policy
 * @param retentionSeconds  {@code out}'s default TTL and its ceiling; required, positive
 * @param retentionBySuffix per-topic retention (RDR-252, nexus-igea9.4): a subspace whose last segment ends with
 *                           one of these suffixes (for example {@code --owner}) takes that many seconds as its
 *                           default TTL and ceiling in place of {@link #retentionSeconds}; the longest matching
 *                           suffix wins. Empty for every template but {@code board/ci/<topic>}.
 * @param maxBodyBytes      optional per-template ceiling on {@code body}, UTF-8 bytes
 *                           (bead nexus-r7xao). {@code null} means the global {@link
 *                           dev.nexus.service.db.TupleLimits#MAX_BODY_BYTES} cap applies
 *                           unchanged. When present it must be {@code 0 <=
 *                           maxBodyBytes <= MAX_BODY_BYTES} — {@link TemplateSchemaParser}
 *                           refuses to load a template declaring a value outside that
 *                           range, and a template can only LOWER the ceiling, never raise
 *                           it. {@code 0} means every {@code out}/reply against this
 *                           template must carry a null or empty body.
 * @param lock              RDR-211 Phase 1 Step 1 (bead nexus-rplay.3), Approach item 5.
 *                           {@code false} for every template shipped before this bead.
 *                           When {@code true}: {@code out} against an already-EXPIRED row
 *                           of this template resets it to available instead of leaving it
 *                           dead until the sweep purges it; {@code claim} and {@code renew}
 *                           move the tuple's own {@link #retentionSeconds expires_at}
 *                           forward to now plus {@code retentionSeconds}, ahead of the
 *                           lease clamp, so a long-held lock's lease is never capped
 *                           against a stale ceiling ("a lock lives as long as it is
 *                           used"); and {@code ack} on a claim against this template is
 *                           refused ({@link dev.nexus.service.db.TupleRepository#ack}),
 *                           because a consumed lock row is unobtainable until the sweep
 *                           purges it — {@code release} is the only way to end a lock
 *                           claim. Scoped entirely to templates carrying this flag: every
 *                           other template's {@code out}/{@code claim}/{@code renew}/
 *                           {@code ack} behaviour is byte-identical to before this bead.
 * @param maxLiveRows       optional per-subspace ceiling on LIVE rows (RDR-211 Scale and
 *                           Limits item 2, "a runaway writer"). {@code null} means
 *                           unbounded, the behaviour every template had before this field
 *                           existed. When present it must be a positive integer; {@link
 *                           TemplateSchemaParser} refuses a zero, negative, or non-integer
 *                           value. "Live" is exactly the predicate the read path already
 *                           uses ({@code consumed_at IS NULL AND expires_at > now()} —
 *                           {@code TupleRepository#queryOnce}, {@code TupleCensus#computeCensus}):
 *                           an acked row (body cleared, but the row itself survives until
 *                           retention purges it) and an expired row are both excluded, so
 *                           neither counts against the cap. {@code TupleRepository#writeOut}
 *                           checks this INSIDE the same transaction as the insert, before
 *                           it runs, and only against a genuinely NEW row: an idempotent
 *                           re-{@code out} of an EXISTING identity ({@code id_from: keys})
 *                           is a refire that touches only {@code expires_at} and adds no
 *                           row, so it bypasses the cap entirely rather than being refused
 *                           by it (decided here, since the RDR leaves the choice open — the
 *                           alternative, refusing a refire, would make a lock or any other
 *                           {@code id_from: keys} template's steady-state "make sure it
 *                           exists" {@code out} fail once the subspace is merely AT its
 *                           cap, which defeats the point of idempotent identity). Past the
 *                           cap, {@code out} raises {@code MaxLiveRowsExceededException}
 *                           ({@code "MaxLiveRowsExceeded"}, HTTP 429) and writes nothing.
 * @param claimLogTtlSeconds optional per-template claim-log retention (RDR-211 Scale and
 *                           Limits item 6, "claim-log volume"), SHORTER than the engine's
 *                           own {@code NX_TUPLE_CLAIM_LOG_TTL_DAYS} default ({@link
 *                           TemplateRegistry#claimLogTtlSeconds()}). {@code null} means the
 *                           engine default applies unchanged, the behaviour every template
 *                           had before this field existed. {@link TemplateSchemaParser}
 *                           only checks "positive integer" here — unlike {@code
 *                           maxBodyBytes}, whose ceiling ({@code TupleLimits.MAX_BODY_BYTES})
 *                           is a compile-time constant the parser can see on its own, the
 *                           engine's claim-log-TTL default is resolved from an environment
 *                           variable only once {@code TemplateRegistry.loadAtBoot} runs, so
 *                           the "may only shorten, never lengthen" comparison and the
 *                           "exceeds this template's own retention_seconds by more than one
 *                           sweep interval" boot check (existing, previously registry-wide)
 *                           both live in {@code TemplateRegistry#load}, alongside each
 *                           other, where that default is actually known — a boot-time
 *                           refusal, not a parse-time one (decided here; the RDR leaves the
 *                           choice open). {@code TupleRepository#insertClaimLog} reads the
 *                           effective value through {@code
 *                           TemplateRegistry#effectiveClaimLogTtlSeconds(String)}.
 * @param replaceRestartsClock RDR-265 (bead nexus-9hs8z.1): {@code false} for every template that does not
 *                           declare {@code replace_restarts_clock: true}. When {@code true}, a replace of a LIVE,
 *                           unclaimed row restarts its {@code created_at} and {@code expires_at} (the engine half
 *                           is nexus-9hs8z.2; this field only carries the declaration). {@link
 *                           TemplateSchemaParser} accepts it only on an {@code id_from: keys+nonce} template that is
 *                           not {@code lock} and has {@code take} disabled, and refuses it at load otherwise. Part
 *                           of the registry digest and of {@code registry()}, both only when {@code true}, so a
 *                           template without it keeps the shape and digest contribution it had before.
 * @param doc               optional documentation block (RDR-239, bead nexus-mdbds.2.10):
 *                           {@code null} when the template declares none. Documentation
 *                           only; it never changes what {@code out} accepts. Part of the
 *                           registry digest when present.
 */
public record TemplateSchema(
        String name,
        List<String> nameSegments,
        List<String> keys,
        Map<String, List<String>> keyValues,
        Map<String, Dimension> dimensions,
        IdFrom idFrom,
        List<String> idDims,
        Take take,
        long retentionSeconds,
        Long maxBodyBytes,
        boolean lock,
        Long maxLiveRows,
        Long claimLogTtlSeconds,
        Map<String, Long> retentionBySuffix,
        boolean replaceRestartsClock,
        TemplateDoc doc) {

    public TemplateSchema {
        Objects.requireNonNull(name, "name");
        Objects.requireNonNull(idFrom, "idFrom");
        Objects.requireNonNull(take, "take");
        nameSegments = List.copyOf(nameSegments);
        keys = List.copyOf(keys);
        Map<String, List<String>> copiedKeyValues = new LinkedHashMap<>();
        for (var e : keyValues.entrySet()) {
            copiedKeyValues.put(e.getKey(), List.copyOf(e.getValue()));
        }
        keyValues = Map.copyOf(copiedKeyValues);
        dimensions = Map.copyOf(dimensions);
        idDims = List.copyOf(idDims);
        retentionBySuffix = Map.copyOf(retentionBySuffix);
    }

    /**
     * The default TTL and ceiling of a row written to {@code subspace}: the longest {@link #retentionBySuffix} entry
     * whose suffix the subspace's last segment ends with, else {@link #retentionSeconds}.
     */
    public long retentionSecondsFor(String subspace) {
        if (retentionBySuffix.isEmpty() || subspace == null) {
            return retentionSeconds;
        }
        String last = subspace.substring(subspace.lastIndexOf('/') + 1);
        String best = null;
        for (String suffix : retentionBySuffix.keySet()) {
            if (last.endsWith(suffix) && (best == null || suffix.length() > best.length())) {
                best = suffix;
            }
        }
        return best == null ? retentionSeconds : retentionBySuffix.get(best);
    }

    /** The longest retention any subspace of this template can take. */
    public long maxRetentionSeconds() {
        long max = retentionSeconds;
        for (long v : retentionBySuffix.values()) {
            max = Math.max(max, v);
        }
        return max;
    }

    /** The same template carrying {@code doc}. */
    public TemplateSchema withDoc(TemplateDoc newDoc) {
        return new TemplateSchema(name, nameSegments, keys, keyValues, dimensions, idFrom, idDims, take,
                retentionSeconds, maxBodyBytes, lock, maxLiveRows, claimLogTtlSeconds, retentionBySuffix,
                replaceRestartsClock, newDoc);
    }

    /** The same template with no {@code doc}: what a non-classpath template falls back to when its
     *  doc block fails (RDR-239 S3). */
    public TemplateSchema withoutDoc() {
        return new TemplateSchema(name, nameSegments, keys, keyValues, dimensions, idFrom, idDims, take,
                retentionSeconds, maxBodyBytes, lock, maxLiveRows, claimLogTtlSeconds, retentionBySuffix,
                replaceRestartsClock, null);
    }

    /** True when {@link #name} carries no {@code <param>} segment (a literal name). */
    public boolean isLiteral() {
        return nameSegments.stream().noneMatch(TemplateSchema::isParamSegment);
    }

    static boolean isParamSegment(String segment) {
        return segment.startsWith("<") && segment.endsWith(">");
    }

    /** {@code dimensions} entry: name to type, allowed values, and whether required. */
    public record Dimension(String type, List<String> values, boolean required) {
        public Dimension {
            if (values != null) {
                values = List.copyOf(values);
            }
        }
    }

    /** Claim policy. Only {@code enabled} is required; the rest are nullable ceilings. */
    public record Take(boolean enabled, Long defaultLeaseSeconds, Long maxLeaseSeconds, Long maxAttempts) {
    }

    /** How the tuple id is formed. Wire values are the RDR-205 document-shape strings. */
    public enum IdFrom {
        KEYS("keys"),
        KEYS_NONCE("keys+nonce"),
        KEYS_BODY("keys+body");

        private final String wire;

        IdFrom(String wire) {
            this.wire = wire;
        }

        public String wire() {
            return wire;
        }

        static IdFrom fromWire(String wire) {
            for (IdFrom v : values()) {
                if (v.wire.equals(wire)) {
                    return v;
                }
            }
            return null;
        }
    }
}
