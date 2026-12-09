// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.IdUniqueIndexPass;
import org.junit.jupiter.api.Test;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.NodeList;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import javax.xml.parsers.DocumentBuilderFactory;

/**
 * RDR-229 P4.1 step 4, Phase E (nexus-p2m1x.35): what {@code vectors-094-rdr229-p41-step4-continue.xml} says, pinned against the lists that
 * already name the same things (the id CHECK tsvs, {@link IdUniqueIndexPass#SPECS}, {@link TenantExport#RETIRED}). The behaviour is
 * {@code Rdr229P41Step4ChangesetsIntegrationTest}'s; this is the text, which no run of one store can show for the tables a store does not hold
 * (the retired queue) or the arms a plant does not reach.
 */
public class Rdr229P41Step4ChangelogPinsTest {

    static final Path CHANGELOGS = Path.of("src", "main", "resources", "db", "changelog");
    static final Path FILE = CHANGELOGS.resolve("vectors-094-rdr229-p41-step4-continue.xml");
    static final String PREFIX = "rdr229-p41-step4-";

    /** table, its name columns in the order the changeset drops them. */
    static final Map<String, List<String>> TABLES = new LinkedHashMap<>();

    static {
        TABLES.put("taxonomy_centroids", List.of("collection"));
        TABLES.put("document_aspects", List.of("collection"));
        TABLES.put("topics", List.of("collection"));
        TABLES.put("taxonomy_meta", List.of("collection"));
        TABLES.put("document_highlights", List.of("collection"));
        TABLES.put("canary_query_ring", List.of("collection"));
        TABLES.put("aspect_extraction_queue", List.of("collection"));
        TABLES.put("catalog_documents", List.of("physical_collection"));
        TABLES.put("chash_remap", List.of("source_collection", "target_collection"));
        TABLES.put("pdf_pipeline", List.of("collection"));
        TABLES.put("reembed_jobs", List.of("source_collection", "target_collection"));
    }

    static final Pattern FORBIDDEN = Pattern.compile(
        "\\b(chunks|chunks_m|catalog_document_chunks|topic_assignments|chunk_orphaned_at)\\b|partition_|pci_", Pattern.CASE_INSENSITIVE);

    public record Cs(String id, String author, String failOnError, Element preConditions, String checkText, String onFail, String onError, String comment,
              String sql, String rollback) { }

    public static Map<String, Cs> read() throws Exception {
        assertThat(FILE).as("the Phase E changelog exists").exists();
        Document doc = DocumentBuilderFactory.newInstance().newDocumentBuilder().parse(FILE.toFile());
        NodeList sets = doc.getElementsByTagName("changeSet");
        Map<String, Cs> out = new LinkedHashMap<>();
        for (int i = 0; i < sets.getLength(); i++) {
            Element e = (Element) sets.item(i);
            Element pre = (Element) first(e, "preConditions");
            Element check = pre == null ? null : (Element) first(pre, "sqlCheck");
            Element sql = (Element) first(e, "sql");
            Element rb = (Element) first(e, "rollback");
            out.put(e.getAttribute("id"), new Cs(e.getAttribute("id"), e.getAttribute("author"), e.getAttribute("failOnError"), pre,
                check == null ? null : check.getTextContent().strip(), pre == null ? null : pre.getAttribute("onFail"),
                pre == null ? null : pre.getAttribute("onError"), first(e, "comment") == null ? "" : first(e, "comment").getTextContent(),
                sql == null ? "" : sql.getTextContent(), rb == null ? "" : rb.getTextContent()));
        }
        return out;
    }

    private static org.w3c.dom.Node first(Element e, String tag) {
        NodeList n = e.getElementsByTagName(tag);
        return n.getLength() == 0 ? null : n.item(0);
    }

    static String sqlOf(Cs c) {
        return c.sql().replaceAll("\\s+", " ");
    }

    @Test
    void theFileHoldsExactlyTheElevenChangesetsOneRecoveryPolicyEach() throws Exception {
        Map<String, Cs> all = read();
        Set<String> expected = new LinkedHashSet<>();
        TABLES.keySet().forEach(t -> expected.add(PREFIX + t));
        assertThat(all.keySet()).containsExactlyInAnyOrderElementsOf(expected);
        for (Cs c : all.values()) {
            assertThat(c.author()).as(c.id()).isEqualTo("nexus-p2m1x.35");
            assertThat(c.failOnError()).as("%s: a lock wait or a late violation is a skip with a retry, never a failed boot", c.id()).isEqualTo("false");
            assertThat(c.onFail()).as("%s: skipped unrecorded, retried at every boot", c.id()).isEqualTo("CONTINUE");
            assertThat(c.onError()).as(c.id()).isEqualTo("CONTINUE");
            assertThat(c.preConditions().getElementsByTagName("sqlCheck").getLength()).as("%s: one check", c.id()).isEqualTo(1);
            assertThat(c.checkText()).as(c.id()).startsWith("SELECT CASE WHEN");
            // the three tables the catalog-052 residue moves' templates name wait while one of those moves is open (complete = CompletionCheck's rule: completed, or superseded by a complete move)
            boolean residueTable = List.of("rdr229-p41-step4-catalog_documents", "rdr229-p41-step4-document_aspects", "rdr229-p41-step4-document_highlights").contains(c.id());
            if (residueTable) {
                assertThat(c.checkText()).as("%s waits on the residue moves", c.id()).contains("r.label LIKE 'rdr229-p31-residue-%'").contains("WITH RECURSIVE done(label)")
                    .contains("m.supersedes");
            } else {
                assertThat(c.checkText()).as("%s names no residue move", c.id()).doesNotContain("rdr229-p31-residue");
            }
            assertThat(c.sql().strip()).as("%s: a 5 s lock_timeout first", c.id()).startsWith("SET LOCAL lock_timeout = '5s';");
            assertThat(c.rollback()).as("%s has a rollback", c.id()).isNotBlank();
            assertThat(c.comment()).as("%s states its data effect (test_changelog_data_effect_lint)", c.id()).contains("DATA EFFECT");
        }
    }

    @Test
    void eachPreconditionNamesItsOwnStampTheDropMoveAndItsReplacementIndexes() throws Exception {
        Map<String, Cs> all = read();
        Map<String, List<String>> indexes = replacementIndexes();
        for (String table : TABLES.keySet()) {
            Cs c = all.get(PREFIX + table);
            String check = c.checkText();
            assertThat(check).as("%s: RDR-246 rule 3, its own stamp label", table).contains("data_moves").contains("completed_at")
                .contains("'rdr229-stamp-" + table + "'");
            for (String other : TABLES.keySet()) {
                if (!other.equals(table)) {
                    assertThat(check).as("%s waits on no other table's stamp", table).doesNotContain("'rdr229-stamp-" + other + "'");
                }
            }
            assertThat(check).as("%s: the drop move is complete (the queue's too: its kept-table arm waits like the others)", table)
                .contains("'rdr229-p41-drop'");
            for (String index : indexes.get(table)) {
                assertThat(check).as("%s: %s is valid and ready", table, index).contains("to_regclass('nexus." + index + "')")
                    .contains("indisvalid").contains("indisready");
            }
        }
        assertThat(all.get(PREFIX + "catalog_documents").checkText()).as("form A must have rewritten collection_doc_counts")
            .contains("databasechangelog").contains("'vectors-078-13'");
        assertThat(all.get(PREFIX + "reembed_jobs").checkText()).as("the source-model move reads source_collection").contains("'rdr229-reembed-source-model'");
    }

    @Test
    void theIdChecksAreTheOnesTheTsvsNameAndMustBeValidated() throws Exception {
        Map<String, Cs> all = read();
        Map<String, String> notNull = new LinkedHashMap<>();
        for (String line : Files.readAllLines(Path.of("src", "main", "resources", "db", "rdr229", "p41-idnn-checks.tsv"))) {
            String[] f = line.split("\t");
            if (!line.startsWith("#") && f.length == 5 && !f[0].equals("table") && TABLES.containsKey(f[0])) notNull.put(f[0], f[3]);
        }
        for (String line : Files.readAllLines(Path.of("src", "main", "resources", "db", "rdr229", "p31-checks.tsv"))) {
            String[] f = line.split("\t");
            if (!line.startsWith("#") && f.length == 5 && f[0].equals("taxonomy_centroids") && f[4].equals("NOT_NULL")) notNull.put(f[0], f[3]);
        }
        assertThat(notNull.keySet()).as("non-vacuity: nine tables carry a NOT NULL id CHECK (the other two names are nullable)").hasSize(9)
            .doesNotContain("document_highlights", "catalog_documents");
        // the NAME_ID checks (the name is empty exactly where the id is NULL) of the tables whose NOT NULL check does not cover the name column the
        // changeset drops: the two nullable-name tables, and the target column of the two tables whose NOT NULL check is on the source side
        Map<String, List<String>> nameId = new LinkedHashMap<>();
        for (String line : Files.readAllLines(Path.of("src", "main", "resources", "db", "rdr229", "p31-checks.tsv"))) {
            String[] f = line.split("\t");
            if (line.startsWith("#") || f.length != 5 || !f[4].equals("NAME_ID") || !TABLES.containsKey(f[0])) continue;
            boolean nullableName = !notNull.containsKey(f[0]);
            boolean targetSide = f[1].equals("target_collection");
            if (nullableName || targetSide) nameId.computeIfAbsent(f[0], k -> new ArrayList<>()).add(f[3]);
        }
        assertThat(nameId).as("non-vacuity: exactly these four tables carry a NAME_ID arm").containsOnlyKeys(
            "document_highlights", "catalog_documents", "chash_remap", "reembed_jobs");
        assertThat(nameId.get("chash_remap")).containsExactly("chash_remap_target_collection_id_check");
        assertThat(nameId.get("reembed_jobs")).containsExactly("reembed_jobs_target_collection_id_check");
        for (String table : TABLES.keySet()) {
            String check = all.get(PREFIX + table).checkText();
            if (notNull.containsKey(table)) {
                assertThat(check).as("%s: its NOT NULL id CHECK is validated", table).contains("'" + notNull.get(table) + "'").contains("convalidated");
            }
            if (nameId.containsKey(table)) {
                for (String name : nameId.get(table)) {
                    assertThat(check).as("%s: its NAME_ID CHECK %s is validated", table, name)
                        .containsPattern("conname = '" + name + "' AND convalidated");
                }
            }
            long validated = java.util.regex.Pattern.compile("convalidated").matcher(check).results().count();
            assertThat(validated).as("%s: exactly the id CHECKs the tsvs name are waited on, each once (a NOT NULL one, and a NAME_ID one per arm)", table)
                .isEqualTo((notNull.containsKey(table) ? 1 : 0) + nameId.getOrDefault(table, List.of()).size());
        }
    }

    @Test
    void theQueueChangesetPassesWhereTheTableOrItsColumnIsAbsentSoItIsRecordedNotSkippedForEver() throws Exception {
        Cs q = read().get(PREFIX + "aspect_extraction_queue");
        assertThat(q.checkText()).contains("to_regclass('nexus.aspect_extraction_queue') IS NULL").contains("'collection_id'");
        assertThat(q.checkText()).as("an owner the migrating role does not hold is a retry, as vectors-090-15").contains("pg_has_role(current_user");
        assertThat(q.checkText()).as("a kept queue waits for its own stamp and the drop move").contains("'rdr229-stamp-aspect_extraction_queue'")
            .contains("'rdr229-p41-drop'");
        assertThat(q.checkText()).as("a table without the name column is the other absent arm").contains("WHEN NOT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = to_regclass('nexus.aspect_extraction_queue') AND a.attname = 'collection'");
        assertThat(sqlOf(q)).as("the body is guarded for the absent table").contains("DO $").contains("to_regclass('nexus.aspect_extraction_queue') IS NOT NULL");
    }

    @Test
    void eachBodyDropsItsOwnTriggerThenFunctionThenItsNameColumnsAndNamesNoChunkFamilyObject() throws Exception {
        Map<String, Cs> all = read();
        for (var e : TABLES.entrySet()) {
            String table = e.getKey();
            String body = sqlOf(all.get(PREFIX + table));
            assertThat(FORBIDDEN.matcher(body).find()).as("%s: the CONTINUE lint refuses a chunk-family, leaf, partition_ or pci_ name", table).isFalse();
            int trigger = body.indexOf("DROP TRIGGER IF EXISTS trg_" + table + "_name_from_id ON nexus." + table);
            int function = body.indexOf("DROP FUNCTION IF EXISTS nexus." + table + "_name_from_id()");
            assertThat(trigger).as("%s drops its W-B trigger", table).isGreaterThan(0);
            assertThat(function).as("%s drops its W-B function after the trigger", table).isGreaterThan(trigger);
            for (String column : e.getValue()) {
                int drop = body.indexOf(column);
                assertThat(body).as("%s drops %s", table, column).contains("DROP COLUMN IF EXISTS " + column);
                assertThat(body.indexOf("DROP COLUMN IF EXISTS " + column)).as("%s: the column goes after the trigger and function", table).isGreaterThan(function);
                assertThat(drop).isGreaterThan(0);
            }
            assertThat(body).as("%s: the drop is RESTRICT, never CASCADE (a view over the column refuses it)", table).doesNotContainIgnoringCase("CASCADE");
        }
    }

    @Test
    void theProseSaysWhatRestrictRefusesAndWhatItDoesNot() throws Exception {
        String file = Files.readString(FILE);
        for (Cs c : read().values()) {
            assertThat(c.comment()).as("%s: RESTRICT refuses views, column triggers, foreign keys and policies; it does not refuse a function body (late-bound)", c.id())
                .contains("views, column triggers, foreign keys and policies").doesNotContain("view or function");
            assertThat(c.comment()).as("%s: the function readers are covered elsewhere, and the comment says where", c.id())
                .contains("P3.7 rename").contains("Phase H").contains("pg_proc");
            assertThat(c.comment()).as("%s: lock_timeout bounds the lock wait, not a build", c.id()).doesNotContain("bounded by the 5 s lock_timeout");
        }
        assertThat(file).as("the header says the same").doesNotContain("view or function").doesNotContain("a view or a function");
        assertThat(file).as("the header gives the real reason the queue is recorded at the first boot")
            .contains("every-id-applied").doesNotContain("would ask for a restart at every boot");
    }

    @Test
    void theKeyStepsAreThePlanned() throws Exception {
        Map<String, Cs> all = read();
        for (String t : List.of("taxonomy_meta", "canary_query_ring", "chash_remap")) {
            String twin = IdUniqueIndexPass.SPECS.stream().filter(s -> s.table().equals(t) && s.unique()).map(IdUniqueIndexPass.Spec::index).findFirst().orElseThrow();
            assertThat(sqlOf(all.get(PREFIX + t))).as("%s: the id twin becomes the primary key, under its own name", t)
                .contains("ADD CONSTRAINT " + twin + " PRIMARY KEY USING INDEX " + twin);
        }
        assertThat(sqlOf(all.get(PREFIX + "taxonomy_centroids"))).as("centroids: a plain primary key and its UNIQUE gone in the same ALTER")
            .contains("DROP CONSTRAINT IF EXISTS taxonomy_centroids_cid_uq")
            .contains("ADD CONSTRAINT taxonomy_centroids_pk PRIMARY KEY (tenant_id, collection_id, topic_id, embedding_model)");
        for (String t : List.of("document_aspects", "topics", "document_highlights", "pdf_pipeline", "reembed_jobs", "catalog_documents")) {
            assertThat(sqlOf(all.get(PREFIX + t))).as("%s: no key step", t).doesNotContain("PRIMARY KEY");
        }
        assertThat(sqlOf(all.get(PREFIX + "catalog_documents"))).as("RDR-246 rule 2: nothing on a growing table but the column drop")
            .doesNotContain("ADD CONSTRAINT").doesNotContain("VALIDATE").doesNotContain("SET NOT NULL");
    }

    @Test
    void theReplacementIndexesAreIdUniqueIndexPassSpecsPlusTheCentroidsParentUnique() throws Exception {
        Map<String, List<String>> indexes = replacementIndexes();
        Set<String> fromSpecs = new LinkedHashSet<>();
        for (var s : IdUniqueIndexPass.SPECS) {
            if (TABLES.containsKey(s.table())) fromSpecs.add(s.table() + ":" + s.index());
        }
        Set<String> inFile = new LinkedHashSet<>();
        for (var e : indexes.entrySet()) {
            for (String i : e.getValue()) inFile.add(e.getKey() + ":" + i);
        }
        fromSpecs.add("taxonomy_centroids:taxonomy_centroids_cid_uq");
        assertThat(inFile).as("every replacement index of a table of the step, and no other").isEqualTo(fromSpecs);
    }

    @Test
    void theMasterIncludesItAfterVectors091AndBeforeTheGrants() throws Exception {
        String master = Files.readString(CHANGELOGS.resolve("db.changelog-master.xml"));
        int at = master.indexOf("<include file=\"db/changelog/vectors-094-rdr229-p41-step4-continue.xml\"/>");
        assertThat(at).as("included").isGreaterThan(0);
        assertThat(at).isGreaterThan(master.indexOf("<include file=\"db/changelog/vectors-091-reembed-source-model.xml\"/>"));
        assertThat(at).isLessThan(master.indexOf("<include file=\"db/changelog/grants-nexus-svc.xml\"/>"));
    }

    @Test
    void theRetiredEntriesOfTheElevenTablesNameTheirOwnChangesetsNotThePlaceholder() throws Exception {
        List<String> problems = new ArrayList<>();
        int seen = 0;
        for (var r : TenantExport.RETIRED) {
            if (!TABLES.containsKey(r.table())) continue;
            seen++;
            if (!r.changeset().equals(PREFIX + r.table())) problems.add(r.table() + "." + r.column() + " names " + r.changeset());
            assertThat(TABLES.get(r.table())).as("%s.%s is a column the changeset drops", r.table(), r.column()).contains(r.column());
        }
        assertThat(seen).as("the thirteen name columns of the eleven tables").isEqualTo(13);
        assertThat(problems).isEmpty();
    }

    /** The replacement indexes each precondition names, read from its {@code to_regclass('nexus.<index>')} operands. */
    static Map<String, List<String>> replacementIndexes() throws Exception {
        Map<String, List<String>> out = new LinkedHashMap<>();
        Pattern p = Pattern.compile("to_regclass\\('nexus\\.([a-z0-9_]+)'\\)");
        for (var c : read().entrySet()) {
            String table = c.getKey().substring(PREFIX.length());
            List<String> names = new ArrayList<>();
            var m = p.matcher(c.getValue().checkText());
            while (m.find()) {
                if (!m.group(1).equals(table)) names.add(m.group(1));
            }
            out.put(table, names);
        }
        return out;
    }
}
