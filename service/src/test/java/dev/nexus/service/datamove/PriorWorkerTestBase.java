// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import dev.nexus.service.BootWorkRegistry;
import dev.nexus.service.TestHttp;
import dev.nexus.service.http.StatusHandler;
import org.jooq.Field;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.slf4j.LoggerFactory;

import java.net.InetSocketAddress;
import java.net.http.HttpClient;
import java.net.http.HttpResponse;
import java.sql.Connection;
import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.jooq.impl.DSL.table;

/**
 * nexus-qouqu.1.18: what the prior-chunk-worker scenarios share. Real pg_background workers on the pg_background image; the
 * engine's own lines read from the log; {@code /v1/status} read from the real handler.
 */
abstract class PriorWorkerTestBase extends DataMoveIntegrationBase {

    static final Field<Integer> PID = DSL.field(DSL.name("pid"), Integer.class);
    static final Field<String> QUERY = DSL.field(DSL.name("query"), String.class);
    static final Field<String> BACKEND_TYPE = DSL.field(DSL.name("backend_type"), String.class);
    static final int ROWS = 100_000;

    final DataMoveFailureIntegrationTest.MutableClock clock = new DataMoveFailureIntegrationTest.MutableClock();
    Connection holder;
    private final ListAppender<ILoggingEvent> logs = new ListAppender<>();
    private Logger root;
    private final HttpClient http = HttpClient.newHttpClient();

    @BeforeEach
    void captureLog() {
        root = (Logger) LoggerFactory.getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
        logs.list.clear();
        logs.start();
        root.addAppender(logs);
    }

    @AfterEach
    void releaseAndDetach() throws Exception {
        root.detachAppender(logs);
        logs.stop();
        release();
    }

    /** A worker on {@link #clock} whose CALLs are cancelled after two seconds without a finished chunk. */
    DataMoveWorker quickDeadlineWorker() {
        var w = worker(resetInstaller(), 0, new DataMoveFailureHandler(adminConnection, WORKER_NAME, clock),
            MoveFinisher.RUNS_ONLY, true, clock);
        w.progressLimit = Duration.ofSeconds(2);
        return w;
    }

    /** Locks every row of the driving table from a session of its own, so each chunk's UPDATE waits. */
    void holdRows() throws Exception {
        holder = pg.createConnection("");
        holder.setAutoCommit(false);
        DSL.using(holder, org.jooq.SQLDialect.POSTGRES).selectOne().from(table("dm_test", "plain_rows")).forUpdate().fetch();
    }

    void release() throws Exception {
        if (holder != null) {
            holder.rollback();
            holder.close();
            holder = null;
        }
    }

    List<Integer> chunkWorkers() {
        return ctx().select(PID).from(table("pg_catalog", "pg_stat_activity"))
            .where(QUERY.contains("dml_utils_lib.process_migration_chunk("))
            .and(BACKEND_TYPE.eq("pg_background")).fetch(PID);
    }

    boolean alive(int pid) {
        return ctx().fetchCount(table("pg_catalog", "pg_stat_activity"), PID.eq(pid)) > 0;
    }

    void awaitNoChunkWorkers() throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(90).toNanos();
        while (!chunkWorkers().isEmpty()) {
            assertThat(System.nanoTime()).as("the chunk worker never exited").isLessThan(deadline);
            Thread.sleep(100);
        }
    }

    /** Waits until the database has had {@code pid} for {@code age}. */
    void awaitWorkerAge(int pid, Duration age) throws InterruptedException {
        var started = DSL.field(DSL.name("backend_start"), org.jooq.impl.SQLDataType.TIMESTAMPWITHTIMEZONE);
        var row = ctx().select(started, DSL.function("clock_timestamp", org.jooq.impl.SQLDataType.TIMESTAMPWITHTIMEZONE))
            .from(table("pg_catalog", "pg_stat_activity")).where(PID.eq(pid)).fetchSingle();
        long waitMs = age.toMillis() - Duration.between(row.value1(), row.value2()).toMillis();
        if (waitMs > 0) {
            Thread.sleep(waitMs + 500);
        }
    }

    /** Takes the advisory lock {@code key} in a session of its own; rollback or close of the returned connection releases it. */
    Connection holdKey(long key) throws Exception {
        Connection c = pg.createConnection("");
        c.setAutoCommit(false);
        DSL.using(c, org.jooq.SQLDialect.POSTGRES)
            .select(DSL.function("pg_advisory_xact_lock", Object.class, DSL.val(key))).fetch();
        if (holder == null) {
            holder = c;
        }
        return c;
    }

    /**
     * A background worker whose statement reads like a chunk of {@code run} and waits on the held keys in turn: the argument
     * is evaluated before the function is called, so the chunk itself never runs.
     *
     * @return the worker's pid, once it waits on the first key
     */
    int launchChunkLookalike(Connection as, long run, long... keys) throws Exception {
        var waits = new StringBuilder();
        for (long key : keys) {
            waits.append(waits.isEmpty() ? "" : " || ").append("pg_advisory_lock_shared(").append(key).append(")::text");
        }
        String statement = PriorWorkers.CHUNK_CALL + run + ", 1, length(" + waits + ")::text)";
        var before = lockWaitingChunkPids();
        DSL.using(as, org.jooq.SQLDialect.POSTGRES).select(DSL.function(DSL.name("public", "pg_background_launch"),
            Object.class, DSL.val(statement), DSL.val(0), DSL.val("lookalike"))).fetch();
        long deadline = System.nanoTime() + Duration.ofSeconds(20).toNanos();
        while (true) {
            var now = lockWaitingChunkPids();
            now.removeAll(before);
            if (now.size() == 1) {
                awaitLockWait(now.get(0), keys[0], Duration.ZERO);
                return now.get(0);
            }
            assertThat(System.nanoTime()).as("the worker never appeared").isLessThan(deadline);
            Thread.sleep(50);
        }
    }

    private List<Integer> lockWaitingChunkPids() {
        return new ArrayList<>(ctx().select(PID).from(table("pg_catalog", "pg_stat_activity"))
            .where(QUERY.contains("dml_utils_lib.process_migration_chunk(")).and(BACKEND_TYPE.eq("pg_background"))
            .and(DSL.field(DSL.name("wait_event_type"), String.class).eq("Lock")).fetch(PID));
    }

    /** Waits until {@code pid} has waited on the advisory lock {@code key} for {@code age}, by the database's clock. */
    void awaitLockWait(int pid, long key, Duration age) throws InterruptedException {
        var waitStart = DSL.field(DSL.name("waitstart"), org.jooq.impl.SQLDataType.TIMESTAMPWITHTIMEZONE);
        long deadline = System.nanoTime() + age.plusSeconds(30).toNanos();
        while (true) {
            var row = ctx().select(waitStart, DSL.function("clock_timestamp", org.jooq.impl.SQLDataType.TIMESTAMPWITHTIMEZONE))
                .from(table("pg_catalog", "pg_locks"))
                .where(DSL.field(DSL.name("pid"), Integer.class).eq(pid))
                .and(DSL.field(DSL.name("locktype"), String.class).eq("advisory"))
                .and(DSL.cast(DSL.field(DSL.name("objid")), Long.class).eq(key))
                .and(DSL.not(DSL.field(DSL.name("granted"), Boolean.class)))
                .and(waitStart.isNotNull()).fetchOne();
            if (row != null && Duration.between(row.value1(), row.value2()).compareTo(age) >= 0) {
                return;
            }
            assertThat(System.nanoTime()).as("pid %s never waited %s on lock %s", pid, age, key).isLessThan(deadline);
            Thread.sleep(50);
        }
    }

    /** The {@code event=<name>} lines logged since the test began. */
    List<String> events(String event) {
        return List.copyOf(logs.list).stream().map(ILoggingEvent::getFormattedMessage)
            .filter(m -> m.startsWith("event=" + event + " ")).toList();
    }

    /** The real {@code /v1/status} body after one sample of {@code w}'s states. */
    JsonNode status(DataMoveWorker w, Clock at) throws Exception {
        var registry = new BootWorkRegistry(at);
        try (var reporter = new MoveBootWork(registry, w.states(), adminConnection, WORKER_NAME + "-bootwork", at,
                Duration.ofMinutes(15))) {
            assertThat(reporter.publish()).as("the registry was read").isNotNegative();
            HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.createContext("/v1/status", new StatusHandler(null, null).bootWork(registry::snapshot)
                .dataMovesNeedOperator(registry::dataMovesNeedOperator));
            server.start();
            try {
                HttpResponse<String> resp = http.send(
                    TestHttp.request("http://127.0.0.1:" + server.getAddress().getPort() + "/v1/status").GET().build(),
                    HttpResponse.BodyHandlers.ofString());
                assertThat(resp.statusCode()).isEqualTo(200);
                return new ObjectMapper().readTree(resp.body());
            } finally {
                server.stop(0);
            }
        }
    }

    static List<String> listed(JsonNode status) {
        var out = new ArrayList<String>();
        status.get("data_moves_need_operator_labels").forEach(n -> out.add(n.asText()));
        return out;
    }

    /** The {@code what} of the move's {@code boot_work} entry. */
    static String what(JsonNode status, String label) {
        for (JsonNode e : status.get("boot_work")) {
            if (e.get("id").asText().equals(MoveBootWork.ID_PREFIX + label)) {
                return e.get("what").asText();
            }
        }
        throw new AssertionError("no boot_work entry for " + label + " in " + status.get("boot_work"));
    }
}
