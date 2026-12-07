// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.vectors.PciCatalog.Leaf;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.jooq.impl.SQLDataType;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;

/** The reads of a leaf's counting transaction that {@link PciReconciler} (near its size cap) shares with {@link PciIdBuilds}. */
final class PciLeafCounting {

    /** PciReconciler's logger: the counting transaction moved here from it, and its events keep their category (operators and tests read it). */
    private static final Logger log = LoggerFactory.getLogger(PciReconciler.class);

    private PciLeafCounting() { }

    /**
     * The first statements of every counting transaction: the per-statement timeout, a custom plan, the leaf's tenant,
     * and a read-back of it. False (and logged) when the tenant did not take, and the transaction must do nothing more.
     */
    static boolean begin(DSLContext tx, Leaf leaf, Duration countTimeout, PciReconciler.TenantBinder tenantBinder) {
        String tenant = leaf.tenant();
        // setLocal binds the matching network timeout with the statement timeout (nexus-u9zkn); the pass puts the
        // connection's own, longer one back when the transaction ends.
        PgSession.setLocal(tx, "statement_timeout", Long.toString(countTimeout.toMillis()));
        tx.select(DSL.function("set_config", SQLDataType.VARCHAR, DSL.val("plan_cache_mode"),
            DSL.val("force_custom_plan"), DSL.inline(true))).fetch();
        tenantBinder.bind(tx, tenant);
        String bound = tx.select(DSL.function("current_setting", SQLDataType.VARCHAR, DSL.val("nexus.tenant"),
            DSL.inline(true))).fetchOne(0, String.class);
        if (!tenant.equals(bound)) {
            log.error("event=pci_count_tenant_mismatch leaf={} expected_tenant={} actual_tenant={} "
                + "detail=\"counts under the wrong tenant read other rows or none; the leaf is skipped\"",
                PciReconciler.leafId(leaf), tenant, bound);
            return false;
        }
        return true;
    }

    /**
     * Rows of {@code collection} on the leaf's (model, tenant) key, stopped at {@code cap + 1}, for a caller that holds the registry row: once
     * {@code gate3} holds, the rows are read by {@code collectionId} itself, with no label to resolve (RDR-229 P4.0 stage B, nexus-p2m1x.34). A null id
     * is no collection and counts zero, never a fall back to the name. Before the gate holds, the name path ({@link Gate3#never()}): the chunk rows' own name
     * column, since no row is stamped yet.
     *
     * <p>The probe's explicit {@code tenant_id} predicate is REQUIRED for correctness: the admin role reads every tenant's chunks
     * ({@code chunks_gate_probe_owner_read}, vectors-029), so without it a same-named collection of another tenant would be added to the count and a
     * leaf would build an index its own rows do not warrant. The statement keeps the probe's shape ({@link PgVectorRepository#probeSelectedRowsQuery}):
     * the model and the tenant on the leaf, the collection key, {@code LIMIT cap + 1} under a count.
     */
    static int count(DSLContext tx, int dim, String collection, Long collectionId, String model, String tenant, int cap, Gate3 gate3) {
        if (!gate3.holds()) {
            return countByName(tx, dim, collection, model, tenant, cap);
        }
        if (collectionId == null) {
            return 0;
        }
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        Integer n = tx.selectCount()
            .from(tx.selectOne()
                .from(ch.table())
                .where(ch.embeddingModel().eq(model))
                .and(ch.tenantId().eq(tenant))
                .and(ch.collectionId().eq(collectionId))
                .limit(cap + 1)
                .asTable("probe"))
            .fetchOne(0, Integer.class);
        return n == null ? 0 : n;
    }

    /**
     * The name path, the count before gate 3: the chunk rows' own name column, in the probe's statement shape (the model, the tenant, the key,
     * {@code LIMIT cap + 1} under a count; {@link PgVectorRepository#probeSelectedRowsQuery}). It does NOT go through that probe: P4.0 stage B made the
     * probe resolve a name to registry ids, and before the stamp moves run every chunk's {@code collection_id} is NULL, so every collection counted
     * zero and no per-collection index was built until the stamps finished (nexus-p2m1x.34). The probe's other caller, the router, runs behind the
     * boot floor and keeps its id-only read.
     *
     * <p>A deliberate pre-latch name read, listed as such ({@code p35c-java-reader-dispositions.tsv}). It is reached only while
     * {@link Gate3#holds()} is false, and the P4.1 drop of the name column registers only after the gate 3 latch row exists
     * ({@code P41DropConditions}). Were it reached on a post-drop schema anyway, the statement fails with 42703 and the pass skips the leaf
     * ({@code pci_count_failed}, caught in {@link PciReconciler}); it never reads a wrong row.
     */
    private static int countByName(DSLContext tx, int dim, String collection, String model, String tenant, int cap) {
        DimTables.ChunkTable ch = DimTables.CHUNKS.get(dim);
        Integer n = tx.selectCount()
            .from(tx.selectOne()
                .from(ch.table())
                .where(ch.embeddingModel().eq(model))
                .and(ch.tenantId().eq(tenant))
                .and(ch.collection().eq(collection))
                .limit(cap + 1)
                .asTable("probe"))
            .fetchOne(0, Integer.class);
        return n == null ? 0 : n;
    }
}
