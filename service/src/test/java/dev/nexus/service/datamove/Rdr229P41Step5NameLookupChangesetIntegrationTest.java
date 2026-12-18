// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;
import org.testcontainers.containers.PostgreSQLContainer;

import java.sql.Connection;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; bob's review of F, marlowe's brief of 2026-12-06): the name-lookup functions changeset
 * {@code rdr229-p41-step5-name-lookup-functions} of {@code vectors-095-rdr229-p41-step5-name-lookup-functions.xml}, on a real boot.
 *
 * <p>The store is the one the real path leaves: the real drop's {@code on_complete} has redefined the functions, the drop move is planted complete, and ONE boot walks the whole tree, so the
 * functions changeset and step 5's registry changeset apply at the same boot. The tests pin: the ORDER (the functions changeset is recorded ahead of the registry changeset, and what it wrote is
 * what is live: the {@code on_complete}'s bodies are the ones it replaced); the SET (22 bodies changed, no other surviving function's body, none of the four A5 owns); the byte-for-byte
 * guard (no attribute of any function changed: signature, language, owner, SECURITY DEFINER, config, grants), and the body diff (each rewritten body differs from the live one by the live-first
 * clause at its lookup sites and nothing else; {@code catalog_collection_doc_owner} by the live predicate and its comment).
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41Step5NameLookupChangesetIntegrationTest {

    /** The function names the changeset rewrites, with the number of label lookups of each: the changeset's own set, stated again here so a change to it is a change to this file. */
    static final Map<String, Integer> SITES = siteCounts();

    private static final Pattern LIVE_FIRST = Pattern.compile(" ORDER BY \\((?:\\w+\\.)?superseded_by_id IS NULL\\) DESC, (?:\\w+\\.)?collection_id DESC LIMIT 1");
    /**
     * vectors-099's post-drop changeset (nexus-p2m1x.39, RDR-229 P4.G) rewrites the three SQL quarantine movers once more, at the same boot and after this changeset: the sibling upsert's
     * DO UPDATE WHERE, its comment and the refusal after it. This test judges THIS changeset's lookup rewrite, so that region (from the WHERE to its END IF) is cut from both sides of the comparison.
     */
    private static final Pattern QUARANTINE_REFRESH_REGION = Pattern.compile("(?s)      WHERE cc0\\.lifecycle_state = 'quarantine'.*?    END IF;");
    private static final Set<String> P4G_MOVERS = Set.of("gc_quarantine_orphans", "gc_quarantine_orphans_bounded", "reaper_quarantine_chunks");
    private static final Pattern RETIRED_ORIGIN = Pattern.compile("(?s)    -- A label only a retired row bears.*?END IF;\\n\\n");
    private static final String DOC_OWNER = "catalog_collection_doc_owner";
    private static final String OWNER_TRIGGER = "catalog_collections_owner_from_docs";
    /** quarantine_restore_chunks's two origin checks, as the changeset has them and as the on_complete had them: by the row the live-first resolver picked, and live (not retired). */
    private static final String[][] RESTORE_CHUNKS_CHECKS = {
        {"    -- The row v_origin_id picked (live first), and live: a label only a retired row bears has a row of lifecycle 'live' too, and a chunk is not restored into it.\n", ""},
        {"cc.collection_id = v_origin_id\n                      AND cc.superseded_by_id IS NULL AND cc.lifecycle_state = 'live'", "cc.name = p_origin_collection\n                      AND cc.lifecycle_state = 'live'"},
        {"cc.collection_id = v_quar_id\n                      AND cc.lifecycle_state = 'quarantine'", "cc.name = p_quarantine_collection\n                      AND cc.lifecycle_state = 'quarantine'"},
    };
    private static final String CHANGESET = P41Step5Support.NAME_LOOKUP_ID;

    private static final Table<?> JOURNAL = DSL.table(DSL.name("public", "databasechangelog"));
    private static final Field<String> ID = DSL.field(DSL.name("id"), String.class);
    private static final Field<String> EXECTYPE = DSL.field(DSL.name("exectype"), String.class);
    private static final Field<Integer> ORDER = DSL.field(DSL.name("orderexecuted"), Integer.class);

    private PostgreSQLContainer<?> pg;
    private Connection su;
    private DSLContext ctx;
    private Map<String, Step5RoutineSnapshot.Routine> before;
    private Map<String, Step5RoutineSnapshot.Routine> after;

    private static Map<String, Integer> siteCounts() {
        Map<String, Integer> m = new TreeMap<>();
        for (int dim : new int[] {384, 768, 1024}) {
            m.put("assign_from_chashes_" + dim, 3);
            m.put("cross_preview_" + dim, 1);
            m.put("taxonomy_coverage_counts_" + dim, 1);
            m.put("taxonomy_unassigned_chashes_" + dim, 1);
        }
        m.put("catalog_reconcile_commit", 2);
        m.put("gc_quarantine_orphans", 4);
        m.put("gc_quarantine_orphans_bounded", 4);
        m.put("gc_quarantine_orphans_floored", 2);
        m.put("gc_restore_rereferenced", 4);
        m.put("gc_restore_rereferenced_bounded", 4);
        m.put("quarantine_restore_chunks", 4);
        m.put("reaper_quarantine_chunks", 4);
        return m;
    }

    @BeforeAll
    void boot() throws Exception {
        pg = BootedSchema.startContainer();
        su = pg.createConnection("");
        P41Step5Support.bootRealPost2(su);
        ctx = DSL.using(su, SQLDialect.POSTGRES);
        before = Step5RoutineSnapshot.of(ctx, "nexus");
        P41Step5Support.migrate(su);
        after = Step5RoutineSnapshot.of(ctx, "nexus");
    }

    @AfterAll
    void stop() throws Exception {
        if (su != null) su.close();
        if (pg != null) pg.stop();
    }

    private static String nameOf(String identity) {
        return identity.substring(0, identity.indexOf('('));
    }

    /** The identities that exist in both snapshots (step 5 drops 44 functions in the same boot; those are not in the comparison). */
    private List<String> survivors() {
        List<String> out = new ArrayList<>();
        for (String id : before.keySet()) {
            if (after.containsKey(id)) out.add(id);
        }
        return out;
    }

    @Test
    void theFunctionsChangesetIsRecordedAheadOfTheRegistryChangeset_atTheBootAfterTheDropMoveCompleted() {
        Integer fn = ctx.select(ORDER).from(JOURNAL).where(ID.eq(CHANGESET)).fetchOne(ORDER);
        Integer registry = ctx.select(ORDER).from(JOURNAL).where(ID.eq(P41Step5Support.STEP5_ID)).fetchOne(ORDER);
        assertThat(fn).as("the functions changeset is recorded at this boot").isNotNull();
        assertThat(registry).as("and so is step 5's registry changeset, at the same boot").isNotNull();
        assertThat(fn).as("the functions changeset ran first: label reuse never opens without the rewritten bodies").isLessThan(registry);
        assertThat(ctx.select(EXECTYPE).from(JOURNAL).where(ID.eq(CHANGESET)).fetchOne(EXECTYPE)).isEqualTo("EXECUTED");
    }

    @Test
    void theBodiesThatAreLiveAreTheChangesetsOwn_notTheDropMovesOnComplete() {
        assertThat(SITES).as("non-vacuity: 20 functions rewritten by the live-first clause, and doc_owner beside them").hasSize(20);
        for (var e : SITES.entrySet()) {
            var live = single(after, e.getKey());
            var old = single(before, e.getKey());
            long was = LIVE_FIRST.matcher(old.src()).results().count();   // catalog_reconcile_commit already orders the live row first at two of its lookups (bob's census)
            assertThat(LIVE_FIRST.matcher(live.src()).results().count() - was).as("%s: one clause added per unqualified lookup site", e.getKey()).isEqualTo((long) e.getValue());
        }
        assertThat(single(after, DOC_OWNER).src()).as("doc_owner reads the live row only").contains("cc.superseded_by_id IS NULL");
        assertThat(single(before, DOC_OWNER).src()).as("and before it did not").doesNotContain("superseded_by_id");
    }

    @Test
    void exactlyTheTwentyTwoBodiesChanged_noOtherSurvivingFunctionAndNoneOfTheFourA5Owns() {
        TreeSet<String> changed = new TreeSet<>();
        for (String id : survivors()) {
            if (!before.get(id).src().equals(after.get(id).src())) changed.add(nameOf(id));
        }
        TreeSet<String> expected = new TreeSet<>(SITES.keySet());
        expected.add(DOC_OWNER);
        expected.add(OWNER_TRIGGER);
        assertThat(changed).as("the functions whose body this boot changed").isEqualTo(expected);
        assertThat(expected).as("non-vacuity").hasSize(22);
        for (String a5 : List.of("reaper_expire_quarantine", "reaper_expire_client_quarantine", "gc_expire_quarantine", "gc_expire_quarantine_bounded")) {
            assertThat(changed).as("A5 D2 rewrote %s, not this changeset", a5).doesNotContain(a5);
        }
        assertThat(after.keySet()).as("the changeset created no function").isSubsetOf(before.keySet());
    }

    @Test
    void noAttributeOfAnyFunctionChanged_signatureLanguageOwnerSecurityConfigAndGrants() {
        List<String> survivors = survivors();
        assertThat(survivors.size()).as("non-vacuity: most of the schema's functions survive step 5").isGreaterThan(200);
        for (String id : survivors) {
            assertThat(after.get(id).attributes()).as("%s: everything but the body is as it was", id).isEqualTo(before.get(id).attributes());
        }
        // and the attributes are real: a rewritten function that carries SET and a SECURITY DEFINER one are among those compared
        assertThat(after.get(single(after, "assign_from_chashes_384").identity()).attributes()).contains("plan_cache_mode");
    }

    @Test
    void eachRewrittenBodyDiffersFromTheLiveOneByTheLiveFirstClauseAtItsLookupSitesAndNothingElse() {
        for (String name : SITES.keySet()) {
            String body = single(after, name).src();
            boolean restore = name.startsWith("gc_restore_rereferenced");
            // the two origin-registering restores also carry the retired-origin refusal (Phase F, bob's review, second round): one block, before the INSERT that registers the origin
            assertThat(RETIRED_ORIGIN.matcher(body).results().count()).as("%s: the retired-origin refusal is in the restores and only there", name).isEqualTo(restore ? 1L : 0L);
            if (name.equals("quarantine_restore_chunks")) {
                // the one function that also pins its two registration checks to the row it resolved: undo those three edits (each present exactly once) and the rest is the live body
                for (String[] edit : RESTORE_CHUNKS_CHECKS) {
                    assertThat(body).as("%s: carries the registration-check edit %s", name, edit[0].strip()).contains(edit[0]);
                    body = body.replace(edit[0], edit[1]);
                }
            }
            String stripped = LIVE_FIRST.matcher(RETIRED_ORIGIN.matcher(body).replaceAll("")).replaceAll("");
            String was = LIVE_FIRST.matcher(single(before, name).src()).replaceAll("");
            if (P4G_MOVERS.contains(name)) {
                assertThat(QUARANTINE_REFRESH_REGION.matcher(stripped).find() && QUARANTINE_REFRESH_REGION.matcher(was).find())
                    .as("%s: non-vacuity: the quarantine refresh region is in both bodies before it is cut", name).isTrue();
                stripped = QUARANTINE_REFRESH_REGION.matcher(stripped).replaceAll("");
                was = QUARANTINE_REFRESH_REGION.matcher(was).replaceAll("");
            }
            assertThat(stripped).as("%s: remove the live-first clauses from both and the on_complete's body is what is left, byte for byte", name).isEqualTo(was);
        }
    }

    /** nexus-p2m1x.39: at the boot after the drop move the post-drop changeset of vectors-099 follows this one and narrows the three movers' sibling refresh to a quarantine row. */
    @Test
    void theThreeQuarantineMoversEndUpWithVectors098sNarrowedRefreshAndItsRemedy() {
        assertThat(ctx.select(EXECTYPE).from(JOURNAL).where(ID.eq("rdr229-p4g-quarantine-mover-refuse-non-quarantine")).fetchOne(EXECTYPE))
            .as("the post-drop quarantine-mover changeset is recorded at this boot, after the name-lookup changeset").isEqualTo("EXECUTED");
        assertThat(P4G_MOVERS).as("non-vacuity: the three movers").hasSize(3);
        for (String name : P4G_MOVERS) {
            String src = single(after, name).src();
            assertThat(src).as("%s: only a quarantine row is refreshed", name).contains("WHERE cc0.lifecycle_state = 'quarantine';")
                .doesNotContain("to_regclass('nexus.catalog_collections_live_tuple_uq')");
            assertThat(src).as("%s: the refusal names the remedy that is reachable: rename, then delete as the last resort", name)
                .contains("nx collection rename --force-prefix-change").contains("nx collection delete").doesNotContain("move that row to quarantine")
                .as("%s: and says what a not-found rename means: the row holds no chunks, so deleting it removes no vectors; it names no check, because nx collection info cannot see a chunkless row (round 7, R2)", name)
                .contains("reports the collection not found").contains("holds no chunks").contains("removes no vectors").doesNotContain("loses nothing")
                .contains("catalog documents");
            String message = String.join("\n", code(src));   // the comments explain why no check is named, so they may say so; the message may not ask for one
            assertThat(message).as("%s: the message names no nx collection info check", name).doesNotContain("nx collection info").doesNotContain("has no documents");
        }
    }

    @Test
    void docOwnerDiffersByTheLivePredicateAndItsCommentOnly() {
        List<String> was = code(single(before, DOC_OWNER).src());
        List<String> now = code(single(after, DOC_OWNER).src());
        List<String> without = new ArrayList<>(now);
        assertThat(without.removeIf(l -> l.equals("AND cc.superseded_by_id IS NULL"))).as("the live predicate is one added line").isTrue();
        assertThat(without).as("everything else but comments is the live body").isEqualTo(was);
    }

    @Test
    void theOwnerFromDocsTriggerFunctionDiffersByTheRetiredRowGuardAndItsCommentOnly() {
        List<String> was = code(single(before, OWNER_TRIGGER).src());
        List<String> now = code(single(after, OWNER_TRIGGER).src());
        List<String> without = new ArrayList<>(now);
        assertThat(without.removeIf(l -> l.equals("AND NEW.superseded_by_id IS NULL"))).as("the guard is one added line").isTrue();
        assertThat(without).as("everything else but comments is the live body").isEqualTo(was);
    }

    /** The lines of a body that are not comments, trimmed. */
    private static List<String> code(String src) {
        List<String> out = new ArrayList<>();
        for (String line : src.split("\n")) {
            String t = line.strip();
            if (!t.isEmpty() && !t.startsWith("--")) out.add(t);
        }
        return out;
    }

    private static Step5RoutineSnapshot.Routine single(Map<String, Step5RoutineSnapshot.Routine> fns, String name) {
        var hits = fns.values().stream().filter(r -> nameOf(r.identity()).equals(name)).toList();
        assertThat(hits).as("exactly one overload of %s", name).hasSize(1);
        return hits.get(0);
    }

    @Test
    void laterBootsChangeNothing_theBodiesSurviveTheNextTwoBoots() throws Exception {
        P41Step5Support.migrate(su);
        P41Step5Support.migrate(su);
        var again = Step5RoutineSnapshot.of(ctx, "nexus");
        assertThat(again.keySet()).isEqualTo(after.keySet());
        for (var e : again.entrySet()) {
            assertThat(e.getValue()).as("%s after two more boots", e.getKey()).isEqualTo(after.get(e.getKey()));
        }
        assertThat(ctx.fetchCount(JOURNAL, ID.eq(CHANGESET))).as("recorded once").isEqualTo(1);
    }

    // ── the census record, in REPORT MODE (house rule (h): owner marlowe; incident bob's F review, 2026-12-06) ────────────────────────────────────────────────────────────────────

    private static final String CENSUS = "/rdr229/p41-step5-name-lookup-census.tsv";
    private static final Pattern LABEL_EQUALITY = Pattern.compile("\\bname\\s*=\\s*(p_\\w+|\\$\\d|[a-z]\\.\\w+)", Pattern.CASE_INSENSITIVE);

    /**
     * Re-derives the census of {@code p41-step5-name-lookup-census.tsv} from the booted post-step-5 schema: every function and view of schema nexus that names {@code catalog_collections}. A difference
     * (a function the record lacks, a record row the schema lacks, a verdict the body contradicts) is PRINTED as {@code CENSUS-REPORT} and does not fail: the 22 rewritten bodies and the four A5 ones
     * are asserted hard by the tests above. What fails is a pass that examined nothing: fewer than 76 functions or 6 views read (measured 77 and 6), or a record that lists fewer than 82 rows (measured 83).
     */
    @Test
    void theCensusRecordIsRederivedFromTheBootedSchema_andTheReportIsPrinted() throws Exception {
        List<String[]> record = new ArrayList<>();
        try (var in = Rdr229P41Step5NameLookupChangesetIntegrationTest.class.getResourceAsStream(CENSUS)) {
            assertThat(in).as("the census record is on the test classpath").isNotNull();
            for (String line : new String(in.readAllBytes(), java.nio.charset.StandardCharsets.UTF_8).split("\n")) {
                if (!line.isBlank() && !line.startsWith("#")) record.add(line.split("\t", -1));
            }
        }
        Map<String, String> verdictOf = new TreeMap<>();
        for (String[] r : record) verdictOf.put(r[0] + " " + r[1], r[2]);
        List<String> report = new ArrayList<>();
        int functions = 0;
        for (var e : after.entrySet()) {
            String src = e.getValue().src();
            if (!src.contains("catalog_collections")) continue;
            functions++;
            String verdict = verdictOf.get("fn " + e.getKey());
            if (verdict == null) {
                report.add("function not in the record: " + e.getKey());
                continue;
            }
            boolean liveAware = src.contains("superseded_by_id IS NULL");
            if ((verdict.equals("REWRITTEN") || verdict.equals("SAFE-LIVE-FIRST")) && !liveAware) report.add(verdict + " but its body has no live predicate: " + e.getKey());
            if (verdict.equals("SAFE-NO-LABEL-LOOKUP") && LABEL_EQUALITY.matcher(src).find()) report.add("SAFE-NO-LABEL-LOOKUP but its body compares a name: " + e.getKey());
        }
        var views = Step5RoutineSnapshot.viewsNaming(ctx, "nexus", "catalog_collections");
        for (String v : views.keySet()) {
            if (!verdictOf.containsKey("view " + v)) report.add("view not in the record: " + v);
        }
        for (String key : verdictOf.keySet()) {
            boolean view = key.startsWith("view ");
            String id = key.substring(key.indexOf(' ') + 1);
            boolean there = view ? views.containsKey(id) : after.containsKey(id) && after.get(id).src().contains("catalog_collections");
            if (!there) report.add("record row the schema lacks: " + key);
        }
        System.err.println("CENSUS-REPORT examined " + functions + " functions and " + views.size() + " views against " + record.size() + " record rows; " + report.size() + " differences");
        report.forEach(r -> System.err.println("CENSUS-REPORT " + r));
        assertThat(functions).as("non-vacuity: the pass read the registry-naming functions of the booted schema").isGreaterThanOrEqualTo(76);
        assertThat(views.size()).as("non-vacuity: and its views").isGreaterThanOrEqualTo(6);
        assertThat(record.size()).as("non-vacuity: the record lists them").isGreaterThanOrEqualTo(82);
    }
}
