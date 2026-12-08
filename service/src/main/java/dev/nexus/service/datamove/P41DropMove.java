// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.P41DropGuard;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;

/**
 * RDR-229 P4.1 step 2 (nexus-p2m1x.35, P41-C): the drop move. A RDR-246 data move whose {@code on_complete} is design section 6's step 2 in one
 * transaction: the 44 survivor bodies redefined once in final form, the two views, the chunk-family name foreign keys and name-fill triggers
 * dropped, the manifest's id key renamed {@code fk_catalog_chunks_chunk} and made IMMEDIATE, the four name columns dropped RESTRICT, the
 * keys, the post-conditions. The text is {@value #ON_COMPLETE_RESOURCE} (no SQL text in Java, Sam's rule nexus-zrcj7); this class is the
 * assembly, modelled on {@link NameKeyDropMove}.
 *
 * <p>Registration is Phase B's pass ({@code P41DropPass}: it refuses to register until its conditions hold). This class holds the one
 * operation it calls, {@link #registerIfAbsent}, which takes {@link P41DropGuard#lockRegistration} in the registering transaction (the Phase B
 * accept line) and inserts the row once. The row's shape is the name-key drop move's: the driving table is the small registry, the template a
 * no-op re-stamp, the verification the registry's own NULL ids (none), so the walk does nothing and the completion transaction is the move.
 * {@link ChunkFamily} classes it chunk-family by its {@code on_complete} text, so its completion ends in-flight index builds: it drops the
 * columns those builds' predicates name.
 *
 * <p><b>The statement timeout.</b> {@value #STATEMENT_TIMEOUT_MS} ms, the name-key drop move's (lock_timeout 700 ms under deadlock_timeout
 * 1 s). The on_complete's own time (about 330 KB of function bodies, four ACCESS EXCLUSIVE ALTERs) is measured locally and printed (not asserted) by
 * {@code P41DropMoveIntegrationTest#theRealOnCompleteRunsAndLosesNoRow}; the 1400 ms figure is confirmed only by the fork rehearsal (plan Phase R),
 * and if it is not well under, this move's timeout alone is raised with the figure in the commit (bead .35 notes, ask C).
 */
public final class P41DropMove {

    /** The move's label, {@link P41DropGuard#LABEL}: every guard that refuses a rollback past the drop matches it exactly. */
    public static final String LABEL = P41DropGuard.LABEL;

    /** The resource holding the {@code on_complete} text. */
    public static final String ON_COMPLETE_RESOURCE = "/db/rdr229/p41-drop-on-complete.sql";

    /** The first part of the row's {@code changeset_id}: {@code engine:rdr229-p41-drop:<engine version>} (S-3 rule 2, the run-time form). */
    static final String CHANGESET_ID_PREFIX = "engine:" + LABEL + ":";

    static final String DRIVING_SCHEMA = NameKeyDropMove.DRIVING_SCHEMA;
    static final String DRIVING_TABLE = NameKeyDropMove.DRIVING_TABLE;
    static final int CHUNK_SIZE = NameKeyDropMove.CHUNK_SIZE;
    static final int SLEEP_MS = NameKeyDropMove.SLEEP_MS;
    static final int STATEMENT_TIMEOUT_MS = NameKeyDropMove.STATEMENT_TIMEOUT_MS;

    /** The no-op re-stamp of the registry's NULL ids, the name-key drop move's. */
    static final String TEMPLATE = NameKeyDropMove.TEMPLATE;

    /** The registry's rows with a NULL id (none on any install), the name-key drop move's. */
    static final String VERIFICATION = NameKeyDropMove.VERIFICATION;

    private P41DropMove() { /* static */ }

    /** The {@code changeset_id} of the registered row: {@code engine:rdr229-p41-drop:<engine version>}. */
    public static String changesetId(String engineVersion) {
        if (engineVersion == null || engineVersion.isBlank()) {
            throw new IllegalArgumentException("the P4.1 drop move's changeset_id names the registering engine's version; none was given");
        }
        return CHANGESET_ID_PREFIX + engineVersion;
    }

    /** The {@code on_complete}: the resource, read whole. */
    static String onComplete() {
        try (InputStream in = P41DropMove.class.getResourceAsStream(ON_COMPLETE_RESOURCE)) {
            if (in == null) {
                throw new IllegalStateException(ON_COMPLETE_RESOURCE + " is not on the class path");
            }
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /**
     * Registers the move if no row of {@link #LABEL} exists: takes {@link P41DropGuard#lockRegistration} first (a guard that looked for the
     * row and found none must not commit its DROP CONSTRAINTs after this registration), then ONE INSERT into {@code nexus.data_moves},
     * {@code ON CONFLICT (label) DO NOTHING}. The caller owns the transaction: {@code admin} is a context on the admin connection (the
     * migrating role, the only role that writes the registry) inside the transaction that also read the conditions it registers under.
     * Whether the conditions hold is the caller's (Phase B's pass); this method checks none.
     *
     * @return true when this call inserted the row
     */
    public static boolean registerIfAbsent(DSLContext admin, String engineVersion) {
        String changesetId = changesetId(engineVersion);
        P41DropGuard.lockRegistration(admin);
        // the table is named inline: TwinKeyUpsertCoverageCensusTest tables an upsert by the insertInto argument and refuses an unresolved one
        return admin.insertInto(DSL.table(DSL.name("nexus", "data_moves")),
                DSL.field(DSL.name("label"), String.class), DSL.field(DSL.name("template"), String.class),
                DSL.field(DSL.name("driving_schema"), String.class), DSL.field(DSL.name("driving_table"), String.class),
                DSL.field(DSL.name("chunk_size"), SQLDataType.INTEGER), DSL.field(DSL.name("sleep_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("statement_timeout_ms"), SQLDataType.INTEGER),
                DSL.field(DSL.name("verification"), String.class), DSL.field(DSL.name("on_complete"), String.class),
                DSL.field(DSL.name("changeset_id"), String.class))
            .values(LABEL, TEMPLATE, DRIVING_SCHEMA, DRIVING_TABLE, CHUNK_SIZE, SLEEP_MS, STATEMENT_TIMEOUT_MS, VERIFICATION,
                onComplete(), changesetId)
            .onConflict(DSL.field(DSL.name("label"), String.class)).doNothing()
            .execute() == 1;
    }
}
