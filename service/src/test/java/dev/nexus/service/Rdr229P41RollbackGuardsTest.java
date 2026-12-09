// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.P41DropGuard;
import liquibase.ChecksumVersion;
import liquibase.changelog.ChangeLogParameters;
import liquibase.changelog.ChangeSet;
import liquibase.changelog.DatabaseChangeLog;
import liquibase.parser.ChangeLogParser;
import liquibase.parser.ChangeLogParserFactory;
import liquibase.resource.ClassLoaderResourceAccessor;
import liquibase.resource.DirectoryResourceAccessor;
import liquibase.resource.ResourceAccessor;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * RDR-229 P4.1 (nexus-p2m1x.35, fix round 1, review 7f85e7be7f finding 3): every {@code <rollback>} of vectors-088 (the id NOT NULL CHECKs, 23 changesets)
 * and vectors-090 (the name-from-id triggers, 15) begins with the registration guard vectors-068's rollbacks carry, so a rollback past the P4.1 drop is refused
 * with 55000 once {@code nexus.data_moves} holds a row labelled {@link P41DropGuard#LABEL}. No database. The behaviour (the refusal, and the unchanged run
 * without the row) is {@link Rdr229P41RollbackGuardsIntegrationTest}.
 *
 * <p>Adding a guard to a shipped changeset is safe only if Liquibase leaves the rollback out of the checksum, which the second test computes rather than
 * assumes: it parses each file as shipped and again with every guard element removed, and compares each changeset's checksum.
 */
class Rdr229P41RollbackGuardsTest {

    static final String F088 = "db/changelog/vectors-088-rdr229-p41-id-not-null.xml";
    static final String F090 = "db/changelog/vectors-090-rdr229-p41-name-from-id-triggers.xml";
    static final String F091 = "db/changelog/vectors-091-reembed-source-model.xml";
    static final String F092 = "db/changelog/vectors-092-rdr229-p41-restamp-dropped-column.xml";
    static final String F093 = "db/changelog/vectors-093-rdr229-p41-arming.xml";
    static final String F096 = "db/changelog/vectors-096-reembed-source-label.xml";

    /** The guard element: the first {@code <sql>} of a {@code <rollback>}, a DO block that takes the registration lock and looks for the drop move's row. */
    private static final Pattern GUARD = Pattern.compile(
        "(?s)<rollback>\\s*<sql[^>]*>\\s*(DO \\$g\\$.*?END \\$g\\$;)\\s*</sql>");

    static String read(String resource) throws Exception {
        try (InputStream in = Rdr229P41RollbackGuardsTest.class.getClassLoader().getResourceAsStream(resource)) {
            assertThat(in).as(resource).isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    @ParameterizedTest(name = "{0}")
    @CsvSource({F088 + ", 23", F090 + ", 15", F091 + ", 2", F092 + ", 2", F093 + ", 1", F096 + ", 1"})
    void everyRollbackBeginsWithTheRegistrationGuard(String file, int changesets) throws Exception {
        String text = read(file).replaceAll("(?s)<!--.*?-->", "");
        assertThat(Pattern.compile("<changeSet\\b").matcher(text).results().count()).as("non-vacuity: the file's changesets").isEqualTo(changesets);
        assertThat(Pattern.compile("<rollback\\b").matcher(text).results().count()).as("every changeset has one rollback").isEqualTo(changesets);
        Matcher m = GUARD.matcher(text);
        int guards = 0;
        while (m.find()) {
            guards++;
            String guard = m.group(1);
            assertThat(guard).as("takes the lock P41DropGuard names, before it looks at data_moves")
                .contains("pg_advisory_xact_lock(hashtextextended('" + P41DropGuard.LOCK_KEY_NAME + "', 0))");
            assertThat(guard.indexOf("pg_advisory_xact_lock")).isLessThan(guard.indexOf("nexus.data_moves"));
            assertThat(guard).as("matches the label exactly, in any state").contains("WHERE label = '" + P41DropGuard.LABEL + "'").contains("ERRCODE = '55000'")
                .contains("rollback refused");
        }
        assertThat(guards).as("every rollback begins with the guard").isEqualTo(changesets);
    }

    @Test
    void theGuardsChangeNoChangesetChecksum(@TempDir Path tmp) throws Exception {
        for (String file : new String[] {F088, F090, F091, F092, F093, F096}) {
            String shipped = read(file);
            String bare = GUARD.matcher(shipped).replaceAll("<rollback>");
            assertThat(bare).as("non-vacuity: the guards were removed from the copy").isNotEqualTo(shipped);
            Path copy = tmp.resolve(file);
            Files.createDirectories(copy.getParent());
            Files.writeString(copy, bare);
            Map<String, String> with = checksums(file, new ClassLoaderResourceAccessor());
            Map<String, String> without = checksums(file, new DirectoryResourceAccessor(tmp));
            assertThat(with).as("non-vacuity: the changesets were parsed").isNotEmpty();
            assertThat(with).as("%s: a changeset's checksum with and without its rollback guard", file).isEqualTo(without);
        }
    }

    private static Map<String, String> checksums(String path, ResourceAccessor accessor) throws Exception {
        ChangeLogParser parser = ChangeLogParserFactory.getInstance().getParser(path, accessor);
        DatabaseChangeLog log = parser.parse(path, new ChangeLogParameters(), accessor);
        Map<String, String> out = new LinkedHashMap<>();
        for (ChangeSet cs : log.getChangeSets()) {
            out.put(cs.getId(), cs.generateCheckSum(ChecksumVersion.latest()).toString());
        }
        return out;
    }
}
