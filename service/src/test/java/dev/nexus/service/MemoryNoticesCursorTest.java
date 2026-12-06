// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import dev.nexus.service.db.MemoryNotices.Change;
import dev.nexus.service.db.MemoryNotices.Op;
import dev.nexus.service.db.TupleRepository;
import org.junit.jupiter.api.Test;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static dev.nexus.service.jooq.nexus.Tables.TUPLES;
import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-264 Step 4 (bead nexus-mm7xj.4), what a reader of the notice subspace sees: a notice past its retention is not
 * returned; a notice whose transaction commits after a later write's has an earlier {@code created_at}, so a since-cursor
 * read passes it and a read from the cursor minus 60 seconds returns it; the reads return rows in {@code (created_at,
 * id)} order and a page is at most 300. (The reader's own page budget and re-list scenarios are the consumer's, in
 * Activation Step 2.) No test sleeps: the held transaction is a latch, and a retention is moved in SQL.
 */
class MemoryNoticesCursorTest extends MemoryNoticeHarness {

    private static final String THREADS = "notice/memory/threads";

    private List<TupleRepository.TupleRow> read(String t, TupleRepository.ReadCursor since) {
        return tuples.rdp(t, THREADS, Map.of(), 1000, since);
    }

    @Test
    void aNoticePastItsRetentionIsNotReturned() {
        String t = tenant();
        repo.upsert(t, "threads", title("ret"), "c", "", null, null, null);
        assertThat(read(t, null)).hasSize(1);

        scope.withTenant(t, ctx -> ctx.update(TUPLES).set(TUPLES.EXPIRES_AT, OffsetDateTime.now(ZoneOffset.UTC).minusSeconds(1))
            .where(TUPLES.TENANT_ID.eq(t)).and(TUPLES.SUBSPACE.eq(THREADS)).execute());

        assertThat(read(t, null)).as("the expired notice is invisible to a read").isEmpty();
    }

    @Test
    void aNoticeCommittedAfterALaterWriteIsSkippedByTheCursorAndFoundBySixtySecondsBefore() throws Exception {
        String t = tenant();
        String held = title("held");
        String later = title("later");
        CountDownLatch inserted = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        Thread holder = new Thread(() -> scope.withTenant(t, ctx -> {
            notices.post(ctx, t, List.of(new Change("threads", held, Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC))));
            inserted.countDown();
            try {
                release.await(60, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            return null;
        }));
        holder.start();
        assertThat(inserted.await(60, TimeUnit.SECONDS)).isTrue();

        repo.upsert(t, "threads", later, "c", "", null, null, null);   // commits while the first transaction is still open
        var seen = read(t, null);
        assertThat(seen).as("only the committed notice is visible").hasSize(1);
        var cursor = new TupleRepository.ReadCursor(seen.get(0).createdAt(), seen.get(0).id());

        release.countDown();
        holder.join(60_000);

        assertThat(read(t, cursor)).as("the since cursor passes the late notice for good").isEmpty();
        var back = new TupleRepository.ReadCursor(seen.get(0).createdAt().minusSeconds(60), new byte[32]);
        var again = read(t, back);
        assertThat(again).as("a read from the cursor minus 60 s returns both").hasSize(2);
        assertThat(notices(t, "threads").stream().map(Notice::title).toList())
            .as("(created_at, id) order: the held notice's stamp is the earlier").containsExactly(held, later);
        assertThat(again.get(0).createdAt()).isBeforeOrEqualTo(again.get(1).createdAt());
    }

    @Test
    void anAscendingReadReturnsPagesOfAtMostThreeHundredInOrder() {
        String t = tenant();
        for (int tx = 0; tx < 3; tx++) {
            int base = tx * 250;
            scope.withTenant(t, ctx -> {
                List<Change> batch = new ArrayList<>();
                for (int i = 0; i < 250; i++) {
                    batch.add(new Change("threads", "page-" + (base + i), Op.UPSERT, OffsetDateTime.now(ZoneOffset.UTC)));
                }
                notices.post(ctx, t, batch);
                return null;
            });
        }
        List<TupleRepository.TupleRow> all = new ArrayList<>();
        TupleRepository.ReadCursor cursor = null;
        int pages = 0;
        while (true) {
            var page = read(t, cursor);
            assertThat(page.size()).as("a page is at most 300").isLessThanOrEqualTo(300);
            all.addAll(page);
            pages++;
            if (page.size() < 300) {
                break;
            }
            var last = page.get(page.size() - 1);
            cursor = new TupleRepository.ReadCursor(last.createdAt(), last.id());
        }

        assertThat(all).hasSize(750);
        assertThat(pages).isEqualTo(3);
        for (int i = 1; i < all.size(); i++) {
            var a = all.get(i - 1);
            var b = all.get(i);
            boolean ordered = a.createdAt().isBefore(b.createdAt())
                || (a.createdAt().isEqual(b.createdAt())
                    && HexFormat.of().formatHex(a.id()).compareTo(HexFormat.of().formatHex(b.id())) < 0);
            assertThat(ordered).as("row %d follows row %d in (created_at, id) order", i, i - 1).isTrue();
        }
        assertThat(all).extracting(r -> HexFormat.of().formatHex(r.id())).doesNotHaveDuplicates();
    }
}
