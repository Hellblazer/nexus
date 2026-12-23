// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import dev.nexus.service.db.ScriptedConnections.Script;
import org.junit.jupiter.api.Test;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.nexus.service.db.ScriptedConnections.statesIn;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * nexus-lyfv5: the code that borrows from the pool without going through {@link TenantScope}. Each site gets
 * one dead connection; the ones whose whole operation can be run again succeed on a second borrow, and the
 * single autocommit writes, whose outcome is unknown once the connection is lost, fail as before.
 */
class LostConnectionSitesTest {

    private static final Instant NOW = Instant.parse("2026-01-01T00:00:00Z");
    private static final Clock CLOCK = Clock.fixed(NOW, ZoneOffset.UTC);
    private static final Duration BOUND = Duration.ofSeconds(5);

    private static TokenStore tokens(Script script) {
        return new TokenStore(script.dataSource(), CLOCK);
    }

    private static void retried(Script script) {
        assertThat(script.borrowed).as("one dead connection, one fresh one").hasSize(2);
    }

    // ── the request path, before the handler ───────────────────────────────

    @Test
    void anUncachedServiceTokenLookupIsRetried() {
        var script = Script.oneDeadConnection();
        assertThat(tokens(script).lookupServiceToken("hash")).isEmpty();
        retried(script);
    }

    @Test
    void aSessionTokenLookupIsRetried() {
        var script = Script.oneDeadConnection();
        assertThat(tokens(script).resolveSession("hash")).isEmpty();
        retried(script);
    }

    @Test
    void anIdentityTokenLookupIsRetried() {
        var script = Script.oneDeadConnection();
        assertThat(tokens(script).identityTokens().resolve("hash")).isEmpty();
        retried(script);
    }

    // ── other token reads ──────────────────────────────────────────────────

    @Test
    void theTokenListingsAreRetried() {
        var tenants = Script.oneDeadConnection();
        assertThat(tokens(tenants).listKnownTenants()).isEmpty();
        retried(tenants);

        var listed = Script.oneDeadConnection();
        assertThat(tokens(listed).listTokens("t1")).isEmpty();
        retried(listed);
    }

    @Test
    void theSelectAheadOfARevocationIsRetried() {
        var script = Script.oneDeadConnection();
        assertThat(tokens(script).revokeToken("abcdef012345")).isEmpty();
        retried(script);
    }

    // ── transactions: retried only while nothing of theirs has run ─────────

    @Test
    void aTokenInsertIsRetriedWhenTheBoundBeforeItFails() {
        var script = Script.oneDeadConnection();

        assertThat(tokens(script).issueToken("t1", "label", null).rawToken()).isNotBlank();

        retried(script);
        assertThat(script.borrowed.get(1).executions).as("the bound and one insert").isEqualTo(2);
    }

    @Test
    void theBoundedSweepsAreRetriedAtTheirBound() {
        var sessions = Script.oneDeadConnection();
        tokens(sessions).sweepExpiredSessions("t1", NOW, BOUND);
        assertThat(sessions.borrowed).as("the dead one, the sessions sweep, the identity sweep that rides it").hasSize(3);

        var data = Script.oneDeadConnection();
        tokens(data).sweepExpiredDataTokens("t1", NOW, Duration.ofMinutes(1), BOUND);
        retried(data);

        var identity = Script.oneDeadConnection();
        tokens(identity).identityTokens().sweepExpired("t1", NOW, BOUND);
        retried(identity);
    }

    @Test
    void anIdentityTokenMintIsRetriedAheadOfItsInsert() {
        var script = Script.oneDeadConnection();

        assertThat(tokens(script).identityTokens().issue("t1", "i1", 1, null).rawToken()).isNotBlank();

        retried(script);
    }

    // ── single autocommit writes: not retried ──────────────────────────────

    @Test
    void aSingleAutocommitWriteIsNotRetried() {
        var session = Script.oneDeadConnection();
        Throwable issued = catchThrowable(() -> tokens(session).issueSessionToken("t1", "s1", 60));
        assertThat(statesIn(issued)).contains("57P01");
        assertThat(session.borrowed).hasSize(1);

        var ping = Script.oneDeadConnection();
        Throwable recorded = catchThrowable(() -> new InstallPingRepository(ping.dataSource(), CLOCK)
            .record(new InstallPingRepository.Ping(new UUID(0, 1), "1.0.0", "local", "linux", "x86_64", "3.12")));
        assertThat(statesIn(recorded)).contains("57P01");
        assertThat(ping.borrowed).hasSize(1);
    }

    // ── the other repositories ─────────────────────────────────────────────

    @Test
    void theInstallCountIsRetried() {
        var script = Script.oneDeadConnection();
        assertThat(new InstallPingRepository(script.dataSource(), CLOCK).activeInstalls(Duration.ofDays(1))).isZero();
        retried(script);
    }

    @Test
    void theLedgerTenantListIsRetried() {
        var script = Script.oneDeadConnection();
        var ds = script.dataSource();
        assertThat(new RequestLedger(new TenantScope(ds, 6, 1_000), ds).ledgerTenants(BOUND)).isEmpty();
        retried(script);
    }

    @Test
    void theTupleSweepsTenantListAndStampAreRetried() {
        var listed = Script.oneDeadConnection();
        assertThat(TupleSweepTenants.list(listed.dataSource(), BOUND)).isEmpty();
        retried(listed);

        var stamped = Script.oneDeadConnection();
        TupleSweepTenants.stampSwept(stamped.dataSource(), "t1", OffsetDateTime.ofInstant(NOW, ZoneOffset.UTC), BOUND);
        retried(stamped);
    }

    // ── the export and import paths that stamp their own connections ───────

    @Test
    void theImportChecksAreRetried() {
        var columns = Script.oneDeadConnection();
        assertThat(new TenantImportStaging(columns.dataSource()).targetColumns()).isEqualTo(Map.of());
        assertThat(columns.borrowed).hasSize(2);

        var models = Script.oneDeadConnection();
        assertThat(new TenantImportStaging(models.dataSource()).missingModels(List.of("m"))).containsExactly("m");
        retried(models);

        var voyage = Script.oneDeadConnection();
        assertThat(new TenantImportStaging(voyage.dataSource()).unservedVoyageModels(List.of("m"), List.of())).isEmpty();
        retried(voyage);

        var stamped = Script.oneDeadConnection();
        var runs = new AtomicInteger();
        new TenantImportStaging(stamped.dataSource()).inTenantTransaction("t1", ctx -> runs.incrementAndGet());
        assertThat(runs).hasValue(1);
        retried(stamped);
    }
}
