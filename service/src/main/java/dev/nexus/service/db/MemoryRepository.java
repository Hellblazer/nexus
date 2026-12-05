package dev.nexus.service.db;

import dev.nexus.service.jooq.nexus.tables.Memory;
import dev.nexus.service.jooq.nexus.tables.records.MemoryRecord;
import dev.nexus.service.jooq.nexus.tables.records.MemorySummariesRecord;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Result;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.Set;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static dev.nexus.service.jooq.nexus.Tables.MEMORY_SUMMARIES;
import static org.jooq.impl.DSL.*;

/**
 * RDR-152 bead nexus-gmiaf.6/.7 — jOOQ-based memory entry repository.
 *
 * <p>All methods are called within a {@link TenantScope#withTenant} transaction, which:
 * <ol>
 *   <li>stamps the {@code nexus.tenant} GUC on the connection, and</li>
 *   <li>commits on return (or rolls back on exception).</li>
 * </ol>
 *
 * <p>RLS: the {@code tenant_isolation} Postgres policy enforces
 * {@code tenant_id = current_setting('nexus.tenant', true)} on every row access.
 * Callers that pass the wrong tenant see zero rows (not an error), exactly as intended.
 *
 * <p>The generated {@link Memory} table class and {@link MemoryRecord} are the sole
 * references to table/column names. No string-literal SQL for column names is used here.
 *
 * <p>Usage:
 * <pre>{@code
 *   MemoryRepository repo = new MemoryRepository(tenantScope);
 *
 *   // insert
 *   long id = repo.upsert("my-tenant", "my-project", "my-title", "content", null, null, 30);
 *
 *   // query
 *   List<MemoryRecord> rows = repo.findByProject("my-tenant", "my-project");
 * }</pre>
 */
public final class MemoryRepository {

    private static final Logger log = LoggerFactory.getLogger(MemoryRepository.class);

    /**
     * UTC second-precision ISO-8601 formatter matching Python's
     * {@code datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}.
     *
     * <p>Used for {@code timestamp} and {@code last_accessed} so string
     * compares and the .9 parity harness see identical formats on both
     * sides of the seam.
     */
    public static final DateTimeFormatter UTC_SECOND =
            DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss'Z'")
                             .withZone(ZoneOffset.UTC);

    /**
     * RDR-207 (bead nexus-l3yuc.3): the predicate every read path carries. A
     * quarantined row is invisible exactly as a deleted row was, which keeps the
     * meaning of the TTL its author set. {@link #listQuarantined} is the one read
     * that omits it, by name; {@link #mergeMemories} omits it because it must
     * REFUSE on a quarantined id rather than silently skip it (bead .4).
     * {@code MemoryRepositoryQuarantineReadPathTest} derives the read-path set by
     * reflection and fails when any single path drops this.
     */
    static final Condition NOT_QUARANTINED = MEMORY.QUARANTINED_AT.isNull();

    private final TenantScope tenantScope;

    public MemoryRepository(TenantScope tenantScope) {
        this.tenantScope = tenantScope;
    }

    /**
     * Insert or update a memory entry.
     *
     * <p>ON CONFLICT key is {@code (tenant_id, project, title)} per the changelog
     * comment (cross-tenant key invariant: never use {@code (project, title)} alone).
     *
     * <p>{@code session} is the Python-side session identifier carried on every T2 write
     * and required by the .8 ETL to preserve provenance. Pass {@code null} if not known.
     *
     * @return the generated {@code id} of the inserted/updated row
     */
    public long upsert(String tenant,
                       String project,
                       String title,
                       String content,
                       String tags,
                       String session,
                       String agent,
                       Integer ttlDays) {
        return tenantScope.withTenant(tenant, ctx -> doUpsert(
                ctx, tenant, project, title, content, tags, session, agent, ttlDays));
    }

    /**
     * Find all memory entries in the given project visible to {@code tenant}.
     * RLS prevents cross-tenant leakage: the policy filters at the DB level.
     */
    public List<MemoryRecord> findByProject(String tenant, String project) {
        return tenantScope.withTenant(tenant,
                ctx -> ctx.selectFrom(MEMORY)
                          .where(MEMORY.PROJECT.eq(project)
                              .and(NOT_QUARANTINED))
                          .orderBy(MEMORY.TIMESTAMP.desc())
                          .fetch());
    }

    /**
     * Find a single memory entry by its unique (project, title) within the tenant.
     *
     * <p>Increments {@code access_count} and sets {@code last_accessed} on the
     * returned row, mirroring Python {@code MemoryStore.get(project=, title=)}.
     *
     * @return the entry with updated access tracking, or empty if absent / RLS-filtered
     */
    public Optional<MemoryRecord> findByTitle(String tenant, String project, String title) {
        return findByTitle(tenant, project, title, true);
    }

    /**
     * {@link #findByTitle(String, String, String)} with the access tracking switchable (nexus-kp0xx): with
     * {@code trackAccess=false} the row is read and returned unchanged, {@code access_count} and
     * {@code last_accessed} untouched. The read-only {@code board-read} credential reads this way, so it writes nothing.
     */
    public Optional<MemoryRecord> findByTitle(String tenant, String project, String title, boolean trackAccess) {
        return tenantScope.withTenant(tenant, ctx -> {
            var opt = ctx.selectFrom(MEMORY)
                         .where(MEMORY.PROJECT.eq(project)
                             .and(MEMORY.TITLE.eq(title))
                             .and(NOT_QUARANTINED))
                         .fetchOptional();
            if (trackAccess) {
                opt.ifPresent(row -> {
                    trackAccess(ctx, row.getId());
                    row.setAccessCount(row.getAccessCount() + 1);
                    row.setLastAccessed(OffsetDateTime.now(ZoneOffset.UTC));
                });
            }
            return opt;
        });
    }

    /**
     * Find a single memory entry by its numeric id.
     *
     * <p>Increments {@code access_count} and sets {@code last_accessed},
     * mirroring Python {@code MemoryStore.get(id=)}.
     *
     * @return the entry with updated access tracking, or empty if absent / RLS-filtered
     */
    public Optional<MemoryRecord> findById(String tenant, long id) {
        return tenantScope.withTenant(tenant, ctx -> {
            var opt = ctx.selectFrom(MEMORY)
                         .where(MEMORY.ID.eq(id)
                             .and(NOT_QUARANTINED))
                         .fetchOptional();
            opt.ifPresent(row -> {
                trackAccess(ctx, row.getId());
                row.setAccessCount(row.getAccessCount() + 1);
                row.setLastAccessed(OffsetDateTime.now(ZoneOffset.UTC));
            });
            return opt;
        });
    }

    /**
     * Exact-then-prefix title resolution (mirrors Python resolve_title logic).
     *
     * <p>Returns {@code ResolveResult(entry, [])} on exact or unique-prefix match;
     * {@code ResolveResult(null, candidates)} when multiple prefix matches exist;
     * {@code ResolveResult(null, [])} when nothing matches.
     *
     * <p>Access tracking: increments {@code access_count} and sets
     * {@code last_accessed} when a unique entry is returned (exact or unique prefix),
     * mirroring Python {@code MemoryStore.resolve_title} which calls {@code get()} for
     * unique results and {@code get()} always tracks.
     */
    public ResolveResult resolveTitle(String tenant, String project, String title) {
        return tenantScope.withTenant(tenant, ctx -> {
            // 1. Exact match — track access
            var exact = ctx.selectFrom(MEMORY)
                           .where(MEMORY.PROJECT.eq(project).and(MEMORY.TITLE.eq(title))
                               .and(NOT_QUARANTINED))
                           .fetchOptional();
            if (exact.isPresent()) {
                MemoryRecord row = exact.get();
                trackAccess(ctx, row.getId());
                row.setAccessCount(row.getAccessCount() + 1);
                row.setLastAccessed(OffsetDateTime.now(ZoneOffset.UTC));
                return new ResolveResult(row, List.of());
            }
            // 2. Prefix match — escape LIKE metacharacters
            String escaped = title.replace("\\", "\\\\")
                                  .replace("%", "\\%")
                                  .replace("_", "\\_");
            var candidates = ctx.selectFrom(MEMORY)
                                .where(MEMORY.PROJECT.eq(project)
                                    .and(MEMORY.TITLE.like(escaped + "%").escape('\\'))
                                    .and(NOT_QUARANTINED))
                                .orderBy(MEMORY.TITLE.asc())
                                .fetch();
            if (candidates.size() == 1) {
                MemoryRecord row = candidates.get(0);
                trackAccess(ctx, row.getId());
                row.setAccessCount(row.getAccessCount() + 1);
                row.setLastAccessed(OffsetDateTime.now(ZoneOffset.UTC));
                return new ResolveResult(row, List.of());
            }
            return new ResolveResult(null, candidates);
        });
    }

    /**
     * The OR'd tsquery expression every memory FTS surface must use.
     *
     * <p>nexus-22r1f. Three surfaces — {@code search}, {@code searchGlob},
     * {@code searchByTag} — each carried this expression inline, in both the
     * WHERE and the {@code ts_rank} ORDER BY: seven copies of one decision.
     * The memory-002 separator-normalized title segment needs a matching
     * query leg, and fixing one copy while leaving the others is precisely
     * how catalog-015 came to fix {@code catalog_documents} in 2026-07-13
     * while {@code nexus.memory} kept the same bug until now. One owner.
     *
     * <p>Two cases, and only one needs the extra leg:
     * <ul>
     *   <li>query WITHOUT a separator ({@code auth}) — the plain 'simple' leg
     *       already matches the translated STORED segment, because memory-002
     *       pre-splits the title. No extra leg.</li>
     *   <li>query WITH a separator ({@code auth-design}) — plainto_tsquery
     *       yields {@code 'auth' & '-design'}, which the pre-split stored
     *       lexemes never satisfy, so the QUERY is translated the same way the
     *       column was.</li>
     * </ul>
     *
     * <p>Skipped when the query has no separator: {@code translate()} would be
     * a no-op and the leg identical to the plain 'simple' one, so adding it
     * unconditionally would cost a redundant tsquery on every search.
     *
     * <p>DIACRITIC FOLDING. Every leg runs the query through
     * {@code nexus.fold_diacritics} because memory-002 runs the STORED column
     * through it too. This is the load-bearing half of the replace-not-add
     * decision: the stored lexemes are now folded, so a query leg that skipped
     * the mapping would stop matching accented input that matched before.
     * Applying the identical deterministic mapping to both sides is what makes
     * the change incapable of narrowing anything — {@code résumé} and
     * {@code resume} both reduce to {@code resum} on both sides. Diverging the
     * two sides is the whole failure mode, and it is a SILENT one: the
     * stored-side-only version of this change still passed every test that did
     * not query with an accent.
     *
     * <p>Injection-safety is preserved: the query is still bound via
     * {@code {0}} and never concatenated — {@code translate()} and
     * {@code fold_diacritics()} wrap the BIND PARAMETER, not the literal.
     *
     * <p>WHERE and ORDER BY must use the SAME expression; ranking by a
     * narrower tsquery than the one that matched puts translated-only hits at
     * rank 0 and sorts them last.
     */
    static String ftsQuery(String query) {
        boolean hasSeparator = query != null && query.chars()
            .anyMatch(c -> c == '/' || c == '.' || c == '-' || c == '_');
        String q = "nexus.fold_diacritics({0})";
        String base = "(plainto_tsquery('english', " + q + ") "
                    + "|| plainto_tsquery('simple', " + q + ")";
        return hasSeparator
            ? base + " || plainto_tsquery('simple', "
                   + "nexus.fold_diacritics(translate({0}, '/.-_', '    '))))"
            : base + ")";
    }

    /**
     * nexus-senub: guard against silently returning {@code []} for a query
     * whose PRIMARY prose leg — {@code plainto_tsquery('english', ...)}, the
     * only {@link #ftsQuery} leg that reaches {@code content} (weight B) —
     * reduced to nothing searchable. Measured cause: PostgreSQL's
     * {@code plainto_tsquery('english', ...)} silently strips English
     * stopwords, so a query made ENTIRELY of them ({@code "and"}, bare
     * {@code "NOT"}) or of no indexable text at all ({@code "..."})
     * degenerates to an empty tsquery ({@code numnode = 0}) that can never
     * match {@code content}, corpus-independent — not "nothing relevant",
     * literally nothing, ever. The caller cannot distinguish that from a
     * genuine empty store, which is exactly the no-silent-fallbacks class
     * this bead is filed under: a human concludes the entry is absent, and an
     * agent treats an empty {@code memory search} as evidence of absence and
     * re-derives from scratch.
     *
     * <p>Call ONLY when a search already came back empty. A query whose
     * english leg is empty but that still matched something through the
     * {@code 'simple'} title/tag leg (memory-002's separator segment, or a
     * literal tag) is a REAL result and must stay a normal 200 — this guard
     * never discards a hit, it only replaces an AMBIGUOUS {@code []} with a
     * loud, named reason once there is nothing left to return anyway.
     *
     * <p>Checking the COMBINED {@link #ftsQuery} tsquery's {@code numnode}
     * instead would never catch this: the {@code 'simple'} leg (title/tags
     * only) has no stopword list at all, so a query like {@code "and"} still
     * yields a non-empty COMBINED tsquery (one node, from the simple leg)
     * even though {@code content} — the field a free-text search is normally
     * about — was never reachable by it. Measured directly against a scratch
     * Postgres instance before writing this: {@code plainto_tsquery('english',
     * 'and')} has {@code numnode = 0}; {@code plainto_tsquery('simple', 'and')}
     * has {@code numnode = 1} ({@code 'and':1}, no stripping); the OR'd
     * combination therefore has {@code numnode = 1} and would slip past a
     * combined-query check while {@code content} stays permanently
     * unreachable by that query. The english leg is the one leg that
     * genuinely covers prose, so it is the one leg whose emptiness actually
     * means "nothing to search {@code content} with."
     *
     * @throws DegenerateQueryException naming the query and the reason,
     *         caught by {@code MemoryHandler}'s search handlers and mapped to
     *         an HTTP 400 carrying {@code "code":"no_searchable_terms"} —
     *         matches the retired SQLite arm's {@code ValueError} contract in
     *         spirit (a loud error instead of a silent {@code []}), on a
     *         substrate where the actual mechanism is stopword reduction, not
     *         FTS5 operator syntax (there is no operator grammar on this
     *         substrate: {@code plainto_tsquery} accepts arbitrary text
     *         without ever raising a syntax error). A DISTINCT exception type
     *         (not a bare {@code IllegalArgumentException}) is deliberate —
     *         {@code MemoryHandler.requireString} raises plain
     *         {@code IllegalArgumentException} for missing/blank fields,
     *         which the outer generic ladder maps to the SAME
     *         {@code {"error": ...}} 400 shape with no discriminator. Without
     *         a distinct type here, the client could not tell "your query is
     *         unsearchable" from "you forgot a required field" apart — and
     *         {@code HttpMemoryStore}'s ValueError conversion would then
     *         mislabel a genuine caller bug as a degenerate-query rejection,
     *         which {@code db/t1.py}'s pre-existing
     *         {@code except ValueError: return []} absorption path would
     *         silently swallow, recreating the exact ambiguity class this
     *         bead exists to eliminate (critic finding, nexus-senub review).
     */
    static void guardAgainstDegenerateQuery(DSLContext ctx, String query) {
        Integer numnode = ctx.select(field(
                    "numnode(plainto_tsquery('english', nexus.fold_diacritics({0})))",
                    Integer.class, val(query)))
                .fetchOne(0, Integer.class);
        if (numnode == null || numnode == 0) {
            throw new DegenerateQueryException(
                "no searchable terms in query '" + query + "' — every word is a "
                + "stopword, punctuation, or otherwise not indexable prose text");
        }
    }

    /**
     * nexus-senub: a query with no searchable terms (see
     * {@link #guardAgainstDegenerateQuery}). Extends
     * {@link IllegalArgumentException} (so it is still caught by any
     * defense-in-depth generic {@code IllegalArgumentException} handler) but
     * is ALSO caught specifically by {@code MemoryHandler}'s search handlers
     * so the 400 body can carry a distinct {@code "code"} field — the same
     * shape convention as {@code CatalogRepository.DanglingEndpointException}
     * / {@code CatalogHandler}'s {@code "dangling_endpoint"} code
     * (nexus-9ssih). A caller (e.g. {@code HttpMemoryStore}) keys its
     * ValueError-vs-HTTPStatusError decision on the presence of this code,
     * never on the bare HTTP status — a 400 with no code is a DIFFERENT
     * failure class (a caller bug: missing/blank required field) and must
     * propagate as-is, not be mislabeled.
     */
    public static final class DegenerateQueryException extends IllegalArgumentException {
        private static final long serialVersionUID = 1L;

        DegenerateQueryException(String message) {
            super(message);
        }
    }

    /**
     * FTS search using the {@code fts_vector} GIN index.
     *
     * <p>Uses a dual-tsquery OR to cover both prose and identifier columns:
     * <ul>
     *   <li>{@code plainto_tsquery('english', ?)} — stems prose tokens (title/content
     *       columns, weights A/C). "Indexing" → "index", etc.</li>
     *   <li>{@code plainto_tsquery('simple', ?)} — exact match for the tags column
     *       (weight B, stored with simple tokenizer). "indexing" matches stored
     *       "indexing" that English stemming cannot reach.</li>
     * </ul>
     * The OR union ensures PG ⊇ FTS5 (superset criterion, Option B decision 2026-06-07).
     * Mirrors {@code docs/rdr/rdr-152-fts-parity-contract.md} Store 1, amended §OPTION-B.
     *
     * <p>Access tracking: when {@code trackAccess=true} (default — mirrors
     * Python {@code access="track"}), increments {@code access_count} and sets
     * {@code last_accessed} on every returned row.  Pass {@code false} for
     * internal scans that must not contaminate the staleness signal
     * (mirrors Python {@code access="silent"}).
     *
     * @param tenant       tenant scope
     * @param query        prose search query (sanitized by plainto_tsquery)
     * @param project      optional project filter; null or blank = all projects
     * @param trackAccess  true to increment access_count + set last_accessed on hits
     */
    public List<MemoryRecord> search(String tenant, String query, String project, boolean trackAccess) {
        return tenantScope.withTenant(tenant, ctx -> {
            // OR'd tsquery: prose stemming (english) + exact identifier/tag match (simple).
            // plainto_tsquery is injection-safe: bound via {0}.
            String tsq = ftsQuery(query);
            String ftsWhere = project != null && !project.isBlank()
                ? "fts_vector @@ " + tsq + " AND project = {1}"
                : "fts_vector @@ " + tsq;

            Result<MemoryRecord> rows;
            if (project != null && !project.isBlank()) {
                rows = ctx.selectFrom(MEMORY)
                          .where(condition(ftsWhere, val(query), val(project))
                              .and(NOT_QUARANTINED))
                          .orderBy(field("ts_rank(fts_vector, " + ftsQuery(query) + ")", Double.class, val(query)).desc(), MEMORY.ID.asc())
                          .fetch();
            } else {
                rows = ctx.selectFrom(MEMORY)
                          .where(condition(ftsWhere, val(query))
                              .and(NOT_QUARANTINED))
                          .orderBy(field("ts_rank(fts_vector, " + ftsQuery(query) + ")", Double.class, val(query)).desc(), MEMORY.ID.asc())
                          .fetch();
            }
            if (rows.isEmpty()) {
                guardAgainstDegenerateQuery(ctx, query);
            }
            if (trackAccess && !rows.isEmpty()) {
                List<Long> ids = rows.map(r -> r.getId());
                batchTrackAccess(ctx, ids);
                OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
                for (var r : rows) {
                    r.setAccessCount(r.getAccessCount() + 1);
                    r.setLastAccessed(now);
                }
            }
            return rows;
        });
    }

    /** nexus-1gdv0.1.1: one page of {@link #search}, stamping only its rows; see {@link MemorySearchPage}. */
    public MemorySearchPage.Page searchPage(String tenant, String query, String project, boolean trackAccess,
                                            int limit, int offset) {
        return tenantScope.withTenant(tenant, ctx -> MemorySearchPage.run(ctx, query, project, trackAccess, limit, offset));
    }

    /**
     * Convenience overload with {@code trackAccess=true} (default, mirrors Python
     * {@code search(query, access="track")}).
     */
    public List<MemoryRecord> search(String tenant, String query, String project) {
        return search(tenant, query, project, true);
    }

    /**
     * List entries (summary view) ordered by timestamp descending.
     * Returns id, project, title, agent, timestamp columns (mirrors Python list_entries).
     */
    public List<MemoryRecord> listEntries(String tenant, String project, String agent) {
        return listEntries(tenant, project, agent, null);
    }

    /**
     * {@link #listEntries(String, String, String)} bounded to the newest
     * {@code limit} rows; {@code null} reads all (nexus-xn9ut: a caller
     * rendering five titles paid for every row of a 3,840-row project).
     */
    public List<MemoryRecord> listEntries(String tenant, String project, String agent, Integer limit) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition where = NOT_QUARANTINED;
            if (project != null && !project.isBlank()) {
                where = where.and(MEMORY.PROJECT.eq(project));
            }
            if (agent != null && !agent.isBlank()) {
                where = where.and(MEMORY.AGENT.eq(agent));
            }
            // ID breaks timestamp ties (second precision) so a bounded read
            // is deterministic.
            var query = ctx.selectFrom(MEMORY)
                           .where(where)
                           .orderBy(MEMORY.TIMESTAMP.desc(), MEMORY.ID.desc());
            return limit == null ? query.fetch() : query.limit(limit).fetch();
        });
    }

    /**
     * How many rows {@link #listEntries(String, String, String, Integer)} would
     * return unbounded, so a bounded caller can still say how many it did not
     * receive (nexus-xn9ut: the prefix scan's "N more").
     */
    public int countEntries(String tenant, String project, String agent) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition where = NOT_QUARANTINED;
            if (project != null && !project.isBlank()) {
                where = where.and(MEMORY.PROJECT.eq(project));
            }
            if (agent != null && !agent.isBlank()) {
                where = where.and(MEMORY.AGENT.eq(agent));
            }
            return ctx.fetchCount(MEMORY, where);
        });
    }

    /**
     * Return distinct project namespaces starting with {@code prefix}, ordered by
     * latest timestamp descending (mirrors Python get_projects_with_prefix).
     * Returns a list of {@code [project, last_updated]} pairs as String arrays.
     */
    public List<String[]> getProjectsWithPrefix(String tenant, String prefix) {
        if (prefix == null || prefix.isBlank()) {
            return List.of();
        }
        return tenantScope.withTenant(tenant, ctx -> {
            String escaped = prefix.replace("\\", "\\\\")
                                   .replace("%", "\\%")
                                   .replace("_", "\\_");
            var rows = ctx.select(MEMORY.PROJECT, max(MEMORY.TIMESTAMP).as("last_updated"))
                          .from(MEMORY)
                          .where(MEMORY.PROJECT.like(escaped + "%").escape('\\')
                              .and(NOT_QUARANTINED))
                          .groupBy(MEMORY.PROJECT)
                          .orderBy(max(MEMORY.TIMESTAMP).desc())
                          .fetch();
            List<String[]> result = new ArrayList<>();
            for (var r : rows) {
                OffsetDateTime lu = r.get("last_updated", OffsetDateTime.class);
                String luStr = lu != null ? UTC_SECOND.format(lu.withOffsetSameInstant(ZoneOffset.UTC)) : null;
                result.add(new String[]{r.get(MEMORY.PROJECT), luStr});
            }
            return result;
        });
    }

    /**
     * FTS search scoped to projects matching a GLOB pattern.
     *
     * <p>Mirrors Python {@code search_glob} using SQL LIKE (converts {@code *} to
     * {@code %} and escapes LIKE metacharacters). Uses dual-tsquery OR (english || simple)
     * per the amended FTS parity contract (Option B, 2026-06-07).
     * For GLOB semantics: {@code *} → {@code %}, {@code ?} → {@code _}.
     */
    public List<MemoryRecord> searchGlob(String tenant, String query, String projectGlob) {
        return tenantScope.withTenant(tenant, ctx -> {
            // Convert glob pattern to LIKE pattern: * → %, ? → single char
            String likePattern = projectGlob.replace("\\", "\\\\")
                                            .replace("_", "\\_")
                                            .replace("%", "\\%")
                                            .replace("*", "%")
                                            .replace("?", "_");
            var rows = ctx.selectFrom(MEMORY)
                      .where(condition(
                          "fts_vector @@ " + ftsQuery(query) + " AND project LIKE {1} ESCAPE '\\'",
                          val(query), val(likePattern))
                          .and(NOT_QUARANTINED))
                      .orderBy(field("ts_rank(fts_vector, " + ftsQuery(query) + ")", Double.class, val(query)).desc(), MEMORY.ID.asc())
                      .fetch();
            if (rows.isEmpty()) {
                guardAgainstDegenerateQuery(ctx, query);
            }
            return rows;
        });
    }

    /**
     * FTS search scoped to entries whose tags contain {@code tag} exactly (boundary-matched).
     *
     * <p>Mirrors Python {@code search_by_tag} using
     * {@code (',' || tags || ',') LIKE '%,tag,%'}. Uses dual-tsquery OR (english || simple)
     * per the amended FTS parity contract (Option B, 2026-06-07).
     */
    public List<MemoryRecord> searchByTag(String tenant, String query, String tag) {
        return tenantScope.withTenant(tenant, ctx -> {
            // Escape LIKE metacharacters in the tag value
            String escapedTag = tag.replace("\\", "\\\\")
                                   .replace("%", "\\%")
                                   .replace("_", "\\_");
            String likePattern = "%," + escapedTag + ",%";
            var rows = ctx.selectFrom(MEMORY)
                      .where(condition(
                          "fts_vector @@ " + ftsQuery(query) + " AND (',' || tags || ',') LIKE {1} ESCAPE '\\'",
                          val(query), val(likePattern))
                          .and(NOT_QUARANTINED))
                      .orderBy(field("ts_rank(fts_vector, " + ftsQuery(query) + ")", Double.class, val(query)).desc(), MEMORY.ID.asc())
                      .fetch();
            if (rows.isEmpty()) {
                guardAgainstDegenerateQuery(ctx, query);
            }
            return rows;
        });
    }

    /**
     * Return all entries for {@code project} with full column data, ordered by
     * timestamp descending. Mirrors Python get_all.
     */
    public List<MemoryRecord> getAll(String tenant, String project) {
        return getAll(tenant, project, Set.of());
    }

    /**
     * nexus-pxp44: the named row kinds {@code /v1/memory/all?title_kinds=} can
     * narrow a read to. A kind is a title shape, expressed as a jOOQ condition,
     * so the caller never supplies a pattern: there is nothing to escape and no
     * regex of the caller's to run. The rdr SessionStart hook needs exactly two
     * kinds of row from a project of over a thousand.
     */
    public enum TitleKind {
        /** A status record: the bare number ({@code 42}, {@code 042}) or {@code RDR-42}. */
        RDR_STATUS("rdr_status", MEMORY.TITLE.likeRegex("^(RDR-)?[0-9]+$")),
        /** A gate record: any title ending {@code -gate-latest}. */
        GATE_LATEST("gate_latest", MEMORY.TITLE.like("%-gate-latest"));

        private final String wireName;
        private final Condition condition;

        TitleKind(String wireName, Condition condition) {
            this.wireName = wireName;
            this.condition = condition;
        }

        public String wireName() { return wireName; }

        /** The kind named on the wire, or an {@link IllegalArgumentException} naming the valid ones. */
        public static TitleKind fromWireName(String name) {
            for (TitleKind k : values()) {
                if (k.wireName.equals(name)) return k;
            }
            throw new IllegalArgumentException("query param 'title_kinds' has unknown kind '" + name
                + "'; known kinds: rdr_status, gate_latest");
        }
    }

    /**
     * {@link #getAll(String, String)} narrowed to rows whose title is any of
     * {@code kinds}; an empty set is every row, the unfiltered read. The
     * quarantine predicate and the order are the same on both paths.
     */
    public List<MemoryRecord> getAll(String tenant, String project, Set<TitleKind> kinds) {
        Condition kindFilter = kinds.stream()
            .map(k -> k.condition)
            .reduce(Condition::or)
            .orElse(noCondition());
        return tenantScope.withTenant(tenant,
                ctx -> ctx.selectFrom(MEMORY)
                          .where(MEMORY.PROJECT.eq(project)
                              .and(NOT_QUARANTINED)
                              .and(kindFilter))
                          .orderBy(MEMORY.TIMESTAMP.desc())
                          .fetch());
    }

    /**
     * Delete an entry by (project, title). Returns true if a row was deleted.
     */
    public boolean delete(String tenant, String project, String title) {
        return tenantScope.withTenant(tenant,
                ctx -> ctx.deleteFrom(MEMORY)
                          .where(MEMORY.PROJECT.eq(project)
                              .and(MEMORY.TITLE.eq(title)))
                          .execute() > 0);
    }

    /**
     * Delete an entry by numeric id. Returns true if a row was deleted.
     */
    public boolean deleteById(String tenant, long id) {
        return tenantScope.withTenant(tenant,
                ctx -> ctx.deleteFrom(MEMORY)
                          .where(MEMORY.ID.eq(id))
                          .execute() > 0);
    }

    /**
     * Result of {@link #expire}: {@code deletedIds} is always empty from this engine
     * on and is kept so an old client keeps reading a valid shape (RDR-207: renaming
     * it was Briefly Rejected, an old client would read rows as gone that are not);
     * {@code quarantinedIds} names the rows this sweep stamped.
     */
    public record ExpireResult(List<Long> deletedIds, List<Long> quarantinedIds) {}

    /**
     * Quarantine TTL-expired entries using heat-weighted effective TTL
     * (RDR-207 § Technical Design, bead nexus-l3yuc.2). Nothing is deleted here.
     *
     * <p>effective_ttl = base_ttl * (1 + ln(access_count + 1)), computed in Java as
     * before. A row past it with {@code quarantined_at IS NULL} gets
     * {@code quarantined_at = now()}; every read path then hides it and only
     * {@link #reap} (marked rows only) or an explicit delete removes it.
     *
     * <p>The {@code quarantined_at IS NULL} restriction on the candidate query is
     * not optional: without it every session end re-stamps the whole quarantined
     * population and reports it again in {@code quarantinedIds}.
     */
    public ExpireResult expire(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            var candidates = ctx.select(MEMORY.ID, MEMORY.ACCESS_COUNT, MEMORY.TTL_DAYS, MEMORY.TIMESTAMP)
                                .from(MEMORY)
                                .where(MEMORY.TTL_DAYS.isNotNull()
                                    .and(MEMORY.QUARANTINED_AT.isNull())
                                    .and(IdentityLine.notFenced())) // RDR-253: a fenced threads entry is never swept
                                .fetch();

            OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
            List<Long> toQuarantine = new ArrayList<>();

            for (var row : candidates) {
                long rowId = row.get(MEMORY.ID);
                int accessCount = row.get(MEMORY.ACCESS_COUNT);
                int ttl = row.get(MEMORY.TTL_DAYS);
                OffsetDateTime ts = row.get(MEMORY.TIMESTAMP);
                if (ts == null) continue;

                double effectiveTtl = ttl * (1.0 + Math.log(accessCount + 1));
                double ageDays = (double) java.time.Duration.between(ts, now).toSeconds() / 86400.0;
                if (ageDays > effectiveTtl) {
                    toQuarantine.add(rowId);
                }
            }

            if (!toQuarantine.isEmpty()) {
                ctx.update(MEMORY)
                   .set(MEMORY.QUARANTINED_AT, now)
                   .where(MEMORY.ID.in(toQuarantine)
                       .and(MEMORY.QUARANTINED_AT.isNull()))
                   .execute();
                log.info("event=memory_quarantined tenant={} count={}", tenant, toQuarantine.size());
            }
            return new ExpireResult(List.of(), toQuarantine);
        });
    }

    /**
     * Delete every row that is BOTH quarantined and marked rolled-up, returning the
     * deleted ids (RDR-207). No age horizon for unmarked rows: a horizon would
     * reintroduce unlabelled destruction (Briefly Rejected). An unmarked quarantined
     * row stays until it is summarized, restored, or explicitly deleted.
     */
    public List<Long> reap(String tenant) {
        return tenantScope.withTenant(tenant, ctx -> {
            List<Long> deleted = ctx.deleteFrom(MEMORY)
                                    .where(MEMORY.QUARANTINED_AT.isNotNull()
                                        .and(MEMORY.ROLLED_UP_AT.isNotNull())
                                        // A replaced row (quarantined, ttl NULL) is never reaped, even
                                        // if a rollup raced the replace and marked it (nexus-ov3zi).
                                        .and(MEMORY.TTL_DAYS.isNotNull())
                                        .and(IdentityLine.notFenced())) // RDR-253: nor reaped
                                    .returning(MEMORY.ID)
                                    .fetch(MEMORY.ID);
            if (!deleted.isEmpty()) {
                log.info("event=memory_reaped tenant={} count={}", tenant, deleted.size());
            }
            return deleted;
        });
    }

    /**
     * Restore a quarantined row: clears {@code quarantined_at}, clears
     * {@code rolled_up_at} and sets {@code ttl_days} to NULL (RDR-207 § Technical
     * Design, plan record A5). Restoring is a decision to keep the row, so it
     * becomes permanent and carries no label from its earlier cycle: if it is ever
     * given a TTL again and re-quarantined, it must be summarized again before a
     * reap can touch it.
     *
     * @return true when a quarantined row with that id was restored; false when no
     *         quarantined row with that id is visible to the tenant (a live row is
     *         not a restore target, exactly as a deleted one was not)
     */
    public boolean restore(String tenant, long id) {
        return tenantScope.withTenant(tenant, ctx -> ctx.update(MEMORY)
                .set(MEMORY.QUARANTINED_AT, (OffsetDateTime) null)
                .set(MEMORY.ROLLED_UP_AT, (OffsetDateTime) null)
                .set(MEMORY.TTL_DAYS, (Integer) null)
                .where(MEMORY.ID.eq(id)
                    .and(MEMORY.QUARANTINED_AT.isNotNull()))
                .execute() > 0);
    }

    /**
     * RDR-207: a source id handed to {@link #insertSummary} that does not name a row
     * in that tenant and project. Extends {@link IllegalStateException} so the
     * handler's existing ladder maps it to 409 (the "id not found in tenant"
     * precedent, {@code mergeMemories}), as a distinct type so the handler can
     * carry a discriminating {@code code} the way
     * {@link DegenerateQueryException} does.
     */
    public static final class UnknownSourceIdException extends IllegalStateException {
        private static final long serialVersionUID = 1L;

        UnknownSourceIdException(String message) {
            super(message);
        }
    }

    /**
     * nexus-ov3zi: a source id handed to {@link #insertSummary} names a row a replace quarantined
     * (quarantined with {@code ttl_days} NULL; {@link #expire} stamps only rows that have a ttl, so
     * only a replace leaves that shape). Such a row is never summarized or marked, so {@link #reap}
     * never takes it. Extends {@link IllegalStateException} so the handler maps it to 409.
     */
    public static final class ReplacedSourceIdException extends IllegalStateException {
        private static final long serialVersionUID = 1L;

        ReplacedSourceIdException(String message) {
            super(message);
        }
    }

    /**
     * Insert one rollup summary and mark every source row {@code rolled_up_at = now()}
     * in ONE transaction (RDR-207 § Technical Design). Refuses, writing nothing, if
     * any source id does not exist in that tenant and project, or names a row that a
     * replace quarantined (nexus-ov3zi: quarantined with a NULL ttl; see
     * {@link ReplacedSourceIdException}). A row already marked
     * may be covered again; its mark timestamp moves.
     *
     * <p>{@code sourceIds} is stored as provenance (BIGINT[]), not a foreign key:
     * the sources are meant to be reaped once the summary exists.
     *
     * @return the id of the inserted summary row
     * @throws IllegalArgumentException when {@code sourceIds} is empty or {@code content}
     *         is blank (400; the table's CHECKs refuse both anyway, this names the reason)
     * @throws UnknownSourceIdException when a source id is not a row of that tenant and
     *         project (409); the transaction rolls back, so no summary row and no mark
     * @throws ReplacedSourceIdException when a source id is a replaced row (409); same rollback
     */
    public long insertSummary(String tenant,
                              String project,
                              String content,
                              List<Long> sourceIds,
                              String model,
                              String producedBy) {
        if (sourceIds == null || sourceIds.isEmpty()) {
            throw new IllegalArgumentException("source_ids must name at least one row");
        }
        if (content == null || content.isBlank()) {
            throw new IllegalArgumentException("content must not be blank");
        }
        if (model == null || model.isBlank()) {
            throw new IllegalArgumentException("model must not be blank");
        }
        List<Long> distinctIds = sourceIds.stream().distinct().toList();
        return tenantScope.withTenant(tenant, ctx -> {
            int found = ctx.fetchCount(MEMORY,
                    MEMORY.ID.in(distinctIds).and(MEMORY.PROJECT.eq(project)));
            if (found != distinctIds.size()) {
                throw new UnknownSourceIdException(
                    "insertSummary refused: " + (distinctIds.size() - found) + " of "
                    + distinctIds.size() + " source id(s) do not exist in project '"
                    + project + "' for this tenant; nothing written");
            }
            List<Long> replaced = ctx.select(MEMORY.ID)
                                     .from(MEMORY)
                                     .where(MEMORY.ID.in(distinctIds)
                                         .and(MEMORY.QUARANTINED_AT.isNotNull())
                                         .and(MEMORY.TTL_DAYS.isNull()))
                                     .orderBy(MEMORY.ID)
                                     .fetch(MEMORY.ID);
            if (!replaced.isEmpty()) {
                throw new ReplacedSourceIdException(
                    "insertSummary refused: id(s) " + replaced + " were quarantined by a replace and are "
                    + "never summarized or reaped; restore one with nx memory restore <id>, or delete it "
                    + "by id (nothing written)");
            }
            OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
            var inserted = ctx.insertInto(MEMORY_SUMMARIES)
                              .set(MEMORY_SUMMARIES.TENANT_ID, tenant)
                              .set(MEMORY_SUMMARIES.PROJECT, project)
                              .set(MEMORY_SUMMARIES.CONTENT, content)
                              .set(MEMORY_SUMMARIES.SOURCE_IDS, distinctIds.toArray(new Long[0]))
                              .set(MEMORY_SUMMARIES.PRODUCED_AT, now)
                              .set(MEMORY_SUMMARIES.MODEL, model)
                              .set(MEMORY_SUMMARIES.PRODUCED_BY, producedBy)
                              .returning(MEMORY_SUMMARIES.ID)
                              .fetchOne();
            ctx.update(MEMORY)
               .set(MEMORY.ROLLED_UP_AT, now)
               // The replaced-source check above is unlocked; a replace that lands after it
               // leaves ttl NULL, and the UPDATE re-reads the row, so the mark skips it.
               .where(MEMORY.ID.in(distinctIds)
                   .and(MEMORY.TTL_DAYS.isNotNull()))
               .execute();
            long id = inserted != null ? inserted.getId() : -1L;
            log.info("event=memory_summary_inserted tenant={} project={} id={} sources={}",
                     tenant, project, id, distinctIds.size());
            return id;
        });
    }

    /**
     * The ONE read that sees quarantined rows (RDR-207): every quarantined row of
     * the tenant, or of {@code project} when given, with the FULL record shape plus
     * both stamps. {@code project} null or blank means the whole tenant; the doctor
     * row needs the tenant-wide count and enumerating projects would not work,
     * because {@link #getProjectsWithPrefix} hides projects whose rows are all
     * quarantined.
     */
    public List<MemoryRecord> listQuarantined(String tenant, String project) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition where = MEMORY.QUARANTINED_AT.isNotNull();
            if (project != null && !project.isBlank()) {
                where = where.and(MEMORY.PROJECT.eq(project));
            }
            return ctx.selectFrom(MEMORY)
                      .where(where)
                      .orderBy(MEMORY.QUARANTINED_AT.desc(), MEMORY.ID.asc())
                      .fetch();
        });
    }

    /**
     * Rollup summaries of the tenant, or of {@code project} when given (null or
     * blank means the whole tenant), newest first.
     */
    public List<MemorySummariesRecord> listSummaries(String tenant, String project) {
        return tenantScope.withTenant(tenant, ctx -> {
            Condition where = noCondition();
            if (project != null && !project.isBlank()) {
                where = where.and(MEMORY_SUMMARIES.PROJECT.eq(project));
            }
            return ctx.selectFrom(MEMORY_SUMMARIES)
                      .where(where)
                      .orderBy(MEMORY_SUMMARIES.PRODUCED_AT.desc(), MEMORY_SUMMARIES.ID.asc())
                      .fetch();
        });
    }

    /**
     * Return entries not accessed in {@code idleDays}, using last_accessed when
     * available and falling back to timestamp. Mirrors Python flag_stale_memories.
     */
    public List<MemoryRecord> flagStaleMemories(String tenant, String project, int idleDays) {
        return tenantScope.withTenant(tenant, ctx -> {
            OffsetDateTime cutoff = OffsetDateTime.now().minusDays(idleDays);
            return ctx.selectFrom(MEMORY)
                      .where(MEMORY.PROJECT.eq(project)
                          .and(condition(
                              "CASE WHEN last_accessed IS NOT NULL THEN last_accessed < {0} ELSE timestamp < {0} END",
                              val(cutoff)))
                          .and(NOT_QUARANTINED))
                      .fetch();
        });
    }

    /**
     * Atomic merge: update content + refresh timestamp of {@code keepId} and delete all {@code deleteIds}.
     *
     * <p>The timestamp refresh mirrors Python {@code MemoryStore.put_or_merge} which
     * does {@code UPDATE memory SET content = ?, timestamp = ? WHERE id = ?}. Without
     * a timestamp update, merged entries lose their TTL extension
     * (heat-weighted expire would see the original creation time, not the merge time).
     *
     * <p>Raises {@code IllegalArgumentException} if keepId is in deleteIds.
     * Raises {@code IllegalStateException} if keepId does not exist.
     *
     * <p>RDR-207 (bead nexus-l3yuc.4): REFUSES, writing nothing, when the kept id or
     * any delete id names a quarantined row; the caller restores first. The ids are
     * explicit and refusal is the safe direction. This method deliberately does NOT
     * carry the read predicate: with it a quarantined delete id would be skipped
     * silently and the merge would "succeed".
     */
    public void mergeMemories(String tenant, long keepId, List<Long> deleteIds, String mergedContent) {
        if (deleteIds.contains(keepId)) {
            throw new IllegalArgumentException(
                "keepId (" + keepId + ") must not be in deleteIds — would discard the entry meant to be kept");
        }
        tenantScope.withTenant(tenant, ctx -> {
            List<Long> involved = new ArrayList<>(deleteIds);
            involved.add(keepId);
            List<Long> quarantined = ctx.select(MEMORY.ID)
                                        .from(MEMORY)
                                        .where(MEMORY.ID.in(involved)
                                            .and(MEMORY.QUARANTINED_AT.isNotNull()))
                                        .fetch(MEMORY.ID);
            if (!quarantined.isEmpty()) {
                throw new IllegalStateException(
                    "merge refused: id(s) " + quarantined + " are quarantined; restore them first "
                    + "(nothing written)");
            }
            OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
            int updated = ctx.update(MEMORY)
                             .set(MEMORY.CONTENT,   mergedContent)
                             .set(MEMORY.TIMESTAMP, now).set(MEMORY.IDENTITY, (String) null) // handler re-stamps
                             .where(MEMORY.ID.eq(keepId))
                             .execute();
            if (updated == 0) {
                throw new IllegalStateException(
                    "keepId " + keepId + " not found — aborted merge to prevent data loss");
            }
            if (!deleteIds.isEmpty()) {
                ctx.deleteFrom(MEMORY)
                   .where(MEMORY.ID.in(deleteIds))
                   .execute();
            }
            return null;
        });
    }

    /**
     * RDR-238 Phase 1 Step 1 (bead nexus-qo7ie.6, amended by nexus-ov3zi): what {@link #replaceMemory}
     * returns. {@code id} is the written row; {@code replacedId}, {@code replacedTitle} and
     * {@code replacedContent} are the quarantined row's id, title and the content it held. The row is
     * restorable by {@code replacedId} ({@link #restore}).
     */
    public record ReplaceResult(long id, long replacedId, String replacedTitle, String replacedContent) {}

    /**
     * RDR-238 Phase 1 Step 1 (bead nexus-qo7ie.6, amended by nexus-ov3zi): write the new row and
     * QUARANTINE the row whose title is {@code replacesTitle}, in ONE {@link TenantScope#withTenant}
     * transaction, so there is no moment at which both rows, or neither, are visible. The target is not
     * deleted: {@code quarantined_at} is stamped (the stamp an expired row gets), {@code rolled_up_at}
     * stays NULL so {@link #reap} never removes it, and {@link #restore} brings it back by id. The new
     * row goes through {@link #doUpsert} exactly as {@link #upsert} writes it (a plain put overwrites an
     * incumbent at the title; this path refuses it).
     *
     * <p>{@code replacesTitle} is an exact title in the put's own tenant and project. It is never an
     * id: a numeric title such as {@code 238} is a title, and a title that exists only in another
     * project (or tenant) is missing.
     *
     * <p>REFUSES, writing nothing and changing nothing (the exception rolls the transaction back), and
     * names the target and the reason in the message. The checks run in this order, so a row that
     * fails several is reported once, for the first:
     * <ol>
     *   <li>{@code replacesTitle} blank, or equal to {@code title} (the row being written):
     *       {@link IllegalArgumentException}.</li>
     *   <li>No row has that title in this tenant and project: {@link IllegalStateException}.</li>
     *   <li>The target is quarantined: {@link IllegalStateException}. The lookup deliberately omits
     *       the read predicate (as {@link #mergeMemories} does) and refuses explicitly; with the
     *       predicate a quarantined target would read as "missing" and hide why.</li>
     *   <li>The target carries a tag in {@link AuditTags#AUDIT_TAGS}, matched as a whole tag:
     *       {@link IllegalStateException}.</li>
     *   <li>The target's title matches a pattern in {@link AuditTags#TITLE_PATTERN_SOURCES} (the
     *       backstop for older audit rows that carry no tag), even with clean tags:
     *       {@link IllegalStateException}.</li>
     *   <li>A row (live or quarantined) already has the NEW title: {@link IllegalStateException}. The
     *       upsert would overwrite it with no echo. The check locks that row {@code FOR UPDATE}; a row
     *       inserted at the new title by another transaction between the check and the write is still
     *       overwritten, as in a plain put.</li>
     * </ol>
     * The quarantine must affect exactly one row, else {@link IllegalStateException} and nothing is
     * written. The target row is locked {@code FOR UPDATE}, so two replaces of one target cannot both
     * succeed: the second finds it quarantined and is refused as such.
     *
     * <p>Known limit: the quarantined row keeps its title, so a later ordinary put (or replace) at that
     * title overwrites it ({@link #doUpsert} clears the stamps, RDR-207). Restore it first, or
     * pick another title.
     *
     * <p>Taxonomy assignments are not touched, as {@link #expire} does not touch them.
     */
    public ReplaceResult replaceMemory(String tenant,
                                       String project,
                                       String title,
                                       String content,
                                       String tags,
                                       String session,
                                       String agent,
                                       Integer ttlDays,
                                       String replacesTitle) {
        if (replacesTitle == null || replacesTitle.isBlank()) {
            throw new IllegalArgumentException("replaces refused: the target title is blank (nothing written)");
        }
        if (replacesTitle.equals(title)) {
            throw new IllegalArgumentException(
                "replaces refused: '" + replacesTitle + "' is the title being written; a row cannot replace "
                + "itself (nothing written)");
        }
        return tenantScope.withTenant(tenant, ctx -> {
            // No NOT_QUARANTINED predicate: a quarantined target must be refused by name, not read as missing.
            MemoryRecord target = ctx.selectFrom(MEMORY)
                                     .where(MEMORY.PROJECT.eq(project)
                                         .and(MEMORY.TITLE.eq(replacesTitle)))
                                     .forUpdate()
                                     .fetchOne();
            if (target == null) {
                throw new IllegalStateException(
                    "replaces refused: no row titled '" + replacesTitle + "' in project '" + project
                    + "' (nothing written)");
            }
            if (target.getQuarantinedAt() != null) {
                throw new IllegalStateException(
                    "replaces refused: row '" + replacesTitle + "' is quarantined (a row already replaced or expired); "
                    + "restore it first (nx memory restore " + target.getId() + "), then replace again "
                    + "(nothing written)");
            }
            List<String> auditTags = AuditTags.auditTagsOf(target.getTags());
            if (!auditTags.isEmpty()) {
                throw new IllegalStateException(
                    "replaces refused: row '" + replacesTitle + "' carries audit tag(s) " + auditTags
                    + "; audit records are not replaced (nothing written)");
            }
            Optional<String> pattern = AuditTags.titlePatternOf(target.getTitle());
            if (pattern.isPresent()) {
                throw new IllegalStateException(
                    "replaces refused: row '" + replacesTitle + "' looks like an audit record: its title "
                    + "matches the audit-record title pattern " + pattern.get() + " (nothing written)");
            }
            // A row already at the NEW title would be overwritten by the upsert below with no echo of
            // what it held, while the echo is the writer's only record of what was removed. Refuse
            // (no NOT_QUARANTINED predicate: a quarantined incumbent is overwritten too). The target
            // cannot be this row: replacesTitle differs from title (checked above).
            var incumbent = ctx.select(MEMORY.ID, MEMORY.QUARANTINED_AT)
                               .from(MEMORY)
                               .where(MEMORY.PROJECT.eq(project)
                                   .and(MEMORY.TITLE.eq(title)))
                               .forUpdate()
                               .fetchOne();
            if (incumbent != null) {
                long incumbentId = incumbent.get(MEMORY.ID);
                // Restoring a quarantined incumbent would only make it a live incumbent, which blocks
                // this replace the same way, so the way out is to delete it by id (a quarantined row
                // is deleted outright, no restore first) or to pick another title.
                String state = incumbent.get(MEMORY.QUARANTINED_AT) != null
                    ? "is quarantined (id " + incumbentId + ") and restoring it would not help: it would "
                      + "become a live incumbent. Delete it by id (nx memory delete --id " + incumbentId
                      + "; its content is gone for good) or choose another title"
                    : "exists (id " + incumbentId + "). Delete it first (nx memory delete --id "
                      + incumbentId + "; its content is gone for good) or choose another title";
                throw new IllegalStateException(
                    "replaces refused: a row titled '" + title + "' already exists in project '" + project
                    + "'; writing it would overwrite that row without echoing it. That row " + state
                    + " (nothing written)");
            }
            String replacedContent = target.getContent();
            int quarantined = ctx.update(MEMORY)
                                 .set(MEMORY.QUARANTINED_AT, OffsetDateTime.now(ZoneOffset.UTC))
                                 // ttl NULL is the mark of a replaced row: expire() stamps only rows
                                 // that HAVE a ttl, so "quarantined AND ttl NULL" can only be a replace.
                                 // The rollup and insertSummary refuse such rows, so reap never takes them.
                                 .set(MEMORY.TTL_DAYS, (Integer) null)
                                 // A live row can already carry rolled_up_at (insertSummary marks any
                                 // existing id); clear it, or reap would delete the row at once.
                                 .set(MEMORY.ROLLED_UP_AT, (OffsetDateTime) null)
                                 .where(MEMORY.ID.eq(target.getId())
                                     .and(MEMORY.QUARANTINED_AT.isNull()))
                                 .execute();
            if (quarantined != 1) {
                // The row is locked FOR UPDATE, so 0 means an UPDATE policy or trigger hid it. Writing the
                // new row now would echo a row as quarantined that was not: roll everything back.
                throw new IllegalStateException(
                    "replaces refused: quarantining '" + replacesTitle + "' affected " + quarantined
                    + " rows, expected 1 (nothing written)");
            }
            long id = doUpsert(ctx, tenant, project, title, content, tags, session, agent, ttlDays);
            log.info("event=memory_replace tenant={} project={} replaced_title={} replaced_id={} id={} title={}",
                     tenant, project, replacesTitle, target.getId(), id, title);
            return new ReplaceResult(id, target.getId(), replacesTitle, replacedContent);
        });
    }

    /**
     * Jaccard-overlap scan + conditional merge or insert, executed atomically in one
     * {@link TenantScope#withTenant} transaction.
     *
     * <p>Server-side: consolidates the Python {@code MemoryStore.put_or_merge} client-side
     * path into a single RPC call, eliminating the TOCTOU window that the two-step
     * client-composed variant (get_all → merge_memories) would introduce.
     *
     * <p>Algorithm (mirrors Python exactly):
     * <ol>
     *   <li>Compute the word set for {@code content} (lower-cased, length &gt; 2, stopwords removed).</li>
     *   <li>Scan all existing entries in {@code project} whose title ≠ {@code title}.</li>
     *   <li>Compute Jaccard similarity on word sets.</li>
     *   <li>If best Jaccard ≥ {@code minSimilarity}: UPDATE the best-match entry with
     *       appended content + provenance comment + refreshed timestamp.
     *       Return {@code (bestId, "merged")}.</li>
     *   <li>Otherwise: upsert the new entry via {@code doUpsert}.
     *       Return {@code (rowId, "inserted")}.</li>
     * </ol>
     *
     * @return {@code long[2]} where {@code [0]} is the row id and
     *         {@code [1]} is {@code 0L} for inserted or {@code 1L} for merged.
     */
    public long[] putOrMerge(String tenant,
                             String project,
                             String title,
                             String content,
                             String tags,
                             String session,
                             String agent,
                             Integer ttlDays,
                             double minSimilarity) {
        return tenantScope.withTenant(tenant, ctx -> {
            Set<String> newWords = contentWords(content);
            if (!newWords.isEmpty()) {
                // Scan all project entries except same-title (identity upsert path)
                // RDR-207 (bead .3/.4): a quarantined row is never a merge target.
                var existing = ctx.selectFrom(MEMORY)
                                  .where(MEMORY.PROJECT.eq(project)
                                      .and(MEMORY.TITLE.ne(title))
                                      .and(NOT_QUARANTINED).and(IdentityLine.notFenced())) // RDR-253: never a fenced entry
                                  .fetch();
                long bestId = -1L;
                double bestJaccard = 0.0;
                String bestContent = "";

                for (var row : existing) {
                    Set<String> ew = contentWords(row.getContent() != null ? row.getContent() : "");
                    if (ew.isEmpty()) continue;
                    Set<String> union = new java.util.HashSet<>(newWords);
                    union.addAll(ew);
                    Set<String> inter = new java.util.HashSet<>(newWords);
                    inter.retainAll(ew);
                    double j = (double) inter.size() / union.size();
                    if (j > bestJaccard) {
                        bestJaccard = j;
                        bestId = row.getId();
                        bestContent = row.getContent() != null ? row.getContent() : "";
                    }
                }

                if (bestId >= 0 && bestJaccard >= minSimilarity) {
                    OffsetDateTime now = OffsetDateTime.now(ZoneOffset.UTC);
                    String ts = UTC_SECOND.format(now);
                    String merged = bestContent
                        + "\n\n<!-- merged from " + escapeHtmlAttr(title) + " @ " + ts
                        + " (jaccard=" + String.format("%.2f", bestJaccard) + ") -->\n"
                        + content;
                    ctx.update(MEMORY)
                       .set(MEMORY.CONTENT,   merged)
                       .set(MEMORY.TIMESTAMP, now)
                       .set(MEMORY.IDENTITY,  (String) null) // RDR-253: the handler re-stamps for a token
                       .where(MEMORY.ID.eq(bestId))
                       .execute();
                    return new long[]{bestId, 1L}; // 1 = merged
                }
            }
            // Normal upsert
            long rowId = doUpsert(ctx, tenant, project, title, content, tags, session, agent, ttlDays);
            return new long[]{rowId, 0L}; // 0 = inserted
        });
    }

    // ── Result type for resolve ────────────────────────────────────────────────

    /**
     * Return value for {@link #resolveTitle}: either a unique match or a list of candidates.
     */
    public record ResolveResult(MemoryRecord entry, List<MemoryRecord> candidates) {}

    // ── Private helpers ────────────────────────────────────────────────────────

    /**
     * Stopwords shared with Python {@code MemoryStore._STOPWORDS} for Jaccard computation.
     */
    private static final java.util.Set<String> STOPWORDS = java.util.Set.of(
        "the", "a", "an", "in", "of", "for", "to", "and", "or", "is", "are", "was",
        "it", "that", "this", "with", "on", "at", "by", "from", "as", "be", "not"
    );

    /** Compute lowercased content word set for Jaccard (mirrors Python _content_words). */
    private static Set<String> contentWords(String text) {
        if (text == null || text.isBlank()) return java.util.Set.of();
        Set<String> words = new java.util.HashSet<>();
        for (String w : text.split("\\s+")) {
            String lower = w.toLowerCase();
            if (lower.length() > 2 && !STOPWORDS.contains(lower)) {
                words.add(lower);
            }
        }
        return words;
    }

    /** Escape {@code '} for embedding in an HTML-comment provenance string. */
    private static String escapeHtmlAttr(String s) {
        return s == null ? "" : s.replace("'", "\\'");
    }

    /**
     * Increment access_count and set last_accessed for a single row.
     * Best-effort: does NOT throw on failure (mirrors Python's SQLITE_BUSY skip).
     */
    private void trackAccess(DSLContext ctx, long id) {
        try {
            ctx.update(MEMORY)
               .set(MEMORY.ACCESS_COUNT, MEMORY.ACCESS_COUNT.add(1))
               .set(MEMORY.LAST_ACCESSED, OffsetDateTime.now(ZoneOffset.UTC))
               .where(MEMORY.ID.eq(id))
               .execute();
        } catch (Exception e) {
            log.debug("event=access_tracking_skipped id={} reason={}", id, e.getMessage());
        }
    }

    /**
     * Batch-increment access_count and set last_accessed for multiple rows.
     * Best-effort: does NOT throw on failure.
     */
    static void batchTrackAccess(DSLContext ctx, List<Long> ids) {
        if (ids.isEmpty()) return;
        try {
            ctx.update(MEMORY)
               .set(MEMORY.ACCESS_COUNT, MEMORY.ACCESS_COUNT.add(1))
               .set(MEMORY.LAST_ACCESSED, OffsetDateTime.now(ZoneOffset.UTC))
               .where(MEMORY.ID.in(ids))
               .execute();
        } catch (Exception e) {
            log.debug("event=batch_access_tracking_skipped count={} reason={}", ids.size(), e.getMessage());
        }
    }

    /**
     * Fidelity-preserving import for ETL use (bead nexus-gmiaf.8, RDR-152 P1.8).
     *
     * <p>Unlike {@link #upsert}, which stamps {@code timestamp=now()} and resets
     * {@code access_count=0}, this method copies the source row's
     * {@code timestamp}, {@code access_count}, and {@code last_accessed} verbatim.
     *
     * <p>ON CONFLICT (tenant_id, project, title) DO UPDATE propagates the source
     * values for ALL fields including timestamp/access_count/last_accessed via
     * {@code EXCLUDED.*} semantics — so re-running the ETL with the same source
     * data is a no-op, and running it after a source content change applies the
     * new content while preserving the source timestamp.
     *
     * <p>Still routes through {@link TenantScope#withTenant} so RLS and tenant
     * stamping are enforced identically to normal upserts.
     *
     * @param tenant       tenant to stamp (DEFAULT_TENANT for single-tenant SQLite migration)
     * @param project      source project namespace
     * @param title        source entry title (upsert key with project)
     * @param content      source entry content
     * @param tags         source tags; null normalised to ""
     * @param session      source session (may be null)
     * @param agent        source agent (may be null)
     * @param ttlDays      source TTL in days (may be null)
     * @param timestamp    source creation timestamp (non-null; required for fidelity)
     * @param accessCount  source access count (0 if never accessed)
     * @param lastAccessed source last-accessed timestamp (null when source value was "")
     * @return the id of the inserted/updated row
     */
    public long importRow(String tenant,
                          String project,
                          String title,
                          String content,
                          String tags,
                          String session,
                          String agent,
                          Integer ttlDays,
                          OffsetDateTime timestamp,
                          int accessCount,
                          OffsetDateTime lastAccessed) {
        return tenantScope.withTenant(tenant, ctx -> doImport(
                ctx, tenant, project, title, content, tags, session, agent,
                ttlDays, timestamp, accessCount, lastAccessed));
    }

    /**
     * One row of a fidelity-preserving batch import. Tags null → "" (matches
     * {@link #doImport}); fidelity fields (timestamp/accessCount/lastAccessed)
     * are written verbatim.
     */
    public record ImportRow(String project, String title, String content, String tags,
                            String session, String agent, Integer ttlDays,
                            OffsetDateTime timestamp, int accessCount,
                            OffsetDateTime lastAccessed) {}

    /**
     * RDR-176 P3 (Gap 1, bead nexus-t9rmg.18): fidelity-preserving BULK import.
     *
     * <p>Collapses a batch of rows to ONE round-trip and ONE Postgres statement:
     * a single multi-row {@code INSERT ... ON CONFLICT (tenant_id, project, title)
     * DO UPDATE SET … = EXCLUDED.*} inside ONE {@link TenantScope#withTenant}
     * transaction — so the RLS GUC ({@code nexus.tenant}) is set ONCE per batch,
     * not once per row, and the whole batch commits or rolls back atomically
     * (idempotent re-run on rollback). The ON CONFLICT clause matches the
     * per-row {@link #doImport} exactly: content fields propagate from EXCLUDED,
     * fidelity fields (timestamp/access_count/last_accessed) copy verbatim.
     *
     * <p>Mirrors {@code ChashRepository.upsertMany}. Empty batch is a no-op.
     * Client-side batching keeps each call ≤ the per-write quota.
     *
     * @return the number of rows submitted (== rows.size()).
     */
    public int importBatch(String tenant, List<ImportRow> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        return tenantScope.withTenant(tenant, ctx -> {
            var insert = ctx.insertInto(MEMORY,
                    MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE, MEMORY.CONTENT,
                    MEMORY.TAGS, MEMORY.SESSION, MEMORY.AGENT, MEMORY.TIMESTAMP,
                    MEMORY.TTL_DAYS, MEMORY.ACCESS_COUNT, MEMORY.LAST_ACCESSED);
            var step = insert.values(
                    tenant, rows.get(0).project(), rows.get(0).title(), rows.get(0).content(),
                    rows.get(0).tags() != null ? rows.get(0).tags() : "", rows.get(0).session(),
                    rows.get(0).agent(), rows.get(0).timestamp(), rows.get(0).ttlDays(),
                    rows.get(0).accessCount(), rows.get(0).lastAccessed());
            for (int i = 1; i < rows.size(); i++) {
                ImportRow r = rows.get(i);
                step = step.values(
                        tenant, r.project(), r.title(), r.content(),
                        r.tags() != null ? r.tags() : "", r.session(), r.agent(),
                        r.timestamp(), r.ttlDays(), r.accessCount(), r.lastAccessed());
            }
            step.onConflict(MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE)
                .doUpdate()
                .set(MEMORY.CONTENT,       excluded(MEMORY.CONTENT))
                .set(MEMORY.TAGS,          excluded(MEMORY.TAGS))
                .set(MEMORY.SESSION,       excluded(MEMORY.SESSION))
                .set(MEMORY.AGENT,         excluded(MEMORY.AGENT))
                .set(MEMORY.TTL_DAYS,           excluded(MEMORY.TTL_DAYS))
                .set(MEMORY.TIMESTAMP,     excluded(MEMORY.TIMESTAMP))
                .set(MEMORY.ACCESS_COUNT,  excluded(MEMORY.ACCESS_COUNT))
                .set(MEMORY.LAST_ACCESSED, excluded(MEMORY.LAST_ACCESSED))
                // RDR-207 (bead .4): a write naming an existing title is a decision to keep it, so the
                // conflict branch clears both quarantine stamps (and, RDR-253, the identity stamp).
                .set(IdentityLine.overwriteClears())
                .execute();
            log.debug("event=memory_import_batch tenant={} rows={}", tenant, rows.size());
            return rows.size();
        });
    }

    private long doImport(DSLContext ctx,
                          String tenant,
                          String project,
                          String title,
                          String content,
                          String tags,
                          String session,
                          String agent,
                          Integer ttlDays,
                          OffsetDateTime timestamp,
                          int accessCount,
                          OffsetDateTime lastAccessed) {
        String normalizedTags = tags != null ? tags : "";

        var result = ctx.insertInto(MEMORY)
                        .set(MEMORY.TENANT_ID,    tenant)
                        .set(MEMORY.PROJECT,      project)
                        .set(MEMORY.TITLE,        title)
                        .set(MEMORY.CONTENT,      content)
                        .set(MEMORY.TAGS,         normalizedTags)
                        .set(MEMORY.SESSION,      session)
                        .set(MEMORY.AGENT,        agent)
                        .set(MEMORY.TIMESTAMP,    timestamp)
                        .set(MEMORY.TTL_DAYS,          ttlDays)
                        .set(MEMORY.ACCESS_COUNT, accessCount)
                        .set(MEMORY.LAST_ACCESSED, lastAccessed)
                        .onConflict(MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE)
                        .doUpdate()
                        // Content fields: propagate source values (idempotent on same data,
                        // applies source mutations on re-run)
                        .set(MEMORY.CONTENT,       excluded(MEMORY.CONTENT))
                        .set(MEMORY.TAGS,          excluded(MEMORY.TAGS))
                        .set(MEMORY.SESSION,       excluded(MEMORY.SESSION))
                        .set(MEMORY.AGENT,         excluded(MEMORY.AGENT))
                        .set(MEMORY.TTL_DAYS,           excluded(MEMORY.TTL_DAYS))
                        // Fidelity fields: copy verbatim from source (not now(), not 0)
                        .set(MEMORY.TIMESTAMP,     excluded(MEMORY.TIMESTAMP))
                        .set(MEMORY.ACCESS_COUNT,  excluded(MEMORY.ACCESS_COUNT))
                        .set(MEMORY.LAST_ACCESSED, excluded(MEMORY.LAST_ACCESSED))
                        // RDR-207 (bead .4): a write naming an existing title is a decision to keep it, so the
                        // conflict branch clears both quarantine stamps (and, RDR-253, the identity stamp).
                        .set(IdentityLine.overwriteClears())
                        .returning(MEMORY.ID)
                        .fetchOne();

        long id = result != null ? result.getId() : -1L;
        log.debug("event=memory_import tenant={} project={} title={} id={}", tenant, project, title, id);
        return id;
    }

    private long doUpsert(DSLContext ctx,
                           String tenant,
                           String project,
                           String title,
                           String content,
                           String tags,
                           String session,
                           String agent,
                           Integer ttlDays) {
        OffsetDateTime now = OffsetDateTime.now();

        /*
         * ON CONFLICT (tenant_id, project, title): the correct upsert key per
         * the .5 changelog comment.  Using (project, title) alone would bypass
         * tenant_id and allow cross-tenant row collisions.
         */
        // Normalize tags: always store "" not NULL so Python callers can do entry["tags"]
        // without a .get("tags", "") default — matches SQLite column default ''.
        String normalizedTags = tags != null ? tags : "";

        var result = ctx.insertInto(MEMORY)
                        .set(MEMORY.TENANT_ID,    tenant)
                        .set(MEMORY.PROJECT,      project)
                        .set(MEMORY.TITLE,        title)
                        .set(MEMORY.CONTENT,      content)
                        .set(MEMORY.TAGS,         normalizedTags)
                        .set(MEMORY.SESSION,      session)
                        .set(MEMORY.AGENT,        agent)
                        .set(MEMORY.TIMESTAMP,    now)
                        .set(MEMORY.TTL_DAYS,          ttlDays)
                        .set(MEMORY.ACCESS_COUNT, 0)
                        .onConflict(MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE)
                        .doUpdate()
                        .set(MEMORY.CONTENT,      content)
                        .set(MEMORY.TAGS,         normalizedTags)
                        .set(MEMORY.SESSION,      session)
                        .set(MEMORY.AGENT,        agent)
                        .set(MEMORY.TIMESTAMP,    now)
                        .set(MEMORY.TTL_DAYS,          ttlDays)
                        // RDR-207 (bead .4): a write naming an existing title is a decision to keep it, so the
                        // conflict branch clears both quarantine stamps (and, RDR-253, the identity stamp).
                        .set(IdentityLine.overwriteClears())
                        .returning(MEMORY.ID)
                        .fetchOne();

        long id = result != null ? result.getId() : -1L;
        log.debug("event=memory_upsert tenant={} project={} title={} id={}", tenant, project, title, id);
        return id;
    }
}
