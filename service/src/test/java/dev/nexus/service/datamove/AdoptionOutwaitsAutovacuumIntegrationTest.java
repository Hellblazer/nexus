// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.nexus.service.vectors.Rdr229ChunksFk;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.slf4j.LoggerFactory;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-hnpy4, the reviewer's blocker: the adoption move ({@link Rdr229ChunksFk#ADOPT_LABEL}) set its own 200 ms {@code lock_timeout} before its
 * {@code LOCK TABLE nexus.chunks}, over the finisher's bound, so an attempt that outwaits an autovacuum (past {@code deadlock_timeout}) still gave up at
 * 200 ms and the chunks swap's label (which stands on the adoption's {@code chunks_collection_id_fk}) kept gate 2 shut for the whole vacuum. It now
 * keeps the attempt's bound when that is past {@code deadlock_timeout}. The autovacuum is a real worker held on a chunk leaf ({@link AutovacuumTestSupport}).
 */
class AdoptionOutwaitsAutovacuumIntegrationTest extends Rdr229SwapMovesFixtures {

    private final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();

    @AfterEach
    void lift() throws Exception {
        AutovacuumTestSupport.restore(su);
    }

    private static List<String> events(Runnable body) {
        Logger root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        ListAppender<ILoggingEvent> logs = new ListAppender<>();
        logs.start();
        root.addAppender(logs);
        try {
            body.run();
            return new ArrayList<>(logs.list.stream().map(ILoggingEvent::getFormattedMessage).filter(m -> m.contains("event=data_move_")).toList());
        } finally {
            root.detachAppender(logs);
            logs.stop();
        }
    }

    private static long count(List<String> events, String name) {
        return events.stream().filter(e -> e.contains("event=" + name + " ") && e.contains(Rdr229ChunksFk.ADOPT_LABEL)).count();
    }

    @Test
    void anAutovacuumOnALeaf_theAdoptionsRetryKeepsTheWaitPastDeadlockTimeout_soPostgresCancelsItAndTheCompositeGoesIn() throws Exception {
        seed("aav");
        String tenant = "p33c-aav-bulk";
        tenantsUsed.add(tenant);
        String leaf = AutovacuumTestSupport.deadTuplesInOneLeaf(su, tenant, "aav");   // before the swap: the leaf gets its key with the others
        registerSwaps();
        runSwaps(new VerifyingFinisher());
        validateEveryLeafByHand();
        pause("rdr229-%");
        resume(Rdr229ChunksFk.ADOPT_LABEL);
        assertThat(adoptMoves()).as("non-vacuity: the swap registered the adoption").hasSize(1);
        assertThat(compositeOnId()).isEmpty();
        var w = worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock, Duration.ofMillis(50)),
            new VerifyingFinisher(), true, clock);

        // Dead tuples again, after the key is validated and just before the crawl: the first ones were pruned by the swap's and the validations'
        // reads, and the worker left the leaf before the adoption asked for its lock (an old-code run of 2027-01-01 saw no worker on the leaf and the
        // adoption complete on its first attempt). The leaf itself was made before the swap: a leaf made after it has no key, and the adoption's
        // reconcile adds the key and reopens the move instead of reaching its lock on chunks (the next run of the same day).
        AutovacuumTestSupport.deadTuplesAgain(su, tenant, "aav-again", leaf);
        assertThat(leafFks()).as("premise: the leaf keeps the validated key it got before the swap").anyMatch(f -> f.leaf().equals(leaf) && f.validated());
        int crawler = AutovacuumTestSupport.crawlingAutovacuum(su, leaf);
        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("premise: an autovacuum worker holds the leaf when the adoption runs").isNotEmpty();
        List<String> first = events(w::runCycle);
        assertThat(count(first, "data_move_blocked_by_autovacuum")).as("the first attempt times out behind the autovacuum (worker %s)", crawler).isEqualTo(1);
        assertThat(first).as("the lock that timed out is the adoption's LOCK TABLE on chunks, not a leaf key's ALTER")
            .anyMatch(e -> e.contains("event=data_move_blocked ") && e.contains(Rdr229ChunksFk.LOCK_FAILED_MARKER));
        assertThat(compositeOnId()).isEmpty();
        assertThat(AutovacuumTestSupport.autovacuumPidsOn(su, leaf)).as("premise of the retry: the autovacuum still holds the leaf").isNotEmpty();

        clock.advance(MoveRetryPolicy.backoff(DataMoveRegistry.reload(ctx(), Rdr229ChunksFk.ADOPT_LABEL).orElseThrow()).plusSeconds(1));
        List<String> second = events(w::runCycle);

        assertThat(count(second, "data_move_lock_wait_past_deadlock_timeout")).as("the retry waits past deadlock_timeout").isEqualTo(1);
        assertThat(count(second, "data_move_blocked_by_autovacuum")).as("and its own LOCK TABLE keeps that wait: it is not blocked again").isZero();
        assertThat(compositeOnId()).as("PostgreSQL cancelled the autovacuum for the adoption, which added the composite").hasSize(1);
    }
}
