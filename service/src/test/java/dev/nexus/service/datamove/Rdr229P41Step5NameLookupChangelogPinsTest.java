// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.junit.jupiter.api.Test;
import org.w3c.dom.Document;
import org.w3c.dom.Element;

import javax.xml.parsers.DocumentBuilderFactory;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35): the shape of {@code vectors-095-rdr229-p41-step5-name-lookup-functions.xml}, read as text. One changeset; one CONTINUE precondition whose only
 * condition is the drop move's {@code completed_at}; a forward text that is {@code SET LOCAL lock_timeout} and 22 {@code CREATE OR REPLACE FUNCTION} statements and nothing else (no DROP, no ALTER,
 * no table, no CASCADE); the 22 names are the set the tests of the behaviour use and none of the four A5 owns; no body names the column step 5 drops ({@code superseded_by}, as opposed to
 * {@code superseded_by_id}), so the bodies are valid on the pre-step-5 shape and the post-step-5 one.
 */
class Rdr229P41Step5NameLookupChangelogPinsTest {

    private static final String CHANGELOG = P41Step5Support.NAME_LOOKUP_FILE;
    private static final Pattern FUNCTION = Pattern.compile("(?is)create or replace function nexus\\.(\\w+)\\(");

    private static String forwardText() throws Exception {
        return PgContainerHelper.changesetForwardText(CHANGELOG, P41Step5Support.NAME_LOOKUP_ID);
    }

    @Test
    void theFunctionsAreTheTwentyTwo_andNoneIsOneOfTheFourA5Owns() throws Exception {
        TreeSet<String> names = new TreeSet<>();
        Matcher m = FUNCTION.matcher(forwardText());
        while (m.find()) {
            assertThat(names.add(m.group(1))).as("%s is defined once", m.group(1)).isTrue();
        }
        TreeSet<String> expected = new TreeSet<>(Rdr229P41Step5NameLookupChangesetIntegrationTest.SITES.keySet());
        expected.add("catalog_collection_doc_owner");
        expected.add("catalog_collections_owner_from_docs");
        assertThat(names).isEqualTo(expected);
        assertThat(names).as("non-vacuity").hasSize(22);
        assertThat(names).doesNotContain("reaper_expire_quarantine", "reaper_expire_client_quarantine", "gc_expire_quarantine", "gc_expire_quarantine_bounded");
    }

    @Test
    void theForwardTextIsTheLockBoundAndTheFunctionDefinitionsOnly() throws Exception {
        String text = forwardText();
        assertThat(text).as("non-vacuity: the forward text is read").hasSizeGreaterThan(100_000);
        String outsideBodies = text.replaceAll("(?is)\\$(\\w*)\\$.*?\\$\\1\\$", "<body>");
        assertThat(outsideBodies).as("no DDL but the function definitions, outside the dollar-quoted bodies")
            .doesNotContainPattern("(?i)\\b(drop|alter|create\\s+(?:unique\\s+)?(?:table|index|trigger|view)|truncate|insert|update|delete)\\b");
        assertThat(outsideBodies).doesNotContainIgnoringCase("cascade").containsIgnoringCase("set local lock_timeout");
    }

    @Test
    void noBodyNamesTheColumnStep5Drops_soTheyAreValidBeforeAndAfterIt() throws Exception {
        String code = forwardText().replaceAll("(?m)--.*$", "");
        assertThat(Pattern.compile("\\bsuperseded_by\\b(?!_id)").matcher(code).find()).as("superseded_by (not _id) is dropped by step 5").isFalse();
    }

    @Test
    void theChangesetHasOneContinuePreconditionOnTheDropMoveAlone() throws Exception {
        DocumentBuilderFactory f = DocumentBuilderFactory.newInstance();
        f.setNamespaceAware(true);
        List<Element> sets = new ArrayList<>();
        try (InputStream in = getClass().getClassLoader().getResourceAsStream(CHANGELOG)) {
            Document doc = f.newDocumentBuilder().parse(in);
            var nodes = doc.getElementsByTagNameNS("*", "changeSet");
            for (int i = 0; i < nodes.getLength(); i++) sets.add((Element) nodes.item(i));
        }
        assertThat(sets).as("one changeset in the file").hasSize(1);
        Element cs = sets.get(0);
        assertThat(cs.getAttribute("id")).isEqualTo(P41Step5Support.NAME_LOOKUP_ID);
        Element pre = (Element) cs.getElementsByTagNameNS("*", "preConditions").item(0);
        assertThat(pre.getAttribute("onFail")).isEqualTo("CONTINUE");
        assertThat(pre.getAttribute("onError")).isEqualTo("CONTINUE");
        String check = pre.getTextContent();
        assertThat(check).contains("rdr229-p41-drop").contains("completed_at IS NOT NULL");
        assertThat(check).as("the drop move alone: the stamp and name-key moves and step 4 are step 5's, not this one's")
            .doesNotContain("rdr229-stamp-").doesNotContain("rdr229-name-key-drop").doesNotContain("step4");
        assertThat(cs.getAttribute("failOnError")).isEqualTo("false");
    }
}
