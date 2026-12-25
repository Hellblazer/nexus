// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.HikariPoolMXBean;

import javax.sql.DataSource;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.IntFunction;

/**
 * nexus-lyfv5 fixtures: scripted JDBC connections, no Postgres. A scripted connection that reports a
 * lost-connection SQLSTATE then behaves as HikariCP's proxy does after it evicts: {@code isClosed} is true and
 * every other transaction call throws. Every query finds no rows.
 */
final class ScriptedConnections {

    private ScriptedConnections() {
    }

    /** One scripted physical connection. */
    static final class Scripted {
        final List<String> calls = new ArrayList<>();
        /** Thrown by the first statement executed on the connection. */
        SQLException atFirstStatement;
        /** Thrown by every statement after the first. */
        SQLException atLaterStatement;
        SQLException atCommit;
        SQLException atBegin;
        /** Thrown by rollback, by the autocommit restore and by close. */
        SQLException atCleanup;
        /** The SQL of every statement executed on this connection, in order. */
        final List<String> statements = new ArrayList<>();
        /** Column values of the one row every query returns; null for no rows. */
        Object[] oneRow;
        /** The string and object parameters bound on this connection, in order. */
        final List<Object> bound = new ArrayList<>();
        int executions;
        private boolean evicted;
        private boolean autoCommit = true;

        static Scripted healthy() {
            return new Scripted();
        }

        static Scripted answering(Object... columns) {
            var s = new Scripted();
            s.oneRow = columns;
            return s;
        }

        /** The first statement answers; every later one is {@code e}. */
        static Scripted failingLaterStatement(SQLException e) {
            var s = new Scripted();
            s.atLaterStatement = e;
            return s;
        }

        static Scripted failingFirstStatement(SQLException e) {
            var s = new Scripted();
            s.atFirstStatement = e;
            return s;
        }

        private void fail(SQLException e) throws SQLException {
            String state = e.getSQLState();
            evicted = state != null && (state.startsWith("08") || state.startsWith("57P"));
            throw e;
        }

        private Object execute(Class<?> returnType, String sql) throws SQLException {
            executions++;
            statements.add(sql);
            SQLException failure = executions == 1 ? atFirstStatement : atLaterStatement;
            if (failure != null) {
                fail(failure);
            }
            return returnType == boolean.class ? Boolean.TRUE : defaultValue(returnType);
        }

        Connection connection() {
            Object noRows = proxy(ResultSet.class, (proxy, method, args) -> defaultValue(method.getReturnType()));
            java.util.function.Function<String, InvocationHandler> statement = prepared -> (proxy, method, args) ->
                switch (method.getName()) {
                    case "execute", "executeQuery", "executeUpdate" ->
                        execute(method.getReturnType(), prepared != null ? prepared : (String) args[0]);
                    case "getResultSet" -> oneRow != null ? row(oneRow)
                        : prepared != null && prepared.startsWith("select exists") ? row(new Object[] {false}) : noRows;
                    case "getUpdateCount" -> -1;
                    case "setString", "setObject" -> {
                        bound.add(args[1]);
                        yield null;
                    }
                    default -> defaultValue(method.getReturnType());
                };
            return (Connection) proxy(Connection.class, (proxy, method, args) -> {
                switch (method.getName()) {
                    case "prepareStatement":
                        return proxy(PreparedStatement.class, statement.apply((String) args[0]));
                    case "createStatement":
                        return proxy(Statement.class, statement.apply(null));
                    case "setReadOnly":
                        calls.add("setReadOnly(" + args[0] + ")");
                        refuseIfEvicted();
                        return null;
                    case "isClosed":
                        return evicted;
                    case "getAutoCommit":
                        return autoCommit;
                    case "close":
                        calls.add("close");
                        if (atCleanup != null) {
                            throw atCleanup;
                        }
                        return null;
                    case "setAutoCommit":
                        calls.add("setAutoCommit(" + args[0] + ")");
                        refuseIfEvicted();
                        if (Boolean.FALSE.equals(args[0]) && atBegin != null) {
                            fail(atBegin);
                        }
                        if (Boolean.TRUE.equals(args[0]) && atCleanup != null) {
                            throw atCleanup;
                        }
                        autoCommit = (Boolean) args[0];
                        return null;
                    case "commit":
                        calls.add("commit");
                        refuseIfEvicted();
                        if (atCommit != null) {
                            fail(atCommit);
                        }
                        return null;
                    case "rollback":
                        calls.add("rollback");
                        refuseIfEvicted();
                        if (atCleanup != null) {
                            throw atCleanup;
                        }
                        return null;
                    default:
                        return defaultValue(method.getReturnType());
                }
            });
        }

        private static Object row(Object[] columns) {
            var read = new AtomicInteger();
            return proxy(ResultSet.class, (proxy, method, args) -> switch (method.getName()) {
                case "next" -> read.getAndIncrement() == 0;
                case "getString", "getObject" -> columns[(int) args[0] - 1];
                case "getInt" -> Integer.parseInt(columns[(int) args[0] - 1].toString());
                case "getLong" -> Long.parseLong(columns[(int) args[0] - 1].toString());
                default -> defaultValue(method.getReturnType());
            });
        }

        private void refuseIfEvicted() throws SQLException {
            if (evicted) {
                throw new SQLException("Connection is closed");
            }
        }
    }

    /** A DataSource that hands out the scripted connections in borrow order. */
    static final class Script {
        final List<Scripted> borrowed = new ArrayList<>();
        private final IntFunction<Scripted> byBorrow;

        Script(IntFunction<Scripted> byBorrow) {
            this.byBorrow = byBorrow;
        }

        /** The first {@code bad.length} borrows return {@code bad}, every later one a healthy connection. */
        static Script of(Scripted... bad) {
            return new Script(n -> n < bad.length ? bad[n] : Scripted.healthy());
        }

        /** One connection whose backend is gone, then healthy ones. */
        static Script oneDeadConnection() {
            return of(Scripted.failingFirstStatement(sqlState("57P01")));
        }

        Connection next() {
            Scripted s = byBorrow.apply(borrowed.size());
            borrowed.add(s);
            return s.connection();
        }

        DataSource dataSource() {
            return (DataSource) proxy(DataSource.class, (proxy, method, args) -> switch (method.getName()) {
                case "getConnection" -> next();
                default -> defaultValue(method.getReturnType());
            });
        }
    }

    /** A HikariDataSource with no pool behind it: scripted connections, and a count of soft evictions. */
    static final class ScriptedHikari extends HikariDataSource {
        private final Script script;
        final AtomicInteger softEvictions = new AtomicInteger();

        ScriptedHikari(Script script) {
            this.script = script;
        }

        @Override
        public Connection getConnection() {
            return script.next();
        }

        @Override
        public HikariPoolMXBean getHikariPoolMXBean() {
            return (HikariPoolMXBean) proxy(HikariPoolMXBean.class, (proxy, method, args) -> {
                if (method.getName().equals("softEvictConnections")) {
                    softEvictions.incrementAndGet();
                }
                return defaultValue(method.getReturnType());
            });
        }
    }

    static Object proxy(Class<?> type, InvocationHandler handler) {
        return Proxy.newProxyInstance(ScriptedConnections.class.getClassLoader(), new Class<?>[] {type}, handler);
    }

    static Object defaultValue(Class<?> type) {
        if (!type.isPrimitive() || type == void.class) return null;
        if (type == boolean.class) return false;
        if (type == float.class) return 0f;
        if (type == double.class) return 0d;
        if (type == long.class) return 0L;
        return 0;
    }

    static SQLException sqlState(String state) {
        return new SQLException("scripted failure " + state, state);
    }

    static List<String> statesIn(Throwable failure) {
        List<String> states = new ArrayList<>();
        for (Throwable t = failure; t != null; t = t.getCause()) {
            if (t instanceof SQLException s && s.getSQLState() != null) {
                states.add(s.getSQLState());
            }
        }
        return states;
    }
}
