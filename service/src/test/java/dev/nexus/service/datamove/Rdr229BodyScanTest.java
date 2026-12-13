// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.Rdr229BodyScan.Dropped;
import dev.nexus.service.datamove.Rdr229BodyScan.Fn;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Predicate;

/**
 * RDR-229 P4.1, Phase H (nexus-p2m1x.35): the planted cases of {@link Rdr229BodyScan}, a pure unit test (no store). Every case is a pair: a body that must hit and its clean twin that must
 * not, tagged with the arm of the scan it exercises. Three tests hold the pairs to account:
 * <ul>
 *   <li>every pair behaves (the hit hits, the twin is clean);</li>
 *   <li>every arm of {@link Rdr229BodyScan#ARMS} has a pair;</li>
 *   <li>every arm is load-bearing: the scan with that one arm switched off ({@link Rdr229BodyScan#without}) gets one of that arm's pairs wrong. This is the temporary revert of the arm,
 *       kept in the build, so a pair that passes with its arm gone fails the test.</li>
 * </ul>
 * The step-4 cases of {@code Rdr229P41Step4FullWalkIntegrationTest} (dynamic SQL, RAISE text, a comment marker in a literal, a function result's column, an OUT parameter, a temp table's
 * column, an alias, an insert list) are here, in the scan's own terms.
 */
class Rdr229BodyScanTest {

    private static final Dropped DROPPED = new Dropped(
        Map.of("topics", Set.of("collection"), "chunks", Set.of("collection"), "chash_remap", Set.of("source_collection", "target_collection"),
            "catalog_collections", Set.of("superseded_by"), "catalog_documents", Set.of("physical_collection")),
        // taxonomy_ann_query_384 has a surviving overload (seven arguments); its dropped one has six
        Map.of("chunk_live_owners", Set.of(), "topics_name_from_id", Set.of(), "taxonomy_ann_query_384", Set.of(6)),
        // the tables that still carry a column of that name: a bare name in a statement that names one of them resolves there
        Map.of("collection", Set.of("gc_audit", "live_chunks"), "physical_collection", Set.of("catalog_reconcile_rows")));

    /** One pair: the verdict of the scan on the body that must hit and on its clean twin, for a given scanner. */
    private record Pair(String arm, String name, Predicate<Rdr229BodyScan> hitHits, Predicate<Rdr229BodyScan> twinHits) {
        boolean correct(Rdr229BodyScan scanner) {
            return hitHits.test(scanner) && !twinHits.test(scanner);
        }
    }

    private static Predicate<Rdr229BodyScan> hits(String body, Fn fn) {
        return s -> !s.scan(body, DROPPED, fn).hits().isEmpty();
    }

    private static Pair pair(String arm, String name, String hit, String twin) {
        return new Pair(arm, name, hits(hit, Fn.UNATTACHED), hits(twin, Fn.UNATTACHED));
    }

    private static Pair pair(String arm, String name, String hit, Fn hitFn, String twin, Fn twinFn) {
        return new Pair(arm, name, hits(hit, hitFn), hits(twin, twinFn));
    }

    private static final List<Pair> PAIRS = pairs();

    private static List<Pair> pairs() {
        List<Pair> p = new ArrayList<>();
        p.add(pair("bare", "a bare column in a statement that names the table",
            "select collection from nexus.topics where id = 1",
            "select collection_id from nexus.topics where id = 1"));
        p.add(pair("qualified", "table.column and schema.table.column",
            "select nexus.topics.collection, topics.collection from nexus.topics",
            "select g.collection from nexus.gc_audit g, nexus.topics t where t.id = 1"));
        p.add(pair("alias", "an alias of the table",
            "select x from nexus.topics tp where tp.collection = 1",
            "select x from nexus.topics tp, nexus.gc_audit ga where ga.collection = 1"));
        p.add(pair("alias", "an alias with AS, and another table's alias in the same statement",
            "select 1 from nexus.chunks as c join nexus.topics t on t.id = 1 where c.collection = 'x'",
            "select c.collection from nexus.chunks_view c, nexus.topics t where t.id = 1"));
        p.add(pair("alias", "a temp table's column, qualified by its own alias, beside the table (catalog_reconcile_commit's _rc_w)",
            "update _rc_w w set derived_uri = 'x' from nexus.catalog_documents d where d.physical_collection = 'a' and d.tenant_id = w.tenant_id",
            "update _rc_w w set derived_uri = 'x' from nexus.catalog_documents d where w.physical_collection = 'a' and d.tenant_id = w.tenant_id"));
        p.add(pair("insert-list", "an INSERT column list belongs to the table written, not to the tables its SELECT reads",
            "insert into nexus.topics (tenant_id, collection) values (1, 2)",
            "insert into _stage (tenant_id, collection) select 1, t.name from nexus.topics t"));
        p.add(pair("insert-list", "a gc_audit insert, the history column kept by design (catalog-043's audit row)",
            "insert into nexus.chunks (tenant_id, collection) select p_tenant_id, c.name from nexus.catalog_collections c",
            "delete from nexus.chunks c where c.tenant_id = p_tenant_id; insert into nexus.gc_audit (tenant_id, operation, collection, actor, dry_run, chash_count, chashes, details) "
                + "values (p_tenant_id, 'gc_restore_rereferenced_bounded', p_quarantine_collection, 'engine', false, v_restored, '[]'::jsonb, jsonb_build_object('origin_collection', p_origin_collection))"));
        p.add(pair("insert-list", "ON CONFLICT lists belong to the insert's table",
            "insert into nexus.topics (tenant_id, id) values (1, 2) on conflict (tenant_id, collection) do nothing",
            "insert into _stage (tenant_id, id) select 1, t.id from nexus.topics t on conflict (tenant_id, collection) do nothing"));
        p.add(pair("update-set", "the left side of a SET belongs to the table updated",
            "update nexus.topics set collection = 'x' where id = 1",
            "update _stage s set collection = c.id::text from nexus.topics c where c.id = s.id"));
        p.add(pair("update-set", "DO UPDATE SET of an insert, past a parenthesised expression",
            "insert into nexus.topics (tenant_id, id) values (1, 2) on conflict (tenant_id, id) do update set label = coalesce(excluded.label, 'a'), collection = 'x'",
            "insert into _stage (tenant_id, id) select 1, t.id from nexus.topics t on conflict (tenant_id, id) do update set label = coalesce(excluded.label, 'a'), collection = 'x'"));
        p.add(pair("new-old", "NEW and OLD against the table the trigger fires on",
            "if new.collection is null then new.collection := old.collection; end if",
            Fn.firedOn("topics"),
            "if new.collection is null then new.collection := old.collection; end if",
            Fn.firedOn("gc_audit")));
        p.add(pair("new-old", "a function no trigger fires: NEW naming a dropped column of any table is a hit, no exemption",
            "begin new.collection := 'x'; return new; end",
            "begin new.collection_id := 1; return new; end"));
        p.add(pair("new-old", "OLD in a trigger function of a table with another dropped column",
            "if old.source_collection <> new.target_collection then raise exception 'x'; end if",
            Fn.firedOn("chash_remap"),
            "if old.source_collection <> new.target_collection then raise exception 'x'; end if",
            Fn.firedOn("topics")));
        p.add(pair("transition", "a transition table alias is another name of the trigger's table: bare column",
            "select collection from new_rows",
            Fn.withTransition("topics", "new_rows"),
            "select collection from new_rows",
            Fn.withTransition("gc_audit", "new_rows")));
        p.add(pair("transition", "a transition table alias, with a table alias on it",
            "select n.collection from old_rows n where n.id = 1",
            Fn.withTransition("topics", "old_rows"),
            "select n.collection from old_rows n where n.id = 1",
            Fn.withTransition("gc_audit", "old_rows")));
        p.add(pair("rowtype", "a %ROWTYPE variable of the table",
            "declare r nexus.topics%rowtype; begin v := r.collection; end",
            "declare r nexus.gc_audit%rowtype; begin v := r.collection; end"));
        p.add(pair("qualified", "a %TYPE of the dropped column is a qualified name",
            "declare v nexus.topics.collection%type; begin v := 'x'; end",
            "declare v nexus.topics.collection_id%type; w nexus.gc_audit.collection%type; begin v := 1; end"));
        p.add(pair("select-star", "SELECT * INTO a record, then a field of it",
            "select * into r from nexus.topics where id = 1; v := r.collection;",
            "select * into r from nexus.gc_audit where id = 1; v := r.collection;"));
        p.add(pair("select-star", "FOR r IN SELECT *, then a field of r in the loop",
            "for r in select * from nexus.topics loop v := r.collection; end loop;",
            "for r in select * from nexus.topics loop v := r.collection_id; end loop;"));
        p.add(pair("select-star", "a record out of a function (topics_recount_doc_count's loop) is not a row of the table its UPDATE names; an OUT parameter takes the field",
            "for r in select * from nexus.topics loop if not p_dry_run then update nexus.topics t set doc_count = r.actual_count where t.id = r.topic_id; end if; collection := r.collection; end loop;",
            "for r in select * from nexus.topics_doc_count_drift(p_tenant_id) loop if not p_dry_run then update nexus.topics t set doc_count = r.actual_count where t.id = r.topic_id; end if; collection := r.collection; end loop;"));
        p.add(pair("select-star", "RETURNING * INTO a record",
            "update nexus.topics set doc_count = 1 where id = 1 returning * into r; v := r.collection;",
            "update nexus.topics set doc_count = 1 where id = 1 returning id into r; v := r.collection;"));
        p.add(pair("quoted", "a quoted identifier is case-correct: \"collection\" is the column, \"Collection\" is another",
            "select \"collection\" from nexus.\"topics\"",
            "select \"Collection\" from nexus.topics"));
        p.add(pair("quoted", "a quoted alias with a capital, and a quoted identifier with a space",
            "select t.\"collection\" from nexus.topics t",
            "select t.\"Collection\", t.\"a collection\" from nexus.topics t"));
        p.add(pair("dynamic", "a statement handed to EXECUTE FORMAT",
            "execute format('select collection from nexus.topics where id = %s', 1)",
            "execute format('select collection_id from nexus.topics where id = %s', 1)"));
        p.add(pair("dynamic", "SQL text assigned to a variable, and a format( argument naming the column in an identifier slot",
            "v := 'select collection from nexus.topics'; execute v; execute format('update nexus.topics set %I = 1', 'collection')",
            "v := 'select collection_id from nexus.topics'; execute v; execute format('update nexus.topics set %I = 1', 'collection_id')"));
        p.add(pair("dynamic", "a dollar-quoted statement concatenated into an EXECUTE (catalog_reconcile_commit's shape)",
            "execute v_nc || $s$ create temp table _rc_w as select r.collection from nexus.topics r $s$ using v_tenant",
            "execute v_nc || $s$ create temp table _rc_w as select r.collection_id from nexus.topics r $s$ using v_tenant"));
        p.add(pair("dynamic", "an E string with a backslash-escaped quote does not end the literal early",
            "execute format(e'select collection from nexus.topics where label = \\'it\\'s\\'')",
            "raise exception e'it\\'s collection'; select 1 from nexus.topics"));
        p.add(pair("literals", "a VALUES data literal naming the column (rdr229_restamp's list)",
            "select t.x from (values ('chunks', 'collection')) as t(tbl, x), nexus.topics tp where tp.collection = 1",
            "select t.x from (values ('chunks', 'collection'), ('topics', 'collection')) as t(tbl, x), nexus.topics tp where tp.id = 1"));
        p.add(pair("literals", "a JSON key literal",
            "select jsonb_build_object('x', t.collection) from nexus.topics t",
            "select jsonb_build_object('collection', t.id) from nexus.topics t"));
        p.add(pair("comments", "comments are not code, and a quote inside a comment does not open a literal",
            "select collection from nexus.topics",
            "-- the collection of the topics, it's a note\nselect 1 /* collection topics */ from nexus.topics where id = 1"));
        p.add(pair("comments", "a comment marker inside a literal does not eat the closing quote",
            "raise exception 'x -- y'; insert into nexus.canary_query_ring (collection_id) values (1); update nexus.topics set collection = 'x'",
            "raise exception 'x -- y'; insert into nexus.canary_query_ring (collection_id) values (1); raise warning 'collection %', 1;"));
        p.add(pair("raise", "a RAISE message that begins like SQL is text",
            "if not found then raise exception 'x'; end if; select collection from nexus.topics",
            "if not found then raise exception 'update of collection on nexus.topics failed'; end if"));
        p.add(pair("raise", "a RAISE text after a format( call is blanked again",
            "select format('%I', 'collection') from nexus.topics",
            "raise notice 'select collection from nexus.topics'; select format('%I', 'collection_id') from nexus.topics"));
        p.add(pair("function-call", "a call of a dropped function, word-bounded: a _by_id twin and a longer name are not it",
            "perform nexus.chunk_live_owners(p_tenant, p_chash); select topics_name_from_id() from t",
            "perform nexus.chunk_live_owners_by_id(p_tenant, p_chash); perform x_chunk_live_owners(1); -- chunk_live_owners(1)\nraise notice 'chunk_live_owners(x)'"));
        p.add(pair("function-call", "a name with a surviving overload: only a call with the dropped overload's argument count is a call of it",
            "perform nexus.taxonomy_ann_query_384(v_emb, p_c, false, 10, p_m, p_t)",
            "perform nexus.taxonomy_ann_query_384(v_emb, p_c, false, 10, p_m, p_t, p_id); perform nexus.taxonomy_ann_query_384(f(a, b), g(c))"));
        p.add(pair("function-call", "an ARRAY[...] or a subscript[...] argument has commas that are not argument separators (F5)",
            "perform nexus.taxonomy_ann_query_384(v_emb, p_c, false, 10, p_m, array[1, 2]); perform nexus.taxonomy_ann_query_384(v_emb, p_c, false, 10, p_m, v[1, 2])",
            "perform nexus.taxonomy_ann_query_384(v_emb, p_c, false, 10, p_m, p_t, array[1, 2]); perform nexus.taxonomy_ann_query_384(v_emb, p_c, false, 10, p_m, p_t, v[1, 2])"));
        p.add(pair("holder", "a bare name in a statement that also names a table that still has the column resolves there",
            "select collection from nexus.chunks c where c.chash = x",
            "select collection from nexus.chunks c join nexus.live_chunks l on l.chash = c.chash"));
        // S1 (review r1): the exemption is the tables of the FROM/JOIN/USING of the scope that reads the column, never an INSERT or UPDATE target, never a table named in another subquery
        p.add(pair("holder", "an INSERT target that still has the column is not a holder of what the SELECT reads from chunks (the gc_audit writers' shape)",
            "insert into nexus.gc_audit (tenant_id, collection) select 1, collection from nexus.chunks",
            "insert into nexus.gc_audit (tenant_id, collection) select 1, collection from nexus.live_chunks l where exists (select 1 from nexus.chunks c where c.chash = l.chash)"));
        p.add(pair("holder", "a holder named only in a subquery does not resolve the column read by the outer statement",
            "delete from nexus.chunks where collection = p and exists (select 1 from nexus.live_chunks l where l.chash = chash)",
            "delete from nexus.chunks c where exists (select 1 from nexus.live_chunks where collection = p and chash = c.chash)"));
        p.add(pair("holder", "a holder in the other branch of a UNION does not resolve the column read in this branch",
            "select collection from nexus.chunks union select collection from nexus.gc_audit",
            "select c.chash from nexus.chunks c union select collection from nexus.gc_audit"));
        p.add(pair("holder", "the join form: chunks and the holder in one FROM",
            "select collection from nexus.chunks c where exists (select 1 from nexus.gc_audit g where g.chash = c.chash)",
            "select collection from nexus.chunks c, nexus.gc_audit g where g.chash = c.chash"));
        p.add(pair("composite", "a variable declared of the table's composite type is a row of it",
            "declare r nexus.topics; begin r := (select t from nexus.topics t limit 1); return r.collection; end",
            "declare r nexus.gc_audit; begin r := (select g from nexus.gc_audit g limit 1); return r.collection; end"));
        p.add(pair("quoted", "a capitalised quoted alias is an alias of the table",
            "select 1 from nexus.topics \"Tp\" where \"Tp\".collection = 1",
            "select 1 from nexus.topics \"Tp\" where \"Tp\".id = 1 and \"Collection\" = 2"));
        p.add(pair("insert-list", "INSERT INTO t (select ...) is a subquery, not a column list",
            "insert into nexus.gc_audit (select collection from nexus.topics)",
            "insert into nexus.gc_audit (select id from nexus.topics)"));
        // S1a (confirmation review): a FOR ... LOOP header and the statement that follows it are two scopes; so are the halves of IF ... THEN ... ELSE
        p.add(pair("scope-split", "a header that reads a holder does not exempt the first statement of the loop body",
            "for r in select id from nexus.gc_audit loop update nexus.chunks set x = 1 where collection = r.id",
            "for r in select id from nexus.chunks loop update nexus.gc_audit set x = 1 where collection = r.id"));
        p.add(pair("scope-split", "a body statement that reads a holder does not exempt a header that reads chunks",
            "for r in select collection from nexus.chunks loop delete from nexus.gc_audit where id = r.id",
            "for r in select c.chash from nexus.chunks c loop delete from nexus.gc_audit where collection = r.chash"));
        p.add(pair("scope-split", "a header on several lines",
            "for r in\n  select id\n    from nexus.gc_audit g\n   where g.id > 0\n  loop\n  update nexus.chunks set x = 1 where collection = r.id",
            "for r in\n  select c.id\n    from nexus.chunks c\n   where c.id > 0\n  loop\n  update nexus.gc_audit set x = 1 where collection = r.id"));
        p.add(pair("scope-split", "the halves of IF ... THEN ... ELSE are separate scopes",
            "if v then select collection into w from nexus.chunks else delete from nexus.gc_audit where id = 1",
            "if v then select collection_id into w from nexus.chunks else delete from nexus.gc_audit where id = 1"));
        p.add(pair("scope-split", "a CASE ... THEN ... ELSE inside one statement is not a cut: the column is still read from the table of its FROM",
            "select case when v then collection else 1 end from nexus.chunks",
            "select case when v then collection_id else 1 end from nexus.chunks"));
        // S1b: a data-modifying CTE is a scope of its own
        p.add(pair("holder", "a DELETE in a CTE: the join to a holder in the outer select is not the CTE's FROM",
            "with d as (delete from nexus.chunks where collection = 'x' returning chash) select 1 from d join nexus.gc_audit g on g.chash = d.chash",
            "with d as (delete from nexus.gc_audit where collection = 'x' returning chash) select 1 from d join nexus.chunks c on c.chash = d.chash"));
        p.add(pair("holder", "an INSERT ... SELECT in a CTE",
            "with i as (insert into nexus.gc_audit (tenant_id, collection) select 1, collection from nexus.chunks returning id) select 1 from i join nexus.gc_audit g on g.id = i.id",
            "with i as (insert into nexus.gc_audit (tenant_id, collection) select 1, collection from nexus.live_chunks l where exists (select 1 from nexus.chunks c where c.chash = l.chash) returning id) select 1 from i join nexus.gc_audit g on g.id = i.id"));
        p.add(pair("holder", "an UPDATE in a CTE",
            "with u as (update nexus.chunks set x = 1 where collection = 'x' returning chash) select 1 from u join nexus.gc_audit g on g.chash = u.chash",
            "with u as (update nexus.gc_audit g set x = 1 from nexus.live_chunks l where collection = 'x' and l.chash = g.chash returning g.chash) select 1 from u join nexus.chunks c on c.chash = u.chash"));
        p.add(pair("assign", "an output alias, a named argument and an assignment target are not reads",
            "select collection as x from nexus.topics t",
            "select c.name as collection from nexus.topics t join nexus.catalog_collections c on c.collection_id = t.collection_id"));
        p.add(pair("assign", "an OUT parameter assigned in a statement that names the table, and a named argument",
            "if exists (select 1 from nexus.topics t where t.id = 1) then v := collection; end if",
            "if exists (select 1 from nexus.topics t where t.id = 1) then collection := r.collection; end if; perform nexus.f(collection => 'x') from nexus.topics t"));
        p.add(pair("bare", "a reader of superseded_by once it is gone, and its id twin",
            "select superseded_by from nexus.catalog_collections where name = 'x'",
            "select superseded_by_id from nexus.catalog_collections where name = 'x'"));

        // the arms that act on the list the caller builds
        List<String[]> rows = List.of(new String[] {"catalog_collections", "superseded_by"}, new String[] {"topics", "collection"}, new String[] {"gc_audit", "collection"},
            new String[] {"hook_failures", "collection"}, new String[] {"relevance_log", "collection"}, new String[] {"search_telemetry", "collection"});
        p.add(new Pair("absent-only", "superseded_by counts once the registry column is absent, not before",
            s -> !s.scan("select r.superseded_by from nexus.catalog_collections r", dropped(s, rows, (t, c) -> true), Fn.UNATTACHED).hits().isEmpty(),
            s -> !s.scan("select r.superseded_by from nexus.catalog_collections r", dropped(s, rows, (t, c) -> !c.equals("superseded_by")), Fn.UNATTACHED).hits().isEmpty()));
        p.add(new Pair("history", "the four history name columns are left out by name; the same shape on a table of the list is read",
            s -> !s.scan("insert into nexus.topics (collection) values (1)", dropped(s, rows, (t, c) -> true), Fn.UNATTACHED).hits().isEmpty(),
            s -> !s.scan("insert into nexus.gc_audit (collection) values (1); insert into nexus.hook_failures (collection) values (1); update nexus.relevance_log set collection = 'x'; "
                + "select collection from nexus.search_telemetry", dropped(s, rows, (t, c) -> true), Fn.UNATTACHED).hits().isEmpty()));
        return List.copyOf(p);
    }

    private static Dropped dropped(Rdr229BodyScan scanner, List<String[]> rows, java.util.function.BiPredicate<String, String> absent) {
        return new Dropped(scanner.droppedColumns(rows, absent), Map.of(), Map.of());
    }

    @Test
    void everyHitHitsAndItsCleanTwinDoesNot() {
        List<String> wrong = new ArrayList<>();
        for (Pair p : PAIRS) {
            if (!p.hitHits().test(Rdr229BodyScan.STANDARD)) wrong.add(p.arm() + ": the hit does not hit: " + p.name());
            if (p.twinHits().test(Rdr229BodyScan.STANDARD)) wrong.add(p.arm() + ": the clean twin hits: " + p.name());
        }
        assertThat(wrong).isEmpty();
        assertThat(PAIRS).as("non-vacuity: the planted pairs").hasSizeGreaterThanOrEqualTo(Rdr229BodyScan.ARMS.size());
    }

    @Test
    void everyArmHasAPair() {
        Set<String> tagged = new TreeSet<>();
        PAIRS.forEach(p -> tagged.add(p.arm()));
        assertThat(tagged).containsExactlyInAnyOrderElementsOf(Rdr229BodyScan.ARMS);
    }

    @Test
    void switchingAnArmOffGetsOneOfItsPairsWrong() {
        List<String> inert = new ArrayList<>();
        for (String arm : Rdr229BodyScan.ARMS) {
            Rdr229BodyScan reverted = Rdr229BodyScan.without(arm);
            boolean red = PAIRS.stream().filter(p -> p.arm().equals(arm)).anyMatch(p -> !p.correct(reverted));
            if (!red) inert.add(arm);
        }
        assertThat(inert).as("arms whose revert leaves every one of their pairs correct (a pair that does not need its arm)").isEmpty();
    }

    @Test
    void aHitCarriesTheLineOfTheBodyThroughCommentsAndLiterals() {
        String body = "begin\n-- one\n/* two\nthree */\nraise notice 'a\nb';\nselect collection\n from nexus.topics;\nend";
        var result = Rdr229BodyScan.STANDARD.scan(body, DROPPED, Fn.UNATTACHED);
        assertThat(result.hits()).hasSize(1);
        assertThat(result.hits().get(0).what()).isEqualTo("topics.collection");
        assertThat(result.hits().get(0).line()).as("the SELECT starts on line 7 of the body").isEqualTo(7);
        assertThat(result.statements()).as("non-vacuity: statements are counted").isGreaterThanOrEqualTo(3);
    }

    @Test
    void anEmptyBodyIsCountedAsNothingExamined() {
        assertThat(Rdr229BodyScan.STANDARD.scan("  -- nothing\n", DROPPED, Fn.UNATTACHED).statements()).isZero();
    }

    @Test
    void theLegacyLineFormIsOnePerTableAndColumn() {
        List<String> rows = Rdr229BodyScan.STANDARD.readsOf("select collection from nexus.topics; select t.collection from nexus.topics t; perform chunk_live_owners(1)", DROPPED, Fn.UNATTACHED);
        assertThat(rows).hasSize(1);
        assertThat(rows.get(0)).startsWith("topics.collection: ");
    }
}
