// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.junit.jupiter.api.Test;

import java.util.concurrent.atomic.AtomicLong;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

/** The single-statement search's shared bound (search-503): whole bound first, then what is left, refused under the floor. */
class SearchStatementBudgetTest {

    private static final long MS = 1_000_000L;

    @Test
    void firstCallIsTheWholeBound_laterCallsAreWhatIsLeft() {
        var clock = new AtomicLong(5_000L * MS);
        var budget = new SearchStatementBudget(3_000, clock::get);

        assertThat(budget.getAsInt()).isEqualTo(3_000);
        clock.addAndGet(1_200 * MS);
        assertThat(budget.getAsInt()).isEqualTo(1_800);
        clock.addAndGet(1_650 * MS);
        assertThat(budget.getAsInt()).as("3000 ms minus the 2850 ms spent").isEqualTo(150);
    }

    @Test
    void theRepairIsMarkedStartedOnlyWhenABoundWasGiven() {
        var clock = new AtomicLong(0L);
        var budget = new SearchStatementBudget(3_000, clock::get);
        budget.getAsInt();
        assertThat(budget.repairStarted()).as("the first call is the walk's own bound").isFalse();
        clock.addAndGet(2_950 * MS);
        assertThatThrownBy(budget::getAsInt).isInstanceOf(SearchStatementBudget.SpentException.class);
        assertThat(budget.repairStarted()).as("a refused repair never started").isFalse();
        clock.set(1_000 * MS);
        budget.getAsInt();
        assertThat(budget.repairStarted()).isTrue();
    }

    @Test
    void underTheFloorTheReRunIsRefused_notBoundedToAFewMilliseconds() {
        var clock = new AtomicLong(0L);
        var budget = new SearchStatementBudget(3_000, clock::get);
        budget.getAsInt();
        clock.addAndGet((3_000 - SearchStatementBudget.FLOOR_MS + 1) * MS);

        assertThatThrownBy(budget::getAsInt)
            .isInstanceOf(SearchStatementBudget.SpentException.class)
            .hasMessageContaining("floor");
    }

    @Test
    void aBoundAlreadyOverrunIsRefusedToo() {
        var clock = new AtomicLong(0L);
        var budget = new SearchStatementBudget(1_000, clock::get);
        budget.getAsInt();
        clock.addAndGet(5_000 * MS);

        assertThatThrownBy(budget::getAsInt).isInstanceOf(SearchStatementBudget.SpentException.class);
    }

    @Test
    void aSpentBudgetIsAStatementTimeout_andAPlainFailureIsNot() {
        assertThat(SearchStatementTimeoutException.isStatementTimeout(
            new RuntimeException("wrapped", new SearchStatementBudget.SpentException("spent")))).isTrue();
        assertThat(SearchStatementTimeoutException.isStatementTimeout(
            new RuntimeException("wrapped", new java.sql.SQLException("canceling statement due to statement timeout", "57014"))))
            .isTrue();
        assertThat(SearchStatementTimeoutException.isStatementTimeout(
            new RuntimeException("wrapped", new java.sql.SQLException("deadlock detected", "40P01")))).isFalse();
    }
}
