// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

import java.sql.Connection;
import java.sql.SQLException;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): runs the drop move's REAL {@code on_complete} ({@link P41DropMove#onComplete}) on a connection, so a
 * test in another package gets the schema step 2 leaves from the move itself and not from a copy of it. {@link MoveSql#runOnComplete} and
 * {@code onComplete()} are package-private; this is the one public seam, test-side only.
 *
 * <p>The text refuses unless the transaction carries {@link P41DropBuilds#SETTING} (fix round 2, confirm 54310 S1): this seam stands in for a worker whose
 * build declares stage B, setting it for the session around the one call, so a test of the move's SCHEMA effects reads what a stage-B engine leaves. A test
 * of the refusal itself runs the text with {@link MoveSql#runOnComplete} directly, or the move through a {@link VerifyingFinisher} that declares nothing.
 */
public final class P41RealDrop {

    private P41RealDrop() { /* static */ }

    /** The store must be the stamped pre-drop store ({@link Rdr229PostDropSchemaFixture#bootPreDropStore}); the recheck refuses otherwise (55P03). */
    public static void apply(Connection su) throws SQLException {
        var ctx = DSL.using(su, SQLDialect.POSTGRES);
        setBuilds(ctx, P41DropBuilds.ON);
        try {
            MoveSql.runOnComplete(su, P41DropMove.onComplete());
        } finally {
            try {
                setBuilds(ctx, "");
            } catch (DataAccessException aborted) {
                // the transaction is aborted: its rollback reverts the setting with it
            }
        }
    }

    private static void setBuilds(org.jooq.DSLContext ctx, String value) {
        ctx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val(P41DropBuilds.SETTING), DSL.val(value), DSL.inline(false))).fetch();
    }
}
