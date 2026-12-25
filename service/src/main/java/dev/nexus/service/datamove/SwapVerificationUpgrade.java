// SPDX-License-Identifier: AGPL-3.0-or-later
package dev.nexus.service.datamove;

import dev.nexus.service.db.PgSession;
import dev.nexus.service.vectors.LeafIndexPass;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.jooq.DSLContext;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;

/** Replace only the two known legacy swap checks before the worker reads open moves. */
public final class SwapVerificationUpgrade {
    private SwapVerificationUpgrade() {}

    public static void run(DSLContext admin, String table) {
        String keyColumn = switch (table) {
            case "chunks" -> "chash";
            case "taxonomy_centroids" -> "topic_id";
            default -> throw new IllegalArgumentException("no swap for " + table);
        };
        admin.transaction(configuration -> {
            var tx = configuration.dsl();
            PgSession.setStatementAndLockBounds(tx, 5000, 1000);
            upgrade(tx, table, keyColumn);
        });
    }

    private static void upgrade(DSLContext tx, String table, String keyColumn) {
        var m = DATA_MOVES;
        String label = LeafIndexPass.swapLabel(table);
        var legacy = m.LABEL.eq(label).and(m.COMPLETED_AT.isNull())
            .and(m.VERIFICATION.eq(Rdr229SwapMove.legacyLeafKeyVerification(table, keyColumn)));
        // Lock the matching row through the catalog check and update. Never execute text read from the registry.
        var row = tx.select(DATA_MOVES.FAILURE).from(DATA_MOVES).where(legacy).forUpdate().noWait().fetchOne();
        if (row == null) {
            return;
        }
        String updated = Rdr229SwapMove.spec(table).verification();
        String failure = row.value1();
        String prefix = "verification of " + label;
        String counts = " found old-shape rows in nexus[.]" + table + ": table-wide=[1-9][0-9]*[+]?";
        boolean candidate = failure != null && (failure.matches(prefix + counts)
            || failure.matches(prefix + " in the completion transaction" + counts + " [(]written after the first pass[)]"));
        var change = tx.update(m).set(m.VERIFICATION, updated);
        // Only reopen a false alarm. A genuine missing key, an unrelated failure and any operator pause survive.
        if (candidate && tx.connectionResult(c -> MoveSql.countRows(c, updated, null, 1)) == 0L) {
            change.setNull(m.FAILED_AT).setNull(m.FAILURE);
        }
        change.where(legacy).execute();
    }
}
