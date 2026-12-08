// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.db.P41DropGuard;
import dev.nexus.service.vectors.Rdr229SwapMove;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.stream.IntStream;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 Phase C (nexus-p2m1x.35, P41-C): the drop move's definition and the structure of its {@code on_complete}, without a database. The
 * move runs for real in {@link P41DropMoveIntegrationTest}, which checks the schema it leaves against the catalog.
 *
 * <p>This class holds no SQL text. It parses the resource into statements ({@link #parse}), each a kind, a target table and an object name taken
 * from the statement's own words, and checks that list against names that come from the sources: the survivor functions from the two TSVs, the
 * constraint names from {@link Rdr229SwapMove}, the dropped columns from {@code p31-checks.tsv} ({@link P31Checks}), the twin index from
 * {@link ArbiterTwins}. Each check is a method over the parsed list, and {@link #eachCheckFailsOnItsPlantedDefect} plants the defect it guards.
 *
 * <p>The survivor list is never typed here: it is the union of the function names of the writer census ({@code p31-writer-census.tsv}, the
 * {@code sql_function} rows) and of the reader dispositions ({@code p35b-reader-dispositions.tsv}, the {@code both}, {@code writer-kept} and
 * {@code unchanged-fallback} function rows), recomputed from the two files on every run. The census has 49 rows over 25 distinct functions;
 * the RDR's 25 is the distinct count, the design's 49 the row count (T1 7dc41ee1, reconciled 2026-12-05).
 */
class P41DropMoveDefinitionTest {

    /** What a top-level statement of the resource is, by its leading words ({@link #classify}); {@code OTHER} is any statement not named here. */
    enum Kind {
        DO, CREATE_FUNCTION, CREATE_VIEW, DROP_FUNCTION, DROP_TRIGGER,
        ALTER_TABLE_DROP_CONSTRAINT, ALTER_TABLE_RENAME_CONSTRAINT, ALTER_TABLE_ALTER_CONSTRAINT, ALTER_TABLE_ADD_CONSTRAINT,
        ALTER_TABLE_DROP_COLUMN, ALTER_TABLE_ALTER_COLUMN, ALTER_TABLE_ADD_COLUMN, OTHER
    }

    /**
     * One statement. {@code words} are those of the statement outside quotes, comments and dollar-quoted bodies; {@code bodyWords} those of its
     * dollar-quoted bodies with RAISE statements removed (a message may say any word); {@code raiseWords} those of the bodies as written.
     */
    record Stmt(Kind kind, String table, String object, List<String> words, List<String> bodyWords, List<String> raiseWords) {
        Stmt withWords(List<String> w) {
            return new Stmt(kind, table, object, w, bodyWords, raiseWords);
        }

        Stmt withBodyWords(List<String> w) {
            return new Stmt(kind, table, object, words, w, raiseWords);
        }

        Stmt withRaiseWords(List<String> w) {
            return new Stmt(kind, table, object, words, bodyWords, w);
        }
    }

    /** A statement the on_complete must hold: its kind, its table (null: any), its object, and words that must follow one another in it. */
    record Pick(Kind kind, String table, String object, List<String> must) {
        boolean matches(Stmt s) {
            return s.kind() == kind && (table == null || table.equals(s.table())) && object.equals(s.object()) && contains(s.words(), must);
        }
    }

    private static final Pattern DOLLAR_TAG = Pattern.compile("\\$([A-Za-z0-9_]*)\\$");
    private static final Pattern WORD_SPLIT = Pattern.compile("[^A-Za-z0-9_.]+");
    private static final Pattern RAISE_STATEMENT = Pattern.compile("(?is)\\braise\\b[^;]*;");
    private static final Set<String> NOISE = Set.of("OR", "REPLACE", "IF", "EXISTS");

    /** The tables step 2 drops a name column from: {@code <alias>.collection} on one of them names a column that is gone. */
    private static final Set<String> CHUNK_FAMILY_TABLES = Set.of("chunks", "catalog_document_chunks", "chunk_orphaned_at", "topic_assignments");
    private static final Set<String> FROM_WORDS = Set.of("from", "join", "update", "into", "only");
    /** What can follow a table in a FROM list without being its alias. */
    private static final Set<String> NOT_AN_ALIAS = Set.of("where", "on", "join", "left", "right", "inner", "cross", "full", "outer", "natural",
        "lateral", "set", "using", "group", "order", "limit", "offset", "for", "union", "intersect", "except", "select", "values", "returning",
        "and", "or", "tablesample", "having", "window", "when", "then", "else", "end", "is", "not", "in");

    /**
     * The aliases ONE body binds to the chunk family's tables, read from the body itself ({@code FROM chunks c}, {@code JOIN nexus.chunks AS ct}),
     * plus the table names, which qualify a column without an alias. A fixed set of aliases misses the ones a body picks for itself.
     */
    static Set<String> chunkFamilyAliases(List<String> bodyWords) {
        Set<String> aliases = new TreeSet<>(CHUNK_FAMILY_TABLES);
        for (int i = 1; i < bodyWords.size(); i++) {
            String w = bodyWords.get(i).toLowerCase(Locale.ROOT);
            String table = w.startsWith("nexus.") ? w.substring("nexus.".length()) : w;
            if (!CHUNK_FAMILY_TABLES.contains(table) || !FROM_WORDS.contains(bodyWords.get(i - 1).toLowerCase(Locale.ROOT))) {
                continue;
            }
            int at = i + 1;
            if (at < bodyWords.size() && bodyWords.get(at).equalsIgnoreCase("as")) {
                at++;
            }
            if (at < bodyWords.size()) {
                String alias = bodyWords.get(at).toLowerCase(Locale.ROOT);
                if (!NOT_AN_ALIAS.contains(alias) && alias.indexOf('.') < 0) {
                    aliases.add(alias);
                }
            }
        }
        return aliases;
    }

    @Test
    void aBodysAliasesAreReadFromItsFromAndJoinNotFromAFixedSet() {
        assertThat(chunkFamilyAliases(List.of("SELECT", "FROM", "nexus.catalog_document_chunks", "lm", "JOIN", "chunks", "AS", "mc", "ON", "x")))
            .contains("lm", "mc", "chunks", "catalog_document_chunks");
        assertThat(chunkFamilyAliases(List.of("FROM", "chunks", "WHERE", "UPDATE", "chunk_orphaned_at", "oc", "SET", "x")))
            .as("a keyword after the table is not its alias; an UPDATE alias is").contains("oc").doesNotContain("where", "set");
        assertThat(chunkFamilyAliases(List.of("FROM", "catalog_collections", "cc"))).as("another table's alias").doesNotContain("cc");
    }

    // ── the move's row ─────────────────────────────────────────────────────────────────────────────────────────

    @Test
    void theLabelIsTheGuardsLabelAndTheRowIsTheNameKeyDropMovesShape() {
        assertThat(P41DropMove.LABEL).as("every guard that refuses a rollback past the drop matches this label exactly")
            .isEqualTo(P41DropGuard.LABEL).isEqualTo("rdr229-p41-drop");
        assertThat(P41DropMove.DRIVING_SCHEMA).isEqualTo(NameKeyDropMove.DRIVING_SCHEMA);
        assertThat(P41DropMove.DRIVING_TABLE).as("the small registry, so the move is short").isEqualTo(NameKeyDropMove.DRIVING_TABLE);
        assertThat(P41DropMove.CHUNK_SIZE).isEqualTo(10_000);
        assertThat(P41DropMove.SLEEP_MS).isEqualTo(8_000);
        assertThat(P41DropMove.STATEMENT_TIMEOUT_MS).as("lock_timeout 700 ms under deadlock_timeout 1 s; raised only with a measured figure").isEqualTo(1_400);
        assertThat(P41DropMove.TEMPLATE).contains("<driving_table>").contains("<chunking_clause>");
        assertThat(unqualifiedWords(P41DropMove.TEMPLATE)).contains("collection_id", "NULL");
        assertThat(unqualifiedWords(P41DropMove.VERIFICATION)).contains("collection_id", "NULL");
        assertThat(P41DropMove.VERIFICATION).contains("$1");
    }

    @Test
    void theChangesetIdNamesTheRegisteringEngine() {
        assertThat(P41DropMove.changesetId("9.9.9")).isEqualTo(P41DropMove.CHANGESET_ID_PREFIX + "9.9.9").startsWith("engine:" + P41DropGuard.LABEL);
        assertThatThrownBy(() -> P41DropMove.changesetId(" ")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> P41DropMove.changesetId(null)).isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void theMoveIsClassedChunkFamilyByItsOnCompleteText() {
        DataMove m = new DataMove(P41DropMove.LABEL, P41DropMove.TEMPLATE, P41DropMove.DRIVING_SCHEMA, P41DropMove.DRIVING_TABLE,
            P41DropMove.CHUNK_SIZE, P41DropMove.SLEEP_MS, P41DropMove.STATEMENT_TIMEOUT_MS, P41DropMove.VERIFICATION,
            P41DropMove.onComplete(), null, null, null, 0, null, null, DataMove.DEFAULT_VERIFY_STATEMENT_TIMEOUT_MS);
        assertThat(ChunkFamily.touches(m)).as("its on_complete names nexus.chunks: ChunkFamily counts it by that text").isTrue();
        assertThat(VerifyingFinisher.lockTimeoutMs(m)).as("half the statement bound, under deadlock_timeout").isEqualTo(700);
        assertThat(m.unbounded()).as("a bounded move: its on_complete runs in the transaction that writes completed_at (VerifyingFinisher), which"
            + " CompletionCheck's switch on completed_at relies on").isFalse();
    }

    // ── the structure ──────────────────────────────────────────────────────────────────────────────────────────

    @Test
    void theOnCompleteHoldsExactlyTheDesignsStatementsInTheDesignsOrder() throws IOException {
        String sql = P41DropMove.onComplete();
        assertThat(sql.length()).as("non-vacuity: the resource is read whole").isGreaterThan(100_000);
        List<Stmt> stmts = parse(sql);
        assertThat(stmts).as("non-vacuity: 44 bodies, 2 views, 3 + 1 + 1 + 7 + 7 + 4 + 1 + 1 statements and 4 DO blocks").hasSize(75);
        assertThat(orderProblems(stmts, survivors())).isEmpty();
        assertThat(cascadeProblems(stmts)).isEmpty();
        assertThat(chunksKeyProblems(stmts)).as("chunks gets no primary key (Q1): its id UNIQUE is the row key").isEmpty();
        assertThat(recheckProblems(stmts)).isEmpty();
        assertThat(depsProbeProblems(stmts)).isEmpty();
        assertThat(buildsGateProblems(stmts)).isEmpty();
    }

    @Test
    void theViewsKeepSecurityInvokerAndAreRedefinedOnce() {
        List<Stmt> stmts = parse(P41DropMove.onComplete());
        assertThat(viewProblems(stmts)).isEmpty();
    }

    @Test
    void everySurvivorIsRedefinedExactlyOnceAndNothingElseIs() throws IOException {
        Set<String> survivors = survivors();
        assertThat(survivors.size()).as("non-vacuity: the two censuses name survivors (44 on 2026-12-05; a row added or lost means someone decides)")
            .isEqualTo(44);
        List<Stmt> stmts = parse(P41DropMove.onComplete());
        assertThat(survivorProblems(stmts, survivors)).isEmpty();
        assertThat(stmts.stream().filter(s -> s.kind() == Kind.CREATE_FUNCTION).count()).as("examined: one definition per survivor").isEqualTo(survivors.size());
    }

    @Test
    void noSurvivorBodyNamesADroppedNameColumnOrTheRegistrysSupersededBy() throws IOException {
        List<Stmt> stmts = parse(P41DropMove.onComplete());
        assertThat(stmts.stream().filter(s -> s.kind() == Kind.CREATE_FUNCTION).count()).as("non-vacuity: 44 bodies examined").isEqualTo(44);
        assertThat(bodyProblems(stmts)).as("a body redefined at step 2 is final: it reads no dropped column").isEmpty();
    }

    @Test
    void eachCheckFailsOnItsPlantedDefect() throws IOException {
        Set<String> survivors = survivors();
        List<Stmt> real = parse(P41DropMove.onComplete());
        assertThat(orderProblems(real, survivors)).as("the real resource is clean").isEmpty();

        // order: the rename moved before the name keys' drops
        List<Stmt> reordered = new ArrayList<>(real);
        int rename = indexOfKind(reordered, Kind.ALTER_TABLE_RENAME_CONSTRAINT);
        reordered.add(indexOfKind(reordered, Kind.ALTER_TABLE_DROP_CONSTRAINT), reordered.remove(rename));
        assertThat(orderProblems(reordered, survivors)).as("a step out of order").isNotEmpty();

        // a missing statement: the chunks column drop; and an unexpected one: a key added to chunks
        List<Stmt> noDrop = new ArrayList<>(real);
        noDrop.remove(indexOfKind(noDrop, Kind.ALTER_TABLE_DROP_COLUMN));
        assertThat(orderProblems(noDrop, survivors)).as("a missing step").isNotEmpty();
        List<Stmt> extra = new ArrayList<>(real);
        extra.add(extra.size() - 1, new Stmt(Kind.ALTER_TABLE_ADD_CONSTRAINT, "chunks", "chunks_pk", List.of("PRIMARY", "KEY"), List.of(), List.of()));
        assertThat(orderProblems(extra, survivors)).as("a statement the design does not hold").isNotEmpty();
        assertThat(chunksKeyProblems(extra)).as("a key added to chunks").isNotEmpty();

        // a cascade, and a drop that is not RESTRICT
        List<Stmt> cascading = new ArrayList<>(real);
        int col = indexOfKind(cascading, Kind.ALTER_TABLE_DROP_COLUMN);
        Stmt c = cascading.get(col);
        List<String> w = new ArrayList<>(c.words());
        w.set(w.size() - 1, "CASCADE");
        cascading.set(col, c.withWords(w));
        assertThat(cascadeProblems(cascading)).as("a cascading drop").isNotEmpty();

        // views: security_invoker lost
        List<Stmt> plain = new ArrayList<>(real);
        int view = indexOfKind(plain, Kind.CREATE_VIEW);
        List<String> vw = new ArrayList<>(plain.get(view).words());
        vw.remove("security_invoker");
        plain.set(view, plain.get(view).withWords(vw));
        assertThat(viewProblems(plain)).as("a view that lost security_invoker").isNotEmpty();
        List<Stmt> idNotLast = new ArrayList<>(real);
        List<String> iw = new ArrayList<>(idNotLast.get(view).words());
        iw.add(iw.indexOf("FROM"), "dim");
        assertThat(viewProblems(replaced(idNotLast, view, idNotLast.get(view).withWords(iw)))).as("the id not appended last").isNotEmpty();
        List<Stmt> oneView = new ArrayList<>(real);
        oneView.remove(view);
        assertThat(viewProblems(oneView)).as("a missing view").isNotEmpty();

        // survivors: a second definition, and a missing one
        String victim = survivors.iterator().next();
        List<Stmt> doubled = new ArrayList<>(real);
        doubled.add(new Stmt(Kind.CREATE_FUNCTION, null, victim, List.of(), List.of(), List.of()));
        assertThat(survivorProblems(doubled, survivors)).as("a second definition").isNotEmpty();
        List<Stmt> removed = new ArrayList<>(real);
        removed.removeIf(s -> s.kind() == Kind.CREATE_FUNCTION && s.object().equals(victim));
        assertThat(survivorProblems(removed, survivors)).as("a missing definition").isNotEmpty();
        List<Stmt> stranger = new ArrayList<>(real);
        stranger.add(new Stmt(Kind.CREATE_FUNCTION, null, "not_a_survivor", List.of(), List.of(), List.of()));
        assertThat(survivorProblems(stranger, survivors)).as("a function the censuses do not name").isNotEmpty();

        // bodies: a read of superseded_by, and of an aliased dropped column
        List<Stmt> stale = new ArrayList<>(real);
        int fn = indexOfKind(stale, Kind.CREATE_FUNCTION);
        List<String> bw = new ArrayList<>(stale.get(fn).bodyWords());
        bw.add("superseded_by");
        assertThat(bodyProblems(replaced(stale, fn, stale.get(fn).withBodyWords(bw)))).as("superseded_by in a body").isNotEmpty();
        List<String> cw = new ArrayList<>(stale.get(fn).bodyWords());
        cw.addAll(List.of("FROM", "nexus.catalog_document_chunks", "AS", "lm", "WHERE", "lm.collection"));
        assertThat(bodyProblems(replaced(stale, fn, stale.get(fn).withBodyWords(cw)))).as("a dropped column read through an alias the body picked").isNotEmpty();
        List<String> other = new ArrayList<>(stale.get(fn).bodyWords());
        other.addAll(List.of("FROM", "catalog_collections", "lm", "WHERE", "lm.collection"));
        assertThat(bodyProblems(replaced(stale, fn, stale.get(fn).withBodyWords(other)))).as("the same alias bound to a table that keeps its column").isEmpty();
        List<String> sw = new ArrayList<>(stale.get(fn).bodyWords());
        sw.addAll(List.of("JOIN", "topic_assignments", "tt", "ON", "tt.source_collection"));
        assertThat(bodyProblems(replaced(stale, fn, stale.get(fn).withBodyWords(sw)))).as("source_collection through an alias").isNotEmpty();

        // the recheck: a RAISE that does not carry the lock-not-available class
        List<Stmt> loose = new ArrayList<>(real);
        int doIdx = IntStream.range(0, loose.size()).filter(i -> loose.get(i).kind() == Kind.DO && loose.get(i).object().equals("p41recheck")).findFirst().orElseThrow();
        List<String> rw = new ArrayList<>(loose.get(doIdx).raiseWords());
        rw.remove("lock_not_available");
        assertThat(recheckProblems(replaced(loose, doIdx, loose.get(doIdx).withRaiseWords(rw)))).as("a refusal with another class").isNotEmpty();
        // the stage-B gate: missing, or refusing with another class (P0001 would fail the move for good)
        assertThat(buildsGateProblems(real)).as("the real resource is clean").isEmpty();
        List<Stmt> noGate = new ArrayList<>(real);
        noGate.remove(0);
        assertThat(buildsGateProblems(noGate)).as("no stage-B gate at the head").isNotEmpty();
        List<String> gw = new ArrayList<>(real.get(0).raiseWords());
        gw.remove("lock_not_available");
        assertThat(buildsGateProblems(replaced(real, 0, real.get(0).withRaiseWords(gw)))).as("a stage-B refusal with another class").isNotEmpty();
        List<Stmt> noCheck = new ArrayList<>(real);
        noCheck.remove(doIdx);
        assertThat(recheckProblems(noCheck)).as("no recheck at all").isNotEmpty();
    }

    /**
     * The two id NOT NULL CHECKs recheck (b) requires are named three times: in the on_complete, in the integration test that plants their absence,
     * and in p41-idnn-checks.tsv (the list the down-step and the re-add read). A rename in one and not the others would leave the recheck requiring
     * a CHECK that no changeset adds, or a test planting one the recheck does not read.
     */
    @Test
    void theIdNotNullChecksOfRecheckBAreTheTsvsAndTheIntegrationTestsPlants() throws IOException {
        Map<String, String> tsv = new TreeMap<>();
        for (String line : resource("db/rdr229/p41-idnn-checks.tsv")) {
            String[] f = line.split("\t", -1);
            if (f.length > 3 && f[4].equals("NOT_NULL")) {
                tsv.put(f[0], f[3]);
            }
        }
        assertThat(tsv).as("non-vacuity: the tsv lists the eleven tables' CHECKs").hasSize(11);
        Map<String, String> sql = new TreeMap<>();
        Matcher m = Pattern.compile("\\('(chunk_orphaned_at|catalog_document_chunks)',\\s*'(\\w+)'\\)").matcher(P41DropMove.onComplete());
        while (m.find()) {
            if (m.group(2).endsWith("_collection_id_not_null")) {
                sql.put(m.group(1), m.group(2));
            }
        }
        Map<String, String> plants = new TreeMap<>();
        P41DropMoveIntegrationTest.IDNN_CHECKS.forEach(c -> plants.put(c[0], c[1]));
        assertThat(sql).as("the on_complete's recheck names the two CHECKs").hasSize(2);
        assertThat(sql).as("on_complete == tsv rows of the two chunk-family tables")
            .containsExactlyInAnyOrderEntriesOf(Map.of("chunk_orphaned_at", tsv.get("chunk_orphaned_at"), "catalog_document_chunks", tsv.get("catalog_document_chunks")));
        assertThat(plants).as("the refusal tests plant exactly what the recheck requires").isEqualTo(sql);
    }

    // ── the checks, each over the parsed list ──────────────────────────────────────────────────────────────────

    /** The statements, in the design's groups: a statement of a group comes after every statement of the one before it, and nothing else is there. */
    private static List<String> orderProblems(List<Stmt> stmts, Set<String> survivors) {
        List<List<Pick>> groups = new ArrayList<>();
        groups.add(List.of(new Pick(Kind.DO, null, "p41builds", List.of())));   // item 0: the engine that runs this text carries stage B, before anything is read or locked
        groups.add(List.of(new Pick(Kind.DO, null, "p41recheck", List.of())));
        groups.add(List.of(new Pick(Kind.DO, null, "p41deps", List.of())));   // item 1b: the dependents probe, before any lock is taken
        groups.add(survivors.stream().map(f -> new Pick(Kind.CREATE_FUNCTION, null, f, List.of())).toList());
        groups.add(List.of(new Pick(Kind.CREATE_VIEW, null, "live_chunks", List.of()), new Pick(Kind.CREATE_VIEW, null, "collection_vector_stats", List.of())));
        List<Pick> nameKeys = new ArrayList<>();
        for (String t : Rdr229SwapMove.CHILD_TABLES) {
            nameKeys.add(new Pick(Kind.ALTER_TABLE_DROP_CONSTRAINT, t, nameKeyOf(Rdr229SwapMove.childKeyConstraint(t)), List.of("RESTRICT")));
        }
        groups.add(nameKeys);
        String manifest = Rdr229SwapMove.CHILD_TABLES.get(0);
        String idKey = Rdr229SwapMove.childKeyConstraint(manifest);
        String renamed = Rdr229SwapMove.MANIFEST_KEY_AFTER_P41_DROP;
        groups.add(List.of(new Pick(Kind.ALTER_TABLE_RENAME_CONSTRAINT, manifest, idKey, List.of(idKey, "TO", renamed))));
        groups.add(List.of(new Pick(Kind.ALTER_TABLE_ALTER_CONSTRAINT, manifest, renamed, List.of(renamed, "DEFERRABLE", "INITIALLY", "IMMEDIATE"))));
        List<String> family = chunkFamily();
        List<Pick> triggers = new ArrayList<>();
        List<Pick> functions = new ArrayList<>();
        for (String t : Rdr229SwapMove.CHILD_TABLES) {
            triggers.add(new Pick(Kind.DROP_TRIGGER, t, "trg_" + t + "_name_from_chunk", List.of()));
            functions.add(new Pick(Kind.DROP_FUNCTION, null, t + "_name_from_chunk", List.of()));
        }
        for (String t : family) {
            triggers.add(new Pick(Kind.DROP_TRIGGER, t, "trg_" + t + "_name_from_id", List.of()));
            functions.add(new Pick(Kind.DROP_FUNCTION, null, t + "_name_from_id", List.of()));
        }
        groups.add(triggers);
        groups.add(functions);
        List<Pick> columns = new ArrayList<>();
        for (P31Checks.Row r : P31Checks.load()) {
            if (r.kind().equals("NAME_ID") && family.contains(r.table())) {
                columns.add(new Pick(Kind.ALTER_TABLE_DROP_COLUMN, r.table(), r.nameColumn(), List.of(r.nameColumn(), "RESTRICT")));
            }
        }
        groups.add(columns);
        String twin = ArbiterTwins.ALL.stream().filter(a -> a.table().equals("chunk_orphaned_at")).findFirst().orElseThrow().twinIndex();
        groups.add(List.of(new Pick(Kind.ALTER_TABLE_ADD_CONSTRAINT, "chunk_orphaned_at", twin, List.of("PRIMARY", "KEY", "USING", "INDEX", twin))));
        groups.add(List.of(new Pick(Kind.ALTER_TABLE_ALTER_COLUMN, manifest, "collection_id", List.of("collection_id", "SET", "NOT", "NULL"))));
        groups.add(List.of(new Pick(Kind.DO, null, "p41post", List.of())));

        List<String> problems = new ArrayList<>();
        Set<Integer> claimed = new TreeSet<>();
        int previousMax = -1;
        for (int g = 0; g < groups.size(); g++) {
            int min = Integer.MAX_VALUE;
            int max = -1;
            for (Pick p : groups.get(g)) {
                int at = -1;
                for (int i = 0; i < stmts.size(); i++) {
                    if (p.matches(stmts.get(i))) {
                        if (at >= 0) {
                            problems.add("more than one " + p);
                        }
                        at = at < 0 ? i : at;
                    }
                }
                if (at < 0) {
                    problems.add("missing " + p);
                    continue;
                }
                claimed.add(at);
                min = Math.min(min, at);
                max = Math.max(max, at);
            }
            if (max >= 0 && min <= previousMax) {
                problems.add("group " + g + " starts at statement " + min + ", before the previous group ends at " + previousMax);
            }
            previousMax = Math.max(previousMax, max);
        }
        if (claimed.size() != stmts.size()) {
            problems.add("statements the design does not hold: " + stmts.size() + " parsed, " + claimed.size() + " accounted for");
        }
        return problems;
    }

    /** No DROP of any kind cascades. */
    private static List<String> cascadeProblems(List<Stmt> stmts) {
        List<String> problems = new ArrayList<>();
        for (Stmt s : stmts) {
            boolean drop = s.kind() == Kind.ALTER_TABLE_DROP_COLUMN || s.kind() == Kind.ALTER_TABLE_DROP_CONSTRAINT || s.kind() == Kind.DROP_FUNCTION
                || s.kind() == Kind.DROP_TRIGGER;
            if (drop && s.words().stream().anyMatch(x -> x.equalsIgnoreCase("CASCADE"))) {
                problems.add(s.kind() + " " + s.object() + " cascades");
            }
        }
        return problems;
    }

    /** Chunks takes no key: no ADD of any kind on it. */
    private static List<String> chunksKeyProblems(List<Stmt> stmts) {
        return stmts.stream().filter(s -> "chunks".equals(s.table()) && (s.kind() == Kind.ALTER_TABLE_ADD_CONSTRAINT || s.kind() == Kind.ALTER_TABLE_ADD_COLUMN))
            .map(s -> s.kind() + " on chunks: " + s.object()).toList();
    }

    /** Exactly the two views, each once, each with security_invoker on and the id appended after the label (the view's own last output column). */
    private static List<String> viewProblems(List<Stmt> stmts) {
        List<String> problems = new ArrayList<>();
        List<String> seen = new ArrayList<>();
        for (Stmt s : stmts) {
            if (s.kind() != Kind.CREATE_VIEW) {
                continue;
            }
            seen.add(s.object());
            int at = indexOfUnqualified(s.words(), s.object());
            List<String> after = at < 0 ? List.of() : s.words().subList(at + 1, Math.min(s.words().size(), at + 4));
            if (!lower(after).equals(List.of("with", "security_invoker", "true"))) {
                problems.add(s.object() + " does not set security_invoker: " + after);
            }
            int from = indexOfUnqualified(s.words(), "FROM");
            if (from < 1 || !unqualified(s.words().get(from - 1)).equals("collection_id")) {
                problems.add(s.object() + " does not end its select list with collection_id");
            }
        }
        if (!new TreeSet<>(seen).equals(new TreeSet<>(Set.of("live_chunks", "collection_vector_stats"))) || seen.size() != 2) {
            problems.add("the views are " + seen);
        }
        return problems;
    }

    /** Each survivor is defined exactly once, and no other function is. */
    private static List<String> survivorProblems(List<Stmt> stmts, Set<String> survivors) {
        Map<String, Integer> counts = new TreeMap<>();
        stmts.stream().filter(s -> s.kind() == Kind.CREATE_FUNCTION).forEach(s -> counts.merge(s.object(), 1, Integer::sum));
        List<String> problems = new ArrayList<>();
        for (String f : survivors) {
            if (counts.getOrDefault(f, 0) != 1) {
                problems.add(f + " defined " + counts.getOrDefault(f, 0) + " times");
            }
        }
        counts.keySet().stream().filter(f -> !survivors.contains(f)).forEach(f -> problems.add(f + " is not a survivor"));
        return problems;
    }

    /** Bodies read no superseded_by (dropped at step 5) and no chunk-family name column through an alias (dropped now): a survivor is redefined once. */
    static List<String> bodyProblems(List<Stmt> stmts) {
        List<String> problems = new ArrayList<>();
        for (Stmt s : stmts) {
            if (s.kind() != Kind.CREATE_FUNCTION) {
                continue;
            }
            Set<String> aliases = chunkFamilyAliases(s.bodyWords());
            for (String w : s.bodyWords()) {
                String bare = w.toLowerCase(Locale.ROOT);
                int dot = bare.lastIndexOf('.');
                String column = dot < 0 ? bare : bare.substring(dot + 1);
                String alias = dot < 0 ? "" : bare.substring(0, dot);
                if (column.equals("superseded_by")) {
                    problems.add(s.object() + " names " + w);
                } else if (column.equals("source_collection") && aliases.contains(alias)) {
                    problems.add(s.object() + " names " + w);
                } else if (column.equals("collection") && aliases.contains(alias)) {
                    problems.add(s.object() + " names " + w);
                }
            }
        }
        return problems;
    }

    /** The first DO block is the recheck: it refuses with the lock-not-available class every time it refuses, and it refuses at least three ways. */
    private static List<String> recheckProblems(List<Stmt> stmts) {
        Stmt recheck = stmts.stream().filter(s -> s.kind() == Kind.DO && s.object().equals("p41recheck")).findFirst().orElse(null);
        if (recheck == null) {
            return List.of("no recheck block");
        }
        long raises = recheck.raiseWords().stream().filter(w -> w.equalsIgnoreCase("RAISE")).count();
        long classes = recheck.raiseWords().stream().filter(w -> w.equals("lock_not_available")).count();
        List<String> problems = new ArrayList<>();
        if (raises < 3) {
            problems.add("the recheck refuses " + raises + " ways, not the three conditions");
        }
        if (raises != classes) {
            problems.add(raises + " refusals, " + classes + " of them lock_not_available");
        }
        return problems;
    }

    /**
     * The stage-B gate (item 0, confirm 54310 S1) is the first statement: it reads {@code nexus.p41_drop_builds} and refuses exactly once, with
     * {@code lock_not_available} (55P03, a retried prerequisite: P0001 would fail the move for good, and a stage-B engine would then have to clear it by hand).
     */
    private static List<String> buildsGateProblems(List<Stmt> stmts) {
        if (stmts.isEmpty() || stmts.get(0).kind() != Kind.DO || !stmts.get(0).object().equals("p41builds")) {
            return List.of("the first statement is not the stage-B gate");
        }
        Stmt gate = stmts.get(0);
        List<String> problems = new ArrayList<>();
        if (!gate.bodyWords().contains(P41DropBuilds.SETTING)) {
            problems.add("the gate does not read " + P41DropBuilds.SETTING);
        }
        long raises = gate.raiseWords().stream().filter(w -> w.equalsIgnoreCase("RAISE")).count();
        long classes = gate.raiseWords().stream().filter(w -> w.equals("lock_not_available")).count();
        if (raises != 1 || classes != 1) {
            problems.add("the gate refuses " + raises + " ways, " + classes + " of them lock_not_available");
        }
        return problems;
    }

    /**
     * The dependents probe (item 1b) comes right after the recheck and before the first statement that takes a table lock, and refuses with
     * {@code dependent_objects_still_exist} (2BP01) only: the move's retry rule keys its needs-an-operator-at-once on that SQLSTATE.
     */
    private static List<String> depsProbeProblems(List<Stmt> stmts) {
        int recheck = -1;
        int deps = -1;
        int firstAlter = -1;
        for (int i = 0; i < stmts.size(); i++) {
            Stmt s = stmts.get(i);
            if (s.kind() == Kind.DO && s.object().equals("p41recheck")) recheck = i;
            if (s.kind() == Kind.DO && s.object().equals("p41deps")) deps = i;
            if (firstAlter < 0 && s.kind().name().startsWith("ALTER_TABLE")) firstAlter = i;
        }
        List<String> problems = new ArrayList<>();
        if (deps < 0) {
            return List.of("no dependents probe block");
        }
        if (!(recheck < deps && deps < firstAlter)) {
            problems.add("the probe is not between the recheck and the first ALTER TABLE");
        }
        Stmt probe = stmts.get(deps);
        long raises = probe.raiseWords().stream().filter(w -> w.equalsIgnoreCase("RAISE")).count();
        long classes = probe.raiseWords().stream().filter(w -> w.equals("dependent_objects_still_exist")).count();
        if (raises != 1 || classes != 1) {
            problems.add("the probe refuses " + raises + " ways, " + classes + " of them dependent_objects_still_exist");
        }
        return problems;
    }

    // ── the parse ──────────────────────────────────────────────────────────────────────────────────────────────

    /**
     * Splits {@code sql} into top-level statements at semicolons outside comments, quotes and dollar-quoted bodies, and reads each one's kind, table
     * and object from its leading words. Dollar-quoted bodies are not words of the statement; they are its {@code bodyWords}.
     */
    static List<Stmt> parse(String sql) {
        List<Stmt> out = new ArrayList<>();
        StringBuilder head = new StringBuilder();
        StringBuilder bodies = new StringBuilder();
        String tag = "";
        int i = 0;
        int n = sql.length();
        while (i < n) {
            char ch = sql.charAt(i);
            if (ch == '-' && i + 1 < n && sql.charAt(i + 1) == '-') {
                while (i < n && sql.charAt(i) != '\n') {
                    i++;
                }
            } else if (ch == '/' && i + 1 < n && sql.charAt(i + 1) == '*') {
                int end = sql.indexOf("*/", i + 2);
                i = end < 0 ? n : end + 2;
            } else if (ch == '\'') {
                i++;
                while (i < n) {
                    if (sql.charAt(i) == '\'') {
                        if (i + 1 < n && sql.charAt(i + 1) == '\'') {
                            i += 2;
                            continue;
                        }
                        break;
                    }
                    i++;
                }
                i++;
                head.append(' ');
            } else if (ch == '$') {
                Matcher m = DOLLAR_TAG.matcher(sql).region(i, n);
                if (m.lookingAt()) {
                    String delimiter = m.group();
                    int close = sql.indexOf(delimiter, m.end());
                    if (close < 0) {
                        throw new IllegalStateException("unterminated dollar quote " + delimiter + " at " + i);
                    }
                    bodies.append('\n').append(stripComments(sql.substring(m.end(), close)));
                    tag = m.group(1).isEmpty() ? tag : m.group(1);
                    head.append(' ');
                    i = close + delimiter.length();
                } else {
                    head.append(ch);
                    i++;
                }
            } else if (ch == ';') {
                finish(out, head, bodies, tag);
                head.setLength(0);
                bodies.setLength(0);
                tag = "";
                i++;
            } else {
                head.append(ch);
                i++;
            }
        }
        finish(out, head, bodies, tag);
        return out;
    }

    private static void finish(List<Stmt> out, StringBuilder head, StringBuilder bodies, String tag) {
        List<String> w = words(head.toString());
        if (w.isEmpty()) {
            return;
        }
        String body = bodies.toString();
        List<String> bodyWords = words(RAISE_STATEMENT.matcher(body).replaceAll(";"));
        Stmt s = classify(w, tag, words(body), bodyWords);
        out.add(s);
    }

    private static Stmt classify(List<String> words, String tag, List<String> raiseWords, List<String> bodyWords) {
        List<String> w = new ArrayList<>();
        for (String x : words) {
            if (!NOISE.contains(x.toUpperCase(Locale.ROOT))) {
                w.add(x);
            }
        }
        String first = w.get(0).toUpperCase(Locale.ROOT);
        Kind kind = Kind.OTHER;
        String table = null;
        String object = "";
        try {
            switch (first) {
                case "DO" -> {
                    kind = Kind.DO;
                    object = tag;
                }
                case "CREATE", "DROP" -> {
                    kind = Kind.valueOf(String.join("_", first, w.get(1).toUpperCase(Locale.ROOT)));
                    object = unqualified(w.get(2));
                    if (kind == Kind.DROP_TRIGGER) {
                        table = unqualified(w.get(4));
                    }
                }
                case "ALTER" -> {
                    kind = Kind.valueOf(String.join("_", first, w.get(1).toUpperCase(Locale.ROOT), w.get(3).toUpperCase(Locale.ROOT),
                        w.get(4).toUpperCase(Locale.ROOT)));
                    table = unqualified(w.get(2));
                    object = unqualified(w.get(5));
                }
                default -> kind = Kind.OTHER;
            }
        } catch (IllegalArgumentException | IndexOutOfBoundsException e) {
            kind = Kind.OTHER;
        }
        return new Stmt(kind, table, object, List.copyOf(words), List.copyOf(bodyWords), List.copyOf(raiseWords));
    }

    // ── helpers ────────────────────────────────────────────────────────────────────────────────────────────────

    private static List<String> words(String text) {
        List<String> out = new ArrayList<>();
        for (String w : WORD_SPLIT.split(text)) {
            if (!w.isEmpty() && !w.equals(".")) {
                out.add(w);
            }
        }
        return out;
    }

    private static String stripComments(String text) {
        return text.replaceAll("--[^\\n]*", "");
    }

    private static int indexOfUnqualified(List<String> words, String name) {
        for (int i = 0; i < words.size(); i++) {
            if (unqualified(words.get(i)).equalsIgnoreCase(name)) {
                return i;
            }
        }
        return -1;
    }

    private static List<String> unqualifiedWords(String text) {
        return words(text).stream().map(P41DropMoveDefinitionTest::unqualified).toList();
    }

    private static String unqualified(String name) {
        return name.substring(name.lastIndexOf('.') + 1);
    }

    /** A child id key's name key: the name with the {@code _id} before its {@code _fk} suffix (or at its end) taken out. */
    private static String nameKeyOf(String idKey) {
        return idKey.replaceFirst("_id(_fk)?$", "$1");
    }

    private static boolean contains(List<String> words, List<String> must) {
        return must.isEmpty() || Collections.indexOfSubList(lower(words), lower(must)) >= 0;
    }

    private static List<String> lower(List<String> l) {
        return l.stream().map(x -> x.toLowerCase(Locale.ROOT)).toList();
    }

    private static List<String> chunkFamily() {
        List<String> out = new ArrayList<>();
        out.add("chunks");
        out.addAll(ChunkFamily.FOREIGN_KEY_TABLES);
        return out;
    }

    private static int indexOfKind(List<Stmt> stmts, Kind kind) {
        for (int i = 0; i < stmts.size(); i++) {
            if (stmts.get(i).kind() == kind) {
                return i;
            }
        }
        throw new AssertionError("no " + kind + " statement");
    }

    private static List<Stmt> replaced(List<Stmt> stmts, int at, Stmt with) {
        List<Stmt> copy = new ArrayList<>(stmts);
        copy.set(at, with);
        return copy;
    }

    /** The union of the census's sql_function names and the dispositions' both, writer-kept and unchanged-fallback function names. */
    static Set<String> survivors() throws IOException {
        Set<String> out = new TreeSet<>();
        for (String line : resource("rdr229/p31-writer-census.tsv")) {
            String[] f = line.split("\t", -1);
            if (f.length > 5 && f[5].equals("sql_function")) {
                out.add(f[2].trim().split("\\s+")[0].replaceFirst("^nexus\\.", ""));
            }
        }
        int census = out.size();
        assertThat(census).as("non-vacuity: the census names 25 distinct SQL functions").isEqualTo(25);
        Set<String> dispositions = Set.of("both", "writer-kept", "unchanged-fallback");
        int rows = 0;
        for (String line : resource("rdr229/p35b-reader-dispositions.tsv")) {
            String[] f = line.split("\t", -1);
            if (f[0].equals("function") && dispositions.contains(f[3])) {
                out.add(f[1].trim().replaceFirst("^nexus\\.", ""));
                rows++;
            }
        }
        assertThat(rows).as("non-vacuity: the dispositions' both (59), writer-kept (4) and unchanged-fallback (3) function rows are read").isEqualTo(66);
        return out;
    }

    private static List<String> resource(String name) throws IOException {
        try (InputStream in = P41DropMoveDefinitionTest.class.getClassLoader().getResourceAsStream(name)) {
            assertThat(in).as("test resource " + name).isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8).lines().filter(l -> !l.isBlank() && !l.startsWith("#")).toList();
        }
    }
}
