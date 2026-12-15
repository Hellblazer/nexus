// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_DOCUMENT_CHUNKS;
import static dev.nexus.service.jooq.nexus.Tables.TOPICS;
import static dev.nexus.service.jooq.nexus.Tables.TOPIC_ASSIGNMENTS;

import java.io.IOException;
import java.io.InputStream;
import java.net.http.HttpResponse;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * RDR-229 P4.0 stage B (nexus-p2m1x.34): the read-route table of the stage B merge gate (Sam's ruling, T2
 * {@code nexus/sam-ruling-rdr229-p40b-merge-gate-2026-12-05}), the engine's router as the tests read it, and the request and answer plumbing
 * {@code Rdr229P40StageBReadGateIntegrationTest} and {@code Rdr229P40StageBReadRouteEnumerationTest} share.
 *
 * <p><b>The router.</b> {@link #dispatched()} reads the engine's sources, not a list: every {@code createContext} gives a path prefix and a
 * handler class; every {@code case "/x" ->} or {@code op.equals("/x")} of that handler is a route it dispatches under the prefix; a context
 * whose handler dispatches none (a handler that is one route, or a factory the scan cannot follow) is the prefix itself. This is the scan
 * {@code CollectionRouteClassificationTest} makes, widened by the single-route contexts so a route outside {@code CollectionSelectors} is in
 * the universe too (a read that names no collection, such as {@code /v1/catalog/search}, reads collection tables as much as one that does).
 *
 * <p><b>The table.</b> {@code rdr229/p40b-routes.tsv}: a READ row per read route (method, path, a request in the by-id form, the control's
 * status, a check), a NOT_READ row per route that is not a read with its category and reason, and NOT_READ_PREFIX rows for whole families that
 * read no table of the drop list.
 */
final class Rdr229P40bRoutes {

    static final ObjectMapper MAPPER = new ObjectMapper();
    static final String TABLE = "rdr229/p40b-routes.tsv";
    private static final Path MAIN = Path.of("src/main/java/dev/nexus/service");

    private Rdr229P40bRoutes() { /* static */ }

    // -- the table ---------------------------------------------------------------------------------------------------------------

    /** One READ row. {@code method} is GET, POST or FLOW (a multi-step read the test drives by name). */
    record Read(String method, String path, String request, int expect, String check, int line) {
        String label() {
            return method + " " + path + (request.isEmpty() ? "" : " " + (request.length() > 90 ? request.substring(0, 90) + "..." : request));
        }
    }

    record NotRead(String path, String category, String reason) { }

    record Prefix(String prefix, String category, String reason) { }

    record Table(List<Read> reads, List<NotRead> notReads, List<Prefix> prefixes) { }

    static Table table() {
        List<Read> reads = new ArrayList<>();
        List<NotRead> notReads = new ArrayList<>();
        List<Prefix> prefixes = new ArrayList<>();
        try (InputStream in = Rdr229P40bRoutes.class.getClassLoader().getResourceAsStream(TABLE)) {
            if (in == null) {
                throw new IllegalStateException(TABLE + " is not on the test classpath");
            }
            String[] lines = new String(in.readAllBytes(), StandardCharsets.UTF_8).split("\n");
            for (int i = 0; i < lines.length; i++) {
                String line = lines[i];
                if (line.isBlank() || line.startsWith("#")) {
                    continue;
                }
                String[] f = line.split("\t", -1);
                switch (f[0]) {
                    case "READ" -> reads.add(new Read(f[1], f[2], f[3], Integer.parseInt(f[4]), f[5], i + 1));
                    case "NOT_READ" -> notReads.add(new NotRead(f[1], f[2], f[3]));
                    case "NOT_READ_PREFIX" -> prefixes.add(new Prefix(f[1], f[2], f[3]));
                    default -> throw new IllegalStateException(TABLE + ":" + (i + 1) + ": unknown row kind " + f[0]);
                }
            }
        } catch (IOException e) {
            throw new java.io.UncheckedIOException(e);
        }
        return new Table(List.copyOf(reads), List.copyOf(notReads), List.copyOf(prefixes));
    }

    // -- the router, read from the sources ----------------------------------------------------------------------------------------

    /** The sources of the engine, comments blanked, by file name relative to the engine package. */
    static Map<String, String> mainSources() throws IOException {
        Map<String, String> sources = new TreeMap<>();
        try (Stream<Path> files = Files.walk(MAIN)) {
            for (Path p : (Iterable<Path>) files.filter(f -> f.toString().endsWith(".java"))::iterator) {
                sources.put(MAIN.relativize(p).toString(), blank(Files.readString(p)));
            }
        }
        return sources;
    }

    private static final Pattern CREATE_CONTEXT = Pattern.compile(
        "createContext\\(\\s*(\"[^\"]+\"|[\\w.]+\\.PATH|\\w+\\.path\\(\\))\\s*,\\s*(?:new\\s+(?:[a-z0-9_]+\\.)*([A-Z][A-Za-z0-9_]*)|([\\w.]+))");
    private static final Pattern CREATE_CONTEXT_ANY = Pattern.compile("\\bcreateContext\\(");
    private static final Pattern CASE_LABELS = Pattern.compile("case\\s+(\"/[^\"]*\"(?:\\s*,\\s*\"/[^\"]*\")*)");
    private static final Pattern CASE_ROUTE = Pattern.compile("case\\s+(\"/[^\"]*\"(?:\\s*,\\s*\"/[^\"]*\")*)\\s*->\\s*([A-Za-z0-9_.]+)\\s*\\(");
    private static final Pattern LABEL = Pattern.compile("\"(/[^\"]*)\"");
    private static final Pattern EQUALS_ROUTE = Pattern.compile("op\\.equals\\(\"(/[^\"]+)\"\\)");
    /** {@code Set.of("/census", "/add").contains(op)}: a handler that gates its routes by a literal set before it switches. */
    private static final Pattern SET_ROUTES = Pattern.compile("Set\\.of\\(((?:\\s*\"/[^\"]*\"\\s*,?)+)\\s*\\)\\.contains\\(\\s*op\\s*\\)");
    private static final Pattern PATH_CONSTANT = Pattern.compile("\\bPATH\\s*=\\s*\"([^\"]+)\"");
    private static final Pattern STRING_CONSTANT = Pattern.compile("static\\s+final\\s+String\\s+([A-Z][A-Z0-9_]*)\\s*=\\s*\"(/[^\"]*)\"");
    private static final Pattern CONSTANT_EQUALS = Pattern.compile("\\.equals\\(\\s*(?:(\\w+)\\.)?([A-Z][A-Z0-9_]*)\\s*\\)");
    private static final Pattern CONSTANT_STARTS = Pattern.compile("\\.startsWith\\(\\s*(?:(\\w+)\\.)?([A-Z][A-Z0-9_]*)\\s*\\)");
    private static final Pattern CONSTANT_ENDS = Pattern.compile("\\.endsWith\\(\\s*(?:(\\w+)\\.)?([A-Z][A-Z0-9_]*)\\s*\\)");
    private static final Pattern LOOP_OVER_VALUES = Pattern.compile("for\\s*\\(\\s*(?:final\\s+)?(\\w+)\\s+(\\w+)\\s*:\\s*\\1\\.values\\(\\)\\s*\\)");

    /** The placeholder the router puts where a route takes a path variable (a job id, a request id): a request fills it with {@link Facts#expand}. */
    static final String ID_PLACEHOLDER = "{id}";

    /** What the scan found: the dispatched paths, and how many contexts it read and could not resolve to a handler class. */
    record Router(Set<String> paths, int contexts, int factoryContexts, int caseRoutes) { }

    /**
     * The routes the engine's sources dispatch. The scan reads {@code createContext} (a literal, a {@code X.PATH} constant, or {@code v.path()} of an enum the
     * enclosing {@code for} loop runs over, resolved by calling the enum), then of each handler its {@code case "/x" ->} labels (several to a case included),
     * {@code op.equals("/x")}, and the constant dispatches: {@code path.equals(CONST)} is a route, {@code op.startsWith(PREFIX)} a route with a path variable
     * (the placeholder {@link #ID_PLACEHOLDER}), and {@code endsWith(SUFFIX)} on the same handler one more below it.
     *
     * <p>It throws when it cannot account for what it reads: a {@code createContext(} occurrence no pattern takes, or a {@code case "/x"} label that is
     * not a route of the {@code case "/x" -> name(...)} form (the form it reads), so a route the scan misses is a failure of the scan and not a gap in the census.
     */
    static Router router() throws IOException {
        Map<String, String> sources = mainSources();
        Set<String> paths = new TreeSet<>();
        Set<String> seen = new TreeSet<>();
        int factory = 0;
        int cases = 0;
        for (Map.Entry<String, String> file : sources.entrySet()) {
            int occurrences = (int) CREATE_CONTEXT_ANY.matcher(file.getValue()).results().count();
            int matched = 0;
            Matcher m = CREATE_CONTEXT.matcher(file.getValue());
            while (m.find()) {
                matched++;
                List<String> prefixes = resolvePrefixes(sources, file.getValue(), m.group(1));
                String handler = m.group(2) != null ? m.group(2) : handlerOfVariable(file.getValue(), m.group(3));
                String src = handler == null ? null : sourceOf(sources, handler);
                for (String prefix : prefixes) {
                    if (!seen.add(prefix + " " + handler)) {
                        continue;
                    }
                    int before = paths.size();
                    if (src != null) {
                        Set<String> labels = new TreeSet<>();
                        Matcher c = CASE_ROUTE.matcher(src);
                        while (c.find()) {
                            Matcher l = LABEL.matcher(c.group(1));
                            while (l.find()) {
                                paths.add(prefix + l.group(1));
                                labels.add(l.group(1));
                                cases++;
                            }
                        }
                        Matcher e = EQUALS_ROUTE.matcher(src);
                        while (e.find()) {
                            paths.add(prefix + e.group(1));
                            cases++;
                        }
                        Matcher set = SET_ROUTES.matcher(src);
                        while (set.find()) {
                            Matcher l = LABEL.matcher(set.group(1));
                            while (l.find()) {
                                paths.add(prefix + l.group(1));
                                labels.add(l.group(1));
                                cases++;
                            }
                        }
                        Matcher any = CASE_LABELS.matcher(src);
                        while (any.find()) {
                            Matcher l = LABEL.matcher(any.group(1));
                            while (l.find()) {
                                if (!labels.contains(l.group(1))) {
                                    throw new IllegalStateException("the router scan cannot read the case label " + l.group(1) + " of " + handler
                                        + " as a route (the form it reads is case \"/x\" -> name(...)): a route it misses is not in the census");
                                }
                            }
                        }
                        cases += constantRoutes(sources, src, prefix, paths);
                    }
                    if (src == null) {
                        factory++;
                    }
                    if (paths.size() == before) {
                        paths.add(prefix);   // a handler that is one route, or a factory the scan does not follow
                    }
                }
            }
            if (matched != occurrences) {
                throw new IllegalStateException("the router scan reads " + matched + " of the " + occurrences + " createContext( calls of " + file.getKey()
                    + ": a context it does not read is a route family missing from the census");
            }
        }
        return new Router(paths, seen.size(), factory, cases);
    }

    /**
     * The routes a handler dispatches by constant: {@code X.equals(CONST)} whose constant is a path, {@code startsWith(PREFIX)} (a route with a path variable) and the
     * {@code endsWith(SUFFIX)} that goes with it. A constant is a {@code static final String} of this handler or of the class a qualified use names. Returns how many it added.
     */
    private static int constantRoutes(Map<String, String> sources, String src, String contextPrefix, Set<String> paths) {
        int added = 0;
        List<String> prefixRoutes = new ArrayList<>();
        Matcher eq = CONSTANT_EQUALS.matcher(src);
        while (eq.find()) {
            String literal = constantOf(sources, src, eq.group(1), eq.group(2));
            if (literal != null && literal.startsWith("/v1/") && paths.add(literal)) {
                added++;
            }
        }
        Matcher st = CONSTANT_STARTS.matcher(src);
        while (st.find()) {
            String literal = constantOf(sources, src, st.group(1), st.group(2));
            if (literal != null && literal.endsWith("/")) {
                String route = (literal.startsWith("/v1/") ? literal : contextPrefix + literal) + ID_PLACEHOLDER;
                if (paths.add(route)) {
                    added++;
                }
                prefixRoutes.add(route);
            }
        }
        Matcher en = CONSTANT_ENDS.matcher(src);
        while (en.find()) {
            String literal = constantOf(sources, src, en.group(1), en.group(2));
            if (literal != null && literal.startsWith("/")) {
                for (String route : prefixRoutes) {
                    if (paths.add(route + literal)) {
                        added++;
                    }
                }
            }
        }
        return added;
    }

    private static String constantOf(Map<String, String> sources, String src, String owner, String name) {
        String where = owner == null ? src : sourceOf(sources, owner);
        if (where == null) {
            return null;
        }
        Matcher m = STRING_CONSTANT.matcher(where);
        while (m.find()) {
            if (m.group(1).equals(name)) {
                return m.group(2);
            }
        }
        return null;
    }

    /** Every path the router dispatches (the case and op.equals routes of each handler, or the context prefix of one that dispatches none). */
    static Set<String> dispatched() throws IOException {
        return router().paths();
    }

    private static String sourceOf(Map<String, String> sources, String simpleName) {
        for (Map.Entry<String, String> e : sources.entrySet()) {
            if (e.getKey().endsWith("/" + simpleName + ".java") || e.getKey().equals(simpleName + ".java")) {
                return e.getValue();
            }
        }
        return null;   // a lambda, a factory result or a library class
    }

    /** The path prefix of a context: a literal, an {@code X.PATH} constant, or the {@code path()} of each value of the enum the enclosing loop runs over. */
    private static List<String> resolvePrefixes(Map<String, String> sources, String fileSource, String expr) {
        if (expr.startsWith("\"")) {
            return List.of(expr.substring(1, expr.length() - 1));
        }
        if (expr.endsWith(".path()")) {
            String variable = expr.substring(0, expr.length() - ".path()".length());
            Matcher loop = LOOP_OVER_VALUES.matcher(fileSource);
            while (loop.find()) {
                if (loop.group(2).equals(variable)) {
                    return enumPaths(sources, loop.group(1));
                }
            }
            throw new IllegalStateException("a createContext path " + expr + " the scan cannot resolve: no enclosing for-loop over " + variable + "'s enum");
        }
        String owner = expr.substring(0, expr.length() - ".PATH".length());
        owner = owner.substring(owner.lastIndexOf('.') + 1);
        String src = sourceOf(sources, owner);
        if (src != null) {
            Matcher m = PATH_CONSTANT.matcher(src);
            if (m.find()) {
                return List.of(m.group(1));
            }
        }
        throw new IllegalStateException("a createContext path the scan cannot resolve: " + expr);
    }

    /** {@code path()} of every constant of the enum {@code type}, which the test classpath holds beside the engine's other classes. */
    private static List<String> enumPaths(Map<String, String> sources, String type) {
        for (String file : sources.keySet()) {
            if (file.equals(type + ".java") || file.endsWith("/" + type + ".java")) {
                String pkg = "dev.nexus.service" + (file.contains("/") ? "." + file.substring(0, file.lastIndexOf('/')).replace('/', '.') : "");
                try {
                    Class<?> c = Class.forName(pkg + "." + type);
                    List<String> out = new ArrayList<>();
                    for (Object constant : c.getEnumConstants()) {
                        out.add((String) c.getMethod("path").invoke(constant));
                    }
                    if (out.isEmpty()) {
                        throw new IllegalStateException(type + " has no constants: the context loop mounts nothing");
                    }
                    return out;
                } catch (ReflectiveOperationException e) {
                    throw new IllegalStateException("the router scan cannot call " + type + ".values() and path(): " + e, e);
                }
            }
        }
        throw new IllegalStateException("the router scan finds no source of the enum " + type);
    }

    private static String handlerOfVariable(String src, String variable) {
        if (variable == null) {
            return null;
        }
        String name = variable.startsWith("this.") ? variable.substring("this.".length()) : variable;
        Matcher m = Pattern.compile("(?:var\\s+|this\\.|\\b[A-Z][A-Za-z0-9_<>]*\\s+)" + Pattern.quote(name)
            + "\\s*=\\s*new\\s+(?:[a-z0-9_]+\\.)*([A-Z][A-Za-z0-9_]*)").matcher(src);
        return m.find() ? m.group(1) : null;
    }

    /** {@code src} with its comments blanked (a string literal's content is kept; a comment marker inside one is not a comment). */
    static String blank(String src) {
        StringBuilder out = new StringBuilder(src.length());
        int n = src.length();
        int i = 0;
        while (i < n) {
            char c = src.charAt(i);
            char next = i + 1 < n ? src.charAt(i + 1) : '\0';
            if (c == '/' && next == '/') {
                while (i < n && src.charAt(i) != '\n') {
                    out.append(' ');
                    i++;
                }
            } else if (c == '/' && next == '*') {
                int end = src.indexOf("*/", i + 2);
                end = end < 0 ? n : end + 2;
                for (; i < end; i++) {
                    out.append(src.charAt(i) == '\n' ? '\n' : ' ');
                }
            } else if (src.startsWith("\"\"\"", i)) {
                int end = src.indexOf("\"\"\"", i + 3);
                end = end < 0 ? n : end + 3;
                out.append(src, i, end);
                i = end;
            } else if (c == '"' || c == '\'') {
                int j = i + 1;
                while (j < n && src.charAt(j) != c) {
                    j += src.charAt(j) == '\\' ? 2 : 1;
                }
                j = Math.min(n, j + 1);
                out.append(src, i, j);
                i = j;
            } else {
                out.append(c);
                i++;
            }
        }
        return out.toString();
    }

    // -- requests ---------------------------------------------------------------------------------------------------------------------

    /** What the seed put in the store, read back: the values a request names. */
    record Facts(String tenant, String live, long liveId, String tomb, long tombId, String doc, String chash, String docHex, long topicId) {

        String expand(String s) {
            return s.replace("{tenant}", tenant)
                .replace("{live}", live).replace("{liveId}", Long.toString(liveId))
                .replace("{tomb}", tomb).replace("{tombId}", Long.toString(tombId))
                .replace("{doc}", doc).replace("{chash}", chash).replace("{docHex}", docHex)
                .replace("{topicId}", Long.toString(topicId))
                .replace("{id}", PATH_VARIABLE)
                .replace("{emb384}", EMB384);
        }
    }

    /** The facts of the world {@link Rdr229LatchedStore#seedWorld} seeded, read back from the store with the engine up or down. */
    static Facts facts(Rdr229LatchedStore store, Rdr229LatchedStore.World w) throws Exception {
        try (java.sql.Connection su = store.superuser()) {
            return facts(su, w);
        }
    }

    /** {@link #facts(Rdr229LatchedStore, Rdr229LatchedStore.World)} over a superuser connection of a store that is not an engine harness's (the post-drop route census). */
    static Facts facts(java.sql.Connection su, Rdr229LatchedStore.World w) throws Exception {
        var ctx = Rdr229LatchedStore.ctx(su);
        byte[] manifestChash = ctx.select(CATALOG_DOCUMENT_CHUNKS.CHASH).from(CATALOG_DOCUMENT_CHUNKS)
            .where(CATALOG_DOCUMENT_CHUNKS.TENANT_ID.eq(w.tenant())).and(CATALOG_DOCUMENT_CHUNKS.COLLECTION_ID.eq(w.liveId()))
            .orderBy(CATALOG_DOCUMENT_CHUNKS.POSITION).limit(1).fetchOne(CATALOG_DOCUMENT_CHUNKS.CHASH);
        byte[] assignedDoc = ctx.select(TOPIC_ASSIGNMENTS.DOC_ID).from(TOPIC_ASSIGNMENTS)
            .where(TOPIC_ASSIGNMENTS.TENANT_ID.eq(w.tenant())).and(TOPIC_ASSIGNMENTS.SOURCE_COLLECTION_ID.eq(w.liveId()))
            .orderBy(TOPIC_ASSIGNMENTS.DOC_ID).limit(1).fetchOne(TOPIC_ASSIGNMENTS.DOC_ID);
        Long topic = ctx.select(TOPICS.ID).from(TOPICS)
            .where(TOPICS.TENANT_ID.eq(w.tenant())).and(TOPICS.COLLECTION_ID.eq(w.liveId())).limit(1).fetchOne(TOPICS.ID);
        if (manifestChash == null || assignedDoc == null || topic == null) {
            throw new IllegalStateException("the seed lacks a manifest row, a topic assignment or a topic: " + w);
        }
        return new Facts(w.tenant(), w.live(), w.liveId(), w.tombstone(), w.tombstoneId(), "rn-doc-1",
            java.util.HexFormat.of().formatHex(manifestChash), java.util.HexFormat.of().formatHex(assignedDoc), topic);
    }

    /**
     * Polls {@code GET /v1/status} until its {@code boot_floor} holds or {@code max} passes; returns the last status read (the floor and the
     * completion result are in it), or a missing node when the engine never answered.
     */
    static JsonNode awaitFloor(Rdr229LatchedStore store, java.time.Duration max) throws Exception {
        long deadline = System.nanoTime() + max.toNanos();
        JsonNode last = MAPPER.missingNode();
        while (true) {
            try {
                last = store.status();
                if (last.path("boot_floor").path("held").asBoolean(false)) {
                    return last;
                }
            } catch (Exception notUp) {
                // the listener is not up yet: try again until the deadline
            }
            if (System.nanoTime() >= deadline) {
                return last;
            }
            Thread.sleep(500);
        }
    }

    /**
     * What a store whose gate 3 latched and whose drop move completed says when the boot floor holds and the completion check has read it:
     * the failures, empty when it says all of it: the floor held, gate 3 latched, the renames complete, no id index invalid. The check is
     * {@code GET /v1/status}'s {@code rdr229_completion} and {@code boot_floor}; {@link #completionNotes} is the rest.
     */
    static List<String> floorProblems(JsonNode status) {
        List<String> out = new ArrayList<>();
        JsonNode floor = status.path("boot_floor");
        if (!floor.path("held").asBoolean(false)) {
            out.add("boot_floor.held is false, waiting for " + floor.path("missing"));
        }
        JsonNode c = status.path("rdr229_completion");
        if (c.isMissingNode() || c.isNull()) {
            out.add("rdr229_completion is absent: the completion check has not read the store");
            return out;
        }
        if (!c.path("gate3_latched").asBoolean(false)) {
            out.add("rdr229_completion.gate3_latched is false");
        }
        if (!"none".equals(c.path("rename_missing").asText())) {
            out.add("rdr229_completion.rename_missing is " + c.path("rename_missing") + ", not \"none\"");
        }
        if (c.path("id_index_invalid").asBoolean(false)) {
            out.add("rdr229_completion.id_index_invalid is true");
        }
        return out;
    }

    /**
     * What the completion check still lists as incomplete: the stamp moves and id CHECKs a drop removes together with the name column they
     * stamp ("a CHECK goes with its name column"), so a check that has not learned the post-drop schema reads them as missing. Linda's ruling
     * (2026-12-06): on a post-drop store both lists are empty, which the completion package makes true; the gate asserts it.
     */
    static List<String> completionProblems(JsonNode status) {
        List<String> out = new ArrayList<>();
        JsonNode c = status.path("rdr229_completion");
        if (c.path("labels_incomplete").size() != 0) {
            out.add("rdr229_completion.labels_incomplete is " + c.path("labels_incomplete"));
        }
        if (c.path("checks_missing").size() != 0) {
            out.add("rdr229_completion.checks_missing is " + c.path("checks_missing"));
        }
        return out;
    }

    static String completionNotes(JsonNode status) {
        JsonNode c = status.path("rdr229_completion");
        return "labels_incomplete=" + c.path("labels_incomplete").size() + " checks_missing=" + c.path("checks_missing").size();
    }

    /** The lines of the server log, from {@code offset} on, that say a column or a function the SQL names is not there. */
    static List<String> missingNameErrors(String serverLog, int offset) {
        List<String> out = new ArrayList<>();
        for (String line : serverLog.substring(Math.min(offset, serverLog.length())).split("\n")) {
            if (line.contains("ERROR:") && (line.contains("does not exist") || line.contains("42703"))
                && (line.contains("column") || line.contains("function"))) {
                out.add(line.strip());
            }
        }
        return out;
    }

    /** What a route's path variable ({@link #ID_PLACEHOLDER}: a job id, a request id) is filled with: a well-formed id nothing holds. */
    static final String PATH_VARIABLE = "00000000-0000-4000-8000-000000000001";

    private static final String EMB384 = "[" + String.join(",", java.util.Collections.nCopies(384, "0.1")) + "]";

    /** What a route answered: the status, the body, and the body in the comparable form. */
    record Answer(int status, String body, String normalized) {
        String brief() {
            String b = body.length() > 240 ? body.substring(0, 240) + "..." : body;
            return status + " " + b.replace('\n', ' ');
        }
    }

    static Answer call(Rdr229RenameEngine engine, String token, Read row, Facts facts) throws Exception {
        String request = facts.expand(row.request());
        // the operator reads (/v1/admin/...) take the root token; every other row is the tenant's own
        token = row.path().startsWith("/v1/admin/") ? Rdr229RenameEngine.ROOT : token;
        String path = facts.expand(row.path());
        HttpResponse<String> r = switch (row.method()) {
            case "GET" -> engine.call("GET", path + (request.isEmpty() ? "" : "?" + request), token, null);
            case "POST" -> engine.call("POST", path, token, request);
            default -> throw new IllegalArgumentException("not a single request: " + row.label());
        };
        return new Answer(r.statusCode(), r.body(), normalize(r.body()));
    }

    // -- answers, in a form two runs compare ----------------------------------------------------------------------------------------

    /**
     * Keys whose value is a clock, a duration or a counter of the run, not an answer. Dropped before two answers are compared, at every depth.
     */
    private static final Pattern VOLATILE_KEY = Pattern.compile(
        "(?i)(.*_at|.*_ts|ts|timestamp|.*elapsed.*|.*_ms|.*uptime.*|.*duration.*|.*_age_.*|.*_age|request_id|correlation_id|.*created|.*updated|.*modified)");

    /**
     * The body as a canonical string: JSON with the volatile keys dropped, object keys sorted, array elements sorted by their own canonical
     * form (an array a route builds from an unordered query is not an ordering claim); anything that is not JSON, trimmed.
     */
    static String normalize(String body) {
        if (body == null) {
            return "";
        }
        try {
            return canonical(MAPPER.readTree(body)).toString();
        } catch (IOException notJson) {
            return body.strip();
        }
    }

    private static JsonNode canonical(JsonNode n) {
        if (n.isObject()) {
            ObjectNode out = MAPPER.createObjectNode();
            TreeMap<String, JsonNode> sorted = new TreeMap<>();
            Iterator<Map.Entry<String, JsonNode>> it = n.fields();
            while (it.hasNext()) {
                Map.Entry<String, JsonNode> e = it.next();
                if (!VOLATILE_KEY.matcher(e.getKey()).matches()) {
                    sorted.put(e.getKey(), canonical(e.getValue()));
                }
            }
            sorted.forEach(out::set);
            return out;
        }
        if (n.isArray()) {
            List<JsonNode> items = new ArrayList<>();
            n.forEach(x -> items.add(canonical(x)));
            items.sort(Comparator.comparing(JsonNode::toString));
            ArrayNode out = MAPPER.createArrayNode();
            items.forEach(out::add);
            return out;
        }
        return n;
    }

    static String enc(String s) {
        return URLEncoder.encode(s, StandardCharsets.UTF_8);
    }

    /** The distinct rows of {@code items}, in order: for a failure message. */
    static <T> List<T> distinct(List<T> items) {
        return new ArrayList<>(new LinkedHashSet<>(items));
    }

    static String join(List<String> lines) {
        return lines.stream().collect(Collectors.joining("\n  ", "\n  ", ""));
    }

    /** Group counts for a message: {@code key=count} in key order. */
    static String counts(List<String> keys) {
        Map<String, Integer> m = new LinkedHashMap<>();
        keys.stream().sorted().forEach(k -> m.merge(k, 1, Integer::sum));
        return m.toString();
    }
}
