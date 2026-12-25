// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.nexus.service.PgContainerHelper;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import javax.sql.DataSource;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.SQLException;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.concurrent.atomic.AtomicReference;

import static dev.nexus.service.db.ScriptedConnections.defaultValue;
import static dev.nexus.service.db.ScriptedConnections.proxy;
import static dev.nexus.service.db.ScriptedConnections.statesIn;
import static dev.nexus.service.jooq.nexus.Tables.SESSION_TOKENS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.catchThrowable;

/**
 * nexus-lyfv5: a session-token mint whose commit is not acknowledged must not be run again. The server has applied
 * it, so another caller may have closed or re-minted the session before a second attempt: replaying would bring the
 * closed session back, or replace the newer token with the older one.
 *
 * <p>Real Postgres. The mint's INSERT runs and commits, the intervening call runs, and only then does the minting
 * connection report that it was lost.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class SessionMintReplayTest {

    private static final Clock CLOCK = Clock.fixed(Instant.parse("2026-01-01T00:00:00Z"), ZoneOffset.UTC);
    private static final String TENANT = "replay-tenant";
    private static final long TTL = 3_600;

    private PostgreSQLContainer<?> pg;
    private HikariDataSource ds;
    private TokenStore other;

    @BeforeAll
    void start() throws Exception {
        pg = PgContainerHelper.start();
        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }
        var cfg = new HikariConfig();
        cfg.setJdbcUrl(pg.getJdbcUrl());
        cfg.setUsername(PgContainerHelper.SVC_USERNAME);
        cfg.setPassword(PgContainerHelper.SVC_PASSWORD);
        cfg.setMaximumPoolSize(4);
        cfg.setAutoCommit(true);
        ds = new HikariDataSource(cfg);
        other = new TokenStore(ds, CLOCK);
    }

    @AfterAll
    void stop() {
        if (ds != null) ds.close();
        if (pg != null) pg.stop();
    }

    @Test
    void aSessionClosedWhileTheMintWasUnacknowledgedStaysClosed() {
        var closed = new AtomicReference<Integer>();
        var fault = new LostAcknowledgement(ds, () -> closed.set(other.closeSession(TENANT, "closed-session")));

        Throwable failure = catchThrowable(() ->
            new TokenStore(fault.dataSource(), CLOCK).issueSessionToken(TENANT, "closed-session", TTL));

        assertThat(closed).as("the close ran between the commit and the loss, and deleted the minted row")
            .hasValue(1);
        assertThat(rows("closed-session")).as("the closed session is not recreated").isZero();
        assertThat(statesIn(failure)).as("the caller is told the outcome is unknown").contains("08006");
    }

    @Test
    void aTokenMintedWhileTheFirstMintWasUnacknowledgedStaysLive() {
        var newer = new AtomicReference<TokenStore.IssuedToken>();
        var fault = new LostAcknowledgement(ds,
            () -> newer.set(other.issueSessionToken(TENANT, "reminted-session", TTL)));

        Throwable failure = catchThrowable(() ->
            new TokenStore(fault.dataSource(), CLOCK).issueSessionToken(TENANT, "reminted-session", TTL));

        assertThat(newer.get()).as("the second mint ran between the commit and the loss").isNotNull();
        assertThat(other.resolveSession(newer.get().tokenHash())).as("the newer token still resolves").isPresent();
        assertThat(rows("reminted-session")).isEqualTo(1);
        assertThat(statesIn(failure)).contains("08006");
    }

    private int rows(String sessionId) {
        return DSL.using(ds, SQLDialect.POSTGRES).fetchCount(SESSION_TOKENS,
            SESSION_TOKENS.TENANT_ID.eq(TENANT).and(SESSION_TOKENS.SESSION_ID.eq(sessionId)));
    }

    /**
     * Real connections, except that the first {@code session_tokens} INSERT is applied, {@code meanwhile} runs, and
     * the INSERT then fails as a connection lost before the server's answer arrived. Every later statement is real.
     */
    private static final class LostAcknowledgement {
        private final DataSource real;
        private final Runnable meanwhile;
        private boolean fired;

        LostAcknowledgement(DataSource real, Runnable meanwhile) {
            this.real = real;
            this.meanwhile = meanwhile;
        }

        DataSource dataSource() {
            return (DataSource) proxy(DataSource.class, (proxy, method, args) ->
                method.getName().equals("getConnection") ? connection(real.getConnection())
                    : defaultValue(method.getReturnType()));
        }

        private Object connection(Connection conn) {
            return proxy(Connection.class, (proxy, method, args) -> {
                Object result = invoke(conn, method, args);
                return method.getName().equals("prepareStatement")
                    ? statement((PreparedStatement) result, (String) args[0]) : result;
            });
        }

        private Object statement(PreparedStatement statement, String sql) {
            boolean mint = sql.startsWith("insert into") && sql.contains("session_tokens");
            return proxy(PreparedStatement.class, (proxy, method, args) -> {
                Object result = invoke(statement, method, args);
                if (mint && !fired && method.getName().startsWith("execute")) {
                    fired = true;
                    meanwhile.run();
                    throw new SQLException("scripted: the connection was lost before the acknowledgement", "08006");
                }
                return result;
            });
        }

        private static Object invoke(Object target, Method method, Object[] args) throws Throwable {
            try {
                return method.invoke(target, args);
            } catch (InvocationTargetException e) {
                throw e.getCause();
            }
        }
    }
}
