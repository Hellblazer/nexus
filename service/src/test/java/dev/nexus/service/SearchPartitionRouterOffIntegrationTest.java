// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.PgSession;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.7, review finding F3): the decision line belongs to a search the router sent to the walk. With the router off
 * ({@code NX_SEARCH_EXACT_MAX_ROWS=0}) no search is sent anywhere, so no search logs a decision line and none is partitioned, however
 * many collections it names and whatever the leaf's snapshot says. The control is the same search with the router on, which does.
 */
class SearchPartitionRouterOffIntegrationTest extends PartitionSearchFixture {

    @Test
    void routerOff_logsNoDecisionLine_partitionsNothing_andTheControlDoes() {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2), P.get(3));
        open(selection);
        PgSession.overrideSearchExactMaxRowsForTests(0);

        List<Map<String, Object>> page = search(selection);

        assertThat(page).isNotEmpty();
        assertThat(decisions()).isEmpty();
        assertThat(partitioned()).isEmpty();
        assertThat(arms()).isEmpty();

        PgSession.overrideSearchExactMaxRowsForTests(T);
        search(selection);
        assertThat(decisions()).as("the control: the same search with the router on is decided").hasSize(1);
        assertThat(kv(decisions().get(0))).containsEntry("outcome", "partitioned");
    }
}
