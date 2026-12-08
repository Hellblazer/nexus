// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.db.PgSession;
import dev.nexus.service.jooq.binding.Vector;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;

import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.CapturingPlans;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.DIM;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.KS;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.LATCHED;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.MODEL;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.QUERIES;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.SEED;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.SMALL;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.TARGET;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.TARGET_RECALL;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.TENANT;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.dot;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.mean;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.min;
import static dev.nexus.service.vectors.PciPlanAndRecallIntegrationTest.neverSample;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.35): the premises of {@link PciPlanAndRecallIntegrationTest} that changed when plain search became
 * id-only, on that class's fixture (held as a field, so it starts its own container and seed). The search selects collections by
 * registry id, {@code collection_id = ANY(<ids>)}, and a per-collection index is the id-predicate one ({@code WHERE collection_id = <id>}).
 *
 * <p><b>The crowd-out (order 1).</b> The name statement walked the leaf's shared graph with a filter, and the siblings crowded the target
 * out (over 20 runs the leaf-walk worst query stayed at or below 0.79). On this fixture the by-id statement with no valid id index is
 * planned as an exact read of the target's 3000 rows through the leaf's id key ({@code <leaf>_cid_uq}) and a sort, so the crowd-out
 * does not happen here: order 1 asserts recall 1.0 and that plan. Whether a much larger target with no id index would flip to the leaf
 * walk is not measured here; the plan with an id index is pinned at 30,000 rows ({@code PciIdCanaryIntegrationTest}) and 110,000
 * ({@code PciRedRemedyMeasurementTest}).
 *
 * <p><b>Two collections in one statement (order 3).</b> A partial index serves a statement only when the statement's predicate implies
 * the index's: {@code collection_id = ANY('{a,b}')} expands to {@code collection_id = a OR collection_id = b}, which implies neither
 * {@code collection_id = a} nor {@code collection_id = b}. So no per-collection index can serve a search over two collections, at any
 * size; the planner chooses between the leaf's own HNSW index, filtered to both ids, and an exact read. Order 3 reads that plan from
 * EXPLAIN, asserts it names neither id index, and asserts recall against the exact union through whichever plan it is, naming it.
 */
@Tag("integration")
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class PciPlanAndRecallIdOnlyIntegrationTest {

    final PciPlanAndRecallIntegrationTest fx = new PciPlanAndRecallIntegrationTest();

    @BeforeAll
    void startAll() throws Exception {
        fx.startAll();
    }

    @AfterAll
    void stopAll() {
        fx.stopAll();
    }

    @BeforeEach
    void captureCheckLogs() {
        fx.captureCheckLogs();
    }

    @AfterEach
    void releaseCheckLogs() {
        fx.releaseCheckLogs();
    }

    // -- 1. no id index: the crowd-out does not happen on this fixture ------------------------------------------

    @Test
    @Order(1)
    void withNoIdIndex_theByIdStatementReadsTheTargetExactThroughTheIdKey_soTheCrowdOutCannotHappenHere() throws Exception {
        assertThat(fx.sweep.refresh()).isTrue();
        assertThat(fx.sweep.hasValidIdIndex(MODEL, TENANT, fx.targetId))
            .as("no per-collection index yet: the statement has only the leaf to read").isFalse();
        assertThat(fx.indexIsValid(fx.targetIndex)).as("the target's index does not exist yet").isNull();
        assertThat(fx.leafHnswIndex()).as("the leaf's own HNSW index exists: the walk the name statement took").isNotNull();
        String idKey = fx.leaf + "_cid_uq";

        long hnswBefore = PgVectorRepository.routedHnswCount();
        long exactBefore = PgVectorRepository.routedExactCount();
        int mark = fx.checkMessages().size();
        CapturingPlans plans = new CapturingPlans();
        // A set that claims the id index the leaf does not hold: the router sends the arm down HNSW at serving ef and samples
        // every arm, so each plan is the one the serving statement gets with no valid id index.
        PgVectorRepository noIdIndex = fx.claimingRepo(new PciPlanCheck(1, plans));
        List<String> table = new ArrayList<>();
        for (int k : KS) {
            double[] r = fx.recalls(noIdIndex, k);
            table.add(String.format("k=%d mean=%.4f min=%.4f", k, mean(r), min(r)));
            assertThat(min(r)).as("k=%d: an exact read, so every own-topic query is at recall 1.0 (seed %d)", k, SEED).isEqualTo(1.0);
        }
        System.out.println("PCI-NO-ID-INDEX seed=" + SEED + " exact-through-id-key " + String.join(" | ", table));

        assertThat(plans.plans).as("every arm was sampled").hasSize(KS.length * QUERIES).allSatisfy(plan -> assertThat(plan)
            .as("the target's rows are read through the id key and sorted").contains("Index Scan using " + idKey));
        assertThat(fx.checkMessages().subList(mark, fx.checkMessages().size())).anySatisfy(m -> assertThat(m)
            .contains("event=pci_plan_check").contains("used=false").contains("index=" + fx.targetIndex).contains(idKey));
        assertThat(PgVectorRepository.routedHnswCount() - hnswBefore)
            .as("the router sent every arm down HNSW: the exact read is the planner's choice, not an exact route")
            .isEqualTo((long) KS.length * QUERIES);
        assertThat(PgVectorRepository.routedExactCount() - exactBefore).isZero();
    }

    // -- 2. an id index under a name that is not the builder's ---------------------------------------------------

    /**
     * Retired: the name family's "an index under another hash is matched by the name the set holds" has no id counterpart, because no
     * production path makes an id-predicate index under a name other than {@link PciCatalog#indexNameById}. The one creator is
     * {@code PciBuilderSession.Pass.build}: it names an id build {@code indexNameById(model, tenant, id)} and refuses a name
     * {@code isBuilderName} rejects; REINDEX and the remedy's rebuild keep the index's name; {@code indexNameById} hashes only the model,
     * the tenant, a domain tag and the id, with no configuration hash, unchanged since RDR-229 P3.4 (b3798288fe); no changelog creates an
     * id-predicate {@code pci_} index; a REINDEX leftover is read by {@code leftoverCollectionId}. So {@code PciCatalog.idOfBuilderIndex}
     * leaves any other name unparsed by design: this test pins that an operator's odd-named id index is not attributed and not routed
     * to, and search still returns rows.
     */
    @Test
    @Order(2)
    void anIdIndexUnderANonBuilderName_staysUnparsed_andIsNotRouted() throws Exception {
        String odd = "pci_" + "0".repeat(24);
        assertThat(odd).isNotEqualTo(fx.smallIndex);
        fx.buildIndexNamed(odd, fx.smallId);
        try {
            assertThat(fx.sweep.refresh()).isTrue();
            assertThat(fx.indexIsValid(odd)).as("the odd-named index is built and valid").isTrue();
            assertThat(fx.sweep.hasValidIdIndex(MODEL, TENANT, fx.smallId)).as("not the builder's name: not attributed to the id").isFalse();
            assertThat(fx.sweep.validIdIndex(MODEL, TENANT, fx.smallId)).isEmpty();
            assertThat(fx.search(fx.realRepo(neverSample()), SMALL, 0, 40)).as("no index routed: the widest walk still returns rows").hasSize(40);
        } finally {
            fx.dropIfExists(odd);
            assertThat(fx.sweep.refresh()).isTrue();
        }
    }

    // -- 3. two collections in one by-id statement ---------------------------------------------------------------

    /** The plan of the two-collection statement as the repository builds it, under the serving settings of its HNSW route. */
    private String twoCollectionPlan(float[] query, int k) {
        return fx.scope.withTenant(TENANT, gucs -> {
            gucs.set("hnsw.iterative_scan", "relaxed_order");
            PgSession.setHnswEfSearch(gucs, k);
            PgSession.setHnswScanBudget(gucs);
            PgSession.setSearchPlanCacheMode(gucs);
        }, ctx -> {
            CollectionSelector sel = CollectionSelector.ofIds(ctx, TENANT, List.of(TARGET, SMALL));
            var fn = SearchFunctions.plainSearchFn(DIM, Vector.of(query), sel, PgVectorRepository.planWhere(null), k, MODEL, TENANT);
            return ctx.explain(ctx.selectFrom(fn)).plan();
        });
    }

    /**
     * Critique S2 (nexus-p2m1x.35): a search over two collections is one by-id statement, {@code collection_id = ANY(a, b)}. With both
     * collections id-indexed, no per-collection index serves it (see the class javadoc: the predicate does not imply either index's), so
     * the plan names neither; its recall at k=40 against the exact top 40 of the union must still meet the target, through whichever
     * plan the planner chose, and the assertion names that plan.
     */
    @Test
    @Order(3)
    void twoCollectionsInOneByIdStatement_planNeitherIdIndex_andKeepTheirRecall_againstTheExactUnion() throws Exception {
        fx.ensureTargetIndex();
        fx.buildIndex(SMALL);
        try {
            assertThat(fx.sweep.refresh()).isTrue();
            assertThat(fx.sweep.hasValidIdIndex(MODEL, TENANT, fx.smallId)).as("both collections id-indexed").isTrue();
            int k = 40;
            String plan = twoCollectionPlan(fx.queries.get(0), k);
            System.out.println("PCI-TWO-COLLECTIONS plan:\n" + plan);
            assertThat(plan).as("collection_id = ANY(a, b) implies neither partial index's predicate")
                .doesNotContain(fx.targetIndex).doesNotContain(fx.smallIndex);
            String leafHnsw = fx.leafHnswIndex();
            String chosen = plan.contains(leafHnsw) ? "the leaf's own HNSW walk (" + leafHnsw + "), filtered to both ids"
                : plan.contains(fx.leaf + "_cid_uq") ? "an exact read through the id key (" + fx.leaf + "_cid_uq) and a sort"
                : plan.contains("Seq Scan on " + fx.leaf) ? "an exact read: a sequential scan of the leaf (" + fx.leaf + ") and a sort"
                : "another plan, see PCI-TWO-COLLECTIONS plan";

            Map<String, float[]> union = new LinkedHashMap<>(fx.targetVectors);
            union.putAll(fx.smallVectors);
            PgVectorRepository repo = fx.realRepo(neverSample());
            double[] r = new double[QUERIES];
            for (int i = 0; i < QUERIES; i++) {
                float[] q = fx.queries.get(i);
                Set<String> got = repo.searchWithTokens(TENANT, "q" + i, List.of(TARGET, SMALL), k, null, false).value().stream()
                    .map(row -> (String) row.get("id")).collect(Collectors.toSet());
                Set<String> exact = union.entrySet().stream()
                    .sorted((a, b) -> Double.compare(1 - dot(a.getValue(), q), 1 - dot(b.getValue(), q)))
                    .limit(k).map(Map.Entry::getKey).collect(Collectors.toSet());
                r[i] = (double) got.stream().filter(exact::contains).count() / k;
            }
            System.out.printf("PCI-TWO-COLLECTIONS k=%d mean=%.4f min=%.4f plan=%s%n", k, mean(r), min(r), chosen);
            assertThat(mean(r)).as("mean recall at k=%d over TARGET and SMALL, through %s", k, chosen).isGreaterThanOrEqualTo(TARGET_RECALL);
            assertThat(min(r)).as("worst query at k=%d over TARGET and SMALL, through %s", k, chosen).isGreaterThanOrEqualTo(TARGET_RECALL);
        } finally {
            fx.dropIfExists(fx.smallIndex);
            assertThat(fx.sweep.refresh()).isTrue();
        }
    }

    // -- 4. the canary's statements: the ef each ran with, and the widest page's plan on this fixture ------------------

    /**
     * nexus-enew7: a canary statement reports the ef its settings batch set, and the ef diagnosis relies on it. On a real
     * indexed collection a page of 120 runs at the serving ef and a page of 1000 at the widest, with a plan that names the
     * index; the same collection with no valid index in the router's set walks at the widest ef whatever the page size, and
     * says so ({@code walkedWide}), which is what the diagnosis refuses to label as the serving ef.
     */
    @Test
    @Order(4)
    void canaryStatements_reportTheEfTheStatementRanWith() throws Exception {
        fx.ensureTargetIndex();
        PciCanary.Target target = fx.canaryTarget(TARGET, fx.targetIndex);

        PciCanary.Statements statements = fx.canaryRepo().canaryStatements(LATCHED);
        PciCanary.Leg serving = statements.hnsw(target, fx.queries.get(0), 120, false);
        PciCanary.Leg wide = statements.hnsw(target, fx.queries.get(0), PciCanaryEfDiagnosis.WIDE_PAGE, true);

        assertThat(serving.routedExact()).isFalse();
        assertThat(serving.efSearch()).as("the serving floor, not the widest").isEqualTo(PgSession.efSearchFor(120));
        assertThat(serving.walkedWide()).isFalse();
        assertThat(wide.routedExact()).isFalse();
        assertThat(wide.efSearch()).isEqualTo(PgSession.EF_SEARCH_WIDEST);
        // The widest page (WIDE_PAGE, 1000 rows) is a third of the 3000-row target: the planner reads the target exact through the
        // leaf's id key and sorts, which it prices under walking the id index for 1000 rows. The id index is pinned for this page at
        // 30,000 rows (PciIdCanaryIntegrationTest) and 110,000 (PciRedRemedyMeasurementTest), where an exact read would be a regression.
        assertThat(wide.plan()).as("the wide page over 3000 rows is an exact read through the id key, not the id index")
            .contains("Index Scan using " + fx.leaf + "_cid_uq");

        PciCanary.Leg unindexed = new PgVectorRepository(fx.scope, fx.embedder, fx.embedder, (m, t, c) -> false,
            new PciPlanCheck(Integer.MAX_VALUE, (ctx, q) -> ctx.explain(q).plan()))
            .canaryStatements(LATCHED).hnsw(target, fx.queries.get(0), 120, false);
        assertThat(unindexed.walkedWide()).as("no valid index in the router's set: the single-collection rule").isTrue();
        assertThat(unindexed.efSearch()).as("a page of 120 at the widest ef: not the serving ef").isEqualTo(PgSession.EF_SEARCH_WIDEST);
    }
}
