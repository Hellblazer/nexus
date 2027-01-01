// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.SQLDialect;
import org.jooq.impl.DSL;

import javax.sql.DataSource;
import java.lang.reflect.InvocationHandler;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Predicate;

/**
 * A pool wrapper that makes a statement run past its bound for real. Just before a statement whose SQL satisfies
 * {@link #slowWhen} executes, it runs {@code pg_sleep(sleepsMs[n])} on the statement's own connection and transaction,
 * so the {@code statement_timeout} the engine set cancels it in PostgreSQL (57014); {@code n} counts the matching
 * executions since {@link #reset()}, and one past the end of {@link #sleepsMs} does not sleep. It also records every
 * {@code statement_timeout} value the engine set, in order. {@link #failWith}, when set, fails the matching statement
 * instead of sleeping. {@link #onMatched}, when set, is shown the connection of each matching statement just before it
 * runs, so a test can read the settings it runs under.
 */
final class SlowStatementDataSource {
    volatile Predicate<String> slowWhen = null;
    volatile long[] sleepsMs = new long[0];
    volatile java.util.function.Supplier<? extends Exception> failWith = null;
    volatile java.util.function.Consumer<Connection> onMatched = null;
    final AtomicInteger matched = new AtomicInteger();
    final List<Integer> statementTimeouts = new CopyOnWriteArrayList<>();

    private final DataSource delegate;
    private final DataSource proxy;

    SlowStatementDataSource(DataSource delegate) {
        this.delegate = delegate;
        this.proxy = (DataSource) Proxy.newProxyInstance(
            DataSource.class.getClassLoader(), new Class<?>[] {DataSource.class}, this::onDataSource);
    }

    DataSource dataSource() {
        return proxy;
    }

    void reset() {
        slowWhen = null;
        sleepsMs = new long[0];
        failWith = null;
        onMatched = null;
        matched.set(0);
        statementTimeouts.clear();
    }

    private Object onDataSource(Object p, java.lang.reflect.Method m, Object[] args) throws Throwable {
        Object out = invoke(delegate, m, args);
        if (!m.getName().equals("getConnection")) {
            return out;
        }
        Connection real = (Connection) out;
        InvocationHandler h = (px, cm, cargs) -> {
            Object r = invoke(real, cm, cargs);
            if (cm.getName().equals("prepareStatement") && cargs != null && cargs.length > 0
                    && cargs[0] instanceof String sql) {
                return spy((PreparedStatement) r, sql);
            }
            return r;
        };
        return Proxy.newProxyInstance(Connection.class.getClassLoader(), new Class<?>[] {Connection.class}, h);
    }

    private PreparedStatement spy(PreparedStatement real, String sql) {
        Map<Integer, Object> bound = new HashMap<>();
        InvocationHandler h = (p, m, a) -> {
            String name = m.getName();
            if ((name.equals("setString") || name.equals("setObject")) && a != null && a.length >= 2
                    && a[0] instanceof Integer idx) {
                bound.put(idx, a[1]);
            }
            if (name.startsWith("execute")) {
                if (sql.contains("set_config")) {
                    for (var e : bound.entrySet()) {
                        if ("statement_timeout".equals(String.valueOf(e.getValue()))
                                && bound.get(e.getKey() + 1) != null) {
                            statementTimeouts.add(Integer.parseInt(String.valueOf(bound.get(e.getKey() + 1))));
                        }
                    }
                }
                var when = slowWhen;
                if (when != null && when.test(sql)) {
                    int n = matched.getAndIncrement();
                    var seen = onMatched;
                    if (seen != null) {
                        seen.accept(real.getConnection());
                    }
                    var fail = failWith;
                    if (fail != null) {
                        throw fail.get();
                    }
                    long[] sleeps = sleepsMs;
                    if (n < sleeps.length) {
                        DSL.using(real.getConnection(), SQLDialect.POSTGRES)
                           .select(DSL.function("pg_sleep", Object.class, DSL.inline(sleeps[n] / 1000.0)))
                           .fetch();
                    }
                }
            }
            return invoke(real, m, a);
        };
        return (PreparedStatement) Proxy.newProxyInstance(
            PreparedStatement.class.getClassLoader(), new Class<?>[] {PreparedStatement.class}, h);
    }

    private static Object invoke(Object target, java.lang.reflect.Method m, Object[] args) throws Throwable {
        try {
            return m.invoke(target, args);
        } catch (InvocationTargetException e) {
            throw e.getCause();
        }
    }
}
