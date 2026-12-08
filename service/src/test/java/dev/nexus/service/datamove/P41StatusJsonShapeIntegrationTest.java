// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static dev.nexus.service.jooq.nexus.Tables.DATA_MOVES;
import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;

/**
 * RDR-229 P4.1 step 5, Phase F fix round (nexus-p2m1x.35; bob's minor): the engine's own rendering of {@code rdr229_completion.p41} on {@code GET /v1/status}, pinned as the wire
 * contract entry for {@code 94fd3ac9d8} states it: the last key of the object, three keys in order ({@code drop_move_complete}, {@code restart_can_help} booleans, {@code missing} a list
 * of changeset ids), and no number anywhere in it ({@code /v1/status} is unauthenticated). The client's reading of the same shape is pinned on the Python side ({@code nx doctor}'s RDR-229
 * P4.1 row); this is the producing half, so a change of the engine's rendering fails here and not in a release.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class P41StatusJsonShapeIntegrationTest {

    private static final String A = "p41-json-shape-a";
    private static final String B = "p41-json-shape-b";
    private static final ObjectMapper JSON = new ObjectMapper();

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        BootedSchema.migrateAndBoot(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private String rendered(Set<String> unapplied) {
        var result = CompletionCheck.evaluate(ctx, CompletionCheck.ReadSet.boot(), CompletionCheck.Gate3Source.NOT_INSTALLED, CompletionCheck.DIRECT, List.of(),
            CompletionCheck.LatchWriter.NONE, P35bChangesets.resource(), () -> unapplied);
        return CompletionStatusJson.render(result);
    }

    private void completeTheDropMove() {
        ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        ctx.insertInto(DATA_MOVES).set(DATA_MOVES.LABEL, P41DropMove.LABEL).set(DATA_MOVES.TEMPLATE, NameKeyDropMove.TEMPLATE)
            .set(DATA_MOVES.DRIVING_SCHEMA, NameKeyDropMove.DRIVING_SCHEMA).set(DATA_MOVES.DRIVING_TABLE, NameKeyDropMove.DRIVING_TABLE)
            .set(DATA_MOVES.CHUNK_SIZE, NameKeyDropMove.CHUNK_SIZE).set(DATA_MOVES.SLEEP_MS, NameKeyDropMove.SLEEP_MS)
            .set(DATA_MOVES.STATEMENT_TIMEOUT_MS, NameKeyDropMove.STATEMENT_TIMEOUT_MS).set(DATA_MOVES.VERIFICATION, NameKeyDropMove.VERIFICATION)
            .set(DATA_MOVES.ON_COMPLETE, "the on_complete text of this row is not read here").set(DATA_MOVES.CHANGESET_ID, P41DropMove.changesetId("9.9.9-json-shape"))
            .set(DATA_MOVES.COMPLETED_AT, OffsetDateTime.now()).execute();
    }

    private static List<String> fieldNames(JsonNode node) {
        List<String> names = new ArrayList<>();
        node.fieldNames().forEachRemaining(names::add);
        return names;
    }

    @Test
    void p41IsTheLastKey_withTheThreeKeysInOrder_andNoNumber() throws Exception {
        completeTheDropMove();
        String body = rendered(Set.of(A, B));
        JsonNode root = JSON.readTree(body);
        List<String> top = fieldNames(root);
        assertThat(top.get(top.size() - 1)).as("p41 is the last key of rdr229_completion, appended to the object a client already reads").isEqualTo("p41");
        JsonNode p41 = root.get("p41");
        assertThat(fieldNames(p41)).as("the keys, in order").containsExactly("drop_move_complete", "restart_can_help", "missing");
        assertThat(p41.get("drop_move_complete").isBoolean()).isTrue();
        assertThat(p41.get("restart_can_help").isBoolean()).isTrue();
        assertThat(p41.get("drop_move_complete").booleanValue()).as("the drop move is complete").isTrue();
        assertThat(p41.get("restart_can_help").booleanValue()).as("a restart can still apply the two unapplied changesets").isTrue();
        List<String> missing = new ArrayList<>();
        p41.get("missing").forEach(n -> missing.add(n.textValue()));
        assertThat(p41.get("missing").isArray()).isTrue();
        assertThat(missing).as("the ids, as strings").containsExactlyInAnyOrder(A, B);
        p41.forEach(v -> assertThat(v.isNumber()).as("no number in p41: /v1/status is unauthenticated").isFalse());
        assertThat(body).as("the byte shape of the object, which a client's text reader may rely on").contains("\"p41\":{\"drop_move_complete\":true,\"restart_can_help\":true,\"missing\":[\"");
        assertThat(body).endsWith("\"]}}");
    }

    @Test
    void withNothingMissing_theListIsEmptyAndTheObjectIsAsBefore() throws Exception {
        ctx.deleteFrom(DATA_MOVES).where(DATA_MOVES.LABEL.eq(P41DropMove.LABEL)).execute();
        String body = rendered(Set.of());
        assertThat(body).endsWith("\"p41\":{\"drop_move_complete\":false,\"restart_can_help\":true,\"missing\":[]}}");
        assertThat(fieldNames(JSON.readTree(body).get("p41"))).containsExactly("drop_move_complete", "restart_can_help", "missing");
    }
}
