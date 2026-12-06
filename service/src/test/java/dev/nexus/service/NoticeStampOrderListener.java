// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.jooq.ExecuteContext;
import org.jooq.impl.DefaultExecuteListener;

import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * RDR-264 Step 4 (fix-check: the ExecuteListener seam): numbers each statement of a write transaction and, at the end of
 * each statement that touches {@code nexus.memory} or the {@code nexus.gc_audit} row of an identity purge, reads {@code clock_timestamp()} on the same connection. A notice's
 * {@code created_at} must not be earlier than the last of those instants, and no memory statement may follow the first
 * tuple statement. The statements {@code stampAndRun} sends itself ({@code set_config}) touch neither table and are not
 * counted. Only the thread that built the listener reports, so a sweep in another thread cannot add to it.
 */
final class NoticeStampOrderListener extends DefaultExecuteListener {

    private final Thread owner = Thread.currentThread();
    private final List<String> sql = Collections.synchronizedList(new ArrayList<>());
    private volatile int firstTupleStatement = -1;
    private volatile int lastMemoryStatement = -1;
    private volatile OffsetDateTime lastMemoryEnd;
    private volatile int tupleStatements;

    @Override
    public void executeEnd(ExecuteContext ctx) {
        if (Thread.currentThread() != owner || ctx.sql() == null) {
            return;
        }
        String s = ctx.sql().toLowerCase();
        int n = sql.size();
        sql.add(s);
        if (s.contains("\"nexus\".\"tuples\"") || s.contains("\"nexus\".\"tuple_tenants\"")) {
            tupleStatements++;
            if (firstTupleStatement < 0) {
                firstTupleStatement = n;
            }
        } else if (s.contains("\"nexus\".\"memory\"") || s.contains("\"nexus\".\"gc_audit\"")) {
            lastMemoryStatement = n;
            try (Statement st = ctx.connection().createStatement(); ResultSet rs = st.executeQuery("select clock_timestamp()")) {
                rs.next();
                lastMemoryEnd = rs.getObject(1, OffsetDateTime.class);
            } catch (SQLException e) {
                throw new IllegalStateException(e);
            }
        }
    }

    /** True when at least one memory statement and one tuple statement were seen: a run that saw none proves nothing. */
    boolean sawBoth() {
        return lastMemoryStatement >= 0 && firstTupleStatement >= 0;
    }

    int tupleStatements() {
        return tupleStatements;
    }

    int memoryStatements() {
        return (int) sql.stream().filter(s -> s.contains("\"nexus\".\"memory\"") || s.contains("\"nexus\".\"gc_audit\"")).count();
    }

    /** True when every memory statement ran before the first tuple statement. */
    boolean memoryBeforeTuples() {
        return firstTupleStatement < 0 || lastMemoryStatement < firstTupleStatement;
    }

    /** The instant, on the server clock, at which the last memory statement ended. */
    OffsetDateTime lastMemoryEnd() {
        return lastMemoryEnd;
    }

    List<String> statements() {
        return List.copyOf(sql);
    }
}
