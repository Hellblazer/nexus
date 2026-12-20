package dev.nexus.service.http;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.MemoryImports;
import dev.nexus.service.db.MemoryRepository;
import dev.nexus.service.jooq.nexus.tables.records.MemoryRecord;
import dev.nexus.service.jooq.nexus.tables.records.MemorySummariesRecord;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.*;

/**
 * RDR-152 bead nexus-gmiaf.7 — Memory HTTP endpoints.
 *
 * <p>Routes (all under {@code /v1/memory/}):
 * <pre>
 *   POST   /v1/memory/put               upsert entry
 *   POST   /v1/memory/put_or_merge      server-side Jaccard scan + conditional merge or insert
 *   GET    /v1/memory/get               fetch by (project+title) or id=
 *   GET    /v1/memory/resolve           exact-then-prefix title resolution
 *   POST   /v1/memory/search            FTS search (access=track|silent)
 *   GET    /v1/memory/list              list entries (summary, optional project/agent filter)
 *   GET    /v1/memory/projects          distinct projects with prefix
 *   POST   /v1/memory/search_glob       FTS scoped to project glob
 *   POST   /v1/memory/search_by_tag     FTS scoped to tag
 *   GET    /v1/memory/all               all entries for project (optional title_kinds filter)
 *   DELETE /v1/memory/delete            delete by (project+title) or id=
 *   POST   /v1/memory/expire            quarantine TTL-expired entries (RDR-207; returns
 *                                       deleted_ids, always empty, and quarantined_ids)
 *   POST   /v1/memory/merge             atomic merge: update keep_id + delete delete_ids
 *   GET    /v1/memory/flag_stale        entries not accessed within idle_days
 *   POST   /v1/memory/reap              delete quarantined AND rolled-up rows (RDR-207)
 *   POST   /v1/memory/{id}/restore      clear both stamps, make the row permanent (RDR-207)
 *   GET    /v1/memory/quarantined       quarantined rows, full shape plus both stamps
 *                                       (?project= optional; absent = whole tenant)
 *   POST   /v1/memory/summaries         insert a rollup summary and mark its sources
 *   GET    /v1/memory/summaries         list summaries (?project= optional)
 * </pre>
 *
 * <p>The RDR-207 routes are all additive: an old client that reads only
 * {@code deleted_ids} from {@code /expire} keeps parsing a valid shape, and the
 * five new routes did not exist before. The engine therefore deploys before the
 * client tag (docs/wire-contract-pending.md, {@code [additive]}).
 *
 * <p>All endpoints require {@code Authorization: Bearer <token>} (enforced by
 * {@link AuthFilter}, which resolves the tenant server-side from the token and
 * publishes it via {@link RequestContext#tenant()}).
 *
 * <p>All request/response bodies are JSON. Errors return
 * {@code {"error":"<message>"}} with appropriate HTTP status.
 */
public final class MemoryHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(MemoryHandler.class);

    /** nexus-xn9ut: the most rows one {@code /list?limit=} returns; larger values are clamped. */
    public static final int LIST_LIMIT_CEILING = 10_000;

    /**
     * nexus-xn9ut: the {@code /list} bound on the newest rows returned. Absent
     * or blank reads all (the old contract); a non-positive or non-numeric
     * value is a 400; a value above {@link #LIST_LIMIT_CEILING} is clamped to it.
     */
    public static Integer parseListLimit(String rawLimit) {
        if (rawLimit == null || rawLimit.isBlank()) {
            return null;
        }
        int parsed = parseInt(rawLimit.trim(), "limit");
        if (parsed < 1) {
            throw new IllegalArgumentException("query param 'limit' must be a positive integer, got " + parsed);
        }
        return Math.min(parsed, LIST_LIMIT_CEILING);
    }

    /**
     * nexus-1gdv0.1.2: the {@code limit} of a {@code /search} body. Absent (or JSON null) is the unpaged
     * contract; a non-integer or a value below 1 is a 400; a value above {@link #LIST_LIMIT_CEILING} is
     * clamped to it, the rule {@link #parseListLimit} applies to {@code /list}.
     */
    public static Integer parseBodyLimit(Object raw) {
        if (raw == null) {
            return null;
        }
        long parsed = bodyInteger(raw, "limit");
        if (parsed < 1) {
            throw new IllegalArgumentException("field 'limit' must be a positive integer, got " + parsed);
        }
        return (int) Math.min(parsed, LIST_LIMIT_CEILING);
    }

    /**
     * nexus-1gdv0.1.1: the {@code offset} of a paged {@code /search} body. Absent is 0; a non-integer or a
     * negative value is a 400; a value past an int clamps (it is an empty page either way).
     */
    public static int parseBodyOffset(Object raw) {
        if (raw == null) {
            return 0;
        }
        long parsed = bodyInteger(raw, "offset");
        if (parsed < 0) {
            throw new IllegalArgumentException("field 'offset' must be a non-negative integer, got " + parsed);
        }
        return (int) Math.min(parsed, Integer.MAX_VALUE);
    }

    /** A JSON number with no fractional part, as a long saturated at the long range; anything else is a 400. */
    private static long bodyInteger(Object raw, String name) {
        if (raw instanceof java.math.BigInteger big) {
            return big.bitLength() < 64 ? big.longValue() : big.signum() < 0 ? Long.MIN_VALUE : Long.MAX_VALUE;
        }
        if (raw instanceof Integer || raw instanceof Long || raw instanceof Short || raw instanceof Byte) {
            return ((Number) raw).longValue();
        }
        if (raw instanceof Number n) {
            double d = n.doubleValue();
            if (!Double.isNaN(d) && !Double.isInfinite(d) && d == Math.rint(d)) {
                return (long) d;
            }
        }
        throw new IllegalArgumentException("field '" + name + "' must be an integer");
    }

    /**
     * nexus-pxp44: the {@code /all} title filter. Absent or blank is the empty
     * set (every row); an unknown or empty element is a 400.
     */
    public static java.util.Set<MemoryRepository.TitleKind> parseTitleKinds(String raw) {
        if (raw == null || raw.isBlank()) {
            return java.util.Set.of();
        }
        var kinds = java.util.EnumSet.noneOf(MemoryRepository.TitleKind.class);
        for (String part : raw.split(",", -1)) {
            kinds.add(MemoryRepository.TitleKind.fromWireName(part.trim()));
        }
        return kinds;
    }

    // Jackson configured to handle OffsetDateTime and include null fields in output (SQLite-parity: every column key always present, RDR-152 nexus-fjwxh).
    static final ObjectMapper MAPPER = new ObjectMapper()
            .registerModule(new JavaTimeModule())
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
            .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false)
            .setSerializationInclusion(JsonInclude.Include.ALWAYS);

    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {};

    /** RDR-207: {@code /{id}/restore}; a non-numeric id is a 400 from {@link #parseLong}. */
    private static final java.util.regex.Pattern RESTORE_ROUTE =
        java.util.regex.Pattern.compile("^/([^/]+)/restore$");

    private final MemoryRepository repo;
    /** The fidelity-preserving import writes (RDR-264 Step 1: moved out of {@link MemoryRepository}). */
    private final MemoryImports imports;
    /** RDR-253 Step 2: the ownership and generation checks of threads entries, and the T2 identity stamp. */
    private final IdentityFence fence;

    public MemoryHandler(MemoryRepository repo, MemoryImports imports, IdentityFence fence) {
        this.repo = repo;
        this.imports = imports;
        this.fence = fence;
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        String tenant = RequestContext.tenant();
        if (tenant == null) {
            HttpUtil.send(exchange, 500, "{\"error\":\"internal: tenant not set\"}");
            return;
        }

        // nexus-kp0xx, defense in depth layer 2: AuthFilter already refused a board-read bearer that is outside the
        // board-read surface; a handler reached some other way (a direct dispatch) refuses it the same way.
        if (dev.nexus.service.db.TokenStore.SCOPE_BOARD_READ.equals(RequestContext.scope())
                && !BoardReadGuard.admits(exchange.getRequestMethod(), exchange.getRequestURI())) {
            HttpUtil.send(exchange, 403, BoardReadGuard.REFUSAL_BODY);
            return;
        }

        String path = exchange.getRequestURI().getPath();
        // Strip prefix /v1/memory  → /put, /get, etc.
        String op = path.replaceFirst("^/v1/memory", "");

        String method = exchange.getRequestMethod().toUpperCase(Locale.ROOT);

        try {
            // RDR-207: /v1/memory/{id}/restore is the one path-parameter route
            // (the retired StagingHandler's /load/{name} was the precedent); every other route is
            // an exact-match case below.
            java.util.regex.Matcher restore = RESTORE_ROUTE.matcher(op);
            if (restore.matches()) {
                handleRestore(exchange, tenant, method, restore.group(1));
                return;
            }
            switch (op) {
                case "/put"            -> handlePut(exchange, tenant, method);
                case "/put_or_merge"   -> handlePutOrMerge(exchange, tenant, method);
                case "/get"            -> handleGet(exchange, tenant, method);
                case "/resolve"        -> handleResolve(exchange, tenant, method);
                case "/search"         -> handleSearch(exchange, tenant, method);
                case "/list"           -> handleList(exchange, tenant, method);
                case "/projects"       -> handleProjects(exchange, tenant, method);
                case "/search_glob"    -> handleSearchGlob(exchange, tenant, method);
                case "/search_by_tag"  -> handleSearchByTag(exchange, tenant, method);
                case "/all"            -> handleAll(exchange, tenant, method);
                case "/delete"         -> handleDelete(exchange, tenant, method);
                case "/expire"         -> handleExpire(exchange, tenant, method);
                case "/merge"          -> handleMerge(exchange, tenant, method);
                case "/flag_stale"     -> handleFlagStale(exchange, tenant, method);
                case "/import"         -> handleImport(exchange, tenant, method);
                case "/import_batch"   -> handleImportBatch(exchange, tenant, method);
                case "/reap"           -> handleReap(exchange, tenant, method);
                case "/quarantined"    -> handleQuarantined(exchange, tenant, method);
                case "/summaries"      -> handleSummaries(exchange, tenant, method);
                default -> HttpUtil.send(exchange, 404, "{\"error\":\"not found\"}");
            }
        } catch (dev.nexus.service.db.IdentityException e) {
            IdentityFence.refuse(exchange, e);
        } catch (IllegalArgumentException e) {
            log.debug("event=memory_bad_request tenant={} op={} error={}", tenant, op, e.getMessage());
            HttpUtil.send(exchange, 400, json(Map.of("error", e.getMessage())));
        } catch (IllegalStateException e) {
            // e.g. keepId not found in merge
            log.debug("event=memory_conflict tenant={} op={} error={}", tenant, op, e.getMessage());
            HttpUtil.send(exchange, 409, json(Map.of("error", e.getMessage())));
        } catch (Exception e) {
            // Shared typed-DB-error ladder: pool-exhaustion 503 + class-23 409
            // (nexus-h8rf6.2 / nexus-7e057) — see HttpUtil.sendTypedDbError.
            if (!HttpUtil.sendTypedDbError(exchange, e, log, "memory_handler",
                    "op=" + op + " tenant=" + tenant)) {
                log.error("event=memory_handler_error tenant={} op={}", tenant, op, e);
                HttpUtil.send(exchange, 500, json(Map.of("error", "internal server error")));
            }
        }
    }

    // ── Handlers ──────────────────────────────────────────────────────────────

    /**
     * POST /v1/memory/put
     * Request: {"project","title","content","tags","ttl","agent","session","replaces"(opt)}
     * Response 200: {"id": <long>}; with {@code replaces}:
     * {"id": <long>, "replaced_id": <long>, "replaced_title": <string>, "replaced_content": <string>}
     *
     * <p>RDR-238 (beads nexus-qo7ie.6, nexus-ov3zi): {@code replaces} is the exact title of a row in the
     * put's own tenant and project (never an id). The engine QUARANTINES that row in the same
     * transaction as the write and echoes its id, title and content. The row is not deleted: every read
     * hides it, {@code reap} and the rollup leave it (it has {@code ttl_days} NULL and
     * {@code rolled_up_at} NULL), and {@code POST /v1/memory/{id}/restore} with {@code replaced_id}
     * brings it back. Absent or JSON null means a plain put with the response shape above unchanged;
     * a present but blank {@code replaces} is 400.
     * Refused with nothing written or changed ({@link MemoryRepository#replaceMemory}): 409 for a
     * missing, quarantined or audit-record target (audit tag or audit-record title) or when a row
     * with the new title already exists, 400 when the target is the row being written.
     * The error names the target and the reason.
     */
    private void handlePut(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        String project = requireString(body, "project");
        String title   = requireString(body, "title");
        String content = requireString(body, "content");
        // tags must be "" when absent/null — never null in DB (Critical #2)
        String tags    = optStringOrEmpty(body, "tags");
        String session = optStringOrNull(body, "session");
        String agent   = optStringOrNull(body, "agent");
        Integer ttl    = requirePositiveOrNullTtl(optInt(body, "ttl"));

        // Absent or JSON null is a plain put. A key that is present but blank is a caller who believes
        // it is replacing something: answering 200 {id} would tell it so. Refuse (400), write nothing.
        if (body.get("replaces") != null && body.get("replaces").toString().isBlank()) {
            throw new IllegalArgumentException("replaces is blank (nothing written)");
        }
        String replaces = optStringOrNull(body, "replaces");
        fence.threadsWrite(ex, tenant, project, title, content, replaces);
        if (replaces != null) {
            var res = repo.replaceMemory(tenant, project, title, content, tags, session, agent, ttl, replaces);
            fence.stamp(tenant, res.id());
            Map<String, Object> resp = new LinkedHashMap<>();
            resp.put("id", res.id());
            resp.put("replaced_id", res.replacedId());
            resp.put("replaced_title", res.replacedTitle());
            resp.put("replaced_content", res.replacedContent());
            HttpUtil.send(ex, 200, json(resp));
            return;
        }

        long id = repo.upsert(tenant, project, title, content, tags, session, agent, ttl);
        fence.stamp(tenant, id);
        HttpUtil.send(ex, 200, json(Map.of("id", id)));
    }

    /**
     * POST /v1/memory/put_or_merge
     * Request: {"project","title","content","tags","ttl","agent","session","min_similarity"}
     * Response 200: {"id":<long>,"action":"inserted"|"merged"}
     *
     * <p>Server-side Jaccard scan + conditional merge or upsert in a single transaction.
     * Eliminates the TOCTOU window of the client-composed path
     * (get_all → merge_memories). See {@link MemoryRepository#putOrMerge}.
     */
    private void handlePutOrMerge(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        String project = requireString(body, "project");
        String title   = requireString(body, "title");
        // content may be empty string (no word-set → plain insert, no Jaccard scan,
        // no division-by-zero).  Use optStringOrEmpty so "" is accepted.
        String content = optStringOrEmpty(body, "content");
        String tags    = optStringOrEmpty(body, "tags");
        String session = optStringOrNull(body, "session");
        String agent   = optStringOrNull(body, "agent");
        Integer ttl    = requirePositiveOrNullTtl(optInt(body, "ttl"));
        double minSim  = optDouble(body, "min_similarity", 0.5);

        fence.threadsWrite(ex, tenant, project, title, content, null);
        long[] result = repo.putOrMerge(tenant, project, title, content, tags, session, agent, ttl, minSim);
        fence.stamp(tenant, result[0]);
        String action = result[1] == 1L ? "merged" : "inserted";
        HttpUtil.send(ex, 200, json(Map.of("id", result[0], "action", action)));
    }

    /**
     * RDR-271: the optional {@code chosen} query parameter of {@code /get} and {@code /resolve}. Absent or exactly
     * {@code false} is false, exactly {@code true} is true; any other value is a 400 and counts nothing.
     */
    private static boolean parseChosen(Map<String, String> params) {
        String v = params.get("chosen");
        if (v == null || "false".equals(v)) return false;
        if ("true".equals(v)) return true;
        throw new IllegalArgumentException("chosen must be true or false");
    }

    /**
     * GET /v1/memory/get?project=&title= or ?id=   (optional &chosen=true: also count a chosen read, RDR-271)
     * Response 200: {entry} or 404 {"error":"not found"}
     */
    private void handleGet(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        boolean chosen = parseChosen(params);

        Optional<MemoryRecord> row;
        if (params.containsKey("id")) {
            long id = parseLong(params.get("id"), "id");
            row = repo.findById(tenant, id, chosen);
        } else {
            String project = requireParam(params, "project");
            String title   = requireParam(params, "title");
            // nexus-kp0xx: a board-read credential is read-only, so its /get records no access (/all and /list never do).
            boolean track = !dev.nexus.service.db.TokenStore.SCOPE_BOARD_READ.equals(RequestContext.scope());
            row = repo.findByTitle(tenant, project, title, track, chosen);
        }

        if (row.isEmpty()) {
            HttpUtil.send(ex, 404, "{\"error\":\"not found\"}");
        } else {
            HttpUtil.send(ex, 200, json(recordToMap(row.get())));
        }
    }

    /**
     * GET /v1/memory/resolve?project=&title=   (optional &chosen=true: also count a chosen read, RDR-271)
     * Response 200: {"entry": {...} | null, "candidates": [...]}
     */
    private void handleResolve(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        String project = requireParam(params, "project");
        String title   = requireParam(params, "title");
        boolean chosen = parseChosen(params);

        var result = repo.resolveTitle(tenant, project, title, chosen);
        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("entry", result.entry() != null ? recordToMap(result.entry()) : null);
        resp.put("candidates", result.candidates().stream().map(this::recordToMap).toList());
        HttpUtil.send(ex, 200, json(resp));
    }

    /**
     * POST /v1/memory/search
     * Request: {"query","project"(opt),"access"(opt,"track"|"silent"),"limit"(opt),"offset"(opt)}
     * Response 200: [entries] without {@code limit}; {"rows":[entries],"matching_total":N} with it
     *
     * <p>The {@code access} field mirrors Python's {@code search(access="track"|"silent")}:
     * {@code "track"} (default) increments access_count on returned rows;
     * {@code "silent"} skips it (for internal consolidation scans).
     *
     * <p>RDR-209 Phase 0b: without {@code limit} every match is returned and stamped, as before (an older
     * client). With it the engine returns rows {@code [offset, offset+limit)} in the same order, stamps only
     * those, and reports how many rows matched in total, even for a page past the end (see
     * {@code MemorySearchPage}). {@code limit} below 1 or not an integer is a 400, above
     * {@link #LIST_LIMIT_CEILING} is clamped; {@code offset} (default 0, negative is a 400) is read only with
     * {@code limit}.
     */
    private void handleSearch(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        String query   = requireString(body, "query");
        String project = optStringOrNull(body, "project");
        String access  = optStringOrNull(body, "access");
        boolean trackAccess = !"silent".equals(access);
        Integer limit = parseBodyLimit(body.get("limit"));
        int offset = limit == null ? 0 : parseBodyOffset(body.get("offset"));

        try {
            if (limit == null) {
                var rows = repo.search(tenant, query, project, trackAccess);
                HttpUtil.send(ex, 200, json(rows.stream().map(this::recordToMap).toList()));
                return;
            }
            var page = repo.searchPage(tenant, query, project, trackAccess, limit, offset);
            Map<String, Object> resp = new LinkedHashMap<>();
            resp.put("rows", page.rows().stream().map(this::recordToMap).toList());
            resp.put("matching_total", page.matchingTotal());
            HttpUtil.send(ex, 200, json(resp));
        } catch (MemoryRepository.DegenerateQueryException e) {
            sendDegenerateQueryError(ex, tenant, e);
        }
    }

    /**
     * GET /v1/memory/list?project=&agent=  (both optional)
     * Response 200: [summary entries]
     */
    private void handleList(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        String project = params.get("project");
        String agent   = params.get("agent");
        Integer limit = parseListLimit(params.get("limit"));

        var rows = repo.listEntries(tenant, project, agent, limit);
        // A bounded read also reports how many rows match in total, on each
        // row (the response stays a list, so an older client ignores the
        // key); the prefix scan prints "N more" from it.
        Integer matchingTotal = limit == null ? null : repo.countEntries(tenant, project, agent);
        // Mirror Python list_entries: summary view (id, project, title, agent, timestamp)
        var summaries = rows.stream().map(r -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("id", r.getId());
            m.put("project", r.getProject());
            m.put("title", r.getTitle());
            m.put("agent", r.getAgent());
            if (matchingTotal != null) {
                m.put("matching_total", matchingTotal);
            }
            // Use same UTC second-precision format as recordToMap
            m.put("timestamp", r.getTimestamp() != null
                ? MemoryRepository.UTC_SECOND.format(r.getTimestamp().withOffsetSameInstant(ZoneOffset.UTC))
                : null);
            return m;
        }).toList();
        HttpUtil.send(ex, 200, json(summaries));
    }

    /**
     * GET /v1/memory/projects?prefix=
     * Response 200: [{"project":"...","last_updated":"..."}]
     */
    private void handleProjects(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        String prefix = params.getOrDefault("prefix", "");

        var rows = repo.getProjectsWithPrefix(tenant, prefix);
        var result = rows.stream().map(pair -> {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("project", pair[0] != null ? pair[0] : "");
            // pair[1] is already formatted by getProjectsWithPrefix via UTC_SECOND
            m.put("last_updated", pair[1] != null ? pair[1] : "");
            return m;
        }).toList();
        HttpUtil.send(ex, 200, json(result));
    }

    /**
     * POST /v1/memory/search_glob
     * Request: {"query","project_glob"}
     * Response 200: [entries]
     */
    private void handleSearchGlob(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        String query       = requireString(body, "query");
        String projectGlob = requireString(body, "project_glob");

        try {
            var rows = repo.searchGlob(tenant, query, projectGlob);
            HttpUtil.send(ex, 200, json(rows.stream().map(this::recordToMap).toList()));
        } catch (MemoryRepository.DegenerateQueryException e) {
            sendDegenerateQueryError(ex, tenant, e);
        }
    }

    /**
     * POST /v1/memory/search_by_tag
     * Request: {"query","tag"}
     * Response 200: [entries]
     */
    private void handleSearchByTag(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        String query = requireString(body, "query");
        String tag   = requireString(body, "tag");

        try {
            var rows = repo.searchByTag(tenant, query, tag);
            HttpUtil.send(ex, 200, json(rows.stream().map(this::recordToMap).toList()));
        } catch (MemoryRepository.DegenerateQueryException e) {
            sendDegenerateQueryError(ex, tenant, e);
        }
    }

    /**
     * nexus-senub critic follow-up: shared responder for
     * {@link MemoryRepository.DegenerateQueryException} across all three FTS
     * search routes — one owner, matching {@code ftsQuery}'s one-owner shape
     * on the repository side. Emits {@code "code":"no_searchable_terms"} so
     * the client can discriminate this 400 from {@link #requireString}'s
     * generic missing/blank-field 400 (same {@code {"error": ...}} shape
     * otherwise) — same house convention as {@code CatalogHandler}'s
     * {@code "dangling_endpoint"} code (nexus-9ssih).
     */
    private void sendDegenerateQueryError(
            HttpExchange ex, String tenant, MemoryRepository.DegenerateQueryException e) throws IOException {
        log.debug("event=memory_degenerate_query tenant={} error={}", tenant, e.getMessage());
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("error", e.getMessage());
        payload.put("code", "no_searchable_terms");
        HttpUtil.send(ex, 400, json(payload));
    }

    /**
     * GET /v1/memory/all?project=&title_kinds=  (title_kinds optional)
     * Response 200: [full entries]
     *
     * <p>nexus-pxp44: {@code title_kinds} is a comma-separated list of named
     * title shapes ({@code rdr_status}, {@code gate_latest}); the response holds
     * only rows whose title is any of them. Absent or blank is every row, byte
     * for byte the old answer; an unknown kind is a 400, so a typo cannot
     * silently widen the read.
     */
    private void handleAll(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        String project = requireParam(params, "project");

        var rows = repo.getAll(tenant, project, parseTitleKinds(params.get("title_kinds")));
        HttpUtil.send(ex, 200, json(rows.stream().map(this::recordToMap).toList()));
    }

    /**
     * DELETE /v1/memory/delete?project=&title= or ?id=
     * Response 200: {"deleted": true|false}
     */
    private void handleDelete(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "DELETE");
        Map<String, String> params = queryParams(ex.getRequestURI());

        boolean deleted;
        if (params.containsKey("id")) {
            long id = parseLong(params.get("id"), "id");
            fence.threadsRows(ex, tenant, List.of(id), null, null);
            deleted = repo.deleteById(tenant, id);
        } else {
            String project = requireParam(params, "project");
            String title   = requireParam(params, "title");
            fence.threadsWrite(ex, tenant, project, title, null, null);
            deleted = repo.delete(tenant, project, title);
        }
        HttpUtil.send(ex, 200, json(Map.of("deleted", deleted)));
    }

    /**
     * POST /v1/memory/expire  (body can be empty {})
     * Response 200: {"deleted_ids": [], "quarantined_ids": [<long>, ...]}
     *
     * <p>RDR-207: expiry quarantines instead of deleting. {@code deleted_ids} is
     * always empty from this engine on and is KEPT so an old client, which reads
     * only that key, keeps parsing a valid shape; {@code quarantined_ids} is the
     * additive addition.
     */
    private void handleExpire(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        var result = repo.expire(tenant);
        HttpUtil.send(ex, 200, json(Map.of(
            "deleted_ids", result.deletedIds(),
            "quarantined_ids", result.quarantinedIds())));
    }

    /**
     * POST /v1/memory/reap  (body can be empty {})
     * Response 200: {"deleted_ids": [<long>, ...]} — the rows that were BOTH
     * quarantined and rolled up (RDR-207). Here {@code deleted_ids} carries its
     * natural meaning; it is the EXPIRE response's {@code deleted_ids} that is
     * permanently empty (plan record A2).
     */
    private void handleReap(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        HttpUtil.send(ex, 200, json(Map.of("deleted_ids", repo.reap(tenant))));
    }

    /**
     * POST /v1/memory/{id}/restore  (body ignored)
     * Response 200: {"restored": true|false} — false when no quarantined row with
     * that id is visible to the tenant (same shape as /delete's {"deleted": bool}).
     */
    private void handleRestore(HttpExchange ex, String tenant, String method, String rawId)
            throws IOException {
        requireMethod(ex, method, "POST");
        long id = parseLong(rawId, "id");
        fence.threadsRows(ex, tenant, List.of(id), null, null);
        HttpUtil.send(ex, 200, json(Map.of("restored", repo.restore(tenant, id))));
    }

    /**
     * GET /v1/memory/quarantined?project=  (project OPTIONAL; absent = whole tenant)
     * Response 200: [full record shape (as /get) + "quarantined_at" + "rolled_up_at"]
     *
     * <p>The FULL record shape, not /list's summary view: Phase 3's rollup reads
     * content, title and timestamp from here because every other read path hides
     * quarantined rows, and the client filters on {@code rolled_up_at} (plan
     * record A3). The two stamps are added beside {@link #recordToMap} rather than
     * inside it, so no other read route's key set changes.
     */
    private void handleQuarantined(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        var rows = repo.listQuarantined(tenant, params.get("project"));
        HttpUtil.send(ex, 200, json(rows.stream().map(r -> {
            Map<String, Object> m = recordToMap(r);
            m.put("quarantined_at", utcSecond(r.getQuarantinedAt()));
            m.put("rolled_up_at", utcSecond(r.getRolledUpAt()));
            return m;
        }).toList()));
    }

    /**
     * GET  /v1/memory/summaries?project=  (project OPTIONAL; absent = whole tenant)
     *      Response 200: [{"id","project","content","source_ids","produced_at","model","produced_by"}]
     * POST /v1/memory/summaries
     *      Request: {"project": "...", "content": "...", "source_ids": [<long>,...],
     *                "model": "...", "produced_by": "..." (optional)}
     *      Response 200: {"id": <long>}; 400 on an empty source list or blank
     *      content/model; 409 when a source id is not a row of that project
     *      (nothing written — MemoryRepository.UnknownSourceIdException, with
     *      "code":"unknown_source_id" so a client can tell it from other 409s); 409 with
     *      "code":"replaced_source_id" when a source id is a row a replace quarantined
     *      (nexus-ov3zi: never summarized, so never reaped).
     */
    private void handleSummaries(HttpExchange ex, String tenant, String method) throws IOException {
        switch (method) {
            case "GET" -> {
                Map<String, String> params = queryParams(ex.getRequestURI());
                var rows = repo.listSummaries(tenant, params.get("project"));
                HttpUtil.send(ex, 200, json(rows.stream().map(this::summaryToMap).toList()));
            }
            case "POST" -> {
                Map<String, Object> body = readBody(ex);
                String project = requireString(body, "project");
                String content = requireString(body, "content");
                List<Long> sourceIds = requireLongList(body, "source_ids");
                String model = requireString(body, "model");
                String producedBy = optStringOrNull(body, "produced_by");
                fence.threadsRows(ex, tenant, sourceIds, null, null);
                try {
                    long id = repo.insertSummary(tenant, project, content, sourceIds, model, producedBy);
                    HttpUtil.send(ex, 200, json(Map.of("id", id)));
                } catch (MemoryRepository.UnknownSourceIdException e) {
                    log.debug("event=memory_summary_refused tenant={} project={} error={}",
                              tenant, project, e.getMessage());
                    HttpUtil.send(ex, 409, json(Map.of(
                        "error", e.getMessage(), "code", "unknown_source_id")));
                } catch (MemoryRepository.ReplacedSourceIdException e) {
                    log.debug("event=memory_summary_refused tenant={} project={} error={}",
                              tenant, project, e.getMessage());
                    HttpUtil.send(ex, 409, json(Map.of(
                        "error", e.getMessage(), "code", "replaced_source_id")));
                }
            }
            default -> {
                HttpUtil.send(ex, 405, "{\"error\":\"method not allowed\"}");
                throw new SkipHandlerException();
            }
        }
    }

    /**
     * POST /v1/memory/merge
     * Request: {"keep_id": <long>, "delete_ids": [<long>,...], "merged_content": "..."}
     * Response 204 (no content) on success; 409 if keepId not found; 400 if keepId in deleteIds.
     */
    private void handleMerge(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        long keepId = requireLong(body, "keep_id");
        List<Long> deleteIds = requireLongList(body, "delete_ids");
        String mergedContent = requireString(body, "merged_content");

        List<Long> involved = new ArrayList<>(deleteIds);
        involved.add(keepId);
        fence.threadsRows(ex, tenant, involved, keepId, mergedContent);
        repo.mergeMemories(tenant, keepId, deleteIds, mergedContent);
        fence.stamp(tenant, keepId);
        // 204 No Content
        ex.sendResponseHeaders(204, -1);
        ex.getResponseBody().close();
    }

    /**
     * GET /v1/memory/flag_stale?project=&idle_days=
     * Response 200: [entries]
     */
    private void handleFlagStale(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "GET");
        Map<String, String> params = queryParams(ex.getRequestURI());
        String project  = requireParam(params, "project");
        int idleDays = 30;
        if (params.containsKey("idle_days")) {
            idleDays = parseInt(params.get("idle_days"), "idle_days");
        }

        var rows = repo.flagStaleMemories(tenant, project, idleDays);
        HttpUtil.send(ex, 200, json(rows.stream().map(this::recordToMap).toList()));
    }

    /**
     * POST /v1/memory/import
     *
     * <p>Fidelity-preserving ETL import endpoint (bead nexus-gmiaf.8, RDR-152 P1.8).
     * Accepts the source row's {@code timestamp}, {@code access_count}, and
     * {@code last_accessed} and writes them verbatim via
     * {@link MemoryImports#importRow}, so migration does NOT reset these to
     * {@code now()} / {@code 0} / {@code null} as the normal {@code /put} path does.
     *
     * <p>ON CONFLICT (tenant_id, project, title) DO UPDATE propagates EXCLUDED.*
     * for ALL fields, so re-running the ETL is idempotent and content changes in
     * the source are applied on the next run.
     *
     * <p>Fields:
     * <pre>
     *   project      String (required)
     *   title        String (required)
     *   content      String (required)
     *   timestamp    String ISO-8601 UTC (required, e.g. "2026-05-15T08:30:00Z")
     *   tags         String (optional, default "")
     *   session      String (optional)
     *   agent        String (optional)
     *   ttl          Integer (optional)
     *   access_count Integer (optional, default 0)
     *   last_accessed String ISO-8601 UTC or null/absent (optional, null means never accessed)
     *   chosen_count Integer, 0 or more (optional, RDR-271). Present: it and chosen_at are written verbatim on insert
     *                and on conflict. Absent: a new row stores 0 and NULL and a conflict keeps the stored pair.
     *                null, a fraction, a negative or an out-of-int-range value is a 400
     *   chosen_at    String ISO-8601 UTC or null/"" for NULL (optional); only with chosen_count, else a 400
     * </pre>
     *
     * <p>Response 200: {"id": <long>}
     */
    private void handleImport(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        MemoryImports.ImportRow r = parseImportRow(readBody(ex));
        fence.threadsWrite(ex, tenant, r.project(), r.title(), r.content(), null);
        long id = imports.importRow(tenant, r.project(), r.title(), r.content(), r.tags(),
                                    r.session(), r.agent(), r.ttlDays(), r.timestamp(),
                                    r.accessCount(), r.lastAccessed(), r.chosenCount(), r.chosenAt());
        fence.stamp(tenant, id);
        HttpUtil.send(ex, 200, json(Map.of("id", id)));
    }

    /**
     * POST /v1/memory/import_batch — RDR-176 P3 (Gap 1, bead nexus-t9rmg.18).
     *
     * <p>Body: {@code {"rows": [ {<same fields as /import>}, … ]}}. The whole
     * batch lands in ONE multi-row INSERT under ONE tenant transaction (GUC set
     * once), via {@link MemoryImports#importBatch}. Per-row parse/validation
     * is identical to {@code /import}; a malformed row (missing field, bad
     * timestamp shape) fails the whole batch with a 400 BEFORE any row reaches
     * the repository (the client re-batches ≤ the per-write quota) — that part
     * is unchanged.
     *
     * <p>{@code ttl<=0} rows are handled DIFFERENTLY (nexus-tk070.p6a fix-pass,
     * substantive-critic SIGNIFICANT finding, 2026-08-20): they are SKIPPED,
     * loudly and counted, never sent to the repository and never coerced.
     * Before this fix, a single legacy {@code ttl=0} row deep inside the
     * batch's one multi-row INSERT tripped {@code memory_ttl_days_positive_chk}
     * (memory-003-ttl-days.xml) and Postgres rolled back the ENTIRE statement —
     * every other row in the batch, valid or not, was lost with it. A memory
     * row with {@code ttl=0} was ALREADY scheduled for deletion by the next
     * {@code expire()} sweep (see {@link #requirePositiveOrNullTtl}'s javadoc)
     * — the exact disposition {@code memory-003-ttl-days.xml}'s own counted
     * DELETE applies at migration time — so skipping it here is CONSISTENT
     * with what the migration itself does to such rows, not a new policy.
     * Coercing it to NULL instead would be semantics-CHANGING: NULL means
     * permanent, {@code ttl=0} meant "already dead"; conflating the two would
     * resurrect data the source considered expired. Response 200:
     * {@code {"imported": <int>, "skipped_ttl_zero": <int>}} — {@code imported}
     * is the count ACTUALLY inserted (post-filter), not merely submitted.
     */
    private void handleImportBatch(HttpExchange ex, String tenant, String method) throws IOException {
        requireMethod(ex, method, "POST");
        Map<String, Object> body = readBody(ex);
        Object rowsObj = body.get("rows");
        if (!(rowsObj instanceof List<?> rawRows)) {
            throw new IllegalArgumentException("field 'rows' must be a JSON array");
        }
        List<MemoryImports.ImportRow> rows = new ArrayList<>(rawRows.size());
        for (Object o : rawRows) {
            if (!(o instanceof Map<?, ?> rm)) {
                throw new IllegalArgumentException("each element of 'rows' must be an object");
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> row = (Map<String, Object>) rm;
            rows.add(parseImportRow(row));
        }

        List<MemoryImports.ImportRow> valid = new ArrayList<>(rows.size());
        List<String> skipped = new ArrayList<>();
        Set<List<String>> seen = new HashSet<>();
        for (MemoryImports.ImportRow r : rows) {
            Integer ttl = r.ttlDays();
            if (ttl != null && ttl <= 0) {
                skipped.add(r.project() + "/" + r.title());
            } else {
                // RDR-271: a batch is written as one statement per kind of row (with and without the chosen pair), so a
                // title named twice would land by group order, not request order. Refused before any write.
                if (!seen.add(List.of(r.project(), r.title()))) {
                    throw new IllegalArgumentException(
                        "import_batch names " + r.project() + "/" + r.title() + " more than once");
                }
                valid.add(r);
            }
        }
        if (!skipped.isEmpty()) {
            log.warn("event=memory_import_batch_skipped_ttl_zero tenant={} count={} rows={}",
                tenant, skipped.size(), skipped);
        }

        fence.threadsBatch(ex, tenant, valid.stream()
            .map(r -> new IdentityFence.Entry(r.project(), r.title(), r.content())).toList());
        int imported = imports.importBatch(tenant, valid);
        HttpUtil.send(ex, 200, json(Map.of(
            "imported", imported,
            "skipped_ttl_zero", skipped.size())));
    }

    /**
     * Reject a caller-supplied {@code ttl <= 0} with a loud 400 — retired the
     * silent-coercion-to-NULL behaviour this method replaces (nexus-cg13x's
     * {@code coercePermanentTtl}, RDR-194 D5 / A13, bead nexus-tk070.p6a).
     *
     * <p>{@code ttl = 0} does NOT mean permanent. {@code MemoryRepository.expire()}
     * filters on {@code WHERE ttl_days IS NOT NULL} and computes
     * {@code effective_ttl = ttl_days * (1 + log(access_count + 1))}, so a ttl
     * of 0 yields an effective TTL of 0 and the row is deleted by the very next
     * sweep. Permanent is NULL — the only value that filter excludes. Negative
     * values are equally nonsensical and rejected the same way; the
     * {@code nexus.memory.ttl_days} CHECK (ttl_days IS NULL OR ttl_days > 0)
     * added by {@code memory-003-ttl-days.xml} enforces the identical bound at
     * the DB layer, independent of this method — the two layers are TESTED
     * SEPARATELY (see {@code MemoryHandlerTest}'s boundary-400 tests and
     * {@code MemoryRepositoryTest}'s CHECK-layer test, which calls
     * {@link dev.nexus.service.db.MemoryRepository#upsert} directly, bypassing
     * this method entirely, to prove the CHECK holds on its own).
     *
     * <p>{@code coercePermanentTtl} silently rewrote {@code ttl<=0} to NULL —
     * A13 (RDR-194) rejects keeping that coercion behind the new CHECK: "a
     * correctness contract enforced by one client is not enforced." Retiring
     * the MCP-layer shim ({@code src/nexus/mcp/core.py}'s
     * {@code ttl=ttl if ttl > 0 else None}) is the client half of this same
     * change (same bead, same commit) — this method is why deleting that shim
     * is safe: every direct {@code POST /v1/memory/put} (and
     * {@code /put_or_merge}) caller now gets the SAME loud rejection MCP used
     * to paper over silently, instead of inheriting the "surprise vanishes on
     * the next sweep" footgun that repeatedly destroyed
     * {@code nexus/deployed-engine-version} (each write returning 200 with a
     * row id, each immediate read-back passing, the row gone once a sweep
     * ran).
     *
     * <p>Deliberately NOT applied to {@link #parseImportRow} itself: the ETL
     * legs still carry source values verbatim (unchanged scope from the
     * coercion this replaces) — {@code parseImportRow} does not reject or
     * rewrite {@code ttl}. What happens to a {@code ttl<=0} row downstream
     * differs by endpoint: {@code /import} (single row) sends it straight to
     * the repository, where it hits the CHECK constraint at INSERT time and
     * surfaces as a 409 via the shared class-23 typed-DB-error ladder
     * ({@link HttpUtil#sendTypedDbError}) — scoped to that one row, no
     * collateral damage. {@code /import_batch} instead SKIPS such rows before
     * they ever reach the repository (see {@link #handleImportBatch}'s own
     * javadoc) — a batch's one multi-row INSERT would otherwise roll back
     * EVERY row, valid or not, on a single CHECK violation (nexus-tk070.p6a
     * fix-pass, substantive-critic SIGNIFICANT finding). Also NOT applied to
     * {@code PlanHandler.handleSave}: plans
     * never had this coercion bug in the first place (verified — omitting
     * {@code ttl} already passed NULL end to end), so no new boundary
     * validation was added there; see {@code plans-003-ttl-days.xml}'s header
     * for that scope decision.
     */
    private static Integer requirePositiveOrNullTtl(Integer ttl) {
        if (ttl != null && ttl <= 0) {
            throw new IllegalArgumentException(
                "ttl=" + ttl + " is invalid: omit the field or pass null for a "
                + "permanent entry — ttl must be a positive integer number of "
                + "days (0 does NOT mean permanent; NULL does)");
        }
        return ttl;
    }

    /**
     * An import integer field: a JSON number or a numeric string that is a whole number within int range.
     * A decimal fraction, a value outside int range, null or any other type is a 400, never a wrap or truncation.
     */
    private static int importInt(Object v, String field) {
        try {
            if (v instanceof Number n) return new java.math.BigDecimal(n.toString()).intValueExact();
            if (v instanceof String str) return Integer.parseInt(str);
        } catch (ArithmeticException | NumberFormatException e) {
            // falls through to the one message below
        }
        throw new IllegalArgumentException("field '" + field + "' must be an integer within int range");
    }

    /** Parse + validate one import row (shared by /import and /import_batch). */
    private MemoryImports.ImportRow parseImportRow(Map<String, Object> body) {
        String project  = requireString(body, "project");
        String title    = requireString(body, "title");
        String content  = requireString(body, "content");
        String tags     = optStringOrEmpty(body, "tags");
        String session  = optStringOrNull(body, "session");
        String agent    = optStringOrNull(body, "agent");
        Integer ttl     = optInt(body, "ttl");

        String tsRaw = requireString(body, "timestamp");
        OffsetDateTime timestamp;
        try {
            timestamp = OffsetDateTime.parse(tsRaw).withOffsetSameInstant(ZoneOffset.UTC);
        } catch (Exception e) {
            throw new IllegalArgumentException("field 'timestamp' must be ISO-8601 UTC, got: " + tsRaw);
        }

        int accessCount = body.get("access_count") != null ? importInt(body.get("access_count"), "access_count") : 0;

        OffsetDateTime lastAccessed = null;
        String laRaw = optStringOrNull(body, "last_accessed");
        if (laRaw != null && !laRaw.isBlank()) {
            try {
                lastAccessed = OffsetDateTime.parse(laRaw).withOffsetSameInstant(ZoneOffset.UTC);
            } catch (Exception e) {
                throw new IllegalArgumentException("field 'last_accessed' must be ISO-8601 UTC or null, got: " + laRaw);
            }
        }

        // RDR-271: a row carries the chosen pair when it has a chosen_count key; without the key a conflict keeps
        // the stored pair. chosen_at alone is a 400: there is no count to pair it with.
        Integer chosenCount = null;
        OffsetDateTime chosenAt = null;
        if (body.containsKey("chosen_count")) {
            chosenCount = importInt(body.get("chosen_count"), "chosen_count");
            if (chosenCount < 0) {
                throw new IllegalArgumentException("field 'chosen_count' must not be negative");
            }
            String caRaw = optStringOrNull(body, "chosen_at");
            if (caRaw != null && !caRaw.isBlank()) {
                try {
                    chosenAt = OffsetDateTime.parse(caRaw).withOffsetSameInstant(ZoneOffset.UTC);
                } catch (Exception e) {
                    throw new IllegalArgumentException("field 'chosen_at' must be ISO-8601 UTC or null, got: " + caRaw);
                }
            }
        } else if (body.containsKey("chosen_at")) {
            throw new IllegalArgumentException("field 'chosen_at' needs 'chosen_count'");
        }

        return new MemoryImports.ImportRow(project, title, content, tags, session,
                                              agent, ttl, timestamp, accessCount, lastAccessed,
                                              chosenCount, chosenAt);
    }

    // ── Serialization helpers ─────────────────────────────────────────────────

    /**
     * Convert a MemoryRecord to a Map for JSON serialization.
     *
     * <p>Invariants matching Python MemoryStore (dict(zip(_COLUMNS, row))):
     * <ul>
     *   <li>{@code tags} is ALWAYS a non-null string (empty string when the DB column
     *       is NULL). Python callers do {@code entry["tags"]} without a default —
     *       a missing key would cause KeyError.</li>
     *   <li>{@code timestamp} and {@code last_accessed} are emitted in
     *       UTC second-precision format {@code yyyy-MM-dd'T'HH:mm:ss'Z'} to match
     *       Python's {@code datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}.
     *       String compares and the .9 parity harness rely on this format being
     *       identical on both sides of the seam.</li>
     *   <li>{@code last_accessed} is serialized as an empty string (not null/omitted)
     *       when the column is NULL, matching SQLite MemoryStore's
     *       {@code last_accessed TEXT DEFAULT ''} column default.</li>
     * </ul>
     */
    private Map<String, Object> recordToMap(MemoryRecord r) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", r.getId());
        m.put("project", r.getProject());
        m.put("title", r.getTitle());
        m.put("session", r.getSession());
        m.put("agent", r.getAgent());
        m.put("content", r.getContent());
        // tags MUST be present as "" when the DB column is NULL (Critical #2)
        m.put("tags", r.getTags() != null ? r.getTags() : "");
        // Timestamp: UTC second-precision format matching Python strftime("%Y-%m-%dT%H:%M:%SZ")
        m.put("timestamp", r.getTimestamp() != null
            ? MemoryRepository.UTC_SECOND.format(r.getTimestamp().withOffsetSameInstant(ZoneOffset.UTC))
            : null);
        // nexus-tk070.p6a: wire field name stays "ttl" (D0.8, unchanged) even
        // though the column/jOOQ getter is now ttl_days (RDR-194 D5 rename).
        m.put("ttl", r.getTtlDays());
        m.put("access_count", r.getAccessCount());
        // last_accessed: empty string when null (SQLite default is '' not NULL)
        m.put("last_accessed", r.getLastAccessed() != null
            ? MemoryRepository.UTC_SECOND.format(r.getLastAccessed().withOffsetSameInstant(ZoneOffset.UTC))
            : "");
        // RDR-271: the chosen-read counter and its latest time, "" when NULL, on every full-row route.
        m.put("chosen_count", r.getChosenCount());
        m.put("chosen_at", r.getChosenAt() != null
            ? MemoryRepository.UTC_SECOND.format(r.getChosenAt().withOffsetSameInstant(ZoneOffset.UTC))
            : "");
        return m;
    }

    /** RDR-207: one summary row on the wire. source_ids is provenance, never a live reference. */
    private Map<String, Object> summaryToMap(MemorySummariesRecord r) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", r.getId());
        m.put("project", r.getProject());
        m.put("content", r.getContent());
        m.put("source_ids", r.getSourceIds() != null ? Arrays.asList(r.getSourceIds()) : List.of());
        m.put("produced_at", utcSecond(r.getProducedAt()));
        m.put("model", r.getModel());
        m.put("produced_by", r.getProducedBy());
        return m;
    }

    /** The same UTC second-precision rendering recordToMap uses for timestamp; null stays null. */
    private static String utcSecond(OffsetDateTime t) {
        return t != null
            ? MemoryRepository.UTC_SECOND.format(t.withOffsetSameInstant(ZoneOffset.UTC))
            : null;
    }

    private String json(Object obj) {
        try {
            return MAPPER.writeValueAsString(obj);
        } catch (Exception e) {
            log.error("event=json_serialize_error", e);
            return "{\"error\":\"serialization failed\"}";
        }
    }

    // ── Request parsing helpers ───────────────────────────────────────────────

    private Map<String, Object> readBody(HttpExchange ex) throws IOException {
        try (InputStream is = ex.getRequestBody()) {
            byte[] bytes = is.readAllBytes();
            if (bytes.length == 0) {
                return Map.of();
            }
            return MAPPER.readValue(bytes, MAP_TYPE);
        }
    }

    private String requireString(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null || val.toString().isBlank()) {
            throw new IllegalArgumentException("missing required field: " + key);
        }
        return val.toString();
    }

    /**
     * Returns the string value for {@code key}, or {@code null} if absent/blank.
     * Used for optional nullable fields (agent, session, project filter).
     */
    private String optStringOrNull(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        String s = val.toString();
        return s.isBlank() ? null : s;
    }

    /**
     * Returns the string value for {@code key}, or {@code ""} if absent/null/blank.
     * Used for {@code tags}: Python MemoryStore always stores tags as "" (never null)
     * and callers do {@code entry["tags"]} without a default.
     */
    private String optStringOrEmpty(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return "";
        String s = val.toString();
        return s;  // preserve empty string as-is; caller decides if blank is meaningful
    }

    /** @deprecated use {@link #optStringOrNull} or {@link #optStringOrEmpty} */
    @Deprecated
    private String optString(Map<String, Object> body, String key) {
        return optStringOrNull(body, key);
    }

    private Integer optInt(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) return null;
        if (val instanceof Number n) return n.intValue();
        try { return Integer.parseInt(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be an integer");
        }
    }

    private double optDouble(Map<String, Object> body, String key, double defaultValue) {
        Object val = body.get(key);
        if (val == null) return defaultValue;
        if (val instanceof Number n) return n.doubleValue();
        try { return Double.parseDouble(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be a number");
        }
    }

    private long requireLong(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) throw new IllegalArgumentException("missing required field: " + key);
        if (val instanceof Number n) return n.longValue();
        try { return Long.parseLong(val.toString()); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("field '" + key + "' must be a long integer");
        }
    }

    @SuppressWarnings("unchecked")
    private List<Long> requireLongList(Map<String, Object> body, String key) {
        Object val = body.get(key);
        if (val == null) throw new IllegalArgumentException("missing required field: " + key);
        if (val instanceof List<?> list) {
            List<Long> result = new ArrayList<>();
            for (Object item : list) {
                if (item instanceof Number n) result.add(n.longValue());
                else {
                    try { result.add(Long.parseLong(item.toString())); }
                    catch (NumberFormatException e) {
                        throw new IllegalArgumentException("field '" + key + "' must be a list of longs");
                    }
                }
            }
            return result;
        }
        throw new IllegalArgumentException("field '" + key + "' must be an array");
    }

    private void requireMethod(HttpExchange ex, String actual, String expected) throws IOException {
        if (!expected.equalsIgnoreCase(actual)) {
            HttpUtil.send(ex, 405, "{\"error\":\"method not allowed\"}");
            throw new SkipHandlerException();
        }
    }

    private static Map<String, String> queryParams(URI uri) {
        Map<String, String> params = new LinkedHashMap<>();
        String query = uri.getRawQuery();
        if (query == null || query.isBlank()) return params;
        for (String pair : query.split("&")) {
            int eq = pair.indexOf('=');
            if (eq < 0) {
                params.put(decode(pair), "");
            } else {
                params.put(decode(pair.substring(0, eq)), decode(pair.substring(eq + 1)));
            }
        }
        return params;
    }

    private static String decode(String s) {
        return java.net.URLDecoder.decode(s, StandardCharsets.UTF_8);
    }

    /**
     * Returns the non-blank value for {@code key}, rejecting absent OR blank.
     *
     * <p>Audit note (nexus-c9k22 / sibling of D1 nexus-82ihm): blank-rejection
     * is correct for every {@code requireParam("project")} site here
     * (get/resolve/all/delete/flag_stale). Unlike {@link PlanHandler}, T2
     * memory has <em>no</em> empty-project-as-global-scope sentinel — a memory
     * entry's project is always a real namespace. So do NOT relax this to a
     * presence-only check the way PlanHandler had to (its blank project is the
     * valid global-scope sentinel). If a blank-valid query param is ever added
     * to this handler, introduce a separate presence-only
     * {@code requireParamKey} variant rather than loosening {@code requireParam}.
     */
    private static String requireParam(Map<String, String> params, String key) {
        String v = params.get(key);
        if (v == null || v.isBlank()) {
            throw new IllegalArgumentException("missing required query param: " + key);
        }
        return v;
    }

    private static long parseLong(String value, String name) {
        try { return Long.parseLong(value); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("query param '" + name + "' must be a long integer");
        }
    }

    private static int parseInt(String value, String name) {
        try { return Integer.parseInt(value); }
        catch (NumberFormatException e) {
            throw new IllegalArgumentException("query param '" + name + "' must be an integer");
        }
    }

    /**
     * Sentinel exception: method check already sent the 405 response; caller must return.
     */
    private static final class SkipHandlerException extends RuntimeException {
        SkipHandlerException() { super(null, null, true, false); }
    }
}
