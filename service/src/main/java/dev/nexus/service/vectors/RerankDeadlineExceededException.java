// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

/**
 * A local rerank ran out of time between sub-batches (GH #1716): the earlier of the request's deadline and the
 * rerank budget ({@link CrossEncoderReranker#DEADLINE_ENV}) passed before the next sub-batch's permit was
 * taken, or while it waited for one.
 *
 * <p>A {@link RerankUpstreamException} so any caller that already degrades on a failed rerank keeps working;
 * {@code RerankStage} catches this type first and answers with the fused order unchanged, never a 503 and
 * never a partial ranking. The scores of the finished sub-batches are discarded: scored and unscored
 * candidates are not ranked against each other.
 */
public final class RerankDeadlineExceededException extends RerankUpstreamException {

    private static final long serialVersionUID = 1L;

    private final String limit;
    private final int subBatchesDone;
    private final int subBatches;
    private final long elapsedMs;

    /**
     * @param limit          which limit tripped: {@code budget} or {@code request_deadline}
     * @param subBatchesDone sub-batches finished in the call that ran out, not in the whole search
     * @param subBatches     sub-batches that call had
     * @param elapsedMs      milliseconds from the start of the search's scoring
     */
    public RerankDeadlineExceededException(String limit, int subBatchesDone, int subBatches, long elapsedMs) {
        super("the local rerank ran out of time (limit=" + limit + ", " + elapsedMs + " ms into scoring): the call"
                + " that ran out finished " + subBatchesDone + " of " + subBatches
                + " sub-batches; results are in the order they had before the rerank");
        this.limit = limit;
        this.subBatchesDone = subBatchesDone;
        this.subBatches = subBatches;
        this.elapsedMs = elapsedMs;
    }

    /** Which limit tripped: {@code budget} or {@code request_deadline}. */
    public String limit() { return limit; }

    /** Sub-batches of the call that ran out whose scores were computed (and discarded) before the deadline. */
    public int subBatchesDone() { return subBatchesDone; }

    /** Sub-batches the call that ran out had. */
    public int subBatches() { return subBatches; }

    /** Milliseconds from the start of scoring to the refusal. */
    public long elapsedMs() { return elapsedMs; }
}
