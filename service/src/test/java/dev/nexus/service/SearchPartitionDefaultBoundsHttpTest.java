// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.PgSession;
import dev.nexus.service.vectors.PgVectorRepository;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.LinkedHashMap;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 (nexus-w47y6.14, fix round r2, critique SB1 and SB2): which typed 503 a slow exact arm answers at the engine's DEFAULT bounds, over
 * HTTP, and the phase lines of every arm on every outcome.
 *
 * <p>The ruling (D1, TP14): a statement cut by the fan-out budget is {@code search_fanout_exhausted}, whatever the statement's own bound.
 * With the default search bound (30 s) above the fan-out budget (20 s), the budget is always what cuts a slow arm, so a cold exact arm
 * answers {@code search_fanout_exhausted}, which a client may retry; {@code search_statement_timeout} needs the search bound below the
 * remaining budget. The Step 2 test of the second case overrides the bound; these two keep it at the default and shrink the budget instead
 * (a slow-statement hook makes the arm outlast it in about a second, not 20).
 *
 * <p>Each fixture collection holds 12 rows, at most T = 20, so the probe of a single-collection arm sends it to the exact route. The
 * selection is three collections outside the leaf's required set (which holds only {@code P7}, valid and not selected), so no arm walks an
 * index: all three are exact arms.
 */
class SearchPartitionDefaultBoundsHttpTest extends PartitionSearchFixture {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    NexusService service;
    HttpClient http;

    @BeforeAll
    void startService() throws Exception {
        service = new NexusService(0, TOKEN, svcDs, null, repo);
        service.start();
        http = TestHttp.client();
    }

    @AfterAll
    void stopService() {
        if (service != null) service.stop();
    }

    private HttpResponse<String> post(List<String> collections) throws Exception {
        var body = new LinkedHashMap<String, Object>();
        body.put("query", QUERY);
        body.put("collections", collections);
        body.put("n_results", 10);
        var req = TestHttp.request("http://127.0.0.1:" + service.getPort() + "/v1/vectors/search")
            .header("Authorization", "Bearer " + TOKEN)
            .header("Content-Type", "application/json")
            .POST(HttpRequest.BodyPublishers.ofString(MAPPER.writeValueAsString(body)))
            .build();
        return http.send(req, HttpResponse.BodyHandlers.ofString());
    }

    /**
     * SB1: an exact arm that runs past the fan-out budget at the default search bound answers {@code search_fanout_exhausted}, names the
     * budget that cut it, and its arm line says the arm was exact and was cut.
     */
    @Test
    void aSlowExactArm_atTheDefaultSearchBound_isCutByTheFanoutBudget_andAnswersFanoutExhausted() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2));
        open(List.of(P.get(7)));
        assertThat(PgSession.startupSearchStatementTimeoutMs()).as("precondition: the search bound is the default").isEqualTo(30_000);
        repo.overrideFanoutBudgetMsForTests(700);
        slow.slowWhen = PartitionSearchFixture::isArmStatement;
        slow.sleepsMs = new long[] {3_000};

        var r = post(selection);

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).as("the budget cut the arm, though its own bound is 30 s").isEqualTo("search_fanout_exhausted");
        assertThat(body.get("route").asText()).isEqualTo("partitioned:3");
        assertThat(body.get("cut").asText()).isEqualTo("fanout_budget");
        assertThat(body.get("bound_ms").asLong()).as("the fan-out budget that cut it").isEqualTo(700);
        assertThat(body.get("error").asText()).contains("700 ms fan-out budget");
        assertThat(r.headers().firstValue("Retry-After")).as("retryable").isPresent();
        assertThat(slow.statementTimeouts).as("precondition: an arm's statement was bounded by the budget, not the search bound")
            .anySatisfy(ms -> assertThat(ms).isLessThanOrEqualTo(700));
        var cut = arms().stream().map(PartitionSearchFixture::kv).filter(m -> "fanout_exhausted".equals(m.get("outcome"))).toList();
        assertThat(cut).as("the arm the budget cut is on the log with its phases, though the search failed").hasSize(1);
        assertThat(cut.get(0)).containsEntry("exact", "true").containsKeys("permit_wait_ms", "setup_ms", "probe_ms", "statement_ms");
        assertThat(kv(partitioned().get(0))).as("the failed search has its summary").containsEntry("outcome", "error").containsEntry("arms", "3");
        assertThat(decisions()).hasSize(1);
        assertThat(kv(decisions().get(0))).containsEntry("outcome", "error");
    }

    /**
     * SB1: with the search bound below what remains of the fan-out budget (the default 20 s here), the statement's own bound cuts the arm
     * and the answer is {@code search_statement_timeout}, naming that arm and the bound.
     */
    @Test
    void aSlowExactArm_whoseOwnBoundIsBelowTheRemainingBudget_answersStatementTimeout() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2));
        open(List.of(P.get(7)));
        PgVectorRepository.overrideSearchBoundMsForTests(500);
        slow.slowWhen = PartitionSearchFixture::isArmStatement;
        slow.sleepsMs = new long[] {2_000};

        var r = post(selection);

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(500);
        assertThat(body.get("route").asText()).isEqualTo("partitioned:3");
        assertThat(body.get("collections")).hasSize(1);
        assertThat(body.has("cut")).as("a statement timeout names no budget").isFalse();
        var timedOut = arms().stream().map(PartitionSearchFixture::kv).filter(m -> "statement_timeout".equals(m.get("outcome"))).toList();
        assertThat(timedOut).hasSize(1);
        assertThat(timedOut.get(0)).containsEntry("exact", "true");
        assertThat(kv(partitioned().get(0))).containsEntry("outcome", "error");
    }

    /** SB2: a partitioned search that succeeds logs the five phases of every arm, and its summary says outcome=ok. */
    @Test
    void aPartitionedSuccess_logsTheFivePhasesOfEveryArm() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2), P.get(3));
        open(selection);

        var r = post(selection);

        assertThat(r.statusCode()).as(r.body()).isEqualTo(200);
        assertThat(arms()).hasSize(4);
        for (String line : arms()) {
            assertThat(kv(line)).containsKeys("collection", "exact", "walked_wide", "route", "permit_wait_ms", "setup_ms", "probe_ms",
                "statement_ms").containsEntry("outcome", "ok");
        }
        assertThat(kv(partitioned().get(0))).containsEntry("outcome", "ok").containsEntry("arms", "4");
    }
}
