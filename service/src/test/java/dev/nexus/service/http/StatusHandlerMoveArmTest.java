// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.net.http.HttpClient;
import java.net.http.HttpResponse;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, plan K9; Sam's ruling 2026-12-05, ask rdr229-p41-arming, option 2): {@code GET /v1/status} reports the arming setting,
 * so the operator's runbook step 0 can read it from the running engine before the held arming changeset (vectors-093-1) may ship. Hermetic, as
 * {@link StatusHandlerTest} is: a bare server bound to the handler, no database. A separate file because {@code StatusHandlerTest} is at its size cap.
 */
class StatusHandlerMoveArmTest {

    private static final String KEY = "irreversible_move_arm_required";
    private static final ObjectMapper MAPPER = new ObjectMapper();

    private HttpServer server;
    private final HttpClient http = dev.nexus.service.TestHttp.client();

    private JsonNode serve(StatusHandler handler) throws Exception {
        stop();
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/v1/status", handler);
        server.start();
        HttpResponse<String> resp = http.send(
            dev.nexus.service.TestHttp.request("http://127.0.0.1:" + server.getAddress().getPort() + "/v1/status").GET().build(),
            HttpResponse.BodyHandlers.ofString());
        assertThat(resp.statusCode()).isEqualTo(200);
        return MAPPER.readTree(resp.body());
    }

    @AfterEach
    void stop() {
        if (server != null) {
            server.stop(0);
            server = null;
        }
    }

    @Test
    void theSettingOn_isReportedTrue_asABooleanOnly() throws Exception {
        JsonNode body = serve(new StatusHandler(null).irreversibleMoveArmRequired(() -> Boolean.TRUE));

        assertThat(body.get(KEY).isBoolean()).isTrue();
        assertThat(body.get(KEY).asBoolean()).as("the cloud's deploy sets it on, and the runbook's step 0 reads true here").isTrue();
    }

    @Test
    void theSettingOff_isReportedFalse_notOmitted() throws Exception {
        JsonNode body = serve(new StatusHandler(null).irreversibleMoveArmRequired(() -> Boolean.FALSE));

        assertThat(body.get(KEY).isBoolean()).as("off is an answer: the key is there and false").isTrue();
        assertThat(body.get(KEY).asBoolean()).isFalse();
    }

    @Test
    void aSettingThatCannotBeRead_omitsTheKey_andNoSupplierDoes() throws Exception {
        assertThat(serve(new StatusHandler(null).irreversibleMoveArmRequired(() -> null)).has(KEY)).as("a value that could not be read").isFalse();
        assertThat(serve(new StatusHandler(null).irreversibleMoveArmRequired(null)).has(KEY)).as("an engine that predates the field").isFalse();
    }

    @Test
    void theDefaultIsTheEnvironmentsSetting_offWhenUnset_onWhenSet_omittedWhenNeither() throws Exception {
        assertThat(serve(new StatusHandler(null).environment(k -> null)).get(KEY).asBoolean()).as("unset is off, and the key is there").isFalse();
        assertThat(serve(new StatusHandler(null).environment(k -> "on")).get(KEY).asBoolean()).as("on").isTrue();
        assertThat(serve(new StatusHandler(null).environment(k -> "off")).get(KEY).asBoolean()).as("off").isFalse();
        assertThat(serve(new StatusHandler(null).environment(k -> "maybe")).has(KEY)).as("a value that is neither on nor off omits the key").isFalse();
    }

    @Test
    void theBodyNamesNoMoveAndNoTable() throws Exception {
        JsonNode body = serve(new StatusHandler(null).irreversibleMoveArmRequired(() -> Boolean.TRUE));

        assertThat(body.toString()).as("an unauthenticated route says whether arming is required, never what it arms")
            .doesNotContain("rdr229").doesNotContain("irreversible_move_arms");
    }
}
