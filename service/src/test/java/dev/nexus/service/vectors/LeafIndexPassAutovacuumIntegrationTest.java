// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.datamove.AutovacuumTestSupport;
import dev.nexus.service.db.PciBuilders;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;

import java.sql.Connection;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-hnpy4: the chunks route behind a REAL autovacuum of a chunk leaf. A leaf constraint ({@code ADD CONSTRAINT ... UNIQUE USING INDEX}, ACCESS
 * EXCLUSIVE on the leaf) waits 700 ms, below {@code deadlock_timeout}, so PostgreSQL never cancels the autovacuum for it and every tick timed out behind
 * the whole vacuum, with the chunks swap unregistered. After a timeout that only autovacuum workers caused, the next attempt waits past
 * {@code deadlock_timeout} when no index build is in flight, PostgreSQL cancels the autovacuum, and the swap is registered. With a build in flight it
 * keeps 700 ms (M12) and stays behind the autovacuum. The autovacuum is made to crawl as {@link AutovacuumTestSupport} describes; the pass connects as
 * the owner, a non-superuser, as production's does. Fixtures: {@link LeafIndexPassTestBase}.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@Timeout(value = 300, unit = TimeUnit.SECONDS, threadMode = Timeout.ThreadMode.SEPARATE_THREAD)
class LeafIndexPassAutovacuumIntegrationTest extends LeafIndexPassTestBase {

    private String crawled;

    @AfterEach
    void endCrawl() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            if (crawled != null) {
                AutovacuumTestSupport.cancelCrawl(su, crawled);
            }
            AutovacuumTestSupport.restore(su);
        }
        crawled = null;
    }

    @Test
    void aRouteTimedOutBehindAnAutovacuumOnly_waitsPastDeadlockTimeoutNextTick_soPostgresCancelsItAndTheSwapIsRegistered() throws Exception {
        LeafIndexPass pass = passCrawlingAtTheLeafConstraint("av1");

        pass.runOnce();   // builds every leaf's index, then the leaf constraint times out behind the autovacuum
        assertThat(chunksSwap()).as("the route timed out: no chunks swap yet").isEmpty();
        assertThat(autovacuumOnCrawledLeaf()).as("the first attempt waits 700 ms and the autovacuum keeps the leaf").isNotEmpty();

        pass.runOnce();   // waits past deadlock_timeout: PostgreSQL cancels the autovacuum, the constraint and the swap go in
        assertThat(chunksSwap()).as("the next attempt got past the autovacuum and registered the chunks swap").containsExactly(CHUNKS_SWAP);
    }

    @Test
    void withABuildInFlight_theNextAttemptKeepsItsBoundBelowDeadlockTimeout_andStaysBehindTheAutovacuum() throws Exception {
        LeafIndexPass pass = passCrawlingAtTheLeafConstraint("av2");
        java.util.concurrent.atomic.AtomicInteger reads = new java.util.concurrent.atomic.AtomicInteger();
        pass.buildsInFlight(ctx -> {
            reads.incrementAndGet();
            return new PciBuilders.Building(1, List.of(0));
        });

        pass.runOnce();
        assertThat(chunksSwap()).isEmpty();
        int before = reads.get();

        pass.runOnce();   // a build is in flight: 700 ms again, and the autovacuum is not cancelled
        assertThat(reads.get()).as("non-vacuity: the attempt after the autovacuum-only timeout read the builds in flight").isGreaterThan(before);
        assertThat(chunksSwap()).as("with a build in flight the route keeps 700 ms and times out again").isEmpty();
        assertThat(autovacuumOnCrawledLeaf()).as("the autovacuum still holds the leaf").isNotEmpty();
    }

    /** A tenant whose bge leaf holds dead tuples, and a pass that starts the crawl on that leaf just before its leaf constraint is sent. */
    private LeafIndexPass passCrawlingAtTheLeafConstraint(String tag) throws Exception {
        String tenant = newTenant(tag);
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            crawled = AutovacuumTestSupport.deadTuplesInOneLeaf(su, tenant, "lip" + tag);
        }
        LeafIndexPass pass = openPass();
        AtomicBoolean started = new AtomicBoolean();
        pass.beforeDdl(statement -> {
            if (statement.kind() == LeafIndexPass.Kind.LEAF_CONSTRAINT && statement.target().equals(crawled) && started.compareAndSet(false, true)) {
                try (Connection su = pg.createConnection("")) {
                    su.setAutoCommit(true);
                    AutovacuumTestSupport.crawlingAutovacuum(su, crawled);
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            }
        });
        return pass;
    }

    private java.util.Set<Integer> autovacuumOnCrawledLeaf() throws Exception {
        try (Connection su = pg.createConnection("")) {
            su.setAutoCommit(true);
            return AutovacuumTestSupport.autovacuumPidsOn(su, crawled);
        }
    }

    private List<String> chunksSwap() throws Exception {
        return swapLabels().stream().filter(CHUNKS_SWAP::equals).toList();
    }
}
