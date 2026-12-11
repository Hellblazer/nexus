// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.datamove.P41Step5Support.Overload;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Collectors;

/**
 * RDR-229 P4.1 step 5, Phase F (nexus-p2m1x.35; linda's Q2 and D8 rulings, 2026-12-06): the functions the registry changeset drops, pinned both ways.
 * <ul>
 *   <li>The DROP FUNCTION statements of {@code vectors-095} equal the frozen list {@code p41-step5-drop-list.tsv}, 44 overloads: the 41 name-kept and no-caller
 *       rows of {@code p35b-reader-dispositions.tsv} (the six search_topic ones the step-4 pin named included) and the three {@code taxonomy_ann_query} TEXT
 *       overloads of D8.</li>
 *   <li>(1) The drop list contains every allowance row that says "dropped by step 5": the step-4 pin's rows and, where the file is present, P41-R's
 *       recompile allowance ({@code p41-recompile-allowance.tsv}), with a frozen snapshot of its rows that always runs.</li>
 *   <li>(2) Every function step 5 drops has a dispositions row, and the other way: every function the dispositions call name-kept or no-caller is dropped.</li>
 *   <li>D8: the by-id seven-argument overload survives (the list names the six-argument signature of each dimension and no other), the drop is RESTRICT, never
 *       CASCADE, and spells the schema and the full signature.</li>
 * </ul>
 * The store-side half (the functions are gone, the twins stay, the recompile report is empty) is {@link Rdr229P41Step5ChangesetIntegrationTest}.
 */
class Rdr229P41Step5FunctionDropPinTest {

    private static final String CHANGELOG = "/db/changelog/vectors-095-rdr229-p41-step5-registry.xml";
    private static final String STEP4_PIN = "/rdr229/p41-step4-function-readers.tsv";
    private static final String RECOMPILE_ALLOWANCE = "/rdr229/p41-recompile-allowance.tsv";
    private static final String SIX_ARGUMENTS = "nexus.vector, text, boolean, integer, text, text";

    private static String changelog() throws IOException {
        try (var in = Rdr229P41Step5FunctionDropPinTest.class.getResourceAsStream(CHANGELOG)) {
            assertThat(in).as("the step-5 registry changelog is on the classpath").isNotNull();
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    /** The executable text of the changelog: XML comments and the {@code <comment>} elements removed. */
    private static String executable(String xml) {
        return xml.replaceAll("(?s)<!--.*?-->", " ").replaceAll("(?s)<comment>.*?</comment>", " ");
    }

    private static Set<String> identities(List<Overload> overloads) {
        return overloads.stream().map(Overload::identity).collect(Collectors.toCollection(TreeSet::new));
    }

    @Test
    void theChangesetDropsExactlyTheFrozenFortyFourOverloads() throws IOException {
        List<Overload> frozen = P41Step5Support.dropList();
        assertThat(frozen).as("non-vacuity: the frozen list is the 44 overloads").hasSize(44);
        assertThat(identities(frozen)).as("no overload twice").hasSize(44);
        List<Overload> dropped = P41Step5Support.dropsOf(executable(changelog()));
        assertThat(dropped).as("non-vacuity: the statements were read").hasSizeGreaterThanOrEqualTo(44);
        assertThat(identities(dropped)).as("the changeset's DROP FUNCTION list equals the frozen list").isEqualTo(identities(frozen));
        assertThat(dropped).as("each overload is dropped once").hasSize(44);
    }

    @Test
    void theDropIsRestrictAndSpellsTheSchemaAndTheFullSignature() throws IOException {
        String sql = executable(changelog());
        assertThat(sql.toLowerCase()).as("a RESTRICT refusal on a real store is a finding, never CASCADE").doesNotContain("cascade");
        long statements = java.util.regex.Pattern.compile("(?i)drop\\s+function").matcher(sql).results().count();
        assertThat(statements).as("every DROP FUNCTION statement is one the pin parsed (schema-qualified, signature spelled, RESTRICT)").isEqualTo(44);
    }

    private static final String FROZEN_ALLOWANCE = "/rdr229/p41-step5-allowance-frozen.tsv";

    /**
     * (1) Every function an allowance says is "dropped by step 5" is on the drop list. The sources are the step-4 pin's rows (the six search_topic ones, which this branch deleted),
     * P41-R's recompile allowance ({@code p41-recompile-allowance.tsv}) and a frozen snapshot of that allowance's 41 rows. The test cannot pass on an empty source: the snapshot must hold 41
     * identities. The allowance's own rows are read, and must equal the snapshot, only when the file is present (the {@code present(...)} guard below, which a missing file passes
     * silently); the frozen snapshot is what always runs.
     */
    @Test
    void everyAllowanceRowThatSaysDroppedByStep5IsOnTheDropList() {
        Set<String> list = identities(P41Step5Support.dropList());
        Set<String> frozen = new TreeSet<>(P41Step5Support.lines(FROZEN_ALLOWANCE).stream().map(String::trim).toList());
        assertThat(frozen).as("non-vacuity: the frozen snapshot of P41-R's allowance (nexus-p2m1x.35, p41-recompile-allowance.tsv) holds its 41 rows").hasSize(41);
        assertThat(list).as("the drop list holds every function the allowance says is dropped by step 5 (frozen snapshot)").containsAll(frozen);

        Set<String> claimed = new TreeSet<>();
        for (String line : P41Step5Support.lines(STEP4_PIN)) {   // identity, table, column, disposition, reason
            String[] f = line.split("\t", -1);
            if (f[4].contains("dropped at step 5") || f[4].contains("dropped by step 5")) claimed.add(identityOf(f[0]));
        }
        if (P41Step5Support.present(RECOMPILE_ALLOWANCE)) {   // arm, function, caller, needle, reason (P41-R)
            Set<String> hers = new TreeSet<>();
            for (String line : P41Step5Support.lines(RECOMPILE_ALLOWANCE)) {
                String[] f = line.split("\t", -1);
                if (f[0].equals("arm")) continue;
                if (f[4].contains("dropped by step 5")) hers.add(identityOf(f[1].replaceFirst("^nexus\\.", "")));
            }
            assertThat(hers).as("P41-R's allowance is on this tree: its rows that say dropped by step 5 equal the frozen snapshot (move the snapshot with it)").isEqualTo(frozen);
            claimed.addAll(hers);
        }
        assertThat(list).as("the drop list holds every allowance row that is dropped by step 5").containsAll(claimed);
        // the step-4 pin's six are on the frozen list whether or not its rows are still in the file (they leave it in the commit that adds this list)
        assertThat(P41Step5Support.dropList().stream().filter(o -> o.source().equals("step4")).map(Overload::name).collect(Collectors.toSet()))
            .containsExactlyInAnyOrder("search_topic_scoped_384", "search_topic_scoped_768", "search_topic_scoped_1024",
                "search_topic_set_384", "search_topic_set_768", "search_topic_set_1024");
    }

    private static String identityOf(String signatureWithParameterNames) {
        int open = signatureWithParameterNames.indexOf('(');
        return signatureWithParameterNames.substring(0, open) + "(" + P41Step5Support.typesOnly(
            signatureWithParameterNames.substring(open + 1, signatureWithParameterNames.lastIndexOf(')'))) + ")";
    }

    /** {@code nexus.<object>} to the dispositions of its rows. */
    private static Map<String, List<String[]>> dispositions() {
        Map<String, List<String[]>> out = new TreeMap<>();
        for (String line : P41Step5Support.lines(P41Step5Support.DISPOSITIONS)) {
            String[] f = line.split("\t", -1);   // kind, object, name_column, disposition, reason
            if (f[0].equals("kind") || !f[0].equals("function")) continue;
            out.computeIfAbsent(f[1].replaceFirst("^nexus\\.", ""), k -> new ArrayList<>()).add(f);
        }
        return out;
    }

    @Test
    void everyDroppedFunctionHasADispositionsRow_andEveryNameKeptOrNoCallerFunctionIsDropped() {
        Map<String, List<String[]>> rows = dispositions();
        // Measured at 98 distinct function names on f3f6c0ea15, after that commit removed the dispositions rows of the 11 *_name_from_id functions step 4 drops.
        // Exact, so a row added or removed is a change someone reads (an empty read cannot pass); a later step that drops more moves it in its own commit.
        assertThat(rows).as("non-vacuity: the dispositions were read").hasSize(98);
        Set<String> droppedNames = P41Step5Support.dropList().stream().map(Overload::name).collect(Collectors.toCollection(TreeSet::new));
        assertThat(droppedNames).as("non-vacuity: 44 overloads are 41 names plus the three taxonomy_ann_query names").hasSize(44);

        // (2) forward: a row for each dropped name; a name-kept or no-caller one, or the D8 text overload, whose row names the six-argument signature
        for (String name : droppedNames) {
            List<String[]> own = rows.get(name);
            assertThat(own).as("%s has a dispositions row", name).isNotNull().isNotEmpty();
            if (name.startsWith("taxonomy_ann_query_")) {
                String signature = name + "(" + SIX_ARGUMENTS + ")";
                assertThat(own.stream().anyMatch(f -> f[4].contains(signature) && f[4].contains("dropped at step 5")))
                    .as("a dispositions row of %s names the six-argument signature %s and says it is dropped at step 5 (D8)", name, signature).isTrue();
            } else {
                assertThat(own.stream().map(f -> f[3]).collect(Collectors.toSet()))
                    .as("%s is dropped, so every row of it says name-kept or no-caller", name).isSubsetOf(Set.of("name-kept", "no-caller"));
            }
        }
        // (2) backward: every function the dispositions call name-kept or no-caller is dropped
        Set<String> kept = new TreeSet<>();
        rows.forEach((name, fs) -> {
            if (fs.stream().anyMatch(f -> f[3].equals("name-kept") || f[3].equals("no-caller"))) kept.add(name);
        });
        assertThat(kept).as("non-vacuity: 38 name-kept and 3 no-caller functions").hasSize(41);
        assertThat(droppedNames).as("every name-kept and no-caller function is dropped").containsAll(kept);
        assertThat(droppedNames.stream().filter(n -> !kept.contains(n))).as("and the only other names dropped are D8's three").containsExactlyInAnyOrder(
            "taxonomy_ann_query_384", "taxonomy_ann_query_768", "taxonomy_ann_query_1024");
    }

    @Test
    void theByIdSevenArgumentTaxonomyOverloadIsNotOnTheDropList() {
        List<Overload> taxonomy = P41Step5Support.dropList().stream().filter(o -> o.name().startsWith("taxonomy_ann_query_")).toList();
        assertThat(taxonomy).hasSize(3);
        assertThat(taxonomy).allSatisfy(o -> assertThat(o.types()).as("%s: the six-argument text overload only; vectors-084's adds a seventh, the id", o.name()).isEqualTo(SIX_ARGUMENTS));
    }
}
