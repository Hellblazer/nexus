// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 2, confirm 54310 S1): the worker's half of the drop move's stage-B condition. The condition that matters
 * is not that an engine registered the row but that the engine RUNNING it carries P4.0 stage B and the .34 B3 requirements: after the drop, an engine
 * without them reads the dropped columns. A row is run by whichever engine's worker reaches it (a rolled-back engine, an older engine of a mixed fleet,
 * a row an administrator inserted), and the only text every such worker runs is the row's own {@code on_complete}. So the text decides:
 * {@code p41-drop-on-complete.sql} refuses (55P03) unless the transaction carries {@value #SETTING} = {@value #ON}, and this class is the one place that
 * sets it: for a move whose own {@code on_complete} text reads it (the drop move, and a move that supersedes it with the same text under another label), and only when both
 * {@link P41DropPass.Builds} facts of THIS engine's build are true. An older engine has
 * no such code, so its worker never sets it and the row refuses there by itself.
 *
 * <p>The setting is transaction-local ({@code set_config(..., true)}): it ends with the transaction that runs {@code on_complete}, so it cannot leak to
 * another move or to a later attempt, and a session of an operator never carries it.
 */
final class P41DropBuilds {

    /** The transaction-local setting {@code p41-drop-on-complete.sql} reads. */
    static final String SETTING = "nexus.p41_drop_builds";

    /** The value that lets the drop run. */
    static final String ON = "on";

    private P41DropBuilds() { /* static */ }

    /** Whether this build carries stage B and the B3 requirements: both facts. */
    static boolean declared(P41DropPass.Builds builds) {
        return builds.namePathRetired() && builds.b3Present();
    }

    /**
     * In the transaction {@code tx} (the one that is about to run {@code move}'s {@code on_complete}): sets {@value #SETTING} when that text reads it and
     * {@code builds} is declared; does nothing otherwise, and the move's own text then refuses. Keyed on the text and not on the label, so a move that
     * supersedes the drop move under a new label (the path for a failed or mis-bounded row) is not locked out of its own completion.
     */
    static void grant(DSLContext tx, DataMove move, P41DropPass.Builds builds) {
        if (move.onComplete() == null || !move.onComplete().contains(SETTING) || !declared(builds)) {
            return;
        }
        tx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val(SETTING), DSL.val(ON), DSL.inline(true))).fetch();
    }
}
