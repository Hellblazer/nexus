// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.P31CheckReplay;
import dev.nexus.service.PgContainerHelper;
import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.db.CollectionRegistry;
import dev.nexus.service.db.CollectionRow;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.db.PgSession.PciSettings;
import dev.nexus.service.db.TenantScope;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.time.Clock;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.random.RandomGenerator;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the unlatched half of the PCI gate (linda, 2026-12-06; colophon traced the path): a retired collection
 * (a tombstone) whose {@code superseded_by} names the live collection's label and whose {@code superseded_by_id} is NULL (a registry row older than the stamp),
 * beside the live row, on a store whose gate 3 has not latched. The canary's statement resolves its collection through {@code CollectionRegistry.lookup}
 * (the label, then {@code resolveLabel} and {@code notSuperseded}), with no latch before the lookup, so the row it picks decides whether the canary measures the
 * collection that holds the chunks. A tombstone cannot hold the live label itself: the registry's key is (tenant, name), so the tombstone is its own
 * row and names the live label as its successor.
 *
 * <p>The store is {@link PciIdIndexSupport}'s (migrated, the chunk id CHECKs lifted: the unstamped state an upgraded install has; here also the registry's
 * {@code superseded_by_id} CHECK, which would refuse the tombstone). The test asserts: the registry resolves the live label to the live row and reads the
 * tombstone as superseded; the name index builds and the canary measures it and answers GREEN, its statement finding hits of the live collection.
 * The leaf holds the live collection's chunks alone, as {@code PciIdCanaryIntegrationTest}'s does (the planner takes the index there; see
 * {@code Rdr229P40bPciSupport#seedClustered}). No server-log scan: this store is the pre-drop schema, where no column is missing. On the stage B base
 * it passes: it is a guard for the registry read the canary depends on, not a red.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P40StageBPciCanaryTombstoneIntegrationTest extends PciIdIndexSupport {

    @Test
    void theCanaryPicksTheLiveRowBesideATombstoneOfTheSameLabelWhoseSupersededByIdIsNull() throws Exception {
        PgSession.overrideSearchExactMaxRowsForTests(100);
        asSuperuser(su -> {
            P31CheckReplay.lift(su, P31CheckReplay.COLLECTIONS_SUPERSEDED);
            return null;
        });
        String tenant = newTenant("tomb");
        String coll = name("tomb");
        asSuperuser(su -> {
            PgContainerHelper.insertCollection(su, tenant, coll, M384);
            Rdr229P40bPciSupport.seedClustered(su, tenant, coll, null, Rdr229P40bPciSupport.ROWS);
            return null;
        });
        long liveId = stamp(tenant, coll);
        // the tombstone: its own registry row (the leaf holds the live collection's chunks alone, as PciIdCanaryIntegrationTest's does), superseded_by naming the live label and superseded_by_id NULL (a row older than the stamp)
        String old = name("tomb-old");
        asSuperuser(su -> {
            PgContainerHelper.insertCollection(su, tenant, old, M384);
            return null;
        });
        long tombId = stamp(tenant, old);
        asSuperuser(su -> su.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY, coll)
            .setNull(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(old)).execute());
        assertThat(tombId).as("setup: the tombstone has an id of its own").isNotEqualTo(liveId);
        try (var su = pg.createConnection("")) {
            su.setAutoCommit(true);
            for (String table : List.of("chunks", "catalog_documents", "catalog_document_chunks", "catalog_collections")) {
                PgContainerHelper.analyzeTable(su, DSL.table(DSL.name("nexus", table)));
            }
        }
        List<String> failures = new ArrayList<>();

        // the registry's answer for the label
        var scope = new TenantScope(svcDs);
        CollectionRegistry.evict(tenant, coll);
        CollectionRow row = CollectionRegistry.lookup(scope, tenant, coll);
        if (!row.supersededBy().isEmpty() || row.collectionId() != liveId) {
            failures.add("the registry resolves " + coll + " to id " + row.collectionId() + " superseded_by '" + row.supersededBy() + "', not the live row " + liveId);
        }
        CollectionRow oldRow = CollectionRegistry.lookup(scope, tenant, old);
        if (!coll.equals(oldRow.supersededBy()) || oldRow.collectionId() != tombId) {
            failures.add("the registry reads the tombstone " + old + " as id " + oldRow.collectionId() + " superseded_by '" + oldRow.supersededBy() + "', not " + tombId + " -> " + coll);
        }

        // the reconciler and the canary, unlatched: the name index builds and is measured
        PciSettings s = settings(16);
        PciIndexSweep sweep = PciIndexSweep.create(svcDs, s);
        Embedder none = texts -> List.of();
        PgVectorRepository repo = new PgVectorRepository(scope, none, none, sweep,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()));
        Gate3 unlatched = () -> false;
        var runner = new PciCanary((t, c) -> Rdr229P40bPciSupport.ring(), repo.canaryStatements(unlatched));
        var builder = new PciBuilderSession(pg.getJdbcUrl(), ADMIN_ROLE, ADMIN_PASS, NONCE, s);
        var reconciler = new PciReconciler(catalog::read, builder, sweep, s, Clock.systemUTC(), PciReconciler.SET_LOCAL_TENANT,
            PciReconciler.COUNT_TIMEOUT, Duration.ofSeconds(60), RandomGenerator.getDefault(), leafTenants -> 0, new PciCanarySchedule(runner));
        reconciler.idBuildGate(() -> false);
        reconciler.retireNameIndexesWhen(() -> false);
        reconciler.idReadersPresent(() -> true);
        String nameIndex = PciCatalog.indexName(M384, tenant, coll);
        for (int pass = 0; pass < 3 && !reconciler.canaryResults().containsKey(nameIndex); pass++) {
            try {
                reconciler.reconcileOnce();
                sweep.refresh();
            } catch (RuntimeException e) {
                failures.add("reconciler pass " + pass + " threw " + e);
            }
        }
        if (!validNameIndexed(tenant).contains(coll)) {
            failures.add("the name index of " + coll + " was not built beside the tombstone");
        }
        reconciler.canaryResults().forEach((index, r) -> {
            if (r.state() == PciCanary.State.RED) {
                failures.add("the canary is RED on " + index + " (target " + r.target().collection() + "): " + PciCanary.line(r));
            }
        });
        PciCanary.Result result = reconciler.canaryResults().get(nameIndex);
        if (result == null) {
            failures.add("the canary never measured " + nameIndex + " (results " + reconciler.canaryResults().keySet() + ")");
        } else {
            if (result.state() != PciCanary.State.GREEN) {
                failures.add("the canary is not GREEN: " + PciCanary.line(result) + " :: " + Rdr229P40bPciSupport.diagnose(repo.canaryStatements(unlatched), result.target())
                    + " :: indexes " + indexesNow());
            }
            PciCanary.Leg leg = repo.canaryStatements(unlatched).hnsw(result.target(), Rdr229P40bPciSupport.query(0), 10, false);
            if (leg.hits().isEmpty()) {
                failures.add("the canary's statement found no hit in " + coll + ": it did not read the live collection's chunks");
            }
        }
        System.err.printf("p40b_pci_tombstone failures=%d canary=%s%n", failures.size(), result == null ? "none" : PciCanary.line(result));
        assertThat(failures).as("the canary beside a tombstone of the same label").isEmpty();
    }

    private String indexesNow() {
        try (var su = pg.createConnection("")) {
            return Rdr229P40bPciSupport.leafIndexes(su);
        } catch (Exception e) {
            return "no connection: " + e;
        }
    }
}
