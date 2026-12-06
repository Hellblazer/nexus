// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.MemoryImports.ImportRow;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Consumer;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4, test 15): every memory write path of the census once, and for each the guarantee a
 * reader relies on: every committed write that changed what a {@code threads} or {@code asks} row looks like (a row
 * added, removed, hidden, restored, or with another content, tag set or timestamp) leaves at least one notice that
 * names its title. The change is measured by a before-and-after snapshot of the rows, not by what the path says it did, so
 * a path that changes a row it forgot to announce fails here. The exceptions (a failed insert, the cap, the write limit,
 * the tenant import, the by-design list) are tested where they are, with their own line or reconcile notice.
 */
class MemoryNoticesCensusWideTest extends MemoryNoticeHarness {

    private static final OffsetDateTime OLD = OffsetDateTime.now(ZoneOffset.UTC).minusDays(30);

    /** project/title to a fingerprint of everything a read shows, plus the quarantine stamp. */
    private Map<String, String> snapshot(String t) {
        Map<String, String> out = new LinkedHashMap<>();
        scope.withTenant(t, ctx -> {
            ctx.select(MEMORY.PROJECT, MEMORY.TITLE, MEMORY.CONTENT, MEMORY.TAGS, MEMORY.TIMESTAMP, MEMORY.QUARANTINED_AT)
                .from(MEMORY).where(MEMORY.TENANT_ID.eq(t)).fetch()
                .forEach(r -> out.put(r.value1() + "/" + r.value2(), r.value3() + "|" + r.value4() + "|" + r.value5() + "|" + r.value6()));
            return null;
        });
        return out;
    }

    private Set<String> noticeTitles(String t) {
        Set<String> out = new HashSet<>();
        for (String project : List.of("threads", "asks")) {
            notices(t, project).stream().filter(n -> n.title() != null).forEach(n -> out.add(project + "/" + n.title()));
        }
        return out;
    }

    /** Runs {@code write}; every title whose row changed must have gained a notice. */
    private void check(String label, String t, Runnable write) {
        Map<String, String> before = snapshot(t);
        int noticesBefore = notices(t, "threads").size() + notices(t, "asks").size();
        write.run();
        Map<String, String> after = snapshot(t);
        Set<String> changed = new HashSet<>();
        for (var e : after.entrySet()) {
            if (!e.getValue().equals(before.get(e.getKey()))) {
                changed.add(e.getKey());
            }
        }
        for (String gone : before.keySet()) {
            if (!after.containsKey(gone)) {
                changed.add(gone);
            }
        }
        assertThat(changed).as(label + ": the write changed at least one row (a vacuous check proves nothing)").isNotEmpty();
        Set<String> named = new HashSet<>();
        var all = new java.util.ArrayList<>(notices(t, "threads"));
        all.addAll(notices(t, "asks"));
        assertThat(all.size()).as(label + ": it posted").isGreaterThan(noticesBefore);
        // a notice of this write names its title: titles are unique per label, so the whole subspace is searched
        named.addAll(noticeTitles(t));
        assertThat(named).as(label + ": every changed row is named by a notice").containsAll(changed);
    }

    @Test
    void everyMemoryWritePathAnnouncesEveryRowItChanges() {
        String t = tenant();
        String p = "threads";

        check("upsert", t, () -> repo.upsert(t, p, "u1", "c", "", null, null, null));
        check("upsert over an existing row", t, () -> repo.upsert(t, "asks", "u2", "c", "", null, null, null));
        check("replace", t, () -> repo.replaceMemory(t, p, "r-new", "c2", "", null, null, null, "u1"));
        check("put_or_merge inserted", t, () -> repo.putOrMerge(t, p, "pm1", "wholly separate words here", "", null, null, null, 0.99));
        check("put_or_merge merged", t, () -> {
            repo.upsert(t, p, "pm-base", "alpha bravo charlie delta echo foxtrot golf", "", null, null, null);
            repo.putOrMerge(t, p, "pm-other", "alpha bravo charlie delta echo foxtrot golf", "", null, null, null, 0.5);
        });
        long toDelete = repo.upsert(t, p, "d1", "c", "", null, null, null);
        check("delete by title", t, () -> repo.delete(t, p, "r-new"));
        check("delete by id", t, () -> repo.deleteById(t, toDelete));
        long k = repo.upsert(t, p, "m-keep", "c", "", null, null, null);
        long g = repo.upsert(t, p, "m-gone", "c", "", null, null, null);
        check("merge", t, () -> repo.mergeMemories(t, k, List.of(g), "merged"));
        long old = imports.importRow(t, p, "e1", "c", "", null, null, 1, OLD, 0, null);
        check("expire", t, () -> repo.expire(t));
        check("restore", t, () -> repo.restore(t, old));
        check("import", t, () -> imports.importRow(t, "asks", "i1", "c", "", null, null, null, OLD, 0, null));
        check("import batch", t, () -> imports.importBatch(t, List.of(
            new ImportRow(p, "b1", "c", "", null, null, null, OLD, 0, null),
            new ImportRow("asks", "b2", "c", "", null, null, null, OLD, 0, null))));
    }
}
