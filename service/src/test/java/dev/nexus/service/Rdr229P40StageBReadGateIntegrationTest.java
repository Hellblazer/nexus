// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.Rdr229P40bRoutes.Answer;
import dev.nexus.service.Rdr229P40bRoutes.Facts;
import dev.nexus.service.Rdr229P40bRoutes.Read;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.junit.jupiter.api.TestMethodOrder;

import java.net.http.HttpResponse;
import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the boot gate of Sam's merge ruling (T2 {@code nexus/sam-ruling-rdr229-p40b-merge-gate-2026-12-05}, option 1):
 * every read route the engine dispatches, called by id on a store at the latched start (the control), at POST2 and at POST5, each answer compared with
 * the control's, and the engine's workers read at each shape from {@code GET /v1/status}.
 *
 * <p><b>Which routes.</b> The READ rows of {@code rdr229/p40b-routes.tsv}. {@link Rdr229P40StageBReadRouteEnumerationTest} holds that table against the
 * engine's route registration (every {@code createContext} and every {@code case} and {@code op.equals} route of its handlers): each dispatched path
 * is a READ row, a NOT_READ row with its reason, or under a NOT_READ_PREFIX family, so a route a developer adds fails there until it is classified.
 * The rows that are not driven here, and why, are in the table (write, admin job, a re-embed route that answers 503 on an engine with no local
 * embedder, the T2-store families that name no table of the drop list).
 *
 * <p><b>What is asserted, never a bare 2xx.</b>
 * <ul>
 *   <li>Control: each row answers its recorded status and carries its {@code has:} text. A control that does not is a defect of the table or the
 *       harness, reported as such, and nothing after it means anything.</li>
 *   <li>At each shape: the boot floor holds and the completion check read the store ({@code rdr229_completion}: gate 3 latched, the renames
 *       complete, no label or check missing), then every row answers the control's status and the control's body (volatile keys dropped, keys and
 *       arrays in canonical order: {@link Rdr229P40bRoutes#normalize}). The failing rows are listed with both answers, and with the server log's
 *       {@code column ... does not exist} lines of the shape's calls, so a failure is read as a 42703 of the SQL and not as a harness fault.</li>
 *   <li>The tenant export (a multi-step read: open a session, read each table's first page, close) lists the control's tables and each table's row count.</li>
 *   <li>The workers of this engine harness (the completion check, the data-move worker with its boot work, the leaf-index, name-key-drop and
 *       id-unique-index passes, all started as {@code Main} starts them): at each shape the engine is restarted onto the shaped store, so each ran
 *       its first tick against it; {@code boot_work} holds no entry that has not progressed, and no data move needs an operator.</li>
 * </ul>
 *
 * <p><b>Not driven here</b> (named in the hand-back): the PCI workers ({@code PciReconciler}, {@code PciIndexSweep}, {@code PciQueryRing},
 * {@code LeafBloatSweep}) are not part of this engine harness; the re-embed routes need a local embedder.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class Rdr229P40StageBReadGateIntegrationTest {

    private static final String TENANT = "p40bgate";
    private static final String LIVE = "knowledge__p40bgate__minilm-l6-v2-384__v2";
    private static final String TOMB = "knowledge__p40bgate__minilm-l6-v2-384__v1";
    private static final Duration FLOOR_WAIT = Duration.ofSeconds(90);

    Rdr229LatchedStore store;
    Facts facts;
    String token;
    List<Read> rows;
    Map<String, Answer> control = new LinkedHashMap<>();
    Map<String, Long> controlExport;

    @BeforeAll
    void reachTheLatchedStartAndRecordTheControl() throws Exception {
        store = Rdr229LatchedStore.reachServing();
        var world = store.seedWorld(TENANT, LIVE, TOMB);
        facts = Rdr229P40bRoutes.facts(store, world);
        token = store.tokenOf(TENANT);
        rows = Rdr229P40bRoutes.table().reads().stream().filter(r -> !r.method().equals("FLOW")).toList();

        JsonNode status = Rdr229P40bRoutes.awaitFloor(store, FLOOR_WAIT);
        assertThat(Rdr229P40bRoutes.floorProblems(status)).as("the control: the latched store's floor holds: " + status.path("boot_floor")).isEmpty();

        List<String> defects = new ArrayList<>();
        for (Read row : rows) {
            Answer a = Rdr229P40bRoutes.call(store.engine(), token, row, facts);
            control.put(key(row), a);
            if (a.status() != row.expect()) {
                defects.add(row.label() + " (tsv line " + row.line() + "): expected " + row.expect() + ", the control answered " + a.brief());
            } else if (row.check().startsWith("has:") && !a.body().contains(facts.expand(row.check().substring(4)))) {
                defects.add(row.label() + " (tsv line " + row.line() + "): the control's answer lacks \"" + facts.expand(row.check().substring(4)) + "\": " + a.brief());
            }
        }
        System.err.printf("p40b_gate control rows=%d defects=%d statuses=%s%n", rows.size(), defects.size(),
            Rdr229P40bRoutes.counts(control.values().stream().map(a -> String.valueOf(a.status())).toList()));
        assertThat(defects).as("CONTROL DEFECTS: rows of rdr229/p40b-routes.tsv the latched store does not answer as recorded (a table or harness defect, not a read failure)"
            + Rdr229P40bRoutes.join(defects)).isEmpty();
        controlExport = export();
        assertThat(controlExport).as("non-vacuity: the control export lists tables").isNotEmpty();
        assertThat(controlExport.values().stream().mapToLong(Long::longValue).sum()).as("non-vacuity: the control export holds rows").isPositive();
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    @Test
    @Order(1)
    void everyReadRouteAnswersAsTheLatchedStoreDoesAtPost2() throws Exception {
        atShape(Shape.POST2);
    }

    @Test
    @Order(2)
    void everyReadRouteAnswersAsTheLatchedStoreDoesAtPost5() throws Exception {
        atShape(Shape.POST5);
    }

    private void atShape(Shape shape) throws Exception {
        store.stopEngine();
        try (Connection su = store.superuser()) {
            if (dev.nexus.service.PgCatalogProbes.columnExists(org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES), "nexus", "chunks", "collection")) {
                dev.nexus.service.datamove.P41RealDrop.apply(su);   // the drop move's real on_complete first (the chunk family's names, the redefined function bodies); the fixture's shape goes on top of it, as ImportTestEnv.startPostDrop does
            }
            Rdr229PostDropSchemaFixture.apply(shape, su);
        }
        int logOffset = PgContainerHelper.serverLog(store.container()).length();
        store.restartEngine();
        JsonNode status = Rdr229P40bRoutes.awaitFloor(store, FLOOR_WAIT);
        List<String> problems = new ArrayList<>(Rdr229P40bRoutes.floorProblems(status));
        problems.addAll(Rdr229P40bRoutes.completionProblems(status));
        problems.addAll(workerProblems(status));

        // every route is called whether or not the floor held: a floor that is not up answers 503 boot_floor, and that is the finding
        Map<String, String> mismatches = new TreeMap<>();
        int ok = 0;
        for (Read row : rows) {
            Answer a = Rdr229P40bRoutes.call(store.engine(), token, row, facts);
            Answer c = control.get(key(row));
            if (a.status() == c.status() && (row.check().equals("status-only") || a.normalized().equals(c.normalized()))) {
                ok++;
            } else {
                mismatches.put(row.label() + " (tsv line " + row.line() + ")", "control " + c.brief() + "  |  " + shape + " " + a.brief());
            }
        }
        String exportProblem = exportProblem();
        List<String> missingNames = Rdr229P40bRoutes.missingNameErrors(PgContainerHelper.serverLog(store.container()), logOffset);
        System.err.println("p40b_gate " + shape + " completion: " + Rdr229P40bRoutes.completionNotes(status));
        System.err.printf("p40b_gate shape=%s rows=%d same_as_control=%d different=%d floor_or_worker_problems=%d export=%s missing_name_errors=%d%n", shape,
            rows.size(), ok, mismatches.size(), problems.size(), exportProblem == null ? "same" : "different", missingNames.size());
        if (exportProblem != null) {
            System.err.println("p40b_gate " + shape + " export: " + exportProblem);
        }
        if (!mismatches.isEmpty() || !problems.isEmpty() || exportProblem != null) {
            System.err.println("p40b_gate " + shape + " server log: " + Rdr229P40bRoutes.distinct(missingNames.stream().map(l -> l.length() > 200 ? l.substring(0, 200) : l).toList()));
        }
        List<String> shown = mismatches.entrySet().stream().map(e -> e.getKey() + ": " + e.getValue()).limit(40).toList();
        List<String> failures = new ArrayList<>();
        if (!problems.isEmpty()) {
            failures.add("the boot floor, the completion check and the workers: " + problems + " (floor " + status.path("boot_floor") + ", boot_work=" + status.path("boot_work") + ")");
        }
        if (!mismatches.isEmpty()) {
            failures.add(mismatches.size() + " of " + rows.size() + " read routes answer otherwise than the latched store does (the server log has " + missingNames.size()
                + " missing column or function errors); the first " + shown.size() + ": " + Rdr229P40bRoutes.join(shown));
        }
        if (exportProblem != null) {
            failures.add("the tenant export: " + exportProblem);
        }
        assertThat(failures).as(shape + " gate").isEmpty();
    }

    /** What the status says about the workers: nothing that needs an operator, and no boot work stuck at no progress with a total. */
    private static List<String> workerProblems(JsonNode status) {
        List<String> out = new ArrayList<>();
        if (status.path("data_moves_need_operator").asBoolean(false)) {
            out.add("a data move needs an operator: " + status.path("data_moves_need_operator_labels") + " " + status.path("data_moves_need_operator_moves"));
        }
        for (JsonNode e : status.path("boot_work")) {
            if (e.path("total").isNumber() && e.path("done").isNumber() && e.path("done").asLong() > e.path("total").asLong()) {
                out.add("boot_work " + e.path("id").asText() + " is past its total: " + e);
            }
        }
        return out;
    }

    private static String key(Read row) {
        return row.method() + " " + row.path() + " " + row.request();
    }

    // -- the tenant export: a multi-step read --------------------------------------------------------------------------------------------

    /** Opens an export session, reads each table's first page for its row count, closes the session; the table to its count. */
    private Map<String, Long> export() throws Exception {
        HttpResponse<String> open = store.engine().call("POST", "/v1/tenant/export", token, "{}");
        assertThat(open.statusCode()).as("POST /v1/tenant/export: " + open.body()).isEqualTo(200);
        JsonNode header = Rdr229P40bRoutes.MAPPER.readTree(open.body());
        String session = header.path("session_id").asText();
        Map<String, Long> counts = new TreeMap<>();
        try {
            for (JsonNode t : header.path("tables")) {
                String name = t.path("name").asText();
                HttpResponse<String> page = store.engine().call("GET", "/v1/tenant/export/" + session + "/rows?table=" + Rdr229P40bRoutes.enc(name), token, null);
                if (page.statusCode() != 200) {
                    counts.put(name, -page.statusCode() * 1L);
                    continue;
                }
                counts.put(name, page.headers().firstValue("X-Nexus-Export-Table-Rows").map(Long::parseLong).orElse(-1L));
            }
        } finally {
            store.engine().call("DELETE", "/v1/tenant/export/" + session, token, null);
        }
        return counts;
    }

    /** Null when the export lists the control's tables with the control's row counts, else what differs. */
    private String exportProblem() throws Exception {
        Map<String, Long> now;
        try {
            now = export();
        } catch (AssertionError e) {
            return "the export did not open: " + e.getMessage();
        }
        return now.equals(controlExport) ? null : "tables or row counts differ from the control: control " + controlExport + " now " + now;
    }
}
