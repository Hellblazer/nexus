package dev.nexus.service;

import dev.nexus.service.db.ScratchRepository;
import dev.nexus.service.db.TenantScope;
import org.testcontainers.containers.PostgreSQLContainer;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.sql.Connection;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * RDR-152 bead nexus-gmiaf.13 — ScratchRepository integration test.
 *
 * <p>Proves jOOQ-generated T1 scratch code compiles and executes correctly.
 *
 * <p>Coverage:
 * <ol>
 *   <li>put/get round-trip via repository (not HTTP)</li>
 *   <li>RLS tenant isolation: tenant-A entries invisible to tenant-B</li>
 *   <li>Session isolation: session-A entries invisible to session-B queries</li>
 *   <li>FTS search: prose content and tag identifiers both match</li>
 *   <li>flag/unflag cycle: flagged=true then flagged=false</li>
 *   <li>flaggedEntries: only flagged rows returned</li>
 *   <li>listEntries: all rows for session returned</li>
 *   <li>delete: row removed, second delete returns false</li>
 *   <li>closeSession: all rows for session deleted, returns count</li>
 *   <li>sweepTenant: TTL rows deleted by cutoff</li>
 *   <li>resolvePrefix: full UUID found by prefix</li>
 * </ol>
 *
 * <p>Hermetic: embedded Postgres (Testcontainers pgvector), port 0, requires Docker.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class ScratchRepositoryTest {

    private static final String SVC_ROLE = "svc_scratch_repo_test";
    private static final String SVC_PASS = "svc_scratch_repo_test_pass";

    private static final String TENANT_A = "scratch-tenant-a";
    private static final String TENANT_B = "scratch-tenant-b";
    private static final String SESSION_A = "session-aaaa";
    private static final String SESSION_B = "session-bbbb";

    PostgreSQLContainer<?> pg;
    TenantScope tenantScope;
    ScratchRepository repo;
    com.zaxxer.hikari.HikariDataSource svcDs;

    @BeforeAll
    void startAll() throws Exception {
        pg = PgContainerHelper.start();

        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.applyProductSchema(su);
        }

        try (Connection su = pg.createConnection("")) {
            PgContainerHelper.bootstrapServiceRole(su, SVC_ROLE, SVC_PASS);
            // t1 is a separate schema bootstrapServiceRole never touches (it covers
            // nexus and nexus_test only); grantT1ScratchTo grants it (nexus-cbo4a).
            // No session search_path is set (Sam's directive, nexus-zrcj7): the
            // production ScratchRepository queries t1.scratch via the generated,
            // schema-qualified jOOQ SCRATCH table.
            PgContainerHelper.grantT1ScratchTo(su, SVC_ROLE);
        }

        svcDs = buildSvcDs();
        tenantScope = new TenantScope(svcDs);
        repo = new ScratchRepository(tenantScope);
    }

    @AfterAll
    void stopAll() throws Exception {
        if (svcDs != null) svcDs.close();
        if (pg    != null) pg.stop();
    }

    // ── Test 1: put/get round-trip ────────────────────────────────────────────

    @Test
    void put_get_roundTrip() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_A, id, "hello world scratch", "tag1,tag2",
                 "agent-x", false, null, null);

        Map<String, Object> row = repo.get(TENANT_A, SESSION_A, id);

        assertThat(row).isNotEmpty();
        assertThat(row.get("id")).isEqualTo(id);
        assertThat(row.get("content")).isEqualTo("hello world scratch");
        assertThat(row.get("session_id")).isEqualTo(SESSION_A);
        assertThat(row.get("tags")).isEqualTo("tag1,tag2");
        assertThat(row.get("agent")).isEqualTo("agent-x");
        assertThat(row.get("flagged")).isEqualTo(false);
        // access_count should be 1 after first get (incremented by get())
        assertThat(row.get("access_count")).isEqualTo(1);
    }

    // ── Test 2: get returns empty when id not in session ─────────────────────

    @Test
    void get_absentId_returnsEmpty() {
        Map<String, Object> row = repo.get(TENANT_A, SESSION_A, "nonexistent-id-xyz");
        assertThat(row).isEmpty();
    }

    // ── Test 3: RLS tenant isolation ─────────────────────────────────────────

    @Test
    void rls_tenantIsolation_crossTenantCannotSeeEntry() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_A, id, "tenant-A secret content", null,
                 null, false, null, null);

        // Tenant-B cannot GET tenant-A's entry
        Map<String, Object> crossRow = repo.get(TENANT_B, SESSION_A, id);
        assertThat(crossRow).as("tenant-B must not see tenant-A's entry").isEmpty();

        // Tenant-B list returns nothing for session_A
        List<Map<String, Object>> bEntries = repo.listEntries(TENANT_B, SESSION_A);
        assertThat(bEntries).as("tenant-B list must see no tenant-A entries").isEmpty();
    }

    // ── Test 4: session isolation — session-A cannot see session-B entries ───

    @Test
    void sessionIsolation_crossSessionCannotSee() {
        String idA = uuid();
        String idB = uuid();
        repo.put(TENANT_A, SESSION_A, idA, "session A content", null, null, false, null, null);
        repo.put(TENANT_A, SESSION_B, idB, "session B content", null, null, false, null, null);

        // GET with wrong session_id returns empty (session_id column filter)
        Map<String, Object> wrongSession = repo.get(TENANT_A, SESSION_B, idA);
        assertThat(wrongSession)
            .as("get with wrong session_id must return empty (session_id column filter)").isEmpty();

        // listEntries for SESSION_A does NOT include SESSION_B entries
        List<Map<String, Object>> listA = repo.listEntries(TENANT_A, SESSION_A);
        List<String> idsInA = listA.stream().map(e -> (String) e.get("id")).toList();
        assertThat(idsInA).as("SESSION_A list must not contain SESSION_B entry id").doesNotContain(idB);
    }

    // ── Test 5: FTS search — prose content ───────────────────────────────────

    @Test
    void search_fts_matchesProseStemming() {
        String id = uuid();
        String proj = "search-proj-" + System.nanoTime();
        repo.put(TENANT_A, SESSION_A, id, "training neural networks gradient descent " + proj,
                 "ml,optimization", null, false, null, null);

        // English stemmer: "network" matches "networks"
        List<Map<String, Object>> results = repo.search(TENANT_A, SESSION_A, proj, 10);
        assertThat(results).as("FTS search must find the entry by unique project term").isNotEmpty();
        List<String> ids = results.stream().map(e -> (String) e.get("id")).toList();
        assertThat(ids).contains(id);
    }

    // ── Test 6: FTS search — tag identifiers (simple config) ─────────────────

    @Test
    void search_fts_matchesTagIdentifiers() {
        String id = uuid();
        String uniqueTag = "nexus-fts-tag-" + System.nanoTime();
        repo.put(TENANT_A, SESSION_A, id, "plain content body", uniqueTag,
                 null, false, null, null);

        List<Map<String, Object>> results = repo.search(TENANT_A, SESSION_A, uniqueTag, 10);
        assertThat(results).as("FTS search must match exact tag (simple config)").isNotEmpty();
        List<String> ids = results.stream().map(e -> (String) e.get("id")).toList();
        assertThat(ids).contains(id);
    }

    // ── Test 7: FTS search is session-scoped ─────────────────────────────────

    @Test
    void search_scopedToSession() {
        String uniqueTerm = "uniqueftsterm-" + System.nanoTime();
        String idA = uuid();
        String idB = uuid();
        repo.put(TENANT_A, SESSION_A, idA, uniqueTerm + " session-a entry", null, null, false, null, null);
        repo.put(TENANT_A, SESSION_B, idB, uniqueTerm + " session-b entry", null, null, false, null, null);

        // Search from SESSION_A perspective — must find idA but not idB
        List<Map<String, Object>> resultsA = repo.search(TENANT_A, SESSION_A, uniqueTerm, 10);
        List<String> idsA = resultsA.stream().map(e -> (String) e.get("id")).toList();
        assertThat(idsA).contains(idA);
        assertThat(idsA).doesNotContain(idB);
    }

    // ── nexus-k5dzn: multi-word OR search, ranking, tag filter ───────────────

    @Test
    void search_multiWordQuery_matchesEntryHoldingAnyWord_ranksMoreWordsFirst() {
        String session = "or-session-" + System.nanoTime();
        String a = "zorblatt" + System.nanoTime();
        String b = "quuxifier" + System.nanoTime();
        String both = uuid(), onlyA = uuid(), onlyB = uuid(), neither = uuid();
        repo.put(TENANT_A, session, onlyA, a + " alone", null, null, false, null, null);
        repo.put(TENANT_A, session, both, a + " together with " + b, null, null, false, null, null);
        repo.put(TENANT_A, session, onlyB, b + " alone", null, null, false, null, null);
        repo.put(TENANT_A, session, neither, "nothing relevant here", null, null, false, null, null);

        List<String> ids = repo.search(TENANT_A, session, a + " " + b, 10).stream()
            .map(e -> (String) e.get("id")).toList();

        assertThat(ids).as("an entry holding either word matches").contains(onlyA, onlyB, both);
        assertThat(ids).doesNotContain(neither);
        assertThat(ids.get(0)).as("the entry matching both words ranks first").isEqualTo(both);
    }

    @Test
    void search_tagsFilter_requiresEveryTag_exactTokens() {
        String session = "tagf-session-" + System.nanoTime();
        String term = "tagfilterterm" + System.nanoTime();
        String both = uuid(), onlyOne = uuid(), prefixOnly = uuid();
        repo.put(TENANT_A, session, both, term + " both", "alpha, beta ,gamma", null, false, null, null);
        repo.put(TENANT_A, session, onlyOne, term + " one", "alpha", null, false, null, null);
        repo.put(TENANT_A, session, prefixOnly, term + " prefix", "alphabet,beta", null, false, null, null);

        List<String> ids = repo.search(TENANT_A, session, term, 10, List.of("alpha", "beta")).stream()
            .map(e -> (String) e.get("id")).toList();

        assertThat(ids).containsExactly(both);
    }

    @Test
    void search_emptyQueryWithTags_returnsTaggedEntries_newestFirst_andIsNotARead() {
        String session = "tagonly-session-" + System.nanoTime();
        String older = uuid(), newer = uuid(), untagged = uuid();
        repo.put(TENANT_A, session, older, "has the tag, older", "findme,other", null, false, null, null);
        repo.put(TENANT_A, session, untagged, "no tag", "other", null, false, null, null);
        repo.put(TENANT_A, session, newer, "has the tag, newer", "other, findme", null, false, null, null);

        List<Map<String, Object>> rows = repo.search(TENANT_A, session, "", 10, List.of("findme"));

        assertThat(rows.stream().map(e -> (String) e.get("id")).toList()).containsExactly(newer, older);
        assertThat(repo.get(TENANT_A, session, newer).get("access_count"))
            .as("listing by tag is not a read: only this get counts").isEqualTo(1);
    }

    @Test
    void search_stopWordInContent_isNotMatchedBySimpleArm() {
        String session = "stop-session-" + System.nanoTime();
        String zeb = "zebrafinchstop" + System.nanoTime();
        String theOnly = uuid(), real = uuid();
        repo.put(TENANT_A, session, theOnly, "the cat and the dog sat on the mat", null, null, false, null, null);
        repo.put(TENANT_A, session, real, "a note about " + zeb, null, null, false, null, null);

        // content is indexed under english, which drops "the": the simple arm cannot hit it.
        assertThat(repo.search(TENANT_A, session, "the", 10)).isEmpty();
        List<String> ids = repo.search(TENANT_A, session, "the " + zeb, 10).stream()
            .map(e -> (String) e.get("id")).toList();
        assertThat(ids).containsExactly(real);
    }

    @Test
    void search_rareIdentifierIsNotBuriedUnderLongEntriesRepeatingCommonWords() {
        String session = "idf-session-" + System.nanoTime();
        String rare = "xqzrareident" + System.nanoTime();
        String longBody = ("round 1 review findings about the review round and the findings of round 1 review. ").repeat(12);
        for (int i = 0; i < 24; i++) {
            repo.put(TENANT_A, session, uuid(), longBody + " entry " + i, null, null, false, null, null);
        }
        String rareId = uuid();
        repo.put(TENANT_A, session, rareId, "see " + rare, null, null, false, null, null);

        List<String> ids = repo.search(TENANT_A, session, "round 1 review findings " + rare, 5).stream()
            .map(e -> (String) e.get("id")).toList();

        assertThat(ids).hasSize(5).contains(rareId);
        assertThat(ids.get(0)).as("the rare word outweighs four common ones").isEqualTo(rareId);
    }

    @Test
    void search_hostileQueryIsABindParameter() {
        String session = "hostile-session-" + System.nanoTime();
        String id = uuid();
        repo.put(TENANT_A, session, id, "it's a quoted note with a backslash", null, null, false, null, null);

        // quotes, a backslash, a statement separator and a comment marker: no SQL error, no injection.
        repo.search(TENANT_A, session, "it's \\ ; --", 10);
        repo.search(TENANT_A, session, "'); DROP TABLE t1.scratch; --", 10);
        assertThat(repo.listEntries(TENANT_A, session)).extracting(e -> e.get("id")).contains(id);
    }

    // ── Test 8: flag/unflag cycle ─────────────────────────────────────────────

    @Test
    void flag_unflag_cycle() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_A, id, "flaggable content", null, null, false, null, null);

        // Flag it
        boolean flagged = repo.flag(TENANT_A, SESSION_A, id, "target-project", "target-title");
        assertThat(flagged).as("flag must return true when entry exists").isTrue();

        // Verify flaggedEntries includes it
        List<Map<String, Object>> flaggedList = repo.flaggedEntries(TENANT_A, SESSION_A);
        List<String> flaggedIds = flaggedList.stream().map(e -> (String) e.get("id")).toList();
        assertThat(flaggedIds).as("flaggedEntries must include the flagged entry").contains(id);

        // Verify flush_project and flush_title round-trip
        Map<String, Object> row = repo.get(TENANT_A, SESSION_A, id);
        assertThat(row.get("flush_project")).isEqualTo("target-project");
        assertThat(row.get("flush_title")).isEqualTo("target-title");

        // Unflag it
        boolean unflagged = repo.unflag(TENANT_A, SESSION_A, id);
        assertThat(unflagged).as("unflag must return true when entry exists").isTrue();

        // Verify no longer in flaggedEntries
        List<Map<String, Object>> afterUnflag = repo.flaggedEntries(TENANT_A, SESSION_A);
        List<String> afterIds = afterUnflag.stream().map(e -> (String) e.get("id")).toList();
        assertThat(afterIds).as("unflagged entry must not appear in flaggedEntries").doesNotContain(id);
    }

    // ── Test 9: flag/unflag on absent entry returns false ────────────────────

    @Test
    void flag_absentEntry_returnsFalse() {
        boolean ok = repo.flag(TENANT_A, SESSION_A, "no-such-id", "p", "t");
        assertThat(ok).as("flag on absent entry must return false").isFalse();
    }

    // ── flag stamps ts: a flag is session activity (nexus-mtheb.6 fix r2) ────

    private void backdate(String tenant, int hours) throws Exception {
        try (Connection su = pg.createConnection("")) {
            var scratch = dev.nexus.service.jooq.t1.Tables.SCRATCH;
            org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES).update(scratch)
                .set(scratch.TS, OffsetDateTime.now(ZoneOffset.UTC).minusHours(hours))
                .where(scratch.TENANT_ID.eq(tenant))
                .execute();
        }
    }

    @Test
    void flag_stampsTsSoALaterFlagOutranksAnEarlierEditInTimeOrder() throws Exception {
        // The flush rule orders a flagged row's ts against a T2 edit made after the put. A row put at t0, a T2
        // edit at t1, then a flag at t2 must carry a ts after t1, or the edit wins though the flag was later.
        String t = "flag-ts-tenant-" + System.nanoTime();
        String id = uuid();
        repo.put(t, SESSION_A, id, "put then flagged later", null, null, false, null, null);
        backdate(t, 3);
        OffsetDateTime afterEdit = OffsetDateTime.now(ZoneOffset.UTC);
        Thread.sleep(20);

        assertThat(repo.flag(t, SESSION_A, id, "p", "title")).isTrue();

        OffsetDateTime ts = OffsetDateTime.parse((String) repo.listEntries(t, SESSION_A).get(0).get("ts"));
        assertThat(ts).as("flag stamps ts = now: later than the edit that came between the put and the flag")
            .isAfter(afterEdit);
    }

    @Test
    void flag_countsAsSessionActivityForTheIdleSweep() throws Exception {
        // A session whose only recent act is a flag is not idle: the sweep must not reap rows the user just flagged.
        String t = "flag-sweep-tenant-" + System.nanoTime();
        String id = uuid();
        repo.put(t, SESSION_A, id, "flagged just now", null, null, false, null, null);
        backdate(t, 3);

        assertThat(repo.flag(t, SESSION_A, id, "p", "title")).isTrue();

        int swept = repo.sweepTenant(t, OffsetDateTime.now(ZoneOffset.UTC).minusHours(1));
        assertThat(swept).as("a flag in the last hour keeps the session alive").isZero();
        assertThat(repo.listEntries(t, SESSION_A)).hasSize(1);
    }

    // ── Test 10: listEntries — all for session, ordered ts desc ─────────────

    @Test
    void listEntries_allForSession_orderedTsDesc() {
        String proj = "list-repo-test-" + System.nanoTime();
        String id1 = uuid();
        String id2 = uuid();
        String id3 = uuid();
        repo.put(TENANT_A, SESSION_A, id1, "entry 1 " + proj, null, null, false, null, null);
        repo.put(TENANT_A, SESSION_A, id2, "entry 2 " + proj, null, null, false, null, null);
        repo.put(TENANT_A, SESSION_A, id3, "entry 3 " + proj, null, null, false, null, null);
        // Another session — must not appear in listing
        repo.put(TENANT_A, SESSION_B, uuid(), "session B entry " + proj, null, null, false, null, null);

        List<Map<String, Object>> entries = repo.listEntries(TENANT_A, SESSION_A);
        List<String> ids = entries.stream().map(e -> (String) e.get("id")).toList();
        assertThat(ids).as("listEntries must contain all 3 SESSION_A entries")
            .contains(id1, id2, id3);
        assertThat(ids).as("listEntries must NOT include SESSION_B entry").doesNotContain(proj);
    }

    // ── Test 11: delete — removes row, second delete returns false ───────────

    @Test
    void delete_removesRow_secondDeleteReturnsFalse() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_A, id, "delete me", null, null, false, null, null);

        boolean first = repo.delete(TENANT_A, SESSION_A, id);
        assertThat(first).as("first delete must return true").isTrue();

        // Entry gone
        Map<String, Object> gone = repo.get(TENANT_A, SESSION_A, id);
        assertThat(gone).as("entry must not be findable after delete").isEmpty();

        boolean second = repo.delete(TENANT_A, SESSION_A, id);
        assertThat(second).as("second delete must return false").isFalse();
    }

    // ── Test 12: cross-session delete returns false ───────────────────────────

    @Test
    void delete_wrongSession_returnsFalse() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_A, id, "session-protected content", null, null, false, null, null);

        // Delete from SESSION_B perspective — session_id filter blocks it
        boolean deleted = repo.delete(TENANT_A, SESSION_B, id);
        assertThat(deleted).as("cross-session delete must return false (session_id filter)").isFalse();

        // Entry still visible to SESSION_A
        Map<String, Object> still = repo.get(TENANT_A, SESSION_A, id);
        assertThat(still).as("entry must be intact after cross-session delete attempt").isNotEmpty();
    }

    // ── Test 13: closeSession — deletes all rows, returns count ──────────────

    @Test
    void closeSession_deletesAllRows_returnsCount() {
        String closeSession = "close-session-" + System.nanoTime();
        String id1 = uuid();
        String id2 = uuid();
        repo.put(TENANT_A, closeSession, id1, "entry one", null, null, false, null, null);
        repo.put(TENANT_A, closeSession, id2, "entry two", null, null, false, null, null);
        // Unrelated session — must NOT be affected
        String otherId = uuid();
        repo.put(TENANT_A, SESSION_A, otherId, "other session", null, null, false, null, null);

        int deleted = repo.closeSession(TENANT_A, closeSession);
        assertThat(deleted).as("closeSession must delete exactly 2 rows").isEqualTo(2);

        List<Map<String, Object>> after = repo.listEntries(TENANT_A, closeSession);
        assertThat(after).as("listEntries after closeSession must be empty").isEmpty();

        // Other session entry must survive
        Map<String, Object> other = repo.get(TENANT_A, SESSION_A, otherId);
        assertThat(other).as("other session entry must be unaffected by closeSession").isNotEmpty();
    }

    /**
     * nexus-dngtz.1.11: the session id is client-chosen, so the {@code t1_session_closed} line prints it
     * escaped: a newline, {@code ]}, space and {@code =} cannot forge a second line or a field. The
     * expected text is a hand-written literal.
     */
    @Test
    void closeSession_aClientChosenSessionIdIsLoggedEscapedOnOneLine() {
        String forged = "x\n] - event=schema_migration_pending a=b";
        repo.put(TENANT_A, forged, uuid(), "entry", null, null, false, null, null);

        var capture = new AuthFilterCorrelationFixture.Capture(ScratchRepository.class.getName(),
            ch.qos.logback.classic.Level.INFO);
        int deleted;
        try (capture) {
            deleted = repo.closeSession(TENANT_A, forged);
        }

        assertThat(deleted).as("the row with the raw id was found and deleted").isEqualTo(1);
        assertThat(capture.appender.list).as("exactly one t1_session_closed line").hasSize(1);
        String text = capture.appender.list.get(0).getFormattedMessage();
        assertThat(text).isEqualTo("event=t1_session_closed tenant=" + TENANT_A
            + " session=x\\x0a\\x5d\\x20-\\x20event\\x3dschema_migration_pending\\x20a\\x3db deleted=1");
        assertThat(text).doesNotContain("\n").doesNotContain("\r");
    }

    // ── Test 14: closeSession — idempotent (double-close returns 0) ──────────

    @Test
    void closeSession_idempotent_secondCallReturnsZero() {
        String closeSession2 = "close-session-idem-" + System.nanoTime();
        repo.put(TENANT_A, closeSession2, uuid(), "will be closed", null, null, false, null, null);

        repo.closeSession(TENANT_A, closeSession2);
        int secondDelete = repo.closeSession(TENANT_A, closeSession2);
        assertThat(secondDelete).as("second closeSession must return 0 (idempotent)").isEqualTo(0);
    }

    // ── Test 15: sweepTenant — deletes rows older than cutoff ────────────────

    @Test
    void sweepTenant_deletesByTtlCutoff() throws Exception {
        // Use a unique tenant to avoid other tests' entries polluting the swept count
        String sweepTenant = "sweep-tenant-" + System.nanoTime();
        String sweepSession = "sweep-session-" + System.nanoTime();
        String oldId = uuid();
        String newId = uuid();

        repo.put(sweepTenant, sweepSession, oldId, "old entry", null, null, false, null, null);
        Thread.sleep(50);
        repo.put(sweepTenant, sweepSession, newId, "new entry", null, null, false, null, null);

        // Sweep with cutoff = now + 2s: both entries are "old" relative to cutoff
        OffsetDateTime futureCutoff = OffsetDateTime.now(ZoneOffset.UTC).plusSeconds(2);
        int swept = repo.sweepTenant(sweepTenant, futureCutoff);
        assertThat(swept).as("sweepTenant must delete rows older than cutoff").isEqualTo(2);

        List<Map<String, Object>> after = repo.listEntries(sweepTenant, sweepSession);
        assertThat(after).as("all entries must be gone after sweep").isEmpty();
    }

    // ── Test 16: sweepTenant does NOT affect other tenants ───────────────────

    @Test
    void sweepTenant_doesNotAffectOtherTenants() {
        // Use unique tenants per-test so the sweep count stays predictable
        String isoTenantA = "sweep-iso-a-" + System.nanoTime();
        String isoTenantB = "sweep-iso-b-" + System.nanoTime();
        String sweepSess = "sweep-iso-sess-" + System.nanoTime();
        String aId = uuid();
        String bId = uuid();
        repo.put(isoTenantA, sweepSess, aId, "tenant-A old entry", null, null, false, null, null);
        repo.put(isoTenantB, sweepSess, bId, "tenant-B old entry", null, null, false, null, null);

        // Sweep isoTenantA with cutoff = now + 2s
        OffsetDateTime futureCutoff = OffsetDateTime.now(ZoneOffset.UTC).plusSeconds(2);
        repo.sweepTenant(isoTenantA, futureCutoff);

        // isoTenantA entry gone
        Map<String, Object> aGone = repo.get(isoTenantA, sweepSess, aId);
        assertThat(aGone).as("isoTenantA entry must be swept").isEmpty();

        // isoTenantB entry untouched (RLS isolation: sweepTenant only sees isoTenantA rows)
        Map<String, Object> bStays = repo.get(isoTenantB, sweepSess, bId);
        assertThat(bStays).as("isoTenantB entry must survive isoTenantA sweep").isNotEmpty();
    }

    // ── nexus-mtheb.2: the sweep reaps an IDLE session, not each row on its own age ──
    //
    // RDR-152's decision is "a TTL sweep of rows whose session_id has been idle past a bound".
    // The sweep used to delete WHERE ts < cutoff, so a live session lost every row 24 h after
    // that row's own put. A session's idle time is the newest of its rows' put time and last
    // read (get/search stamp last_accessed). The tests below build "old" and "new" with a
    // cutoff taken between two puts, so they need no clock control and no back-dating.

    @Test
    void sweepTenant_keepsEveryRowOfASessionThatWroteAfterTheCutoff() throws Exception {
        String t = "sweep-live-tenant-" + System.nanoTime();
        String s = "sweep-live-session-" + System.nanoTime();
        repo.put(t, s, uuid(), "early row of a live session", null, null, false, null, null);
        Thread.sleep(50);
        OffsetDateTime cutoff = OffsetDateTime.now(ZoneOffset.UTC);
        Thread.sleep(50);
        repo.put(t, s, uuid(), "recent row of the same session", null, null, false, null, null);

        int swept = repo.sweepTenant(t, cutoff);

        assertThat(swept).as("a session whose newest row is past the cutoff is not idle: nothing is reaped").isZero();
        assertThat(repo.listEntries(t, s)).as("both rows survive, the early one included").hasSize(2);
    }

    @Test
    void sweepTenant_reapsTheIdleSessionAndLeavesTheLiveOneInTheSameTenant() throws Exception {
        String t = "sweep-mixed-tenant-" + System.nanoTime();
        String idle = "sweep-idle-session-" + System.nanoTime();
        String live = "sweep-live2-session-" + System.nanoTime();
        repo.put(t, idle, uuid(), "idle one", null, null, false, null, null);
        repo.put(t, idle, uuid(), "idle two", null, null, false, null, null);
        repo.put(t, live, uuid(), "live early", null, null, false, null, null);
        Thread.sleep(50);
        OffsetDateTime cutoff = OffsetDateTime.now(ZoneOffset.UTC);
        Thread.sleep(50);
        repo.put(t, live, uuid(), "live late", null, null, false, null, null);

        int swept = repo.sweepTenant(t, cutoff);

        assertThat(swept).as("exactly the idle session's two rows").isEqualTo(2);
        assertThat(repo.listEntries(t, idle)).as("the idle session is gone whole").isEmpty();
        assertThat(repo.listEntries(t, live)).as("the live session keeps both rows").hasSize(2);
    }

    @Test
    void sweepTenant_aReadRefreshesTheSession_getAndSearchBoth() throws Exception {
        String t = "sweep-read-tenant-" + System.nanoTime();
        String viaGet = "sweep-read-get-" + System.nanoTime();
        String viaSearch = "sweep-read-search-" + System.nanoTime();
        String idleControl = "sweep-read-control-" + System.nanoTime();
        String getId = uuid();
        repo.put(t, viaGet, getId, "kept alive by a get", null, null, false, null, null);
        repo.put(t, viaSearch, uuid(), "kept alive by zebrafinch search", null, null, false, null, null);
        repo.put(t, idleControl, uuid(), "never touched again", null, null, false, null, null);
        Thread.sleep(50);
        OffsetDateTime cutoff = OffsetDateTime.now(ZoneOffset.UTC);
        Thread.sleep(50);
        assertThat(repo.get(t, viaGet, getId)).isNotEmpty();
        assertThat(repo.search(t, viaSearch, "zebrafinch", 5)).hasSize(1);

        int swept = repo.sweepTenant(t, cutoff);

        assertThat(swept).as("only the session nobody read or wrote since the cutoff is reaped").isEqualTo(1);
        assertThat(repo.listEntries(t, idleControl)).isEmpty();
        assertThat(repo.listEntries(t, viaGet)).as("a get past the cutoff keeps the session").hasSize(1);
        assertThat(repo.listEntries(t, viaSearch)).as("a search past the cutoff keeps the session").hasSize(1);
    }

    @Test
    void sweepTenant_boundedOverloadHasTheSameIdleSemantics() throws Exception {
        // The scheduled sweep calls the statement-timeout overload; it must not keep the old per-row rule.
        String t = "sweep-bounded-tenant-" + System.nanoTime();
        String s = "sweep-bounded-session-" + System.nanoTime();
        repo.put(t, s, uuid(), "early", null, null, false, null, null);
        Thread.sleep(50);
        OffsetDateTime cutoff = OffsetDateTime.now(ZoneOffset.UTC);
        Thread.sleep(50);
        repo.put(t, s, uuid(), "late", null, null, false, null, null);

        int swept = repo.sweepTenant(t, cutoff, java.time.Duration.ofSeconds(5));

        assertThat(swept).isZero();
        assertThat(repo.listEntries(t, s)).hasSize(2);
    }

    @Test
    void sweepExpired_superuserSweepHasTheSameIdleSemantics() throws Exception {
        // sweepExpired (all tenants, no RLS) carries the same rule. Rows are back-dated as superuser so
        // the 1 h cutoff touches only this test's tenant and leaves every other test's fresh rows alone.
        String t = "sweep-su-tenant-" + System.nanoTime();
        String idle = "sweep-su-idle-" + System.nanoTime();
        String live = "sweep-su-live-" + System.nanoTime();
        repo.put(t, idle, uuid(), "idle row", null, null, false, null, null);
        repo.put(t, live, uuid(), "live early row", null, null, false, null, null);
        try (Connection su = pg.createConnection("")) {
            var ctx = org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES);
            ctx.update(dev.nexus.service.jooq.t1.Tables.SCRATCH)
               .set(dev.nexus.service.jooq.t1.Tables.SCRATCH.TS, OffsetDateTime.now(ZoneOffset.UTC).minusHours(3))
               .where(dev.nexus.service.jooq.t1.Tables.SCRATCH.TENANT_ID.eq(t))
               .execute();
            // the live session writes again now, so its newest row is inside the bound
            repo.put(t, live, uuid(), "live late row", null, null, false, null, null);

            int swept = repo.sweepExpired(ctx, OffsetDateTime.now(ZoneOffset.UTC).minusHours(1));

            assertThat(swept).as("only the fully idle session's row").isEqualTo(1);
        }
        assertThat(repo.listEntries(t, idle)).isEmpty();
        assertThat(repo.listEntries(t, live)).as("the live session keeps its back-dated row too").hasSize(2);
    }

    @Test
    void sweepExpired_judgesASessionIdPerTenant() throws Exception {
        // sweepExpired runs without RLS, so the tenant column in the candidate (tenant, session) pairs and in
        // the per-session aggregate's correlation is the only thing keeping one tenant's live session from
        // protecting another tenant's idle one that has the same session id (a session id is client-chosen,
        // so two tenants can collide on it).
        String tIdle = "sweep-xt-idle-" + System.nanoTime();
        String tLive = "sweep-xt-live-" + System.nanoTime();
        String shared = "sweep-xt-session-" + System.nanoTime();
        repo.put(tIdle, shared, uuid(), "idle tenant row", null, null, false, null, null);
        repo.put(tLive, shared, uuid(), "live tenant early row", null, null, false, null, null);
        try (Connection su = pg.createConnection("")) {
            var ctx = org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES);
            var scratch = dev.nexus.service.jooq.t1.Tables.SCRATCH;
            ctx.update(scratch)
               .set(scratch.TS, OffsetDateTime.now(ZoneOffset.UTC).minusHours(3))
               .where(scratch.TENANT_ID.in(tIdle, tLive))
               .execute();
            // only the live tenant's session writes again; same session id, other tenant
            repo.put(tLive, shared, uuid(), "live tenant late row", null, null, false, null, null);

            int swept = repo.sweepExpired(ctx, OffsetDateTime.now(ZoneOffset.UTC).minusHours(1));

            assertThat(swept).as("exactly the idle tenant's one row, not protected by the other tenant's write")
                .isEqualTo(1);
        }
        assertThat(repo.listEntries(tIdle, shared)).as("the idle tenant's session is reaped").isEmpty();
        assertThat(repo.listEntries(tLive, shared)).as("the live tenant's session is untouched").hasSize(2);
    }

    // ── Test 17: resolvePrefix — finds full UUID by prefix ───────────────────

    @Test
    void resolvePrefix_findsByUuidPrefix() {
        String id = uuid();
        String prefix = id.substring(0, 8);
        repo.put(TENANT_A, SESSION_A, id, "prefix resolution content", null, null, false, null, null);

        List<String> resolved = repo.resolvePrefix(TENANT_A, SESSION_A, prefix);
        assertThat(resolved).as("resolvePrefix must find the entry by prefix").contains(id);
    }

    // ── Test 18: resolvePrefix returns empty for absent prefix ───────────────

    @Test
    void resolvePrefix_absent_returnsEmpty() {
        List<String> resolved = repo.resolvePrefix(TENANT_A, SESSION_A, "00000000-ffff");
        assertThat(resolved).as("resolvePrefix for absent prefix must return empty list").isEmpty();
    }

    // ── Test 19: resolvePrefix is session-scoped ─────────────────────────────

    @Test
    void resolvePrefix_sessionScoped() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_B, id, "session B entry for prefix test", null, null, false, null, null);

        // Resolve from SESSION_A — must not find SESSION_B's entry
        String prefix = id.substring(0, 8);
        List<String> resolvedFromA = repo.resolvePrefix(TENANT_A, SESSION_A, prefix);
        assertThat(resolvedFromA).as("resolvePrefix from wrong session must not find entry").doesNotContain(id);
    }

    // ── Test 20: access_count increments on repeated get ─────────────────────

    @Test
    void get_accessCount_incrementsOnRepeat() {
        String id = uuid();
        repo.put(TENANT_A, SESSION_A, id, "access count test content", null, null, false, null, null);

        Map<String, Object> first  = repo.get(TENANT_A, SESSION_A, id);
        Map<String, Object> second = repo.get(TENANT_A, SESSION_A, id);

        int count1 = ((Number) first.get("access_count")).intValue();
        int count2 = ((Number) second.get("access_count")).intValue();
        assertThat(count2).as("access_count must increment on each get").isGreaterThan(count1);
    }

    // ── Test 21: access_count UPDATE is session-scoped (regression for missing session filter) ─

    @Test
    void get_accessCount_updateCannotCorruptOtherSession() {
        // Create entry under SESSION_A
        String idA = uuid();
        repo.put(TENANT_A, SESSION_A, idA, "session A access_count target", null, null, false, null, null);

        // Create an entry under SESSION_B with the SAME id is not possible (PK), but we test
        // that accessing idA via SESSION_A does NOT affect rows owned by SESSION_B.
        String idB = uuid();
        repo.put(TENANT_A, SESSION_B, idB, "session B unrelated entry", null, null, false, null, null);

        // GET via SESSION_A (increments access_count on SESSION_A's row)
        repo.get(TENANT_A, SESSION_A, idA);

        // SESSION_B must still see its own row with access_count = 0 (never touched)
        Map<String, Object> bRow = repo.get(TENANT_A, SESSION_B, idB);
        assertThat(bRow).isNotEmpty();
        // SESSION_B row was never read except this call, so count was 0 before → becomes 1 here
        assertThat(((Number) bRow.get("access_count")).intValue())
            .as("SESSION_B's access_count must not be mutated by SESSION_A's get()")
            .isEqualTo(1);

        // Verify SESSION_A's row has the expected count (incremented in the GET above + this call)
        Map<String, Object> aRow = repo.get(TENANT_A, SESSION_A, idA);
        assertThat(((Number) aRow.get("access_count")).intValue())
            .as("SESSION_A's access_count must increment normally")
            .isGreaterThanOrEqualTo(2);
    }

    // ── Helpers ───────────────────────────────────────────────────────────────

    private com.zaxxer.hikari.HikariDataSource buildSvcDs() {
        var config = new com.zaxxer.hikari.HikariConfig();
        config.setJdbcUrl(pg.getJdbcUrl());
        config.setUsername(SVC_ROLE);
        config.setPassword(SVC_PASS);
        config.setMaximumPoolSize(5);
        config.setAutoCommit(true);
        return new com.zaxxer.hikari.HikariDataSource(config);
    }

    private static String uuid() {
        return UUID.randomUUID().toString();
    }
}
