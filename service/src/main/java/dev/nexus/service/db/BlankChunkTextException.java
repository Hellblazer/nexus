// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.List;
import java.util.stream.Collectors;

/**
 * A request chunk that must be embedded carries empty or blank text. Voyage refuses an empty input with a 400
 * ("Input cannot contain empty strings") and an empty text has no meaningful vector in any mode, so the
 * request-sourced combined writes refuse it before the embedding call. An {@link IllegalArgumentException}, so
 * every handler that already maps that type answers 400. The message names every blank chunk by its position in
 * the request's {@code chunks} array and its chash.
 */
public final class BlankChunkTextException extends IllegalArgumentException {
    /** One blank chunk: its position in the request's {@code chunks} array, and its chash. */
    public record Blank(int index, String chash) {}

    private final List<Blank> blanks;

    public BlankChunkTextException(List<Blank> blanks) {
        super(blanks.stream().map(b -> "chunks[" + b.index() + "] (chash " + b.chash() + ")")
                .collect(Collectors.joining(", "))
            + (blanks.size() == 1 ? " has" : " have")
            + " empty or blank text and cannot be embedded; drop the chunk or give it text");
        this.blanks = List.copyOf(blanks);
    }

    public List<Blank> blanks() {
        return blanks;
    }
}
