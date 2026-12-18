// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import org.junit.jupiter.api.Test;

import java.sql.SQLException;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * nexus-p2m1x.39: {@link QuarantineOrigin#siblingRefusalMessage} recognises the SQL movers' sibling refusal by SQLSTATE 22023 and the message marker together,
 * anywhere in the cause chain, and nothing else: 22023 is also what other functions raise for a bad argument. Round 4 adds the second refusal of the pre-drop movers (chunks of another
 * collection still carry the sibling's name), recognised together with the first, each with the remedy that is true for it. Round 5 (W3): the first refusal's remedy is chosen by the era the
 * message itself names, so a pre-drop store is told the pre-drop remedy and a post-drop store the rename remedy.
 */
class QuarantineOriginSiblingRefusalTest {

    /** The post-drop body's first refusal: no mention of the name-column drop. */
    private static final String MESSAGE = "gc_quarantine_orphans: the row named quarantine-c " + QuarantineOrigin.SIBLING_NOT_QUARANTINE_MARKER
        + " c); nothing moved; free the name";
    /** The pre-drop body's first refusal: it names the drop it waits for. */
    private static final String PRE_DROP_MESSAGE = MESSAGE + "; " + QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER + " (held, not yet released)";

    @Test
    void theRefusalItself_isRecognised_directAndWrapped() {
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(MESSAGE, "22023"))).isEqualTo(MESSAGE);
        var wrapped = new RuntimeException("wrapper", new IllegalStateException("outer", new SQLException(MESSAGE, "22023")));
        assertThat(QuarantineOrigin.siblingRefusalMessage(wrapped)).isEqualTo(MESSAGE);
    }

    @Test
    void anotherRefusalOf22023_isNotTheSiblingRefusal() {
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException("some_function: bad argument", "22023"))).isNull();
    }

    @Test
    void theMarkerUnderAnotherSqlState_isNotTheSiblingRefusal() {
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(MESSAGE, "P0001"))).isNull();
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(MESSAGE))).isNull();
        assertThat(QuarantineOrigin.siblingRefusalMessage(new RuntimeException(MESSAGE))).isNull();
    }

    @Test
    void theMarkerIsTheTextTheSqlBodiesRaise() throws Exception {
        String xml = xml();
        // six bodies carry the first refusal: three pre-drop, three post-drop
        assertThat(count(xml, QuarantineOrigin.SIBLING_NOT_QUARANTINE_MARKER)).isEqualTo(6);
        // only the three pre-drop bodies can meet a chunk that carries the name of another collection (post-drop a chunk has no name column); each has a forward body and a rollback
        // body, and the rollback restores vectors-085's text, which does not carry it
        assertThat(count(xml, QuarantineOrigin.SIBLING_NAME_HELD_MARKER)).isEqualTo(3);
        // the era words of the first refusal are in the three pre-drop bodies only (the remedy selection reads them), never in a post-drop body
        assertThat(count(xml, QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER)).isEqualTo(3);
        // round 7 (R1): the held-name probe reads nexus.chunks only. The canary query ring and the orphaned-at table are not probed: the live ring writer never restamps on the name key
        // (vectors-078-8 form A) and an orphaned-at row has a foreign key to a chunk of the same name and id, so the chunk arm sees it. The probe is one SELECT per pre-drop body (three).
        assertThat(count(xml, "AND ch.collection_id IS DISTINCT FROM v_sibling_id")).as("one chunk-only probe per pre-drop body").isEqualTo(3);
        assertThat(count(xml, "FROM nexus.canary_query_ring r")).as("no ring arm").isZero();
        assertThat(count(xml, "FROM nexus.chunk_orphaned_at o")).as("no orphaned-at arm").isZero();
        // round 7 (R2): no refusal names a command that fails on the row it is written for: nx collection info lists only collections that hold a chunk, so it cannot see a chunkless row
        assertThat(count(xml, "nx collection info %")).as("no message asks for nx collection info").isZero();
        assertThat(count(xml, "check it has no documents")).isZero();
    }

    private static final String HELD_MESSAGE = "gc_quarantine_orphans: the " + QuarantineOrigin.SIBLING_NAME_HELD_MARKER
        + ": chunks of a collection other than the sibling still name quarantine-c; nothing moved";

    @Test
    void theHeldRefusal_isRecognisedBySiblingRefusalMessage() {
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(HELD_MESSAGE, "22023"))).isEqualTo(HELD_MESSAGE);
        var wrapped = new RuntimeException("wrapper", new IllegalStateException("outer", new SQLException(HELD_MESSAGE, "22023")));
        assertThat(QuarantineOrigin.siblingRefusalMessage(wrapped)).isEqualTo(HELD_MESSAGE);
    }

    @Test
    void siblingRefusalMessage_recognisesTheFirstRefusalToo_andNothingElse() {
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(MESSAGE, "22023"))).isEqualTo(MESSAGE);
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException("some_function: bad argument", "22023"))).isNull();
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(HELD_MESSAGE, "P0001"))).isNull();
        assertThat(QuarantineOrigin.siblingRefusalMessage(new SQLException(HELD_MESSAGE))).isNull();
        assertThat(QuarantineOrigin.siblingRefusalMessage(null)).isNull();
    }

    @Test
    void thePostDropFirstRefusal_isAnsweredWithTheRenameRemedy() {
        String remedy = QuarantineOrigin.siblingRefusalRemedy(MESSAGE);
        assertThat(remedy).isEqualTo(QuarantineOrigin.SIBLING_NOT_QUARANTINE_REMEDY);
        // post-drop a rename frees the name for good, so it is the first thing offered; the delete wording is the honest one (W2)
        assertThat(remedy).contains("nx collection rename --force-prefix-change").contains("reports the collection not found").contains("holds no chunks")
            .contains("nx collection delete").contains("removes no vectors")
            .doesNotContain("loses nothing").doesNotContain("P4.1 name-column drop");
        // round 7 (R2): nx collection info cannot see a chunkless row, so no check is named; what delete removes is said instead
        assertThat(remedy).doesNotContain("nx collection info").doesNotContain("has no documents")
            .contains("catalog documents").contains("aspects").contains("highlights").contains("topics").contains("quarantined copies");
    }

    @Test
    void thePreDropFirstRefusal_isAnsweredWithThePreDropRemedy() {
        String remedy = QuarantineOrigin.siblingRefusalRemedy(PRE_DROP_MESSAGE);
        assertThat(remedy).isEqualTo(QuarantineOrigin.SIBLING_NOT_QUARANTINE_PRE_DROP_REMEDY);
        // round 7 (R3): pre-drop the rename comes first (rename it away); if the move then refuses with the held-name message the chunks still carry the name until the drop, which is named exactly (W1)
        assertThat(remedy).contains("rename it away").contains("nx collection rename --force-prefix-change").contains("held-name message")
            .contains("RDR-229 P4.1 name-column drop").contains("held, not yet released")
            .contains("nx collection delete").contains("reports the collection not found").contains("holds no chunks").contains("removes no vectors")
            .contains("gate3_latch").contains("name_key_drop_move").contains("the only way to free the name before the drop")
            .doesNotContain("a rename does not free the name").doesNotContain("loses nothing").doesNotContain("the RDR-229 drop move");
        // no check that a chunkless row cannot pass (R2); delete is not lossless: it takes what the collection owns besides chunks (W2)
        assertThat(remedy).doesNotContain("nx collection info").doesNotContain("has no documents")
            .contains("catalog documents").contains("aspects").contains("highlights").contains("topics").contains("quarantined copies");
    }

    @Test
    void theHeldRefusal_isAnsweredWithTheHeldRemedy() {
        String held = QuarantineOrigin.siblingRefusalRemedy(HELD_MESSAGE);
        assertThat(held).isEqualTo(QuarantineOrigin.SIBLING_NAME_HELD_REMEDY);
        // only a store the name-column drop has not run on raises it: renaming cannot free the name there, so rename is not offered
        assertThat(held).contains("RDR-229 P4.1 name-column drop").contains("held, not yet released").contains("nx collection delete").contains("deletes its chunks")
            .contains("catalog documents").contains("quarantined copies").doesNotContain("--force-prefix-change").doesNotContain("the RDR-229 drop move")
            .doesNotContain("canary").doesNotContain("orphaned-at").doesNotContain("nx collection info");
    }

    @Test
    void aNullOrUnrelatedMessage_getsThePostDropRemedy_theOneThatNeedsNoEraWords() {
        assertThat(QuarantineOrigin.siblingRefusalRemedy(null)).isEqualTo(QuarantineOrigin.SIBLING_NOT_QUARANTINE_REMEDY);
    }

    private static String xml() throws Exception {
        return new String(QuarantineOrigin.class.getResourceAsStream("/db/changelog/vectors-099-rdr229-p4g-quarantine-mover-refuse.xml").readAllBytes());
    }

    private static int count(String text, String needle) {
        return text.split(java.util.regex.Pattern.quote(needle), -1).length - 1;
    }
}
