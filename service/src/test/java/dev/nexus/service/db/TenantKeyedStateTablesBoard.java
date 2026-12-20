// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.List;
import java.util.Map;

/**
 * The board owner stamper's entries of {@link TenantKeyedStateTables} (RDR-252, nexus-o5x5r): values built for one owner
 * evaluation and the stamper's bound collaborators, none holding per-tenant state except the timer's maps, which the main
 * table lists as keyed. Split out so the table stays under the test file-size cap.
 */
final class TenantKeyedStateTablesBoard {

    private TenantKeyedStateTablesBoard() { }

    static void fill(Map<String, String> notKeyed) {
        // RDR-252 Step 3 (nexus-igea9): the owner stamper. Everything below is a value read or built for one evaluation
        // (a record's components, a holder of a function or of the timer); none outlives the call that built it
        // except the timer's armed and failures maps, which are keyed above and cleared by the AckDeadlineTimer evictor.
        String evaluation = "a component of a value record built for one owner evaluation and dropped with it; "
            + "it is not stored";
        for (String f : List.of(
            "GroupView.members", "GroupView.deadlineByTopic", "OwnerDecision.Input.pushes", "OwnerDecision.Input.dones",
            "OwnerDecision.Input.owners", "OwnerDecision.Post.body", "BoardRow.dims", "Identities.identityOfStamp",
            "Identities.presence", "OwnerDecision.Ctx.chain", "OwnerDecision.Ctx.redTips", "OwnerDecision.Ctx.redAt")) {
            notKeyed.put(f, evaluation);
        }
        notKeyed.put("OwnerStamper.timer", "the stamper's reference to the one AckDeadlineTimer, bound once at boot; "
            + "the per-tenant state is the timer's armed map, which has its own evictor");
        notKeyed.put("AckDeadlineTimer.Key.tenant", "the tenant component of the key of the armed map, a record "
            + "that exists only as that map's key; the map itself is listed as keyed");
        notKeyed.put("TupleHandler.testOnlyMailboxPeekAfterRead", "a test seam: a Runnable a test installs to run between "
            + "mailbox_peek's read and its second owner check; null in production, and it holds no tenant's state");
        notKeyed.put("BoardOwnerTenants.tokenTenants", "a supplier of the token tenants, read once per rebuild attempt; "
            + "it holds no tenant's state");
        notKeyed.put("BoardOwnerTenants.tupleTenants", "a supplier of the tuple_tenants rows, read once per rebuild "
            + "attempt; it holds no tenant's state");
        notKeyed.put("BoardOwnerWiring.Pending.tenant", "a component of a census item (a tenant and a topic whose re-arm "
            + "failed), held in the list one scheduled rebuild attempt hands to the next; the list ends with the census "
            + "and keeps no tenant's state: a re-arm of an evicted tenant finds no rows and succeeds");
        notKeyed.put("PushChain.Node.later", "a component of one push chain node: the tip's later push rows, read from "
            + "the board for one owner evaluation and dropped with it (nexus-o5x5r)");
        notKeyed.put("OwnerStamper.notices", "the stamper's notice sender, the mailbox send bound at construction and "
            + "replaced only by a test seam; it holds a function, not any tenant's state (nexus-o5x5r)");
    }
}
