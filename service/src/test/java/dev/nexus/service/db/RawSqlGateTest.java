// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
// owner: engine
// guards: nexus-xtmtf, nexus-mzuj9; service/src/main/java
// class: U
package dev.nexus.service.db;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Stream;

/**
 * House-rule gate (nexus-xtmtf, widened by nexus-mzuj9): NO raw string-SQL
 * ANYWHERE in {@code service/src/main} — neither statement EXECUTION
 * ({@code ctx.execute(...)}, JDBC {@code executeQuery}/{@code executeUpdate})
 * NOR read-side FETCH ({@code ctx.fetch("...")}, {@code ctx.fetchOne("...")},
 * {@code ctx.fetchAny("...")}, {@code ctx.resultQuery(...)}). jOOQ generates
 * the DSL for these schemas; every call site uses it, full stop — this is a
 * house rule (Hal, 2026-07-03/04), not a style preference.
 *
 * <p>The bootstrap-JDBC file-level whitelist that predated this bead is
 * GONE: {@code HealthHandler}/{@code VersionHandler}/{@code PoolerModeCheck}
 * now route their reads through {@code DSL.using(connection)} like every
 * other call site (nexus-mzuj9 phase (c)).
 *
 * <p><b>STATEMENT-GRANULAR (nexus-4okz4 increment 5, replacing the former
 * method-granular sanction):</b> the escape hatch used to be method-scoped —
 * ANY raw {@code execute()}/{@code fetch()} match found anywhere inside a
 * sanctioned method's brace-matched body was excused, regardless of what it
 * was. That let a sanctioned method silently SHELTER a brand-new, unrelated
 * raw statement added later (exactly how the nexus-11gh6/t76bp arc grew
 * fresh DSL-expressible raw queries inside an already-sanctioned region,
 * fixed same-day under the nexus-4okz4 directive). {@link #SANCTIONED_STATEMENTS}
 * replaces the old method-name allowlist with an explicit per-method
 * MULTISET of the exact canonical statement texts permitted (whitespace-
 * collapsed source from the {@code .execute(}/{@code .fetch(} call through
 * its matching close paren, with an expected occurrence count). A match
 * inside a registered method's region is excused ONLY when its own
 * canonical text is in that method's declared multiset AND has not already
 * been consumed by an earlier match in the same scan — a NEW or DIFFERENT
 * raw statement in the same method, or one extra occurrence of an
 * already-declared statement, is flagged as {@code UNSANCTIONED STATEMENT}
 * even though the method name itself is registered. The reverse direction
 * is checked too: a declared statement that no longer appears (or appears
 * fewer times than declared) is flagged as a {@code STALE SANCTIONED
 * FINGERPRINT} — an allowlist entry cannot silently rot into meaninglessness
 * the way a method-granular one could. See {@link #scan} and
 * {@link #statementGranular_newStatementInSanctionedMethod_isFlagged} /
 * {@link #statementGranular_staleFingerprintNeverMatched_isFlagged} for the
 * falsification proof of both directions.
 *
 * <p><b>SCOPE OF THE "cannot shelter new raw statements" GUARANTEE</b>
 * (nexus-8emxy, critic Critical on increment 5's first review pass,
 * 2026-08-09): the guarantee above is real but bounded to what {@link
 * #RAW_EXECUTE} can SEE — a LITERAL {@code .execute(}/{@code .fetch(}
 * -family call. It does NOT extend to raw SQL assembled DYNAMICALLY (a
 * {@code StringBuilder} chain across many lines, runtime-varying
 * WHERE-predicate loops) and funneled through a NAMED PRIVATE WRAPPER
 * method rather than a literal call.
 *
 * <p><b>HISTORY (nexus-8emxy, 2026-08-09 through 2026-08-21; RETIRED nexus-zrcj7
 * step 4, 2026-09-03):</b> exactly one such wrapper ever existed in this codebase
 * — {@code PgVectorRepository.rawVectorFetch(ctx, sql, binds)}, called BY NAME
 * from {@code searchWithTokens}/{@code hybridSearch}, which {@code RAW_EXECUTE}
 * could not match at all (confirmed empirically: appending an entirely new
 * raw-SQL predicate to {@code searchWithTokens}'s {@code StringBuilder} produced
 * ZERO gate signal). Two mechanisms closed it: a whole-method-body sentinel map
 * (the exact canonical body text of every raw-SQL-assembling method, so ANY
 * edit — not just a new statement — forced a reviewed registration update) and
 * a companion wrapper-call-site scan (found every invocation of the wrapper's
 * own name and required its enclosing method to already be sentineled, so a
 * brand-new caller failed loud instead of producing zero signal). Both {@code
 * searchWithTokens} and {@code hybridSearch} are retired onto generated jOOQ
 * function tables (nexus-zrcj7 step 1: {@code plain_search_<dim>}/{@code
 * text_gated_search_<dim>}, vectors-009/011) — {@code rawVectorFetch} itself is
 * deleted, {@link #wrapperCallSites_realPgVectorRepository_zeroRawVectorFetchCallSitesRemain}
 * pins that zero call sites remain in the real tree, and both maps (having had
 * exactly one entry between them, now gone) were deleted outright at step 4
 * rather than kept as permanently-empty machinery — recoverable from git
 * history at the commit immediately preceding the deletion if a future raw-SQL-
 * assembling wrapper ever needs this same shape of proof again. {@link
 * #wrapperCallSites} survives as the one piece of that mechanism with an
 * independent, standalone use.
 *
 * <p><b>DSL-TEMPLATE SCAN (nexus-zrcj7 step 4, 2026-09-03; closes a residual
 * documented by nexus-8emxy's 2026-08-21 critique):</b> jOOQ's plain-SQL-template
 * overloads — {@code DSL.field("...", Class, binds...)}, {@code
 * DSL.condition("...", binds...)}, {@code DSL.query("...")}, {@code
 * DSL.table("...", binds...)} — parse a Java string as raw SQL text and were
 * invisible to every check above (none of them anchor on this call shape at
 * all). A census at the time (2026-08-21) found 67 call sites across 5 files
 * taking an immediate string-literal first argument to one of these methods:
 * 60 were bare identifier references with no space or operator (e.g. {@code
 * DSL.field("EXCLUDED.name", String.class)}, the Postgres {@code ON CONFLICT}
 * pseudo-table, hardcoded and never runtime-varying) and left alone; the
 * remaining handful genuinely assembled SQL text (an operator or a
 * space-separated function call, e.g. {@code "metadata ->> {0}"} or {@code
 * "GREATEST(a, b)"}) and were converted onto typed DSL this same step (see
 * {@link #EXEMPTION_REGISTRY}'s javadoc for what, if anything, remains
 * unconverted). {@link #scanDslTemplates} / {@link #looksLikeAssembledSql} close
 * this gap going forward — see {@link #noRawSqlDslTemplatesInMainOrTestSources}.
 *
 * <p><b>KNOWN RESIDUAL — a call shape this gate still does not scan.</b>
 * {@link #wrapperCallSites} matches direct invocations ({@code name(...)}) via
 * a {@code \bname\s*\(} pattern; a method reference to a raw-SQL wrapper
 * ({@code this::wrapperName} or {@code SomeClass::wrapperName} passed where a
 * functional interface is expected) has no {@code (} immediately following the
 * name and does not match at all. No such reference exists in the codebase
 * today; if one is ever introduced calling a raw-SQL-assembling wrapper, it
 * would be invisible to this gate.
 *
 * <p>Each sanctioned method's REGISTRATION (a key in {@link
 * #SANCTIONED_STATEMENTS}) still needs a {@code // SANCTIONED RAW
 * (nexus-mzuj9): <why>} comment at its definition site (auditable, not
 * silent). One method carries a registration with a genuinely EMPTY
 * statement multiset — {@code ChashRepository.lookup} — see its entry below
 * for why: it is a real, deliberate raw-SQL primitive, but this gate's
 * execute/fetch-call-shape detector structurally never observes a matching
 * call site inside the method's OWN body (its argument is a named constant,
 * not a literal, which evades the name-based heuristic above — a
 * pre-existing, documented KNOWN RESIDUAL). NOT kept for detection speed — a
 * registered zero-fingerprint entry and no entry at all behave IDENTICALLY
 * at scan time (both fail any future literal match immediately). Kept
 * instead because the registration is this class's own documented
 * AUDIT-TRAIL invariant — "a handful of read sites genuinely cannot be
 * expressed as typed jOOQ DSL... named here explicitly" (this class's own
 * top-level javadoc; see also {@link #EXEMPTION_REGISTRY}, the same
 * inventory promoted to a checked structure at step 4).
 */
class RawSqlGateTest {

    /** String-SQL execution AND fetch shapes, matched across line breaks (review
     * finding: the per-line scan was evadable by a newline after the
     * paren). Covers {@code .execute("...")}, {@code .execute(sql...)},
     * {@code .execute(new StringBuilder...)}, {@code ctx.query("...")}
     * (jOOQ's raw-SQL query builder), JDBC
     * {@code executeQuery("...")/executeUpdate("...")}, and the fetch-side
     * siblings {@code .fetch("...")/.fetch(sql...)},
     * {@code .fetchOne("...")/.fetchOne(sql...)},
     * {@code .fetchAny("...")/.fetchAny(sql...)},
     * {@code .resultQuery("...")/.resultQuery(sql...)} (nexus-rfx2j: the
     * sql/SQL-prefix branch used to be missing here, an asymmetry with its
     * four siblings above -- closed so a future sql-prefixed resultQuery
     * call is caught the same way a sql-prefixed execute/fetch call is).
     * A bare {@code .execute()}/{@code .fetch()}/{@code .fetchOne()} (jOOQ DSL
     * terminal, no string/variable argument) does not match.
     *
     * <p>nexus-zrcj7 step 4 (Sam's no-SQL-strings-in-Java directive, widened scan
     * deliverable): added {@code .prepareStatement("...")/.prepareStatement(sql...)} --
     * raw JDBC's SQL-TEXT-BEARING call. {@code Connection.createStatement()} itself never
     * carries SQL text (the text arrives on the SUBSEQUENT {@code .execute("...")}/
     * {@code .executeQuery("...")}/{@code .executeUpdate("...")} call against the
     * returned {@code Statement}, already covered by the alternatives above), but
     * {@code PreparedStatement}'s SQL text is bound once, at {@code prepareStatement(...)}
     * itself, and its later {@code .executeQuery()}/{@code .executeUpdate()} calls take
     * NO string argument at all -- structurally invisible to every alternative above
     * before this addition (confirmed empirically: {@code SchemaMigrator}'s three
     * {@code conn.prepareStatement("...")} call sites -- all three now either
     * SANCTIONED_STATEMENTS-registered ({@code preflightChashConstraints}) or converted
     * onto typed DSL ({@code countChangelogRowsSince}, this same review round -- see
     * {@link #EXEMPTION_REGISTRY} for the surviving exemption set) -- produced ZERO gate
     * signal before this addition).
     *
     * <p>nexus-zrcj7 step 4 review follow-up (critic, T2 [24235]): added jOOQ's plain-SQL
     * predicate/sort overloads -- {@code .where("...", binds...)}, {@code .and("...",
     * binds...)}, {@code .or("...", binds...)}, {@code .having("...", binds...)}, {@code
     * .orderBy("...")}. Each has a TYPED sibling overload taking a {@code Condition}/
     * {@code Field}/{@code SortField} argument, never a bare string literal -- the
     * anchor's immediate-quote requirement matches only the raw-string form, so a typed
     * call like {@code .where(TABLE.COL.eq(1))} never matches at all (see the pos/neg
     * synthetic pairs at {@link #rawExecute_whereRawStringOverload_isFlagged} and its four
     * siblings).
     *
     * KNOWN RESIDUAL (accepted, documented per critique): a raw SQL
     * string bound to a variable NOT prefixed "sql" and passed to
     * .execute(var)/.fetch(var) evades the name heuristic — jOOQ's legitimate
     * .execute(Query)/.fetch(Field...) overloads make a match-any-identifier
     * rule false-positive on typed DSL usage, so the heuristic stays
     * name-based.
     *
     * <p>nexus-cbo4a batch 8 (GATE BLIND SPOT closed, critique T2 [24685]):
     * {@code .executeQuery(}/{@code .executeUpdate(}/{@code .query(} used to
     * require an IMMEDIATE string literal — the only three shapes in this
     * whole alternation without the {@code sql|SQL|new StringBuilder}
     * identifier alternation every sibling shape already carried. That made
     * JDBC's {@code st.executeQuery(sql)} — the one raw-execute call inside a
     * local wrapper like {@code count(Connection, String sql)}/{@code
     * query(Connection, String sql)}/{@code exec(Connection, String sql)} —
     * structurally invisible, which is how 49 catalog-read call sites behind
     * two such wrappers went uncounted through all of batch 7 (see the
     * critique). Widened to match the same three-way alternation as every
     * other branch. This closes only the WRAPPER'S OWN internal call; see
     * {@link #LOCAL_SQL_WRAPPER_DECL}/{@link #localSqlWrapperNames} below for
     * the call-site half (a wrapper invoked with a literal SQL string is the
     * actual raw-SQL text, not the wrapper's generic plumbing). */
    private static final Pattern RAW_EXECUTE = Pattern.compile(
        "(\\.execute\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.query\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.execute(Query|Update)\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.fetch\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.fetchOne\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.fetchAny\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.fetchValue\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.resultQuery\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.prepare(Statement|Call)\\(\\s*(\"|sql|SQL|new StringBuilder)"   // prepareCall: nexus-f3yqd.2.13, the CALL sink counted too
        + "|\\.where\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.and\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.or\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.having\\(\\s*(\"|sql|SQL|new StringBuilder)"
        + "|\\.orderBy\\(\\s*(\"|sql|SQL|new StringBuilder))",
        Pattern.DOTALL);


    // ── nexus-zrcj7 step 4 (Sam directive 2026-09-03): the DRAFT, non-enforcing
    //    step-4 exemption-list comment that lived here through steps 1-3 is
    //    PROMOTED to the checked, enforced {@link #EXEMPTION_REGISTRY} below (a
    //    Java structure this class actually reads and verifies, not a sibling doc
    //    comment). Both entries the draft called "convertible, not true exemptions"
    //    (TaxonomyRepository.advanceTopicsIdSequence, TaxonomyCentroidRepository.
    //    annQuery) are CONVERTED this cycle, not carried forward as exemptions;
    //    CatalogRepository's two GREATEST(...) raw-text templates (found by this
    //    cycle's widened DSL-template scan, {@link #scanDslTemplates}) and
    //    PgVectorRepository.metadataCondition's `metadata ->> {0}` accessor +
    //    range-operator template (this class's own KNOWN RESIDUAL history) are
    //    likewise converted, not exempted. See {@link #EXEMPTION_REGISTRY}'s own
    //    javadoc for the resulting checked exemption set and its reduce-only
    //    discipline.

    /**
     * Statement-granular escape hatch (nexus-mzuj9 origin, nexus-4okz4
     * increment 5 tightening): {@code file.java -> {method name ->
     * {canonical statement text -> expected occurrence count}}}. The
     * canonical text is the whitespace-collapsed ORIGINAL source from the
     * matched {@code .execute(}/{@code .fetch(}-family call through its
     * matching close paren (see {@link #statementRegion} /
     * {@link #canonicalStatementText}) — copy it verbatim from a failing
     * run's {@code UNSANCTIONED STATEMENT}/{@code STALE SANCTIONED
     * FINGERPRINT} message rather than hand-transcribing it from the
     * source file, so a reformatting-only change (which the whitespace
     * collapse already tolerates) never produces a spurious diff here.
     */
    private static final Map<String, Map<String, Map<String, Integer>>> SANCTIONED_STATEMENTS =
        Map.ofEntries(
        // ChashRepository.java's "lookup" entry: REMOVED (nexus-p2m1x.34, RDR-229 P4.0 stage B). lookup executed PROBE_SQL, the published
        // name probe over chunks.collection; that column goes in P4.1, so lookup runs ChashRepository.idProbe, a typed join on the
        // collection id, which ChashProbePlanShapeTest explains. A registration for a method with no raw statement is removed outright.
        // PgVectorRepository.java's "rawVectorFetch" entry: REMOVED (nexus-zrcj7,
        // 2026-09-03). rawVectorFetch (the single execution chokepoint for
        // searchWithTokens()/hybridSearch()'s raw SQL) is deleted outright --
        // both callers now go through generated jOOQ function tables
        // (plain_search_<dim>/text_gated_search_<dim>, vectors-009/011) like every
        // other combined-query shape. Per the dead-entry-avoidance discipline this
        // class already established (RekeyOps.java's entry, below), a registration
        // for a deleted method is removed outright, not kept as a no-op.
        //
        // TaxonomyCentroidRepository.java's "annQuery" entry: REMOVED (nexus-zrcj7
        // step 4, 2026-09-03). annQuery's raw ctx.fetch(...) (the pgvector `<=>`
        // distance query, string-concatenated table/column names) is retired onto
        // nexus.taxonomy_ann_query_<dim> (vectors-013), a generated jOOQ function
        // table -- same conversion, same reasoning, and the same dead-entry-
        // avoidance discipline as the rawVectorFetch removal immediately above.
        Map.entry("PgVectorRepository.java", Map.of(
            // SANCTIONED RAW (nexus-wbfpw.4, round-1 fix, code-review Important):
            // manifestLessCensusBounded (the four-argument manifestLessCensus delegates to it with no
            // statement bound, nexus-2x9xa) executes MANIFEST_LESS_CENSUS_SQL, the PUBLISHED
            // statement scripts/sql/manifest_less_census.sql and
            // ManifestLessCensusSqlIdentityTest pin byte-identical to it -- same
            // precedent as ChashRepository#lookup/PROBE_SQL above. EMPTY statement
            // multiset, for the identical reason lookup's is: the constant is
            // passed BY NAME (`ctx.resultQuery(MANIFEST_LESS_CENSUS_SQL, ...)`),
            // and RAW_EXECUTE's name-based heuristic only matches an argument
            // starting with the literal text "sql"/"SQL" -- MANIFEST_LESS_CENSUS_SQL
            // starts with "M", so this call never matches RAW_EXECUTE at all (a
            // documented, pre-existing KNOWN RESIDUAL of the SAME shape as
            // ChashRepository#lookup, not something this bead introduces or is
            // asked to close -- see the round-1 fix's own report for why the
            // RAW_EXECUTE regex is not widened to close the _SQL-suffix blind spot
            // in this change). Registered here anyway so a future LITERAL raw call
            // accidentally added to manifestLessCensusBounded is caught immediately
            // rather than silently inheriting a blanket excuse.
            "manifestLessCensusBounded", Map.of())),
        Map.entry("CatalogRepository.java", Map.of(
            // nexus-zrcj7: acquireIndexRunLock's entry (SANCTIONED RAW,
            // nexus-5xn3k.2 — pg_advisory_xact_lock over a hashtext'd
            // (tenant, doc_id) key) is REMOVED here: the method was retired
            // from a raw ctx.execute(...) onto the same typed
            // DSL.function(...) composition acquireSweepGateShared/
            // acquireSweepGateExclusive already use, so it no longer
            // matches RAW_EXECUTE at all — leaving the entry would be a
            // STALE SANCTIONED FINGERPRINT.
            //
            // SANCTIONED RAW (RDR-191 Phase 5, nexus-o8dil.29): SET CONSTRAINTS is
            // PostgreSQL transaction-control syntax with no jOOQ typed-DSL form —
            // same category as SchemaMigrator's NO FORCE/FORCE ROW LEVEL SECURITY
            // entry below (verified again, nexus-zrcj7: no matching jOOQ 3.21 DSL
            // method found via Context7). Deferred-constraint fix for
            // deleteCollectionTxn's chunk-before-manifest ordering under
            // fk_catalog_chunks_chunk (class-B site 2 — see the method's own
            // javadoc for the full derivation). Schema-qualified nexus-cbo4a batch 9
            // item 1: the constraint name was UNQUALIFIED and resolved via
            // search_path -- exactly the reliance the role-level search_path
            // deletion was meant to surface (full Java suite run against the
            // deletion caught it: CatalogDeleteCollectionCascadeTest,
            // CatalogHandlerDeleteTest, ManifestChunkFkTest,
            // RdrO8dil7GlobalManifestAntiJoinTest, StagingPromoteOpsIntegrationTest
            // all failed with "constraint ... does not exist" until qualified).
            "deferManifestChunkFk", Map.of(
                ".execute(\"SET CONSTRAINTS nexus.fk_catalog_chunks_chunk DEFERRED\")", 1))),
        Map.entry("PoolerModeCheck.java", Map.of(
            // `SHOW CONFIG` is a PgBouncer admin-console meta-command, not SQL against any
            // table/schema — no jOOQ DSL form exists (no bind params, no fixed column set).
            "fetchShowConfig", Map.of(
                ".fetch(\"SHOW CONFIG\")", 1))),
        // RekeyOps.java + ChashSqlIdioms.java's refreshAliasStats/
        // contentCollapseDelete entries: REMOVED at nexus-lgdel.l1. RekeyOps
        // is deleted outright (its only caller, the client chash_rekey
        // upgrade rung, is deleted in the same commit family). refreshAliasStats
        // and contentCollapseDelete are deleted from ChashSqlIdioms.java —
        // both existed solely to serve RekeyOps.rekey() and
        // StagingPromoteOps.promoteCollection's now-deleted alias-stats
        // refresh call; nothing in the surviving codebase calls either.
        // Per the dead-entry-avoidance discipline already established here
        // (increments 3-4 removed StagingHandler.java/ChashCensus.java/
        // StagingPromoteOps.java's entries the same way), a registration
        // for a deleted method is removed outright rather than kept as a
        // no-op.
        Map.entry("SchemaMigrator.java", Map.of(
            // nexus-c4143 root fix: pg_constraint is a Postgres SYSTEM CATALOG (jOOQ
            // codegen only covers the nexus/t1 application schemas, no generated table
            // exists for pg_catalog), and ALTER TABLE ... {NO} FORCE ROW LEVEL SECURITY
            // is DDL jOOQ has no typed-DSL form for at all. Two DISTINCT ALTER TABLE
            // statements (NO FORCE / FORCE), each executed once per loop iteration over
            // CHASH_LEN_CONSTRAINTS at runtime but appearing exactly once each in the
            // SOURCE — the fingerprint is a source-level construct, not a runtime count.
            // nexus-zrcj7 step 4 (widened-scan follow-up): the method's two
            // conn.prepareStatement("...") reads (existsNotValid probe against
            // pg_constraint; the pre-fix violatingCount COUNT against the target table)
            // were structurally invisible to RAW_EXECUTE before this cycle's
            // .prepareStatement(...) alternative was added (this class's own KNOWN
            // RESIDUAL history) -- both are the SAME bootstrap-JDBC-Connection /
            // system-catalog category as the rest of this method and SchemaMigrator's
            // other entries, registered here rather than left invisible.
            "preflightChashConstraints", Map.of(
                ".execute(\"ALTER TABLE nexus.\" + table + \" NO FORCE ROW LEVEL SECURITY\")", 1,
                ".execute(\"ALTER TABLE nexus.\" + table + \" FORCE ROW LEVEL SECURITY\")", 1,
                ".prepareStatement( \"SELECT NOT convalidated FROM pg_constraint WHERE conname = ?\")", 1,
                ".prepareStatement( \"SELECT COUNT(*) FROM nexus.\" + table + \" WHERE length(chash) != 32\")", 1))),
        Map.entry("AspectQueueDrain.java", Map.of(
            // nexus-hbnml: the owner-side census of the retired aspect queue table counts every tenant's rows with
            // FORCE ROW LEVEL SECURITY off, in a transaction it rolls back. The toggle is DDL with no jOOQ
            // typed-DSL form, the same category as WalkLockPreflight.tenants below.
            "readOn", Map.of(
                ".execute(\"ALTER TABLE nexus.\" + table + \" NO FORCE ROW LEVEL SECURITY\")", 1))),
        Map.entry("WalkLockPreflight.java", Map.of(
            // nexus-vxmcl: the lock preflight counts the walk's tenants with FORCE ROW LEVEL SECURITY off on
            // nexus.chunks and nexus.taxonomy_centroids, in a transaction it rolls back. The toggle is DDL with
            // no jOOQ typed-DSL form, the same category as preflightChashConstraints above.
            "tenants", Map.of(
                ".execute(\"ALTER TABLE nexus.\" + table + \" NO FORCE ROW LEVEL SECURITY\")", 1))),
        // SchemaMigrator.java's "migrate" entry: REMOVED (nexus-zrcj7 step 4 critic
        // follow-up, T2 [24242]). The SET TIME ZONE 'UTC' statement is retired onto
        // its Postgres-documented equivalent, set_config('TimeZone', 'UTC', false),
        // called through DSL.using(conn, SQLDialect.POSTGRES) -- same conversion
        // shape and same dead-entry-avoidance discipline as the removal below.
        //
        // SchemaMigrator.java's "countChangelogRows"/"serverNow"/"countChangelogRowsSince"
        // entries: REMOVED (nexus-zrcj7 step 4 review follow-up, critic T2 [24235]). All
        // three retired onto DSL.using(conn, SQLDialect.POSTGRES) over the SAME bare
        // bootstrap Connection -- the architectural constraint (no DSLContext exists yet)
        // never actually precluded typed DSL, since jOOQ wraps any plain Connection. See
        // SchemaMigrator.java's own comment at these three methods for the full derivation.
        // TaxonomyRepository.java's "advanceTopicsIdSequence" entry: REMOVED
        // (nexus-zrcj7 step 4, 2026-09-03). Retired onto typed jOOQ DSL --
        // DSL.function("setval"/"pg_get_serial_sequence", ...) + DSL.greatest(...)
        // + a type-safe field(Select) scalar subquery over DSL.table(DSL.name(...))
        // -- same dead-entry-avoidance discipline as the removals above.
        Map.entry("TenantScope.java", Map.of(
            // SANCTIONED RAW (nexus-0ys55): VACUUM is PostgreSQL maintenance syntax
            // with no jOOQ typed-DSL form at all — same category as ChashSqlIdioms'
            // refreshAliasStats ANALYZE call above. Table names are validated
            // against a fixed allowlist (VACUUM_ALLOWED_TABLES) before the string is
            // built, so the concatenation is not an injection surface. Single-homed:
            // CatalogRepository#purgeTrash's post-commit VACUUM step is the only caller.
            "vacuumAnalyze", Map.of(
                ".execute(\"VACUUM (ANALYZE) \" + table)", 1))),
        Map.entry("TenantExportReads.java", Map.of(
            // SANCTIONED RAW (nexus-csayy.2): SET TRANSACTION SNAPSHOT has no typed jOOQ form and no function form, and
            // it must be the FIRST statement of the transaction that imports the export session's snapshot (Postgres
            // refuses it after any query), so it cannot be folded into a later statement. The id is Postgres's own text
            // (pg_export_snapshot), checked against SNAPSHOT_ID before it reaches the statement, so the concatenation
            // is not an injection surface. Plain JDBC Statement.execute, not jOOQ's execute(String). Single-homed:
            // every header and page read of the tenant export goes through importSnapshot.
            "importSnapshot", Map.of(
                ".execute(\"SET TRANSACTION SNAPSHOT '\" + snapshotId + \"'\")", 1))),
        Map.entry("PciBuilderSession.java", Map.of(
            // SANCTIONED RAW (RDR-227, nexus-43ulx.16): CREATE INDEX CONCURRENTLY has no typed jOOQ form and cannot
            // run inside a function or a transaction block, so a SECURITY DEFINER wrapper is out and the builder
            // sends the statement on its own autocommit admin connection. The text is rendered by PostgreSQL's
            // format() with %I and %L (PciBuilderSession.Pass#render), so no identifier or collection is
            // concatenated in Java. Plain JDBC Statement.execute, not jOOQ's execute(String), which would parse
            // the text for bind markers and braces a collection name may contain. Single-homed: Pass#build.
            "runBuild", Map.of(".execute(sql)", 1),
            // SANCTIONED RAW (RDR-227, nexus-43ulx.16): DROP INDEX CONCURRENTLY, same reasons as runBuild.
            // Single-homed: Pass#drop.
            "runDrop", Map.of(".execute(sql)", 1),
            // SANCTIONED RAW (RDR-230, nexus-4lnn1.1.1): COMMENT ON INDEX has no typed jOOQ form. The index's anchor is
            // its comment (RDR-230 Technical Design 1). Same rendering as runBuild: the text comes from PostgreSQL's
            // format() with %I and %L (PciBuilderSession.Pass#render), so no identifier or JSON text is concatenated
            // in Java, and Pass#comment refuses any index that is not a builder index of the leaf before it renders.
            // Plain JDBC Statement.execute for the reason runBuild gives. Single-homed: Pass#comment.
            "runComment", Map.of(".execute(sql)", 1),
            // SANCTIONED RAW (RDR-230, nexus-4lnn1.1.10): REINDEX INDEX CONCURRENTLY has no typed jOOQ form and cannot run
            // inside a function or a transaction block. Same rendering as runBuild (format() with %I on the server), and
            // Pass#reindex refuses any index that is not a builder index on the leaf it names before it renders. Plain
            // JDBC Statement.execute for the reason runBuild gives. Single-homed: Pass#reindex.
            "runReindex", Map.of(".execute(sql)", 1),
            // SANCTIONED RAW (RDR-230, nexus-4lnn1.1.10): VACUUM (ANALYZE) has no typed jOOQ form and cannot run inside a
            // function or a transaction block. Same rendering as runBuild (format() with %I on the server); Pass#vacuum
            // takes only a leaf of the pass's catalog snapshot, never another table. Plain JDBC Statement.execute for the
            // reason runBuild gives. Single-homed: Pass#vacuum, after a bulk-delete REINDEX.
            "runVacuum", Map.of(".execute(sql)", 1))),
        Map.entry("AdminDdlSession.java", Map.of(
            // SANCTIONED RAW (RDR-236 Phase 4 Step 3, nexus-6pfgb.43; shared with nexus-6pfgb.44): ALTER TABLE ... ADD
            // CONSTRAINT ... NOT VALID and VALIDATE CONSTRAINT take a rendered CHECK expression, which has no typed
            // jOOQ form. The text is rendered by PostgreSQL's format() with %I, %L and %s (AdminDdlSession#ddl), so no
            // identifier, key or prefix is concatenated in Java. Plain JDBC Statement.execute, as PciBuilderSession's
            // does. Single-homed: AdminDdlSession#ddl, for the chunk constraints and the catalog TTL CHECK alike.
            "runDdl", Map.of(".execute(sql)", 1))),
        Map.entry("LeafIndexPass.java", Map.of(
            // SANCTIONED RAW (RDR-229 P3.3b, nexus-p2m1x.20): CREATE UNIQUE INDEX CONCURRENTLY, DROP INDEX CONCURRENTLY, ALTER TABLE ...
            // ADD CONSTRAINT UNIQUE (USING INDEX) and ALTER INDEX ... ATTACH PARTITION have no typed jOOQ form, and a concurrent build
            // cannot run inside a function or a transaction block, so the pass sends them on its own autocommit admin connection. The
            // text is rendered by PostgreSQL's format() with %I and %s (LeafIndexPass.Session#ddl) from a literal template and catalog
            // names; the %s column list is a constant of LeafIndexPass.KEYS. Plain JDBC Statement.execute, as PciBuilderSession's and
            // AdminDdlSession's do. Single-homed: Session#ddl.
            "runDdl", Map.of(".execute(sql)", 1))),
        Map.entry("IdUniqueIndexPass.java", Map.of(
            // SANCTIONED RAW (RDR-229 P3.4, nexus-p2m1x.22): CREATE [UNIQUE] INDEX CONCURRENTLY and DROP INDEX CONCURRENTLY have no typed
            // jOOQ form, and a concurrent build cannot run inside a function or a transaction block, so the pass sends them on its own
            // autocommit admin connection. The text is rendered by PostgreSQL's format() with %I and %s (IdUniqueIndexPass#ddl) from a
            // literal template; the %s column list and predicate are constants of IdUniqueIndexPass.SPECS and ArbiterTwins. Plain JDBC
            // Statement.execute, as LeafIndexPass's and PciBuilderSession's do. Single-homed: runDdl.
            "runDdl", Map.of(".execute(sql)", 1))),
        Map.entry("MoveSql.java", Map.of(
            // SANCTIONED RAW (RDR-246, nexus-f3yqd.2.14): a data move's verification query and on_complete are SQL text
            // that a changeset registered in nexus.data_moves (the registry's own columns); the worker runs them and
            // concatenates nothing into them. The verification is a SELECT with the tenant as its one bind parameter and
            // runs in a READ ONLY transaction; on_complete is DDL (VALIDATE CONSTRAINT, DROP COLUMN, renames) that has no
            // typed jOOQ form and runs in the one transaction that also sets completed_at. Single-homed: MoveSql, called
            // from VerifyingFinisher only. countRows delegates to countRowsTimed (nexus-p2m1x.21: the re-check's budget charges the
            // execute alone), which holds the one prepareStatement.
            "countRowsTimed", Map.of(".prepareStatement(sql)", 1),
            "runOnComplete", Map.of(".execute(sql)", 1))),
        Map.entry("PgContainerHelper.java", Map.of(
            // SANCTIONED RAW (nexus-cbo4a batch 10; nexus-clfse.2): runSqlText is the one site of the changeset-replay idiom
            // (PgContainerHelper#replayChangeset / #replayChangesetRollback). It executes ONE product changeset's
            // text, read from the product changelog XML at run time and run verbatim: there is no SQL string in Java.
            // The tests that use it need that exact statement's NOTICE chain (read off the driver's SQLWarning chain;
            // Liquibase's executor closes its Statement and drops it), its role (the caller's connection), and its
            // isolation from the sibling changesets of the same file (a Liquibase run of the file applies them all).
            // A typed or test-changelog re-expression would duplicate the product text (drift) and lose the notices.
            // replayPart now reads the text and hands it to runSqlText; SeedFile#load (nexus-clfse.2) hands it the test
            // resource seed/nexus_seed.sql the same way (pg_temp.nx_seed_* functions, loaded per session, nothing persisted).
            "runSqlText", Map.of(".execute(sql)", 1)))
    );

    /**
     * DSL.inline(...) call sites where the argument is genuinely NOT a
     * compile-time literal but is provably injection-safe by construction
     * anyway (nexus-4okz4 increment 5, item (c) mechanical enforcement):
     * {@code file.java -> {method name -> {exact allowed argument text}}}.
     * Statement-granular by the SAME discipline as {@link
     * #SANCTIONED_STATEMENTS} — a DIFFERENT non-literal expression inside
     * the same allowlisted method still fails; only the EXACT declared
     * expression text is excused.
     */
    private static final Map<String, Map<String, java.util.Set<String>>> INLINE_NONLITERAL_SANCTIONED =
        Map.of(
        "VectorBinding.java", Map.of(
            // SANCTIONED NON-LITERAL INLINE (nexus-4okz4 increment 5): this
            // is jOOQ's own Binding SPI contract — sql() must render an
            // INLINED literal for ParamType.INLINED (debug/EXPLAIN
            // rendering; ordinary query execution takes the bind-variable
            // branch below, never this one). The argument is runtime DATA
            // (an embedding vector), not a fixed protocol constant, so it is
            // a structurally different safety category from THE
            // INLINE-VS-BIND RULE's "UTF8"/"hex" constants — but it is
            // PROVABLY injection-safe: Vector#toString() renders exclusively
            // via StringBuilder.append(float), which for a Java float
            // primitive can only ever produce digits/'.'/'-'/'E'/"Infinity"/
            // "NaN" — no quote, semicolon, or any other SQL metacharacter is
            // reachable through this path by construction, verified against
            // Vector.java's toString() implementation (no user string ever
            // passes through it).
            "sql", java.util.Set.of(
                "v == null ? null : v.toString()")));

    /** Length-preserving blank-out of comment bodies and string/char literal
     * CONTENTS (delimiters kept): offsets and line numbers stay identical to
     * the original source, brace counting cannot be confused by braces inside
     * strings or comments, and the raw-SQL pattern still fires on the kept
     * opening quote. */
    static String blank(String src) {
        char[] out = src.toCharArray();
        int i = 0;
        while (i < out.length) {
            char c = out[i];
            if (c == '/' && i + 1 < out.length && out[i + 1] == '*') {
                int end = src.indexOf("*/", i + 2);
                end = (end < 0) ? out.length : end + 2;
                for (int j = i; j < end; j++) if (out[j] != '\n') out[j] = ' ';
                i = end;
            } else if (c == '/' && i + 1 < out.length && out[i + 1] == '/') {
                while (i < out.length && out[i] != '\n') out[i++] = ' ';
            } else if (c == '"' || c == '\'') {
                char q = c;
                i++;
                while (i < out.length && out[i] != q) {
                    if (out[i] != '\n') out[i] = ' ';
                    if (src.charAt(i) == '\\' && i + 1 < out.length) {
                        i++;
                        if (out[i] != '\n') out[i] = ' ';
                    }
                    i++;
                }
                i++;  // closing quote kept
            } else {
                i++;
            }
        }
        return new String(out);
    }

    /** Comments-only blank (nexus-4okz4 increment 5, item (c)): same
     * traversal as {@link #blank}, but string/char literal CONTENTS are
     * left untouched — the inline-literal classifier below needs to see
     * the actual argument text, not blanked-out spaces. Still
     * length-preserving, still safe against a {@code //}/{@code /*} inside
     * a string literal being misread as a comment start (the traversal
     * skips over string/char bodies verbatim, the same way {@link #blank}
     * does, it just does not overwrite them). */
    static String blankComments(String src) {
        char[] out = src.toCharArray();
        int i = 0;
        while (i < out.length) {
            char c = out[i];
            if (c == '/' && i + 1 < out.length && out[i + 1] == '*') {
                int end = src.indexOf("*/", i + 2);
                end = (end < 0) ? out.length : end + 2;
                for (int j = i; j < end; j++) if (out[j] != '\n') out[j] = ' ';
                i = end;
            } else if (c == '/' && i + 1 < out.length && out[i + 1] == '/') {
                while (i < out.length && out[i] != '\n') out[i++] = ' ';
            } else if (c == '"' || c == '\'') {
                char q = c;
                i++;
                while (i < out.length && out[i] != q) {
                    if (src.charAt(i) == '\\' && i + 1 < out.length) i++;
                    i++;
                }
                i++;  // closing quote
            } else {
                i++;
            }
        }
        return new String(out);
    }

    /** [start, end) body regions of each sanctioned method in *blanked*
     * source: find ``name(`` where the preceding char is not ``.``/ident
     * (a receiver call or longer name), paren-match the signature, require
     * a following ``{``, brace-match the body. Brace-depth truth instead of
     * declaration regexes — nexus-8kbzu: one regex heuristic mis-attributed
     * nested-class and package-private shapes, the widened one matched call
     * sites; neither class of error is possible here. */
    static List<int[]> sanctionedRegions(String blanked, java.util.Set<String> names) {
        List<int[]> regions = new ArrayList<>();
        for (String name : names) {
            Matcher m = Pattern.compile("\\b" + Pattern.quote(name) + "\\s*\\(").matcher(blanked);
            while (m.find()) {
                int before = m.start() - 1;
                if (before >= 0 && (blanked.charAt(before) == '.'
                        || Character.isJavaIdentifierPart(blanked.charAt(before)))) {
                    continue;
                }
                int i = blanked.indexOf('(', m.start());
                int depth = 0;
                while (i < blanked.length()) {
                    char c = blanked.charAt(i);
                    if (c == '(') depth++;
                    else if (c == ')' && --depth == 0) break;
                    i++;
                }
                if (i >= blanked.length()) continue;
                int j = i + 1;
                while (j < blanked.length() && (Character.isWhitespace(blanked.charAt(j))
                        || Character.isJavaIdentifierPart(blanked.charAt(j))
                        || blanked.charAt(j) == ',')) {
                    j++;
                }
                if (j >= blanked.length() || blanked.charAt(j) != '{') continue;
                int braces = 0;
                int k = j;
                while (k < blanked.length()) {
                    char c = blanked.charAt(k);
                    if (c == '{') braces++;
                    else if (c == '}' && --braces == 0) break;
                    k++;
                }
                regions.add(new int[] {j, Math.min(k + 1, blanked.length())});
            }
        }
        return regions;
    }

    /** [start, end) span of ONE matched raw-SQL call statement (nexus-4okz4
     * increment 5): from the RAW_EXECUTE match start through the matching
     * close paren of that same call's argument list, found via paren-depth
     * counting on the (fully) BLANKED text — safe against stray parens
     * inside a string literal, exactly like {@link #sanctionedRegions}. */
    static int[] statementRegion(String blanked, int matchStart) {
        int open = blanked.indexOf('(', matchStart);
        int depth = 0;
        int i = open;
        while (i < blanked.length()) {
            char c = blanked.charAt(i);
            if (c == '(') {
                depth++;
            } else if (c == ')') {
                depth--;
                if (depth == 0) {
                    i++;
                    break;
                }
            }
            i++;
        }
        return new int[] {matchStart, Math.min(i, blanked.length())};
    }

    /** Canonical (whitespace-collapsed) ORIGINAL-source text of a matched
     * statement region (nexus-4okz4 increment 5) — read from the
     * UNBLANKED source (over the SAME offsets {@link #statementRegion}
     * computed on the blanked text; {@link #blank}/{@link #blankComments}
     * are length-preserving so the offsets line up 1:1) so the fingerprint
     * carries the real embedded SQL text, not blanked-out spaces.
     * Whitespace-collapse tolerates pure reformatting without changing the
     * fingerprint. */
    static String canonicalStatementText(String original, int[] region) {
        return original.substring(region[0], Math.min(region[1], original.length()))
            .replaceAll("\\s+", " ")
            .trim();
    }

    /**
     * Local raw-SQL wrapper DECLARATION shape (nexus-cbo4a batch 8): a method
     * taking exactly {@code (Connection <var>, String sql)} or {@code (...,
     * String SQL)} — the convention this test tree uses for its own
     * {@code count}/{@code query}/{@code exec}/{@code rows}/{@code countRows}/
     * {@code runIds}-named helpers that fan a caller-supplied SQL string out
     * through {@code Statement#execute}/{@code executeQuery}/
     * {@code executeUpdate}. Detected by PARAMETER SHAPE, not by name, so a
     * future file's differently-named wrapper is caught the same way — the
     * literal text {@code "Connection <ident>, String sql"} appears only in a
     * declaration's parameter list; a CALL site never repeats the type names.
     * See {@link #localSqlWrapperNames}.
     */
    private static final Pattern LOCAL_SQL_WRAPPER_DECL = Pattern.compile(
        "\\b(\\w+)\\s*\\(\\s*Connection\\s+\\w+\\s*,\\s*String\\s+(?:sql|SQL)\\s*\\)");

    /** Every distinct method name in *blanked* matching {@link
     * #LOCAL_SQL_WRAPPER_DECL} — the local raw-SQL wrapper names declared in
     * this one file. Scoped per-file by construction (the caller always
     * passes one file's blanked source), so there is no cross-file name
     * collision risk between, say, one file's {@code count(Connection,
     * String)} and an unrelated method of the same name elsewhere. */
    static java.util.Set<String> localSqlWrapperNames(String blanked) {
        java.util.Set<String> names = new java.util.LinkedHashSet<>();
        Matcher m = LOCAL_SQL_WRAPPER_DECL.matcher(blanked);
        while (m.find()) {
            names.add(m.group(1));
        }
        return names;
    }

    /** Per-file scan: blank comments/strings -> newline-tolerant raw-SQL
     * pattern -> brace-region method attribution -> per-statement
     * fingerprint validation (nexus-4okz4 increment 5) -> stale-fingerprint
     * sweep -> local-wrapper literal call-site sweep (nexus-cbo4a batch 8,
     * {@link #localSqlWrapperNames}/{@link #wrapperCallSites}). Extracted so
     * the nexus-8kbzu adversarial meta-tests exercise the excusal logic
     * against synthetic sources, not just the pattern against the current
     * tree. */
    static List<String> scan(String fileName, String rawSource) {
        String blanked = blank(rawSource);
        Map<String, Map<String, Integer>> methodStatements =
            SANCTIONED_STATEMENTS.getOrDefault(fileName, Map.of());

        Map<String, List<int[]>> regionsByMethod = new LinkedHashMap<>();
        List<String> violations = new ArrayList<>();
        for (String name : methodStatements.keySet()) {
            List<int[]> regions = sanctionedRegions(blanked, java.util.Set.of(name));
            // nexus-rfx2j: sanctionedRegions attributes by BARE method name only
            // (no enclosing-class scoping) -- if a sanctioned file ever grows a
            // second, same-named method in a different (e.g. nested) class, BOTH
            // declarations collapse into one region list under this one key, and
            // a match inside the UNSANCTIONED twin could inherit the sanctioned
            // twin's excusal/count budget. Rather than adding class-scoped
            // attribution (a bigger rewrite for a collision that has never
            // occurred), this asserts the invariant the simpler bare-name
            // attribution depends on: exactly one physical declaration per
            // sanctioned name per file. See
            // #sanctionedRegions_bareNameCollisionAcrossClasses_isFlaggedAmbiguous
            // for the falsification proof.
            if (regions.size() > 1) {
                violations.add(fileName + "  AMBIGUOUS SANCTIONED METHOD NAME: \"" + name
                    + "\" matches " + regions.size() + " method declarations in this file -- "
                    + "sanctionedRegions() attributes by bare name only, so a same-named "
                    + "method in a different class/nested class would silently share this "
                    + "name's sanction. Rename one of the methods, or extend "
                    + "sanctionedRegions() to scope by enclosing class before adding a "
                    + "second same-named declaration to a sanctioned file.");
            }
            regionsByMethod.put(name, regions);
        }

        Map<String, Map<String, Integer>> consumedByMethod = new LinkedHashMap<>();

        var m = RAW_EXECUTE.matcher(blanked);
        while (m.find()) {
            int at = m.start();
            String owner = null;
            findOwner:
            for (var e : regionsByMethod.entrySet()) {
                for (int[] r : e.getValue()) {
                    if (r[0] <= at && at < r[1]) {
                        owner = e.getKey();
                        break findOwner;
                    }
                }
            }
            int line = 1 + (int) blanked.substring(0, at).chars()
                .filter(c -> c == '\n').count();
            if (owner == null) {
                violations.add(fileName + ":" + line + "  " + m.group().strip());
                continue;
            }
            int[] region = statementRegion(blanked, at);
            String text = canonicalStatementText(rawSource, region);
            Map<String, Integer> expected = methodStatements.get(owner);
            Map<String, Integer> consumed = consumedByMethod.computeIfAbsent(
                owner, k -> new LinkedHashMap<>());
            int already = consumed.getOrDefault(text, 0);
            int allowed = expected.getOrDefault(text, 0);
            if (already >= allowed) {
                violations.add(fileName + ":" + line + "  UNSANCTIONED STATEMENT in "
                    + owner + " (not declared in SANCTIONED_STATEMENTS, or exceeds its "
                    + "declared count): " + text);
            } else {
                consumed.put(text, already + 1);
            }
        }

        // Stale-fingerprint sweep (nexus-4okz4 increment 5): a declared
        // statement that the source no longer contains (renamed, reworded,
        // removed) rots the allowlist silently unless this checks the
        // REVERSE direction too.
        for (var methodEntry : methodStatements.entrySet()) {
            String method = methodEntry.getKey();
            Map<String, Integer> consumed = consumedByMethod.getOrDefault(method, Map.of());
            for (var stmtEntry : methodEntry.getValue().entrySet()) {
                int got = consumed.getOrDefault(stmtEntry.getKey(), 0);
                if (got < stmtEntry.getValue()) {
                    violations.add(fileName + "  STALE SANCTIONED FINGERPRINT in " + method
                        + ": declared " + stmtEntry.getValue() + "x, found " + got
                        + "x -- update or remove this SANCTIONED_STATEMENTS entry: "
                        + stmtEntry.getKey());
                }
            }
        }

        // Local-wrapper literal call-site sweep (nexus-cbo4a batch 8, GATE
        // BLIND SPOT): a wrapper like count(Connection, String sql) is
        // generic plumbing -- the RAW_EXECUTE match above (now widened) sees
        // only its OWN internal st.executeQuery(sql) line, one hit per
        // wrapper regardless of how many times it's called. The actual
        // raw-SQL TEXT lives at each CALL SITE that feeds the wrapper a
        // string literal (e.g. count(conn, "SELECT ...")) -- every one of
        // those is a raw-SQL call site in its own right and must be counted
        // as one, not folded into the wrapper's single declaration hit.
        for (String wrapperName : localSqlWrapperNames(blanked)) {
            for (int siteStart : wrapperCallSites(blanked, wrapperName)) {
                int[] region = statementRegion(blanked, siteStart);
                String argsBlanked = blanked.substring(
                    region[0], Math.min(region[1], blanked.length()));
                if (!argsBlanked.contains("\"")) {
                    // No literal fed at this call site (e.g. the SQL text is
                    // passed through from another variable, or this is the
                    // wrapper's own declaration) -- not visible to this sweep
                    // by design; see this method's javadoc.
                    continue;
                }
                int line = 1 + (int) blanked.substring(0, siteStart).chars()
                    .filter(c -> c == '\n').count();
                String text = canonicalStatementText(rawSource, region);
                violations.add(fileName + ":" + line + "  LOCAL WRAPPER LITERAL SQL CALL SITE ("
                    + wrapperName + "): " + text);
            }
        }
        return violations;
    }

    @Test
    void noRawExecuteSqlInMainSources() throws IOException {
        Path root = Path.of("src", "main", "java");
        assertThat(root).exists();

        List<String> violations = new ArrayList<>();
        try (Stream<Path> files = Files.walk(root)) {
            files.filter(p -> p.toString().endsWith(".java")).forEach(p -> {
                try {
                    violations.addAll(scan(
                        p.getFileName().toString(), Files.readString(p)));
                } catch (IOException e) {
                    throw new RuntimeException(e);
                }
            });
        }

        assertThat(violations)
            .as("raw string-SQL execute()/fetch() calls in src/main — use the jOOQ DSL "
                + "(PgSession.setLocal for GUCs, DimTables for per-dim tables, "
                + "typed OffsetDateTime binds for timestamptz); if genuinely unavoidable, "
                + "hoist into a named method and add its EXACT canonical statement text to "
                + "RawSqlGateTest's SANCTIONED_STATEMENTS with a // SANCTIONED RAW comment "
                + "(a STALE SANCTIONED FINGERPRINT message means an existing entry's text "
                + "no longer matches — update or remove it)")
            .isEmpty();
    }

    /**
     * REDUCE-ONLY ratchet over {@code service/src/test/java} (nexus-cbo4a,
     * Sam's no-raw-SQL-in-Java directive, nexus-zrcj7 follow-up). Unlike
     * {@link #noRawExecuteSqlInMainSources} -- which requires src/main to
     * already be at zero -- the test tree carries a large PRE-EXISTING census
     * of raw-SQL call sites (EXPLAIN harnesses, Testcontainers bootstrap DDL,
     * schema assertion tests) that predates this directive and cannot be
     * converted in one cycle. This map is the checked, per-file snapshot at
     * the batch that seeded it; converting a file's raw-SQL call sites
     * REMOVES its entry (or lowers its count) in the SAME edit that does the
     * conversion -- mirroring {@link #EXEMPTION_REGISTRY}'s reduce-only
     * discipline. See {@link #noRawExecuteSqlRegressionInTestSources} for
     * the two-directional check this map feeds (a file exceeding its
     * declared count is a regression; a file falling below it is a STALE
     * CEILING that must be lowered, never left as unclaimed slack).
     *
     * <p>Batch history: nexus-cbo4a batch 6 seeded this map from the
     * post-batch-5 tree (1538 call sites across 146 files), converting
     * {@code CatalogSchemaLiquibaseTest}, {@code TaxonomySchemaLiquibaseTest},
     * {@code LadderSchemaLiquibaseTest}, and {@code ChashIndexDropLiquibaseTest}
     * (29 call sites across 4 files) onto typed jOOQ DSL / the {@code Meta}
     * API / the generated {@code LADDER_COMPLETIONS} table. A same-batch
     * review round (T2 [24653]) found the batch's initial exclusion of
     * {@code TaxonomyCentroidSchemaLiquibaseTest} (11 sites) unfounded --
     * jOOQ 3.20.11 has typed {@code DSL.unnest(Field)}/{@code
     * Table#withOrdinality()}/{@code Table#crossApply(TableLike)} for both of
     * its genuinely array-unnesting sites, and the other 9 match shapes
     * already converted elsewhere in this batch -- so it converts in the
     * SAME batch, fold-in commit. All five files carry NO entry here because
     * their count is now zero (40 call sites across 5 files total), and any
     * raw SQL reappearing in them fails loud as a file the ratchet has never
     * seen.
     *
     * <p>Batch 7 (by SHAPE, not by file): every {@code information_schema.*}
     * and {@code pg_catalog} / {@code pg_*} READ across the tree (120 call
     * sites, 37 files) onto the shared {@code PgCatalogProbes} helper (typed
     * {@code DSL.table(DSL.name(...))}/{@code DSL.field(DSL.name(...), Class)}
     * over the catalog views, {@code Meta} for table existence), plus the
     * {@code DO $$ CREATE ROLE nexus_svc}-then-hand-rolled-Liquibase pairs in
     * the files touched onto {@code PgContainerHelper.applyProductSchema}
     * (role-001 creates the role). Batch 7 kept raw the pgjdbc plan-cache
     * probe in {@code PgSessionStatementTimeoutIntegrationTest} (the test is
     * about reusing one JDBC PreparedStatement 8x); the nexus-cbo4a
     * 2026-10-19 review fold-in later converted it through {@code
     * ResultQuery#keepStatement(true)}. Still kept raw: the {@code DO $$ ... LOOP} DDL block in
     * {@code SharedCluster} (role/ownership DDL, not reads); {@code Taxonomy011ForeignOwnedDiagViewTest}'s
     * moved to db.changelog-test-diag-view-foreign-owned.xml on 2026-10-19. Batch 7 also left the ~40 single-site
     * {@code DO $$ CREATE ROLE nexus_svc} bootstraps in files with no other
     * catalog read, and {@code SchemaMigratorIntegrationTest}'s admin/svc role
     * bootstrap, for a later by-shape pass. The nexus-cbo4a pre-walk bootstrap
     * fold took the dedicated-container admin/svc bootstraps of twelve files,
     * {@code SchemaMigratorIntegrationTest} among them, onto
     * {@code PgContainerHelper#bootstrapNonSuperuserOwner}; see the per-file
     * entries below.
     *
     * <p>Batch 7 fold-in (critique T2 [24685]): the first pass missed 49
     * catalog reads that reached the database through a LOCAL wrapper --
     * {@code count(Connection, String)} / {@code query(Connection, String)}
     * in {@code SchemaUpgradeRehearsalIntegrationTest} (35: FORCE-RLS
     * restoration pins, information_schema.tables/columns and pg_constraint /
     * pg_indexes counts), {@code SchemaRollbackRoundTripIntegrationTest} (13:
     * the whole-schema {@code schemaShape} snapshot, extension list, grant
     * probes, {@code tablesInSchema}) and one {@code pg_get_userbyid} owner
     * check in {@code Taxonomy011ForeignOwnedDiagViewTest}. All 49 are now on
     * {@code PgCatalogProbes}; the two wrappers with no remaining caller are
     * deleted. NONE of those 49 ever counted in this map: {@link #RAW_EXECUTE}
     * matches {@code .executeQuery(} only when a string LITERAL follows, so a
     * wrapper's {@code st.executeQuery(sql)} and every call site feeding it
     * SQL text are invisible to the ratchet by construction. That is the gate
     * blind spot this fold-in surfaced, so the file entries below did not
     * move for it (29 / 36 / 11 before and after, per the standalone census);
     * widening {@code RAW_EXECUTE} to {@code executeQuery(sql)} /
     * {@code executeUpdate(sql)} identifier arguments is the recommended
     * follow-up, sized by that census before it lands.
     *
     * <p>Batch 8 (GATE BLIND SPOT closed): {@link #RAW_EXECUTE}'s {@code
     * .executeQuery(}/{@code .executeUpdate(}/{@code .query(} branches were
     * the only three shapes in the whole alternation requiring an IMMEDIATE
     * string literal — every sibling branch already accepted a {@code
     * sql}/{@code SQL}/{@code new StringBuilder} identifier too. Widened to
     * match. That alone only surfaces a WRAPPER's own internal raw-execute
     * line (one hit per wrapper declaration); the actual raw-SQL TEXT lives
     * at each CALL SITE feeding the wrapper a string literal (e.g. {@code
     * count(conn, "SELECT ...")}), closed by the new {@link
     * #localSqlWrapperNames} declaration-shape detector (structural: any
     * method taking {@code (Connection, String sql)}/{@code (..., String
     * SQL)}, matched by parameter shape, not by name) plus {@link
     * #wrapperCallSites} filtered to call sites whose argument list contains
     * a literal. Standalone census (recipe below) before/after: 144 files /
     * 1407 sites -&gt; 145 files / 1630 sites (+223, 21 files: 20 raised,
     * {@code CatalogDeleteCollectionCascadeTest.java} newly entered). Every
     * added site pre-existed on develop; this batch adds visibility, not new
     * raw SQL — verified per-file against a hand grep of each changed file's
     * literal-fed wrapper call count (e.g. {@code
     * SchemaUpgradeRehearsalIntegrationTest.java}: 61 literal {@code count(}
     * call sites + 1 wrapper declaration = the +62 this map records). None of
     * the newly-visible sites are converted in this batch — that is the
     * NEXT-shape work (seed INSERTs / row-count reads via generated tables,
     * per batch 7's own recommendation); this batch only makes the ratchet
     * see them.
     *
     * <p>Standalone census tool recipe (nexus-cbo4a, unchanged in shape from
     * batch 2/7): copy this file into a scratch package dir, strip the one
     * {@code @Test} method referencing {@code dev.nexus.service.vectors.
     * DimTables} (the one real jOOQ-generated
     * class this file's otherwise-pure regex/string logic touches) down to
     * an empty body, compile it alongside a small {@code Census.java} in the
     * SAME package that calls {@link #scan} directly (package-private,
     * visible within {@code dev.nexus.service.db}) against
     * {@code junit-jupiter-api}/{@code assertj-core} jars from {@code ~/.m2}
     * (no other dependency — this class does not import anything from
     * {@code dev.nexus.service} itself except in that one stripped method),
     * then walk {@code service/src/test/java} printing per-file counts. This
     * IS the gate's own {@link #scan}, so the tool and the gate cannot
     * disagree by construction; sizing a change against the ORIGINAL
     * (unmodified) copy first is the only way to attribute a delta correctly
     * before touching this map.
     *
     * <p>Batch 8, role-bootstrap fold (same batch, second commit): the ~40
     * single-site {@code DO $$ ... CREATE ROLE nexus_svc ... $$}-then-
     * hand-rolled-{@code Liquibase}-update pairs batch 7 left as a role-
     * bootstrap shape onto {@code PgContainerHelper.applyProductSchema} — 32
     * files converted (1 site each; see {@link #TEST_TREE_RAW_SQL_TOTAL_CEILING}'s
     * own paragraph for the full roster and the files deliberately excluded).
     * 1630 -&gt; 1598 sites, same 145 files (none of the 32 dropped to zero —
     * each still carries an untouched {@code ALTER ROLE ... SET search_path}
     * and/or seed-token {@code prepareStatement} insert, a different shape).
     */
    private static final Map<String, Integer> TEST_TREE_RAW_SQL_CEILING = Map.ofEntries(
        Map.entry("dev/nexus/service/ArbiterCompletenessTest.java", 1),
        // GraphHopParityTest.java: RETIRED at zero in nexus-cbo4a batch D (history: 2026-10-18 seed INSERTs 16 -> 9, vector seeds
        // 9 -> 6, 2026-10-19 SELECT probes 6 -> 4, setPlannerGuc 4 -> 3, batch 9 setDeleted 3 -> 2, batch C stitchedGraphOracle 2 -> 1;
        // batch D: the reached-set EXPLAIN is a typed select ordered by nexus_test.cosine_order, explained through
        // PgContainerHelper.explainPlanWith). No entry: actual count is 0.
        // nexus-cbo4a pre-walk bootstrap fold: 36 -> 22 (its bootstrapVectorExtensionsForFreshWalk and the
        // 5-statement bootstrapAdminRole are PgContainerHelper.bootstrapNonSuperuserOwner now).
        // nexus-cbo4a batch 9 item 0: 32 -> 37 (extension-ownership-transfer dance);
        // round 2 (T2 nexus/critique-nexus-cbo4a-batch-9-gated IMPORTANT 1): 37 -> 39 (REVOKE EXECUTE ... FROM PUBLIC hardening on both SECURITY DEFINER mirrors).
        // nexus-cbo4a batch 12: 39 -> 16. Converted seed inserts (10 sites: HEAD-schema
        // generated jOOQ tables), databasechangelog reads (rollbackDepthThrough/
        // executionTail/duplicateChangelogRows/changelogRowCount, schema-agnostic
        // DSL.table(DSL.name("databasechangelog"))/DSL.field(DSL.name(...), Class) --
        // Liquibase's own bookkeeping table carries no jOOQ codegen), the jsonb/
        // timestamptz cast oracles (canonicalJsonbText/defaultTimestamptzText, typed
        // DSL.cast chains), one DROP VIEW (typed DSLContext#dropView), and the five
        // mid-rollback column-probe wrappers (queryOneNullableString/queryOneInt/
        // queryOneNullableBoolean/assertNullColumn/assertTimestampEquals, now
        // DSL.field(DSL.name(column), Class)-typed against a caller-supplied Class --
        // the column's ACTUAL Postgres type varies by rollback depth, so a fixed
        // generated-table Field would be WRONG at half this file's call sites; this is
        // the ladder-file mid-walk CAUTION the task brief names, applied to reads
        // rather than DDL).
        // Kept raw with reasons, all documented inline at their site: the CREATE ROLE
        // nexus_diag BYPASSRLS bootstrap (cluster-level DDL, no typed form) and one
        // execute(sql) that replays grants-nexus-diag-1's own <sql> body verbatim
        // (extractChangesetSql -- a re-expression would no longer be the SAME
        // statement Liquibase executes). The DBA/superuser provisioning block (the
        // vector extensions, the nexus schema, the relocation helpers and the 5-site
        // admin/svc role bootstrap) is PgContainerHelper#bootstrapNonSuperuserOwner now.
        // nexus-cbo4a pre-walk bootstrap fold: 16 -> 2. bootstrapVectorExtensionsForFreshWalk, dbaBootstrap's
        // role block and the post-rollback helper reinstall are PgContainerHelper.bootstrapNonSuperuserOwner
        // now (the reinstall is the same idempotent call). Of the two sites left, one is the CREATE ROLE
        // nexus_diag bootstrap (cluster-level DDL, no typed form) and one the grants-nexus-diag-1 body replay.
        // nexus-cbo4a batch 8: 2 -> 1. The CREATE ROLE nexus_diag is PgContainerHelper.createLoginRole
        // (db.changelog-test-login-role.xml). What stays raw is the one execute(sql) that replays
        // grants-nexus-diag-1's own <sql> body verbatim (extractChangesetSql): a re-expression would no longer be the
        // SAME statement Liquibase executes.
        // nexus-cbo4a batch 10: 1 -> 0, SchemaRollbackRoundTripIntegrationTest.java entry removed outright (the replay is
        // PgContainerHelper#replayChangeset, sanctioned once in SANCTIONED_STATEMENTS).
        // nexus-cbo4a batch 9 item 0: 98 -> 103 (extension-ownership-transfer dance);
        // round 2 (T2 nexus/critique-nexus-cbo4a-batch-9-gated IMPORTANT 1): 103 -> 105 (REVOKE EXECUTE ... FROM PUBLIC hardening on both SECURITY DEFINER mirrors).
        // nexus-8zoyp seed-coverage follow-up: 104 -> 111 (seedTupleConsumedBodyCleanupRows'
        // two prepareStatement/executeUpdate pairs seeding tuples-004-1's consumed/unconsumed
        // rows, mirroring nexus-r7xao's own seedTupleBodySizeLimitRows already counted here).
        // nexus-cbo4a pre-walk bootstrap fold: 111 -> 97 (bootstrapVectorExtensionsForFreshWalk and
        // dbaBootstrap's role block are PgContainerHelper.bootstrapNonSuperuserOwner now).
        // nexus-cbo4a 2026-10-18 upgrade-walk: SchemaUpgradeRehearsalIntegrationTest.java 97 -> 0, entry removed
        // outright (the count(Connection, String) wrapper is deleted and its 63 call sites are fetchCount on the
        // generated tables; the old-leg seeds, the ms57z constraint drop and the databasechangelog probes are typed
        // inserts / alterTable / selects on named handles; the three pre-relocation vector seeds bind a real[]).
        // nexus-0ty8z fix round: 4 -> 5, SharedCluster.dropDatabase, the one DROP DATABASE ... WITH (FORCE) (no typed jOOQ form
        // for FORCE); SharedDatabaseHandle's own copy of the statement moved here, so the total does not move.
        // nexus-cbo4a batch 9: 5 -> 4. The bare CREATE DATABASE is jOOQ createDatabase; the four left are the role RESET loop, CREATE DATABASE ... TEMPLATE,
        // the DDL probe install and DROP DATABASE ... WITH (FORCE), none with a typed jOOQ form.
        Map.entry("dev/nexus/service/SharedCluster.java", 4)
        // nexus-cbo4a 2026-10-19: 11 -> 3. The fixture DDL moved to db.changelog-test-diag-view-foreign-owned.xml
        // and the deploy-window DROP VIEW onto jOOQ dropView. The 3 left are the replays of taxonomy-011-1's own
        // changeset SQL, read from the product changelog and executed as the admin role: no string in Java, but
        // the gate counts the execute(...) call.
        // nexus-cbo4a batch 8: 3 -> 1. The three replays of taxonomy-011-1's own changeset SQL share one
        // replay(admin, sql) helper; its execute(sql) is the one left (the SQL is read from the product changelog,
        // no string in Java; the test needs that exact text run as the admin role, which Liquibase cannot do).
        // nexus-cbo4a batch 10: 1 -> 0, Taxonomy011ForeignOwnedDiagViewTest.java entry removed outright (replay(admin, sql)
        // is PgContainerHelper#replayChangeset).
        // nexus-f3yxx (as first written): seedFixtures' raw chunk/centroid INSERTs (2),
        // plan-shape's raw hnsw-off session-var SETs for the second role bootstrap (2),
        // the recall/plan-shape helpers' vectorLiteral-driven PreparedStatement inserts
        // and role-bootstrap statements (5). The chunk INSERT and vectorLiteral are gone
        // since the 2026-10-18 vector-seed batch; the count below is current.
        // TaxonomyAssignCrossLateralHnswTest.java: RETIRED at zero in nexus-cbo4a batch C. Its two EXPLAINs run the
        // statement cut from assign_from_chashes_1024's deployed prosrc (parameters substituted by jOOQ-rendered
        // literals) through PgContainerHelper.explainPlan; no SQL text is a Java literal. No entry: actual count is 0.
        // CollectionRegistryTest.java: RETIRED at nexus-ft04v.7 — the file's two raw-SQL
        // sites (HeldLock's UPDATE/INSERT probes for a lock-contention mechanism the
        // stub-insert retirement deleted) are gone; the file now seeds fixtures via
        // generated jOOQ DSL only. No entry: actual count is 0.
        // RDR-192 Step 2 (bead nexus-wbfpw.4), as of round 4: 5 raw-JDBC sites --
        // two generate_series bulk INSERT seeds (the in-collection live notes and
        // the other-collection documents that make the collection predicate
        // selective; no jOOQ codegen benefit for one-off fixture loads), the
        // per-target-row INSERT, the bind-parameterized EXPLAIN (ANALYZE) of the
        // exact MANIFEST_LESS_CENSUS_SQL text run through the RLS-subject pool
        // (it asserts live_notes/rev_candidates materialize once and live_notes
        // uses idx_catalog_documents_collection_live), and the pg_proc
        // proleakproof probe for texteq and jsonb_object_field_text.
        // ChunkLiveOwnersInlineRecallIntegrationTest.java (2 sites: the live KNN and its EXPLAIN twin) and
        // ChunkLiveOwnersMsz9iScaleIntegrationTest.java (4: runHnsw, runExact, countMatching, explainProd): RETIRED at zero in
        // nexus-cbo4a batch D. Both built their KNN from the OPERATOR(nexus.<=>) ORDER BY, which the jOOQ DSL has no operator for.
        // nexus_test.cosine_order is that operator as a LANGUAGE sql IMMUTABLE function with no SET clause, which Postgres inlines
        // before it matches the ORDER BY to the HNSW index (NexusTestCosineOrderInliningTest pins the plans, bound and inlined), so
        // each KNN is one typed Select (chunk_live_owners as an EXISTS over the generated table function, the dead-set anti-join as
        // typed Conditions, the exact oracle as cosine_order(..) + 0) and the EXPLAINs run that same Select through
        // PgContainerHelper.explainPlanWith.
        // ChunkLiveOwnersRecallExtendedIntegrationTest.java and ManifestLessCensusNotesGuardIndexPlanShapeTest.java: RETIRED
        // at zero in nexus-cbo4a batch C. The recall test's exact oracle, its EXPLAIN and its live count are typed jOOQ
        // (EXISTS over the generated chunk_live_owners table function, ORDER BY Routines.cosineDistance1(..) + 0, which no
        // HNSW index serves); the census plan test explains the product's MANIFEST_LESS_CENSUS_SQL as a jOOQ ResultQuery
        // through PgContainerHelper.explainPlanWith (nexus_test.explain_plan). No entries: actual count is 0.
    );

    /**
     * Reduce-only ceiling on the TOTAL across {@link #TEST_TREE_RAW_SQL_CEILING}
     * (mirrors {@link #EXEMPTION_REGISTRY_CEILING}'s discipline at the
     * aggregate level): must be lowered in the SAME edit as any reduction to
     * the per-file map, so the single number a reviewer glances at cannot
     * silently lag behind real conversions, and so a change that shrinks one
     * file's count while growing another's cannot net out to an unchanged
     * total. Never raised except for a genuinely new, reviewed raw-SQL
     * addition to the test tree (a new SANCTIONED-style unavoidable case),
     * never as a side effect of an unrelated change.
     *
     * <p><b>nexus-cbo4a batch 8 exception (GATE BLIND SPOT closed, critique
     * T2 [24685]):</b> 1407 -> 1630, +223 sites across 21 files (20 raised,
     * {@code CatalogDeleteCollectionCascadeTest.java} newly entered at 14 —
     * see {@link #TEST_TREE_RAW_SQL_CEILING}'s own batch-8 paragraph). None
     * of these 223 are NEW raw SQL — every one already existed on develop
     * before this batch, behind a local wrapper ({@code count}/{@code
     * query}/{@code exec}/{@code rows}/{@code countRows}/{@code runIds}
     * shaped {@code (Connection, String sql)}) that {@link #RAW_EXECUTE}
     * could not see until this batch widened it and added the {@link
     * #localSqlWrapperNames}/{@link #wrapperCallSites} call-site sweep. A
     * RISE here from making a pre-existing blind spot visible is the one
     * case this ceiling is allowed to grow for other than a reviewed new
     * addition — the standalone census tool (recipe in {@code
     * nexus/dev-nexus-cbo4a-batch-8}) reproduced this exact number by
     * calling this same {@link #scan} against the unmodified vs. widened
     * gate, so the two can never disagree by construction.
     *
     * <p><b>Same batch, role-bootstrap fold:</b> 1630 -&gt; 1598, -32 sites
     * across 32 files. Each of the ~40 single-site {@code DO $$ ... CREATE
     * ROLE nexus_svc ... $$}-then-hand-rolled-{@code Liquibase}-update pairs
     * batch 7 left as a role-bootstrap shape (its own "Kept raw" note above)
     * converts onto {@link dev.nexus.service.PgContainerHelper#applyProductSchema}
     * — the SAME idiom batches 6/7 established for this exact shape — one
     * raw-SQL site per file (the DO block's {@code .execute(...)} call; the
     * hand-rolled {@code Liquibase} call was never raw SQL itself, just
     * boilerplate {@code applyProductSchema} now owns). Two files ({@code
     * CatalogFtsFilenameSearchTest.java}, {@code ChashProbePlanShapeTest.java})
     * already called {@code applyProductSchema} and carried the DO block only
     * as dead leftover from before that conversion — deleted outright, no
     * replacement needed. A same-file {@code ALTER ROLE nexus_svc SET
     * search_path}/{@code prepareStatement} seed-token insert, where present,
     * is UNTOUCHED (a different shape, out of this pass's scope) and still
     * counts. Kept raw with reason, NOT part of this fold (verified
     * individually, not mechanically converted): {@code Catalog013RlsReplayTest}
     * and {@code GrantsNexusDiagViewAccessIntegrationTest} bootstrap a
     * SEPARATE admin/DBA role via {@code exec()}/{@code DriverManager} and
     * replay the changelog under THAT role (GH #1402-shaped ownership tests,
     * same category {@link dev.nexus.service.PgContainerHelper#startDedicated}'s
     * own javadoc already names for {@code SchemaMigratorIntegrationTest}/
     * {@code GrantsSvcForeignOwnedRelationTest}/{@code
     * SchemaRollbackRoundTripIntegrationTest}/{@code
     * SchemaUpgradeRehearsalIntegrationTest}) — {@code applyProductSchema}
     * would run the changelog as the WRONG role and defeat the test's own
     * point. {@code AspectDocIdBackfillTest}/{@code
     * Hygiene001NotNullMigrationRlsTest} drive a multi-step upgrade-ladder
     * walk (their own {@code MASTER_CHANGELOG} constant plus {@code
     * LabelExpression}), not a single master-changelog apply. {@code
     * SchemaMigratorDateExecutedUtcTest} exercises {@code
     * SchemaMigrator#migrate} directly (the production entrypoint under
     * test), never a hand-rolled {@code Liquibase} call to fold. (Its
     * redundant {@code nexus_svc} DO block was deleted in the 2026-10-18
     * role-bootstrap fold, so it no longer carries a ceiling entry.)
     *
     * <p><b>nexus-cbo4a batch 9 item 1 (2026-09-07):</b> 1661 -&gt; 1602, -59
     * sites across 36 files. Two shapes, one edit: (a) every remaining
     * per-class {@code ALTER ROLE ... SET search_path} literal (Sam's
     * directive, nexus-zrcj7, batch 9 item 0's deferred role-level half) is
     * DELETED, not folded onto a replacement statement — {@code
     * PgContainerHelper.bootstrapServiceRole} and {@code
     * db.changelog-test-role.xml} now set no search_path at all, so there is
     * nothing to convert onto, only to remove; (b) every hand-rolled {@code
     * INSERT INTO nexus.service_tokens ...} site (prepareStatement,
     * createStatement().execute, and the local wrapper methods several files
     * built around one) folds onto {@code
     * PgContainerHelper.seedServiceToken} — the existing 4-arg overload where
     * the site is a plain token/tenant/label seed, and a new 7-arg overload
     * ({@code scope}/{@code expiresAt}/{@code revokedAt}, each omitted from
     * the INSERT — never set to a literal SQL NULL — when the argument is
     * {@code null}) where the site needs those columns.
     * {@code ServiceTokenScopeBackfillTest}/{@code
     * ServiceTokenSchemaLiquibaseTest}/{@code ReferenceOnlyChunkUpsertTest} (now {@code ReferenceOnlyChunkReadPathTest})
     * insert LITERAL (fake) hashes to assert on later, not a real token's
     * sha256 -- these convert onto the typed jOOQ {@code SERVICE_TOKENS} DSL
     * DIRECTLY instead, since {@code seedServiceToken} always hashes its
     * token argument. Twelve files reached zero and their {@link
     * #TEST_TREE_RAW_SQL_CEILING} entries are removed outright (145 -&gt; 133
     * files): {@code Bge768ServiceEmbedIntegrationTest}, {@code
     * ChashVectorConcurrencyTest}, {@code PgVectorUpsertDeadlockTest}, {@code
     * ReferenceOnlyChunkUpsertTest} (since renamed {@code ReferenceOnlyChunkReadPathTest}), {@code RerankStageIntegrationTest},
     * {@code VectorHandlerAspectFieldGuardTest}, {@code
     * VectorHandlerCombinedQueryModelGuardTest}, {@code
     * VectorHandlerEmbeddingModeTest}, {@code VectorHandlerTokenUsageTest},
     * {@code VectorHandlerUpstreamRateLimitedTest}, {@code
     * VectorHandlerVoyageTooManyTokensTest}, {@code VectorHybridHttpTest}.
     * Kept raw with reason, unchanged by this batch: {@code
     * ServiceIntegrationTest} (hand-built spike schema with its own
     * differently-shaped {@code service_tokens} table, documented since
     * batch 7); {@code SharedClusterMutationFalsifyTest}'s poison-value
     * {@code ALTER ROLE ... SET search_path TO yhmav_poison_schema, public}
     * (a deliberate falsification proof, nexus-tyiht, exempted by {@link
     * #scanSessionSearchPathReliance} on its distinctive target schema, not
     * carved out of this ratchet). Verified against the real gate (not a
     * standalone census run): {@code noRawExecuteSqlRegressionInTestSources}
     * red on the unmodified ceiling map reported the exact "declares N, only
     * M found" delta for all 36 files, and the reseeded map plus this
     * constant reproduce it exactly.
     *
     * <p><b>nexus-cbo4a batch 10 (2026-09-07), file 1:</b> 1602 -&gt; 1565 (-37),
     * {@code CollectionRegistryFkExtraTest.java} 40 -&gt; 3 -- seed INSERTs (backfill-
     * stub fixtures across five FK-eligible tables), row-count reads, and cross-
     * tenant/ON-DELETE-RESTRICT probes all onto typed jOOQ DSL over generated
     * {@code Tables}. Two new {@code PgContainerHelper} helpers, {@code
     * insertCollection}/{@code insertCatalogDocument}, hoisted for reuse by the
     * same-shaped duplication in {@code CollectionRegistryFkTest} and nine other
     * files -- not yet rewired onto it, a follow-up. The surviving 3 sites are
     * {@code ADD CONSTRAINT .. NOT VALID} and {@code VALIDATE CONSTRAINT} x2 inside
     * {@code assertReconcileLoadBearing} -- Postgres-only {@code ALTER TABLE}
     * extensions with no jOOQ typed-DSL form (verified against jOOQ 3.21's manual:
     * {@code alterConstraint().enforced()/notEnforced()} renders MySQL-style
     * {@code [NOT] ENFORCED}, not Postgres's {@code NOT VALID}/{@code VALIDATE
     * CONSTRAINT}); {@code DROP CONSTRAINT IF EXISTS} DOES have a typed form
     * ({@code alterTable(table).dropConstraintIfExists(name)}) and was converted.
     *
     * <p><b>nexus-cbo4a batch 10, file 2:</b> 1565 -&gt; 1525 (-40), {@code
     * CatalogRenameCollectionTest.java} 42 -&gt; 2 -- its {@code rows(Connection, String)}
     * row-count wrapper and all 39 literal-fed call sites onto typed jOOQ {@code
     * selectCount()}, the wrapper retired outright. The surviving 2 sites are {@code
     * ALTER TABLE .. [NO] FORCE ROW LEVEL SECURITY} (Postgres-only RLS DDL, no jOOQ
     * typed-DSL form). This file's seed INSERTs were already typed jOOQ from an earlier
     * batch; only the row-count read shape remained, confirming the task's own
     * Shape-A/Shape-B split.
     *
     * <p><b>nexus-cbo4a batch 10, file 3:</b> 1525 -&gt; 1465 (-60), {@code
     * CollectionRegistryFkTest.java} 63 -&gt; 3 -- chunks/topic_assignments seed inserts
     * across three dims, row-count reads, cross-tenant/RLS/ON-DELETE-RESTRICT probes,
     * and six {@code @Disabled} dead-code CHECK-constraint tests targeting the DROPPED
     * per-dim chunk tables (retired at RDR-191), all onto typed jOOQ DSL. Rewired onto {@code
     * CollectionRegistryFkExtraTest}'s batch-10 {@code PgContainerHelper.insertCollection}/
     * {@code insertCatalogDocument} helpers, and onto three NEW {@code PgContainerHelper}
     * helpers ({@code insertChunk384/768/1024}) hoisted from the byte-for-byte duplicate
     * pair already living in {@code CatalogDeleteCollectionCascadeTest} and {@code
     * CatalogRenameCollectionTest} (those two files' own local copies are untouched --
     * not yet rewired onto the shared version, a follow-up). The surviving 3 sites are
     * the same {@code ADD CONSTRAINT .. NOT VALID} / {@code VALIDATE CONSTRAINT} x2
     * shape as {@code CollectionRegistryFkExtraTest}'s identical helper.
     *
     * <p><b>nexus-cbo4a batch 10, file 4:</b> 1465 -&gt; 1412 (-53), {@code
     * ForeignKeyConstraintTest.java} 53 -&gt; 0, its {@link #TEST_TREE_RAW_SQL_CEILING}
     * entry REMOVED outright -- every seed insert, row-count read, and cascade/cross-
     * tenant probe across topic_assignments/document_aspects/document_highlights/
     * aspect_extraction_queue/catalog_document_chunks onto typed jOOQ DSL. Rewired
     * onto the batch-10 {@code PgContainerHelper} helpers ({@code insertCollection}/
     * {@code insertCatalogDocument}); {@code seedChunk}/{@code insertTopic}/{@code
     * vector}/{@code chashAscii} stay local (this file's own dim/shape specifics).
     * The one 32-hex-char legacy chash literal this file's own {@code hexChash}
     * javadoc already documented as a "half-digest" oddity is preserved verbatim per
     * this batch's no-value-change rule.
     *
     * <p><b>nexus-cbo4a batch 10, file 5:</b> 1412 -&gt; 1370 (-42), {@code
     * SoftDeleteTest.java} 42 -&gt; 0, its {@link #TEST_TREE_RAW_SQL_CEILING} entry
     * REMOVED outright. {@code document_trash}/{@code document_restore}/{@code
     * purge_trash} calls onto the generated jOOQ {@code Routines} (typed function-call
     * bindings), the {@code nexus.live_chunks} view onto the generated {@code
     * LIVE_CHUNKS} Table, {@code purge_trash}'s {@code interval} argument built via
     * {@code YearToSecond.valueOf(Duration...)}, and every seed insert/row-count read
     * onto typed jOOQ DSL. {@code decode(chash, 'hex')} sites convert to a shared
     * {@code chashBytes(seed)} helper (genuine hex-decoded bytes), distinct from the
     * ASCII-escape form other files' {@code chashAscii} produces.
     *
     * <p><b>nexus-cbo4a batch 10, file 6:</b> 1370 -&gt; 1338 (-32), {@code
     * ReadShapeViewsTest.java} 32 -&gt; 0, its {@link #TEST_TREE_RAW_SQL_CEILING} entry
     * REMOVED outright. Every seed insert/update and every view read (across the six
     * {@code security_invoker} read-shape views: {@code catalog_stats}, {@code
     * collection_doc_counts}, {@code coverage_by_content_type}, {@code
     * collection_health_meta}, {@code topics_with_counts}, {@code
     * links_by_type_counts}) onto typed jOOQ DSL over their generated Tables. The
     * {@code GROUPED_VIEWS} loop (five views sharing a {@code tenant_id} column, no
     * common generated-Tables supertype) resolves generically via a name-to-Table map
     * plus {@code Table#field(String, Class)}, same idiom as {@code
     * CatalogRenameCollectionTest}'s nine-table loop.
     *
     * <p><b>nexus-cbo4a batch 10 review fold-in (code-review T2 [code-review-nexus-
     * cbo4a-batch-10] ship-ready, critique [24862] 0 blockers):</b> 1338 -&gt; 1330
     * (-8). The 8 sites files 1/2/3 above kept raw ({@code ADD CONSTRAINT .. NOT
     * VALID}/{@code VALIDATE CONSTRAINT} x3 each in {@code CollectionRegistryFkExtraTest}'s
     * and {@code CollectionRegistryFkTest}'s reconcile helpers, {@code ALTER TABLE ..
     * [NO] FORCE ROW LEVEL SECURITY} x2 in {@code CatalogRenameCollectionTest}) move
     * onto the batch-5 test-lifecycle-function pattern instead of staying raw: three
     * new plpgsql functions in {@code nexus_test}
     * (db/changelog-test/db.changelog-test-objects.xml changesets test-objects-3/4/5 --
     * {@code add_fk_not_valid}, {@code validate_constraint}, {@code set_force_rls}),
     * called from Java through the generated {@code dev.nexus.service.jooq.test
     * Routines} exactly as {@code nexus_test.analyze_table} already was (new {@code
     * PgContainerHelper#addFkNotValid}/{@code #validateConstraint}/{@code
     * #setForceRls} wrappers, same {@code ctx.render(table)}-into-{@code regclass}
     * idiom as {@code #analyzeTable}). All three files reach ZERO and their {@link
     * #TEST_TREE_RAW_SQL_CEILING} entries are REMOVED outright -- {@code
     * CollectionRegistryFkExtraTest.java} 3 -&gt; 0, {@code CollectionRegistryFkTest.java}
     * 3 -&gt; 0, {@code CatalogRenameCollectionTest.java} 2 -&gt; 0. Calling a jOOQ Routine
     * wraps the underlying {@code PSQLException} in jOOQ's own {@code
     * DataAccessException} (same wrapping every other {@code .execute()}/insert call
     * in these files already goes through), so the two {@code VALIDATE CONSTRAINT}
     * must-fail assertions switch from {@code assertThrows(PSQLException.class, ...)}
     * to {@code assertThrows(DataAccessException.class, ...)} accordingly.
     *
     * <p>Same fold-in, a real correctness bug the code-review round surfaced: 5
     * {@code topic_assignments.doc_id} seed/select sites in {@code
     * CollectionRegistryFkTest} (the {@code hexChash(seed)} value inserted as a bare
     * quoted string literal with NO {@code decode(..., 'hex')} in the pre-batch raw
     * SQL, per {@code git show 7cd690dde}) had been converted to genuine hex-decoded
     * bytes ({@code HexFormat.parseHex(hexChash(seed))}) instead of the ASCII-escape-
     * format bytes of the hex STRING the original actually stored -- fixed by renaming
     * the helper to {@code hexChashAscii} and changing its body to {@code
     * hexChash(seed).getBytes(US_ASCII)}. The identical mistake was found, by the same
     * check, at ONE site in {@code ForeignKeyConstraintTest}
     * ({@code topicAssignment_topicIdFk_stillEnforced}, also a bare literal with no
     * {@code decode()} in the original) and fixed the same way via the file's existing
     * {@code chashAscii(String)} helper -- neither site's assertion outcome changes
     * (both are FK-violation negative tests unaffected by the exact doc_id bytes), but
     * the stored value now matches the pre-conversion source exactly, per this batch's
     * no-value-change rule. Every other {@code hexChash}/{@code decode(...)} site
     * across all 6 batch-10 files was re-verified against its own pre-batch source at
     * this review round and found already correct (the encoding choice is per-site,
     * never assumed from a sibling file's convention -- see {@code
     * CollectionRegistryFkTest}'s {@code hexChashAscii} javadoc for the full
     * distinction from {@code hexChashBytes}-style genuine hex-decode).
     *
     * <p><b>nexus-cbo4a batch 11:</b> 1330 -&gt; 1283 (-47), {@code
     * StagingPromoteOpsIntegrationTest.java} 47 -&gt; 0, its {@link
     * #TEST_TREE_RAW_SQL_CEILING} entry REMOVED outright. {@code staging.*}
     * (chunks/document_chunks/frecency/document_aspects/topic_assignments)
     * carries no generated jOOQ Table at all (codegen's {@code <schemata>}
     * covers only {@code nexus}/{@code t1}), so every staging read/write goes
     * through the {@code DSL.field(DSL.name(colName), Type.class)} plain-column
     * house pattern {@code StagingHandler}/{@code StagingPromoteOps}/{@code
     * CatalogRepository} already use in production code, including the vector
     * embedding column via {@code SQLDataType.OTHER.asConvertedDataType(new
     * VectorBinding())} (the same idiom {@code StagingHandler.SC_EMBEDDING}
     * uses). The {@code count(String sql)}/{@code countAs(String, String)}
     * local wrappers (the LOCAL_SQL_WRAPPER_DECL shape batch 8's gate widening
     * made visible) are retired onto {@code count(Function&lt;DSLContext, ?
     * extends Number&gt;)}/{@code countAs(String, Function&lt;...&gt;)}, so
     * every call site now builds its own typed query rather than passing a SQL
     * string -- the same retirement {@code CatalogRenameCollectionTest}'s
     * {@code rows(Connection, String)} went through in batch 10. The two
     * {@code pg_advisory_xact_lock}/{@code pg_advisory_xact_lock_shared}/{@code
     * set_config} advisory-lock helpers move onto {@code DSL.function(...)}
     * calls over a {@code DSL.using(conn, ...)} context, the identical idiom
     * {@code StagingPromoteOps.promoteCollection}'s own per-tenant advisory
     * lock and {@code PgContainerHelper#setTenant} already use for these
     * built-in Postgres functions -- a blocked acquire now surfaces as jOOQ's
     * {@code DataAccessException} wrapping the driver {@code SQLException}
     * (unwrap via {@code getCause()}), so the two assertions pinning the
     * refused-lock SQLSTATE ({@code 55P03}) and the {@code
     * topic_assignments_chunk_fk} violation ({@code 23503}, the file's one
     * former raw-JDBC-PreparedStatement site) switch accordingly, the same
     * wrapper-shape change batch 10's {@code VALIDATE CONSTRAINT} assertions
     * went through. The {@code nexus.census_canary} ad hoc table (create,
     * grant, seed, drop, all inside one test method) converts onto jOOQ's
     * typed DDL API ({@code DSLContext#createTable/#grant/#dropTable}) instead
     * of staying SANCTIONED RAW as batch 4 first left it -- jOOQ has full
     * typed CREATE TABLE/GRANT/DROP TABLE support, so there was no genuine
     * gap to sanction. The one dangling-manifest-row test's {@code
     * fk_catalog_chunks_chunk} DROP/re-ADD NOT VALID needed a THREE-column
     * composite FK shape ({@code (tenant_id, collection, chash)}) batch 10's
     * two-column {@code add_fk_not_valid} cannot express: two new {@code
     * nexus_test} plpgsql functions (db.changelog-test-objects.xml changesets
     * test-objects-6/7, {@code drop_constraint}/{@code
     * add_fk_not_valid_composite3}, kept as separate calls rather than one
     * combined drop-then-add since the dangling row's INSERT must run BETWEEN
     * them) plus matching {@code PgContainerHelper#dropConstraint}/{@code
     * #addFkNotValidComposite3} wrappers, following the exact test-lifecycle-
     * function pattern batch 10's review fold-in established.
     *
     * <p><b>nexus-cbo4a batch 11, file 2:</b> 1283 -&gt; 1245 (-38), {@code
     * RdrO8dil7GlobalManifestAntiJoinTest.java} 38 -&gt; 0, its {@link
     * #TEST_TREE_RAW_SQL_CEILING} entry REMOVED outright. The two hand-rolled
     * anti-join counters ({@code globalDanglingCount}/{@code
     * globalDanglingCountAnyOwnerState}) convert onto a typed jOOQ join over
     * {@code CATALOG_DOCUMENT_CHUNKS.as("m")}/{@code CATALOG_DOCUMENTS.as("d")}
     * with {@code .andNotExists(...)}/{@code .whereNotExists(...)} against
     * {@code CHUNKS.as("c")} -- every table this query touches has a generated
     * jOOQ {@code Table}, unlike {@code staging.*}. The {@code rows(Connection,
     * String)} local wrapper retires onto {@code rows(Connection,
     * Function&lt;DSLContext, ? extends Number&gt;)}, the same {@code
     * Function}-typed retirement {@code count}/{@code countAs} went through in
     * {@code StagingPromoteOpsIntegrationTest} this same batch. {@code
     * chashLiteral}'s ASCII-escape convention (a bare string literal with NO
     * {@code decode(..., 'hex')} in the pre-batch raw SQL, verified per site)
     * converts to {@code chashLiteral(seed).getBytes(StandardCharsets
     * .US_ASCII)} against the generated {@code byte[]}-typed {@code CHASH}
     * fields; {@code digestHex}/{@code Chash.ofText(...).toHex()} values that
     * WERE wrapped in {@code decode(..., 'hex')} convert to genuine {@code
     * HexFormat.of().parseHex(...)} bytes instead -- the same per-site,
     * never-assumed-from-a-sibling distinction batch 10's review fold-in
     * established for this exact encoding choice. The {@code
     * jsonb_build_object(...)} metadata literal in the GC-expire fixture
     * converts to {@code DSL.jsonbObject(DSL.jsonEntry(...), ...)}. The two
     * {@code fk_catalog_chunks_chunk} DROP/re-ADD NOT VALID pairs reuse the
     * SAME {@code PgContainerHelper#dropConstraint}/{@code
     * #addFkNotValidComposite3} wrappers this batch's file 1 added (no new
     * database objects for this file). The two bootstrap-time {@code GRANT
     * EXECUTE ON FUNCTION} statements move onto a NEW {@code
     * nexus_test.grant_execute_on_function(text, text)} plpgsql wrapper
     * (db.changelog-test-objects.xml changeset test-objects-8) plus a matching
     * {@code PgContainerHelper#grantExecuteOnFunction} -- jOOQ's typed GRANT
     * DSL targets tables, not a function's parenthesized argument-type
     * signature, which Postgres's {@code GRANT ... ON FUNCTION} syntax
     * requires. The 2026-10-18 rewire moved 20 raw {@code GRANT EXECUTE ON
     * FUNCTION} statements in 12 files onto it. What stays raw is 22
     * statements in 11 fresh-walk bootstrap tests granting the
     * {@code ensure_vector_extensions_(un)relocated()} stubs to a migrating
     * role: they run before any changelog, so this function does not exist
     * yet there. (Superseded 2026-10-18: those 22 statements are gone, the fresh-walk
     * bootstrap is db.changelog-test-nonsuper-owner.xml through
     * PgContainerHelper#bootstrapNonSuperuserOwner.)
     */
    // RDR-205 Phase 1 follow-on (bead nexus-em75s.34): 1129 -> 1134 (+5, the new
    // TupleSweepIndexPlanShapeTest.java entry above).
    // RDR-205 P1 follow-on (bead nexus-f1pbh): 1134 -> 1135 (+1,
    // GrantsNexusDiagViewAccessIntegrationTest.java's nexusDiagCanSelectTupleTables).
    // Round-2 verification (nexus-r7xao, CRE pass 2, 2026-09-13): 910 -> 918
    // (+8: NexusServiceTupleSweepIsolationTest.java new at 3, TupleRepositoryTest.java
    // new at 5 -- both genuinely new REVOKE/GRANT/CREATE TRIGGER raw SQL with no jOOQ
    // codegen equivalent, see the two entries' own comments above).
    // nexus-8zoyp seed-coverage follow-up: 918 -> 925 (+7, matching
    // SchemaUpgradeRehearsalIntegrationTest.java's own 104 -> 111 above).
    // nexus-jl08t: 925 -> 931 (+6, matching SchemaMigratorIntegrationTest.java's
    // own 50 -> 56 above).
    // nexus-jl08t fix round: 931 -> 930 (-1, matching
    // SchemaMigratorIntegrationTest.java's own 56 -> 55 above -- the
    // ALTER TABLE ... DROP CONSTRAINT site converted to typed jOOQ DSL).
    // nexus-jl08t round 3: unchanged at 930 -- test 19 (the real
    // counts-unavailable test the round-2 review found missing) reuses the
    // shared fixture and its own REVOKE is typed jOOQ, so
    // SchemaMigratorIntegrationTest.java's own count above stays 55.
    // nexus-f3yxx/nexus-iygza: 930 -> 944 (+14: TaxonomyAssignCrossLateralHnswTest.java
    // new at 9, TaxonomyUnassignedChashesRepositoryTest.java new at 5 -- both new test
    // files, same raw-JDBC PreparedStatement/role-bootstrap fixture idiom
    // TaxonomyAssignFromChashesRepositoryTest.java and TaxonomyCentroidAnnPlanShapeTest.java
    // already carry entries for, no jOOQ codegen for a raw `<=>`/hnsw-GUC-off
    // session-variable SET).
    // nexus-f3yxx/nexus-iygza rework round: 944 -> 950 (+6: TaxonomyUnassignedChashes-
    // RepositoryTest.java 5 -> 10 (+5, manifest-exclusion + keyset-cursor + scale-test
    // fixtures/probes) and TaxonomyAssignSeparateTransactionsTest.java new at 1 (the
    // pg_locks lock-hold proof's raw JDBC probe, same idiom).
    // nexus-swam7: 950 -> 951 (+1: TaxonomyAssignCrossLateralHnswTest.java 9 -> 10,
    // the realistic-scale plan-shape test's raw EXPLAIN-the-exact-statement-text
    // resultQuery call, see that entry's own comment above).
    // nexus-swam7 review round: 951 -> 953 (+2: TaxonomyAssignCrossLateralHnswTest.java
    // 10 -> 12, the negative-control EXPLAIN and the prosrc drift check's
    // prepareStatement, see that entry's own comment above).
    // nexus-v4pj4 (round-2 review decision): 953 -> 958 (+5: two new test files,
    // CrossPreviewRepositoryTest.java new at 4 and db/CrossPreviewDriftTest.java
    // new at 1, same raw-JDBC fixture/prosrc-probe idiom their siblings above
    // already carry entries for; see both entries' own comments).
    // nexus-wbfpw.4 (RDR-192 Step 2 round-2 fix): 958 -> 961 (+3: one new test
    // file, vectors/ManifestLessCensusNotesGuardIndexPlanShapeTest.java new at
    // 3 -- see that entry's own comment).
    // nexus-wbfpw.4 round 4: 961 -> 963 (+2: that file 3 -> 5, the other-
    // collection seed INSERT and the proleakproof probe; see its entry).
    // nexus-wbfpw.9 (RDR-192 Step 4): 963 -> 965 (+2: one new test file,
    // vectors/ChunkIsLiveHnswExplainRecallIntegrationTest.java new at 2 -- see
    // that entry's own comment).
    // nexus-wbfpw.9 round 2 (critique T2 nexus/critique-wbfpw9): 965 -> 968 (+3:
    // the round-1 file renamed to vectors/ChunkLiveOwnersInlineRecallIntegrationTest.java,
    // same 2 sites, net 0; one new test file,
    // vectors/ChunkLiveOwnersMsz9iScaleIntegrationTest.java new at 3 -- see that
    // entry's own comment).
    // nexus-wbfpw.9 round 3 (coordinator instruction: control the recall numbers):
    // 968 -> 970 (+2: that file 3 -> 5, the new countMatching(String) call site and
    // the inline current_setting('hnsw.max_scan_tuples') read; see its entry).
    // RDR-222 Phase 0 fix round (bead nexus-ulrjq): 970 -> 972 (+2: new test file
    // CombinedWriteRacedEmbedCounterTest.java at 2 -- see that entry's own comment).
    // nexus-brxnp: 972 -> 977 (+5: new test file GcRestoreRereferencedBoundedTest.java
    // at 3, PgVectorRepositoryGcQuarantineTest.java 11 -> 13 (+2) -- see each
    // entry's own comment).
    // nexus-brxnp fix round: 977 -> 979 (+2: CatalogGcAuditProducersTest.java
    // 8 -> 10, insertManifestRowBypassingFk's two ALTER TABLE execute() calls
    // -- see that entry's own comment).
    // nexus-wbfpw.44/.45/.46: 979 -> 981 (+2: new test file
    // vectors/ChunkLiveOwnersRecallExtendedIntegrationTest.java at 2 -- see that entry's own
    // comment).
    // nexus-z0o2p.27: 976 -> 967 against develop (StagingHandlerJourneyTest.java 4 removed,
    // CatalogManifestSweepRepositoryTest.java 23 -> 17, Tk070P6bTtlDaysCountedUpdateTest.java
    // 2 -> 1, new StagingSchemaDropLiquibaseTest.java at 2). Set to the measured per-file sum
    // so the ceiling carries no slack.
    // nexus-z0o2p.27 fix round 3: 967 -> 979 (+12, StagingSchemaDropLiquibaseTest.java 2 -> 14, see its entry).
    // nexus-3wh8d.10: 978 -> 976 (-2, PgVectorRepositoryDimGuardTest.java 2 -> 0: its foreign-dimension seed
    // is gone, RDR-225 makes that shape unrepresentable).
    // nexus-cbo4a batch 9 (role-bootstrap fold): 976 -> 972 (-4: PgBouncerTenantIsolationTest.java 4 -> 3
    // and Catalog013RlsReplayTest.java 18 -> 17, each its nexus_svc DO $$ CREATE ROLE block deleted
    // (role-001 creates the role); TenantPoolingIsolationTest.java 1 -> 0 and
    // SchemaMigratorDateExecutedUtcTest.java 1 -> 0, entries removed outright).
    // nexus-cbo4a batch 10 (GRANT EXECUTE ON FUNCTION rewire): 972 -> 952 (-20: 20 raw grant statements in
    // 12 files onto PgContainerHelper.grantExecuteOnFunction; PlainSearchTextGatedSearchExplainTest.java
    // 1 -> 0, entry removed outright).
    // nexus-cbo4a pre-walk bootstrap fold: 952 -> 757 (-195: the copy-pasted fresh-walk bootstrap in 12 files
    // (the 11 named in the GRANT EXECUTE rewire note plus StagingSchemaDropLiquibaseTest) moved onto
    // PgContainerHelper.bootstrapNonSuperuserOwner / db.changelog-test-nonsuper-owner.xml; AspectDocIdBackfillTest.java
    // and GrantsSvcForeignOwnedRelationTest.java reach 0, entries removed outright; 105 -> 103 files).
    // nexus-cbo4a 2026-10-18 seed INSERTs onto generated tables: 757 -> 656 (-101: single-row, multi-row and
    // generate_series bulk INSERTs into catalog_documents, catalog_document_chunks, catalog_owners,
    // catalog_links, topics, topic_assignments and document_aspects, in 35 files, onto the generated jOOQ
    // tables; AspectOperatorQueryTest.java, BridgeAddressFieldsTest.java and PgVectorTombstoneFilterTest.java
    // reach 0, entries removed outright; 103 -> 100 files). Kept raw:
    // Taxonomy010BackfillDirectIntegrationTest.java's two topic_assignments seeds (the test relaxes doc_id to
    // TEXT, which the generated bytea field cannot write).
    // nexus-cbo4a 2026-10-18 review fold-in: 656 -> 650 (-6: Hygiene001NotNullMigrationRlsTest.java's six
    // pre-migration seeds into catalog_documents (3), document_aspects (2) and catalog_document_chunks (1) moved
    // onto the generated tables; a typed insert emits only the columns it sets, so the NULL doc_id/source_uri
    // and the 16-byte legacy chash still write, and indexed_at is already timestamptz at that walk point
    // because catalog-031 precedes hygiene-001). Its three catalog_collections seeds stay raw: that table is
    // outside the seven this batch converted. The same fold-in swapped the non-literal DSL.inline arguments the
    // batch had added for typed DSL.val binds.
    // nexus-cbo4a 2026-10-18 upgrade-walk: 650 -> 501 (-149: VectorsRepointFunctionsIntegrationTest.java 52 -> 0 and
    // SchemaUpgradeRehearsalIntegrationTest.java 97 -> 0, both entries removed outright with no exemption; 100 -> 98
    // files). Nothing is kept raw in either file.
    // nexus-cbo4a 2026-10-18 vector seeds: 501 -> 427 (-74: every INSERT into nexus.chunks and
    // nexus.taxonomy_centroids outside the files other sessions hold (CatalogRepositoryTest.java keeps its two
    // chunks seeds), plus the simple nexus.chunks seed UPDATEs, moved onto the generated CHUNKS and
    // TAXONOMY_CENTROIDS tables with the Vector binding in 45 files; 12 entries reach 0 and are removed
    // outright, 98 -> 86 files. Seeds that run before search-path-001 relocates the extension, or against the
    // per-dim chunks_<dim> / taxonomy_centroids_<dim> tables, bind the embedding as a real[] (VectorSeeds.
    // LEGACY_EMBEDDING). Nothing in the shape is kept raw outside the held file.
    // nexus-cbo4a 2026-10-19 SELECT probes: 427 -> 278 (-149: row-count, existence and value-read SELECTs in 26
    // files, plus the (Connection, String sql) wrappers they ran through, onto the generated tables, the generated
    // table-valued functions (document_text, manifest_verify, search_metadata_scoped_1024, search_graph_hop_1024)
    // and PgCatalogProbes; 7 entries reach 0 and are removed outright, 86 -> 79 files).
    // nexus-cbo4a 2026-10-19 SELECT probes review fold-in: 278 -> 275 (-3: PgSessionStatementTimeoutIntegrationTest.java
    // planCounts now holds ONE PreparedStatement through jOOQ ResultQuery#keepStatement(true) and reads
    // pg_prepared_statements through a typed query, entry removed outright, 79 -> 78 files; CombinedQueryParityTest.java
    // 4 -> 3, twoStepAspectOracle's per-id document_aspects probe onto DOCUMENT_ASPECTS). The production-path calls
    // of CombinedQueryParityTest.java and GraphHopParityTest.java (callMetaFull, callTopic, callAspect, callGraph) also
    // moved onto the generated SEARCH_*_<dim>.call(...) table functions; the gate never counted them (it counted only
    // runIds' own executeQuery(sql)), so its census did not move for that. Still raw in those two files: the
    // SET enable_* GUC loops (converted by the 2026-10-19 batch below), the setDeleted UPDATEs, GraphHopParityTest's hand-written EXPLAIN of the reached-set
    // join, and runIds(Connection, String) with the oracle SQL strings its callers assemble (stitchedMetaOracle,
    // stitchedTopicOracle, the top-K query of twoStepAspectOracle, stitchedGraphOracle). Those oracles ORDER BY the
    // schema-qualified OPERATOR(nexus.<=>), which the jOOQ DSL has no operator for; Routines.cosineDistance1 is the
    // function spelling of the same distance, but that equality has not been run against this tree, and
    // stitchedGraphOracle is a WITH RECURSIVE statement. Not converted in this fold-in; the follow-up is a bead.
    // nexus-cbo4a 2026-10-19 session GUCs and typed oracles, 275 -> 239 (78 -> 75 files): every raw SET / SET LOCAL
    // of a planner setting (the parity tests' enable_* loops above included) goes through
    // PgContainerHelper.setPlannerGuc, a set_config call with bound arguments; ServiceIntegrationTest's hand-rolled
    // harness DDL moved to db.changelog-test-rls-probe-harness.xml (journal kept out of public so /version still
    // sees no public.databasechangelog) and its probe-table DML onto qualified-name jOOQ references;
    // TaxonomyAssignCrossLateralHnswTest's exact-reference oracle orders by Routines.cosineDistance1 (index scans
    // are off for it, so the operator's index path is not what it tests), its lateral no-row-hazard probe needs
    // the operator for HNSW and moved to nexus_test.lateral_cross_rows_1024, and its pg_proc reads go through
    // PgCatalogProbes.routineConfigAndSource. Still raw there: the two EXPLAIN-the-exact-statement-text calls.
    // nexus-7xfh7 2026-10-19: +1 for SharedDatabaseHandle's DO block that revokes and drops a class's exclusive
    // roles when it releases an empty database on the per-fork cluster (no typed jOOQ form for DO).
    // nexus-cbo4a 2026-10-19 FK-bypass and IndexRunFenceTest, 240 -> 217 (75 -> 72 files): the manifest/GC tests'
    // drop-insert-re-add of fk_catalog_chunks_chunk goes through PgContainerHelper.dropCatalogChunksFk and
    // readdCatalogChunksFkNotValid (over the nexus_test drop_constraint / add_fk_not_valid_composite3 functions,
    // the clause literal held once there; every earlier caller of the pair moved onto them too), in seven files.
    // IndexRunFenceTest's journal count, index_state UPDATEs and advisory lock moved onto jOOQ (qualified-name
    // journal table, generated CATALOG_DOCUMENTS, DSL.function).
    // nexus-cbo4a 2026-10-19 Taxonomy011ForeignOwnedDiagViewTest fixture, 217 -> 209: see its entry.
    // Review fold-in, 209 -> 207: Catalog013RlsReplayTest installs the nexus_test objects after its superuser
    // walk and its FK-bypass pair moved onto the same two helpers.
    // nexus-cbo4a 2026-10-19 octet CHECKs and topic_assignments DDL, 207 -> 188 (72 -> 70 files): the chash
    // octet-width CHECK drops are jOOQ dropConstraint (strict, no IF EXISTS) and the NOT VALID re-adds go
    // through PgContainerHelper.readdChashOctetChecksNotValid (db.changelog-test-chash-octet-checks-readd.xml,
    // which needs no nexus_test objects, so Hygiene001's mid-walk seed can use it); Taxonomy010's relaxation is
    // jOOQ (DROP NOT NULL, dropViewIfExists, dropConstraintIfExists) plus revertTopicAssignmentsDocIdToText for
    // the USING cast jOOQ cannot express; its topic_assignments seeds and Hygiene001's bare catalog_collections
    // seeds are jOOQ inserts. Review fold-in, 188 -> 187: Rdr71gw2CollectionNotNullTest's DROP NOT NULL onto
    // jOOQ; readdChashOctetChecksNotValid checks both CHECKs are present and NOT VALID after its run.
    // nexus-sz651 2026-10-19: +1 (187 -> 188) for SharedCluster's install of the DDL probe (an event trigger plus two
    // functions, one DO block) into each empty database made from template0, which has none; jOOQ has no
    // typed form for CREATE EVENT TRIGGER or a DO block. The SQL is the probe file's, not a literal.
    // nexus-0ty8z fix round: +1 (188 -> 189) for PristineCloneSkipTest's catalog snapshot (see its entry); the DROP DATABASE
    // moved from SharedDatabaseHandle to SharedCluster.dropDatabase, net zero.
    // nexus-cbo4a 2026-10-19 batch 5 trigger/grant shapes, 189 -> 159 (71 -> 64 files; seven entries removed, one lowered): the
    // t1 scratch grants (GRANT USAGE ON SCHEMA t1 plus the t1.scratch table grant) in ScratchRepositoryTest,
    // ScratchHandlerTest, TokenBoundaryAdversarialTest and ScratchSchemaLiquibaseTest go through
    // PgContainerHelper.grantT1ScratchTo (schema USAGE in db.changelog-test-t1-schema-usage.xml, table grant jOOQ);
    // CatalogManifestSweepRepositoryTest's REVOKE/GRANT on chunks and catalog_document_chunks are jOOQ, and its
    // slow BEFORE DELETE
    // trigger is install/drop changelogs (db.changelog-test-slow-sweep-delete-*.xml); TupleRepositoryTest's
    // poison-row trigger is db.changelog-test-poison-tuple-row-{install,drop-trigger,drop-function}.xml and its
    // pg_sleep is DSL.function; UpdatedAtTriggerTest's and CollectionVectorStatsTest's UPDATE/SELECT probes are
    // typed jOOQ. ScratchHandlerTest keeps one prepareStatement.
    // nexus-cbo4a 2026-10-19 batch 6, 159 -> 123 (64 -> 49 files; fifteen entries removed, none lowered): the SELECT/DELETE/UPDATE
    // probes in ServiceTokenScopeBackfillTest (its pre-003 CREATE SCHEMA/TABLE/UNIQUE INDEX are createTable/createUniqueIndex),
    // RemapHandlerTest (the membership join is a typed EXISTS with filterWhere), ChunksRlsBehavioralTest, TaxonomyRepositoryTest,
    // CatalogHandlerRenameTest (FOR UPDATE is forUpdate()), AspectRepositoryTest, AspectHandlerEnqueueErrorTest,
    // CatalogEngineDefects70Test, ManifestChunkFkTest, CatalogPurgeTrashTest and PgVectorRepositoryDeleteAntiJoinTest are typed
    // jOOQ; NO FORCE ROW LEVEL SECURITY in ManifestCollectionStampTest is PgContainerHelper.setForceRls; the REVOKE/GRANT
    // in TaxonomyHandlerImportRlsTest and NexusServiceTupleSweepIsolationTest are jOOQ, the latter's column-level GRANT is
    // db.changelog-test-tuples-column-select.xml; the three LOCK TABLE sites in NexusServiceScheduledSweepTest go through
    // PgContainerHelper.lockTable (nexus_test.lock_table, test-objects-lock-table). Tk070P6aTtlDaysCountedDeleteTest (2) and
    // Tk070P6bTtlDaysCountedUpdateTest (1) keep the one Statement.execute that replays a changeset's own <sql> text extracted
    // from the product changelog XML (not a Java literal): the point is the driver's SQLWarning chain off that very
    // statement, which Liquibase's own connection does not expose. Review fold-in, 123 -> 121 (49 -> 48 files): the
    // LOCK TABLE sites in TokenStoreDataTokenSweepTest and Rdr71gw2CollectionNotNullTest go through lockTable, which
    // now takes a PgContainerHelper.LockMode.
    // nexus-cbo4a 2026-10-19 batch 7, 121 -> 77 (48 -> 26 files; twenty-two entries removed, none lowered): the remaining
    // single-site UPDATE/DELETE/SELECT probes are typed jOOQ (NOW() is DSL.currentOffsetDateTime(), or the Java clock against a
    // 30-day threshold the fixture clears by 30 days; the chunks and pg_locks reads are generated tables and pg_catalog
    // DSL.table(DSL.name(..)); CrossPreviewDriftTest's prosrc read is PgCatalogProbes.routineConfigAndSource; the
    // metadata->>key read is jsonbGetAttributeAsText; pg_sleep is DSL.function), and TRUNCATE and ALTER COLUMN SET NOT NULL are
    // jOOQ DDL. DenseGateScanBudgetIntegrationTest drops the index through PgContainerHelper.dropIndex, rebuilds the HNSW index
    // through db.changelog-test-hnsw-index.xml, and counts its gate matches through the product's text_gate_probe_384.
    // New test changelogs, each run through runSuperuserTestChangelog behind a PgContainerHelper wrapper where several tests share
    // it: db.changelog-test-role-search-path-poison.xml (the SharedClusterMutationFalsifyTest poison, ALTER ROLE ... SET),
    // -nologin-role.xml (createNologinRole), -schema-usage.xml (grantSchemaUsage), -schema-default-select-acl.xml
    // (grantSchemaDefaultSelectAcl) and -table-owner.xml (alterTableOwner), which take StagingSchemaDropLiquibaseTest's nine
    // CREATE ROLE / GRANT / ALTER DEFAULT PRIVILEGES / OWNER TO / SET ROLE sites to 0 (SET ROLE is the "role" GUC through
    // ctx.set; the changeset-body replay stays a variable-fed st.execute, which the gate does not count).
    // PgSessionEfSearchReadbackIntegrationTest loses its defensive CREATE EXTENSION IF NOT EXISTS vector (a no-op on the cloned
    // migrated template; the vector cast that follows fails loudly if the extension were absent), so
    // ExtensionBootstrapSiteConformanceTest.SANCTIONED_JAVA_FILES is now empty.
    // nexus-cbo4a 2026-10-19 batch 8, 77 -> 58 (26 -> 20 files; six entries removed, two lowered): the role, grant and replay
    // shapes. New test changelogs, each behind a validated PgContainerHelper wrapper (requireTestIdentifier) and run through
    // runSuperuserTestChangelog: db.changelog-test-login-role.xml (createLoginRole, CREATE ROLE ... LOGIN, BYPASSRLS or not:
    // Catalog013RlsReplayTest, GrantsNexusDiagViewAccessIntegrationTest, SchemaRollbackRoundTripIntegrationTest's nexus_diag),
    // -role-admin-option.xml (grantRoleWithAdminOption, GRANT pg_monitor TO r WITH ADMIN OPTION, which jOOQ cannot express:
    // GrantsPgMonitorTest and Catalog013RlsReplayTest), -product-schema-owner.xml (handProductSchemaTo, the schema USAGE/CREATE
    // grants and the OWNER TO loop over nexus/t1; the databasechangelog table grants beside it are jOOQ), -table-schema.xml
    // (setTableSchema, ALTER TABLE ... SET SCHEMA, SchemaMigratorIntegrationTest's split-history fixture, run as the table's
    // owner) and -drop-exclusive-role.xml (dropRoleRevokingGrants, SharedDatabaseHandle's REVOKE ... GRANTED BY / DROP ROLE
    // teardown, one Liquibase run per role on the control connection; its catch now takes any Exception, since the run can
    // fail with a LiquibaseException). GrantsPgMonitorTest's pg_ls_waldir() probes are a select-list DSL.function (the SRF
    // expands to one row per WAL segment; the EXECUTE check fires at the call either way) and SET ROLE is the "role" GUC
    // through ctx.set. PristineCloneSkipTest's catalog UNION ALL moved verbatim into the test function
    // nexus_test.catalog_snapshot() (db.changelog-test-objects.xml, test-objects-catalog-snapshot), called as one typed
    // DSL.function. Kept raw, with the reason: Taxonomy011ForeignOwnedDiagViewTest 3 -> 1 (the three replays of
    // taxonomy-011-1's own changeset text, read from the product XML, now share one replay(admin, sql); the test needs that
    // one body run as the admin role, which a Liquibase run of the product file cannot isolate from its sibling changesets),
    // SchemaRollbackRoundTripIntegrationTest 2 -> 1 (grants-nexus-diag-1's body replayed verbatim), ArbiterCompletenessTest 1
    // (only the deliberately invalid statement stays raw, rawFailure's one caller: two ON CONFLICT clauses in one INSERT, a 42601
    // syntax error jOOQ cannot build; the 11 valid callers are typed jOOQ through failure(), which unwraps the DataAccessException
    // to the driver's SQLException, so every constraint name and SQLSTATE assertion is unchanged).
    // nexus-cbo4a 2026-10-19 batch 9, 58 -> 32 (20 -> 16 files; four entries removed, seven lowered): plan-shape, probe and
    // role shapes. ChashProbePlanShapeTest explains the product's own ChashRepository.PROBE_SQL through the new
    // PgContainerHelper.explainPlan (ctx.explain over a jOOQ Query; batch 9 also threw past 50 rows on the false
    // premise that plan() truncates there, only Result.toString() does, and the guard was removed 2026-10-20 after
    // it refused a legitimate 53-row plan in CI 39365428198), drops its indexes through
    // PgContainerHelper.dropIndex (schema-qualified; jOOQ's dropIndexIfExists renders the name unqualified on POSTGRES and
    // would skip them) after asserting each exists, and counts with fetchCount. Part of that file's drop is gate
    // visibility, not conversion: resultQuery(ChashRepository.PROBE_SQL, ..) explains the product's sanctioned constant,
    // which the counter does not see. TupleSweepIndexPlanShapeTest (moved to dev/nexus/service/db so the factories can be
    // package-private) explains the PRODUCT's own queries: the
    // release, ack-lookup, purge, claim-log, rd-read and census arms are now package-private static factories in TupleRepository
    // (releaseLapsedClaimsQuery, liveClaimRowQuery, purgeExpiredTuplesQuery, purgeOldClaimLogQuery, readCondition/readQuery,
    // subspaceCensusQuery) that the repository itself calls, so the test no longer carries a twin of them; its three
    // generate_series seeds are typed insertInto(..).select(..) with make_interval for the per-row offset; explainPlanInlined
    // renders literals inline as the old getSQL(INLINED) did. PgVectorRepositoryRawSqlPlanShapeTest and
    // TaxonomyCentroidAnnPlanShapeTest pin the second role's planner through PgContainerHelper.setRolePlannerGuc
    // (the role-planner-guc test changelog, role through requireTestIdentifier, setting from PLANNER_GUC_ALLOWLIST, value
    // on/off/digits; no search_path), and the latter's role and grants are bootstrapServiceRole. The setDeleted UPDATEs are
    // typed updates, TopicsDocCountDeadlockConcurrencyTest's doc_count and assignment-count probes typed selects,
    // SharedCluster's bare CREATE DATABASE is createDatabase (a DataAccessException is unwrapped back to the SQLException
    // its callers saw), Msz9i's current_setting read a select-list DSL.function, ChunkLiveOwnersRecallExtendedIntegrationTest's opt-in REINDEX
    // ctx.set plus PgContainerHelper.reindexIndex (db.changelog-test-reindex-index.xml, runInTransaction="false" because
    // REINDEX of a partitioned index refuses a transaction block: measured on PostgreSQL 17), and ManifestLess's pg_operator
    // join PgCatalogProbes.operatorFunctionLeakproof.
    // nexus-cbo4a 2026-10-19 batch 10, 32 -> 23 (16 -> 10 files; six entries removed outright): the changeset-replay idiom is one
    // PgContainerHelper method pair, replayChangeset / replayChangesetRollback, over a private replayPart whose single
    // execute(sql) is registered in SANCTIONED_STATEMENTS ("PgContainerHelper.java"). It reads one changeset's forward SQL (or
    // its rollback) from the product changelog XML, runs it verbatim on the caller's connection as that connection's role, and
    // returns the SQLWarning messages; a server error surfaces as the driver raised it. Folded onto it, with their
    // extractChangesetSql/collectNotices copies deleted: Taxonomy010BackfillDirectIntegrationTest (1), Taxonomy011ForeignOwnedDiagViewTest
    // (1, its replay helper), Tk070P6aTtlDaysCountedDeleteTest (2), Tk070P6bTtlDaysCountedUpdateTest (1),
    // SchemaRollbackRoundTripIntegrationTest (1, grants-nexus-diag-1) and TopicsDocCountDeadlockConcurrencyTest (2: the pre-fix
    // trigger bodies are replays of taxonomy-003-1/-2, byte-identical to the hand copies once the XML indentation is stripped; the
    // uncounted restore replays of taxonomy-017-1/-2 moved too). The barrier INSERT there is a typed jOOQ multi-row insert
    // rendered with bind markers and prepared before the barrier, bound by hand, executed after it (gate-invisible: the text
    // comes from ctx.render, not a literal). StagingSchemaDropLiquibaseTest's regex extractors and st.execute(body)/(rollback)
    // (gate-invisible by variable name) are folded onto the same pair; the file carried no ceiling entry.
    // nexus-cbo4a 2026-10-20 batch 11, 23 -> 23 (gate-invisible work): PgContainerHelper.runSuperuserDdl (a Connection and a DDL String) and its
    // changelog are DELETED. Its 64 callers (and the private wrappers that fed it: suDdl/ddl/exec/superuserDdl in six tests) were SQL
    // strings in Java that no pattern above could see. They are now typed jOOQ (createTable, dropTable, dropSchema, truncate, grant,
    // revoke, createSchema), existing helpers (createNologinRole, grantRoleWithAdminOption, alterTableOwner, dropRoleRevokingGrants,
    // lockTable) or the batch 11 PgContainerHelper methods over test changelogs that fix the statement and take only validated names
    // (see validatedParameterChangelogs_areNamedOnlyByPgContainerHelper) or per-fixture changelogs with no parameter.
    // Review round 3 (still 23): the pins are now structural. testChangelogs_noSqlBodyIsAPlaceholderOrOpensWithOne reads every changelog-test
    // <sql> body; everyParameterisedTestChangelog_isValidatedOrExempt derives completeness from the resources (every ${-bearing changelog is
    // on VALIDATED_PARAMETER_CHANGELOGS or in EXEMPT_PARAMETERISED_CHANGELOGS with a reason); the named-only-by-PgContainerHelper pin matches
    // the runSuperuserTestChangelog(<conn>, "db/changelog-test/<stem>.xml" call shape in comment-stripped code.
    // nexus-cbo4a 2026-10-20 batch C, 23 -> 17 (10 -> 6 files; four entries removed outright, GraphHopParityTest 2 -> 1): new test function
    // nexus_test.explain_plan(text, boolean x4) RETURNS SETOF text (db.changelog-test-objects.xml, test-objects-explain-plan) behind
    // PgContainerHelper.explainPlanWith(ctx, Query, ExplainOptions): EXPLAIN (ANALYZE, VERBOSE, BUFFERS, COSTS) assembled server side from
    // the four booleans, the statement taking a jOOQ Query only, rendered with every bind inlined, run in the caller's transaction and role.
    // ManifestLessCensusNotesGuardIndexPlanShapeTest (the product MANIFEST_LESS_CENSUS_SQL as a ResultQuery) goes to zero on it.
    // ChunkLiveOwnersRecallExtendedIntegrationTest's exact oracle, its EXPLAIN and its live count are typed (EXISTS over the generated
    // chunk_live_owners table function; ORDER BY Routines.cosineDistance1(..) + 0, never the operator form, so no HNSW index serves it).
    // CombinedQueryParityTest's three stitched oracles and GraphHopParityTest's recursive one are typed joins and DSL.withRecursive ordered
    // by Routines.cosineDistance1, and their runIds helpers are deleted. TaxonomyAssignCrossLateralHnswTest runs the statement cut from
    // assign_from_chashes_1024's deployed prosrc with the fixture's values substituted as jOOQ-rendered literals (a Java literal holds no SQL).
    // nexus-cbo4a 2026-10-20 batch D, 17 -> 10 (6 -> 3 files; GraphHopParityTest, ChunkLiveOwnersInlineRecallIntegrationTest and
    // ChunkLiveOwnersMsz9iScaleIntegrationTest removed outright, 1 + 2 + 4 sites): new test function nexus_test.cosine_order(nexus.vector,
    // nexus.vector) RETURNS double precision (db.changelog-test-objects.xml, test-objects-cosine-order; LANGUAGE sql IMMUTABLE, no SET clause)
    // is the HNSW operator as an inlinable function, so a typed ORDER BY reaches the index (NexusTestCosineOrderInliningTest). The three files'
    // KNN statements, their EXPLAINs and the Msz9i full-population counts are typed Selects over it, run as a bootstrapServiceRole role
    // (nexus_svc holds no USAGE on nexus_test); the EXPLAINs go through PgContainerHelper.explainPlanWith.
    // nexus-cbo4a batch E, 10 -> 5 (3 -> 2 files; CatalogRepositoryTest removed outright, 5 sites): its chunk stub (stubChunk, one embedding
    // column picked by the collection model's dimension), the span-test chunk seed with jsonb metadata, the RLS WITH CHECK cross-tenant
    // catalog_documents insert, the fail-closed no-GUC count and the next_seq read are typed jOOQ over the generated CHUNKS,
    // CATALOG_DOCUMENTS and CATALOG_OWNERS tables, on the same connections, roles and tenant GUC state as before. The WITH CHECK test now
    // sees a DataAccessException and asserts the wrapped PSQLException's message. Left, outside this batch: ArbiterCompletenessTest 1 (the deliberately
    // invalid two-ON-CONFLICT INSERT) and SharedCluster 4 (per-fork cluster control); SqlStringLiteralGateTest's EXEMPT map gives the reasons.
    private static final int TEST_TREE_RAW_SQL_TOTAL_CEILING = 5;

    /**
     * The reduce-only ratchet test itself: walks {@code src/test/java}, scans
     * every file with the SAME {@link #scan} machinery {@link
     * #noRawExecuteSqlInMainSources} uses for src/main, and checks each
     * file's violation count against {@link #TEST_TREE_RAW_SQL_CEILING} in
     * BOTH directions (see that field's javadoc), plus the aggregate {@link
     * #TEST_TREE_RAW_SQL_TOTAL_CEILING}. A file converted to zero raw-SQL
     * call sites must have its entry REMOVED here (not left at 0) -- the
     * "no entry -> zero violations expected" default already covers that
     * case, and a stray {@code file -> 0} entry would be dead weight the
     * stale-fingerprint-style check below cannot distinguish from a real
     * ceiling.
     */
    @Test
    void noRawExecuteSqlRegressionInTestSources() throws IOException {
        Path root = Path.of("src", "test", "java");
        assertThat(root).exists();

        Map<String, Integer> actual = new TreeMap<>();
        try (Stream<Path> files = Files.walk(root)) {
            files.filter(p -> p.toString().endsWith(".java")).forEach(p -> {
                try {
                    String rel = root.relativize(p).toString()
                        .replace(java.io.File.separatorChar, '/');
                    int count = scan(p.getFileName().toString(), Files.readString(p)).size();
                    if (count > 0) {
                        actual.put(rel, count);
                    }
                } catch (IOException e) {
                    throw new RuntimeException(e);
                }
            });
        }

        List<String> violations = new ArrayList<>();
        for (var entry : actual.entrySet()) {
            int declared = TEST_TREE_RAW_SQL_CEILING.getOrDefault(entry.getKey(), 0);
            if (entry.getValue() > declared) {
                violations.add(entry.getKey() + ": REGRESSION -- " + entry.getValue()
                    + " raw-SQL call site(s) found, ceiling declares " + declared
                    + " (new raw SQL added, or a file TEST_TREE_RAW_SQL_CEILING has never seen)");
            }
        }
        for (var entry : TEST_TREE_RAW_SQL_CEILING.entrySet()) {
            int found = actual.getOrDefault(entry.getKey(), 0);
            if (found < entry.getValue()) {
                violations.add(entry.getKey() + ": STALE CEILING -- declares " + entry.getValue()
                    + ", only " + found + " found -- lower this TEST_TREE_RAW_SQL_CEILING entry "
                    + "(and TEST_TREE_RAW_SQL_TOTAL_CEILING) to match, or remove it outright if "
                    + "the file reached zero");
            }
        }

        assertThat(violations)
            .as("service/src/test/java raw-SQL reduce-only ratchet (nexus-cbo4a, "
                + "nexus-zrcj7) -- convert the flagged file's raw execute()/fetch()/"
                + "prepareStatement() calls onto typed jOOQ DSL (a generated table where one "
                + "exists, DSL.table(DSL.name(...))/DSL.field(DSL.name(...), Class) or "
                + "DSLContext#meta() for information_schema/pg_catalog reads, which have no "
                + "jOOQ codegen), then lower or remove its TEST_TREE_RAW_SQL_CEILING entry in "
                + "the SAME edit")
            .isEmpty();

        int total = actual.values().stream().mapToInt(Integer::intValue).sum();
        assertThat(total)
            .as("TEST_TREE_RAW_SQL_TOTAL_CEILING must be lowered in the same edit as any "
                + "TEST_TREE_RAW_SQL_CEILING reduction (reduce-only, mirrors "
                + "EXEMPTION_REGISTRY_CEILING's discipline)")
            .isLessThanOrEqualTo(TEST_TREE_RAW_SQL_TOTAL_CEILING);
    }

    // ── nexus-8kbzu: the gate's own attribution logic under adversarial shapes ──

    /** A violation inside a NESTED class positioned after a sanctioned
     * method must still be flagged — it attributes to the nested method
     * (never sanctioned), not to the preceding sanctioned declaration. */
    @Test
    void attribution_nestedClassAfterSanctionedMethod_isStillFlagged() {
        String synthetic = String.join("\n",
            "public final class PgVectorRepository {",
            "    private void rawVectorFetch() {",
            "        ctx.fetch(\"SELECT sanctioned\");",
            "    }",
            "    static class Sneaky {",
            "        void hide() {",
            "            ctx.execute(\"DROP TABLE evil\");",
            "        }",
            "    }",
            "}");
        // Violation text is blanked (string contents erased by design);
        // assert on the location: line 7 is the nested-class execute call.
        List<String> hits = scan("PgVectorRepository.java", synthetic);
        assertThat(hits)
            .as("nested-class violation must not inherit the sanction")
            .anySatisfy(h -> assertThat(h).startsWith("PgVectorRepository.java:7"));
    }

    /** Package-private (no-modifier) methods are declaration boundaries too. */
    @Test
    void attribution_packagePrivateMethod_resetsSanction() {
        String synthetic = String.join("\n",
            "public final class TaxonomyCentroidRepository {",
            "    private void annQuery() {",
            "        ctx.fetch(\"SELECT sanctioned\");",
            "    }",
            "    void plainMethod() {",
            "        ctx.execute(\"DELETE FROM x\");",
            "    }",
            "}");
        List<String> hits = scan("TaxonomyCentroidRepository.java", synthetic);
        assertThat(hits)
            .anySatisfy(h -> assertThat(h).startsWith("TaxonomyCentroidRepository.java:6"));
    }

    /** A sanctioned method's OWN declared statement, reproduced verbatim,
     * stays excused. */
    @Test
    void attribution_sanctionedMethodViolation_isExcused() {
        String synthetic = String.join("\n",
            "public final class PoolerModeCheck {",
            "    private void fetchShowConfig() {",
            "        ctx.fetch(\"SHOW CONFIG\");",
            "    }",
            "}");
        assertThat(scan("PoolerModeCheck.java", synthetic)).isEmpty();
    }

    /**
     * nexus-rfx2j falsification proof: {@link #sanctionedRegions} matches by
     * bare method name only, with no enclosing-class scoping. A same-named
     * method declared a second time in a different (here: nested) class
     * must be flagged as an ambiguous sanction target, not silently allowed
     * to share the outer method's excusal. Before the fix in {@link #scan},
     * this synthetic source produced ZERO violations for the collision
     * itself (only whatever the decoy's own raw-SQL text happened to
     * trigger) -- verified manually by reverting the {@code regions.size()
     * > 1} check and re-running this test, which then failed for lack of
     * an AMBIGUOUS finding.
     */
    @Test
    void sanctionedRegions_bareNameCollisionAcrossClasses_isFlaggedAmbiguous() {
        String synthetic = String.join("\n",
            "public final class PoolerModeCheck {",
            "    private void fetchShowConfig() {",
            "        ctx.fetch(\"SHOW CONFIG\");",
            "    }",
            "    static class Decoy {",
            "        void fetchShowConfig() {",
            "        }",
            "    }",
            "}");
        List<String> hits = scan("PoolerModeCheck.java", synthetic);
        assertThat(hits)
            .as("a same-named method in a different (nested) class must be flagged as an "
                + "ambiguous sanction target -- sanctionedRegions() cannot tell them apart "
                + "by bare name alone")
            .anySatisfy(h -> assertThat(h).contains("AMBIGUOUS SANCTIONED METHOD NAME")
                .contains("fetchShowConfig"));
    }

    /**
     * nexus-rfx2j falsification proof: {@link #RAW_EXECUTE}'s
     * {@code .resultQuery(} alternation previously matched only an
     * immediate opening quote, unlike its {@code .execute}/{@code .fetch}/
     * {@code .fetchOne}/{@code .fetchAny} siblings, which also match a
     * "sql"/"SQL"-prefixed variable. Reverting the added
     * {@code (\"|sql|SQL|new StringBuilder)} branch back to the old
     * {@code \"} -only form makes this test fail (zero violations) --
     * verified manually before applying the fix below and reverted
     * immediately after confirming it.
     */
    @Test
    void rawExecute_resultQuerySqlPrefixedVariable_isFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void probe() {",
            "        ctx.resultQuery(sqlProbe, bytes);",
            "    }",
            "}");
        List<String> hits = scan("SomeRepo.java", synthetic);
        assertThat(hits)
            .as(".resultQuery(sql-prefixed-variable) must match RAW_EXECUTE, consistent "
                + "with its .execute/.fetch/.fetchOne/.fetchAny siblings")
            .anySatisfy(h -> assertThat(h).contains("resultQuery"));
    }

    /**
     * nexus-cbo4a batch 8 falsification proof (GATE BLIND SPOT closed,
     * critique T2 [24685]): before this batch, {@link #RAW_EXECUTE}'s
     * {@code .executeQuery(}/{@code .executeUpdate(}/{@code .query(}
     * branches were the only three shapes in the whole alternation requiring
     * an IMMEDIATE string literal -- so JDBC's {@code st.executeQuery(sql)}
     * inside a local wrapper like {@code count(Connection, String sql)} was
     * structurally invisible, and so was every CALL SITE feeding that
     * wrapper a literal SQL string, which is where the actual raw-SQL text
     * lives (this is exactly the {@code count}/{@code query} wrapper shape
     * the critique found hiding 49 catalog reads in batch 7). This fixture
     * pins both halves: the widened {@code RAW_EXECUTE} match on the
     * wrapper's own internal call, and the new {@link #localSqlWrapperNames}/
     * {@link #wrapperCallSites} sweep on the literal-fed call site. Reverting
     * either half (the widened alternation, or the call-site sweep) makes
     * the corresponding assertion below fail -- verified manually before
     * landing.
     */
    @Test
    void localSqlWrapper_executeQueryIdentifierArgAndLiteralCallSite_bothFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeSchemaTest {",
            "    private static int count(Connection c, String sql) throws Exception {",
            "        try (Statement st = c.createStatement(); ResultSet rs = st.executeQuery(sql)) {",
            "            rs.next();",
            "            return rs.getInt(1);",
            "        }",
            "    }",
            "    void probe(Connection conn) throws Exception {",
            "        int n = count(conn, \"SELECT count(*) FROM nexus.foo\");",
            "    }",
            "}");
        List<String> hits = scan("SomeSchemaTest.java", synthetic);
        assertThat(hits)
            .as("the wrapper's own st.executeQuery(sql) line -- an identifier argument, "
                + "not a literal -- was structurally invisible before RAW_EXECUTE's "
                + "executeQuery/executeUpdate branches were widened to accept sql/SQL/"
                + "new StringBuilder like every sibling shape")
            .anySatisfy(h -> assertThat(h).contains(".executeQuery(sql"));
        assertThat(hits)
            .as("the call site feeding count() a literal SQL string carries the actual "
                + "raw-SQL text and must be counted as its own violation, distinct from "
                + "the wrapper's generic plumbing")
            .anySatisfy(h -> assertThat(h).contains("LOCAL WRAPPER LITERAL SQL CALL SITE")
                .contains("count")
                .contains("SELECT count(*) FROM nexus.foo"));
    }

    /** Negative counterpart: a call site that passes the SQL text THROUGH a
     * variable rather than a literal carries no visible raw-SQL text at that
     * call site -- {@link #localSqlWrapperNames}'s sweep must not flag it,
     * even though the same wrapper's own internal {@code executeQuery(sql)}
     * line (unrelated to this call site) still produces its one hit. */
    @Test
    void localSqlWrapper_callSiteWithPassthroughVariable_notFlaggedAsLiteralCallSite() {
        String synthetic = String.join("\n",
            "public final class SomeSchemaTest {",
            "    private static int count(Connection c, String sql) throws Exception {",
            "        try (Statement st = c.createStatement(); ResultSet rs = st.executeQuery(sql)) {",
            "            rs.next();",
            "            return rs.getInt(1);",
            "        }",
            "    }",
            "    void probe(Connection conn, String otherSql) throws Exception {",
            "        int n = count(conn, otherSql);",
            "    }",
            "}");
        List<String> hits = scan("SomeSchemaTest.java", synthetic);
        assertThat(hits)
            .as("a passthrough call site (no literal argument) must never produce a LOCAL "
                + "WRAPPER LITERAL SQL CALL SITE entry -- only the wrapper's own internal "
                + "executeQuery(sql) hit is visible here")
            .noneMatch(h -> h.contains("LOCAL WRAPPER LITERAL SQL CALL SITE"));
    }

    // ── nexus-zrcj7 step 4 review follow-up (critic, T2 [24235]): jOOQ's plain-SQL
    //    predicate/sort overloads (.where/.and/.or/.having/.orderBy(String, ...)) --
    //    pos/neg synthetic pairs, one per method, mirroring the resultQuery proof above ──

    @Test
    void rawExecute_whereRawStringOverload_isFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void danger() {",
            "        ctx.selectFrom(TABLE).where(\"col = ?\", val).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic))
            .as(".where(\"...\", ...) -- jOOQ's plain-SQL predicate overload -- must fail loud")
            .anySatisfy(h -> assertThat(h).contains(".where("));
    }

    @Test
    void rawExecute_whereTypedConditionOverload_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void safe() {",
            "        ctx.selectFrom(TABLE).where(TABLE.COL.eq(1)).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic))
            .as(".where(Condition) -- the typed sibling overload -- must never match: no "
                + "string literal follows the open paren")
            .isEmpty();
    }

    @Test
    void rawExecute_andRawStringOverload_isFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void danger() {",
            "        ctx.selectFrom(TABLE).where(cond).and(\"col = ?\", val).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic))
            .as(".and(\"...\", ...) must fail loud")
            .anySatisfy(h -> assertThat(h).contains(".and("));
    }

    @Test
    void rawExecute_andTypedConditionOverload_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void safe() {",
            "        ctx.selectFrom(TABLE).where(cond).and(TABLE.COL.eq(1)).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic)).isEmpty();
    }

    @Test
    void rawExecute_orRawStringOverload_isFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void danger() {",
            "        ctx.selectFrom(TABLE).where(cond).or(\"col = ?\", val).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic))
            .as(".or(\"...\", ...) must fail loud")
            .anySatisfy(h -> assertThat(h).contains(".or("));
    }

    @Test
    void rawExecute_orTypedConditionOverload_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void safe() {",
            "        ctx.selectFrom(TABLE).where(cond).or(TABLE.COL.eq(2)).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic)).isEmpty();
    }

    @Test
    void rawExecute_havingRawStringOverload_isFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void danger() {",
            "        ctx.selectFrom(TABLE).groupBy(TABLE.COL).having(\"count(*) > ?\", n).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic))
            .as(".having(\"...\", ...) must fail loud")
            .anySatisfy(h -> assertThat(h).contains(".having("));
    }

    @Test
    void rawExecute_havingTypedConditionOverload_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void safe() {",
            "        ctx.selectFrom(TABLE).groupBy(TABLE.COL).having(TABLE.COL.gt(1)).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic)).isEmpty();
    }

    @Test
    void rawExecute_orderByRawStringOverload_isFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void danger() {",
            "        ctx.selectFrom(TABLE).orderBy(\"col DESC\").fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic))
            .as(".orderBy(\"...\") must fail loud")
            .anySatisfy(h -> assertThat(h).contains(".orderBy("));
    }

    @Test
    void rawExecute_orderByTypedFieldOverload_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class SomeRepo {",
            "    void safe() {",
            "        ctx.selectFrom(TABLE).orderBy(TABLE.COL.asc()).fetch();",
            "    }",
            "}");
        assertThat(scan("SomeRepo.java", synthetic)).isEmpty();
    }

    // ── nexus-4okz4 increment 5: statement-granular falsification proof ──

    /**
     * THE core non-vacuity proof for item (a): a sanctioned method
     * sheltering a SECOND, DIFFERENT raw statement beyond the one
     * SANCTIONED_STATEMENTS actually declares must fail loud. Under the
     * OLD method-granular gate this would have been silently excused
     * (method name present -> whole region excused); under the new
     * statement-granular gate only the DECLARED text is excused, so the
     * new statement is flagged even though it sits inside a registered
     * method.
     */
    @Test
    void statementGranular_newStatementInSanctionedMethod_isFlagged() {
        String synthetic = String.join("\n",
            "public final class PoolerModeCheck {",
            "    private void fetchShowConfig() {",
            "        ctx.fetch(\"SHOW CONFIG\");",
            "        ctx.execute(\"DROP TABLE nexus.chash_alias\");",
            "    }",
            "}");
        List<String> hits = scan("PoolerModeCheck.java", synthetic);
        assertThat(hits)
            .as("the declared statement stays excused")
            .noneMatch(h -> h.contains("SHOW CONFIG"));
        assertThat(hits)
            .as("a NEW raw statement inside an already-sanctioned method must fail loud, "
                + "even though fetchShowConfig itself is registered")
            .anySatisfy(h -> assertThat(h)
                .contains("UNSANCTIONED STATEMENT")
                .contains("fetchShowConfig")
                .contains("DROP TABLE"));
    }

    /**
     * The reverse-direction non-vacuity proof: a declared statement that no
     * longer appears in the source (renamed, reworded, or removed) must
     * fail loud too — an allowlist entry cannot silently outlive the code
     * it once excused.
     */
    @Test
    void statementGranular_staleFingerprintNeverMatched_isFlagged() {
        String synthetic = String.join("\n",
            "public final class PoolerModeCheck {",
            "    private void fetchShowConfig() {",
            "        ctx.fetch(\"SHOW ADMIN\");",  // reworded -- no longer "SHOW CONFIG"
            "    }",
            "}");
        List<String> hits = scan("PoolerModeCheck.java", synthetic);
        assertThat(hits)
            .as("the declared SHOW CONFIG statement is no longer found -- stale entry")
            .anySatisfy(h -> assertThat(h).contains("STALE SANCTIONED FINGERPRINT")
                .contains("fetchShowConfig"));
        assertThat(hits)
            .as("the reworded statement is itself unsanctioned")
            .anySatisfy(h -> assertThat(h).contains("UNSANCTIONED STATEMENT")
                .contains("SHOW ADMIN"));
    }

    /**
     * Duplicate occurrences of the SAME declared statement beyond the
     * declared count are flagged too (the "counts" half of "per-statement
     * fingerprints/counts") — a copy-pasted second call is not free just
     * because its text matches an already-excused one.
     */
    @Test
    void statementGranular_duplicateOfDeclaredStatement_exceedsCount_isFlagged() {
        String synthetic = String.join("\n",
            "public final class PoolerModeCheck {",
            "    private void fetchShowConfig() {",
            "        ctx.fetch(\"SHOW CONFIG\");",
            "        ctx.fetch(\"SHOW CONFIG\");",
            "    }",
            "}");
        List<String> hits = scan("PoolerModeCheck.java", synthetic);
        assertThat(hits)
            .as("the declared count is 1; a second identical occurrence exceeds it")
            .anySatisfy(h -> assertThat(h).contains("UNSANCTIONED STATEMENT")
                .contains("fetchShowConfig"));
    }

    // ── nexus-4okz4 increment 2 critic follow-up (T2 critique-4okz4-
    //    increment1-2026-08-08 [21850], nit 2) ──

    /**
     * RDR-191 Phase 4 (repoint-batch lane D5, bead nexus-o8dil.41 items 3+4)
     * RETARGET of this canary: {@code nexus.chunks_384/768/1024} and {@code
     * nexus.taxonomy_centroids_384/768/1024} collapsed into ONE unified
     * table each ({@code nexus.chunks} / {@code nexus.taxonomy_centroids}),
     * three nullable typed embedding columns apiece. Dim is now a COLUMN
     * choice, not a TABLE identity — so "how many dim TABLES exist" (the
     * old canary's question, {@code ChashSqlIdioms.CHUNK_TABLES.hasSize(3)})
     * is no longer the drift signal a future dimension change needs. The
     * live signal is {@code DimTables.CHUNKS}/{@code CENTROIDS} map size
     * (pinned below).
     *
     * <p>nexus-o8dil.41 comment 7 (2026-08-13, [22416] Part-9-derived
     * finding): the OLD checklist covered ~16 sites against ~110 real
     * Phase-4 decision sites — about 15%, and it grew reactively, one
     * bullet per site that happened to bite someone. Rewritten here as a
     * list of CHANNELS (a category of place a dim/table fact can live) so a
     * future maintainer checks a CATEGORY, not a stale enumeration that
     * will always be one channel short of the next drift class. Each
     * channel names ONE representative live site as of this lane, not an
     * exhaustive inventory — grep the category, don't trust the example.
     *
     * <ul>
     *   <li><b>Typed jOOQ (single-table-instance-per-dim-key maps).</b>
     *       {@code dev.nexus.service.vectors.DimTables.CHUNKS} / {@code
     *       .CENTROIDS} — the SINGLE authority every typed call site reads
     *       through. A dimension-count change starts and ends here for the
     *       typed channel.</li>
     *   <li><b>Raw-string table names.</b> Sites that build a
     *       schema-qualified table name for string-concatenated SQL MUST
     *       consult {@code DimTables.CHUNKS_TABLE_NAME} / {@code
     *       .CENTROIDS_TABLE_NAME}, never re-derive {@code "nexus.chunks_"
     *       + dim}. Representative: {@code
     *       PgVectorRepository.chunksTable(int)}, {@code
     *       TaxonomyCentroidRepository}'s ANN query, {@code
     *       ChashRepository.PROBE_SQL}.</li>
     *   <li><b>Raw-string column names.</b> Sites selecting/ordering by the
     *       per-dim embedding column in raw SQL MUST consult {@code
     *       DimTables.embeddingColumn(int)}, never hand-roll {@code
     *       "embedding_" + dim} or bare {@code "embedding"}. Representative:
     *       {@code PgVectorRepository.searchWithTokens}/{@code
     *       hybridSearch}'s raw-SQL distance projections, {@code
     *       TaxonomyCentroidRepository.annQuery}.</li>
     *   <li><b>Stored-function bodies (Liquibase, {@code LANGUAGE sql} /
     *       {@code plpgsql}).</b> Nine typed combined-query facades kept
     *       per-dim DELIBERATELY (Decision 2, T2 [22445] — collapsing them
     *       would reintroduce F13's silent-seq-scan regression), plus
     *       {@code gc_quarantine_orphans}/{@code gc_restore_rereferenced}/
     *       {@code gc_expire_quarantine}, {@code assign_from_chashes_<dim>}
     *       (now retargeting BOTH unified tables per the o8dil.47 ruling),
     *       {@code purge_trash}, {@code chash_conformance_report}. A
     *       dimension-count change touches the changelog, not Java, for
     *       this channel.</li>
     *   <li><b>Views.</b> {@code nexus.live_chunks} (dim now DERIVED from
     *       which embedding column is non-null, not a UNION leg), {@code
     *       nexus.collection_vector_stats}.</li>
     *   <li><b>Name-lists (Java constants enumerating dim-bearing table
     *       names or dim ints).</b> {@code
     *       dev.nexus.service.db.TenantScope.VACUUM_ALLOWED_TABLES} / {@code
     *       CatalogRepository.PURGE_VACUUM_TABLES} (three-way lockstep with
     *       the grants channel below, {@code
     *       TenantScopeVacuumMaintainGrantParityTest}); {@code
     *       CatalogRepository.MANIFEST_DIMS} / {@code
     *       COLLECTION_SCOPED_TABLES}; every {@code DIMS}/{@code
     *       VALID_DIMS} array (ChashRepository, TaxonomyCentroidRepository)
     *       — each of these is a loop-over-dim
     *       site that, post-unification, MUST filter on {@code
     *       embedding_<dim> IS NOT NULL} rather than relying on table
     *       membership to scope a dim (the D1 hazard: looping the SAME
     *       unified table N times without that filter silently
     *       triples/N-tuples counts or duplicates rows).</li>
     *   <li><b>Grants.</b> {@code grants-nexus-svc.xml}'s {@code
     *       grants-005-chunks-unify-maintain} changeset (superseding {@code
     *       grants-003}'s frozen chunks_384/768/1024 MAINTAIN list, guarded
     *       by a checksum-neutral {@code preConditions}) — no centroid
     *       analog exists (verified: zero grants ever named a centroid
     *       table).</li>
     *   <li><b>Python taxonomy.</b> {@code chash_tables.py}'s collapsed
     *       inventory (RDR-191 E1, T2 [22463]) and its eight importers.</li>
     *   <li><b>Shell rehearsals.</b> The upgrade-ladder / migration-
     *       rehearsal loops that seed or assert per-dim table names
     *       directly (E3).</li>
     * </ul>
     */
    @Test
    void chunksSchemaCanary_dimensionCountChangeNeedsAllChannelsToldChecklistAbove() {
        assertThat(dev.nexus.service.vectors.DimTables.CHUNKS)
            .as("the typed-jOOQ channel's per-dim key set — the live authority for "
                + "\"how many embedding dimensions are supported\" now that dim is a "
                + "column choice, not a table identity")
            .hasSize(3);
        assertThat(dev.nexus.service.vectors.DimTables.CENTROIDS).hasSize(3);
        // (A third assertion pinned ChashSqlIdioms.CHUNK_TABLES as a single-element list.
        // That class was deleted with the staging routes at nexus-z0o2p.27, its last
        // callers gone; DimTables.CHUNKS_TABLE_NAME is the one table-name authority.)
    }

    // ── nexus-4okz4 increment 5, item (c): mechanical THE INLINE-VS-BIND
    //    RULE enforcement (critic Significant #2, T2 critique-4okz4-
    //    increment3-2026-08-09 [21952]) ──
    //
    // THE INLINE-VS-BIND RULE (nexus-4okz4 increment 3). Its canonical text lived in
    // ChashSqlIdioms' class javadoc until that class was deleted with the staging routes
    // (nexus-z0o2p.27); it is carried here, beside the gate that enforces it.
    //
    // DSL.val(literal) mints an INDEPENDENT bind placeholder (a fresh $N) per TEXTUAL
    // occurrence of the rendered SQL, even when every occurrence comes from the SAME Java
    // Field object reused across clauses. PostgreSQL validates SELECT DISTINCT ON (...)
    // against its leading ORDER BY expressions, and validates GROUP BY coverage of any
    // ungrouped SELECT-list expression, by PARSE-TREE STRUCTURAL EQUALITY, evaluated
    // BEFORE parameter binding. Two occurrences of the identical expression that differ
    // only in which $N they bind are NOT recognised as equal, so PostgreSQL reports a
    // DISTINCT-ON/ORDER-BY mismatch, or "column must appear in the GROUP BY clause", even
    // though both placeholders bind the SAME value at execution time. A fragment used
    // once per statement (a WHERE predicate, a SET target) never hits it; a fragment
    // reused in two clauses that need structural matching does. The fix is DSL.inline(
    // literal), which renders the (jOOQ-escaped) literal directly into the SQL text, so
    // every occurrence is byte-for-byte identical. Safe ONLY for FIXED PROTOCOL
    // CONSTANTS (encoding names such as "UTF8", "hex") hardcoded in the same file, never a
    // value that could originate from a caller or user. Before composing a NEW
    // multi-occurrence DSL statement from shared fragments, check whether a fragment
    // embeds a DSL.val(...) literal; if it does and the same expression is needed twice,
    // inline the literal locally. Do not rediscover this through a PostgreSQL error.

    /** Only a compile-time literal (string/char/numeric/boolean/null) is a
     * safe {@code DSL.inline(...)} argument per THE INLINE-VS-BIND RULE
     * (see the section header above): fixed protocol constants
     * hardcoded in-file, never caller/user-derived values. */
    private static final Pattern COMPILE_TIME_LITERAL = Pattern.compile(
        "^\"[^\"\\\\]*+(?:\\\\.[^\"\\\\]*+)*+\"$"
        + "|^'[^'\\\\]*+(?:\\\\.[^'\\\\]*+)*+'$"
        + "|^-?[0-9][0-9_]*(\\.[0-9_]+)?[fFdDlL]?$"
        + "|^(true|false|null)$");

    static boolean isCompileTimeLiteral(String arg) {
        return COMPILE_TIME_LITERAL.matcher(arg.trim()).matches();
    }

    /** Extract the FIRST top-level argument of a call whose {@code (} is at
     * {@code openParenIdx} — string/char literal interiors are copied
     * through without their contents being mistaken for structural parens
     * or a top-level comma (mirrors {@link #blank}'s quote-skipping, but
     * this scan needs the literal TEXT, not blanked-out spaces). */
    static String firstArg(String src, int openParenIdx) {
        int i = openParenIdx + 1;
        int depth = 1;
        StringBuilder sb = new StringBuilder();
        while (i < src.length() && depth > 0) {
            char c = src.charAt(i);
            if (c == '"' || c == '\'') {
                char q = c;
                sb.append(c);
                i++;
                while (i < src.length() && src.charAt(i) != q) {
                    if (src.charAt(i) == '\\' && i + 1 < src.length()) {
                        sb.append(src.charAt(i));
                        i++;
                    }
                    sb.append(src.charAt(i));
                    i++;
                }
                if (i < src.length()) {
                    sb.append(src.charAt(i));
                    i++;
                }
                continue;
            }
            if (c == '(') {
                depth++;
                sb.append(c);
                i++;
                continue;
            }
            if (c == ')') {
                depth--;
                if (depth == 0) break;
                sb.append(c);
                i++;
                continue;
            }
            if (c == ',' && depth == 1) break;
            sb.append(c);
            i++;
        }
        return sb.toString();
    }

    /** Per-file scan for {@code DSL.inline(...)} call sites whose first
     * argument is not a compile-time literal (nexus-4okz4 increment 5, item
     * (c)) — statement-granular allowlist via {@link
     * #INLINE_NONLITERAL_SANCTIONED}, same discipline as {@link #scan}. */
    static List<String> scanInlineNonLiteralArgs(String fileName, String rawSource) {
        String commentsBlanked = blankComments(rawSource);
        String fullBlanked = blank(rawSource);
        Map<String, java.util.Set<String>> methodAllowed =
            INLINE_NONLITERAL_SANCTIONED.getOrDefault(fileName, Map.of());
        Map<String, List<int[]>> regionsByMethod = new LinkedHashMap<>();
        for (String name : methodAllowed.keySet()) {
            regionsByMethod.put(name, sanctionedRegions(fullBlanked, java.util.Set.of(name)));
        }

        List<String> violations = new ArrayList<>();
        Matcher m = Pattern.compile("\\bDSL\\.inline\\(").matcher(commentsBlanked);
        while (m.find()) {
            int openParen = m.end() - 1;
            String arg = firstArg(commentsBlanked, openParen).trim();
            if (isCompileTimeLiteral(arg)) {
                continue;
            }
            int at = m.start();
            int line = 1 + (int) commentsBlanked.substring(0, at).chars()
                .filter(c -> c == '\n').count();
            String owner = null;
            findOwner:
            for (var e : regionsByMethod.entrySet()) {
                for (int[] r : e.getValue()) {
                    if (r[0] <= at && at < r[1]) {
                        owner = e.getKey();
                        break findOwner;
                    }
                }
            }
            boolean allowed = owner != null && methodAllowed.get(owner).contains(arg);
            if (!allowed) {
                violations.add(fileName + ":" + line + "  DSL.inline(" + arg + ") -- argument "
                    + "is not a compile-time literal (THE INLINE-VS-BIND RULE requires only "
                    + "fixed protocol constants ever be inlined -- see the INLINE-VS-BIND "
                    + "section header in RawSqlGateTest); bind via DSL.val(...) instead, or add a scoped, justified "
                    + "entry to INLINE_NONLITERAL_SANCTIONED if the value is PROVABLY "
                    + "injection-safe by construction despite not being a literal"
                    + (owner != null ? " [inside " + owner + ", but this exact text is not "
                        + "the allowlisted expression]" : ""));
            }
        }
        return violations;
    }

    @Test
    void noNonLiteralDslInlineArgsInMainSources() throws IOException {
        Path root = Path.of("src", "main", "java");
        assertThat(root).exists();

        List<String> violations = new ArrayList<>();
        try (Stream<Path> files = Files.walk(root)) {
            files.filter(p -> p.toString().endsWith(".java")).forEach(p -> {
                try {
                    violations.addAll(scanInlineNonLiteralArgs(
                        p.getFileName().toString(), Files.readString(p)));
                } catch (IOException e) {
                    throw new RuntimeException(e);
                }
            });
        }

        assertThat(violations)
            .as("DSL.inline(...) call sites whose argument is not a compile-time literal — "
                + "see this class's mechanical enforcement of THE INLINE-VS-BIND RULE "
                + "(section header in RawSqlGateTest): only fixed protocol constants "
                + "hardcoded in-file may ever be inlined")
            .isEmpty();
    }

    @Test
    void inlineRule_nonLiteralArgOutsideAllowlist_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger(String userInput) {",
            "        ctx.select(DSL.inline(userInput)).fetch();",
            "    }",
            "}");
        assertThat(scanInlineNonLiteralArgs("Whatever.java", synthetic))
            .as("a caller-derived DSL.inline argument outside the allowlist must fail loud")
            .isNotEmpty();
    }

    @Test
    void inlineRule_literalArgs_areExcusedWithoutAnyAllowlistEntry() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void safe() {",
            "        ctx.select(DSL.inline(\"UTF8\"), DSL.inline(0), DSL.inline(true)).fetch();",
            "    }",
            "}");
        assertThat(scanInlineNonLiteralArgs("Whatever.java", synthetic)).isEmpty();
    }

    @Test
    void inlineRule_allowlistedExpression_isExcusedOnlyForItsExactText() {
        String synthetic = String.join("\n",
            "public final class VectorBinding {",
            "    void sql() {",
            "        ctx.render().visit(DSL.inline(v == null ? null : v.toString()));",
            "    }",
            "}");
        assertThat(scanInlineNonLiteralArgs("VectorBinding.java", synthetic)).isEmpty();

        String drifted = String.join("\n",
            "public final class VectorBinding {",
            "    void sql() {",
            "        ctx.render().visit(DSL.inline(someOtherExpression()));",
            "    }",
            "}");
        assertThat(scanInlineNonLiteralArgs("VectorBinding.java", drifted))
            .as("the allowlist is text-scoped, not method-scoped -- a DIFFERENT non-literal "
                + "expression inside the same allowlisted method still fails")
            .isNotEmpty();
    }

    // ── nexus-zrcj7 step 4 (Sam's no-SQL-strings-in-Java directive): widened scan for
    //    DSL.field/DSL.condition/DSL.query/DSL.table string-literal templates that carry
    //    ASSEMBLED SQL TEXT rather than a bare protocol-constant identifier reference.
    //    Scans BOTH src/main AND src/test -- the earlier RAW_EXECUTE-family scans
    //    ({@link #noRawExecuteSqlInMainSources} etc.) stay src/main-only this cycle; see
    //    this test's own javadoc for why the test-source population is a separate,
    //    reported (not silently absorbed) finding ──

    /**
     * Marks a {@code DSL.field}/{@code DSL.condition}/{@code DSL.query}/{@code
     * DSL.table} string-literal FIRST argument as assembled SQL TEXT rather than a bare
     * identifier/pseudo-column reference: any whitespace character, a substring matching
     * one of PostgreSQL's comparison/JSON operators, or one of {@code (}/{@code ,}/{@code
     * '} — a function-call or literal-bearing shape carries real SQL text even with no
     * space and no comparison operator at all (critic finding, nexus-zrcj7 review of
     * commit 3ae405673, T2 critique-24233: the original whitespace-or-operator check
     * alone let a space-free call template like {@code "GREATEST(a,b)"} or {@code
     * "nextval('nexus.seq')"} slip through undetected). Verified against the live tree's
     * census (nexus-zrcj7 gate javadoc history, 67 call sites / 5 files): 60 bare
     * references like {@code "EXCLUDED.name"} or {@code "catalog_owners.next_seq"} have
     * NEITHER a space, an operator, NOR a paren/comma/quote, and are left alone; every
     * genuine fragment this bead converted ({@code "metadata ->> {0}"}, {@code
     * "GREATEST(catalog_owners.next_seq, EXCLUDED.next_seq)"}, {@code
     * "CAST(split_part(tumbler_prefix, '.', 2) AS INTEGER)"}) has at least one trigger.
     * The pass-through set stays exactly the letters/digits/underscore/dot a bare or
     * dotted identifier is made of (plus double-quoted-identifier syntax, which uses
     * {@code "} rather than {@code (}/{@code ,}/{@code '} and so is unaffected by this
     * widening) — nothing else survives unflagged.
     */
    private static final String[] SQL_OPERATOR_SUBSTRINGS =
        {"->>", "->", "<=", ">=", "<>", "!=", "::", "=", "<", ">", "(", ",", "'"};

    static boolean looksLikeAssembledSql(String literalBody) {
        if (literalBody.chars().anyMatch(Character::isWhitespace)) {
            return true;
        }
        for (String op : SQL_OPERATOR_SUBSTRINGS) {
            if (literalBody.contains(op)) {
                return true;
            }
        }
        return false;
    }

    /** The literal TEXT between a string literal's opening quote (at {@code
     * openQuoteIdx}) and its matching unescaped closing quote -- delimiters excluded,
     * escape sequences copied through verbatim (mirrors {@link #firstArg}'s own
     * quote-skipping, narrowed to just the literal body). */
    static String stringLiteralBody(String src, int openQuoteIdx) {
        StringBuilder sb = new StringBuilder();
        int i = openQuoteIdx + 1;
        while (i < src.length() && src.charAt(i) != '"') {
            if (src.charAt(i) == '\\' && i + 1 < src.length()) {
                sb.append(src.charAt(i));
                i++;
            }
            sb.append(src.charAt(i));
            i++;
        }
        return sb.toString();
    }

    /** Per-file scan: every {@code DSL.(field|condition|query|table)("...")} call site
     * whose string-literal first argument is flagged by {@link #looksLikeAssembledSql},
     * PLUS every {@code DSL.sql(...)} call site unconditionally (critic finding,
     * nexus-zrcj7 step 4 review, T2 [24235]: {@code DSL.sql(...)} is jOOQ's raw-SQL-
     * fragment constructor -- it is raw SQL BY DEFINITION regardless of its argument's
     * content, so unlike {@code DSL.field}/{@code condition}/{@code query}/{@code table}
     * there is no bare-identifier pass-through category for it at all; any use is a hit).
     * Runs against {@link #blankComments} (like {@link #scanInlineNonLiteralArgs}) so a
     * javadoc/comment MENTION of one of these templates is never mistaken for a live
     * call site. {@code DSL.table(DSL.name(...))} -- the safe quoted-identifier idiom
     * {@code ChashCensus.java}/{@code StagingPromoteOps.java} already use for dynamic
     * relation names -- never matches: its first argument is a nested call, not an
     * immediate string literal. */
    static List<String> scanDslTemplates(String fileName, String rawSource) {
        String commentsBlanked = blankComments(rawSource);
        List<String> violations = new ArrayList<>();
        Matcher m = Pattern.compile("\\bDSL\\.(field|condition|query|table)\\(\\s*\"")
            .matcher(commentsBlanked);
        while (m.find()) {
            int openQuote = m.end() - 1;
            String body = stringLiteralBody(commentsBlanked, openQuote);
            if (!looksLikeAssembledSql(body)) {
                continue;
            }
            int line = 1 + (int) commentsBlanked.substring(0, m.start()).chars()
                .filter(c -> c == '\n').count();
            violations.add(fileName + ":" + line + "  DSL." + m.group(1) + "(\"" + body
                + "\", ...) -- string-literal argument carries assembled SQL text (a space "
                + "or an operator), not a bare identifier reference; move it onto a typed "
                + "jOOQ DSL call (DSL.jsonbGetAttribute(AsText)/DSL.greatest/DSL.function/"
                + "DSL.excluded and friends) or, if the expression genuinely has no typed "
                + "form, into a Liquibase function + generated jOOQ routine table (see "
                + "EXEMPTION_REGISTRY for the genuinely-unavoidable exception list)");
        }
        // DSL.sql(...) needs no argument-content check (unconditionally raw), so this
        // scans the FULLY blanked source (blank(), not blankComments()) -- unlike the
        // field/condition/query/table matcher above, which needs the argument literal's
        // CONTENT visible. Matching against blank() also protects this class's OWN
        // synthetic test fixtures: a fixture string like {@code "... DSL.sql(\"1 = 1\")
        // ..."} embeds the TEXT "DSL.sql(" inside an outer Java string literal in THIS
        // file's own source, which blank() blanks out along with every other string
        // literal's contents -- a live call site in real code is never inside a string
        // literal, so it stays visible.
        String fullyBlanked = blank(rawSource);
        Matcher sqlMethod = Pattern.compile("\\bDSL\\.sql\\(").matcher(fullyBlanked);
        while (sqlMethod.find()) {
            int line = 1 + (int) fullyBlanked.substring(0, sqlMethod.start()).chars()
                .filter(c -> c == '\n').count();
            violations.add(fileName + ":" + line + "  DSL.sql(...) -- jOOQ's raw-SQL-"
                + "fragment escape hatch is raw SQL by definition, regardless of its "
                + "argument's content; there is no bare-identifier pass-through for this "
                + "call -- move it onto a typed jOOQ DSL call or register a genuine "
                + "EXEMPTION_REGISTRY entry");
        }
        return violations;
    }

    /**
     * Scans BOTH {@code src/main/java} AND {@code src/test/java} for {@link
     * #scanDslTemplates} violations. Unlike the RAW_EXECUTE-family scans, this
     * detector's src/test walk is SAFE to enable today: a census taken before this
     * scan existed found ZERO real {@code DSL.field}/{@code DSL.condition}/{@code
     * DSL.query}/{@code DSL.table} string-literal-first-argument call sites anywhere
     * under {@code src/test/java} (the only hits were this class's OWN javadoc
     * mentions, already excluded by the {@link #blankComments} pass). Extending
     * {@link #noRawExecuteSqlInMainSources}'s RAW_EXECUTE-family walk to src/test the
     * same way would NOT be safe today — a census taken the same session found 554
     * pre-existing {@code .execute}/{@code .fetch}/{@code .resultQuery}-family raw-SQL
     * call sites across 129 test files (EXPLAIN-based plan-shape harnesses, Testcontainers
     * bootstrap DDL, Liquibase-driven schema tests), none reviewed or registered in any
     * exemption structure. Widening that walk is a SEPARATE, much larger piece of work
     * this bead's step 4 scope does not cover — reported, not silently absorbed here nor
     * silently left unmentioned (see this session's final report / T2 write-back for the
     * finding, per "stop and report" rather than either exploding the build or fabricating
     * an unreviewed 554-entry exemption list).
     */
    @Test
    void noRawSqlDslTemplatesInMainOrTestSources() throws IOException {
        List<String> violations = new ArrayList<>();
        for (String root : List.of("main", "test")) {
            Path r = Path.of("src", root, "java");
            assertThat(r).exists();
            try (Stream<Path> files = Files.walk(r)) {
                files.filter(p -> p.toString().endsWith(".java")).forEach(p -> {
                    try {
                        violations.addAll(scanDslTemplates(
                            p.getFileName().toString(), Files.readString(p)));
                    } catch (IOException e) {
                        throw new RuntimeException(e);
                    }
                });
            }
        }
        assertThat(violations)
            .as("DSL.field/DSL.condition/DSL.query/DSL.table string-literal templates "
                + "carrying assembled SQL text -- see scanDslTemplates's own javadoc")
            .isEmpty();
    }

    @Test
    void dslTemplate_operatorTemplate_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        Field<String> mv = DSL.field(\"metadata ->> {0}\", String.class, key);",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("an operator embedded in a DSL.field string template must fail loud")
            .anySatisfy(h -> assertThat(h).contains("metadata ->> {0}"));
    }

    @Test
    void dslTemplate_greatestFunctionCallTemplate_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        Field<Long> f = DSL.field(\"GREATEST(a.x, EXCLUDED.x)\", Long.class);",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a space-separated function-call template must fail loud even with no "
                + "explicit comparison operator")
            .anySatisfy(h -> assertThat(h).contains("GREATEST"));
    }

    @Test
    void dslTemplate_bareExcludedIdentifierReference_isExcusedWithoutAnyRegistration() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void safe() {",
            "        Field<String> f = DSL.field(\"EXCLUDED.name\", String.class);",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a bare ON CONFLICT pseudo-table identifier reference (no space, no "
                + "operator) is not assembled SQL text and needs no exemption entry")
            .isEmpty();
    }

    /** Critic finding, T2 critique-24233: a SPACE-FREE function-call template (no
     * comparison operator, no whitespace at all) must still fail loud — the pre-widening
     * check missed exactly this shape. */
    @Test
    void dslTemplate_spaceFreeFunctionCallTemplate_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        Field<Long> f = DSL.field(\"GREATEST(a,b)\", Long.class);",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a space-free, operator-free function-call template (a bare comma and "
                + "parens) must still fail loud")
            .anySatisfy(h -> assertThat(h).contains("GREATEST(a,b)"));
    }

    /** Critic finding, T2 critique-24233: a space-free literal-bearing template
     * ({@code nextval('nexus.seq')}) must fail loud too — the single-quoted SQL string
     * literal it carries is exactly the shape the pre-widening check missed alongside
     * the space-free function call above. */
    @Test
    void dslTemplate_spaceFreeLiteralBearingTemplate_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        Field<Long> f = DSL.field(\"nextval('nexus.seq')\", Long.class);",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a space-free template embedding a single-quoted SQL literal must fail loud")
            .anySatisfy(h -> assertThat(h).contains("nextval"));
    }

    /** A bare DOTTED identifier reference (no {@code EXCLUDED.} prefix, no space, no
     * operator, no paren/comma/quote) stays excused — the pass-through category is
     * "letters/digits/underscore/dot", not merely "starts with EXCLUDED". */
    @Test
    void dslTemplate_bareDottedIdentifierReference_isExcusedWithoutAnyRegistration() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void safe() {",
            "        Field<Long> f = DSL.field(\"catalog_owners.next_seq\", Long.class);",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a bare dotted table.column identifier reference (no space, no operator, "
                + "no paren/comma/quote) is not assembled SQL text and needs no exemption "
                + "entry")
            .isEmpty();
    }

    @Test
    void dslTemplate_dslNameIdiomForDynamicRelationNames_isNeverMatched() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void safe() {",
            "        Table<?> t = DSL.table(DSL.name(\"staging\", \"chunks\"));",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("DSL.table(DSL.name(...)) is the safe quoted-identifier idiom, not a "
                + "string-literal template -- its first argument is a nested call, never "
                + "an immediate string literal, so the detector's own regex anchor never "
                + "matches it")
            .isEmpty();
    }

    @Test
    void dslTemplate_javadocMentionOfATemplate_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    /** formerly a raw {@code DSL.field(\"GREATEST(a, b)\", Long.class)} template */",
            "    void safe() {",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a javadoc/comment MENTION of a retired template must never be mistaken "
                + "for a live call site")
            .isEmpty();
    }

    /** Critic finding, T2 [24235]: {@code DSL.sql(...)} is raw SQL by definition --
     * unconditionally flagged, with no bare-identifier pass-through category at all
     * (unlike {@code DSL.field}/{@code condition}/{@code query}/{@code table}, whose
     * argument content decides the verdict). */
    @Test
    void dslTemplate_dslSqlEscapeHatch_isAlwaysFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        ctx.select(DSL.field(\"x\", Integer.class)).where(DSL.sql(\"1 = 1\")).fetch();",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("DSL.sql(...) must fail loud unconditionally")
            .anySatisfy(h -> assertThat(h).contains("DSL.sql(...)"));
    }

    @Test
    void dslTemplate_dslSqlJavadocMention_isNotFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    /** formerly used {@code DSL.sql(\"1 = 1\")} here */",
            "    void safe() {",
            "    }",
            "}");
        assertThat(scanDslTemplates("Whatever.java", synthetic))
            .as("a javadoc/comment MENTION of DSL.sql(...) must never be mistaken for a "
                + "live call site")
            .isEmpty();
    }

    // ── nexus-cbo4a batch 9 item 0 (Sam's directive, 2026-09-05, nexus-zrcj7): no
    //    session search_path, ever. This class's PRODUCTION connectionInitSql
    //    ("SET search_path TO nexus, t1, public" on Main.java's HikariConfig) and
    //    its ~11 test copies (8 setConnectionInitSql call sites plus 3 "-c
    //    search_path=..." datasource-property sites across 2 files) are deleted,
    //    not sanctioned, in this same batch. This scan makes sure neither shape
    //    can come back. Batch 9 item 1 (2026-09-07) widened the same scan to the
    //    ROLE-level {@code ALTER ROLE ... SET search_path} shape too -- the
    //    remaining ~24 per-class literals plus {@code db.changelog-test-role.xml}'s
    //    own line were all folded onto {@code PgContainerHelper.bootstrapServiceRole}
    //    (which now sets no search_path at all) in that same batch, so this scan's
    //    zero-tolerance claim covers all three shapes with no grandfathered
    //    population. SharedClusterMutationFalsifyTest's poison-value ALTER ROLE
    //    (nexus-tyiht) lives in db.changelog-test-role-search-path-poison.xml since
    //    nexus-cbo4a batch 7, so the Java scan has no exemption left; see
    //    {@link #testChangelogs_setSearchPathOnlyToThePoisonSchema}. ──

    /** Per-file scan: every {@code setConnectionInitSql(...)} call site (unconditional --
     * this method sets a SESSION-level search_path/GUC string on a connection pool, and
     * every legitimate schema reference already goes through schema-qualified jOOQ
     * generated Tables/Routines or a function-pinned {@code SET search_path} in the
     * function definition itself, so there is no remaining legitimate caller), PLUS
     * every string literal matching the PostgreSQL JDBC {@code options} connection-
     * property shape used to set a search_path GUC (the "dash-c" idiom two test files
     * used as an alternative to {@code setConnectionInitSql}). The first half runs
     * against the FULLY {@link #blank}ed source (comments AND string-literal contents
     * blanked, delimiters kept) -- matching {@link #scanDslTemplates}'s own {@code
     * DSL.sql(...)} precedent -- since {@code setConnectionInitSql} is a bare method
     * call, never itself string content, so full blanking both hides this class's own
     * synthetic fixtures/violation text (each embeds the identifier inside a Java
     * string literal) AND still catches every live call site (code, never string
     * content). The second half needs the connection-option STRING'S OWN CONTENT
     * visible to match at all, so it runs against {@link #blankComments} instead
     * (comments only); this file's own fixtures and messages therefore build that
     * shape via string concatenation rather than one contiguous literal, so this
     * class's own real source never spells the shape out as a single matchable run --
     * exactly how {@link #scanDslTemplates}'s field/condition/query/table matcher
     * keeps its own risky-looking fixture text inside a blanked comment instead.
     *
     * <p><b>Third branch, added nexus-cbo4a batch 9 item 1 (2026-09-07):</b> the
     * ROLE-level {@code ALTER ROLE <role> SET search_path TO <schema list>} shape --
     * deferred out of batch 9 item 0's scope, folded in this batch onto {@code
     * PgContainerHelper.bootstrapServiceRole} (which now sets no search_path at all).
     * Same STRING-CONTENT visibility requirement as the "-c" branch above, so it also
     * runs against {@link #blankComments} and this class's own fixture-building
     * literals split the "ALTER ROLE" / "SET search_path" pair via concatenation for
     * the same reason. No exemptions: the one poison-value proof (nexus-tyiht) moved
     * to a test changelog in nexus-cbo4a batch 7. */
    static List<String> scanSessionSearchPathReliance(String fileName, String rawSource) {
        String fullyBlanked = blank(rawSource);
        String commentsBlanked = blankComments(rawSource);
        List<String> violations = new ArrayList<>();

        Matcher initSql = Pattern.compile("\\bsetConnectionInitSql\\s*\\(").matcher(fullyBlanked);
        while (initSql.find()) {
            int line = 1 + (int) fullyBlanked.substring(0, initSql.start()).chars()
                .filter(c -> c == '\n').count();
            violations.add(fileName + ":" + line + "  setConnectionInitSql(...) -- session "
                + "search_path (or any other session-level init SQL) on a connection pool is "
                + "retired (Sam's directive, nexus-zrcj7, 2026-09-05); every legitimate schema "
                + "reference already goes through schema-qualified jOOQ Tables/Routines or a "
                + "function-pinned SET search_path in the function definition itself");
        }

        Matcher optionsProp = Pattern.compile("-c\\s+search_path\\s*=").matcher(commentsBlanked);
        while (optionsProp.find()) {
            int line = 1 + (int) commentsBlanked.substring(0, optionsProp.start()).chars()
                .filter(c -> c == '\n').count();
            violations.add(fileName + ":" + line + "  a PostgreSQL JDBC \"options\" "
                + "connection-property string setting a search_path GUC -- the "
                + "addDataSourceProperty(\"options\", ...) equivalent of "
                + "setConnectionInitSql; same retirement, same reason");
        }

        Matcher alterRole = Pattern.compile(
            "(?i)ALTER\\s+ROLE\\b[\\s\\S]{0,300}?SET\\s+search_path\\s*(?:TO\\b|=)\\s*\\\"?([A-Za-z0-9_]+)")
            .matcher(commentsBlanked);
        while (alterRole.find()) {
            int line = 1 + (int) commentsBlanked.substring(0, alterRole.start()).chars()
                .filter(c -> c == '\n').count();
            violations.add(fileName + ":" + line + "  ALTER ROLE ... SET search_path -- "
                + "role-level session search_path reliance is retired (Sam's directive, "
                + "nexus-zrcj7, 2026-09-05); fold onto PgContainerHelper.bootstrapServiceRole "
                + "(sets no search_path) and qualify every schema reference through "
                + "generated jOOQ Tables/Routines instead");
        }

        return violations;
    }

    /**
     * Scans BOTH {@code src/main/java} AND {@code src/test/java} for {@link
     * #scanSessionSearchPathReliance} violations (all three branches: {@code
     * setConnectionInitSql}, the "-c search_path=" datasource property, and
     * ROLE-level {@code ALTER ROLE ... SET search_path}). Zero-tolerance in both
     * trees: batch 9 item 0 converted every known connection-level call site
     * (Main.java's production pool plus 8 test setConnectionInitSql copies and 3
     * "-c search_path=" datasource-property sites across 2 files), and batch 9
     * item 1 converted every known role-level call site (~24 per-class literals
     * plus {@code db.changelog-test-role.xml}'s own line, all folded onto {@code
     * PgContainerHelper.bootstrapServiceRole}), so there is no grandfathered
     * population to ratchet against, unlike {@link #noRawExecuteSqlRegressionInTestSources}.
     * The one exemption ({@code SharedClusterMutationFalsifyTest}'s poison-value
     * falsification proof) is matched inside the scan itself, not carved out here.
     */
    @Test
    void noSessionSearchPathConnectionOptionInMainOrTestSources() throws IOException {
        List<String> violations = new ArrayList<>();
        for (String root : List.of("main", "test")) {
            Path r = Path.of("src", root, "java");
            assertThat(r).exists();
            try (Stream<Path> files = Files.walk(r)) {
                files.filter(p -> p.toString().endsWith(".java")).forEach(p -> {
                    try {
                        violations.addAll(scanSessionSearchPathReliance(
                            p.getFileName().toString(), Files.readString(p)));
                    } catch (IOException e) {
                        throw new RuntimeException(e);
                    }
                });
            }
        }
        assertThat(violations)
            .as("session- or role-level search_path reliance (setConnectionInitSql(...), a "
                + "PostgreSQL JDBC \"options\" property setting the same GUC, or ALTER ROLE "
                + "... SET search_path) -- see scanSessionSearchPathReliance's own javadoc; "
                + "never sanctioned, always convert onto schema-qualified jOOQ "
                + "Tables/Routines or a function-pinned SET search_path")
            .isEmpty();
    }

    @Test
    void searchPathReliance_setConnectionInitSql_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        cfg.setConnectionInitSql(\"SET search_path TO nexus, t1, public\");",
            "    }",
            "}");
        assertThat(scanSessionSearchPathReliance("Whatever.java", synthetic))
            .as("setConnectionInitSql(...) must fail loud unconditionally")
            .anySatisfy(h -> assertThat(h).contains("setConnectionInitSql"));
    }

    @Test
    void searchPathReliance_dataSourcePropertyOptionsShape_isFlagged() {
        // The "-c " / "search_path=..." split below is deliberate (nexus-cbo4a batch 9
        // item 0 follow-up, T2 [24718]'s own gate-blind-spot fix): this file's OWN raw
        // source must never spell the shape out as one contiguous run, or the outer
        // noSessionSearchPathConnectionOptionInMainOrTestSources walk flags THIS
        // fixture when it scans RawSqlGateTest.java itself (blankComments leaves
        // string content visible, unlike blank). Concatenation reassembles the exact
        // target text at runtime, which is what this isolated unit test exercises.
        String dashCOption = "-c " + "search_path=nexus,public";
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() {",
            "        config.addDataSourceProperty(\"options\", \"" + dashCOption + "\");",
            "    }",
            "}");
        assertThat(scanSessionSearchPathReliance("Whatever.java", synthetic))
            .as("the PostgreSQL JDBC \"options\" search_path connection-property shape "
                + "must fail loud")
            .anySatisfy(h -> assertThat(h).contains("search_path GUC"));
    }

    @Test
    void searchPathReliance_javadocMention_isNotFlagged() {
        // Same deliberate split as searchPathReliance_dataSourcePropertyOptionsShape_isFlagged
        // above -- this fixture's own javadoc-mention text must not spell the "-c
        // search_path=" shape out as one contiguous run in RawSqlGateTest.java's own
        // source either, even though it sits inside a FAKE javadoc comment from the
        // synthetic source's perspective (the outer walk sees only real string-literal
        // content here, not a real Java comment of THIS file).
        String dashCOption = "-c " + "search_path=nexus,public";
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    /** formerly used {@code setConnectionInitSql(\"SET search_path TO nexus, "
                + "public\")} and \"" + dashCOption + "\" here */",
            "    void safe() {",
            "    }",
            "}");
        assertThat(scanSessionSearchPathReliance("Whatever.java", synthetic))
            .as("a javadoc/comment MENTION of either retired shape must never be mistaken "
                + "for a live call site")
            .isEmpty();
    }

    /** nexus-cbo4a batch 9 item 1: this used to be a NEGATIVE fixture
     * ({@code searchPathReliance_alterRoleShape_isDeliberatelyNotFlagged}) proving
     * the shape was deliberately out of scope. Batch 9 item 1 folded every real
     * ALTER ROLE ... SET search_path call site onto {@code
     * PgContainerHelper.bootstrapServiceRole} (which sets no search_path at all),
     * so the deferral is over and this is now a POSITIVE detection proof. */
    @Test
    void searchPathReliance_alterRoleShape_isFlagged() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void danger() throws Exception {",
            "        su.createStatement().execute(\"ALTER ROLE nexus_svc SET search_path TO "
                + "nexus, public\");",
            "    }",
            "}");
        assertThat(scanSessionSearchPathReliance("Whatever.java", synthetic))
            .as("ALTER ROLE ... SET search_path must fail loud (Sam's directive, "
                + "nexus-zrcj7, 2026-09-05: no session/role search_path reliance, ever)")
            .anySatisfy(h -> assertThat(h).contains("ALTER ROLE"));
    }

    /** Spelling variants PostgreSQL accepts for the same statement (review fold-in,
     * T2 [24827] Significant #1): {@code =} instead of {@code TO}, lowercase keywords,
     * and a quoted target identifier all name the same role-level reliance and must
     * all be caught; the scan is case-insensitive and accepts either assignment form. */
    @Test
    void searchPathReliance_alterRoleAlternateSpellings_areFlagged() {
        // Each target is split after the assignment token so this file's OWN raw
        // source never spells the shape contiguously (same reason as the
        // dataSourcePropertyOptionsShape fixture above: the outer walk scans this file).
        for (String stmt : List.of(
                "alter role nexus_svc set search_path = " + "nexus, public",
                "ALTER ROLE nexus_svc SET search_path=" + "\"nexus\", public",
                "ALTER ROLE \" + role + \" SET search_path TO " + "nexus")) {
            String synthetic = String.join("\n",
                "public final class Whatever {",
                "    void danger() throws Exception {",
                "        su.createStatement().execute(\"" + stmt + "\");",
                "    }",
                "}");
            assertThat(scanSessionSearchPathReliance("Whatever.java", synthetic))
                .as("spelling variant must still fail loud: " + stmt)
                .anySatisfy(h -> assertThat(h).contains("ALTER ROLE"));
        }
    }

    /** The poison value is no longer exempt in Java (nexus-cbo4a batch 7): its one
     * legitimate use is db.changelog-test-role-search-path-poison.xml. */
    @Test
    void searchPathReliance_alterRoleShapePoisonValue_isFlaggedInJava() {
        String synthetic = String.join("\n",
            "public final class Whatever {",
            "    void poisonProof() throws Exception {",
            "        su.createStatement().execute(\"ALTER ROLE nexus_svc SET search_path TO "
                + "yhmav_poison_schema, public\");",
            "    }",
            "}");
        assertThat(scanSessionSearchPathReliance("Whatever.java", synthetic))
            .as("a poison-schema ALTER ROLE in Java flags like any other; the proof's "
                + "statement belongs in its test changelog")
            .anySatisfy(h -> assertThat(h).contains("ALTER ROLE"));
    }

    /**
     * Every test changelog (nexus-cbo4a batch 7): an {@code ALTER ROLE|USER|DATABASE ... SET search_path}
     * ({@code TO} or {@code =}) in a {@code <sql>} body may appear only in
     * db.changelog-test-role-search-path-poison.xml, and only with the poison schema written literally, so
     * no parameterised changelog can bring back the retired reliance (nexus-zrcj7). XML comments are
     * stripped first, so prose describing the statement is not read as one; a function-pinned
     * {@code SET search_path = ...} inside a function body has no ALTER ROLE|USER|DATABASE and is not this shape.
     */
    @Test
    void testChangelogs_setSearchPathOnlyToThePoisonSchema() throws IOException {
        Path dir = Path.of("src", "test", "resources", "db", "changelog-test");
        List<Path> xmls;
        try (var walk = Files.list(dir)) {
            xmls = walk.filter(p -> p.toString().endsWith(".xml")).toList();
        }
        assertThat(xmls).as("test changelogs found").hasSizeGreaterThan(20);
        Pattern sqlBody = Pattern.compile("(?is)<sql\\b[^>]*>(.*?)</sql>");
        Pattern roleSet = Pattern.compile(
            "(?i)ALTER\\s+(?:ROLE|USER|DATABASE)\\b[^;]*?\\bSET\\s+search_path\\s*(?:\\bTO\\b|=)\\s*([^;\\n]*)");
        List<String> offenders = new ArrayList<>();
        int poisonHits = 0;
        for (Path xml : xmls) {
            String text = Files.readString(xml).replaceAll("(?s)<!--.*?-->", "");
            Matcher body = sqlBody.matcher(text);
            while (body.find()) {
                Matcher m = roleSet.matcher(body.group(1));
                while (m.find()) {
                    boolean poison = xml.getFileName().toString().equals("db.changelog-test-role-search-path-poison.xml")
                        && m.group(1).trim().equals("yhmav_poison_schema, public");
                    if (poison) {
                        poisonHits++;
                    } else {
                        offenders.add(xml.getFileName() + ": " + m.group().trim());
                    }
                }
            }
        }
        assertThat(offenders).as("role-level search_path is retired (nexus-zrcj7)").isEmpty();
        assertThat(poisonHits).as("the poison changelog's one statement is what the scan must see").isEqualTo(1);
    }

    /**
     * The parameterised role-GUC changelog (nexus-cbo4a batch 9) has one caller: {@code
     * PgContainerHelper#setRolePlannerGuc}, which checks the role, the planner allowlist and the value before they
     * reach the changeset's {@code ALTER ROLE ${role} SET ${guc} = ${value}}. A second test naming the changelog
     * would run it with arguments nobody validated, so only PgContainerHelper.java may name it. The needle is
     * assembled here so this file does not name it either.
     */
    @Test
    void roleGucChangelog_isNamedOnlyByPgContainerHelper() throws IOException {
        String needle = "db.changelog-test-role-" + "planner-guc.xml";
        List<String> namers = new ArrayList<>();
        int scanned = 0;
        try (Stream<Path> files = Files.walk(Path.of("src", "test", "java"))) {
            for (Path p : files.filter(f -> f.toString().endsWith(".java")).toList()) {
                scanned++;
                if (Files.readString(p).contains(needle)) {
                    namers.add(p.getFileName().toString());
                }
            }
        }
        assertThat(scanned).as("test sources scanned").isGreaterThan(100);
        assertThat(namers).as("the only test source that may name the role-GUC changelog")
            .containsExactly("PgContainerHelper.java");
    }

    /**
     * The parameterised test changelogs whose every use is one {@code PgContainerHelper} method that validates its
     * arguments first (nexus-cbo4a batch 11, widened in review). A changelog on this list is reached only by the call
     * shape {@code runSuperuserTestChangelog(<conn>, "db/changelog-test/<stem>.xml", ...} inside PgContainerHelper,
     * and no other test source names it in code. Stems, without {@code db.changelog-test-} and {@code .xml}.
     */
    private static final List<String> VALIDATED_PARAMETER_CHANGELOGS = List.of(
        // batch 11
        "role-application-name-poison", "role-granted-by", "schema-authorization", "table-storage-set",
        "table-storage-reset", "hnsw-index-collection", "hnsw-index-collection-tenant", "hnsw-index",
        // RDR-229 P3.5b (nexus-p2m1x.24): PgContainerHelper#createLeafHnswIndexOnId validates index, schema, table, column; the id is a long
        "hnsw-index-collection-id",
        "role-connection-limit", "schema-create-grant", "schema-create-revoke", "nologin-role-password",
        "superuser-login-role", "create-policy", "drop-policy", "table-row-security",
        "hnsw-index-collection-concurrently", "hnsw-index-builder-concurrently", "reindex-index-concurrently",
        // nexus-w47y6.19: PgContainerHelper#alterIndexHnswOptions validates schema and index; m and ef are ints
        "alter-index-hnsw-options",
        "vacuum-table", "auto-explain-reset",
        // swap-autovacuum: ALTER SYSTEM SET/RESET of an allowlisted server setting, behind PgContainerHelper.alterSystemSet and alterSystemReset
        "alter-system",
        // nexus-p2m1x.34 (RDR-229 P4.0 stage B): PgContainerHelper#createBuilderHnswIdIndexConcurrently validates index, schema, table,
        // column; the id and the two build numbers are positive integers
        "hnsw-index-builder-by-id-concurrently",
        // nexus-4lnn1.1.1 (RDR-230 P1.1): the anchor is an index comment; each text is fixed in its changelog
        "index-comment-not-an-anchor", "index-comment-wrong-version", "index-comment-clear",
        // nexus-4lnn1.1.10: an anchor text with no relfilenode, behind PgContainerHelper.commentIndexAnchorWithoutRelfilenode
        "index-comment-no-relfilenode",
        // nexus-p2m1x.27 (RDR-229 P3.7): ALTER TABLE ... DISABLE/ENABLE TRIGGER, the control of the vectors-079 tests, behind
        // PgContainerHelper.disableTrigger and enableTrigger (both names through requireTestIdentifier)
        "trigger-disable", "trigger-enable",
        // nexus-p2m1x.35 (RDR-229 P4.1 Phase 0): Rdr229PostDropSchemaFixture's statements with no typed form, behind
        // PgContainerHelper.addPrimaryKeyUsingIndex, dropTrigger, dropFunction and dropIndex (identifiers through requireTestIdentifier, the
        // table rendered from a jOOQ Table)
        "rdr229-promote-twin", "rdr229-drop-trigger", "rdr229-drop-function", "rdr229-drop-index",
        // earlier batches, each behind a requireTestIdentifier helper (or taking no caller input) and named nowhere
        // else in code
        "role-planner-guc", "nologin-role", "schema-usage", "schema-default-select-acl", "table-owner",
        "login-role", "role-admin-option", "product-schema-owner", "table-schema", "drop-exclusive-role",
        "auto-explain",
        // nexus-rfvyy.7.17: the chunk-text census's negative-control function plants, behind PgContainerHelper.plantCensusProbe*
        "census-probe-leak", "census-probe-rel", "census-probe-overloads", "census-probe-kept",
        // nexus-u5m5g.3: the reconcile commit's transient-error test trigger, behind PgContainerHelper.installDeadlockOnTrash
        // (a plain file name only)
        "deadlock-trigger-install",
        // nexus-p2m1x.35 (RDR-229 P4.1 step 5, the label reuse guard): the retired-holder shadow trigger, behind
        // PgContainerHelper.installRetiredHolderShadow (a plain label, an integer id and two booleans only)
        "p41-reuse-guard-shadow-install", "p41-reuse-guard-retire-install",
        // nexus-7fku2.1.1: TS2's template copy, behind PgContainerHelper.cloneDatabase (both names through requireTestIdentifier)
        "database-clone",
        // nexus-p2m1x.17 (RDR-229 P3.1): behind PgContainerHelper.dropPolicyIfExists and validateConstraintStandalone (requireTestIdentifier
        // on the policy and the constraint, the table rendered from a jOOQ Table)
        "drop-policy-if-exists", "validate-constraint",
        // RDR-229 P3.5a (nexus-p2m1x.23): ALTER COLUMN .. DROP IDENTITY (no typed form in jOOQ 3.20.11), behind PgContainerHelper.dropIdentity
        // (the table rendered from a jOOQ Table, the column through requireTestIdentifier)
        "drop-identity",
        // nexus-p2m1x.21 (RDR-229 P3.3c): REVOKE USAGE ON SCHEMA (no typed form), behind PgContainerHelper.revokeSchemaUsage (both names through
        // requireTestIdentifier)
        "schema-usage-revoke");

    /**
     * The parameterised test changelogs that are NOT on the validated list, each with the reason it is allowed. Every
     * one predates batch 11. Adding to this map is a decision a reviewer reads: a new parameterised changelog belongs
     * on {@link #VALIDATED_PARAMETER_CHANGELOGS} behind a validating helper.
     */
    private static final Map<String, String> EXEMPT_PARAMETERISED_CHANGELOGS = Map.ofEntries(
        Map.entry("p40b-rename-name-kept", "Rdr229ByIdRoutingRunsNoNameKeptFunctionIntegrationTest runs it with the fixed list of the "
            + "name-kept SQL function names (nexus-p2m1x.34); the one parameter is a comma-separated list of test literals, passed to "
            + "string_to_array and a %I-quoted rename, never concatenated into a statement"),
        Map.entry("role", "bootstrapServiceRole runs it through new Liquibase with the fixed service role and password; "
            + "named by ChangelogBulkGrantConformanceTest's sanctioned-changelog set"),
        Map.entry("admin-role", "bootstrapAdminRole runs it through new Liquibase with fixed literals; named by "
            + "ChangelogBulkGrantConformanceTest's sanctioned-changelog set"),
        Map.entry("rls-probe-harness", "seedRlsProbe runs it through new Liquibase; the one parameter is a token hash "
            + "the caller derives, never SQL; ServiceIntegrationTest only mentions it in prose"),
        Map.entry("nonsuper-owner", "provisionNonSuperuserOwner takes the admin role and password from fixtures; named "
            + "by ExtensionBootstrapSiteConformanceTest's sanctioned-changelog set"),
        Map.entry("role-membership", "grantRoleMembership: role names are fixed test literals, no validator"),
        Map.entry("t1-schema-usage", "grantT1ScratchTo: the role is a fixed test literal, no validator"),
        Map.entry("diag-view-foreign-owned", "Taxonomy011ForeignOwnedDiagViewTest runs it with fixed role literals"),
        Map.entry("tuples-column-select", "NexusServiceTupleSweepIsolationTest runs it with one fixed role literal"),
        Map.entry("chunks-text-column-select", "StoreGetIncludeColumnPrivilegeTest runs it with one fixed role "
            + "literal"),
        Map.entry("poison-tuple-row-install", "TupleRepositoryTest runs it with the hex of a fixed byte string"),
        Map.entry("role-search-path-poison", "SharedClusterMutationFalsifyTest runs it with a fixed role literal; the "
            + "poison value is written literally in the changelog and pinned by "
            + "testChangelogs_setSearchPathOnlyToThePoisonSchema"),
        Map.entry("reindex-index", "named in code only by PgContainerHelperChangesetTextTest, as an input the "
            + "changeset-text extractor must refuse; PgContainerHelper#reindexIndex validates its two names"),
        Map.entry("p225-partition-squatter", "PartitionScratch#createSquatterLeaf runs it after "
            + "PgContainerHelper.requireTestIdentifier on both names (PartitionScratch is the fixture's own helper)"),
        Map.entry("id-index-plan-shapes", "PciIdIndexIntegrationTest runs it with one fixed role literal, "
            + "PgContainerHelper.SVC_USERNAME, as ${svcRole} in its two GRANT EXECUTE statements (RDR-229 P3.4)"));

    private static final Pattern SQL_BODY = Pattern.compile("(?is)<sql\\b[^>]*>(.*?)</sql>");

    /** The SQL verbs a changelog statement may open with. */
    private static final Pattern SQL_VERB = Pattern.compile(
        "(?i)\\b(?:CREATE|ALTER|DROP|GRANT|REVOKE|SELECT|INSERT|UPDATE|DELETE|DO|SET|RESET|REINDEX|VACUUM|COMMENT|LOCK"
            + "|TRUNCATE|ANALYZE|WITH|CALL|EXECUTE|BEGIN|COPY|REFRESH|CLUSTER)\\b");

    record SqlBodyScan(int changelogs, int bodies, List<String> offenders) {}

    /**
     * Read every {@code <sql>} body of the given changelogs (XML comments and CDATA markers removed) and flag a
     * body whose statement a placeholder could supply: after whitespace removal it is only {@code ${...}}
     * placeholders, or a placeholder comes before the first SQL verb (or there is no verb at all). That is the shape
     * of a changelog that launders a caller's SQL string into the database, the one thing the helpers deleted in
     * batch 11 did, and it cannot be hidden by renaming a Java method.
     */
    static SqlBodyScan scanSqlBodiesForPlaceholderStatements(Map<String, String> xmlByName) {
        List<String> offenders = new ArrayList<>();
        int bodies = 0;
        for (var entry : xmlByName.entrySet()) {
            String text = entry.getValue().replaceAll("(?s)<!--.*?-->", "");
            Matcher body = SQL_BODY.matcher(text);
            while (body.find()) {
                bodies++;
                String sql = body.group(1).replace("<![CDATA[", "").replace("]]>", "");
                String compact = sql.replaceAll("\\s+", "");
                int placeholder = sql.indexOf("${");
                if (placeholder < 0) {
                    continue;
                }
                Matcher verb = SQL_VERB.matcher(sql);
                boolean verbFirst = verb.find() && verb.start() < placeholder;
                if (compact.matches("(?:\\$\\{[^}]*\\};?)+") || !verbFirst) {
                    offenders.add(entry.getKey() + ": " + compact.substring(0, Math.min(80, compact.length())));
                }
            }
        }
        return new SqlBodyScan(xmlByName.size(), bodies, offenders);
    }

    private static Map<String, String> readTestChangelogs() throws IOException {
        Path dir = Path.of("src", "test", "resources", "db", "changelog-test");
        Map<String, String> byName = new TreeMap<>();
        try (var list = Files.list(dir)) {
            for (Path p : list.filter(f -> f.toString().endsWith(".xml")).toList()) {
                byName.put(p.getFileName().toString(), Files.readString(p));
            }
        }
        return byName;
    }

    /** Source text with {@code //} and block comments (Javadoc included) removed; string and char literals kept. */
    static String stripJavaComments(String src) {
        StringBuilder out = new StringBuilder(src.length());
        int i = 0;
        int n = src.length();
        while (i < n) {
            char c = src.charAt(i);
            if (src.startsWith("\"\"\"", i)) {
                int end = src.indexOf("\"\"\"", i + 3);
                end = end < 0 ? n : end + 3;
                out.append(src, i, end);
                i = end;
            } else if (c == '"' || c == '\'') {
                int j = i + 1;
                while (j < n && src.charAt(j) != c) {
                    j += src.charAt(j) == '\\' ? 2 : 1;
                }
                j = Math.min(j + 1, n);
                out.append(src, i, j);
                i = j;
            } else if (src.startsWith("//", i)) {
                int end = src.indexOf('\n', i);
                i = end < 0 ? n : end;
            } else if (src.startsWith("/*", i)) {
                int end = src.indexOf("*/", i + 2);
                i = end < 0 ? n : end + 2;
                out.append(' ');
            } else {
                out.append(c);
                i++;
            }
        }
        return out.toString();
    }

    /**
     * No test changelog {@code <sql>} body is only placeholders, or lets a placeholder come before the statement's
     * first SQL verb (nexus-cbo4a batch 11 review). Structural: it reads the changelogs, not the Java helper names,
     * so a renamed helper over a new {@code <sql>${stmt}</sql>} changelog fails here. Non-vacuous: it must see every
     * changelog and a floor of bodies.
     */
    @Test
    void testChangelogs_noSqlBodyIsAPlaceholderOrOpensWithOne() throws IOException {
        Map<String, String> changelogs = readTestChangelogs();
        SqlBodyScan scan = scanSqlBodiesForPlaceholderStatements(changelogs);
        assertThat(scan.changelogs()).as("test changelogs scanned").isGreaterThan(50);
        assertThat(scan.bodies()).as("<sql> bodies scanned (a scan that saw none proved nothing)").isGreaterThan(70);
        assertThat(scan.offenders())
            .as("a <sql> body that is only placeholders, or a placeholder before the first SQL verb: the caller would "
                + "supply the statement")
            .isEmpty();
    }

    @Test
    void sqlBodyScan_flagsAPlaceholderStatement_andPassesAFixedShape() {
        String head = "<databaseChangeLog><changeSet id=\"x\" author=\"a\">";
        String tail = "</changeSet></databaseChangeLog>";
        Map<String, String> bad = new TreeMap<>();
        bad.put("only.xml", head + "<sql>${stmt}</sql>" + tail);
        bad.put("spaced.xml", head + "<sql>\n   ${a}\n   ${b};\n</sql>" + tail);
        bad.put("verbless.xml", head + "<sql>${verb} TABLE x</sql>" + tail);
        bad.put("cdata.xml", head + "<sql><![CDATA[${stmt}]]></sql>" + tail);
        bad.put("second-body.xml", head + "<sql>CREATE TABLE a (i int)</sql><sql>${stmt}</sql>" + tail);
        SqlBodyScan flagged = scanSqlBodiesForPlaceholderStatements(bad);
        assertThat(flagged.bodies()).isEqualTo(6);
        assertThat(flagged.offenders()).hasSize(5);

        Map<String, String> good = new TreeMap<>();
        good.put("fixed.xml", head + "<sql>CREATE ROLE ${role} NOLOGIN</sql>" + tail);
        good.put("dollar.xml", head + "<sql>DO $$ BEGIN PERFORM 1; END $$</sql>" + tail);
        good.put("commented.xml", "<!-- <sql>${stmt}</sql> -->" + head + "<sql>ALTER ROLE ${role} RESET x</sql>" + tail);
        good.put("no-params.xml", head + "<sql>SELECT 1</sql>" + tail);
        SqlBodyScan clean = scanSqlBodiesForPlaceholderStatements(good);
        assertThat(clean.bodies()).isEqualTo(4);
        assertThat(clean.offenders()).isEmpty();
    }

    /**
     * Derived completeness (nexus-cbo4a batch 11 review): every test changelog that carries a {@code ${} (XML comments
     * removed, so prose does not count) is on {@link #VALIDATED_PARAMETER_CHANGELOGS} or in
     * {@link #EXEMPT_PARAMETERISED_CHANGELOGS} with a reason. A new parameterised changelog therefore fails here until
     * someone puts it in one of the two, instead of passing because a hand-kept list never heard of it. The lists may
     * not name a changelog that is absent or has no placeholder.
     */
    @Test
    void everyParameterisedTestChangelog_isValidatedOrExempt() throws IOException {
        String prefix = "db.changelog-test-";
        Map<String, String> changelogs = readTestChangelogs();
        List<String> parameterised = new ArrayList<>();
        for (var e : changelogs.entrySet()) {
            if (e.getValue().replaceAll("(?s)<!--.*?-->", "").contains("${")) {
                parameterised.add(e.getKey().substring(prefix.length(), e.getKey().length() - ".xml".length()));
            }
        }
        assertThat(parameterised.size()).as("parameterised changelogs seen (non-vacuity)").isGreaterThan(35);
        List<String> unclassified = new ArrayList<>();
        for (String stem : parameterised) {
            if (!VALIDATED_PARAMETER_CHANGELOGS.contains(stem) && !EXEMPT_PARAMETERISED_CHANGELOGS.containsKey(stem)) {
                unclassified.add(stem);
            }
        }
        assertThat(unclassified)
            .as("a changelog with a ${ placeholder is on neither the validated list nor the exempt map")
            .isEmpty();
        assertThat(VALIDATED_PARAMETER_CHANGELOGS).as("no duplicate stems").doesNotHaveDuplicates();
        assertThat(VALIDATED_PARAMETER_CHANGELOGS).as("a stem in both lists")
            .doesNotContainAnyElementsOf(EXEMPT_PARAMETERISED_CHANGELOGS.keySet());
        assertThat(parameterised)
            .as("every listed stem must be a changelog that really has a placeholder (a stale entry hides nothing)")
            .containsAll(VALIDATED_PARAMETER_CHANGELOGS)
            .containsAll(EXEMPT_PARAMETERISED_CHANGELOGS.keySet());
        assertThat(EXEMPT_PARAMETERISED_CHANGELOGS.values()).as("each exemption carries a reason")
            .allSatisfy(reason -> assertThat(reason).isNotBlank());
        assertThat(EXEMPT_PARAMETERISED_CHANGELOGS.size()).as("the exempt set stays small").isLessThanOrEqualTo(15);
    }

    @Test
    void javaCommentStripper_dropsComments_andKeepsLiterals() {
        String src = String.join("\n",
            "/** see \"db/changelog-test/x.xml\" */",
            "// run(c, \"db/changelog-test/y.xml\"",
            "run(c, \"db/changelog-test/z.xml\", \"http://host/q\"); /* gone */ int k = 'c';",
            "String t = \"\"\"",
            "    // not a comment\"\"\";");
        String out = stripJavaComments(src);
        assertThat(out).doesNotContain("x.xml").doesNotContain("y.xml").doesNotContain("gone")
            .contains("run(c, \"db/changelog-test/z.xml\", \"http://host/q\");")
            .contains("// not a comment");
    }

    /**
     * The validated-parameter changelogs (nexus-cbo4a batch 11, tightened in review) each have one caller, a
     * {@code PgContainerHelper} method that validates the arguments first. Positive: PgContainerHelper must contain the
     * call shape {@code runSuperuserTestChangelog(<conn>, "db/changelog-test/db.changelog-test-<stem>.xml"} for every
     * stem, in code with comments removed, so a Javadoc mention of a changelog nobody calls no longer satisfies it.
     * Negative: no other test source (RawSqlGateTest, which lists the stems as data, aside) names the file in code.
     */
    @Test
    void validatedParameterChangelogs_areNamedOnlyByPgContainerHelper() throws IOException {
        List<String> missingCall = new ArrayList<>();
        List<String> namers = new ArrayList<>();
        int scanned = 0;
        boolean sawHelper = false;
        try (Stream<Path> files = Files.walk(Path.of("src", "test", "java"))) {
            for (Path p : files.filter(f -> f.toString().endsWith(".java")).toList()) {
                scanned++;
                String name = p.getFileName().toString();
                if (name.equals("RawSqlGateTest.java")) {
                    continue;
                }
                String code = stripJavaComments(Files.readString(p));
                if (name.equals("PgContainerHelper.java")) {
                    sawHelper = true;
                    for (String stem : VALIDATED_PARAMETER_CHANGELOGS) {
                        Pattern call = Pattern.compile("runSuperuserTestChangelog\\(\\s*\\w+,\\s*\"db/changelog-test/"
                            + "db\\.changelog-test-" + Pattern.quote(stem) + "\\.xml\"");
                        if (!call.matcher(code).find()) {
                            missingCall.add(stem);
                        }
                    }
                    continue;
                }
                for (String stem : VALIDATED_PARAMETER_CHANGELOGS) {
                    if (code.contains("db.changelog-test-" + stem + ".xml")) {
                        namers.add(name + " names " + stem);
                    }
                }
            }
        }
        assertThat(scanned).as("test sources scanned").isGreaterThan(100);
        assertThat(sawHelper).as("PgContainerHelper.java was scanned").isTrue();
        assertThat(missingCall).as("validated stems PgContainerHelper never passes to runSuperuserTestChangelog")
            .isEmpty();
        assertThat(namers).as("a test naming a validated-parameter changelog directly").isEmpty();
    }

    /**
     * {@code PgContainerHelper.runSuperuserDdl} and its no-transaction-block sibling (nexus-cbo4a batch 11; each one
     * Connection and one String parameter) took a DDL STRING from the caller and ran it through a changelog parameter,
     * which {@link #RAW_EXECUTE} could not see (its text arrived as an argument of a call that is neither execute- nor
     * fetch-shaped). The first had 64 callers, the second 10 (CREATE INDEX CONCURRENTLY, VACUUM, REINDEX CONCURRENTLY,
     * CREATE/DROP DATABASE). Both are deleted along with their changelogs and the lock-clearing helper that served the
     * second; this pins that none comes back. The statements PostgreSQL refuses inside a transaction block are now
     * fixed-shape changesets with runInTransaction="false", reached only through validated-parameter helpers. The
     * needles are assembled so this file does not contain them.
     */
    @Test
    void runSuperuserDdl_theStringLaunderingHelpers_stayDeleted() throws IOException {
        String bare = "runSuperuser" + "Ddl(";
        String outside = "SuperuserDdl" + "OutsideTransaction";
        List<String> hits = new ArrayList<>();
        int scanned = 0;
        try (Stream<Path> files = Files.walk(Path.of("src", "test", "java"))) {
            for (Path p : files.filter(f -> f.toString().endsWith(".java")).toList()) {
                scanned++;
                String text = Files.readString(p);
                if (text.contains(bare) || text.contains(outside)) {
                    hits.add(p.getFileName().toString());
                }
            }
        }
        assertThat(scanned).as("test sources scanned").isGreaterThan(100);
        assertThat(hits).as("a call or declaration of a deleted string-DDL helper").isEmpty();
        Path dir = Path.of("src", "test", "resources", "db", "changelog-test");
        assertThat(dir.resolve("db.changelog-test-superuser-" + "ddl.xml")).as("its changelog stays deleted")
            .doesNotExist();
        assertThat(dir.resolve("db.changelog-test-superuser-" + "ddl-no-tx.xml"))
            .as("the no-transaction sibling's changelog stays deleted").doesNotExist();
    }

    /**
     * No test changelog {@code <sql>} body other than the role-GUC changelog sets a parameterised GUC name
     * ({@code SET ${...}}, with or without {@code LOCAL}) (nexus-cbo4a batch 9): a GUC name chosen by a changelog
     * property is the allowlisted helper's job. XML comments are stripped first; only {@code <sql>} bodies are read.
     * The role-GUC changelog itself must show exactly one such statement, so the scan is known to see.
     */
    @Test
    void testChangelogs_parameterisedGucNameOnlyInTheRoleGucChangelog() throws IOException {
        Path dir = Path.of("src", "test", "resources", "db", "changelog-test");
        List<Path> xmls;
        try (var walk = Files.list(dir)) {
            xmls = walk.filter(p -> p.toString().endsWith(".xml")).toList();
        }
        assertThat(xmls).as("test changelogs found").hasSizeGreaterThan(20);
        Pattern sqlBody = Pattern.compile("(?is)<sql\\b[^>]*>(.*?)</sql>");
        Pattern paramGuc = Pattern.compile("(?i)\\bSET\\s+(?:LOCAL\\s+)?\\$\\{");
        String allowed = "db.changelog-test-role-" + "planner-guc.xml";
        List<String> offenders = new ArrayList<>();
        int allowedHits = 0;
        for (Path xml : xmls) {
            String text = Files.readString(xml).replaceAll("(?s)<!--.*?-->", "");
            Matcher body = sqlBody.matcher(text);
            while (body.find()) {
                Matcher m = paramGuc.matcher(body.group(1));
                while (m.find()) {
                    if (xml.getFileName().toString().equals(allowed)) {
                        allowedHits++;
                    } else {
                        offenders.add(xml.getFileName() + ": " + body.group(1).trim());
                    }
                }
            }
        }
        assertThat(offenders).as("a parameterised GUC name outside the allowlisted helper's changelog").isEmpty();
        assertThat(allowedHits).as("the role-GUC changelog's one statement is what the scan must see").isEqualTo(1);
    }

    /**
     * Resource-scan (nexus-cbo4a batch 9 item 1): {@code db.changelog-test-role.xml}
     * is the one Liquibase changeset that used to set {@code svcRole}'s
     * search_path, and it is not itself a {@code .java} file, so {@link
     * #noSessionSearchPathConnectionOptionInMainOrTestSources}'s walk cannot see
     * it. This targeted check makes sure the line cannot silently come back.
     */
    @Test
    void testRoleChangelog_neverRegainsSearchPathLine() throws IOException {
        Path xml = Path.of(
            "src", "test", "resources", "db", "changelog-test", "db.changelog-test-role.xml");
        assertThat(xml).exists();
        String content = Files.readString(xml);
        assertThat(content)
            .as("db.changelog-test-role.xml must never set svcRole's search_path again "
                + "(Sam's directive, nexus-zrcj7, 2026-09-05) -- "
                + "PgContainerHelper.bootstrapServiceRole sets no search_path at all. "
                + "(Matches \"SET search_path TO\", not the bare phrase, so this file's own "
                + "prose explaining that a function-pinned SET search_path is still "
                + "sanctioned stays legal.)")
            .doesNotContain("SET search_path TO");
    }

    // ── nexus-zrcj7 step 4 (Sam's no-SQL-strings-in-Java directive): the checked,
    //    ENFORCED exemption registry, promoted from the DRAFT comment this class
    //    carried through steps 1-3 ──

    /**
     * One raw-SQL-bearing method that remains genuinely UNCONVERTIBLE today.
     *
     * @param file        the bare file name, as used by {@link #SANCTIONED_STATEMENTS}'s
     *                    own keys (all five entries below live under {@code
     *                    dev.nexus.service.db}).
     * @param method      the exempted method's bare name.
     * @param reason      one-line justification (why no typed jOOQ DSL form exists) --
     *                    say specifically WHY no typed form exists (DDL, session syntax,
     *                    an admin meta-command, a system catalog jOOQ codegen does not
     *                    model), never a generic "runs before a DSLContext exists" --
     *                    that framing is a timing/sequencing fact about the ORIGINAL
     *                    code, not a reason typed DSL is impossible: any bare {@code
     *                    java.sql.Connection} can be wrapped via {@code DSL.using(conn,
     *                    dialect)} at any point in its lifecycle (nexus-zrcj7 step 4
     *                    review follow-up, critic T2 [24235] -- SchemaMigrator's
     *                    countChangelogRows/countChangelogRowsSince/serverNow carried
     *                    exactly this false reason and are converted, not exempted, as
     *                    of this commit).
     * @param convertible {@code false} for every entry today (every convertible site
     *                    census turned up this cycle -- CatalogRepository's two
     *                    GREATEST(...) templates, PgVectorRepository.metadataCondition,
     *                    TaxonomyRepository.advanceTopicsIdSequence,
     *                    TaxonomyCentroidRepository.annQuery, and SchemaMigrator's
     *                    databasechangelog/clock reads above -- is converted, not
     *                    exempted; the field stays for a FUTURE finding that is real but
     *                    not yet acted on, never as a place to park something merely
     *                    inconvenient).
     */
    record ExemptionEntry(String file, String method, String reason, boolean convertible) {}

    /**
     * REDUCE ONLY (Sam's step-4 directive: "the registry size ... may only go down").
     * A new exemption is a deliberate, reviewed decision — bump this ceiling in the
     * SAME edit as the new {@link #EXEMPTION_REGISTRY} entry, never as a side effect of
     * an unrelated change. {@link #exemptionRegistry_sizeStaysAtOrBelowCeiling} pins it.
     *
     * <p>NOT bumped for nexus-wbfpw.4's round-1 fix (deliberate — see the fix's own
     * report): {@code PgVectorRepository.java#manifestLessCensus} got a {@link
     * #SANCTIONED_STATEMENTS} entry (the actual enforcement hook, matching
     * ChashRepository.java#lookup's shape) but NOT an {@link #EXEMPTION_REGISTRY} entry,
     * because {@link #checkExemptionEntry}'s file lookup is hardcoded to {@code
     * dev.nexus.service.db} ({@code Path.of("src","main","java","dev","nexus","service",
     * "db", e.file())}) — every existing entry lives in that one package.
     * {@code PgVectorRepository.java} lives in {@code dev.nexus.service.vectors};
     * making it resolvable would mean adding a package field to {@link ExemptionEntry}
     * and updating that path construction, a change to this SHARED registry
     * infrastructure broader than one route's fix round should make as a side effect.
     */
    private static final int EXEMPTION_REGISTRY_CEILING = 5;

    /**
     * The five sites this cycle's census confirmed have no typed jOOQ DSL form at all —
     * DDL, a PgBouncer admin meta-command, a transaction-control statement, a Postgres
     * system-catalog read jOOQ codegen does not model, and one EXPLAIN-pinned probe
     * constant executed by name. Every entry MUST have a live {@link
     * #SANCTIONED_STATEMENTS} registration for the same (file, method) pair AND a live
     * method declaration in that file on disk — both checked by {@link
     * #exemptionRegistry_everySiteStillExistsInSanctionedStatementsAndSource}.
     *
     * <p>Four entries this registry carried through earlier rounds of this same bead
     * are GONE, not merely re-justified: their stated reason ("no jOOQ typed-DSL form")
     * was false in every case — reading a table by name, reading the current timestamp,
     * and pinning the session timezone all have typed jOOQ forms ({@code
     * DSL.table(DSL.name(...))}, {@code DSL.currentTimestamp()}, {@code
     * DSL.function("set_config", ...)}) — and the real, ARCHITECTURAL reason they were
     * raw (no DSLContext exists yet on the bare Liquibase-bootstrap Connection) does not
     * actually preclude typed DSL, since {@code DSL.using(conn, dialect)} wraps any
     * plain {@code Connection} regardless of when it was opened (critic findings,
     * nexus-zrcj7 step 4 review, T2 [24235] and T2 [24242]). SchemaMigrator's {@code
     * countChangelogRows}/{@code countChangelogRowsSince}/{@code serverNow}/{@code
     * migrate} are all converted; {@code preflightChashConstraints} is the sole
     * SchemaMigrator survivor, confirmed genuinely unavoidable (DDL + a system-catalog
     * read, neither of which set_config/currentTimestamp/table-by-name precedent
     * applies to).
     */
    private static final List<ExemptionEntry> EXEMPTION_REGISTRY = List.of(
        new ExemptionEntry("SchemaMigrator.java", "preflightChashConstraints",
            "ALTER TABLE ... {NO} FORCE ROW LEVEL SECURITY is DDL with no jOOQ typed-DSL "
            + "form; the constraint-validity probe reads pg_constraint, a Postgres system "
            + "catalog jOOQ codegen does not model.",
            false),
        new ExemptionEntry("CatalogRepository.java", "deferManifestChunkFk",
            "SET CONSTRAINTS ... DEFERRED is PostgreSQL transaction-control syntax with "
            + "no jOOQ typed-DSL form (re-verified against the jOOQ 3.21 manual via "
            + "Context7, nexus-zrcj7): the closest hits, alterConstraint().enforced()/"
            + ".notEnforced(), are a PERMANENT schema-level toggle, not this "
            + "transaction-scoped checking mode.",
            false),
        new ExemptionEntry("TenantScope.java", "vacuumAnalyze",
            "VACUUM is PostgreSQL maintenance syntax with no jOOQ typed-DSL form at all.",
            false),
        new ExemptionEntry("PoolerModeCheck.java", "fetchShowConfig",
            "SHOW CONFIG is a PgBouncer admin-console meta-command, not SQL against any "
            + "nexus-owned table/schema — no jOOQ DSL form exists.",
            false)
    );

    @Test
    void exemptionRegistry_sizeStaysAtOrBelowCeiling() {
        assertThat(EXEMPTION_REGISTRY.size())
            .as("EXEMPTION_REGISTRY grew past its REDUCE-ONLY ceiling (%d) — a new raw-SQL "
                + "exemption is a deliberate, reviewed decision: bump "
                + "EXEMPTION_REGISTRY_CEILING in the SAME edit as the new entry, never as a "
                + "side effect of an unrelated change", EXEMPTION_REGISTRY_CEILING)
            .isLessThanOrEqualTo(EXEMPTION_REGISTRY_CEILING);
    }

    /**
     * Per-entry validation for {@link #EXEMPTION_REGISTRY}, extracted so a synthetic
     * fixture can exercise each of its three INDEPENDENT failure branches directly
     * (critic finding, T2 critique-24233: the real test had no falsification proof) —
     * see {@link #exemptionRegistry_missingSanctionedStatementsKey_isFlagged} / {@link
     * #exemptionRegistry_missingFile_isFlagged} / {@link
     * #exemptionRegistry_missingMethodRegion_isFlagged} / {@link
     * #exemptionRegistry_wellFormedEntry_producesNoViolations}. {@code sourceOrNull} is
     * the named file's content, or {@code null} when the file does not exist (the real
     * test passes {@code Files.readString(path)} only when {@code Files.exists(path)}).
     *
     * @return violation messages; empty means the entry is well-formed
     */
    static List<String> checkExemptionEntry(ExemptionEntry e,
            Map<String, Map<String, Map<String, Integer>>> sanctionedStatements,
            String sourceOrNull) {
        List<String> violations = new ArrayList<>();
        if (!sanctionedStatements.getOrDefault(e.file(), Map.of()).containsKey(e.method())) {
            violations.add("exemption registry entry " + e.file() + "#" + e.method()
                + " has no matching SANCTIONED_STATEMENTS registration -- either the "
                + "entry is stale (method converted/removed) or the SANCTIONED_STATEMENTS "
                + "registration was dropped without updating this registry");
            return violations;
        }
        if (sourceOrNull == null) {
            violations.add("exemption registry entry " + e.file() + "#" + e.method()
                + " names a file that no longer exists under dev.nexus.service.db");
            return violations;
        }
        List<int[]> regions = sanctionedRegions(blank(sourceOrNull), java.util.Set.of(e.method()));
        if (regions.isEmpty()) {
            violations.add("exemption registry entry " + e.file() + "#" + e.method()
                + ": method " + e.method() + " no longer has a live declaration in "
                + e.file() + " -- stale exemption, remove or update this registry entry");
        }
        return violations;
    }

    @Test
    void exemptionRegistry_everySiteStillExistsInSanctionedStatementsAndSource() throws IOException {
        List<String> violations = new ArrayList<>();
        for (ExemptionEntry e : EXEMPTION_REGISTRY) {
            Path path = Path.of("src", "main", "java", "dev", "nexus", "service", "db", e.file());
            String source = Files.exists(path) ? Files.readString(path) : null;
            violations.addAll(checkExemptionEntry(e, SANCTIONED_STATEMENTS, source));
        }
        assertThat(violations)
            .as("EXEMPTION_REGISTRY entries must each have a live SANCTIONED_STATEMENTS "
                + "registration and a live method declaration on disk -- see "
                + "checkExemptionEntry's own javadoc")
            .isEmpty();
    }

    private static final ExemptionEntry SYNTHETIC_EXEMPTION_ENTRY =
        new ExemptionEntry("Whatever.java", "someMethod", "synthetic fixture entry", false);

    @Test
    void exemptionRegistry_missingSanctionedStatementsKey_isFlagged() {
        List<String> hits = checkExemptionEntry(SYNTHETIC_EXEMPTION_ENTRY, Map.of(),
            "public final class Whatever { private void someMethod() { } }");
        assertThat(hits)
            .as("an entry with no matching SANCTIONED_STATEMENTS registration must fail loud")
            .anySatisfy(h -> assertThat(h).contains("no matching SANCTIONED_STATEMENTS"));
    }

    @Test
    void exemptionRegistry_missingFile_isFlagged() {
        Map<String, Map<String, Map<String, Integer>>> sanctioned =
            Map.of("Whatever.java", Map.of("someMethod", Map.of()));
        List<String> hits = checkExemptionEntry(SYNTHETIC_EXEMPTION_ENTRY, sanctioned, null);
        assertThat(hits)
            .as("an entry naming a file that no longer exists must fail loud")
            .anySatisfy(h -> assertThat(h).contains("no longer exists"));
    }

    @Test
    void exemptionRegistry_missingMethodRegion_isFlagged() {
        Map<String, Map<String, Map<String, Integer>>> sanctioned =
            Map.of("Whatever.java", Map.of("someMethod", Map.of()));
        // The file exists, but someMethod was renamed/removed -- no live declaration.
        String source = "public final class Whatever { private void otherMethod() { } }";
        List<String> hits = checkExemptionEntry(SYNTHETIC_EXEMPTION_ENTRY, sanctioned, source);
        assertThat(hits)
            .as("a SANCTIONED_STATEMENTS-registered method with no live declaration left "
                + "in the source must fail loud")
            .anySatisfy(h -> assertThat(h).contains("no longer has a live declaration"));
    }

    @Test
    void exemptionRegistry_wellFormedEntry_producesNoViolations() {
        Map<String, Map<String, Map<String, Integer>>> sanctioned =
            Map.of("Whatever.java", Map.of("someMethod", Map.of()));
        String source = "public final class Whatever { private void someMethod() { } }";
        assertThat(checkExemptionEntry(SYNTHETIC_EXEMPTION_ENTRY, sanctioned, source))
            .as("a registered method with a live declaration and a live "
                + "SANCTIONED_STATEMENTS entry is well-formed -- no violations")
            .isEmpty();
    }

    // ── RAW_SQL_ASSEMBLY_SENTINELS / RAW_SQL_WRAPPER_METHODS: DELETED (nexus-zrcj7
    //    step 4, deliverable 4). Both maps had been Map.of() since PgVectorRepository's
    //    rawVectorFetch wrapper (their sole former entry, "the bead's first NAMED
    //    motivating file") was deleted outright at step 1 -- searchWithTokens/
    //    hybridSearch retired onto generated jOOQ function tables (plain_search_<dim>/
    //    text_gated_search_<dim>, vectors-009/011). This bead's own step 4 mandate
    //    ("delete RAW_SQL_ASSEMBLY_SENTINELS if it is now empty") plus TaxonomyCentroid
    //    Repository.annQuery's conversion this same step (the only other raw-SQL-
    //    assembling method census ever found) means the corpus this pair of mechanisms
    //    polices is not merely empty today but has no live candidate anywhere in the
    //    tree. Deleted outright, per the dead-entry-avoidance discipline this class
    //    already established for a dead REGISTRATION (SANCTIONED_STATEMENTS' RekeyOps.
    //    java entry) -- here extended to the dead MECHANISM itself: scanAssemblySentinels/
    //    noUnreviewedRawSqlAssemblyChanges/assemblySentinel_unregisteredFileOrMethod_
    //    isUnaffected and scanWrapperCallSitesSentineled/noUnsentineledRawSqlWrapperCallSites
    //    are deleted along with their maps -- all of them existed only to tolerate or
    //    exercise machinery that, as of this commit, has nothing left to register.
    //    {@link #wrapperCallSites} and {@link
    //    #wrapperCallSites_realPgVectorRepository_zeroRawVectorFetchCallSitesRemain}
    //    below are KEPT: neither depends on either deleted map -- the test reads the
    //    real PgVectorRepository.java file directly and asserts zero rawVectorFetch call
    //    sites remain, a standalone regression guard for this bead's own success
    //    criterion, not scaffolding for the sentinel/wrapper-registry pair. If a FUTURE
    //    raw-SQL-assembling method funneled through a named non-execute/fetch wrapper
    //    ever resurfaces, this whole mechanism (whole-method-body sentinels keyed by
    //    file->method->{expected canonical bodies}, plus a companion wrapper-name
    //    registry whose every call site must fall inside an already-sentineled method)
    //    is recoverable from git history at the commit immediately preceding this one --
    //    write it back in rather than resurrecting it empty "just in case."

    /** Every CALL SITE start-offset of {@code name} in blanked source --
     * i.e. every {@code \bname(} match that is NOT that name's own
     * declaration. A declaration is distinguished from a call the same way
     * {@link #sanctionedRegions} does it: not preceded by {@code .} or an
     * identifier character, AND followed (after its parenthesized list is
     * matched) by a method body's opening {@code {}. Everything else
     * matching the name is an invocation -- including a receiver-qualified
     * call ({@code this.rawVectorFetch(...)}), which is still counted as a
     * call site, just not eligible to be misread as the declaration. */
    static List<Integer> wrapperCallSites(String blanked, String name) {
        List<Integer> sites = new ArrayList<>();
        Matcher m = Pattern.compile("\\b" + Pattern.quote(name) + "\\s*\\(").matcher(blanked);
        while (m.find()) {
            int start = m.start();
            int before = start - 1;
            int open = blanked.indexOf('(', start);
            int depth = 0;
            int i = open;
            while (i < blanked.length()) {
                char c = blanked.charAt(i);
                if (c == '(') {
                    depth++;
                } else if (c == ')') {
                    depth--;
                    if (depth == 0) {
                        i++;
                        break;
                    }
                }
                i++;
            }
            int j = i;
            while (j < blanked.length() && Character.isWhitespace(blanked.charAt(j))) {
                j++;
            }
            boolean looksLikeDeclarationHead = before < 0
                || !(blanked.charAt(before) == '.' || Character.isJavaIdentifierPart(blanked.charAt(before)));
            boolean isDeclaration = looksLikeDeclarationHead
                && j < blanked.length() && blanked.charAt(j) == '{';
            if (!isDeclaration) {
                sites.add(start);
            }
        }
        return sites;
    }

    /** RENAMED and REPURPOSED (nexus-zrcj7, 2026-09-03; was
     * {@code wrapperCallSites_realPgVectorRepository_allFiveCallSitesAreSentineled},
     * which pinned "exactly 5 rawVectorFetch call sites, all inside
     * searchWithTokens/hybridSearch" as the non-overreach proof for the
     * nexus-8emxy extension). searchWithTokens and hybridSearch are now retired
     * onto generated jOOQ function tables (plain_search_<dim>/text_gated_search_
     * <dim>, vectors-009/011) -- rawVectorFetch itself is deleted, so the "5 call
     * sites, all sentineled" shape this test used to pin can never recur. This is
     * exactly the bead's own success criterion made a standing regression guard:
     * ZERO raw-SQL-assembling call sites on the search path, in the REAL tree.
     * KEPT after the RAW_SQL_ASSEMBLY_SENTINELS/RAW_SQL_WRAPPER_METHODS deletion
     * (step 4, deliverable 4): this test and {@link #wrapperCallSites} are the only
     * two survivors of that mechanism, and neither depends on either deleted map --
     * it reads the real file directly, unambiguous regardless of anything else in
     * the tree. */
    @Test
    void wrapperCallSites_realPgVectorRepository_zeroRawVectorFetchCallSitesRemain() throws IOException {
        Path path = Path.of("src", "main", "java", "dev", "nexus", "service", "vectors",
            "PgVectorRepository.java");
        assertThat(path).exists();
        String source = Files.readString(path);

        assertThat(wrapperCallSites(blank(source), "rawVectorFetch"))
            .as("nexus-zrcj7: rawVectorFetch (and every call to it) is deleted outright -- "
                + "searchWithTokens/hybridSearch now read through generated jOOQ function "
                + "tables (plain_search_<dim>/text_gated_search_<dim>, vectors-009/011). A "
                + "non-empty result here means a raw-SQL-assembling call was reintroduced; "
                + "see git history at the commit preceding the RAW_SQL_ASSEMBLY_SENTINELS/ "
                + "RAW_SQL_WRAPPER_METHODS deletion (nexus-zrcj7 step 4) for the mechanism "
                + "to write back before this can pass again")
            .isEmpty();
    }

    /** A 200k-character literal is still a compile-time literal, without a StackOverflowError: the per-character (?:a|b)* form overflowed the stack on long input (Service CI 39328496341) */
    @Test
    void isCompileTimeLiteral_acceptsAHugeLiteralWithoutOverflowingTheStack() {
        String big = "x\\\"".repeat(70_000);
        assertThat(isCompileTimeLiteral("\"" + big + "\"")).isTrue();
        assertThat(isCompileTimeLiteral("'" + "y".repeat(200_000) + "'")).isTrue();
    }
}
