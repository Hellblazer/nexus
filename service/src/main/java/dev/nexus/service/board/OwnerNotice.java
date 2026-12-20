// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import java.time.Instant;

/**
 * The text of the notice a non-member owner gets when a claimed push goes red (nexus-o5x5r): a pure function of the
 * owner row, so the same row always gives the same bytes and a second send under the same nonce is the same tuple.
 */
final class OwnerNotice {

    private OwnerNotice() {
    }

    /**
     * @param base      the topic family (the CI branch's topic)
     * @param sha       the owner row's red tip
     * @param handOffAt when the red goes to the next responder if nobody acknowledged: the row's {@code episode_at}
     *                  plus the topic's deadline
     */
    static String body(String base, String sha, Instant handOffAt) {
        String subspace = "board/ci/" + base + "--owner";
        String keys = "{\"topic\": \"" + base + "--owner\"}";
        return "CI is red on " + base + " at " + sha + ". You claimed the push that made it, so the red is yours to fix. "
            + "If nobody acknowledges it by " + handOffAt + " it goes to the next responder.\n"
            + "Check the board first: the red may have moved on.\n"
            + "To say you have it:\n"
            + "tuple_out(subspace=\"" + subspace + "\", keys=" + keys + ", dims={\"kind\": \"ack\", \"sha\": \"" + sha
            + "\"}, nonce=\"<any new value>\")\n"
            + "If it is not yours:\n"
            + "tuple_out(subspace=\"" + subspace + "\", keys=" + keys + ", dims={\"kind\": \"disclaim\", \"sha\": \""
            + sha + "\"}, nonce=\"<any new value>\")\n"
            + "Use a new nonce for each call: one nonce with different dims is refused.";
    }
}
