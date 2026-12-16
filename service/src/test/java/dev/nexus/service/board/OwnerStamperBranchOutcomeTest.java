// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * The carry-forward of a path-filtered workflow's red, against a real database and the real hook: a --done row whose
 * per-sha outcome is success but whose branch_outcome is failure does not clear an open episode; a branch_outcome of
 * success does.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class OwnerStamperBranchOutcomeTest {

    StamperEnv se;

    @BeforeAll
    void up() throws Exception {
        se = new StamperEnv();
    }

    @AfterAll
    void down() throws Exception {
        se.close();
    }

    @Test
    void aCarriedRedKeepsTheEpisodeOpenAndALaterGreenBranchOutcomeClearsIt() {
        String t = se.tenant();
        String l = se.env.seat(t, "lead");
        String a = se.env.seat(t, "alpha");
        String c = se.env.seat(t, "carol");
        se.form(t, l, a, c);
        se.push(t, StamperEnv.BASE, "X", "G0", "sess-alpha");
        se.push(t, StamperEnv.BASE, "Y", "X", "sess-carol");

        se.doneBranch(t, StamperEnv.BASE, "X", "failure", "failure");   // Service CI red on X
        assertThat(kinds(t)).containsExactly("owner");

        se.doneBranch(t, StamperEnv.BASE, "Y", "success", "failure");   // Y: CI green, Service CI's red carried
        assertThat(kinds(t)).as("no clear while the carried red stands").doesNotContain("clear");
        assertThat(se.ownerRows(t, StamperEnv.BASE).getLast().sha()).isEqualTo("Y");

        se.doneBranch(t, StamperEnv.BASE, "Y", "success", "success");   // Service CI later green
        assertThat(kinds(t)).endsWith("clear");
        assertThat(se.ownerRows(t, StamperEnv.BASE).getLast().sha()).isEqualTo("Y");
    }

    @Test
    void aFailedOrUnverifiableCarryReadDoesNotClearThroughTheHookButAPlainGreenDoes() {
        String t = se.tenant();
        String l = se.env.seat(t, "lead");
        String a = se.env.seat(t, "alpha");
        String c = se.env.seat(t, "carol");
        se.form(t, l, a, c);
        se.push(t, StamperEnv.BASE, "X", "G0", "sess-alpha");
        se.push(t, StamperEnv.BASE, "Y", "X", "sess-carol");
        se.doneBody(t, StamperEnv.BASE, "X", "failure", "{\"state\":\"concluded\",\"sha\":\"X\"}");
        assertThat(kinds(t)).containsExactly("owner");

        se.doneBody(t, StamperEnv.BASE, "Y", "success", "{\"state\":\"concluded\",\"sha\":\"Y\",\"carried\":null}");
        assertThat(kinds(t)).as("carried null: the read failed").doesNotContain("clear");

        se.doneBody(t, StamperEnv.BASE, "Y", "success",
            "{\"state\":\"concluded\",\"sha\":\"Y\",\"carried\":[[\"Service CI\",7,\"failure\",\"X\"]]}");
        assertThat(kinds(t)).as("a carried list holding a red").doesNotContain("clear");

        se.doneBody(t, StamperEnv.BASE, "Y", "success",
            "{\"state\":\"concluded\",\"sha\":\"Y\",\"carried\":[[\"Service CI\",7,\"success\",\"X\"]],\"carried_n\":2}");
        assertThat(kinds(t)).as("a trimmed carried list").doesNotContain("clear");

        se.doneBody(t, StamperEnv.BASE, "Y", "success",
            "{\"state\":\"concluded\",\"sha\":\"Y\",\"carried\":[[\"Service CI\",7,\"success\",\"X\"]],\"carried_n\":1}");
        assertThat(kinds(t)).endsWith("clear");
    }

    /**
     * The incident of 2026-12-16 through the real hook: D's green posted with {@code carried: null} while the gated run was
     * still in flight on B, and B settles as a cancelled row (no verdict of its own). The hook still re-decides on that row,
     * and the clear at D lands once.
     */
    @Test
    void aCancelledIntermediateRowClearsTheRedThroughTheHookOnceTheCarriedRunIsKnownGreen() {
        String t = se.tenant();
        String l = se.env.seat(t, "lead");
        String a = se.env.seat(t, "alpha");
        String c = se.env.seat(t, "carol");
        se.form(t, l, a, c);
        String green = "\"carried\":[[\"Service CI\",1,\"success\",\"G\"]]";
        se.push(t, StamperEnv.BASE, "G", "G0", "sess-alpha");
        se.doneRow(t, StamperEnv.BASE, "G", "success", "success", runs("G", "[1,1,\"CI\",\"success\"],[2,1,\"Service CI\",\"success\"]", null));
        se.push(t, StamperEnv.BASE, "A", "G", "sess-alpha");
        se.doneRow(t, StamperEnv.BASE, "A", "failure", "failure", runs("A", "[3,1,\"CI\",\"failure\"]", green));
        assertThat(kinds(t)).containsExactly("owner");
        se.push(t, StamperEnv.BASE, "B", "A", "sess-carol");
        se.push(t, StamperEnv.BASE, "D", "B", "sess-carol");

        se.doneRow(t, StamperEnv.BASE, "D", "success", null, runs("D", "[5,1,\"CI\",\"success\"]", "\"carried\":null"));
        assertThat(kinds(t)).as("B has not settled: Service CI's result is unknown").containsExactly("owner");

        se.doneRow(t, StamperEnv.BASE, "B", "cancelled", null, runs("B", "[4,1,\"CI\",\"cancelled\"],[6,1,\"Service CI\",\"success\"]", null));
        assertThat(kinds(t)).as("B's cancelled row is no verdict, and the hook still re-decides on it").endsWith("clear");
        assertThat(se.ownerRows(t, StamperEnv.BASE).getLast().sha()).isEqualTo("D");

        se.doneRow(t, StamperEnv.BASE, "B", "cancelled", null, runs("B", "[4,1,\"CI\",\"cancelled\"],[6,1,\"Service CI\",\"success\"]", null));
        assertThat(kinds(t).stream().filter("clear"::equals).count()).as("a second no-verdict row posts no second clear").isEqualTo(1);
    }

    /**
     * The same incident when B settles red on CI with Service CI green: B's row is a counted red verdict, not a no-verdict
     * row, and the hook's evaluation on it finds D's green read again from B's and A's rows and clears at D.
     */
    @Test
    void aRedIntermediateRowWithTheGatedWorkflowGreenClearsTheRedAtTheDescendantThroughTheHook() {
        String t = se.tenant();
        String l = se.env.seat(t, "lead");
        String a = se.env.seat(t, "alpha");
        String c = se.env.seat(t, "carol");
        se.form(t, l, a, c);
        String green = "\"carried\":[[\"Service CI\",1,\"success\",\"G\"]]";
        se.push(t, StamperEnv.BASE, "G", "G0", "sess-alpha");
        se.doneRow(t, StamperEnv.BASE, "G", "success", "success", runs("G", "[1,1,\"CI\",\"success\"],[2,1,\"Service CI\",\"success\"]", null));
        se.push(t, StamperEnv.BASE, "A", "G", "sess-alpha");
        se.doneRow(t, StamperEnv.BASE, "A", "failure", "failure", runs("A", "[3,1,\"CI\",\"failure\"]", green));
        se.push(t, StamperEnv.BASE, "B", "A", "sess-carol");
        se.push(t, StamperEnv.BASE, "D", "B", "sess-carol");
        se.doneRow(t, StamperEnv.BASE, "D", "success", null, runs("D", "[5,1,\"CI\",\"success\"]", "\"carried\":null"));
        assertThat(kinds(t)).as("B has not settled").doesNotContain("clear");

        se.doneRow(t, StamperEnv.BASE, "B", "failure", "failure", runs("B", "[4,1,\"CI\",\"failure\"],[6,1,\"Service CI\",\"success\"]", null));

        assertThat(kinds(t)).as("B's red row is a verdict of its own; D's green still closes the red").endsWith("clear");
        assertThat(se.ownerRows(t, StamperEnv.BASE).getLast().sha()).isEqualTo("D");
        assertThat(kinds(t).stream().filter("clear"::equals).count()).isEqualTo(1);
    }

    /** A done body with {@code runs} (the entries as JSON) and an optional extra member such as {@code "carried":null}. */
    private static String runs(String sha, String entries, String extra) {
        return "{\"state\":\"concluded\",\"sha\":\"" + sha + "\",\"n\":" + (entries.split("\\],\\[").length)
            + ",\"runs\":[" + entries + "]" + (extra == null ? "" : "," + extra) + "}";
    }

    /** The hook says why a sha row left no verdict: one info line per such row, the reason an operator greps for. */
    @Test
    void aShaRowWithNoCountingVerdictLogsOneLineNamingTheReason() {
        var logger = (ch.qos.logback.classic.Logger) org.slf4j.LoggerFactory.getLogger(OwnerStamper.class);
        var appender = new ch.qos.logback.core.read.ListAppender<ch.qos.logback.classic.spi.ILoggingEvent>();
        appender.start();
        logger.addAppender(appender);
        try {
            String t = se.tenant();
            String sub = "board/ci/" + StamperEnv.BASE + "--done";
            String runs = "\"runs\":[[100,1,\"CI\",\"success\"]]";
            java.util.function.BiConsumer<String, String> hook = (outcome, carried) -> se.stamper.afterOut(t, sub,
                new java.util.LinkedHashMap<>(Map.of("from", "github", "kind", "sha", "sha", "Y", "outcome", outcome)),
                "{\"sha\":\"Y\",\"n\":1," + carried + runs + "}");
            hook.accept("success", "\"carried\":null,");
            hook.accept("success", "\"carried\":[[\"Service CI\",7,\"failure\",\"X\"]],");
            hook.accept("cancelled", "");
            se.stamper.afterOut(t, sub, new java.util.LinkedHashMap<>(Map.of("from", "github", "kind", "sha", "sha", "Y")), "{}");
            se.stamper.afterOut(t, sub, new java.util.LinkedHashMap<>(Map.of("from", "github", "kind", "run", "sha", "Y")), "{}");
            hook.accept("success", "\"carried\":[[\"Service CI\",7,\"success\",\"X\"]],");   // a verdict: no line

            List<String> lines = appender.list.stream().map(ch.qos.logback.classic.spi.ILoggingEvent::getFormattedMessage)
                .filter(m -> m.contains("event=board_done_no_verdict")).toList();
            assertThat(lines).hasSize(4);
            assertThat(lines.get(0)).contains("tenant=" + t, "base=" + StamperEnv.BASE, "sha=Y", "reason=carry_failed");
            assertThat(lines.get(1)).contains("reason=carried_not_green");
            assertThat(lines.get(2)).contains("reason=cancelled");
            assertThat(lines.get(3)).contains("reason=unknown");
        } finally {
            logger.detachAppender(appender);
        }
    }

    private List<String> kinds(String tenant) {
        return se.ownerRows(tenant, StamperEnv.BASE).stream().map(StamperEnv.Row::kind).toList();
    }
}
