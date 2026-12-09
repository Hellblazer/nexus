// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;

import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Connection;
import java.sql.DriverManager;
import java.time.Clock;
import java.time.OffsetDateTime;
import java.time.format.DateTimeFormatter;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Supplier;

/**
 * 8.7.1: when did the re-own data move ({@value #LABEL}) complete? The source of {@code GET /v1/status}'s {@code reown_move_completed_at}.
 * {@code nx doctor} sets it against the {@code process_start_time} the route already sends to tell a first boot (the move completes seconds after
 * the engine started, once the walk has skipped the live-tuple index changeset that waits for it) from a restart whose index build failed.
 *
 * <p>{@code nexus.data_moves} is read by the admin connection only (no service-role grant), so this reads on a short-lived admin connection, read
 * only, one row. The route is unauthenticated: the answer is one instant, no tenant, collection or move text.
 *
 * <p>The read runs on a request thread, so it is bounded hard: login and connect {@value #LOGIN_TIMEOUT_SECONDS} s, a socket read
 * {@value #SOCKET_TIMEOUT_SECONDS} s, and at the server {@code statement_timeout} {@value #STATEMENT_TIMEOUT_MILLIS} ms and {@code lock_timeout}
 * {@value #LOCK_TIMEOUT_MILLIS} ms, so a database that is down, wedged or locked costs one poll a few seconds, not the socket's default. The supplier
 * keeps a completed answer for good (a completed move never changes) and any other answer {@value #TTL_MILLIS} ms, so a polled route costs one admin read
 * per period while the move is open and none after it completes, and a database that is down is not asked again on every poll. A read that could not
 * run logs one warning until a read next succeeds. A move that is open, failed or has no row, and a read that could not run, all answer null: the key is
 * omitted and a client reads an absent key as "cannot tell", never as a time.
 */
public final class ReownMoveCompletion {

    private static final Logger log = LoggerFactory.getLogger(ReownMoveCompletion.class);

    /** The re-own move's label ({@code vectors-067}); the live-tuple index changeset {@code collections-001-2} waits for the same row. */
    public static final String LABEL = "rdr229-reown-repo-stems-from-curator";
    static final long TTL_MILLIS = 5_000L;
    private static final int LOGIN_TIMEOUT_SECONDS = 3;
    private static final int SOCKET_TIMEOUT_SECONDS = 3;
    private static final int STATEMENT_TIMEOUT_MILLIS = 2_000;
    private static final int LOCK_TIMEOUT_MILLIS = 1_000;

    private ReownMoveCompletion() { }

    /** The move's {@code completed_at} as an ISO-8601 UTC instant (whole seconds), or null when it is not complete, has no row, or could not be read. */
    public static String completedAt(AdminConnection admin) {
        return completedAt(admin, new AtomicBoolean());
    }

    /** As {@link #completedAt(AdminConnection)}; a failed read logs a warning only when {@code warned} was clear, and a read that works clears it. */
    private static String completedAt(AdminConnection admin, AtomicBoolean warned) {
        Properties props = new Properties();
        props.setProperty("user", admin.user());
        props.setProperty("password", admin.password());
        props.setProperty("loginTimeout", Integer.toString(LOGIN_TIMEOUT_SECONDS));
        props.setProperty("connectTimeout", Integer.toString(LOGIN_TIMEOUT_SECONDS));
        props.setProperty("socketTimeout", Integer.toString(SOCKET_TIMEOUT_SECONDS));
        props.setProperty("options", "-c statement_timeout=" + STATEMENT_TIMEOUT_MILLIS + " -c lock_timeout=" + LOCK_TIMEOUT_MILLIS);
        props.setProperty("ApplicationName", "nexus-status-reown-move");
        try (Connection conn = DriverManager.getConnection(admin.url(), props)) {
            conn.setReadOnly(true);
            DSLContext ctx = DSL.using(conn, SQLDialect.POSTGRES);
            OffsetDateTime at = ctx.select(DATA_MOVES.COMPLETED_AT).from(DATA_MOVES).where(DATA_MOVES.LABEL.eq(LABEL))
                .fetchOne(DATA_MOVES.COMPLETED_AT);
            warned.set(false);
            return at == null ? null : DateTimeFormatter.ISO_INSTANT.format(at.toInstant().truncatedTo(java.time.temporal.ChronoUnit.SECONDS));
        } catch (java.sql.SQLException | RuntimeException e) {
            if (warned.compareAndSet(false, true)) {
                log.warn("event=reown_move_status_unavailable error={}", e.getMessage());
            } else {
                log.debug("event=reown_move_status_unavailable error={}", e.getMessage());
            }
            return null;
        }
    }

    /** The status supplier: {@link #completedAt}, a completed answer kept for good and any other (a null included) for {@value #TTL_MILLIS} ms. */
    public static Supplier<String> statusSupplier(AdminConnection admin) {
        return statusSupplier(admin, Clock.systemUTC());
    }

    static Supplier<String> statusSupplier(AdminConnection admin, Clock clock) {
        return new Supplier<>() {
            private long answeredAt = Long.MIN_VALUE;
            private String answer;
            private boolean answered;
            private final AtomicBoolean warned = new AtomicBoolean();

            @Override
            public synchronized String get() {
                long now = clock.millis();
                if (answered && (answer != null || now - answeredAt < TTL_MILLIS)) {
                    return answer;
                }
                String fresh = completedAt(admin, warned);
                answer = fresh;
                answeredAt = clock.millis();   // after the read: a slow read (a few seconds against the bounds above) must not shorten the cache
                answered = true;
                return fresh;
            }
        };
    }
}
