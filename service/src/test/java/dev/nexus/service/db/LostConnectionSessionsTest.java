// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.ScriptedConnections.Script;
import dev.nexus.service.db.ScriptedConnections.Scripted;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.db.ScriptedConnections.sqlState;
import static dev.nexus.service.db.ScriptedConnections.statesIn;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * nexus-lyfv5: the three places the export and import sessions ready a connection of their own. Each retries a
 * dead one, and each ends a connection it gives up with its own discard, which on a connection HikariCP has
 * already closed does nothing but close it.
 */
class LostConnectionSessionsTest {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-01-01T00:00:00Z"), ZoneOffset.UTC);
    private static final String SNAPSHOT = "00000003-0000001B-1";
    /** What the header read says of a scripted database with no tables: it is past readying its connection. */
    private static final String NO_TABLES = "but the database has no such table";

    @AfterEach
    void clearTheSeam() {
        TenantExportReads.BORROW_RETURNED.remove();
    }

    private static Scripted dead() {
        return Scripted.failingFirstStatement(sqlState("57P01"));
    }

    private static TenantExportSessions exports(Script script) {
        return new TenantExportSessions(script.dataSource(), TenantExportSessions.Config.defaults(), CLOCK);
    }

    // ── an export read ─────────────────────────────────────────────────────

    @Test
    void anExportReadIsReadiedAgain() {
        var script = Script.of(dead());
        var borrows = new AtomicInteger();
        TenantExportReads.BORROW_RETURNED.set(borrows::incrementAndGet);

        Throwable afterReadying = catchThrowable(() ->
            new TenantExportReads(script.dataSource(), 1_000, 5_000).header(SNAPSHOT, "t1"));

        assertThat(afterReadying).hasMessageContaining(NO_TABLES);
        assertThat(script.borrowed).hasSize(2);
        assertThat(borrows).as("the seam runs on each borrow").hasValue(2);
        assertThat(script.borrowed.get(0).calls).as("an evicted connection is only closed")
            .containsSubsequence("setReadOnly(true)", "close").doesNotContain("rollback", "setReadOnly(false)");
    }

    @Test
    void anExportReadEndsAConnectionItGivesUpItsOwnWay() {
        var refused = Scripted.failingFirstStatement(sqlState("42501"));
        var script = Script.of(refused);

        Throwable failure = catchThrowable(() ->
            new TenantExportReads(script.dataSource(), 1_000, 5_000).header(SNAPSHOT, "t1"));

        assertThat(statesIn(failure)).contains("42501");
        assertThat(refused.calls).contains("rollback", "setReadOnly(false)", "close");
    }

    // ── opening an export session ──────────────────────────────────────────

    @Test
    void openingAnExportSessionIsReadiedAgain() {
        var script = Script.of(dead(), Scripted.answering(SNAPSHOT));
        try (var sessions = exports(script)) {
            Throwable afterReadying = catchThrowable(() -> sessions.open("t1"));

            assertThat(afterReadying).hasMessageContaining(NO_TABLES);
            assertThat(script.borrowed).as("the dead one, the held one, the header read").hasSize(3);
            assertThat(script.borrowed.get(0).calls).as("an evicted connection is only closed")
                .doesNotContain("rollback", "setReadOnly(false)").contains("close");
        }
    }

    @Test
    void openingAnExportSessionEndsAConnectionItGivesUpItsOwnWay() {
        var refused = Scripted.failingFirstStatement(sqlState("42501"));
        try (var sessions = exports(Script.of(refused))) {
            Throwable failure = catchThrowable(() -> sessions.open("t1"));

            assertThat(statesIn(failure)).contains("42501");
            assertThat(refused.calls).contains("rollback", "setReadOnly(false)", "close");
        }
    }

    // ── opening an import session ──────────────────────────────────────────

    private static TenantImportSessions.OpenRequest emptyFile() {
        return new TenantImportSessions.OpenRequest(1, "test", null, "t1", "0".repeat(64), 0, List.of(), List.of());
    }

    private static TenantImportSessions imports(TenantExportSessions exports, Script script) {
        return new TenantImportSessions(() -> exports, script.dataSource(), TenantImportSessions.Config.defaults(),
            tenant -> { }, () -> true, () -> null);
    }

    /** The open borrows for the target's columns, then for the emptiness check, then the connection it keeps. */
    private static Script importScript(Scripted held) {
        return new Script(n -> n == 2 ? held : Scripted.healthy());
    }

    @Test
    void openingAnImportSessionIsReadiedAgain() {
        var script = importScript(dead());
        try (var shared = exports(Script.of()); var sessions = imports(shared, script)) {
            var opened = sessions.open("t1", emptyFile());

            assertThat(opened.session()).isNotNull();
            assertThat(script.borrowed).hasSize(4);
        }
    }

    @Test
    void openingAnImportSessionEndsAConnectionItGivesUpItsOwnWay() {
        var refused = Scripted.failingFirstStatement(sqlState("42501"));
        try (var shared = exports(Script.of()); var sessions = imports(shared, importScript(refused))) {
            Throwable failure = catchThrowable(() -> sessions.open("t1", emptyFile()));

            assertThat(statesIn(failure)).contains("42501");
            // the held connection's own end never hands it back to autocommit: it is evicted
            assertThat(refused.calls).contains("rollback", "close").doesNotContain("setAutoCommit(true)");
        }
    }
}
