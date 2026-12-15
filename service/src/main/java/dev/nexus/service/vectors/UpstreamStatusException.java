// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * An embedding upstream (Voyage) answered a non-2xx status the retry loop gives up on, other than 401/403
 * ({@link UpstreamAuthException}) and 429 ({@link UpstreamRateLimitedException}). Thrown by {@link CceEmbedder}
 * (as its subclass {@link CceEmbedder.CceStatusException}) and by {@link VoyageEmbedder}, so every handler that
 * reaches an embedder maps upstream statuses by ONE rule, {@link #mappedHttpStatus()}, instead of answering a bare
 * 500 with the upstream's reason dropped.
 */
public class UpstreamStatusException extends RuntimeException {
    /** The most characters of an upstream message a response or log line carries. */
    public static final int DETAIL_MAX = 500;

    private final int status;

    public UpstreamStatusException(int status, String message) {
        super(message);
        this.status = status;
    }

    /** The upstream HTTP status the retry loop gave up on. */
    public int status() {
        return status;
    }

    /**
     * The status this service answers with: 422 when the upstream refused the request's own content (400, 413,
     * 422; resending the same body fails the same way), 502 for any other 4xx (402 billing, 404 route or model:
     * an operator-side failure, not this request's), and 0 for a non-4xx, which the handler answers as it answers
     * any unexpected failure.
     */
    public int mappedHttpStatus() {
        if (status == 400 || status == 413 || status == 422) return 422;
        if (status >= 400 && status < 500) return 502;
        return 0;
    }

    /** An upstream message for a response or log line: null-safe, and cut at {@link #DETAIL_MAX}. */
    public static String clip(String message) {
        if (message == null || message.isBlank()) return "upstream error (no message)";
        return message.length() <= DETAIL_MAX ? message : message.substring(0, DETAIL_MAX) + "...";
    }

    /** {@link #clip} of this exception's message. */
    public String detail() {
        return clip(getMessage());
    }
}
