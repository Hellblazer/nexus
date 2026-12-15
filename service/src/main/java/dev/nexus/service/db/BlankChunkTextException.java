// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

/**
 * A chunk that must be embedded carries empty or blank text. Voyage refuses an empty input with a 400
 * ("Input cannot contain empty strings") and an empty text has no meaningful vector in any mode, so the combined
 * write refuses it before the embedding call. An {@link IllegalArgumentException}, so every handler that already
 * maps that type answers 400; the message names the chunk's position in the request and its chash.
 */
public final class BlankChunkTextException extends IllegalArgumentException {
    private final int index;
    private final String chash;

    public BlankChunkTextException(int index, String chash) {
        super("chunks[" + index + "] (chash " + chash + ") has empty or blank text and cannot be embedded; "
            + "drop the chunk or give it text");
        this.index = index;
        this.chash = chash;
    }

    /** Position of the chunk in the request's {@code chunks} array. */
    public int index() {
        return index;
    }

    public String chash() {
        return chash;
    }
}
