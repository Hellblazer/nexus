// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import java.util.Locale;

/**
 * RDR-236 Phase 4 Step 2c (nexus-6pfgb.66): what the engine does with a client chunk write whose metadata names a
 * key outside {@link ChunkMetadataKeys#CHUNK}, for a collection outside {@link ChunkKeyPlan#BYPASS_PREFIXES}.
 *
 * <ul>
 *   <li>{@link #ENFORCE} refuses the whole request with the typed 422 {@code chunk_metadata_key_refused}, before any
 *       write, embed or ledger effect;</li>
 *   <li>{@link #LOG_ONLY} writes it exactly as before, but counts it and logs one {@code
 *       chunk_metadata_key_would_refuse} line (Step 2a).</li>
 * </ul>
 *
 * <p>The setting is the environment variable {@value #ENV}, parsed exactly as {@link OwnerlessWriteMode} parses
 * {@code NX_OWNERLESS_WRITE_MODE}: an UNSET (or blank) value means {@link #LOG_ONLY}, only an explicit {@code
 * enforce} enforces, and an unrecognised value fails the boot rather than silently choosing a mode. Local installs
 * enforce because the local engine launch path sets {@code enforce} explicitly ({@code
 * nexus.daemon.storage_service_daemon}); a managed engine enforces only when its deploy sets the variable.
 */
public enum ChunkKeyCheckMode {
    LOG_ONLY("log-only"),
    ENFORCE("enforce");

    /** Environment variable that selects the mode. */
    public static final String ENV = "NX_CHUNK_KEY_CHECK_MODE";

    private final String wire;

    ChunkKeyCheckMode(String wire) {
        this.wire = wire;
    }

    /** The setting's spelling, also the value {@code /v1/status} reports as {@code chunk_key_check_mode}. */
    public String wire() {
        return wire;
    }

    /**
     * Parse the setting value. {@code null} or blank is the default ({@link #LOG_ONLY}).
     *
     * @throws IllegalArgumentException for any other unrecognised value
     */
    public static ChunkKeyCheckMode parse(String raw) {
        if (raw == null || raw.isBlank()) {
            return LOG_ONLY;
        }
        String v = raw.strip().toLowerCase(Locale.ROOT).replace('_', '-');
        for (ChunkKeyCheckMode m : values()) {
            if (m.wire.equals(v)) {
                return m;
            }
        }
        throw new IllegalArgumentException(
            ENV + " must be 'enforce' or 'log-only', got '" + raw + "'");
    }

    /** Reads the setting; replaced by tests, which cannot change the real process environment. */
    private static volatile java.util.function.Function<String, String> envReader = System::getenv;

    /** Test seam: {@code null} restores the real environment. */
    public static void setEnvReaderForTests(java.util.function.Function<String, String> reader) {
        envReader = reader != null ? reader : System::getenv;
    }

    /** The mode the process environment selects. */
    public static ChunkKeyCheckMode fromEnv() {
        return parse(envReader.apply(ENV));
    }
}
