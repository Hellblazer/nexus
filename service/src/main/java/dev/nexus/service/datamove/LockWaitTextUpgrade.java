// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import dev.nexus.service.db.PgSession;
import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import dev.nexus.service.vectors.Rdr229SwapMove;
import java.util.Map;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * nexus-hnpy4: the chunks swap's and the adoption move's {@code on_complete} keep an outwaiting attempt's lock bound where they used to set 200 ms
 * ({@link Rdr229ChunksFk#beforeHnpy4}). The text is stored at registration ({@code INSERT ... WHERE NOT EXISTS}), so a row an earlier release registered
 * and that has not completed still carries the 200 ms text, and its adoption could never outwait an autovacuum of a chunk leaf. Before the worker
 * reads its open moves, this replaces that text, and only that exact text, on a row that has not completed; a row with any other text is left as it
 * is. It changes the registry's move text, never a user's rows, and the way {@link SwapVerificationUpgrade} changes a swap's verification.
 */
public final class LockWaitTextUpgrade {

    private static final Logger log = LoggerFactory.getLogger(LockWaitTextUpgrade.class);
    private static final Table<?> MOVES = DSL.table(DSL.name("nexus", "data_moves"));
    private static final Field<String> LABEL = DSL.field(DSL.name("label"), String.class);
    private static final Field<String> ON_COMPLETE = DSL.field(DSL.name("on_complete"), String.class);

    private LockWaitTextUpgrade() { }

    /** The texts this release writes, by label: the chunks swap's and the adoption move's. */
    static Map<String, String> current() {
        return Map.of(LeafIndexPass.swapLabel("chunks"), Rdr229SwapMove.spec("chunks").onComplete(),
            Rdr229ChunksFk.ADOPT_LABEL, Rdr229ChunksFk.adoptOnComplete());
    }

    /** Replaces each known earlier text on a row that has not completed; returns how many rows changed. */
    public static int run(DSLContext admin) {
        return admin.transactionResult(cfg -> {
            DSLContext tx = cfg.dsl();
            PgSession.setStatementAndLockBounds(tx, 5000, 1000);
            int changed = 0;
            for (Map.Entry<String, String> e : current().entrySet()) {
                String before = Rdr229ChunksFk.beforeHnpy4(e.getValue());
                if (before.equals(e.getValue())) {
                    throw new IllegalStateException("no earlier text to replace for " + e.getKey());
                }
                int n = tx.update(MOVES).set(ON_COMPLETE, e.getValue())
                    .where(LABEL.eq(e.getKey()))
                    .and(DSL.field(DSL.name("completed_at"), SQLDataType.TIMESTAMPWITHTIMEZONE).isNull())
                    .and(ON_COMPLETE.eq(before))
                    .execute();
                if (n > 0) {
                    log.info("event=data_move_lock_wait_text_upgraded label=\"{}\" detail=\"the 200 ms lock waits now keep an outwaiting attempt's bound\"",
                        MoveEvents.value(e.getKey()));
                }
                changed += n;
            }
            return changed;
        });
    }
}
