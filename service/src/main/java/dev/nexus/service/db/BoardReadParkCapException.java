// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

/**
 * RDR-264 Step 5 typed error: a {@code board-read} bearer already holds {@link TupleWaitRegistry#MAX_BOARD_READ_PARKED}
 * parked {@code /rd} or {@code /wait} calls, so a third that would park is refused. Thrown at the moment of taking
 * the park slot, after the call's own immediate probe found nothing, so the caller's back-off is always an empty probe
 * ({@code TupleHandler} renders that empty shape beside this error). A new code, not a reuse of {@link
 * ParkCapExceededException}: that code's scope names only the engine-wide and per-claimant caps, and an operator counts
 * the bearer limit apart from them.
 */
public final class BoardReadParkCapException extends TupleException {

    public BoardReadParkCapException(int limit) {
        super("BoardReadParkCap", 429,
                "a board-read bearer may hold at most " + limit + " parked calls; back off and retry");
    }
}
