// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.vectors.PgVectorRepository;
import dev.nexus.service.vectors.SearchPartitionSettings;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.Semaphore;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-270 Phase 1 Step 2 (nexus-w47y6.13): the typed 503s of the partitioned {@code /v1/vectors/search} over HTTP, with the real
 * wire shape of {@link SearchStatementTimeoutHttpTest}: an arm's own statement running past its bound is
 * {@code search_statement_timeout}; the arm-permit wait or the fan-out budget running out, before an arm starts or while one runs, is
 * the new {@code search_fanout_exhausted}. Either way the request fails whole and serves no rows (D1).
 *
 * <p>Wire contract these tests pin (the RDR names the reason, the route and "naming the collections"; it leaves the key open, so the key
 * is fixed here): the body carries {@code reason}, {@code route} = {@code partitioned:<arms>} and {@code collections}, a JSON array of
 * the collection names the failure names. {@code search_statement_timeout} names the arms that hit their bound;
 * {@code search_fanout_exhausted} names the collections not yet finished, the running one included.
 *
 * <p>Fails against develop on purpose: develop answers the single statement's route ({@code exact} or {@code hnsw@600}), names no
 * collections, and has no {@code search_fanout_exhausted}. The fixture is {@link PartitionSearchFixture}'s.
 */
class SearchPartitionTimeoutHttpTest extends PartitionSearchFixture {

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

    private static Set<String> namedCollections(JsonNode body) {
        assertThat(body.has("collections")).as("the 503 names the collections: %s", body).isTrue();
        Set<String> out = new TreeSet<>();
        body.get("collections").forEach(n -> out.add(n.asText()));
        return out;
    }

    /**
     * nexus-w47y6.7: a partitioned search that fails (either typed 503) still logs its one decision line, in a {@code finally}, and its
     * outcome is {@code error}: the outcome word of the decision line for a search that threw (the partitioned-and-failed case is not
     * {@code partitioned}).
     */
    private void assertOneErrorDecision(int collections) {
        assertThat(decisions()).as("exactly one decision line, though the search failed").hasSize(1);
        var d = kv(decisions().get(0));
        assertThat(d).containsEntry("outcome", "error").containsEntry("collections", Integer.toString(collections));
    }

    // ---- TP12: an arm's statement times out -------------------------------------------------------------------------

    /** TP12, nexus-w47y6.2: one arm's statement runs past its bound: typed 503 search_statement_timeout naming that collection; no rows. */
    @Test
    void anArmStatementThatTimesOut_isATypedStatementTimeout_namingTheCollection_noRowsServed() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2));
        open(selection);
        PgVectorRepository.overrideSearchBoundMsForTests(1_000);
        slow.slowWhen = PartitionSearchFixture::isArmStatement;
        slow.sleepsMs = new long[] {1_500};

        var r = post(selection);

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_statement_timeout");
        assertThat(body.get("bound_ms").asInt()).isEqualTo(1_000);
        assertThat(body.get("route").asText()).isEqualTo("partitioned:3");
        assertThat(namedCollections(body)).as("the arm that hit its bound").hasSize(1).isSubsetOf(selection);
        assertThat(body.has("results")).as("a partial page is never served").isFalse();
        assertOneErrorDecision(3);
        assertThat(slow.matched.get()).as("precondition: the hook saw an arm's own statement, never a plan check").isGreaterThanOrEqualTo(1);
    }

    // ---- TP13: permits or budget out before an arm starts -------------------------------------------------------------

    /**
     * TP13: the arm permits are all held and the fan-out budget runs out before any arm starts: typed 503 search_fanout_exhausted naming
     * every collection not yet run; no rows.
     */
    @Test
    void permitsOutBeforeAnArmStarts_isFanoutExhausted_namingTheCollectionsNotYetRun() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2));
        open(selection);
        slow.slowWhen = PartitionSearchFixture::isArmStatement;   // counts the arm statements that run; it sleeps none
        scope.replaceFanoutArmGateForTests(1);
        Semaphore gate = scope.fanoutArmGate(1);
        repo.overrideFanoutBudgetMsForTests(400);
        gate.acquire();
        HttpResponse<String> r;
        try {
            r = post(selection);
        } finally {
            gate.release();
        }

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).isEqualTo("search_fanout_exhausted");
        assertThat(body.get("route").asText()).isEqualTo("partitioned:3");
        assertThat(namedCollections(body)).as("no arm ran: all three are named").containsExactlyInAnyOrderElementsOf(selection);
        assertThat(body.has("results")).isFalse();
        assertThat(slow.matched.get()).as("no arm statement ran").isZero();
        assertOneErrorDecision(3);
    }

    // ---- TP14: the budget ends while an arm runs ---------------------------------------------------------------------

    /**
     * TP14: the fan-out budget ends while an arm's statement runs: typed 503 search_fanout_exhausted naming that collection, not
     * search_statement_timeout; no rows. The search bound is far above the budget, so the budget is what cancels the statement.
     */
    @Test
    void theBudgetEndsWhileAnArmRuns_isFanoutExhausted_notAStatementTimeout() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2));
        open(selection);
        PgVectorRepository.overrideSearchBoundMsForTests(10_000);
        repo.overrideFanoutBudgetMsForTests(700);
        slow.slowWhen = PartitionSearchFixture::isArmStatement;
        slow.sleepsMs = new long[] {2_000};

        var r = post(selection);

        assertThat(r.statusCode()).as(r.body()).isEqualTo(503);
        JsonNode body = MAPPER.readTree(r.body());
        assertThat(body.get("reason").asText()).as("the budget cut the arm, not its own bound").isEqualTo("search_fanout_exhausted");
        assertThat(body.get("route").asText()).isEqualTo("partitioned:3");
        assertThat(namedCollections(body)).as("the running arm's collection, the others having finished").hasSize(1).isSubsetOf(selection);
        assertThat(body.has("results")).isFalse();
        assertOneErrorDecision(3);
        assertThat(slow.matched.get()).as("precondition: the hook was spent on an arm's own statement, not on a plan check").isGreaterThanOrEqualTo(1);
    }

    // ---- success wire shape ------------------------------------------------------------------------------------------

    /** Technical Design (Approach): a partitioned success has the same wire shape as today's single statement, rows and order included. */
    @Test
    void aPartitionedSuccess_hasTheSameWireShapeAsToday() throws Exception {
        List<String> selection = List.of(P.get(0), P.get(1), P.get(2), P.get(3));
        open(selection);
        var partitioned = post(selection);
        assertThat(partitioned.statusCode()).as(partitioned.body()).isEqualTo(200);
        assertThat(decisions()).as("the control: the first search partitioned").hasSize(1);
        assertThat(kv(decisions().get(0))).containsEntry("outcome", "partitioned");
        SearchPartitionSettings.overrideEnabledForTests(false);
        var single = post(selection);
        assertThat(single.statusCode()).isEqualTo(200);

        JsonNode a = MAPPER.readTree(partitioned.body());
        JsonNode b = MAPPER.readTree(single.body());

        assertThat(shape(a, "")).isEqualTo(shape(b, ""));
        assertThat(a.toString()).as("the same rows in the same order").isEqualTo(b.toString());
    }

    /** The set of key paths of a JSON document, array positions folded together. */
    private static Set<String> shape(JsonNode n, String path) {
        Set<String> out = new TreeSet<>();
        if (n.isObject()) {
            n.fields().forEachRemaining(e -> {
                out.add(path + "/" + e.getKey());
                out.addAll(shape(e.getValue(), path + "/" + e.getKey()));
            });
        } else if (n.isArray()) {
            n.forEach(c -> out.addAll(shape(c, path + "[]")));
        }
        return out;
    }
}
