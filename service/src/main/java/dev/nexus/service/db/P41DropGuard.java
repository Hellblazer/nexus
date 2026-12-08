// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

/**
 * The constants the RDR-229 P4.1 drop move shares with the guards that refuse a rollback past it (bead nexus-p2m1x.35, plan K5; the lock
 * agreed with linda). Phase B's {@code P41DropMove} registers a {@code data_moves} row labelled {@link #LABEL} and takes
 * {@link #lockRegistration} in the transaction that inserts it; the operator down-step, the operator re-add and each vectors-068 rollback
 * take the same lock FIRST, then look for that row. Without the lock a guard that saw no row could commit its DROP CONSTRAINTs after a
 * registration had committed, leaving a registered move and none of the CHECKs its on_complete relies on.
 *
 * <p>The key is the repo's named-bigint form, {@code pg_advisory_xact_lock(hashtextextended(name, 0))} ({@link RestoreLoadLock}): the SQL
 * guards spell the same text, and {@code tests/test_rdr229_p31_downstep.py} pins the generator's copy to {@link #LOCK_KEY_NAME}. It is a
 * transaction lock, so it is released by the end of the guard's or the registration's transaction on every path.
 *
 * <p><b>Phase B accept line</b> (T2 nexus/rdr229-p41-plan-2026-12-05): {@code P41DropMove.LABEL} equals {@link #LABEL}, and
 * {@code P41DropMove}'s registration calls {@link #lockRegistration}. The label match in every guard is exact (linda's decision), so a
 * label that drifts from this one would be invisible to them; that pin is what holds the two together.
 */
public final class P41DropGuard {

    /** The label of the drop move's {@code data_moves} row; every guard refuses once a row of this label exists, in any state. */
    public static final String LABEL = "rdr229-p41-drop";

    /** The text the registration lock hashes from. Never change it: the guards in vectors-068 and the generated scripts spell the same text. */
    public static final String LOCK_KEY_NAME = "nexus.p41_drop_registration";

    private P41DropGuard() {
    }

    /** Takes the registration lock for the current transaction; waits for a guard or a registration that holds it. */
    public static void lockRegistration(DSLContext tx) {
        tx.select(DSL.function("pg_advisory_xact_lock", SQLDataType.OTHER,
            DSL.function("hashtextextended", SQLDataType.BIGINT, DSL.val(LOCK_KEY_NAME), DSL.inline(0L)))).fetch();
    }
}
