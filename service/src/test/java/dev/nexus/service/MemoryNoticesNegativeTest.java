// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4): the memory writes that post nothing, each for its reason (RDR-264 "Writes that post
 * nothing"): access tracking on a read, the rollup mark of {@code insertSummary}, and {@code reap} (it removes rows a
 * quarantine already hid, whose delete notice went out then). Each leaves the notice count where it was, and the
 * listener on the transaction sees no tuple statement from them.
 */
class MemoryNoticesNegativeTest extends MemoryNoticeHarness {

    private static final OffsetDateTime OLD = OffsetDateTime.now(ZoneOffset.UTC).minusDays(30);

    @Test
    void readsThatTrackAccessPostNothing() {
        String t = tenant();
        String a = title("read");
        repo.upsert(t, "threads", a, "alpha bravo charlie delta", "", null, null, null);
        int before = notices(t, "threads").size();

        assertThat(repo.findByTitle(t, "threads", a, true)).isPresent();
        repo.listEntries(t, "threads", null);
        repo.getAll(t, "threads");
        repo.search(t, "alpha", "threads", true);

        assertThat(notices(t, "threads")).hasSize(before);
        assertThat(probe.attempts).as("no notice insert was attempted by a read").hasSize(1);
    }

    @Test
    void theRollupMarkOfInsertSummaryAndTheReapPostNothingBeyondTheEarlierExpire() {
        String t = tenant();
        String a = title("rollup");
        long id = imports.importRow(t, "threads", a, "original " + a, "t", null, null, 1, OLD, 0, null);
        assertThat(repo.expire(t).quarantinedIds()).containsExactly(id);
        int afterExpire = notices(t, "threads").size();   // the import's upsert and the expire's delete
        assertThat(afterExpire).isEqualTo(2);

        repo.insertSummary(t, "threads", "summary of " + a, List.of(id), "m", null);
        assertThat(repo.reap(t)).containsExactly(id);

        assertThat(notices(t, "threads")).as("insertSummary's mark and the reap post nothing").hasSize(afterExpire);
    }
}
