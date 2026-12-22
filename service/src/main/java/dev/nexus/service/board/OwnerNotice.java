// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import java.time.Instant;

/**
 * The text of the notice a non-member owner gets when a claimed push goes red (nexus-o5x5r): a pure function of the
 * owner row, so the same row always gives the same bytes and a second send under the same nonce is the same tuple. The two
 * board calls it names carry concrete nonces ({@code ack-<sha12>-<episode>}, {@code disclaim-<sha12>-<episode>}), distinct from
 * each other, so the thread invents nothing and the second call is never refused as one nonce with other dims. The episode
 * (the owner row's {@code episode_at} in milliseconds, base 36) is in both: a second red on the same tip and owner is a new
 * episode, and an ack that repeated the first red's nonce would be the same tuple and move no stall clock.
 */
final class OwnerNotice {

    private OwnerNotice() {
    }

    /**
     * @param base      the topic family (the CI branch's topic)
     * @param sha       the owner row's red tip
     * @param episode   the owner row's {@code episode_at}, which keys the two board nonces
     * @param handOffAt when the red goes to the next responder if nobody acknowledged: the row's {@code episode_at}
     *                  plus the topic's deadline
     */
    static String body(String base, String sha, Instant episode, Instant handOffAt) {
        String subspace = "board/ci/" + base + "--owner";
        String keys = "{\"topic\": \"" + base + "--owner\"}";
        String suffix = sha.substring(0, Math.min(12, sha.length())) + "-" + Long.toString(episode.toEpochMilli(), 36);
        return "CI is red on " + base + " at " + sha + ". Your push is the earliest suspect: you claimed it, so the red is "
            + "yours until it is handed on. If nobody takes it with the board call below by " + handOffAt
            + " it goes to the next responder; an ack with via=wake only says you saw it and does not stop that.\n"
            + "Check the board first: the red may have moved on.\n"
            + "Finishing this mail (tuple_ack on its claim, as the mailbox skill says) does not acknowledge the red. "
            + "To say you have the red, post to the board:\n"
            + "tuple_out(subspace=\"" + subspace + "\", keys=" + keys + ", dims={\"kind\": \"ack\", \"sha\": \"" + sha
            + "\"}, nonce=\"ack-" + suffix + "\")\n"
            + "If it is not yours, post instead:\n"
            + "tuple_out(subspace=\"" + subspace + "\", keys=" + keys + ", dims={\"kind\": \"disclaim\", \"sha\": \""
            + sha + "\"}, nonce=\"disclaim-" + suffix + "\")";
    }
}
