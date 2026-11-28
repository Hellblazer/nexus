// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.Objects;

/**
 * Holder of the {@link ChunkKeyCheckMode} the chunk-key allow-list applies. Production sets it once from the
 * environment ({@link #fromEnv()}) and never changes it; the holder is mutable only so a test can flip a running
 * service between modes without rebuilding it.
 */
public final class ChunkKeyCheckPolicy {

    private volatile ChunkKeyCheckMode mode;

    public ChunkKeyCheckPolicy(ChunkKeyCheckMode mode) {
        this.mode = Objects.requireNonNull(mode, "mode");
    }

    /** A policy initialised from {@value ChunkKeyCheckMode#ENV}; an invalid value fails here. */
    public static ChunkKeyCheckPolicy fromEnv() {
        return new ChunkKeyCheckPolicy(ChunkKeyCheckMode.fromEnv());
    }

    public ChunkKeyCheckMode mode() {
        return mode;
    }

    /** Test seam: production never calls this after boot. */
    public void set(ChunkKeyCheckMode next) {
        this.mode = Objects.requireNonNull(next, "mode");
    }
}
