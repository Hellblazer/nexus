// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 (P41-A6, nexus-p2m1x.35): the three changeset names of {@link TenantExport#RETIRED}'s P4.1 entries are placeholders until
 * Phases B, E and F write the real move and changesets. A placeholder that survives them is a retired entry naming something that was never
 * the thing that removed the column, and nothing else would notice (a retired entry's changeset is documentation). This test notices: it fails
 * when the real thing exists and the placeholder is still in use.
 *
 * <p>"Exists" is read from the tree, not declared: the drop move's class {@code dev.nexus.service.datamove.P41DropMove} on the classpath, and
 * a {@code <changeSet>} under {@code db/changelog} whose {@code id} (in whatever attribute order) starts {@code rdr229-p41-step4-} (Phase E) or
 * {@code rdr229-p41-step5-} (Phase F). Those prefixes are a naming rule Phases E and F adopt (recorded as accept lines on nexus-p2m1x.35),
 * not names the plan gives. Until then the test passes by saying the real thing is
 * absent, and the detector itself is exercised on planted input so that it cannot pass vacuously.
 */
class TenantExportRetiredPlaceholderTest {

    private static final Path CHANGELOGS = Path.of("src", "main", "resources", "db", "changelog");
    /** The opening tag of a changeSet (any attribute order, any whitespace, across lines) and, inside a tag, its id attribute. */
    private static final Pattern CHANGESET_TAG = Pattern.compile("<changeSet\\b[^>]*>");
    private static final Pattern ID_ATTRIBUTE = Pattern.compile("\\sid\\s*=\\s*\"([^\"]*)\"");

    /** The placeholders as they stand in {@link TenantExport}: the values a Phase B, E or F change replaces. */
    static final String DROP_PLACEHOLDER = "engine:rdr229-p41-drop:<version>";
    static final String TABLE_PLACEHOLDER = "rdr229-p41-step4-table";
    static final String REGISTRY_PLACEHOLDER = "rdr229-p41-step5-registry";

    /** The problems: each placeholder still in use although the thing it stands for exists. */
    static List<String> survivingPlaceholders(boolean dropMoveExists, List<String> changesetIds, String drop, String table, String registry) {
        List<String> problems = new ArrayList<>();
        if (dropMoveExists && drop.equals(DROP_PLACEHOLDER)) {
            problems.add("P41DropMove exists but the chunk family's retired entries still name the placeholder " + drop);
        }
        if (changesetIds.stream().anyMatch(id -> id.startsWith("rdr229-p41-step4-")) && table.equals(TABLE_PLACEHOLDER)) {
            problems.add("a rdr229-p41-step4-* changeset exists but the table entries still name the placeholder " + table);
        }
        if (changesetIds.stream().anyMatch(id -> id.startsWith("rdr229-p41-step5-")) && registry.equals(REGISTRY_PLACEHOLDER)) {
            problems.add("a rdr229-p41-step5-* changeset exists but the registry entry still names the placeholder " + registry);
        }
        return problems;
    }

    /**
     * What the eleven tables' retired entries name: Phase E replaced the one placeholder with each table's own changeset id, so the entries are
     * read and every table's must differ from the placeholder; the first stands for them in the detector (the pins test checks each by name).
     */
    private static String tableEntriesChangeset() {
        var entries = TenantExport.RETIRED.stream().filter(r -> r.changeset().equals(TABLE_PLACEHOLDER) || r.changeset().startsWith("rdr229-p41-step4-")).toList();
        assertThat(entries).as("non-vacuity: the thirteen step-4 entries are read").hasSize(13);
        long placeholders = entries.stream().filter(r -> r.changeset().equals(TABLE_PLACEHOLDER)).count();
        return placeholders == 0 ? entries.get(0).changeset() : TABLE_PLACEHOLDER;
    }

    private static boolean classExists(String name) {
        try {
            Class.forName(name, false, TenantExportRetiredPlaceholderTest.class.getClassLoader());
            return true;
        } catch (ClassNotFoundException e) {
            return false;
        }
    }

    /** The {@code id} of every {@code <changeSet ...>} element of {@code xml}. */
    static List<String> changesetIdsIn(String xml) {
        List<String> ids = new ArrayList<>();
        Matcher tag = CHANGESET_TAG.matcher(xml);
        while (tag.find()) {
            Matcher id = ID_ATTRIBUTE.matcher(tag.group());
            if (id.find()) ids.add(id.group(1));
        }
        return ids;
    }

    private static List<String> changesetIdsOnTheTree() throws IOException {
        List<String> ids = new ArrayList<>();
        try (Stream<Path> files = Files.list(CHANGELOGS)) {
            for (Path f : files.filter(p -> p.toString().endsWith(".xml")).toList()) {
                ids.addAll(changesetIdsIn(Files.readString(f)));
            }
        }
        return ids;
    }

    @Test
    void noPlaceholderSurvivesTheRealMoveOrChangesetOnceItExists() throws Exception {
        List<String> ids = changesetIdsOnTheTree();
        assertThat(ids.size()).as("non-vacuity: the changelog's changesets were read").isGreaterThan(500);
        assertThat(survivingPlaceholders(classExists("dev.nexus.service.datamove.P41DropMove"), ids, TenantExport.P41_DROP_CHANGESET,
            tableEntriesChangeset(), TenantExport.P41_REGISTRY_CHANGESET)).isEmpty();
    }

    @Test
    void theDetectorFiresOnAPlaceholderThatSurvivesWhatItStandsFor() {
        List<String> none = List.of("vectors-068-1", "catalog-054-1");
        assertThat(survivingPlaceholders(false, none, DROP_PLACEHOLDER, tableEntriesChangeset(),
            TenantExport.P41_REGISTRY_CHANGESET)).as("nothing real yet: placeholders are right").isEmpty();
        assertThat(survivingPlaceholders(true, none, DROP_PLACEHOLDER, tableEntriesChangeset(),
            TenantExport.P41_REGISTRY_CHANGESET)).singleElement().asString().startsWith("P41DropMove exists");
        List<String> withE = List.of("vectors-068-1", "rdr229-p41-step4-document-aspects");
        assertThat(survivingPlaceholders(false, withE, DROP_PLACEHOLDER, TABLE_PLACEHOLDER, REGISTRY_PLACEHOLDER)).singleElement().asString()
            .startsWith("a rdr229-p41-step4-* changeset exists");
        List<String> withEandF = List.of("rdr229-p41-step4-document-aspects", "rdr229-p41-step5-registry-key");
        assertThat(survivingPlaceholders(false, withEandF, DROP_PLACEHOLDER, TABLE_PLACEHOLDER, REGISTRY_PLACEHOLDER)).hasSize(2);
        assertThat(survivingPlaceholders(false, List.of("rdr229-p41-a1-checks"), DROP_PLACEHOLDER, TABLE_PLACEHOLDER, REGISTRY_PLACEHOLDER))
            .as("a step 0 changeset is neither").isEmpty();
        // once each placeholder is replaced by a real id, nothing is flagged
        assertThat(survivingPlaceholders(true, withEandF, "engine:rdr229-p41-drop:1.2.3", "rdr229-p41-step4-document-aspects",
            "rdr229-p41-step5-registry-key")).isEmpty();
    }

    @Test
    void theIdsAreReadWhateverTheOrderOfTheChangeSetAttributes() {
        String xml = "<databaseChangeLog>\n"
            + "  <changeSet id=\"first\" author=\"a\">\n</changeSet>\n"
            + "  <changeSet author=\"b\" id=\"rdr229-p41-step4-planted\" runAlways=\"true\">\n</changeSet>\n"
            + "  <changeSet\n      author=\"c\"\n      runOnChange=\"true\"\n      id=\"third\">\n</changeSet>\n"
            + "  <!-- <changeSet author=\"x\" id=\"in-a-comment-is-still-read\"> -->\n"
            + "</databaseChangeLog>";
        assertThat(changesetIdsIn(xml)).contains("first", "rdr229-p41-step4-planted", "third");
        assertThat(survivingPlaceholders(false, changesetIdsIn(xml), DROP_PLACEHOLDER, TABLE_PLACEHOLDER, REGISTRY_PLACEHOLDER))
            .as("a step4 changeset with author first is caught").singleElement().asString().startsWith("a rdr229-p41-step4-* changeset exists");
    }
}
