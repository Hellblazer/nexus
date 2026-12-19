// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import dev.nexus.service.db.QuarantineOrigin;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-p2m1x.39 round 4 (D3): the typed 409 of a SQL quarantine mover's sibling refusal carries one stable {@code reason} for both refusals (a client keys on it and does the same thing:
 * nothing moved, apply the remedy, retry) and the {@code error} prose and {@code remedy} that are true for the refusal named in {@code detail}.
 */
class QuarantineSiblingRefusalBodyTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private static JsonNode body(String detail) throws Exception {
        return MAPPER.readTree(QuarantineSiblingRefusalBody.of(detail));
    }

    @Test
    void theNotQuarantineRefusal_carriesItsRemedy() throws Exception {
        String detail = "gc_quarantine_orphans: the row named quarantine-c " + QuarantineOrigin.SIBLING_NOT_QUARANTINE_MARKER + " c); nothing moved";
        JsonNode b = body(detail);
        assertThat(b.path("reason").asText()).isEqualTo("quarantine_sibling_not_quarantine");
        assertThat(b.path("sqlstate").asText()).isEqualTo("22023");
        assertThat(b.path("detail").asText()).isEqualTo(detail);
        assertThat(b.path("remedy").asText()).isEqualTo(QuarantineOrigin.SIBLING_NOT_QUARANTINE_REMEDY);
        assertThat(b.path("error").asText()).contains("is not a quarantine collection");
    }

    @Test
    void thePreDropNotQuarantineRefusal_carriesThePreDropRemedy() throws Exception {
        String detail = "gc_quarantine_orphans: the row named quarantine-c " + QuarantineOrigin.SIBLING_NOT_QUARANTINE_MARKER + " c); nothing moved; "
            + QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER + " (held, not yet released)";
        JsonNode b = body(detail);
        assertThat(b.path("reason").asText()).as("the same stable key in either era").isEqualTo("quarantine_sibling_not_quarantine");
        assertThat(b.path("remedy").asText()).isEqualTo(QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_REMEDY).doesNotContain("nx collection info");
        assertThat(b.path("error").asText()).contains("is not a quarantine collection");
    }

    @Test
    void theHeldRefusal_sharesTheReason_andCarriesItsOwnRemedyAndProse() throws Exception {
        String detail = "gc_quarantine_orphans: the " + QuarantineOrigin.SIBLING_NAME_HELD_MARKER + ": chunks of another collection still name quarantine-c; nothing moved";
        JsonNode b = body(detail);
        assertThat(b.path("reason").asText()).as("one stable key for both refusals").isEqualTo("quarantine_sibling_not_quarantine");
        assertThat(b.path("sqlstate").asText()).isEqualTo("22023");
        assertThat(b.path("detail").asText()).isEqualTo(detail);
        assertThat(b.path("remedy").asText()).isEqualTo(QuarantineOrigin.SIBLING_NAME_HELD_REMEDY);
        assertThat(b.path("error").asText()).as("the prose says chunks, not a row").contains("chunks").doesNotContain("is not a quarantine collection");
    }
}
