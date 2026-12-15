// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/** The figures of the typed search timeout (search-503): Retry-After from the bound, the log's collection list. */
class SearchStatementTimeoutExceptionTest {

    private static SearchStatementTimeoutException of(int boundMs, int collections) {
        List<String> names = new ArrayList<>();
        for (int i = 0; i < collections; i++) {
            names.add("c" + i);
        }
        return new SearchStatementTimeoutException("t", 7, boundMs, names, "exact", null);
    }

    @Test
    void retryAfterIsTheBoundRoundedUpToWholeSeconds() {
        assertThat(of(1_000, 1).retryAfterSeconds()).isEqualTo(1);
        assertThat(of(1_001, 1).retryAfterSeconds()).isEqualTo(2);
        assertThat(of(30_000, 1).retryAfterSeconds()).isEqualTo(30);
        assertThat(of(1, 1).retryAfterSeconds()).isEqualTo(1);
    }

    @Test
    void theLogNamesUpToTwentyFiveCollectionsAndCountsTheRest() {
        assertThat(of(1_000, 25).collectionsLabel().split(",")).hasSize(25).doesNotContain("c25");
        String over = of(1_000, 30).collectionsLabel();
        assertThat(over).startsWith("c0,c1,").endsWith("c24,+5_more");
    }

    @Test
    void theFiguresRideOnTheException() {
        var e = of(3_000, 2);
        assertThat(e.tenant()).isEqualTo("t");
        assertThat(e.nResults()).isEqualTo(7);
        assertThat(e.boundMs()).isEqualTo(3_000);
        assertThat(e.collectionCount()).isEqualTo(2);
        assertThat(e.route()).isEqualTo("exact");
    }
}
