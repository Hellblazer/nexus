// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;

import java.util.List;
import java.util.Optional;

/**
 * The dml_utils routine the move worker CALLs for a run, chosen by what the install holds (nexus-azcro).
 *
 * <p>dml_utils v1.26.0 made {@code run_migration_chunks} a procedure that COMMITs between chunks and removed
 * {@code run_migration_chunks_committing}; the library before it had the committing procedure under that name and
 * {@code run_migration_chunks} as a function (which cannot commit, so it is not an entry point). The newer procedure wins
 * when both are present. A routine counts only as the kind that commits: {@code run_migration_chunks} must be a procedure
 * ({@code pg_proc.prokind = 'p'}); the committing variant has only ever been one.
 */
enum EntryPoint {

    /** v1.26.0 and later: a procedure with {@code i_max_retries} and {@code i_retry_backoff_ms}. */
    RUN_MIGRATION_CHUNKS("run_migration_chunks", true),
    /** Before v1.26.0: the committing procedure, which has no retry parameters. */
    RUN_MIGRATION_CHUNKS_COMMITTING("run_migration_chunks_committing", false);

    private final String routine;
    private final boolean hasRetryParameters;

    EntryPoint(String routine, boolean hasRetryParameters) {
        this.routine = routine;
        this.hasRetryParameters = hasRetryParameters;
    }

    /** The routine's name in the library schema. */
    String routine() {
        return routine;
    }

    /** Whether the routine takes {@code i_max_retries} and {@code i_retry_backoff_ms}. */
    boolean hasRetryParameters() {
        return hasRetryParameters;
    }

    /** The entry point installed in {@code schema} (the library's, {@code dml_utils}), newest first; empty when there is none. */
    static Optional<EntryPoint> installed(DSLContext ctx, String schema) {
        var p = DSL.table(DSL.name("pg_catalog", "pg_proc")).as("p");
        var n = DSL.table(DSL.name("pg_catalog", "pg_namespace")).as("n");
        var proname = DSL.field(DSL.name("p", "proname"), String.class);
        var prokind = DSL.field(DSL.name("p", "prokind"), String.class);
        List<String> kinds = ctx.select(proname, DSL.field("{0}::text", String.class, prokind)).from(p)
            .join(n).on(DSL.field(DSL.name("n", "oid")).eq(DSL.field(DSL.name("p", "pronamespace"))))
            .where(DSL.field(DSL.name("n", "nspname"), String.class).eq(schema))
            .and(proname.in(RUN_MIGRATION_CHUNKS.routine, RUN_MIGRATION_CHUNKS_COMMITTING.routine))
            .fetch(r -> r.value1() + ":" + r.value2());
        if (kinds.contains(RUN_MIGRATION_CHUNKS.routine + ":p")) {
            return Optional.of(RUN_MIGRATION_CHUNKS);
        }
        if (kinds.stream().anyMatch(k -> k.startsWith(RUN_MIGRATION_CHUNKS_COMMITTING.routine + ":"))) {
            return Optional.of(RUN_MIGRATION_CHUNKS_COMMITTING);
        }
        return Optional.empty();
    }
}
