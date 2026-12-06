// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import static org.assertj.core.api.Assertions.assertThat;

import com.fasterxml.jackson.databind.JsonNode;
import dev.nexus.service.CollectionRouteCensus.Route;
import dev.nexus.service.CollectionRouteCensus.Slot;
import dev.nexus.service.CollectionRouteCensus.Where;
import dev.nexus.service.Rdr229P40bRoutes.Answer;
import dev.nexus.service.Rdr229P40bRoutes.Facts;
import dev.nexus.service.Rdr229P40bRoutes.Read;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture;
import dev.nexus.service.datamove.Rdr229PostDropSchemaFixture.Shape;
import org.jooq.DSLContext;
import org.jooq.impl.DSL;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestInstance;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.sql.Connection;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.stream.Collectors;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34), the routing IT of the P4.1 plan amendment (T2 {@code nexus/rdr229-p41-plan-2026-12-05}, G0 stage B, owner
 * linda): on the post-step-2 schema, every collection-scoped route called BY ID runs none of the 41 name-kept functions. <b>This is the class
 * {@code P41DropMoveStep2LegsIntegrationTest}'s javadoc names.</b>
 *
 * <p><b>The 41.</b> The functions of {@code rdr229/p35b-reader-dispositions.tsv} (the P3.5b disposition of every SQL reader) whose disposition is
 * {@code name-kept} (38: the form-B search and gate functions P3.5b leaves on their name path, each with a {@code _by_id} twin the engine calls
 * from the latch) or {@code no-caller} (3: {@code hybrid_search_384/768/1024}, which no engine code calls). P4.1's step 5 drops them with
 * {@code DROP FUNCTION ... RESTRICT}; between step 2 and step 5 the registry still has {@code superseded_by} and the functions still exist, so what
 * keeps a name body from running on a post-step-2 store is that no latched route reaches one. The list is read from that file, not typed here, and
 * the test fails unless it counts 41, every one exists in the store, and the counts it prints are non-zero.
 *
 * <p><b>The routes.</b> {@link CollectionRouteCensus#ROUTES} (every engine route that takes a collection, with a request that is valid on an empty
 * collection) called by id, each against collections registered for it alone; plus every by-id READ row of {@code rdr229/p40b-routes.tsv} against
 * the seeded collection (the one that holds chunks, topics, a manifest row, centroids and aspects, so a search function has rows to run over). The
 * three census rows that need a local embedder answer 503 on this engine before they read a collection and are skipped, counted and printed.
 *
 * <p><b>Two proofs, because each has a blind spot.</b>
 * <ol>
 *   <li><b>The counter</b> (the amendment's): the database sets {@code track_functions = all} ({@code db.changelog-test-p40b-track-functions.xml},
 *       for sessions opened after it: the engine restarts onto the shaped store, so its pool is new), the routes are called, and the deltas of
 *       {@code pg_stat_user_functions} for the 41 are zero. {@code all} and not {@code pl}: most of the 41 are LANGUAGE sql. An SQL function the
 *       planner inlines leaves no count under either.</li>
 *   <li><b>The rename</b>: the 41 are renamed away ({@code db.changelog-test-p40b-rename-name-kept.xml}), the engine restarts, and the same routes
 *       are called again: a request that reaches one fails 42883, so every route's status must equal the first pass's. That catches an inlined body.</li>
 * </ol>
 * Both run on a store at POST2 reached through the real engine ({@link Rdr229LatchedStore#reachServing}: the latch, the completed drop move) and
 * {@link Rdr229PostDropSchemaFixture#apply}; the floor must hold before a route is called, or every answer is a 503 and "none ran" is vacuous.
 * <b>The counter has its own non-vacuity</b>: the deltas of the whole run are non-zero and include a {@code _by_id} twin of the 41, the function the
 * by-id path is supposed to run instead.
 *
 * <p>Writes are in the census (rename, delete, supersede, the manifest and chunk writes): on a post-step-2 store the manifest statement triggers fail
 * with 42703 until Phase C ({@code Rdr229P40StageBStaleBodyPinIntegrationTest}), so a write route's status here is whatever it is; this class asserts
 * only which functions ran and that the second pass answers as the first.
 */
@TestInstance(TestInstance.Lifecycle.PER_CLASS)
class Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest {

    private static final String TENANT = "p41route";
    private static final String LIVE = "knowledge__p41route__minilm-l6-v2-384__v2";
    private static final String TOMB = "knowledge__p41route__minilm-l6-v2-384__v1";
    private static final String DISPOSITIONS = "rdr229/p35b-reader-dispositions.tsv";
    private static final int NAME_KEPT_FUNCTIONS = 41;
    /** The chash {@link CollectionRouteCensus}'s chunk routes write and read ({@code HEX} there). */
    private static final String CENSUS_CHASH = "0000000000000000000000000000000000000000000000000000000000000001";
    private static final Duration FLOOR_WAIT = Duration.ofSeconds(180);

    Rdr229LatchedStore store;
    Rdr229LatchedStore.World world;
    Facts facts;
    private int seq;

    @BeforeAll
    void reach() throws Exception {
        store = Rdr229LatchedStore.reachServing();
        world = store.seedWorld(TENANT, LIVE, TOMB);
        facts = Rdr229P40bRoutes.facts(store, world);
    }

    @AfterAll
    void close() {
        if (store != null) {
            store.close();
        }
    }

    @Test
    void everyCollectionScopedRouteByIdRunsNoNameKeptFunctionOnThePostStep2Schema() throws Exception {
        List<String> names = nameKeptFunctions();
        assertThat(names).as("the name-kept and no-caller functions of " + DISPOSITIONS + " (RDR-229 P4.1: 38 + 3)").hasSize(NAME_KEPT_FUNCTIONS);

        // the store, shaped and booted: the engine stopped, the counter on for the sessions the restarted engine opens, step 2's schema applied
        store.stopEngine();
        try (Connection su = store.superuser()) {
            if (dev.nexus.service.PgCatalogProbes.columnExists(org.jooq.impl.DSL.using(su, org.jooq.SQLDialect.POSTGRES), "nexus", "chunks", "collection")) {
                dev.nexus.service.datamove.P41RealDrop.apply(su);   // the drop move's real on_complete first (the chunk family's names, the redefined function bodies); the fixture's shape goes on top of it, as ImportTestEnv.startPostDrop does
            }
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-p40b-track-functions.xml",
                "databasechangelog_test_p40b_track", Map.of());
            Rdr229PostDropSchemaFixture.apply(Shape.POST2, su);
            DSLContext ctx = DSL.using(su, org.jooq.SQLDialect.POSTGRES);
            Map<String, String> languages = languagesOf(ctx, names);
            assertThat(languages.keySet()).as("every one of the 41 exists in the post-step-2 store").containsExactlyInAnyOrderElementsOf(names);
            System.err.println("p41_routing the 41: " + languages.values().stream().collect(Collectors.groupingBy(l -> l, TreeMap::new, Collectors.counting())));
        }
        store.restartEngine();
        JsonNode status = Rdr229P40bRoutes.awaitFloor(store, FLOOR_WAIT);
        assertThat(Rdr229P40bRoutes.floorProblems(status)).as("the boot floor holds on the post-step-2 store before any route is called (else every answer is a 503 and 'none ran' proves nothing): "
            + status.path("boot_floor") + " " + status.path("rdr229_completion")).isEmpty();

        // pass one: the counter
        Map<String, Long> before = functionCalls();
        Map<String, Integer> first = drive("one");
        Map<String, Long> after = stableFunctionCalls();
        Map<String, Long> delta = new TreeMap<>();
        after.forEach((f, n) -> {
            long d = n - before.getOrDefault(f, 0L);
            if (d > 0) {
                delta.put(f, d);
            }
        });
        List<String> ran = names.stream().filter(delta::containsKey).map(n -> n + " x" + delta.get(n)).toList();
        List<String> twinsRan = delta.keySet().stream().filter(f -> f.endsWith("_by_id") && names.contains(f.substring(0, f.length() - "_by_id".length()))).toList();
        System.err.printf("p41_routing routes_called=%d statuses=%s functions_with_calls=%d name_kept_ran=%s by_id_twins_ran=%s%n", first.size(),
            Rdr229P40bRoutes.counts(first.values().stream().map(String::valueOf).toList()), delta.size(), ran, twinsRan);
        assertThat(first.values().stream().filter(s -> s == 503).count()).as("no route is refused by the floor: " + first).isZero();
        assertThat(delta.values().stream().mapToLong(Long::longValue).sum()).as("non-vacuity: the counter saw function calls at all (track_functions reached the engine's sessions)").isPositive();
        assertThat(twinsRan).as("non-vacuity: a by-id twin of a name-kept function ran, the function the by-id path runs instead").isNotEmpty();
        assertThat(ran).as("name-kept functions that ran under a route called by id").isEmpty();

        // pass two: the 41 renamed away; a route that reaches one fails, so every status is the first pass's
        store.stopEngine();
        try (Connection su = store.superuser()) {
            // Pass one's writes now succeed (the drop's Phase C redefined the manifest triggers), so the census's chunk write left its chunk in the
            // tenant, and /resolve_chash answers tenant-wide: remove it, so both passes see the same tenant (before Phase C the write failed 42703 in both).
            int scrubbed = DSL.using(su, org.jooq.SQLDialect.POSTGRES).deleteFrom(dev.nexus.service.jooq.nexus.Tables.CHUNKS)
                .where(dev.nexus.service.jooq.nexus.Tables.CHUNKS.TENANT_ID.eq(TENANT))
                .and(dev.nexus.service.jooq.nexus.Tables.CHUNKS.CHASH.eq(java.util.HexFormat.of().parseHex(CENSUS_CHASH))).execute();
            System.err.println("p41_routing scrubbed_census_chunks=" + scrubbed);
            assertThat(scrubbed).as("non-vacuity: pass one wrote the census chunk, so there is one to scrub (else the two passes compare unlike tenants)").isGreaterThanOrEqualTo(1);
            PgContainerHelper.runSuperuserTestChangelog(su, "db/changelog-test/db.changelog-test-p40b-rename-name-kept.xml",
                "databasechangelog_test_p40b_rename", Map.of("names", String.join(",", names)));
            assertThat(languagesOf(DSL.using(su, org.jooq.SQLDialect.POSTGRES), names)).as("none of the 41 is left under its name").isEmpty();
        }
        store.restartEngine();
        status = Rdr229P40bRoutes.awaitFloor(store, FLOOR_WAIT);
        assertThat(Rdr229P40bRoutes.floorProblems(status)).as("the boot floor holds with the 41 renamed away: " + status.path("boot_floor")).isEmpty();
        Map<String, Integer> second = drive("two");
        List<String> changed = new ArrayList<>();
        first.forEach((route, s) -> {
            if (!s.equals(second.get(route))) {
                changed.add(route + ": " + s + " with the 41 in place, " + second.get(route) + " with them renamed away");
            }
        });
        assertThat(second.keySet()).as("the second pass called the same routes").isEqualTo(first.keySet());
        assertThat(changed).as("routes whose answer changed when the 41 were renamed away: they reach a name-kept function the counter did not see (an inlined SQL body)").isEmpty();
    }

    // -- the 41 ----------------------------------------------------------------------------------------------------------------------------

    /** The distinct function names of the dispositions file whose disposition is name-kept or no-caller, without the schema. */
    static List<String> nameKeptFunctions() throws IOException {
        try (InputStream in = Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest.class.getClassLoader().getResourceAsStream(DISPOSITIONS)) {
            assertThat(in).as(DISPOSITIONS + " is on the test classpath").isNotNull();
            TreeSet<String> out = new TreeSet<>();
            for (String line : new String(in.readAllBytes(), StandardCharsets.UTF_8).split("\n")) {
                if (line.isBlank() || line.startsWith("#") || line.startsWith("kind\t")) {
                    continue;
                }
                String[] f = line.split("\t", -1);
                if (f[0].equals("function") && (f[3].equals("name-kept") || f[3].equals("no-caller"))) {
                    out.add(f[1].substring(f[1].indexOf('.') + 1));
                }
            }
            return List.copyOf(out);
        }
    }

    /** Function name to language for the {@code names} present in schema nexus. */
    private static Map<String, String> languagesOf(DSLContext ctx, List<String> names) {
        Map<String, String> out = new TreeMap<>();
        PgCatalogProbes.functionDefinitionsIn(ctx, "nexus").values().forEach(def -> {
            String name = def.identity().substring(0, def.identity().indexOf('('));
            if (names.contains(name)) {
                out.put(name, def.language());
            }
        });
        return out;
    }

    // -- the counter -----------------------------------------------------------------------------------------------------------------------

    private static final org.jooq.Table<?> STAT = DSL.table(DSL.name("pg_catalog", "pg_stat_user_functions"));

    /** Calls per function of schema nexus, as the statistics system holds them now. */
    private Map<String, Long> functionCalls() throws Exception {
        try (Connection su = store.superuser()) {
            Map<String, Long> out = new TreeMap<>();
            DSL.using(su, org.jooq.SQLDialect.POSTGRES)
                .select(DSL.field(DSL.name("funcname"), String.class), DSL.field(DSL.name("calls"), Long.class)).from(STAT)
                .where(DSL.field(DSL.name("schemaname"), String.class).eq("nexus"))
                .forEach(r -> out.merge(r.value1(), r.value2(), Long::sum));
            return out;
        }
    }

    /**
     * {@link #functionCalls} once the counts stop moving: a backend reports its function statistics when it goes idle, at most once a second and
     * at the latest ten seconds later, so a read straight after the last request misses the tail. Reads every 3 s until two reads agree, up to 60 s.
     */
    private Map<String, Long> stableFunctionCalls() throws Exception {
        Map<String, Long> last = functionCalls();
        long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
        while (System.nanoTime() < deadline) {
            Thread.sleep(3000);
            Map<String, Long> now = functionCalls();
            if (now.equals(last)) {
                return now;
            }
            last = now;
        }
        return last;
    }

    // -- the routes ------------------------------------------------------------------------------------------------------------------------

    /** Calls every route by id; the route to its status. */
    private Map<String, Integer> drive(String pass) throws Exception {
        Map<String, Integer> out = new LinkedHashMap<>();
        String token = store.tokenOf(TENANT);
        int skipped = 0;
        for (Read row : Rdr229P40bRoutes.table().reads()) {
            if (row.method().equals("FLOW") || !byId(row)) {
                continue;
            }
            Answer a = Rdr229P40bRoutes.call(store.engine(), token, row, facts);
            out.put("table " + row.method() + " " + row.path() + " " + row.request(), a.status());
        }
        for (Route route : CollectionRouteCensus.ROUTES) {
            if (route.engine() == CollectionRouteCensus.Engine.LOCAL_EMBED) {
                skipped++;
                continue;
            }
            String key = "census " + route.label();
            out.put(key, callByIdOnFreshCollections(route, token, pass).status());
        }
        System.err.printf("p41_routing pass=%s called=%d census_skipped_local_embed=%d%n", pass, out.size(), skipped);
        assertThat(out.size()).as("non-vacuity: routes called in pass " + pass).isGreaterThanOrEqualTo(150);
        return out;
    }

    /** A table row is a by-id call when it names no collection by label: its request carries only ids. */
    private static boolean byId(Read row) {
        return !row.request().contains("{live}") && !row.request().contains("{tomb}");
    }

    private Answer callByIdOnFreshCollections(Route route, String token, String pass) throws Exception {
        String stem = "p41r" + pass + (seq++);
        List<Long> ids = new ArrayList<>();
        List<String> labels = new ArrayList<>();
        for (int k = 0; k < route.slots().size(); k++) {
            String q = route.slots().get(k).labelField().contains("quarantine") ? "quarantine-" : "";
            labels.add(q + "docs__" + stem + "s" + k + "__minilm-l6-v2-384__v1");
        }
        CollectionIdSeeds.register(store.container(), TENANT, labels.toArray(String[]::new));
        try (Connection su = store.superuser()) {
            for (String l : labels) {
                ids.add(dev.nexus.service.db.CollectionIds.require(DSL.using(su, org.jooq.SQLDialect.POSTGRES), TENANT, l));
            }
        }
        String fresh = "docs__" + stem + "new__minilm-l6-v2-384__v1";
        String extras = route.extras().replace("{NEW}", fresh);
        if (route.where() == Where.QUERY) {
            String sel = new ArrayList<String>() {{
                for (int k = 0; k < route.slots().size(); k++) {
                    add(idField(true, route.slots().get(k), ids.get(k)));
                }
            }}.stream().collect(Collectors.joining("&"));
            return toAnswer(store.engine().call(route.method(), route.path() + "?" + sel + extras, token, null));
        }
        List<String> top = new ArrayList<>();
        List<String> element = new ArrayList<>();
        String array = "";
        for (int k = 0; k < route.slots().size(); k++) {
            Slot slot = route.slots().get(k);
            String sel = idField(false, slot, ids.get(k));
            if (slot.nested()) {
                element.add(sel);
                array = slot.nestedIn();
            } else {
                top.add(sel);
            }
        }
        List<String> parts = new ArrayList<>(top);
        if (!extras.isBlank()) {
            parts.add(extras);
        }
        if (!element.isEmpty()) {
            String elementExtras = route.elementExtras().replace("{NEW}", fresh);
            parts.add("\"" + array + "\":[{" + String.join(",", element) + (elementExtras.isBlank() ? "" : "," + elementExtras) + "}]");
        }
        return toAnswer(store.engine().call(route.method(), route.path(), token, "{" + String.join(",", parts) + "}"));
    }

    private static String idField(boolean query, Slot slot, long id) {
        if (query) {
            return slot.idField() + "=" + id;
        }
        return "\"" + slot.idField() + "\":" + (slot.list() ? "[" + id + "]" : String.valueOf(id));
    }

    private static Answer toAnswer(java.net.http.HttpResponse<String> r) {
        return new Answer(r.statusCode(), r.body(), Rdr229P40bRoutes.normalize(r.body()));
    }
}
