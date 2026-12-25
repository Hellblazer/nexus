// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * nexus-e2mid, the 8.2.0 upgrade's failure in the release rehearsal: the name-key drop move's {@code on_complete} takes ACCESS EXCLUSIVE on the chunks tree
 * under a 700 ms lock bound, and an AUTOVACUUM of a leaf the stamp move had just rewritten held it. The bound is below {@code deadlock_timeout}, so
 * PostgreSQL never cancels the autovacuum, and each 55P03 counted as a strike: needs-an-operator at the third, and the 30, 60, 120 ... s ladder after it,
 * which outlasted the vacuum. The REAL move ({@link NameKeyDropMove#registerIfAbsent}) is run by the production worker behind a real autovacuum worker
 * ({@link AutovacuumTestSupport}); the test's clock steps the move's own backoff.
 */
class NameKeyDropMoveAutovacuumIntegrationTest extends DataMoveIntegrationBase {

    private static final String LABEL_UNDER_TEST = NameKeyDropMove.LABEL;

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();

    @AfterEach
    void liftTheCrawl() throws Exception {
        AutovacuumTestSupport.restore(su);
    }

    private static CompletionCheck.Result latched() {
        return new CompletionCheck.Result(true, true, true, List.of(), List.of(), true, 0L, List.of(), List.of(), "",
            CompletionCheck.Dangling.UNREAD, false, true, false, false, CompletionCheck.RenameState.NOT_READ);
    }

    private long keysPresent() {
        List<NameKeyDropMove.NameKey> all = new ArrayList<>(NameKeyDropMove.NAME_KEYS);
        all.add(NameKeyDropMove.QUEUE_KEY);
        return all.stream().filter(k -> PgCatalogProbes.constraintExists(ctx(), k.constraint())).count();
    }

    private int retries() {
        return ctx().select(DSL.field(DSL.name("transient_retries"), Integer.class)).from(table("nexus", "data_moves"))
            .where(LABEL.eq(LABEL_UNDER_TEST)).fetchOne(0, Integer.class);
    }

    private void cycle(DataMoveWorker w) {
        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow()).plusSeconds(1));
        w.runCycle();
    }

    @Test
    void anAutovacuumOnALeaf_isNeverAStrike_andTheDropCompletesOnceItIsGone() throws Exception {
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, "namekey-av-bulk", "namekey");
        assertThat(NameKeyDropMove.registerIfAbsent(latched(), ctx(), "9.9.9-namekey-av")).isTrue();
        long keysBefore = keysPresent();
        assertThat(keysBefore).as("non-vacuity: the keys the move drops are there").isPositive();
        AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        var w = worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)),
            new VerifyingFinisher(), true, clock);

        w.runCycle();
        for (int i = 0; i < 4; i++) {
            cycle(w);   // five attempts: two more than the three that used to page
        }

        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("non-vacuity: an autovacuum worker still holds the leaf").isNotEmpty();
        assertThat(completedAt(LABEL_UNDER_TEST)).as("the drop has not completed behind it").isNull();
        assertThat(keysPresent()).isEqualTo(keysBefore);
        assertThat(retries()).as("non-vacuity: five attempts each failed and were recorded").isEqualTo(5);
        assertThat(w.states().state(LABEL_UNDER_TEST).orElseThrow().needsOperator()).as("five lock timeouts behind autovacuum alone: no page").isFalse();
        var move = DataMoveRegistry.reload(ctx(), LABEL_UNDER_TEST).orElseThrow();
        assertThat(MoveRetryPolicy.lastWasAutovacuum(move)).as("the row says the last failure was autovacuum's").isTrue();
        assertThat(MoveRetryPolicy.backoff(move)).as("the 60 s cadence, not the ladder").isEqualTo(MoveRetryPolicy.AUTOVACUUM_RETRY);

        AutovacuumTestSupport.cancelCrawl(su);
        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("no autovacuum worker holds the leaf any more").isEmpty();
        cycle(w);

        assertThat(completedAt(LABEL_UNDER_TEST)).as("the drop completes on the next attempt").isNotNull();
        assertThat(keysPresent()).as("every name key is gone").isZero();
        assertThat(w.states().state(LABEL_UNDER_TEST).map(MoveStates.State::needsOperator).orElse(false)).isFalse();
    }
}
