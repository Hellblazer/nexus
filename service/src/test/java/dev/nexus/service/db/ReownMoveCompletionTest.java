// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.Timeout;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.time.Clock;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/**
 * 8.7.1: the source of {@code GET /v1/status}'s {@code reown_move_completed_at}. The re-own move ({@code rdr229-reown-repo-stems-from-curator}) is a
 * row of {@code nexus.data_moves}, which only the admin connection reads; the supplier answers its {@code completed_at} as an ISO-8601 UTC instant,
 * or null while the move is open, failed, absent or the read could not run, and a caller reads null as "cannot tell".
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ReownMoveCompletionTest {

    private static final String LABEL = "rdr229-reown-repo-stems-from-curator";

    private PostgreSQLContainer<?> pg;
    private AdminConnection admin;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        admin = new AdminConnection(pg.getJdbcUrl(), pg.getUsername(), pg.getPassword());
    }

    @AfterAll
    void stop() {
        // the container is the shared cluster of PgContainerHelper: not stopped here
    }

    private void setMove(OffsetDateTime completedAt, boolean failed) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var ctx = DSL.using(su, SQLDialect.POSTGRES);
            ctx.insertInto(DATA_MOVES)
                .set(DATA_MOVES.LABEL, LABEL).set(DATA_MOVES.TEMPLATE, "the template text of a move")
                .set(DATA_MOVES.DRIVING_SCHEMA, "nexus").set(DATA_MOVES.DRIVING_TABLE, "catalog_collections")
                .set(DATA_MOVES.CHUNK_SIZE, 100).set(DATA_MOVES.SLEEP_MS, 0).set(DATA_MOVES.STATEMENT_TIMEOUT_MS, 60000)
                .set(DATA_MOVES.VERIFICATION, "the verification query of a move").set(DATA_MOVES.CHANGESET_ID, "test-fixture")
                .onConflict(DATA_MOVES.LABEL).doNothing().execute();
            ctx.update(DATA_MOVES).set(DATA_MOVES.COMPLETED_AT, failed ? null : completedAt)
                .set(DATA_MOVES.FAILED_AT, failed ? OffsetDateTime.now() : null)
                .set(DATA_MOVES.FAILURE, failed ? "boom" : null)
                .where(DATA_MOVES.LABEL.eq(LABEL)).execute();
        }
    }

    private void deleteMove() throws Exception {
        try (Connection su = pg.createConnection("")) {
            DSL.using(su, SQLDialect.POSTGRES).deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(LABEL)).execute();
        }
    }

    @Test
    void aCompletedMoveAnswersItsCompletionAsAnIsoInstantInUtc() throws Exception {
        setMove(OffsetDateTime.of(2026, 12, 8, 2, 0, 5, 0, ZoneOffset.ofHours(-8)), false);
        assertThat(ReownMoveCompletion.completedAt(admin)).isEqualTo("2026-12-08T10:00:05Z");
    }

    @Test
    void anOpenFailedOrAbsentMoveAnswersNull() throws Exception {
        setMove(null, false);
        assertThat(ReownMoveCompletion.completedAt(admin)).as("open").isNull();
        setMove(null, true);
        assertThat(ReownMoveCompletion.completedAt(admin)).as("failed").isNull();
        deleteMove();
        assertThat(ReownMoveCompletion.completedAt(admin)).as("no row").isNull();
    }

    @Test
    void aReadThatCouldNotRunAnswersNullAndDoesNotThrow() {
        var unreachable = new AdminConnection("jdbc:postgresql://127.0.0.1:1/none?connectTimeout=2", "nobody", "nothing");
        assertThat(ReownMoveCompletion.completedAt(unreachable)).isNull();
    }

    private static Clock clockAt(AtomicReference<Instant> now) {
        return new Clock() {
            @Override public java.time.ZoneId getZone() { return ZoneOffset.UTC; }
            @Override public Clock withZone(java.time.ZoneId zone) { return this; }
            @Override public Instant instant() { return now.get(); }
        };
    }

    /**
     * A completed move never changes, so its answer is kept for good: past the TTL the supplier does not ask again (the route is polled for as long
     * as the engine lives, and a database that later goes down must not turn a known time back into "cannot tell").
     */
    @Test
    void aCompletedAnswerIsKeptPastTheTtl() throws Exception {
        var now = new AtomicReference<>(Instant.parse("2026-12-08T12:00:00Z"));
        setMove(OffsetDateTime.parse("2026-12-08T10:00:00Z"), false);
        var supplier = ReownMoveCompletion.statusSupplier(admin, clockAt(now));
        assertThat(supplier.get()).isEqualTo("2026-12-08T10:00:00Z");

        setMove(OffsetDateTime.parse("2026-12-08T11:00:00Z"), false);
        now.set(now.get().plusMillis(ReownMoveCompletion.TTL_MILLIS * 100));
        assertThat(supplier.get()).as("far past the TTL: still the answer the completed move gave, no second read").isEqualTo("2026-12-08T10:00:00Z");
    }

    /** An open move is asked again once the TTL passes (the answer changes when it completes). */
    @Test
    void anOpenAnswerIsReadAgainPastTheTtl() throws Exception {
        var now = new AtomicReference<>(Instant.parse("2026-12-08T12:00:00Z"));
        setMove(null, false);
        var supplier = ReownMoveCompletion.statusSupplier(admin, clockAt(now));
        assertThat(supplier.get()).isNull();
        setMove(OffsetDateTime.parse("2026-12-08T10:00:00Z"), false);
        now.set(now.get().plusMillis(ReownMoveCompletion.TTL_MILLIS - 1));
        assertThat(supplier.get()).as("inside the TTL").isNull();
        now.set(now.get().plusMillis(2));
        assertThat(supplier.get()).as("past the TTL").isEqualTo("2026-12-08T10:00:00Z");
    }

    /**
     * A null answer is cached for the TTL too: a database that is down is asked once per period, not once per poll. The counting AdminConnection is a
     * listener that sees every connection attempt the read makes (a driver may try more than once per read, so the test compares counts, not an exact one).
     */
    @Test
    void aNullAnswerIsNotAskedAgainInsideTheTtl() throws Exception {
        try (var fake = FakePg.start(false)) {
            var now = new AtomicReference<>(Instant.parse("2026-12-08T12:00:00Z"));
            var supplier = ReownMoveCompletion.statusSupplier(fake.admin(), clockAt(now));
            assertThat(supplier.get()).as("the listener drops every connection: cannot tell").isNull();
            int afterFirst = fake.connections.get();
            assertThat(afterFirst).as("non-vacuity: the first read did connect").isPositive();

            now.set(now.get().plusMillis(ReownMoveCompletion.TTL_MILLIS - 1));
            assertThat(supplier.get()).isNull();
            assertThat(fake.connections.get()).as("inside the TTL: no new connection").isEqualTo(afterFirst);

            now.set(now.get().plusMillis(2));
            assertThat(supplier.get()).isNull();
            assertThat(fake.connections.get()).as("past the TTL: asked again").isGreaterThan(afterFirst);
        }
    }

    /**
     * A server that logs the client in and then never answers the query: the read gives up on its socket timeout (a few seconds), not the driver's
     * default of never, and answers null.
     */
    @Test
    @Timeout(30)
    void aServerThatNeverAnswersTheQueryIsGivenUpOnWithinAFewSeconds() throws Exception {
        try (var fake = FakePg.start(true)) {
            long started = System.nanoTime();
            String answer = ReownMoveCompletion.completedAt(fake.admin());
            long millis = (System.nanoTime() - started) / 1_000_000;
            assertThat(fake.connections.get()).as("non-vacuity: the read reached the server").isPositive();
            assertThat(answer).isNull();
            assertThat(millis).as("the read returned within a few seconds of a query nobody answers").isLessThan(8_000);
            assertThat(millis).as("non-vacuity: the login succeeded and the socket timeout, not an early failure, ended the read").isGreaterThan(2_000);
        }
    }

    /** The cache runs from when a read RETURNS: a read that takes longer than the TTL does not leave an answer that is already stale. */
    @Test
    void aSlowReadStillCachesForTheTtlFromWhenItReturned() throws Exception {
        try (var fake = FakePg.start(false)) {
            var t0 = Instant.parse("2026-12-08T12:00:00Z");
            var now = new AtomicReference<>(t0);
            fake.onConnect = () -> now.set(t0.plusMillis(ReownMoveCompletion.TTL_MILLIS + 1_000));   // the read takes longer than the TTL
            var supplier = ReownMoveCompletion.statusSupplier(fake.admin(), clockAt(now));
            assertThat(supplier.get()).isNull();
            int afterFirst = fake.connections.get();
            assertThat(afterFirst).as("non-vacuity: the first read connected").isPositive();
            assertThat(supplier.get()).isNull();
            assertThat(fake.connections.get()).as("no time passed since the read returned: the answer is still fresh").isEqualTo(afterFirst);
        }
    }

    /** A database that stays down logs one warning, not one per poll. */
    @Test
    void anUnavailableReadWarnsOnceNotOnEveryPoll() throws Exception {
        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(ReownMoveCompletion.class);
        var logs = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        logs.start();
        logger.addAppender(logs);
        try (var fake = FakePg.start(false)) {
            var now = new AtomicReference<>(Instant.parse("2026-12-08T12:00:00Z"));
            var supplier = ReownMoveCompletion.statusSupplier(fake.admin(), clockAt(now));
            for (int i = 0; i < 4; i++) {
                assertThat(supplier.get()).isNull();
                now.set(now.get().plusMillis(ReownMoveCompletion.TTL_MILLIS + 1));
            }
            assertThat(logs.list.stream().filter(e -> e.getLevel() == ch.qos.logback.classic.Level.WARN).count())
                .as("four failed reads, one warning").isEqualTo(1);
        } finally {
            logger.detachAppender(logs);
            logs.stop();
        }
    }

    /**
     * A listener that speaks just enough of the Postgres wire protocol: it counts connections, and either drops each at once or logs the client in
     * (no TLS, no password) and then reads whatever it sends and never replies.
     */
    private static final class FakePg implements AutoCloseable {
        final AtomicInteger connections = new AtomicInteger();
        volatile Runnable onConnect = () -> { };
        private final ServerSocket server;
        private final boolean loginThenSilence;

        private FakePg(ServerSocket server, boolean loginThenSilence) {
            this.server = server;
            this.loginThenSilence = loginThenSilence;
        }

        static FakePg start(boolean loginThenSilence) throws IOException {
            var fake = new FakePg(new ServerSocket(0, 50, InetAddress.getLoopbackAddress()), loginThenSilence);
            Thread t = new Thread(fake::acceptLoop, "fake-pg-accept");
            t.setDaemon(true);
            t.start();
            return fake;
        }

        AdminConnection admin() {
            return new AdminConnection("jdbc:postgresql://127.0.0.1:" + server.getLocalPort() + "/none?sslmode=disable", "nobody", "nothing");
        }

        private void acceptLoop() {
            while (!server.isClosed()) {
                try {
                    Socket c = server.accept();
                    connections.incrementAndGet();
                    onConnect.run();
                    Thread t = new Thread(() -> serve(c), "fake-pg-conn");
                    t.setDaemon(true);
                    t.start();
                } catch (IOException e) {
                    return;
                }
            }
        }

        private void serve(Socket c) {
            try (c) {
                if (!loginThenSilence) {
                    return;
                }
                var in = new DataInputStream(c.getInputStream());
                var out = new DataOutputStream(c.getOutputStream());
                int len = in.readInt();                       // the StartupMessage: length, protocol 3.0, parameters
                in.readFully(new byte[len - 4]);
                out.write('R'); out.writeInt(8); out.writeInt(0);                                      // AuthenticationOk
                parameter(out, "server_version", "17.0");
                parameter(out, "client_encoding", "UTF8");
                parameter(out, "DateStyle", "ISO, MDY");
                parameter(out, "integer_datetimes", "on");
                parameter(out, "standard_conforming_strings", "on");
                parameter(out, "TimeZone", "UTC");
                out.write('K'); out.writeInt(12); out.writeInt(1); out.writeInt(2);                     // BackendKeyData
                out.write('Z'); out.writeInt(5); out.write('I');                                        // ReadyForQuery
                out.flush();
                byte[] sink = new byte[4096];
                while (in.read(sink) >= 0) {
                    // the query arrives and is never answered
                }
            } catch (IOException ignored) {
                // the client gave up, as the test expects
            }
        }

        private static void parameter(DataOutputStream out, String name, String value) throws IOException {
            byte[] n = name.getBytes(StandardCharsets.UTF_8);
            byte[] v = value.getBytes(StandardCharsets.UTF_8);
            out.write('S');
            out.writeInt(4 + n.length + 1 + v.length + 1);
            out.write(n); out.write(0);
            out.write(v); out.write(0);
        }

        @Override
        public void close() throws IOException {
            server.close();
        }
    }
}
