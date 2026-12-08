// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.datamove;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.PgCatalogProbes;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.DSLContext;
import org.jooq.SQLDialect;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.sql.Connection;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the pinned inventory half of the merge gate (Sam's ruling, T2
 * {@code nexus/sam-ruling-rdr229-p40b-merge-gate-2026-12-05}, option 1): stage B proves its reads on the post-drop schemas, and does NOT prove the
 * SQL bodies that still name a dropped column; those are P4.1 Phase C's ({@code nexus-p2m1x.35}), whose ITs carry the write, trigger and gc/reaper
 * legs on the real {@code on_complete}. This test is how stage B shows it did not rely on them: the bodies are listed here by signature, with the
 * dropped columns each names and a digest of its source, so a body that changes, or one that appears, fails the pin. A body Phase C redefines or
 * drops fails it too, once, and the pin is regenerated in the same commit (below).
 *
 * <p><b>What is pinned.</b> {@link Rdr229PostDropSchemaFixture#staleBodies}: the plpgsql and sql functions of schema {@code nexus} whose source
 * (comments and RAISE statements removed) names a drop-list column the applied shape dropped. A candidate list, not proof that a statement fails
 * (a name that also lives on a table the shape keeps is listed too). On the base this was written on (59304fc659) it counts 91 functions at POST2 and
 * 86 at POST5, as observed by the lab-remote run of this class; the brief's figure from {@code staleBodies()} was 82 at POST2 and 86 at POST5, so the
 * POST2 list holds nine more than that count (POST5 matches). The pin is what the base holds; the resource files hold the exact lists. Among them, by name, the two groups the ruling names, which this test asserts are on the list at both shapes:
 * <ul>
 *   <li>the manifest statement triggers on {@code catalog_document_chunks} ({@code clear_orphaned_on_manifest_insert},
 *       {@code stamp_chunks_on_manifest_delete}, {@code stamp_chunks_on_manifest_update}), which plan their body even for a zero-row statement;</li>
 *   <li>the five vectors-085 gc and reaper bodies ({@code gc_quarantine_orphans}, {@code gc_quarantine_orphans_bounded}, {@code reaper_quarantine_chunks},
 *       {@code gc_restore_rereferenced}, {@code gc_restore_rereferenced_bounded}).</li>
 * </ul>
 * At POST2 the list also holds the eleven tables' W-B name-from-id functions, which POST2 still carries and step 4 drops; they leave the list at POST5.
 *
 * <p><b>Rows that change when Phase C lands</b> (tamsin, nexus-p2m1x.35): the md5 of {@code rdr229_restamp} (POST2 {@code bd9067027af1e8e176aee57c15f08173}, and
 * its POST5 row) and the POST5 md5s of {@code catalog_documents_owner_to_collection}, {@code catalog_reconcile_commit}, {@code document_restore} and
 * {@code document_trash} all change when Phase C's redefinitions land. The rows stay in the pin; only their md5 changes. Whichever of stage B and
 * Phase C lands second regenerates those rows (procedure below) and names the changeset in its commit.
 * The combine of stage B and P4.1 B+C+D (nexus-p2m1x.34, .35) regenerated {@code rdr229_restamp} at POST2 and POST5 (to {@code 6eb86e8e06673d0b0f272374308a4fa3}): changeset
 * vectors-092-rdr229-p41-restamp-dropped-column redefines it (a plain changeset, so it shows under {@code applyShapeOnly}).
 *
 * <p><b>The pin files</b> ({@code rdr229/p40b-stale-bodies-post2.tsv}, {@code -post5.tsv}): {@code identity<TAB>columns<TAB>md5 of the source}, sorted by
 * identity. A change to the set or to a row fails with the three differences named (appeared, gone, changed). To regenerate after a body is
 * redefined: run this class with {@code -Dnx.p40b.printStalePin=true}, copy the {@code PIN} lines of each shape into its file, and say in the commit which
 * Phase C changeset moved which row.
 */
class Rdr229P40StageBStaleBodyPinIntegrationTest {

    private static final List<String> MANIFEST_TRIGGERS = List.of("clear_orphaned_on_manifest_insert(", "stamp_chunks_on_manifest_delete(",
        "stamp_chunks_on_manifest_update(");
    private static final List<String> VECTORS_085 = List.of("gc_quarantine_orphans(", "gc_quarantine_orphans_bounded(", "reaper_quarantine_chunks(",
        "gc_restore_rereferenced(", "gc_restore_rereferenced_bounded(");

    /** One pinned body: the dropped columns its source names and the digest of that source. */
    record Pin(List<String> columns, String md5) { }

    @Test
    void theBodiesThatStillNameADroppedColumnArePinnedBySignatureAtPost2AndPost5() throws Exception {
        PostgreSQLContainer<?> pg = BootedSchema.startContainer();
        try (Connection su = pg.createConnection("")) {
            Rdr229PostDropSchemaFixture.bootPreDropStore(su);
            DSLContext ctx = DSL.using(su, SQLDialect.POSTGRES);
            Map<Shape, Integer> counts = new LinkedHashMap<>();
            List<String> failures = new ArrayList<>();
            // The two shapes stage B pins, named: Shape.values() also holds POST4 (added for restore-ids, ed1e729707), which this pin never
            // covered and has no pin file for. Iterating it read the missing post4 pin (develop red c64a0baa66).
            for (Shape shape : List.of(Shape.POST2, Shape.POST5)) {
                Rdr229PostDropSchemaFixture.applyShapeOnly(shape, su);
                Map<String, Pin> actual = inventory(ctx);
                counts.put(shape, actual.size());
                if (Boolean.getBoolean("nx.p40b.printStalePin")) {
                    actual.forEach((id, pin) -> System.err.println("PIN " + shape + "\t" + id + "\t" + String.join(",", pin.columns()) + "\t" + pin.md5()));
                    continue;   // generating the pin files: nothing to compare with yet
                }
                Map<String, Pin> pinned = pinFile(shape);
                System.err.printf("p40b_stale_pin shape=%s examined=%d pinned=%d%n", shape, actual.size(), pinned.size());
                assertThat(pinned).as("non-vacuity: the %s pin file holds rows", shape).isNotEmpty();
                assertThat(actual).as("non-vacuity: the %s store has stale bodies (the manifest triggers at least)", shape).isNotEmpty();
                for (String group : concat(MANIFEST_TRIGGERS, VECTORS_085)) {
                    if (actual.keySet().stream().noneMatch(id -> id.startsWith(group))) {
                        failures.add(shape + ": the ruling names " + group + "...) as not yet redefined, and the store has no such stale body");
                    }
                    if (pinned.keySet().stream().noneMatch(id -> id.startsWith(group))) {
                        failures.add(shape + ": the pin file does not hold " + group + "...)");
                    }
                }
                List<String> appeared = new ArrayList<>(new TreeSet<>(actual.keySet()));
                appeared.removeAll(pinned.keySet());
                List<String> gone = new ArrayList<>(new TreeSet<>(pinned.keySet()));
                gone.removeAll(actual.keySet());
                List<String> changed = new ArrayList<>();
                actual.forEach((id, pin) -> {
                    Pin p = pinned.get(id);
                    if (p != null && !p.equals(pin)) {
                        changed.add(id + " pinned " + p.columns() + " " + p.md5() + " now " + pin.columns() + " " + pin.md5());
                    }
                });
                if (!appeared.isEmpty()) {
                    failures.add(shape + ": bodies that name a dropped column and are not pinned (a body appeared: it needs Phase C's redefinition or a pin row): " + appeared);
                }
                if (!gone.isEmpty()) {
                    failures.add(shape + ": pinned bodies that no longer name a dropped column (redefined or dropped: regenerate the pin, naming the changeset): " + gone);
                }
                if (!changed.isEmpty()) {
                    failures.add(shape + ": pinned bodies whose source or dropped columns changed: " + changed);
                }
            }
            System.err.println("p40b_stale_pin counts " + counts);
            assertThat(failures).as("the pinned inventory of not-yet-redefined bodies (the brief's counts on the base: POST2 82, POST5 86)").isEmpty();
        } finally {
            pg.stop();
        }
    }

    // -- the inventory and the pin files --------------------------------------------------------------------------------------------

    /** The stale bodies of the store's current shape: identity to (dropped columns named, md5 of the source). */
    private static Map<String, Pin> inventory(DSLContext ctx) throws Exception {
        Map<String, PgCatalogProbes.FunctionDefinition> defs = PgCatalogProbes.functionDefinitionsIn(ctx, "nexus");
        Map<String, Pin> out = new TreeMap<>();
        for (Rdr229PostDropSchemaFixture.StaleBody s : Rdr229PostDropSchemaFixture.staleBodies(ctx)) {
            var def = defs.get(s.function());
            assertThat(def).as("the definition of %s", s.function()).isNotNull();
            out.put(s.function(), new Pin(s.columns().stream().sorted().toList(), md5(def.body())));
        }
        return out;
    }

    private static String md5(String body) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("MD5").digest(body.getBytes(StandardCharsets.UTF_8)));
    }

    private static Map<String, Pin> pinFile(Shape shape) throws IOException {
        String name = "rdr229/p40b-stale-bodies-" + shape.name().toLowerCase() + ".tsv";
        try (InputStream in = Rdr229P40StageBStaleBodyPinIntegrationTest.class.getClassLoader().getResourceAsStream(name)) {
            assertThat(in).as("the pin file %s is on the test classpath", name).isNotNull();
            Map<String, Pin> out = new TreeMap<>();
            for (String line : new String(in.readAllBytes(), StandardCharsets.UTF_8).split("\n")) {
                if (line.isBlank() || line.startsWith("#")) {
                    continue;
                }
                String[] f = line.split("\t", -1);
                assertThat(f).as("%s: identity, columns, md5: %s", name, line).hasSize(3);
                assertThat(out.put(f[0], new Pin(List.of(f[1].split(",")), f[2]))).as("%s: %s twice", name, f[0]).isNull();
            }
            return out;
        }
    }

    private static List<String> concat(List<String> a, List<String> b) {
        List<String> out = new ArrayList<>(a);
        out.addAll(b);
        return out;
    }
}
