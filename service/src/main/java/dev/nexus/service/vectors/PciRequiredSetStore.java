// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.Record;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.sql.Savepoint;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/**
 * RDR-270 (nexus-w47y6.14): the catalog row of {@link LeafRequiredSet}, one per partition leaf in {@code nexus.pci_leaf_required_set}
 * (vectors-098). A reconciler pass writes it at its end ({@link #publish}); the sweep's read half reads every row with the index catalog
 * ({@link #read}, called by {@link PciCatalog#read()}), so the set reaches every engine and survives a restart.
 *
 * <p>The table is global, with no row-level security (see the changeset header), so {@code read} needs no tenant stamp. It is a small table,
 * one row per leaf. The two statements here are the only ones that name it.
 */
final class PciRequiredSetStore {

    private PciRequiredSetStore() { }

    private static final Logger log = LoggerFactory.getLogger(PciRequiredSetStore.class);

    private static final Table<?> T = DSL.table(DSL.name("nexus", "pci_leaf_required_set"));
    private static final Field<String> MODEL = DSL.field(DSL.name("embedding_model"), String.class);
    private static final Field<String> TENANT = DSL.field(DSL.name("tenant_id"), String.class);
    private static final Field<Long[]> IDS = DSL.field(DSL.name("required_ids"), SQLDataType.BIGINT.getArrayDataType());
    private static final Field<Integer> QUALIFYING = DSL.field(DSL.name("qualifying_count"), Integer.class);
    private static final Field<Integer> CAP = DSL.field(DSL.name("cap"), Integer.class);
    private static final Field<OffsetDateTime> AT = DSL.field(DSL.name("computed_at"), OffsetDateTime.class);

    /**
     * Every leaf's row, by {@link PciCatalog#leafKey}, or {@code null} when the read failed (a missing table, a statement bound cut): the
     * caller keeps what it last knew rather than read "no row anywhere" ({@code PciIndexSweep#refresh}). The statement runs under a
     * savepoint, so a failure rolls back to it and leaves the caller's transaction, which has just read the index catalog, alive and
     * committable; no reliance on the driver's silent commit of an aborted transaction.
     */
    static Map<String, LeafRequiredSet> read(DSLContext ctx) {
        try {
            return ctx.connectionResult(conn -> {
                Savepoint sp = conn.setSavepoint();
                try {
                    Map<String, LeafRequiredSet> out = fetchAll(ctx);
                    conn.releaseSavepoint(sp);
                    return out;
                } catch (RuntimeException e) {
                    conn.rollback(sp);
                    throw e;
                }
            });
        } catch (RuntimeException e) {
            log.warn("event=pci_required_set_read_failed cause=\"{}\" detail=\"the previous required sets stand until a read succeeds or they pass their age bound\"",
                e.getMessage());
            return null;
        }
    }

    private static Map<String, LeafRequiredSet> fetchAll(DSLContext ctx) {
        Map<String, LeafRequiredSet> out = new HashMap<>();
        for (Record r : ctx.select(MODEL, TENANT, IDS, QUALIFYING, CAP, AT).from(T).fetch()) {
            Long[] ids = r.get(IDS);
            Set<Long> set = new HashSet<>();
            if (ids != null) {
                for (Long id : ids) {
                    if (id != null) {
                        set.add(id);
                    }
                }
            }
            out.put(PciCatalog.leafKey(r.get(MODEL), r.get(TENANT)),
                new LeafRequiredSet(set, r.get(QUALIFYING), r.get(CAP), r.get(AT).toInstant()));
        }
        return out;
    }

    /**
     * The pass's publication (nexus-w47y6.9): every leaf the pass reconciled, in ONE transaction on the pass's admin connection, stamped
     * {@code now}. Called when the pass ran to its end, after the last build, so a collection building in the pass is an outside-set arm and
     * the gate shuts only over a candidate whose build failed, is backed off or won no slot. A pass that did not run to its end publishes
     * nothing and the older rows age out; a leaf the pass skipped, or whose computed set is empty, gets no new row either, and its older
     * row ages out the same way ({@code 3 * period + readBound}), because this only upserts; a failed write is logged and never fails the
     * pass.
     *
     * @return true when the rows were written, so the caller refreshes the read half that serves them; false when nothing was written
     */
    static boolean publishPass(PciBuilderSession.Pass pass, Map<PciCatalog.Leaf, LeafRequiredSet> sets, Instant now) {
        if (sets.isEmpty() || !pass.live()) {
            return false;
        }
        try {
            pass.transaction(tx -> {
                sets.forEach((leaf, set) -> publish(tx, leaf.model(), leaf.tenant(),
                    new LeafRequiredSet(set.collectionIds(), set.qualifyingCount(), set.cap(), now)));
                return null;
            });
            log.info("event=pci_required_set_published leaves={}", sets.size());
            return true;
        } catch (RuntimeException e) {
            log.warn("event=pci_required_set_publish_failed leaves={} cause=\"{}\"", sets.size(), e.getMessage());
            return false;
        }
    }

    /** Replace one leaf's row. The caller owns the transaction. */
    static void publish(DSLContext tx, String model, String tenant, LeafRequiredSet set) {
        OffsetDateTime at = set.computedAt().atOffset(ZoneOffset.UTC);
        Long[] ids = set.collectionIds().stream().sorted().toArray(Long[]::new);
        tx.insertInto(T).columns(MODEL, TENANT, IDS, QUALIFYING, CAP, AT)
            .values(model, tenant, ids, set.qualifyingCount(), set.cap(), at)
            .onConflict(MODEL, TENANT).doUpdate()
            .set(IDS, ids).set(QUALIFYING, set.qualifyingCount()).set(CAP, set.cap()).set(AT, at)
            .execute();
    }
}
