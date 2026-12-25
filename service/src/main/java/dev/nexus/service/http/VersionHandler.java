// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.LostConnectionRetry;
import dev.nexus.service.db.TenantScope;
import dev.nexus.service.vectors.EmbedderRouter;
import org.jooq.Field;
import org.jooq.SQLDialect;
import org.jooq.Table;
import org.jooq.exception.DataAccessException;
import org.jooq.impl.DSL;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import javax.sql.DataSource;
import java.io.IOException;
import java.io.InputStream;
import java.sql.Connection;
import java.sql.SQLException;
import java.time.Clock;
import java.time.Instant;
import java.time.format.DateTimeFormatter;
import java.util.Properties;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Supplier;

/**
 * GET /version — app + schema version handshake (bead nexus-pebfx.4).
 * No authentication required (mirrors /health; loopback-only service,
 * version metadata crosses no trust boundary).
 *
 * <p>Returns 200:
 * <pre>{"app_version":"1.0-SNAPSHOT",
 *  "release_version":"0.1.6",
 *  "build_ref":"a1b2c3d+1690000000-4242",
 *  "nx_answer_steps_supported":true,
 *  "process_uptime_seconds":420,
 *  "process_start_time":"2026-09-12T09:00:00Z",
 *  "nx_answer_run_complete_supported":true,
 *  "nx_answer_run_summary_supported":true,
 *  "nx_answer_runs_before_id_supported":true,
 *  "catalog_graph_scope_filter_supported":true,
 *  "catalog_manifest_row_limit_supported":true,
 *  "nx_answer_out_of_step_cost_supported":true,
 *  "search_row_owner_span_supported":true,
 *  "vector_search_chash_allow_supported":true,
 *  "catalog_sensitivity_supported":true,
 *  "vector_sensitivity_exclude_supported":true,
 *  "rerank_sensitive_exclusion_supported":true,
 *  "route_b_manifest_keys_supported":true,
 *  "route_c_manifest_keys_supported":true,
 *  "catalog_sensitive_list_supported":true,
 *  "catalog_manifest_fillable_supported":true,
 *  "catalog_stub_metadata_supported":true,
 *  "chash_conformance_constraints_supported":true,
 *  "catalog_manifest_foreign_collection_supported":true,
 *  "catalog_uri_segment_census_supported":true,
 *  "catalog_rdr229_completion_counts_supported":true,
 *  "catalog_collection_delete_by_id_supported":true,
 *  "catalog_index_run_census_supported":true,
 *  "catalog_next_seq_drift_read_supported":true,
 *  "catalog_docs_by_scheme_supported":true,
 *  "catalog_docs_by_author_supported":true,
 *  "catalog_docs_by_meta_supported":true,
 *  "catalog_move_supported":true,
 *  "catalog_sensitive_locators_supported":true,
 *  "chash_constraints_validate_job_supported":true,
 *  "tenant_export_supported":true,
 *  "tenant_export_format_version":1,
 *  "tenant_import_supported":true,
 *  "vector_topic_route_supported":true,
 *  "taxonomy_prune_exact_supported":true,
 *  "schema_latest_id":"vectors-002",
 *  "schema_changeset_count":64}</pre>
 *
 * <p>{@code app_version} comes from the JAR's own Maven {@code pom.properties}
 * and stays {@code 1.0-SNAPSHOT} — the dev coordinate, NOT the release identity
 * (RDR-002: release identity is not carried by the Maven coordinate).
 * {@code release_version} (RDR-002) is the release identity, stamped from the
 * {@code engine-service-vX.Y.Z} git tag at native-build time; it is {@code null}
 * on a dev / unstamped build so a version-pin consumer fail-closes.
 * {@code build_ref} (nexus-308ph) is a per-run artifact-identity discriminator,
 * distinct from {@code release_version}: a pinned release binary and a
 * freshly-stamped dev jar built against the SAME floor bake an identical
 * {@code release_version}, so release_version alone cannot tell them apart.
 * {@code build_ref} is stamped fresh on every gate-jar build
 * ({@code scripts/build-gate-jar.sh} / {@code tests/e2e/local-service-gate.sh})
 * as {@code <git short sha>+<per-run nonce>}; it is {@code UNSET} (the field is
 * OMITTED, never emitted as {@code null} or {@code ""}) when
 * {@code release.properties}' {@code build_ref} key is blank or absent — the
 * checked-in source default and every native-release build, so a pinned
 * release's /version body stays byte-identical in shape to before this field
 * existed. The schema
 * fields are the APPLIED Liquibase
 * journal (the service ran {@code update} at startup, so applied ==
 * bundled for a healthy instance). On a journal read failure the schema
 * fields are {@code null} and {@code schema_error} carries the cause —
 * explicitly reported, never silently omitted.
 *
 * <p>nx clients use this to (a) display the running service version in
 * {@code nx daemon service status}, (b) warn when the RUNNING JAR differs
 * from the JAR installed at the well-known location (stale service), and
 * (c) the supervisor refuses pre-spawn when the JAR-to-start is older than
 * the applied journal (the Python-side gate; Liquibase itself silently
 * ignores unknown applied changesets).
 */
public final class VersionHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(VersionHandler.class);

    private static final String POM_PROPERTIES =
            "/META-INF/maven/dev.nexus/nexus-service/pom.properties";

    /** RDR-002: the release identity, stamped from the git tag at build time. */
    private static final String RELEASE_PROPERTIES =
            "/META-INF/nexus/release.properties";

    /** nexus-308ph: the property key for the per-run artifact-identity discriminator. */
    private static final String BUILD_REF_PROPERTY = "build_ref";

    // Liquibase's own bookkeeping table lives in `public`, outside the jOOQ codegen's
    // `nexus`/`t1` inputSchema scope (explicitly excluded — pom.xml codegen <excludes>),
    // so there is no generated Tables.DATABASECHANGELOG to reference. Typed ad-hoc
    // DSL.table/DSL.field references (nexus-mzuj9) replace the raw
    // "SELECT ... FROM public.databasechangelog" JDBC strings below — still zero
    // embedded SQL text, just no codegen for this one cross-schema table.
    private static final Table<?> DATABASECHANGELOG =
            DSL.table(DSL.name("public", "databasechangelog"));
    private static final Field<String> DBCL_ID =
            DSL.field(DSL.name("id"), String.class);
    private static final Field<String> DBCL_AUTHOR =
            DSL.field(DSL.name("author"), String.class);
    private static final Field<String> DBCL_FILENAME =
            DSL.field(DSL.name("filename"), String.class);
    private static final Field<Integer> DBCL_ORDER_EXECUTED =
            DSL.field(DSL.name("orderexecuted"), Integer.class);

    private final DataSource dataSource;
    private final String appVersion;
    private final String releaseVersion;   // RDR-002; null on dev / unstamped
    private final String buildRef;         // nexus-308ph; null (field OMITTED) when blank/absent
    private final EmbedderRouter embedderRouter;   // nullable — mode "unknown"
    /** Wall-clock millis when this handler was constructed — see {@link #appendProcessUptimeFields}. */
    private final long processStartMillis = System.currentTimeMillis();

    /**
     * RDR-222 Phase 0 fix round (bead nexus-ulrjq, critic #2): the SAME instant
     * {@link #appendProcessUptimeFields} renders as {@code /version}'s {@code
     * process_start_time} — exposed so {@code StatusHandler} can report the
     * identical value on {@code GET /v1/status} (a window reader comparing two
     * {@code raced_embeds_total} reads needs to tell "the counter reset because
     * the process restarted" apart from "nothing raced"; with no second clock
     * source, this is the SAME sample, not a fresh {@code System.currentTimeMillis()}
     * call moments apart at a different handler's construction).
     */
    public long processStartMillis() {
        return processStartMillis;
    }

    public VersionHandler(DataSource dataSource) {
        this(dataSource, null);
    }

    private volatile Supplier<EmbedPosture> embedPosture;   // nullable — keys omitted

    /**
     * RDR-210 Phase 2 Step 4 (bead nexus-un7vj), [additive]: bind the boot posture ({@link EmbedPosture}:
     * {@code embedding_profile}, {@code reranker}, {@code embedding_degraded}). Unbound, or a supplier that
     * returns null, omits the three keys. A setter because the handler is built before the posture exists.
     */
    public VersionHandler embedPosture(Supplier<EmbedPosture> embedPosture) {
        this.embedPosture = embedPosture;
        return this;
    }

    /**
     * @param embedderRouter the doc-side router; supplies the
     *        nexus-pebfx.5 embedding-mode handshake fields
     *        ({@code embedding_mode}, {@code embedding_models}) so
     *        {@code nx daemon service status} can show voyage|onnx-local|dual
     *        without parsing DEVNULLed JAR logs. Null → "unknown".
     */
    public VersionHandler(DataSource dataSource, EmbedderRouter embedderRouter) {
        this(dataSource, embedderRouter, Clock.systemUTC());
    }

    /** As above, with the clock that times a failed schema read's backoff. */
    public VersionHandler(DataSource dataSource, EmbedderRouter embedderRouter, Clock clock) {
        this.clock = clock;
        this.dataSource = dataSource;
        this.embedderRouter = embedderRouter;
        this.appVersion = resolveAppVersion();
        this.releaseVersion = resolveReleaseVersion();
        this.buildRef = resolveBuildRef();
    }

    /** Maven pom.properties (fat JAR) → Implementation-Version → "unknown". */
    static String resolveAppVersion() {
        try (InputStream in = VersionHandler.class.getResourceAsStream(POM_PROPERTIES)) {
            if (in != null) {
                Properties props = new Properties();
                props.load(in);
                String v = props.getProperty("version");
                if (v != null && !v.isBlank()) {
                    return v;
                }
            }
        } catch (IOException e) {
            log.debug("event=version_pom_properties_unreadable error={}", e.getMessage());
        }
        String impl = VersionHandler.class.getPackage().getImplementationVersion();
        return impl != null ? impl : "unknown";
    }

    /**
     * The stamped RDR-002 release identity, or {@code null} when this is not a
     * release build.
     *
     * <p>Reads {@code release_version} from {@link #RELEASE_PROPERTIES} (stamped
     * by the engine-service-release workflow from the git tag). A blank value, a
     * {@code SNAPSHOT}/{@code dev} qualifier, or an unreadable/absent resource all
     * map to {@code null}: an unstamped engine is, by definition, not a tagged
     * release, so a version-pin consumer (RDR-002 ez5.4) must fail closed.
     */
    public static String resolveReleaseVersion() {
        try (InputStream in = VersionHandler.class.getResourceAsStream(RELEASE_PROPERTIES)) {
            if (in != null) {
                Properties props = new Properties();
                props.load(in);
                return normalizeReleaseVersion(props.getProperty("release_version"));
            }
        } catch (IOException e) {
            log.debug("event=version_release_properties_unreadable error={}", e.getMessage());
        }
        return null;
    }

    /**
     * Normalize a raw {@code release_version} property to either a release
     * identity or {@code null} (fail-closed). Blank, a {@code SNAPSHOT}/dev
     * qualifier, or {@code null} all map to {@code null}: only an explicit,
     * non-dev stamped value is a release.
     */
    static String normalizeReleaseVersion(String raw) {
        if (raw == null) {
            return null;
        }
        String v = raw.trim();
        if (v.isEmpty()) {
            return null;
        }
        // Strip a leading v/V for symmetry with the Python consumer's parser
        // (the workflow stamps without a prefix; this handles a manual set).
        if (v.startsWith("v") || v.startsWith("V")) {
            v = v.substring(1);
        }
        if (v.isEmpty()) {
            return null;
        }
        String lower = v.toLowerCase();
        if (lower.contains("snapshot") || lower.contains("dev")) {
            return null;
        }
        return v;
    }

    /**
     * The stamped nexus-308ph per-run build discriminator, or {@code null} when
     * unset — meaning the field is OMITTED from the /version body entirely
     * (never emitted as {@code null} or {@code ""}), so a pinned release built
     * before this field existed (and every native-release build, which never
     * stamps it) stays shape-identical.
     *
     * <p>Reads {@code build_ref} from {@link #RELEASE_PROPERTIES}. Unlike
     * {@link #resolveReleaseVersion()}, no {@code v}-prefix stripping or
     * {@code SNAPSHOT}/{@code dev} filtering applies — this is an opaque
     * per-run nonce (git short sha + a uniqueness suffix), not a version
     * string, so any non-blank value is significant verbatim.
     */
    static String resolveBuildRef() {
        try (InputStream in = VersionHandler.class.getResourceAsStream(RELEASE_PROPERTIES)) {
            if (in != null) {
                Properties props = new Properties();
                props.load(in);
                return normalizeBuildRef(props.getProperty(BUILD_REF_PROPERTY));
            }
        } catch (IOException e) {
            log.debug("event=version_build_ref_unreadable error={}", e.getMessage());
        }
        return null;
    }

    /**
     * Normalize a raw {@code build_ref} property to either a discriminator
     * value or {@code null} (omit the field). Blank or {@code null} both map
     * to {@code null}; any other value is returned trimmed, verbatim.
     */
    static String normalizeBuildRef(String raw) {
        if (raw == null) {
            return null;
        }
        String v = raw.trim();
        return v.isEmpty() ? null : v;
    }

    /**
     * Append the {@code build_ref} JSON field to {@code body} — but ONLY when
     * {@code buildRef} is non-null. A missing/blank build_ref means no field
     * at all (never {@code "build_ref":null}), so pre-nexus-308ph release
     * bodies and every native-release build stay byte-identical in shape.
     */
    static void appendBuildRefField(StringBuilder body, String buildRef) {
        if (buildRef != null) {
            body.append(",\"build_ref\":").append(HttpUtil.jsonString(buildRef));
        }
    }

    /**
     * RDR-196 .p1c (nexus-nyry9.9) capability advertisement: does this engine
     * accept the OPTIONAL {@code steps} array on
     * {@code POST /v1/telemetry/nx_answer_runs/record}? Unlike
     * {@code build_ref} (a nullable value, OMITTED when unset),
     * {@code nx_answer_steps_supported} is a compile-time constant on any
     * engine build carrying this handler — always present, always
     * {@code true} — so the {@code .p1d} client-side capability probe reads
     * it as "field present and true" -> steps accepted, "field absent"
     * (pre-nexus-nyry9.9 engine) -> steps not accepted, kill the client-side
     * {@code cost_usd=0.0} literals only once this reads true.
     *
     * <p>RDR-203 P2 (residual 1) folds a second flag onto this same append
     * path: {@code nx_answer_run_complete_supported} advertises {@code
     * POST /v1/telemetry/nx_answer_runs/complete}, same compile-time-constant
     * shape as the steps flag above — always present, always {@code true} on
     * any engine build carrying {@code TelemetryHandler.handleNxAnswerRunComplete}.
     * The two flags are emitted together from one call site because they are
     * both unconditional constants with no independent on/off state to test
     * in isolation; a caller wanting only one flag's fragment slices the
     * combined string rather than getting a second append method.
     *
     * <p>A7 (RDR-203 plan-audit round 2): the public conexus edge trims
     * {@code /version} to a reviewed allowlist, so {@code
     * nx_answer_run_complete_supported} is invisible to cloud clients until
     * conexus allowlists it (the {@code nx_answer_steps_supported} / 7.14.0
     * and nexus-bwulw precedent). A cloud-mode probe reading "unsupported"
     * for this flag is the edge, not an engine defect; the relay is owned
     * by P4 (nexus-dt2tu.4).
     */
    static void appendNxAnswerStepsCapabilityField(StringBuilder body) {
        body.append(",\"nx_answer_steps_supported\":true");
        body.append(",\"nx_answer_run_complete_supported\":true");
    }

    /**
     * RDR-232 Phase 3 (nexus-jypmj.3.4) capability advertisement: does this
     * engine store the optional {@code run_summary} object on {@code
     * POST /v1/telemetry/nx_answer_runs/record} and {@code /complete} (column
     * {@code nx_answer_runs.run_summary}, changeset telemetry-016-1) and return
     * it from {@code /query}?
     *
     * <p>An independent flag rather than a third line on {@link
     * #appendNxAnswerStepsCapabilityField}: an engine that has {@code /complete}
     * but not the column answers false here, and a client that gated on the
     * older flags would send a summary the old engine drops without an error
     * (the handler reads named fields, so HTTP 200 is no evidence of
     * persistence). Always present, always {@code true} on an engine carrying
     * the column, like the other two.
     *
     * <p>Like every new {@code /version} field it stays invisible to cloud
     * clients until the public conexus edge allowlists it (the {@code
     * nx_answer_steps_supported} precedent, nexus-04sff); the engine-release
     * pre-tag check 3e names this as paired conexus work.
     */
    static void appendNxAnswerRunSummaryCapabilityField(StringBuilder body) {
        body.append(",\"nx_answer_run_summary_supported\":true");
    }

    /**
     * nexus-1ss4n capability advertisement: does {@code GET /v1/telemetry/nx_answer_runs/query} take a
     * {@code before_id} keyset bound (rows with {@code id < before_id}, id descending)?
     *
     * <p>Its own flag, for the reason {@link #appendNxAnswerRunSummaryCapabilityField} gives, with a
     * sharper edge: an engine without the bound ignores the unknown query parameter and answers HTTP
     * 200 with the newest page again, so a client paging by {@code before_id} against it would loop on,
     * or read as complete, a window it never moved. The client refuses to page unless this is a JSON
     * {@code true}. Like every new {@code /version} field it stays invisible to cloud clients until the
     * public conexus edge allowlists it (engine-release pre-tag check 3e).
     */
    static void appendNxAnswerRunsBeforeIdCapabilityField(StringBuilder body) {
        body.append(",\"nx_answer_runs_before_id_supported\":true");
    }

    /**
     * RDR-232 section 3 (nexus-jypmj.1.13) capability advertisement: does {@code POST /v1/catalog/traverse}
     * apply an optional {@code scope_filter} to the walk BEFORE its 500-node cut, and answer with a
     * {@code scope_filter} marker?
     *
     * <p>An independent flag. An engine without the predicate ignores the request key (the handler reads
     * named fields), cuts the unfiltered walk at 500 and returns no marker, so a client must not send the
     * key and trust the HTTP 200: it reads this flag first, and still requires the marker in the reply.
     * Always present, always {@code true} on an engine carrying the predicate, like the older flags.
     *
     * <p>Like every new {@code /version} field it stays invisible to cloud clients until the public conexus
     * edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release
     * pre-tag check 3e); a client that reads it absent takes the disclosed old-engine path, never a
     * containment claim.
     */
    static void appendCatalogGraphScopeFilterCapabilityField(StringBuilder body) {
        body.append(",\"catalog_graph_scope_filter_supported\":true");
    }

    /**
     * nexus-jypmj.18 capability advertisement: does a scoped {@code POST /v1/catalog/traverse} (one carrying a
     * {@code scope_filter}) answer with {@code node_walk}, the BFS depth and best link role of every node it
     * returns, so a node reached only through a removed relay keeps its depth and role?
     *
     * <p>An independent flag. An engine without it removes the relay's edges and says nothing about the
     * nodes behind it, so a client that must rank or role-filter those nodes reads this flag before it
     * sends the predicate and walks unfiltered otherwise. Cloud clients see it only once the public conexus
     * edge allowlists it (nexus-04sff precedent; engine-release pre-tag check 3e); the cloud /version carried it
     * on 2026-11-02.
     */
    static void appendCatalogGraphNodeWalkCapabilityField(StringBuilder body) {
        body.append(",\"catalog_graph_node_walk_supported\":true");
    }

    /**
     * nexus-jypmj.6 capability advertisement: does {@code POST /v1/catalog/manifest/get_many} accept an
     * optional {@code max_rows_per_doc} (a document longer than it is returned as an even sample) and answer
     * with the {@code max_rows_per_doc} echo and per-document {@code row_counts}?
     *
     * <p>An independent flag: an engine without the limit ignores the request key and returns every row of
     * every document, so a client that relied on the limit to keep a read inside its row budget would blow
     * the budget without an error. It reads this flag before it sends the key and still requires the echo.
     * Cloud clients see it only once the public conexus edge allowlists it (nexus-04sff precedent); the cloud
     * /version carried it on 2026-11-02.
     */
    static void appendCatalogManifestRowLimitCapabilityField(StringBuilder body) {
        body.append(",\"catalog_manifest_row_limit_supported\":true");
    }

    /**
     * nexus-jypmj.5 capability advertisement: does this engine store the optional {@code out_of_step_cost_usd}
     * on {@code POST /v1/telemetry/nx_answer_runs/record} and {@code /complete} (column {@code
     * nx_answer_runs.out_of_step_cost_usd}, changeset telemetry-017-1) and return it from {@code /query}?
     *
     * <p>An independent flag, for the reason {@link #appendNxAnswerRunSummaryCapabilityField} gives: an old
     * engine drops the key without an error, so HTTP 200 is no evidence of persistence. A client that reads
     * the flag absent omits the field. Cloud clients see it only once the public conexus edge allowlists it;
     * the cloud /version carried it on 2026-11-02.
     */
    static void appendNxAnswerOutOfStepCostCapabilityField(StringBuilder body) {
        body.append(",\"nx_answer_out_of_step_cost_supported\":true");
    }

    /**
     * nexus-6pfgb.26 capability advertisement (RDR-236 Phase 3): does a chunk-level search row ({@code
     * /v1/vectors/search}, {@code /hybrid-search}, the per-collection fan-out) carry {@code source_uri},
     * {@code line_start}, {@code line_end}, {@code chunk_start_char} and {@code chunk_end_char} from ONE
     * manifest owner, chosen deterministically inside the searched collection (lowest {@code doc_id} in the
     * database's text collation, then position, tombstoned documents skipped), and name that owner ({@code
     * doc_id}, {@code position}) on the row, where an older engine answers the span from the shared chunk
     * row's last writer, {@code source_uri} from a tenant-wide last-row-wins join, and names no owner on an
     * unfiltered row?
     *
     * <p>An independent flag, and the only evidence: both engines answer the same keys with HTTP 200, so a
     * client that prints {@code file:line} beside a document it picked itself must read this flag first.
     * Always present, always {@code true} on an engine carrying the change. Cloud clients see it only
     * once the public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff);
     * the cloud /version carried it on 2026-11-02.
     */
    static void appendSearchRowOwnerSpanCapabilityField(StringBuilder body) {
        body.append(",\"search_row_owner_span_supported\":true");
    }

    /**
     * nexus-jypmj capability advertisement (RDR-232): does this engine restrict {@code POST /v1/vectors/search},
     * {@code /query}, {@code /hybrid-search} and {@code /search-per-collection} to the chunks named by an optional
     * {@code chash_allow} array (at most 3000 distinct 64-hex chashes), ranking them exactly?
     *
     * <p>An independent flag, and the only evidence: an engine without the feature ignores the unknown key and
     * answers 200 with an UNRESTRICTED search, so a client that relies on the confinement must read this flag
     * before it sends the key. Always present, always {@code true} on an engine carrying the change. Cloud clients
     * see it only once the public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent,
     * nexus-04sff); the cloud /version carried it on 2026-11-02.
     */
    static void appendVectorSearchChashAllowCapabilityField(StringBuilder body) {
        body.append(",\"vector_search_chash_allow_supported\":true");
    }

    /**
     * nexus-rfvyy.6.5 capability advertisement (RDR-243): does this engine carry the document sensitivity flag,
     * that is {@code catalog_documents.sensitive}, the audited {@code POST /v1/catalog/sensitivity} route, the
     * {@code sensitive} key on every document JSON and on each {@code /manifest/chash_positions} row, and the
     * register-time key {@code sensitive}?
     *
     * <p>An independent flag, and the only evidence: an engine without the column reads a register body by key,
     * ignores {@code "sensitive": true} and answers 200, so a client that marks a document sensitive must read
     * this flag first or the mark is dropped without an error. Always present, always {@code true} on an engine
     * carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code vector_search_chash_allow_supported} precedent): that allowlist entry is paired conexus work that
     * lands before the client release, and without it a cloud client refuses {@code --sensitive} writes.
     */
    static void appendCatalogSensitivityCapabilityField(StringBuilder body) {
        body.append(",\"catalog_sensitivity_supported\":true");
    }

    /**
     * nexus-rfvyy.7.4 capability advertisement (RDR-243 Phase 2): does this engine drop chunks with a live sensitive
     * owner from a read that sends {@code "sensitivity": "exclude"}, on every route that returns chunk text (the
     * eight vector searches, {@code POST /v1/vectors/get} and {@code /store-get}, and {@code GET
     * /v1/catalog/resolve_span} and {@code /resolve_chash}), and put {@code sensitive} on each hit and row
     * (Liquibase {@code vectors-055-1}, the {@code sensitives} list of the get envelope)?
     *
     * <p>An independent flag, and the only evidence: an engine without the feature ignores the unknown key and answers
     * 200 with the sensitive rows IN, so a client that depends on the exclusion must read this flag before it relies
     * on an {@code exclude} read, and treat a failed or absent probe as unsupported. Always present, always {@code
     * true} on an engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it
     * (the {@code vector_search_chash_allow_supported} precedent): that allowlist entry is paired conexus work
     * (nexus-rfvyy.7.5) that lands before the client release.
     */
    static void appendVectorSensitivityExcludeCapabilityField(StringBuilder body) {
        body.append(",\"vector_sensitivity_exclude_supported\":true");
    }

    /**
     * RDR-243 Phase 3 fix r1 (critic S5) capability advertisement: does the fused rerank stage keep rows with a live
     * sensitive owner out of a reranker that sends text to another machine (the Voyage reranker, and any reranker
     * that does not declare otherwise), hold them out of the scored set, and merge them back into their vector
     * slots (nexus-rfvyy.8.4)?
     *
     * <p>An independent flag, and the only evidence: an engine without the change reranks every candidate it is
     * handed through Voyage, sensitive rows included, and answers 200 with the same envelope. A client whose search
     * may return sensitive rows ({@code sensitivity="include"}) reads this flag before it sends {@code rerank} and
     * goes without rerank when it is absent. Always present, always {@code true} on an engine carrying the change.
     * Cloud clients see it only once the public conexus edge allowlists it (paired conexus work, the
     * {@code vector_sensitivity_exclude_supported} precedent).
     */
    static void appendRerankSensitiveExclusionCapabilityField(StringBuilder body) {
        body.append(",\"rerank_sensitive_exclusion_supported\":true");
    }

    /**
     * nexus-qpt52 capability advertisement (RDR-236 Phase 3, the route (b) dispatch the Phase 4 sweep precondition
     * reads, RDR-236 line 1760): does every route (b) search ({@code POST /v1/vectors/search-metadata-scoped},
     * {@code /search-aspect-scoped}, {@code /search-graph-hop}) answer a {@code where} on EVERY key {@code
     * ManifestLabelStage} answers (the labels, {@code source_author}, {@code title}, {@code content_type}, {@code tags},
     * the {@code bib_*} keys, {@code indexed_at} and the catalog-meta keys), with any operator including {@code $ne},
     * {@code $nin} and the ranges, per OWNING DOCUMENT from the catalog (Liquibase {@code vectors-049-1}), where an
     * engine without it answers {@code bib_year}, {@code bib_venue}, {@code bib_authors}, {@code bib_citation_count},
     * {@code indexed_at} and every negative operator from the shared chunk row's last writer?
     *
     * <p>An independent flag, and the only evidence: both engines answer the same request with HTTP 200 and the same
     * envelope, so a client or an operator step that depends on the documents' own answers (the sweep that stops the
     * writers stamping those keys on the row) must read this flag first. Always present, always {@code true} on an
     * engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the {@code
     * nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendRouteBManifestKeysCapabilityField(StringBuilder body) {
        body.append(",\"route_b_manifest_keys_supported\":true");
    }

    /**
     * nexus-u9dc5 capability advertisement (RDR-236 Phase 3, the route (c) half the Phase 4 sweep precondition reads,
     * RDR-236 line 1760): do {@code POST /v1/vectors/get} and {@code /get-all-metadata} answer a {@code where} on
     * EVERY key {@code ManifestLabelStage} answers (the labels, {@code source_author}, {@code title}, {@code
     * content_type}, {@code tags}, the {@code bib_*} keys, {@code indexed_at} and the catalog-meta keys), with any
     * operator, per OWNING DOCUMENT from the catalog (Liquibase {@code vectors-051-1}, {@code
     * nexus.manifest_admits_chunk}), where an engine without it reads every one of them from the shared chunk row's
     * last writer?
     *
     * <p>A flag of its own, separate from {@code route_b_manifest_keys_supported}: the sweep precondition names the
     * route (b) and route (c) capabilities, and an engine can carry one without the other. Both engines answer the same
     * request with HTTP 200 and the same envelope, so the flag is the only evidence. Always present, always {@code
     * true} on an engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendRouteCManifestKeysCapabilityField(StringBuilder body) {
        body.append(",\"route_c_manifest_keys_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code GET /v1/catalog/sensitive?limit=N} list the tenant's live
     * sensitive documents (tumbler and physical collection, with the exact total and a {@code capped} flag)?
     *
     * <p>A route, so an old engine answers 404 and a client can tell; the flag lets a client (and the doctor's bounded
     * reads) learn it from {@code /version} first instead of by a probe that 404s. Always present, always {@code true}
     * on an engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogSensitiveListCapabilityField(StringBuilder body) {
        body.append(",\"catalog_sensitive_list_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code GET /v1/catalog/manifest/fillable?kind=labels|spans&limit=N}
     * count, strictly and up to a bound, the manifest rows the two upgrade rungs (manifest section labels, manifest
     * spans) would fill?
     *
     * <p>A flag of its own, separate from the older {@code /manifest/section_label_fillable} route, which stays for old
     * clients and counts a chunk {@code indexed_at} it cannot read (this route does not). Always present, always {@code
     * true} on an engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it
     * (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogManifestFillableCapabilityField(StringBuilder body) {
        body.append(",\"catalog_manifest_fillable_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code POST /v1/catalog/manifest/fill} (and its poll, {@code GET
     * /v1/catalog/manifest/fill/{job_id}}) fill, as a background job, exactly the manifest rows {@code GET
     * /v1/catalog/manifest/fillable} counts as fillable? Always present, always {@code true} on an engine carrying the
     * change; a client that finds it absent (or a 404 on the route) walks the catalog itself. Cloud clients see it only
     * once the public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff;
     * engine-release pre-tag check 3e).
     */
    static void appendCatalogManifestFillJobCapabilityField(StringBuilder body) {
        body.append(",\"catalog_manifest_fill_job_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code GET /v1/catalog/stub-metadata?limit=N} count, per knowledge and
     * docs collection and up to a bound, the PDF chunks that still carry the upload placeholder metadata, and name a few
     * of the documents that own them?
     *
     * <p>A route, so an old engine answers 404 and a client can tell; the flag lets the doctor learn it from
     * {@code /version} first instead of by a probe that 404s. Always present, always {@code true} on an engine carrying
     * the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogStubMetadataCapabilityField(StringBuilder body) {
        body.append(",\"catalog_stub_metadata_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code GET /v1/schema/chash-conformance} report whether the chash width CHECK
     * constraints are validated, from {@code pg_constraint} in one catalog statement?
     *
     * <p>Readable by any authenticated token (a tenant token included; the partition counts are the root token's), so a
     * managed user's doctor can use it; an engine before the change answers 404. The flag lets the doctor learn it from
     * {@code /version} first instead of by a probe. Always present, always {@code true} on an
     * engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendChashConformanceConstraintsCapabilityField(StringBuilder body) {
        body.append(",\"chash_conformance_constraints_supported\":true");
    }

    /**
     * GH #1611 capability advertisement: does {@code GET /v1/catalog/manifest/foreign_collection} list the live documents
     * whose manifest names chunks in a collection other than their {@code physical_collection}, under the bounded-read
     * statement timeout? An engine before the change answers 404. Always present, always {@code true} on an engine
     * carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogManifestForeignCollectionCapabilityField(StringBuilder body) {
        body.append(",\"catalog_manifest_foreign_collection_supported\":true");
    }

    /**
     * RDR-229 P1.2 (nexus-p2m1x.2) capability advertisement: does {@code GET /v1/catalog/uri_segment_census} group the
     * tenant's {@code chroma://} and {@code nx-note://} source-URI rows by table, scheme, segment and collection, so
     * {@code nx doctor} counts residue without walking the catalog? An engine before the change answers 404. Always
     * present, always {@code true} on an engine carrying the change (engine-service 0.1.200). Cloud clients see it only
     * once the public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff;
     * engine-release pre-tag check 3e).
     */
    static void appendCatalogUriSegmentCensusCapabilityField(StringBuilder body) {
        body.append(",\"catalog_uri_segment_census_supported\":true");
    }

    /**
     * RDR-229 P3.1 (nexus-p2m1x.17, review N2) capability advertisement: does {@code GET /v1/catalog/rdr229_completion_counts} answer the
     * caller's own tenant's completion counts (registry rows, dangling and self-id tombstones, orphan and unstamped rows per NOT VALID
     * table), which the unauthenticated {@code /v1/status} {@code rdr229_completion} field no longer carries? An engine before the change
     * answers 404. Always present, always {@code true} on an engine carrying the change. Cloud clients see it only once the public
     * conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogRdr229CompletionCountsCapabilityField(StringBuilder body) {
        body.append(",\"catalog_rdr229_completion_counts_supported\":true");
    }

    /**
     * RDR-229 P3.5a (nexus-p2m1x.23) capability advertisement: does {@code POST /v1/catalog/collections/delete} take
     * {@code collection_id} (a JSON integer) in place of {@code name} or {@code collection}, answer 200 with {@code collection_id}
     * and {@code name}, refuse a retired row with 409 {@code collection_superseded} naming {@code successor_collection_id}, an id no
     * row has with 404 {@code unknown_collection_id}, and a label held by several live rows with 409
     * {@code collection_label_ambiguous}? An engine before the change ignores an id it was sent and answers 400 "name required" (the
     * body names no label), so a client that deletes by id reads this flag first and refuses {@code --id} without it. Always present,
     * always {@code true} on an engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it
     * (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogCollectionDeleteByIdCapabilityField(StringBuilder body) {
        body.append(",\"catalog_collection_delete_by_id_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code GET /v1/catalog/index-run/census?limit=N} answer the stale
     * index-run fences, the unstamped-document baseline and the failed documents with ownerless chunks that {@code nx
     * doctor} otherwise reads from a walk of every document?
     *
     * <p>A route, so an old engine answers 404 and a client can tell; the flag lets the doctor learn it from {@code
     * /version} first. Always present, always {@code true} on an engine carrying the change. Cloud clients see it only
     * once the public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff;
     * engine-release pre-tag check 3e).
     */
    static void appendCatalogIndexRunCensusCapabilityField(StringBuilder body) {
        body.append(",\"catalog_index_run_census_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement: does {@code GET /v1/catalog/owners/next_seq_drift?limit=N} list the owners
     * whose {@code next_seq} trails their highest child without flooring them (the read-only form of {@code POST
     * /owners/sweep_next_seq_drift})? A flag of its own, separate from the census's. Always present, always {@code true}
     * on an engine carrying the change; cloud clients see it only once the public edge allowlists it.
     */
    static void appendCatalogNextSeqDriftReadCapabilityField(StringBuilder body) {
        body.append(",\"catalog_next_seq_drift_read_supported\":true");
    }

    /**
     * nexus-uwggq.1.5 capability advertisement: does {@code GET /v1/catalog/docs/by-scheme} answer the live documents whose {@code urlparse(source_uri).scheme} is a given scheme, case-insensitively, a page at a time with the exact count, so a client need not walk the catalog to find the reference-only documents?
     * A route, so an old engine answers 404 and a client can tell; the flag lets a client learn it from {@code /version}
     * first. Always present, always {@code true} on an engine carrying the change. Cloud clients see it only once the
     * public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release
     * pre-tag check 3e).
     */
    static void appendCatalogDocsBySchemeCapabilityField(StringBuilder body) {
        body.append(",\"catalog_docs_by_scheme_supported\":true");
    }

    /**
     * nexus-uwggq.2.3 capability advertisement: does {@code GET /v1/catalog/docs/by-author} answer the live documents whose author contains a text, case-insensitively, a page at a time with the exact count, so a client need not walk the catalog to filter on author?
     * A route, so an old engine answers 404 and a client can tell; the flag lets a client learn it from {@code /version}
     * first. Always present, always {@code true} on an engine carrying the change. Cloud clients see it only once the
     * public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release
     * pre-tag check 3e).
     */
    static void appendCatalogDocsByAuthorCapabilityField(StringBuilder body) {
        body.append(",\"catalog_docs_by_author_supported\":true");
    }

    /**
     * nexus-uwggq.2.4 capability advertisement: does {@code GET /v1/catalog/docs/by-meta} answer the live documents whose own metadata satisfies every {@code meta.}, {@code meta_default.} and {@code meta_min.} clause, a page at a time with the exact count, so a client need not walk the catalog to filter on metadata?
     * A route, so an old engine answers 404 and a client can tell; the flag lets a client learn it from {@code /version}
     * first. Always present, always {@code true} on an engine carrying the change. Cloud clients see it only once the
     * public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release
     * pre-tag check 3e).
     */
    static void appendCatalogDocsByMetaCapabilityField(StringBuilder body) {
        body.append(",\"catalog_docs_by_meta_supported\":true");
    }

    /**
     * RDR-254 capability advertisement: does the engine carry {@code POST /v1/catalog/documents/move} and
     * {@code POST /v1/catalog/owners/move}, the two routes that keep a document's (or a repo owner's) identity when its
     * path moves? One flag for both: they ship together and a client needs both or neither. A route, so an old engine
     * answers 404 and a client can tell; the flag lets a client learn it from {@code /version} first, and a client whose
     * engine lacks it must refuse the move command and print no move hint. Always present, always {@code true} on an
     * engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it (the
     * {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendCatalogMoveCapabilityField(StringBuilder body) {
        body.append(",\"catalog_move_supported\":true");
    }

    /**
     * nexus-uwggq.2.5 capability advertisement: does {@code GET /v1/catalog/sensitive/locators?limit=N} list the live sensitive documents and the live aliases of them, with the fields operator dispatch reads to write a deny rule, without a walk of the catalog?
     * A route, so an old engine answers 404 and a client can tell; the flag lets a client learn it from {@code /version}
     * first. Always present, always {@code true} on an engine carrying the change. Cloud clients see it only once the
     * public conexus edge allowlists it (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release
     * pre-tag check 3e).
     */
    static void appendCatalogSensitiveLocatorsCapabilityField(StringBuilder body) {
        body.append(",\"catalog_sensitive_locators_supported\":true");
    }

    /**
     * nexus-f3yqd capability advertisement (engine 0.1.190): does {@code POST /v1/admin/validate-constraints} start the
     * user-run {@code VALIDATE CONSTRAINT} job of the chash width CHECKs, and {@code GET /v1/admin/validate-constraints/{id}}
     * report it?
     *
     * <p>Root token only, and never started by the engine itself (Sam, 2026-11-11), so the flag says the route exists, not
     * that anything is being validated. An engine before the change answers 404; a client reads the flag first and falls back
     * to its own admin-connection VALIDATE ({@code nexus.db.admin_sql}) when it is absent. Always present, always
     * {@code true} on an engine carrying the change. Cloud clients see it only once the public conexus edge allowlists it
     * (the {@code nx_answer_steps_supported} precedent, nexus-04sff; engine-release pre-tag check 3e).
     */
    static void appendChashConstraintsValidateJobCapabilityField(StringBuilder body) {
        body.append(",\"chash_constraints_validate_job_supported\":true");
    }

    /**
     * nexus-csayy.2 (RDR-248): the tenant export routes ({@code POST /v1/tenant/export}, {@code GET
     * /v1/tenant/export/{id}/rows}, {@code DELETE /v1/tenant/export/{id}}) and the export format version they
     * write. A client that needs the export refuses an engine without the flag, or one whose version it does
     * not know.
     */
    static void appendTenantExportCapabilityField(StringBuilder body) {
        body.append(",\"tenant_export_supported\":true")
            .append(",\"tenant_export_format_version\":").append(TenantExportHandler.FORMAT_VERSION);
    }

    /**
     * nexus-csayy.6 (RDR-248): the tenant import routes ({@code POST /v1/tenant/import} and the routes under it,
     * {@code GET /v1/tenant/import-marker}). A boolean on its own, because the public edge relays capability fields as
     * booleans: a client that restores refuses an engine without it, naming the engine release that carries the routes.
     * It reads the file format from the export header's {@code format_version} (the import reads the same version).
     */
    static void appendTenantImportCapabilityField(StringBuilder body) {
        body.append(",\"tenant_import_supported\":true");
    }

    /**
     * nexus-7fku2.1.4 (RDR-134 Step 4) capability advertisement: does this engine accept {@code topic_route} on {@code
     * POST /v1/vectors/search-per-collection} and search each listed prose collection inside the topics whose centroid
     * is nearest the query, reporting {@code topic_route_status} on each {@code per_collection} entry the route has a status for (an entry
     * whose arm errored carries {@code error} and no status)?
     *
     * <p>An independent flag, and the only evidence: an engine without the feature ignores the unknown key and answers
     * 200 with an UNROUTED search, with no status on any entry, so a client that wants routing must read this flag
     * before it sends the key (an outage or an absent flag reads as unsupported, and the request goes unrouted).
     * Always present, always {@code true} on an engine carrying the change.
     *
     * <p>The name is the feature's, as RDR-134 names it, not the route's: the {@code vector_search_} prefix of
     * {@code vector_search_chash_allow_supported} covers a field that four routes share, and {@code topic_route} belongs
     * to one. The edge allowlist, the Python client ({@code supports_topic_route}) and this method must spell it alike.
     * Cloud clients see it only once the public conexus edge allowlists it (the {@code
     * vector_search_chash_allow_supported} precedent): that allowlist entry is paired conexus work (Step 5).
     */
    static void appendVectorTopicRouteCapabilityField(StringBuilder body) {
        body.append(",\"vector_topic_route_supported\":true");
    }

    /**
     * nexus-p2m1x.9 (RDR-229 P2.4) capability advertisement: does {@code POST /v1/taxonomy/assignments/prune_projection}
     * honour {@code match: "exact"} (delete only the named collection) as well as the default {@code "prefix"}?
     *
     * <p>An independent flag, and the only evidence: an engine without the feature ignores the unknown {@code match}
     * key and prunes by prefix, so a client that wants exact-name pruning must read this flag before it relies on
     * the field (an outage or an absent flag reads as unsupported, and the client keeps its own prefix-collision
     * guard). Always present, always {@code true} on an engine carrying the change. Cloud clients see it only once
     * the public conexus edge allowlists it (the {@code vector_topic_route_supported} precedent).
     */
    static void appendTaxonomyPruneExactCapabilityField(StringBuilder body) {
        body.append(",\"taxonomy_prune_exact_supported\":true");
    }

    /**
     * RDR-253 amendment capability advertisement (Sam 2026-11-19, "go with option 2, no bridge"): does this engine let
     * the data credential promote the ephemeral identity its own identity token names, create a delegated identity
     * whose parent its token names, and create a seat when it carries a live token?
     *
     * <p>An independent flag, and the only evidence: an older engine refuses those calls with 403 {@code forbidden}
     * for the data credential, so a cloud client (whose laptop holds only the data credential) reads this flag and
     * skips seat promotion and delegation on an older engine instead of logging one 403 per session. Always present,
     * always {@code true} on an engine carrying the change. Cloud clients see it only once the public conexus edge
     * allowlists it (engine-release step 3e): that allowlist entry is paired work with the cut.
     */
    static void appendIdentitySelfSeatCapabilityField(StringBuilder body) {
        body.append(",\"identity_self_seat_supported\":true");
    }

    /**
     * RDR-268 Step 3 capability advertisement: does this engine serve {@code POST /v1/tuples/mailbox_peek}, the owner-only
     * read of the caller's own mailbox? The client decides "engine too old" from this flag and from nothing else (a 404 on
     * the route is not that evidence). Always present, always {@code true} on an engine carrying the route. Cloud clients see
     * it only once the public conexus edge allowlists it (engine-release step 3e): paired work with the cut.
     */
    static void appendMailboxPeekCapabilityField(StringBuilder body) {
        body.append(",\"mailbox_peek_supported\":true");
    }

    /**
     * nexus-gpuil capability advertisement: does this engine count a {@code board/ci/<base>--owner} ack carrying
     * {@code via=wake} as seen and not taken (the owner row's deadline and nudge stand), and count an ack only when it was
     * written at or after the current episode? The Codex {@code ci_owner_ack} tool writes nothing unless this is true.
     * Always present, always {@code true} on an engine carrying the rule. Cloud clients see it only once the public conexus
     * edge allowlists it (engine-release step 3e): paired work with the cut.
     */
    static void appendCiWakeAckCapabilityField(StringBuilder body) {
        body.append(",\"ci_wake_ack_supported\":true");
    }

    /**
     * How long this engine process has been up, and when it started
     * (nexus-904y8).
     *
     * <p>A post-deploy latency gate has to tell a FIRST-TRAFFIC sample from a
     * steady-state one: a migration that reads a large table evicts hot index
     * pages, so the first queries after a swap are slow through no fault of the
     * build. Measured on engine-service-v0.1.116, that first sample entered the
     * gate's own trailing baseline, raised its bound by 23%, and manufactured a
     * false GREEN on the next run. Neither proxy available off-engine works: a
     * deploy tag's timestamp misses a redeploy that does not change the tag, so
     * it under-detects; the minimum backend_start over service connections is
     * disturbed by pool recycling, so it over-detects. Only the engine knows.
     *
     * <p>TWO fields, answering different questions. {@code
     * process_uptime_seconds} is the PREDICATE — answered entirely on this
     * engine's clock and read at a known moment on the caller's, so a threshold
     * comparison needs no agreement between the two clocks and a skew cannot
     * silently shift the exclusion window. {@code process_start_time} is for
     * CORRELATION against a recorded deploy timestamp, which is what catches a
     * same-tag redeploy; it necessarily does depend on clock agreement, which is
     * precisely why it is not the predicate.
     *
     * <p>Both additive: no existing field changes shape. As with every new
     * {@code /version} field, cloud clients see them only once the public edge
     * allowlists them (the {@code nx_answer_steps_supported} precedent,
     * nexus-04sff); on 2026-11-02 the cloud /version carried
     * {@code process_uptime_seconds} and not {@code process_start_time} — that relay is paired work, not an engine defect.
     *
     * <p><b>THE ANCHOR IS HANDLER CONSTRUCTION, NOT PROCESS START, AND THAT IS
     * DELIBERATE.</b> {@code SchemaMigrator.migrate()} runs before this service is
     * built ({@code Main.java:108}), so this clock starts AFTER the migration —
     * which is the event that evicts the cache. For the PREDICATE that is the
     * better anchor, not a worse one: uptime zero lands exactly at the
     * cache-cold moment, whereas {@code RuntimeMXBean#getStartTime} would add
     * the migration's own duration and report a warmer engine than exists,
     * reproducing the over-admission this field is meant to stop. The obvious
     * "fix" of switching to true process start is therefore a REGRESSION here;
     * this paragraph exists so that it is not made silently. The cost falls on
     * the CORRELATION field: {@code process_start_time} is offset from container
     * start by the migration's duration, which varies with the size of the
     * changeset walk, so treat it as accurate to within a migration rather than
     * to the second when lining it up against a deploy timestamp.
     *
     * <p><b>UPTIME IS NECESSARY, NOT SUFFICIENT, FOR A WARM CACHE.</b> Measured
     * 2026-09-12: cache recovery after an eviction is WORK-driven, not
     * time-driven. On an idle estate the index served zero blocks for tens of
     * minutes and warmed only when real traffic arrived, so a HIGH uptime does
     * not imply a warm cache. Low uptime does reliably imply a recent restart,
     * which is why this is sound as an EXCLUSION predicate (drop a sample below
     * the threshold) and unsound as an admission one (a sample above it may
     * still be the first traffic since the restart). A consumer that needs the
     * stronger property must measure the work itself. Do NOT add a
     * work-since-start counter here on that reasoning: the one consumer that
     * needed it found it could sample the index's own
     * {@code idx_blks_read}/{@code idx_blks_hit} across the measured window
     * directly, which is a direct measurement rather than an engine-reported
     * proxy for one, and it was declined on that basis (2026-09-12).
     *
     * <p>One trap worth naming, because it survived several review rounds
     * before it was caught: a rule that EXCLUDES on low uptime and lets
     * everything else fall through ADMITS on high uptime by default. The
     * unsound branch is an absence, not a statement, so there is nothing to
     * point at when reading the rule. "What does this admit by default" is a
     * different question from "what does this exclude".
     */
    static void appendProcessUptimeFields(StringBuilder body, long startMillis, long nowMillis) {
        body.append(",\"process_uptime_seconds\":").append(uptimeSeconds(startMillis, nowMillis));
        body.append(",\"process_start_time\":").append(HttpUtil.jsonString(startTimeIso(startMillis)));
    }

    /**
     * Whole seconds of uptime, truncated and never negative.
     *
     * <p>Truncated rather than rounded so a gate thresholding on "at least N
     * seconds up" is never told it has more uptime than it has. Clamped at zero
     * because a clock stepping backwards (NTP correction, a resumed VM) would
     * otherwise report a negative, which a threshold comparison reads as
     * freshly-booted forever; zero is the honest worst case and makes the caller
     * exclude the sample.
     */
    static long uptimeSeconds(long startMillis, long nowMillis) {
        long elapsed = nowMillis - startMillis;
        return elapsed <= 0 ? 0L : elapsed / 1000L;
    }

    /** Process start as an ISO-8601 instant in UTC — UTC so the value is
     *  comparable across machines, which is its only purpose. */
    static String startTimeIso(long startMillis) {
        return DateTimeFormatter.ISO_INSTANT.format(Instant.ofEpochMilli(startMillis));
    }

    /**
     * What one read of the changelog identity found. A success is immutable for the process (nexus-hubc0); a
     * failure ({@code error} not null) is answered from until {@link #SCHEMA_RETRY_AFTER_MS} after it returned.
     */
    private record SchemaIdentity(String latestId, long count, String error, long returnedAtMs) {}

    /** How long a failed schema read is answered from before the next one (nexus-lyfv5). */
    private static final long SCHEMA_RETRY_AFTER_MS = 30_000L;

    private final Clock clock;
    private volatile SchemaIdentity schemaIdentity;
    /** The read in flight, or null: one at a time. */
    private final AtomicReference<CompletableFuture<SchemaIdentity>> schemaRead = new AtomicReference<>();

    /** Whether {@code held} is still the answer: a success, or a failure inside its window. */
    private boolean current(SchemaIdentity held) {
        return held != null && (held.error == null || clock.millis() - held.returnedAtMs < SCHEMA_RETRY_AFTER_MS);
    }

    /**
     * The changelog identity: read until one read succeeds, then kept for the life of the process.
     *
     * <p>One request reads at a time. Once a read has returned, no other request waits for the next one: it gets
     * the last failure. So an exhausted or unreachable database holds at most one {@code /version} request for the
     * pool's connection timeout, once per {@link #SCHEMA_RETRY_AFTER_MS} (nexus-hubc0). Before any read has
     * returned there is nothing to answer with, so a request waits for the one in flight, no longer than the
     * connection timeout, and answers with its outcome. A dead pooled connection is not a failure: the read is run
     * again on another (nexus-lyfv5).
     */
    private SchemaIdentity schemaIdentity() {
        SchemaIdentity held = schemaIdentity;
        if (current(held)) {
            return held;
        }
        var mine = new CompletableFuture<SchemaIdentity>();
        var running = schemaRead.compareAndExchange(null, mine);
        if (running != null) {
            return held != null ? held : join(running);
        }
        try {
            held = schemaIdentity;   // a read may have finished between the look and the claim
            SchemaIdentity result = current(held) ? held : readSchemaIdentity();
            schemaIdentity = result;
            mine.complete(result);
            return result;
        } catch (Throwable t) {
            mine.completeExceptionally(t);   // whoever joined must not be left waiting
            throw t;
        } finally {
            schemaRead.set(null);
        }
    }

    /** The outcome of the read in flight, or a failure of this request's own if it outlasts the connection timeout. */
    private SchemaIdentity join(CompletableFuture<SchemaIdentity> running) {
        long boundMs = TenantScope.connectionTimeoutMs(dataSource);
        String error;
        try {
            return running.get(boundMs, TimeUnit.MILLISECONDS);
        } catch (TimeoutException e) {
            error = "the schema read did not finish within " + boundMs + " ms";
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            error = "interrupted while waiting for the schema read";
        } catch (ExecutionException e) {
            error = String.valueOf(e.getCause());
        }
        log.warn("event=version_schema_read_not_joined error={}", error);
        return new SchemaIdentity(null, 0, error, clock.millis());
    }

    private SchemaIdentity readSchemaIdentity() {
        try {
            return LostConnectionRetry.repeatable(dataSource, "version_schema", () -> {
                try (Connection conn = dataSource.getConnection()) {
                    var dsl = DSL.using(conn, SQLDialect.POSTGRES);
                    String latestId = dsl.select(DBCL_ID).from(DATABASECHANGELOG)
                                         .orderBy(DBCL_ORDER_EXECUTED.desc())
                                         .limit(1)
                                         .fetchOne(DBCL_ID);
                    // nexus-jl08t sibling sweep (critic finding, T2 [25635] SIGNIFICANT
                    // (a)): public.databasechangelog carries no uniqueness constraint on
                    // (id, author, filename), and production carries duplicate physical
                    // rows for at least one identity (SchemaMigrator.MigrationOutcome's
                    // javadoc has the confirmed mechanism and the two known identities).
                    // A bare fetchCount(DATABASECHANGELOG) counts physical rows and
                    // over-reports schema_changeset_count by the duplicate count
                    // forever on this cluster; count DISTINCT identities instead, which
                    // is what "how many changesets are applied" actually means.
                    long count = dsl.fetchCount(
                        dsl.selectDistinct(DBCL_ID, DBCL_AUTHOR, DBCL_FILENAME).from(DATABASECHANGELOG));
                    return new SchemaIdentity(latestId, count, null, clock.millis());
                } catch (SQLException e) {
                    throw new DataAccessException(e.getMessage(), e);
                }
            });
        } catch (RuntimeException e) {
            log.warn("event=version_schema_read_failed error={}", e.getMessage());
            String error = e.getMessage() != null ? e.getMessage() : e.getClass().getSimpleName();
            return new SchemaIdentity(null, 0, error, clock.millis());
        }
    }

    /**
     * The memoized count of distinct applied changesets, the value {@code /version} reports as
     * {@code schema_changeset_count}; null when the journal read failed. The tenant export header reports the
     * same value (nexus-csayy.2), from the same memo, so it never opens a second read of the journal.
     */
    public Long schemaChangesetCount() {
        SchemaIdentity schema = schemaIdentity();
        return schema.error == null ? schema.count : null;
    }

    /** The engine's release identity, or its app version on an unstamped build (the export header's engine version). */
    public String engineVersion() {
        return releaseVersion != null ? releaseVersion : appVersion;
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        if (!"GET".equalsIgnoreCase(exchange.getRequestMethod())) {
            HttpUtil.send(exchange, 405, "{\"error\":\"method not allowed\"}");
            return;
        }
        // nexus-hubc0: the schema identity is memoized once read, so after that no
        // /version request waits on the connection pool; before that, see schemaIdentity().
        //
        // This used to open a pooled connection per request. HikariCP's own
        // connectionTimeout is 30s, so under indexing load /version could block
        // far longer than any sane client timeout — and /version is what the
        // client's engine-version handshake and the supervisor's convergence
        // check both call (found while fixing nexus-4yf4u and nexus-7f7gb: an
        // unauthenticated probe endpoint must never contend for the pool).
        //
        // Memoizing is correct rather than merely convenient: Liquibase runs at
        // startup, before this server accepts requests, so databasechangelog is
        // immutable for the process lifetime. A migration means a new process.
        SchemaIdentity schema = schemaIdentity();
        String latestId = schema.latestId;
        long count = schema.count;
        String schemaError = schema.error;

        StringBuilder body = new StringBuilder(192);
        body.append("{\"app_version\":").append(HttpUtil.jsonString(appVersion));
        // RDR-002: the release identity, explicit null on a dev/unstamped build
        // (never silently omitted — the consumer keys its fail-closed pin on it).
        body.append(",\"release_version\":")
            .append(releaseVersion == null ? "null" : HttpUtil.jsonString(releaseVersion));
        // nexus-308ph: OMITTED (not null/empty) when unset — see appendBuildRefField.
        appendBuildRefField(body, buildRef);
        // nexus-nyry9.9 / RDR-203 P2: both flags always present, always true on any
        // engine carrying the corresponding handler.
        appendNxAnswerStepsCapabilityField(body);
        // RDR-232 P3 (nexus-jypmj.3.4): its own flag, true on any engine with the run_summary column.
        appendNxAnswerRunSummaryCapabilityField(body);
        appendNxAnswerRunsBeforeIdCapabilityField(body);
        // RDR-232 s3 (nexus-jypmj.1.13): the traverse scope predicate that runs before the node cut.
        appendCatalogGraphScopeFilterCapabilityField(body);
        // nexus-jypmj.18: depth and best role of every node of a scoped traverse, relay-proof.
        appendCatalogGraphNodeWalkCapabilityField(body);
        // nexus-jypmj.6: the manifest get_many per-document row limit.
        appendCatalogManifestRowLimitCapabilityField(body);
        // nexus-jypmj.5: the out-of-step cost column on the run row.
        appendNxAnswerOutOfStepCostCapabilityField(body);
        // nexus-6pfgb.26: a search row's source_uri and span come from one collection-scoped manifest owner.
        appendSearchRowOwnerSpanCapabilityField(body);
        // nexus-jypmj (RDR-232): the chash_allow restriction on the four vector search routes.
        appendVectorSearchChashAllowCapabilityField(body);
        // nexus-rfvyy.6.5 (RDR-243): the document sensitivity flag, the audited route and the key on the wire.
        appendCatalogSensitivityCapabilityField(body);
        // nexus-rfvyy.7.4 (RDR-243 Phase 2): sensitivity=exclude on every chunk-text route, sensitive on each row.
        appendVectorSensitivityExcludeCapabilityField(body);
        // RDR-243 Phase 3 fix r1 (S5): the fused rerank stage withholds sensitive rows from an off-machine reranker.
        appendRerankSensitiveExclusionCapabilityField(body);
        // nexus-qpt52: route (b) answers every stage-answered key and operator per owning document.
        appendRouteBManifestKeysCapabilityField(body);
        // nexus-u9dc5: route (c), the get routes, answers the same keys per owning document.
        appendRouteCManifestKeysCapabilityField(body);
        // nexus-f3yqd: GET /v1/catalog/sensitive, and GET /v1/catalog/manifest/fillable (the strict bounded count).
        appendCatalogSensitiveListCapabilityField(body);
        appendCatalogManifestFillableCapabilityField(body);
        appendCatalogStubMetadataCapabilityField(body);
        appendChashConformanceConstraintsCapabilityField(body);
        // GH #1611: GET /v1/catalog/manifest/foreign_collection (documents with manifest chunks outside their collection).
        appendCatalogManifestForeignCollectionCapabilityField(body);
        // RDR-229 P1.2: GET /v1/catalog/uri_segment_census (chroma:// and nx-note:// rows grouped by segment and collection).
        appendCatalogUriSegmentCensusCapabilityField(body);
        // RDR-229 P3.1 (review N2): GET /v1/catalog/rdr229_completion_counts (the caller's own completion counts).
        appendCatalogRdr229CompletionCountsCapabilityField(body);
        // RDR-229 P3.5a: POST /v1/catalog/collections/delete takes collection_id (the delete contract agreed with bob, P3.12).
        appendCatalogCollectionDeleteByIdCapabilityField(body);
        // nexus-f3yqd (R2): POST /v1/catalog/manifest/fill, the engine-side fill job.
        appendCatalogManifestFillJobCapabilityField(body);
        // nexus-f3yqd: GET /v1/catalog/index-run/census and GET /v1/catalog/owners/next_seq_drift (the doctor's bounded reads).
        appendCatalogIndexRunCensusCapabilityField(body);
        appendCatalogNextSeqDriftReadCapabilityField(body);
        // nexus-uwggq.1.5: GET /v1/catalog/docs/by-scheme (documents by the scheme urlparse reads in source_uri, case-insensitively).
        appendCatalogDocsBySchemeCapabilityField(body);
        // nexus-uwggq.2.3: GET /v1/catalog/docs/by-author (documents by a case-insensitive author contains match).
        appendCatalogDocsByAuthorCapabilityField(body);
        // nexus-uwggq.2.4: GET /v1/catalog/docs/by-meta (documents by their own metadata: text equality, defaults, integer lower bound).
        appendCatalogDocsByMetaCapabilityField(body);
        // RDR-254: POST /v1/catalog/documents/move and /owners/move (identity when a path moves).
        appendCatalogMoveCapabilityField(body);
        // nexus-uwggq.2.5: GET /v1/catalog/sensitive/locators (the sensitive and aliased-sensitive locators operator dispatch reads).
        appendCatalogSensitiveLocatorsCapabilityField(body);
        // nexus-f3yqd (0.1.190): POST /v1/admin/validate-constraints, the user-started VALIDATE CONSTRAINT job.
        appendChashConstraintsValidateJobCapabilityField(body);
        // nexus-csayy.2 (RDR-248): the tenant export session routes and their format version.
        appendTenantExportCapabilityField(body);
        appendTenantImportCapabilityField(body);
        // nexus-7fku2.1.4 (RDR-134 Step 4): topic_route on POST /v1/vectors/search-per-collection.
        appendVectorTopicRouteCapabilityField(body);
        appendIdentitySelfSeatCapabilityField(body);
        // RDR-268 Step 3 (nexus-c6t9v.1.8): POST /v1/tuples/mailbox_peek.
        appendMailboxPeekCapabilityField(body);
        // nexus-gpuil: a kind=ack row with via=wake counts as seen, not taken; an ack counts only from its own episode.
        appendCiWakeAckCapabilityField(body);
        // nexus-p2m1x.9 (RDR-229 P2.4): match=exact on POST /v1/taxonomy/assignments/prune_projection.
        appendTaxonomyPruneExactCapabilityField(body);
        // nexus-904y8: uptime (predicate) + start instant (correlation).
        appendProcessUptimeFields(body, processStartMillis, System.currentTimeMillis());
        if (embedderRouter != null) {
            body.append(",\"embedding_mode\":")
                .append(HttpUtil.jsonString(embedderRouter.modeName()))
                .append(",\"embedding_models\":[");
            var models = embedderRouter.availableModels();
            for (int i = 0; i < models.size(); i++) {
                if (i > 0) body.append(',');
                body.append(HttpUtil.jsonString(models.get(i)));
            }
            body.append(']');
        } else {
            body.append(",\"embedding_mode\":\"unknown\"");
        }
        // RDR-210 Phase 2 Step 4 (bead nexus-un7vj), [additive]: profile, reranker, degraded-boot description.
        Supplier<EmbedPosture> postureSource = embedPosture;
        EmbedPosture posture = postureSource != null ? postureSource.get() : null;
        if (posture != null) {
            posture.appendFields(body);
        }
        if (schemaError == null) {
            body.append(",\"schema_latest_id\":")
                .append(latestId == null ? "null" : HttpUtil.jsonString(latestId))
                .append(",\"schema_changeset_count\":").append(count);
        } else {
            body.append(",\"schema_latest_id\":null")
                .append(",\"schema_changeset_count\":null")
                .append(",\"schema_error\":").append(HttpUtil.jsonString(schemaError));
        }
        body.append('}');
        HttpUtil.send(exchange, 200, body.toString());
    }
}
