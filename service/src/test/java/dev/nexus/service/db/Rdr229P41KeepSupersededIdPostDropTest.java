// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.nexus.service.PostDropWriterEnv;
import org.jooq.exception.DataAccessException;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * RDR-229 P4.1 A4 item 4 (nexus-p2m1x.35): {@link CatalogIdStamps#keepSupersededId(boolean)} on the real POST5. With the registry id-only it reduces to
 * {@code superseded_by_id} as it stands and an UPDATE built on it writes the right values; the zero-argument form, which reads the
 * {@code superseded_by} text, fails 42703 there, so it must be reached only while the column exists: its one caller is the one-argument form's own
 * {@code !idOnly} arm, and every caller of the one-argument form passes {@link RegistryIdOnly#now}.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229P41KeepSupersededIdPostDropTest {

    private static final String TENANT = "a4-keep-sid";

    private PostDropWriterEnv world;

    @BeforeAll
    void boot() throws Exception {
        world = PostDropWriterEnv.startBare();
    }

    @AfterAll
    void stop() {
        if (world != null) {
            world.close();
        }
    }

    private Long successorOf(long id) {
        return world.su(ctx -> ctx.select(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).fetchOne(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID));
    }

    @Test
    void theIdOnlyFormRendersTheIdColumnAlone() {
        String sql = world.scope.withTenant(TENANT, ctx -> ctx.render(CatalogIdStamps.keepSupersededId(true)));
        assertThat(sql).as("rendered: %s", sql).contains("\"superseded_by_id\"").doesNotContain("\"superseded_by\"")
            .doesNotContain("select").doesNotContain("coalesce");
    }

    @Test
    void anUpdateBuiltOnTheIdOnlyFormWritesTheIdAsItStands_forALiveRowAndATombstone() {
        long live = world.registry(TENANT, "knowledge__a4ks-live__minilm-l6-v2-384__v1", "ks-live-owner");
        long tomb = world.registry(TENANT, "knowledge__a4ks-tomb__minilm-l6-v2-384__v1", "ks-tomb-owner");
        long successor = world.registry(TENANT, "knowledge__a4ks-succ__minilm-l6-v2-384__v1", "ks-succ-owner");
        world.su(ctx -> ctx.update(CATALOG_COLLECTIONS).set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, successor)
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(tomb)).execute());

        int touched = world.scope.withTenant(TENANT, ctx -> ctx.update(CATALOG_COLLECTIONS)
            .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId(RegistryIdOnly.now(ctx)))
            .set(CATALOG_COLLECTIONS.DISPLAY_NAME, "a4-kept")
            .where(CATALOG_COLLECTIONS.COLLECTION_ID.in(live, tomb, successor)).execute());

        assertThat(touched).isEqualTo(3);
        assertThat(successorOf(live)).as("a live row stays live").isNull();
        assertThat(successorOf(successor)).as("the successor stays live").isNull();
        assertThat(successorOf(tomb)).as("a tombstone keeps its successor's id").isEqualTo(successor);
    }

    @Test
    void theTextForm_whichReadsTheDroppedColumn_failsHereSoItMustNotBeReached() {
        long id = world.registry(TENANT, "knowledge__a4ks-text__minilm-l6-v2-384__v1", "ks-text-owner");
        assertThatThrownBy(() -> world.scope.withTenant(TENANT, ctx -> ctx.update(CATALOG_COLLECTIONS)
                .set(CATALOG_COLLECTIONS.SUPERSEDED_BY_ID, CatalogIdStamps.keepSupersededId())
                .where(CATALOG_COLLECTIONS.COLLECTION_ID.eq(id)).execute()))
            .isInstanceOf(DataAccessException.class)
            .satisfies(e -> assertThat(((DataAccessException) e).sqlState()).as("undefined_column").isEqualTo("42703"));
    }

    private static final Path MAIN = Path.of("src", "main", "java");
    private static final Pattern ZERO_ARG = Pattern.compile("\\bkeepSupersededId\\(\\)");
    private static final Pattern ONE_ARG = Pattern.compile("CatalogIdStamps\\.keepSupersededId\\(((?:[^()]|\\([^()]*\\))*)\\)");

    /** Every caller of the zero-argument form, and the argument of every outside caller of the one-argument form, read off the main sources. */
    @Test
    void theTextFormIsReachedOnlyThroughTheOneArgumentFormsNotIdOnlyArm() throws IOException {
        List<String> zeroArg = new ArrayList<>();
        List<String> outsideArgs = new ArrayList<>();
        int files = 0;
        try (Stream<Path> walk = Files.walk(MAIN)) {
            for (Path p : walk.filter(f -> f.toString().endsWith(".java")).sorted().toList()) {
                files++;
                String src = Files.readString(p);
                String name = p.getFileName().toString();
                for (String line : src.lines().toList()) {
                    String t = line.trim();
                    if (t.startsWith("*") || t.startsWith("//") || t.startsWith("/*")) {
                        continue;   // a comment or javadoc line
                    }
                    if (ZERO_ARG.matcher(t).find() && !t.contains("static Field<Long> keepSupersededId()")) {
                        zeroArg.add(name + ": " + t);
                    }
                }
                if (!name.equals("CatalogIdStamps.java")) {
                    Matcher m = ONE_ARG.matcher(src);
                    while (m.find()) {
                        outsideArgs.add(name + ": " + m.group(1).trim());
                    }
                }
            }
        }
        assertThat(files).as("non-vacuity: the scan read the main tree").isGreaterThan(100);
        assertThat(zeroArg).as("the zero-argument form's callers").containsExactly(
            "CatalogIdStamps.java: return idOnly ? CATALOG_COLLECTIONS.SUPERSEDED_BY_ID : keepSupersededId();");
        assertThat(outsideArgs).as("the one-argument form's outside callers: non-vacuity").hasSizeGreaterThanOrEqualTo(4);
        assertThat(outsideArgs).as("each passes the registry's own answer").allMatch(a -> a.endsWith("RegistryIdOnly.now(ctx)"));
    }
}
