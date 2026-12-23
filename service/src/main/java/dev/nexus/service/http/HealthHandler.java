package dev.nexus.service.http;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.LostConnectionRetry;
import dev.nexus.service.db.TenantScope;
import org.jooq.SQLDialect;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.sql.DataSource;
import java.io.IOException;
import java.sql.Connection;
import java.sql.SQLException;

/**
 * GET /health — readiness: a {@code SELECT 1} probe of the database, answering 503 when it fails.
 * Liveness, which needs no database, is {@code GET /livez} ({@link LivezHandler}). No authentication required.
 *
 * Returns 200 {"status":"ok","db":"up"} on success,
 *         503 {"status":"error","db":"down","detail":"..."} on DB failure.
 */
public final class HealthHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(HealthHandler.class);

    private final DataSource dataSource;

    public HealthHandler(DataSource dataSource) {
        this.dataSource = dataSource;
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        if (!"GET".equalsIgnoreCase(exchange.getRequestMethod())) {
            HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}");
            return;
        }
        try {
            checkDb();
            HttpUtil.send(exchange, 200, "{\"status\":\"ok\",\"db\":\"up\"}");
        } catch (Exception e) {
            log.warn("event=health_db_down error={}", e.getMessage());
            String body = "{\"status\":\"error\",\"db\":\"down\",\"detail\":" +
                          HttpUtil.jsonString(e.getMessage()) + "}";
            HttpUtil.send(exchange, 503, body);
        }
    }

    /** A dead pooled connection is replaced, not reported: the probe is about the database (nexus-lyfv5). */
    private void checkDb() {
        LostConnectionRetry.repeatable(dataSource, "health_probe", () -> {
            try (Connection conn = dataSource.getConnection()) {
                Integer one = DSL.using(conn, SQLDialect.POSTGRES)
                                 .select(DSL.one())
                                 .fetchOne(0, Integer.class);
                if (one == null) {
                    throw new IllegalStateException("SELECT 1 returned no rows");
                }
                return one;
            } catch (SQLException e) {
                throw new DataAccessException(e.getMessage(), e);
            }
        });
    }
}
