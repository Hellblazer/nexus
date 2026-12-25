// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.TestHttp;
import com.sun.net.httpserver.HttpServer;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import dev.nexus.service.http.VersionHandler;
import org.junit.jupiter.api.Test;

import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.IntFunction;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-lyfv5: {@code /version}'s schema identity. A read that worked is kept for the life of the process. One that
 * failed is answered from for thirty seconds and then read again, by one request at a time, so once there is a
 * result no request but that one waits on the pool (nexus-hubc0). Until there is one, a request joins the read in
 * flight. A dead pooled connection is not a failure.
 */
class VersionSchemaReadTest {

    /** A clock the test moves. */
    private static final class Ticking extends Clock {
        final AtomicLong millis = new AtomicLong(1_000_000L);

        @Override public long millis() {
            return millis.get();
        }

        @Override public Instant instant() {
            return Instant.ofEpochMilli(millis.get());
        }

        @Override public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override public Clock withZone(ZoneId zone) {
            return this;
        }
    }

    private static final String SEVEN = "\"schema_changeset_count\":7";

    private static Scripted journal() {
        return Scripted.answering("7");
    }

    /** A failure that is not a lost connection, so the read is not tried again within itself. */
    private static Scripted refused() {
        return Scripted.failingFirstStatement(sqlState("42501"));
    }

    private static VersionHandler handler(Script script, Clock clock) {
        return new VersionHandler(script.dataSource(), null, clock);
    }

    @Test
    void oneDeadPooledConnectionIsNotAFailedRead() {
        var script = new Script(n -> n == 0 ? Scripted.failingFirstStatement(sqlState("57P01")) : journal());

        assertThat(handler(script, new Ticking()).schemaChangesetCount()).isEqualTo(7L);
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void aFailedReadIsAnsweredFromForThirtySecondsThenReadAgainAndASuccessIsKept() {
        var clock = new Ticking();
        var script = new Script(n -> n == 0 ? refused() : journal());
        var handler = handler(script, clock);

        assertThat(handler.schemaChangesetCount()).as("the read failed").isNull();
        clock.millis.addAndGet(29_999);
        assertThat(handler.schemaChangesetCount()).as("inside the window").isNull();
        assertThat(script.borrowed).hasSize(1);

        clock.millis.addAndGet(1);
        assertThat(handler.schemaChangesetCount()).as("read again").isEqualTo(7L);
        clock.millis.addAndGet(3_600_000);
        assertThat(handler.schemaChangesetCount()).as("kept").isEqualTo(7L);
        assertThat(script.borrowed).hasSize(2);
    }

    @Test
    void theWindowStartsWhenTheFailedReadReturns() {
        var clock = new Ticking();
        var script = new Script(n -> {
            if (n == 0) {
                clock.millis.addAndGet(30_000);   // the read itself waited this long
                return refused();
            }
            return journal();
        });
        var handler = handler(script, clock);

        assertThat(handler.schemaChangesetCount()).isNull();
        clock.millis.addAndGet(29_999);
        assertThat(handler.schemaChangesetCount()).isNull();
        assertThat(script.borrowed).hasSize(1);
        clock.millis.addAndGet(1);
        assertThat(handler.schemaChangesetCount()).isEqualTo(7L);
    }

    // ── one read at a time ─────────────────────────────────────────────────

    /** Holds borrow number {@code slow} until {@code release}. */
    private static IntFunction<Scripted> slowAt(int slow, CountDownLatch entered, CountDownLatch release,
                                                IntFunction<Scripted> connections) {
        return n -> {
            if (n == slow) {
                entered.countDown();
                try {
                    release.await(10, TimeUnit.SECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            }
            return connections.apply(n);
        };
    }

    private static String version(HttpServer server) throws Exception {
        try (HttpClient http = TestHttp.client()) {
            var request = HttpRequest.newBuilder(
                URI.create("http://127.0.0.1:" + server.getAddress().getPort() + "/version")).GET().build();
            return http.send(request, HttpResponse.BodyHandlers.ofString()).body();
        }
    }

    /** Ask {@code /version} while another thread's read of the journal is held open. */
    private static String askedDuringASlowRead(VersionHandler handler, CountDownLatch entered,
                                               CountDownLatch release) throws Exception {
        var server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/version", handler);
        server.setExecutor(Executors.newFixedThreadPool(2));
        server.start();
        var reader = Executors.newSingleThreadExecutor();
        try {
            var slow = reader.submit(handler::schemaChangesetCount);
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            var asking = Executors.newSingleThreadExecutor();
            String body;
            try {
                body = asking.submit(() -> version(server)).get(5, TimeUnit.SECONDS);
            } finally {
                asking.shutdownNow();
            }
            release.countDown();
            assertThat(slow.get(5, TimeUnit.SECONDS)).isEqualTo(7L);
            assertThat(version(server)).contains(SEVEN);
            return body;
        } finally {
            release.countDown();
            reader.shutdownNow();
            server.stop(0);
        }
    }

    @Test
    void aRequestDuringASlowRereadGetsTheLastFailureAndStartsNoRead() throws Exception {
        var clock = new Ticking();
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var script = new Script(slowAt(1, entered, release, n -> n == 0 ? refused() : journal()));
        var handler = handler(script, clock);
        assertThat(handler.schemaChangesetCount()).isNull();
        clock.millis.addAndGet(30_000);

        String body = askedDuringASlowRead(handler, entered, release);

        assertThat(body).contains("scripted failure 42501").doesNotContain(SEVEN);
        assertThat(script.borrowed).as("the failed read and the slow one").hasSize(2);
    }

    // ── before there is any result ─────────────────────────────────────────

    /** A request on its own thread, followed until it is waiting or has answered. */
    private static final class Caller {
        final FutureTask<Long> task;
        final Thread thread;

        Caller(VersionHandler handler) {
            task = new FutureTask<>(handler::schemaChangesetCount);
            thread = new Thread(task);
            thread.setDaemon(true);
            thread.start();
        }

        /** Whether it is waiting, as opposed to having answered without waiting. */
        boolean waits() throws InterruptedException {
            long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
            while (System.nanoTime() < deadline) {
                if (task.isDone()) return false;
                if (thread.getState() == Thread.State.TIMED_WAITING) return true;
                Thread.sleep(1);
            }
            return false;
        }

        Long answer() throws Exception {
            return task.get(5, TimeUnit.SECONDS);
        }
    }

    /** Two first requests at once: the second waits for the first one's read, and both answer with its outcome. */
    private static Script twoFirstRequests(Scripted connection, Long outcome) throws Exception {
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var script = new Script(slowAt(0, entered, release, n -> connection));
        var handler = handler(script, new Ticking());
        try {
            var first = new Caller(handler);
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
            var second = new Caller(handler);
            assertThat(second.waits()).as("the second waits for the read in flight").isTrue();

            release.countDown();

            assertThat(first.answer()).isEqualTo(outcome);
            assertThat(second.answer()).isEqualTo(outcome);
            assertThat(script.borrowed).as("one read").hasSize(1);
            return script;
        } finally {
            release.countDown();
        }
    }

    @Test
    void twoFirstRequestsShareOneSuccessfulRead() throws Exception {
        twoFirstRequests(journal(), 7L);
    }

    @Test
    void twoFirstRequestsShareOneFailedRead() throws Exception {
        twoFirstRequests(refused(), null);
    }

    @Test
    void theWaitForTheFirstReadIsBoundedByTheConnectionTimeout() throws Exception {
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        var borrows = new AtomicInteger();
        var pool = new HikariDataSource() {
            @Override public Connection getConnection() throws SQLException {
                borrows.incrementAndGet();
                entered.countDown();
                try {
                    release.await(10, TimeUnit.SECONDS);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
                throw new SQLException("released", "42501");
            }
        };
        pool.setConnectionTimeout(250);
        var handler = new VersionHandler(pool, null, new Ticking());
        var server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/version", handler);
        server.start();
        try {
            var first = new Caller(handler);
            assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();

            String body = version(server);

            assertThat(body).contains("the schema read did not finish within 250 ms").doesNotContain("in progress");
            assertThat(borrows).hasValue(1);
            release.countDown();
            assertThat(first.answer()).isNull();
        } finally {
            release.countDown();
            server.stop(0);
        }
    }
}
