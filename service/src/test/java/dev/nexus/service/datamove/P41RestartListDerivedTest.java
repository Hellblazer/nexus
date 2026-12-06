// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.P41DropGuard;
import org.junit.jupiter.api.Test;
import org.w3c.dom.Document;
import org.w3c.dom.Element;
import org.w3c.dom.Node;
import org.w3c.dom.NodeList;

import javax.xml.parsers.DocumentBuilderFactory;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, critique S3): the restart list ({@code p41-restart-changesets.txt}) is DERIVED from the changelog, not trusted.
 * A changeset that waits for the drop move ({@link P41DropGuard#LABEL}) in its precondition applies only at a boot after the move, so it must be on the list
 * (or the restart entry never asks for it), and a listed id must be such a changeset (or the entry asks for a restart that can never apply it). A listed
 * changeset's precondition may skip it with MARK_RAN only for a table that does not exist: a MARK_RAN guard that holds the drop-readiness condition records
 * the skip as applied, so the entry would stop asking while the changeset never ran.
 *
 * <p>Phase E (nexus-p2m1x.35) put the first ones on the list and the floor under this test: it fails the first commit that adds a changeset without its
 * list line, or a line without its changeset, and a list that falls below the eleven step-4 ids. The checker is exercised on synthetic changelogs below, so
 * the rule is known to fire.
 */
class P41RestartListDerivedTest {

    private static final Path CHANGELOGS = Path.of("src", "main", "resources", "db", "changelog");

    /** The changesets (id to its changelog file) whose preConditions mention the drop move's label, and the ids whose MARK_RAN preConditions do. */
    record Derived(java.util.Map<String, String> waiting, Set<String> markRanOnTheMove) { }

    static Derived derive(java.util.Map<String, String> changelogsByFile) throws Exception {
        var waiting = new TreeMap<String, String>();
        var markRan = new TreeSet<String>();
        for (var file : changelogsByFile.entrySet()) {
            DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();
            f.setNamespaceAware(true);
            f.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
            Document doc = f.newDocumentBuilder().parse(new ByteArrayInputStream(file.getValue().getBytes(StandardCharsets.UTF_8)));
            NodeList sets = doc.getElementsByTagNameNS("*", "changeSet");
            for (int i = 0; i < sets.getLength(); i++) {
                Element cs = (Element) sets.item(i);
                for (Node n = cs.getFirstChild(); n != null; n = n.getNextSibling()) {
                    if (n instanceof Element pre && "preConditions".equals(pre.getLocalName()) && pre.getTextContent().contains(P41DropGuard.LABEL)) {
                        waiting.put(cs.getAttribute("id"), file.getKey());
                        if ("MARK_RAN".equals(pre.getAttribute("onFail")) || "MARK_RAN".equals(pre.getAttribute("onError"))) {
                            markRan.add(cs.getAttribute("id"));
                        }
                    }
                }
            }
        }
        return new Derived(waiting, markRan);
    }

    /** The problems: ids that wait for the move and are not listed, listed ids that do not wait for it, and a listed id whose MARK_RAN guard holds the move. */
    static List<String> problems(Derived derived, Set<String> listed) {
        List<String> out = new ArrayList<>();
        for (var w : derived.waiting().entrySet()) {
            if (!listed.contains(w.getKey())) {
                out.add(w.getKey() + " (" + w.getValue() + ") waits for " + P41DropGuard.LABEL + " in its precondition and is not in p41-restart-changesets.txt");
            }
        }
        for (String id : listed) {
            if (!derived.waiting().containsKey(id)) {
                out.add(id + " is listed in p41-restart-changesets.txt and no changeset of that id has a precondition naming " + P41DropGuard.LABEL);
            } else if (derived.markRanOnTheMove().contains(id)) {
                out.add(id + " skips with MARK_RAN on a precondition that names " + P41DropGuard.LABEL + ": the skip is recorded as applied, so the restart entry stops asking while the changeset never ran (MARK_RAN may guard only a table-exists precondition)");
            }
        }
        return out;
    }

    private static String changelog(String id, String preConditionsAttrs, String sqlCheck) {
        return "<databaseChangeLog xmlns=\"http://www.liquibase.org/xml/ns/dbchangelog\"><changeSet id=\"" + id + "\" author=\"t\">"
            + "<preConditions " + preConditionsAttrs + "><sqlCheck expectedResult=\"1\">" + sqlCheck + "</sqlCheck></preConditions><comment>synthetic</comment></changeSet></databaseChangeLog>";
    }

    // ── the checker, on synthetic changelogs ─────────────────────────────────────────────────────────────

    private static final String WAITS = "the move " + P41DropGuard.LABEL + " is complete";

    @Test
    void aChangesetWaitingForTheMoveThatIsNotListedIsAProblem() throws Exception {
        var d = derive(java.util.Map.of("a.xml", changelog("e-1", "onFail=\"CONTINUE\"", WAITS)));
        assertThat(d.waiting()).as("non-vacuity: the checker found the waiting changeset").containsOnlyKeys("e-1");
        assertThat(problems(d, Set.of())).singleElement().asString().contains("e-1").contains("not in p41-restart-changesets.txt");
        assertThat(problems(d, Set.of("e-1"))).isEmpty();
    }

    @Test
    void aListedIdWithNoSuchChangesetIsAProblem() throws Exception {
        var d = derive(java.util.Map.of("a.xml", changelog("e-2", "onFail=\"CONTINUE\"", "a table of the schema exists")));
        assertThat(d.waiting()).as("a changeset that does not name the move is not one that waits for it").isEmpty();
        assertThat(problems(d, Set.of("e-2"))).singleElement().asString().contains("e-2").contains("no changeset of that id");
        assertThat(problems(d, Set.of("ghost-1"))).singleElement().asString().contains("ghost-1");
    }

    @Test
    void aMarkRanGuardOnTheDropReadinessPreconditionOfAListedChangesetIsAProblem() throws Exception {
        var d = derive(java.util.Map.of("a.xml", changelog("e-3", "onFail=\"MARK_RAN\"", WAITS)));
        assertThat(problems(d, Set.of("e-3"))).singleElement().asString().contains("e-3").contains("MARK_RAN");
        var onError = derive(java.util.Map.of("a.xml", changelog("e-4", "onFail=\"CONTINUE\" onError=\"MARK_RAN\"", WAITS)));
        assertThat(problems(onError, Set.of("e-4"))).singleElement().asString().contains("MARK_RAN");
        var fine = derive(java.util.Map.of("a.xml", changelog("e-5", "onFail=\"MARK_RAN\"", "a_table exists")));
        assertThat(problems(fine, Set.of())).as("a MARK_RAN guard on a table-exists precondition that does not name the move is not a problem").isEmpty();
    }

    // ── the real tree ────────────────────────────────────────────────────────────────────────────────────

    @Test
    void theListIsExactlyTheChangesetsWhosePreconditionNamesTheDropMove() throws Exception {
        var files = new TreeMap<String, String>();
        try (Stream<Path> walk = Files.walk(CHANGELOGS)) {
            for (Path p : walk.filter(x -> x.toString().endsWith(".xml")).sorted().toList()) {
                files.put(CHANGELOGS.relativize(p).toString(), Files.readString(p));
            }
        } catch (IOException e) {
            throw new AssertionError("the changelog directory is read from the module directory: " + e, e);
        }
        assertThat(files).as("non-vacuity: the changelogs were read").hasSizeGreaterThan(100);
        Derived derived = derive(files);
        Set<String> listed = P41RestartChangesets.fromResource();
        assertThat(problems(derived, listed)).as("the list is derived from the changelog").isEmpty();
        assertThat(derived.waiting().keySet()).as("the list is exactly the derived set").isEqualTo(listed);
        // Phase E's floor (nexus-p2m1x.35): the eleven step-4 changesets wait for the drop move (the queue's too: its kept-table arm names it), so a list that
        // silently loses one, or a changeset that stops naming the move, cannot pass as "derived and listed alike"
        assertThat(listed).as("non-vacuity: at least the eleven step-4 changesets are on the list").hasSizeGreaterThanOrEqualTo(11);
        assertThat(listed.stream().filter(id -> id.startsWith("rdr229-p41-step4-")).count()).as("the eleven step-4 ids").isEqualTo(11);
    }
}
