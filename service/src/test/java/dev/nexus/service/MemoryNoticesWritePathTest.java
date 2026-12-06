// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4): one case for each row of the RDR table "Which writes post which notices", driven
 * through its HTTP route on the real service over a real PostgreSQL, and the {@code ts} each notice carries (What {@code
 * ts} means): the stored column for a put, a merge and a put-or-merge; the client's value for an import; the row's
 * unchanged earlier value for a restore and for the delete of a quarantined or deleted row. The notices of one write are
 * compared as a set; order is asserted only across writes.
 */
class MemoryNoticesWritePathTest extends MemoryNoticeHttpHarness {

    private static final String OLD = "2026-01-01T00:00:00Z";

    private static List<String> ops(List<Notice> ns) {
        return ns.stream().map(Notice::op).toList();
    }

    @Test
    void aPutPostsAnUpsertWhoseTsIsTheStoredColumn() {
        String a = unique("put");

        put("threads", a);

        var n = noticesOf("threads", a);
        assertThat(ops(n)).containsExactly("upsert");
        assertThat(n.get(0).ts()).isEqualTo(rowTs("threads", a));
    }

    @Test
    void aPutThenADeleteWithNoWriteBetweenGiveTheSameTsAndDifferentTupleIds() {
        String a = unique("putdel");
        put("threads", a);

        Resp d = delete(null, "/v1/memory/delete?project=threads&title=" + a, null);

        assertThat(d.status()).as(d.raw()).isEqualTo(200);
        assertThat(d.json().get("deleted").asBoolean()).isTrue();
        var n = noticesOf("threads", a);
        assertThat(ops(n)).containsExactlyInAnyOrder("upsert", "delete");
        assertThat(n.get(0).ts()).as("the delete's ts is the row's last timestamp, not the time of the delete")
            .isEqualTo(n.get(1).ts());
        assertThat(n.get(0).id()).isNotEqualTo(n.get(1).id());
    }

    @Test
    void aDeleteThatFoundNoRowPostsNothing() {
        String a = unique("nodel");

        Resp d = delete(null, "/v1/memory/delete?project=threads&title=" + a, null);

        assertThat(d.json().get("deleted").asBoolean()).isFalse();
        assertThat(noticesOf("threads", a)).isEmpty();
    }

    @Test
    void aDeleteByIdPostsADeleteOfThatRowsTitle() {
        String a = unique("delid");
        long id = put("asks", a);

        Resp d = delete(null, "/v1/memory/delete?id=" + id, null);

        assertThat(d.status()).as(d.raw()).isEqualTo(200);
        assertThat(ops(noticesOf("asks", a))).containsExactlyInAnyOrder("upsert", "delete");
    }

    @Test
    void aPutWithReplacesPostsADeleteOfTheReplacedTitleAndAnUpsertOfTheNewOne() {
        String old = unique("old");
        String neu = unique("new");
        put("threads", old);
        String oldTs = rowTs("threads", old);

        put("threads", neu, "replacement", old, null);

        var oldNotices = noticesOf("threads", old);
        assertThat(ops(oldNotices)).containsExactlyInAnyOrder("upsert", "delete");
        assertThat(oldNotices).extracting(Notice::ts).as("the replaced row keeps its timestamp").containsOnly(oldTs);
        var newNotices = noticesOf("threads", neu);
        assertThat(ops(newNotices)).containsExactly("upsert");
        assertThat(newNotices.get(0).ts()).isEqualTo(rowTs("threads", neu));
    }

    @Test
    void aPutOrMergeThatInsertsPostsAnUpsertOfTheTitle() {
        String a = unique("pom-ins");

        Resp r = post(null, "/v1/memory/put_or_merge", Map.of("project", "threads", "title", a,
            "content", "wholly distinct vocabulary " + a));

        assertThat(r.text("action")).as(r.raw()).isEqualTo("inserted");
        assertThat(ops(noticesOf("threads", a))).containsExactly("upsert");
    }

    @Test
    void aPutOrMergeThatMergesPostsAnUpsertOfTheBestMatchTitleNotTheRequestedOne() {
        String best = unique("pom-best");
        String requested = unique("pom-req");
        String words = "alpha bravo charlie delta echo foxtrot golf hotel india juliet";
        put("threads", best, words, null, null);
        String before = rowTs("threads", best);

        Resp r = post(null, "/v1/memory/put_or_merge", Map.of("project", "threads", "title", requested,
            "content", words, "min_similarity", 0.5));

        assertThat(r.text("action")).as(r.raw()).isEqualTo("merged");
        assertThat(noticesOf("threads", requested)).as("the requested title was never written").isEmpty();
        var n = noticesOf("threads", best);
        assertThat(ops(n)).containsExactly("upsert", "upsert");
        assertThat(n.get(1).ts()).as("the merge stamped the row again").isEqualTo(rowTs("threads", best))
            .isNotEqualTo(before);
    }

    @Test
    void anExpireQuarantinesAndPostsADeleteWithTheRowsUnchangedTimestampAndARestoreAnUpsertWithTheSame() {
        String a = unique("exp");
        long id = importRow("threads", a, OLD, 1).json().get("id").asLong();
        String stored = rowTs("threads", a);

        Resp e = post(null, "/v1/memory/expire", Map.of());

        assertThat(e.status()).as(e.raw()).isEqualTo(200);
        var afterExpire = noticesOf("threads", a);
        assertThat(ops(afterExpire)).containsExactlyInAnyOrder("upsert", "delete");
        assertThat(afterExpire).extracting(Notice::ts).containsOnly(stored);

        Resp restored = post(null, "/v1/memory/" + id + "/restore", Map.of());

        assertThat(restored.json().get("restored").asBoolean()).as(restored.raw()).isTrue();
        var afterRestore = noticesOf("threads", a);
        assertThat(ops(afterRestore)).containsExactlyInAnyOrder("upsert", "delete", "upsert");
        assertThat(afterRestore).extracting(Notice::ts).as("a restore keeps the row's old timestamp").containsOnly(stored);
    }

    @Test
    void aRestoreThatFindsNothingPostsNothing() {
        String a = unique("norestore");
        long id = put("threads", a);
        int before = noticesOf("threads", a).size();

        Resp r = post(null, "/v1/memory/" + id + "/restore", Map.of());

        assertThat(r.json().get("restored").asBoolean()).isFalse();
        assertThat(noticesOf("threads", a)).hasSize(before);
    }

    @Test
    void aMergePostsAnUpsertOfTheKeptTitleAndADeleteOfEachDeletedTitle() {
        String keep = unique("keep");
        String gone1 = unique("gone1");
        String gone2 = unique("gone2");
        long keepId = put("threads", keep);
        long g1 = put("threads", gone1);
        long g2 = put("threads", gone2);

        Resp m = post(null, "/v1/memory/merge", Map.of("keep_id", keepId, "delete_ids", List.of(g1, g2),
            "merged_content", "merged"));

        assertThat(m.status()).as(m.raw()).isEqualTo(204);
        var kept = noticesOf("threads", keep);
        assertThat(ops(kept)).containsExactly("upsert", "upsert");
        assertThat(kept.get(1).ts()).isEqualTo(rowTs("threads", keep));
        assertThat(ops(noticesOf("threads", gone1))).containsExactlyInAnyOrder("upsert", "delete");
        assertThat(ops(noticesOf("threads", gone2))).containsExactlyInAnyOrder("upsert", "delete");
    }

    @Test
    void anImportPostsAnUpsertWhoseTsIsTheClientsValue() {
        String a = unique("imp");

        Resp r = importRow("threads", a, "2026-05-15T08:30:00.123456Z", null);

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        var n = noticesOf("threads", a);
        assertThat(ops(n)).containsExactly("upsert");
        assertThat(n.get(0).ts()).isEqualTo("2026-05-15T08:30:00.123456Z").isEqualTo(rowTs("threads", a));
    }

    @Test
    void anImportOverAnExistingRowThatChangesNothingStillPostsAnUpsert() {
        String a = unique("imp-same");
        importRow("threads", a, OLD, null);

        importRow("threads", a, OLD, null);

        assertThat(ops(noticesOf("threads", a))).containsExactly("upsert", "upsert");
    }

    @Test
    void anImportBatchPostsAnUpsertForEachThreadsAndAsksRowAndNothingForOtherProjects() {
        String t1 = unique("b-t1");
        String t2 = unique("b-t2");
        String as = unique("b-as");
        String other = unique("b-other");
        List<Map<String, Object>> rows = List.of(
            row("threads", t1), row("threads", t2), row("asks", as), row("rdr-264", other));

        Resp r = post(null, "/v1/memory/import_batch", Map.of("rows", rows));

        assertThat(r.status()).as(r.raw()).isEqualTo(200);
        assertThat(noticesOf("threads", t1)).hasSize(1);
        assertThat(noticesOf("threads", t2)).hasSize(1);
        assertThat(noticesOf("asks", as)).hasSize(1);
        assertThat(noticesOf("threads", other)).isEmpty();
        assertThat(noticesOf("asks", other)).isEmpty();
        assertThat(noticesOf("threads", t1).get(0).ts()).isEqualTo(rowTs("threads", t1));
    }

    private static Map<String, Object> row(String project, String title) {
        return Map.of("project", project, "title", title, "content", "batched " + title, "timestamp", OLD);
    }
}
