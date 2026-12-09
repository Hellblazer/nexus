// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgContainerHelper;
import org.junit.jupiter.api.Test;

import java.util.Arrays;
import java.util.List;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 step 5, Phase F fix round (nexus-p2m1x.35; bob's minor): every drop in the forward text of {@code vectors-095} refuses rather than cascades. A column, function or
 * constraint that something still depends on must stop the changeset (a finding, never a silent {@code CASCADE} over a view or policy), and PostgreSQL's default for each
 * statement is RESTRICT; the column and the 44 functions also say so in the text. A text pin: it reads the changelog the product ships, and sends nothing to a database.
 */
class Rdr229P41Step5ChangelogPinsTest {

    private static final String CHANGELOG = "db/changelog/vectors-095-rdr229-p41-step5-registry.xml";
    private static final String STEP5 = "rdr229-p41-step5-catalog_collections";
    private static final Pattern DROP = Pattern.compile("(?i)\\bDROP\\s+(COLUMN|CONSTRAINT|INDEX|FUNCTION|TABLE|TRIGGER|VIEW|POLICY)\\b");

    private static List<String> statements() throws Exception {
        String text = PgContainerHelper.changesetForwardText(CHANGELOG, STEP5).replaceAll("(?m)^\\s*--.*$", "");
        return Arrays.stream(text.split(";")).map(String::strip).filter(s -> !s.isEmpty()).toList();
    }

    @Test
    void noStatementOfTheForwardTextCascades() throws Exception {
        List<String> statements = statements();
        assertThat(statements.size()).as("non-vacuity: the text has its statements").isGreaterThan(40);
        assertThat(statements).as("no CASCADE anywhere in the forward text").noneMatch(s -> s.toUpperCase().contains("CASCADE"));
    }

    @Test
    void everyDropFunctionAndTheDropColumnSaysRestrict_andTheOtherDropsAreTheDefault() throws Exception {
        int functions = 0;
        int columns = 0;
        int constraints = 0;
        int indexes = 0;
        for (String s : statements()) {
            var m = DROP.matcher(s);
            while (m.find()) {
                switch (m.group(1).toUpperCase()) {
                    case "FUNCTION" -> {
                        functions++;
                        assertThat(s).as("a DROP FUNCTION is RESTRICT: %s", s).endsWith("RESTRICT");
                    }
                    case "COLUMN" -> {
                        columns++;
                        assertThat(s).as("the DROP COLUMN is RESTRICT").endsWith("RESTRICT");
                    }
                    case "CONSTRAINT" -> constraints++;   // PostgreSQL's default is RESTRICT, and the text has no CASCADE (the first test)
                    case "INDEX" -> indexes++;
                    default -> throw new AssertionError("a drop of a kind this pin has not seen: " + s);
                }
            }
        }
        assertThat(functions).as("the 44 functions of the frozen list").isEqualTo(44);
        assertThat(columns).as("superseded_by").isEqualTo(1);
        assertThat(constraints).as("the name-model UNIQUE, and the name primary key replaced by the id key").isEqualTo(2);
        assertThat(indexes).as("the live-label and live-tuple indexes").isEqualTo(2);
    }
}
