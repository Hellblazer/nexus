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
 * {@code superseded_by_id} CHECK, which would refuse the tombstone). The tombstone (the old model's collection, as a re-embed leaves it) holds 250 chunks of its own in its own model's leaf, over the build threshold. The test asserts:
 * <ul>
 * <li>the registry resolves the live label to the live row;</li>
 * <li>the OLD label (the tombstone's own name) reads as superseded and not live, through {@code CollectionRegistry.lookup}; {@code CollectionSelector.of} is
 * the name path unlatched and, latched, names the tombstone's own id and never the live one;</li>
 * <li>the reconciler builds the live collection's name index and no index for the tombstone, and the canary measures the live index (it measured, as {@link Rdr229P40bPciSupport#canaryFailures} defines; hits in the live
 * collection) and never the tombstone's. A predicate that read the tombstone as live would build and measure it.</li>
 * </ul>
 * The live collection's rows were rewritten once by the stamp, as an upgraded install's are, and its leaf holds no other collection, which is what lets
 * the planner take the index (see {@code Rdr229P40bPciSupport#seedClustered}; with a second collection in the leaf the planner took the leaf's own index). No server-log scan: this store is the pre-drop schema, where no column is missing. On the stage B base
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
        // the tombstone is the re-embed's source: the old model's collection, superseded by the live one, with chunks of its own in its own model's leaf
        String oldModel = "bge-base-en-v15-768";
        String old = "knowledge__pciid-tomb-old__" + oldModel + "__v1";
        asSuperuser(su -> {
            PgContainerHelper.insertCollection(su, tenant, old, oldModel);
            // more chunks than the build threshold (B), so a reconciler that took it for live would build its index and the canary would measure it
            Rdr229P40bPciSupport.seedPlain768(su, tenant, old, oldModel, 250);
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

        // the tombstone's own label (the OLD one): superseded, never live; the selector, unlatched, is the name path and, latched, names the tombstone's own id
        if (oldRow.supersededBy().isEmpty() || oldRow.collectionId() == liveId) {
            failures.add("the tombstone " + old + " reads as live (superseded_by '" + oldRow.supersededBy() + "', id " + oldRow.collectionId() + ")");
        }
        var byName = CollectionSelector.of(() -> false, scope, tenant, old);
        if (byName.byId() || !byName.names().equals(List.of(old))) {
            failures.add("the unlatched selector of " + old + " is not the name path: byId " + byName.byId() + " names " + byName.names());
        }
        var byId = CollectionSelector.of(() -> true, scope, tenant, old);
        if (!byId.ids().equals(List.of(tombId))) {
            failures.add("the latched selector of " + old + " resolves to " + byId.ids() + ", not the tombstone's own id " + tombId);
        }
        if (CollectionRegistry.lookup(scope, tenant, coll).collectionId() != liveId) {
            failures.add("looking up the old label's successor " + coll + " no longer reaches the live row");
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
            if (index.equals(nameIndex)) {
                return;   // the live index's run is judged once below, with its diagnosis
            }
            failures.addAll(Rdr229P40bPciSupport.canaryFailures("canary on " + index + " (target " + r.target().collection() + ")", r));
        });
        String oldIndex = PciCatalog.indexName(oldModel, tenant, old);
        boolean oldIndexed = catalog.read().leaves().stream().filter(l -> tenant.equals(l.tenant()))
            .flatMap(l -> l.indexes().stream()).anyMatch(i -> old.equals(i.collection()));
        if (oldIndexed) {
            failures.add("an index was built for the tombstone " + old + ": the reconciler took the superseded collection for live");
        }
        if (reconciler.canaryResults().containsKey(oldIndex)) {
            failures.add("the canary measured the tombstone's index " + oldIndex + ": it took the superseded collection for a live target");
        }
        PciCanary.Result result = reconciler.canaryResults().get(nameIndex);
        if (result == null) {
            failures.add("the canary never measured " + nameIndex + " (results " + reconciler.canaryResults().keySet() + ")");
        } else {
            List<String> canaryFailures = Rdr229P40bPciSupport.afterBuildCanaryFailures("canary on " + nameIndex, result);
            if (!canaryFailures.isEmpty()) {
                failures.addAll(canaryFailures);
                failures.add("canary diagnosis :: " + Rdr229P40bPciSupport.diagnose(repo.canaryStatements(unlatched), result.target()) + " :: indexes " + indexesNow());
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
