// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.jooq.DSLContext;

import java.time.OffsetDateTime;
import java.util.List;
import java.util.Set;
import java.util.function.Supplier;

/**
 * RDR-264 Step 4: the engine's write notices for the T2 projects {@code threads} and {@code asks}. STUB of the red
 * commit: the API the tests are written against; it posts nothing yet.
 */
public final class MemoryNotices {

    /** What a notice says about a title. */
    public enum Op { UPSERT, DELETE, RECONCILE }

    /** One change a write made: {@code title} and {@code ts} are null for {@link Op#RECONCILE}. */
    public record Change(String project, String title, Op op, OffsetDateTime ts) {
    }

    /** A test seam, a no-op in production. */
    public interface Probe {
        /** Runs inside the savepoint, just before a notice insert; whatever it throws is handled as the insert's failure. */
        default void beforeInsert(DSLContext ctx, Change change) {
        }

        /** Runs after a subspace's first cap refusal, before its reconcile notice. */
        default void afterCapRefusal(String subspace) {
        }

        /** Runs when {@link #signal} wakes a subspace. */
        default void onSignal(String tenant, String subspace) {
        }
    }

    /** At most this many upsert and delete notices go to one subspace in one transaction. */
    public static final int WRITE_LIMIT = 500;

    public MemoryNotices(Supplier<TupleRepository> tuples) {
        this(tuples, new Probe() { });
    }

    public MemoryNotices(Supplier<TupleRepository> tuples, Probe probe) {
    }

    /** No tuple engine: nothing is posted and nothing is signalled. */
    public static MemoryNotices none() {
        return new MemoryNotices(() -> null);
    }

    public Set<String> post(DSLContext ctx, String tenant, List<Change> changes) {
        return Set.of();
    }

    public void signal(String tenant, Set<String> subspaces) {
    }
}
