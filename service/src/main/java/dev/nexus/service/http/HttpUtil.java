package dev.nexus.service.http;

import com.sun.net.httpserver.HttpExchange;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;

/**
 * Minimal HTTP response helpers. No framework dependency.
 */
public final class HttpUtil {

    private HttpUtil() {}

    /**
     * Smallest response body, in bytes, the engine compresses (nexus-tjyzn). Below it gzip's 18-byte framing
     * and the CPU cost buy nothing; a search response with a few rows is already past it.
     */
    static final int GZIP_MIN_BYTES = 1024;

    /**
     * True when the request's {@code Accept-Encoding} accepts {@code gzip}: an explicit {@code gzip} entry
     * decides (so {@code gzip;q=0, *} refuses, RFC 9110 12.5.3), else a {@code *} entry with a non-zero quality.
     */
    static boolean acceptsGzip(HttpExchange exchange) {
        var values = exchange.getRequestHeaders().get("Accept-Encoding");
        if (values == null) return false;
        Boolean explicit = null;
        boolean wildcard = false;
        for (String line : values) {
            for (String part : line.split(",")) {
                String[] token = part.trim().split(";", 2);
                String coding = token[0].trim();
                boolean isGzip = coding.equalsIgnoreCase("gzip");
                if (!isGzip && !coding.equals("*")) continue;
                boolean accepted = qualityIsPositive(token.length > 1 ? token[1] : "");
                if (isGzip) {
                    explicit = accepted;
                } else {
                    wildcard = accepted;
                }
            }
        }
        return explicit != null ? explicit : wildcard;
    }

    /** A coding's parameter list is acceptable unless it carries a {@code q} that is zero or unparseable. */
    private static boolean qualityIsPositive(String params) {
        String q = params.trim().toLowerCase(java.util.Locale.ROOT);
        if (!q.startsWith("q=")) return true;
        try {
            return Double.parseDouble(q.substring(2).trim()) > 0.0;
        } catch (NumberFormatException e) {
            return false;
        }
    }

    private static final org.slf4j.Logger log = org.slf4j.LoggerFactory.getLogger(HttpUtil.class);

    /** The compression step, behind a seam so a test can make it fail. */
    @FunctionalInterface
    interface Gzipper {
        byte[] gzip(byte[] bytes) throws IOException;
    }

    private static volatile Gzipper gzipper = HttpUtil::gzip;
    private static final java.util.concurrent.atomic.AtomicBoolean GZIP_FAILURE_LOGGED =
        new java.util.concurrent.atomic.AtomicBoolean();

    /** Test seam: replace the compression step; {@code null} restores the real one. */
    static void setGzipperForTests(Gzipper g) {
        gzipper = g == null ? HttpUtil::gzip : g;
        GZIP_FAILURE_LOGGED.set(false);
    }

    private static byte[] gzip(byte[] bytes) throws IOException {
        var out = new java.io.ByteArrayOutputStream(bytes.length / 3 + 64);
        try (var gz = new java.util.zip.GZIPOutputStream(out)) {
            gz.write(bytes);
        }
        return out.toByteArray();
    }

    /**
     * Send a JSON response. When the client sent {@code Accept-Encoding: gzip} and the body is at least
     * {@link #GZIP_MIN_BYTES}, the body is gzip-compressed with {@code Content-Encoding: gzip} and
     * {@code Vary: Accept-Encoding} (nexus-tjyzn: a search response carrying vectors is hundreds of KB of
     * decimal digits that compress about 2.7 to 1, and over a long-RTT path that is whole round trips of
     * transfer). A client that does not ask gets the identity body, byte for byte as before. The compressed
     * length is known before the headers go, so {@code Content-Length} is exact and nothing is chunked.
     */
    /**
     * How much unread request body {@link #send} takes off the connection before answering: the JDK
     * server's own drain amount ({@code sun.net.httpserver.drainAmount}, 64 KiB).
     */
    static final long UNREAD_BODY_DRAIN_CAP_BYTES = 64L * 1024;

    /**
     * A handler that answers before reading the request body (a retired route's 410, an unknown path's
     * 404, a refusal made on the headers) leaves that body on the connection. The JDK server takes up to
     * its drain amount when the exchange ends and silently CLOSES the connection if more remains, with
     * no {@code Connection: close} on the response already sent; a keep-alive client then sends its
     * next request into a closed socket. Take the same amount here, before the headers go, and when
     * more remains say so, so the client opens a new connection instead (found reading nexus-632u4;
     * not shown to be that bead's cause).
     */
    private static void settleUnreadRequestBody(HttpExchange exchange) {
        try {
            java.io.InputStream in = exchange.getRequestBody();
            byte[] buf = new byte[8192];
            long left = UNREAD_BODY_DRAIN_CAP_BYTES;
            while (left > 0) {
                int n = in.read(buf, 0, (int) Math.min(buf.length, left));
                if (n < 0) return;
                left -= n;
            }
            if (in.read() >= 0) {
                exchange.getResponseHeaders().set("Connection", "close");
            }
        } catch (IOException e) {
            // The handler already closed the stream, or the client went away: nothing left to settle.
        }
    }

    /**
     * The before-send hooks of exchanges whose handler asked for one, keyed by the exchange object. The JDK
     * server's {@code HttpExchange.setAttribute} is NOT per exchange: it writes the {@code HttpContext}'s shared
     * attribute map, and one context serves every {@code /v1/vectors} request, so an attribute would let one
     * request's hook fire on another's response (and two failing sweeps overwrite each other's). This map is
     * keyed by exchange identity instead: {@code ExchangeImpl} and {@code HttpExchangeImpl} define no
     * {@code equals} or {@code hashCode}, so a {@link ConcurrentHashMap} here compares by identity.
     *
     * <p>Chosen over a {@code ThreadLocal} because it does not depend on the request staying on one thread, and a
     * stale entry cannot reach a later request that reuses a pooled thread. An entry is removed when {@link #send}
     * fires it, and {@link #discardBeforeSend} removes any left over when the handler returns.
     */
    private static final java.util.concurrent.ConcurrentHashMap<HttpExchange, java.util.function.IntConsumer>
        BEFORE_SEND = new java.util.concurrent.ConcurrentHashMap<>();

    /**
     * Arm {@code hook} for {@code exchange}: {@link #send} runs it once, with the status it is about to write, before
     * it writes anything. A keyed sweep (RDR-222 Phase 1) arms it on failure so its ledger row records the status
     * the handler's exception ladder really sent, not a second copy of the ladder that could drift from it. Every
     * response of {@code VectorHandler}'s ladder goes through {@code send}. The caller must be the handler of
     * {@code exchange} and the handler must call {@link #discardBeforeSend} in a {@code finally}.
     */
    static void armBeforeSend(HttpExchange exchange, java.util.function.IntConsumer hook) {
        BEFORE_SEND.put(exchange, hook);
    }

    /** Drop any hook still armed for {@code exchange}: the handler returned without sending one. */
    static void discardBeforeSend(HttpExchange exchange) {
        BEFORE_SEND.remove(exchange);
    }

    private static volatile java.util.function.Consumer<HttpExchange> sendObserverForTests;

    /**
     * Test-only seam (nexus-yye8l.5 round 2): called with the exchange at the very top of {@link #send}, before
     * the before-send hook is looked up, so a test can hold one request there while another one sends. Default
     * {@code null}; never set by production code.
     */
    public static void setSendObserverForTests(java.util.function.Consumer<HttpExchange> observer) {
        sendObserverForTests = observer;
    }

    public static void send(HttpExchange exchange, int status, String body) throws IOException {
        var observer = sendObserverForTests;
        if (observer != null) observer.accept(exchange);
        if (!BEFORE_SEND.isEmpty()) {
            var beforeSend = BEFORE_SEND.remove(exchange);
            if (beforeSend != null) beforeSend.accept(status);
        }
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        if (bytes.length >= GZIP_MIN_BYTES) {
            // The body of an eligible response depends on the request's Accept-Encoding, so a cache must key on it.
            exchange.getResponseHeaders().add("Vary", "Accept-Encoding");
            if (acceptsGzip(exchange)) {
                byte[] packed = null;
                try {
                    packed = gzipper.gzip(bytes);
                } catch (IOException | LinkageError e) {
                    // Compression is an optimisation. If it cannot run (an I/O failure in the stream, or in a
                    // native image a java.util.zip class or native method that did not link), the client gets
                    // the identity body, which every client accepts, instead of a failed request.
                    if (GZIP_FAILURE_LOGGED.compareAndSet(false, true)) {
                        log.warn("event=gzip_response_unavailable error=\"{}\" falling_back=identity", String.valueOf(e));
                    }
                }
                if (packed != null && packed.length < bytes.length) {
                    bytes = packed;
                    exchange.getResponseHeaders().set("Content-Encoding", "gzip");
                }
            }
        }
        settleUnreadRequestBody(exchange);
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream os = exchange.getResponseBody()) {
            os.write(bytes);
        }
    }

    /** Response header on a request-deadline 503: {@code refused} or {@code aborted}
     *  (nexus-qajw7). Additive: a client that does not read it keeps its old retries. */
    public static final String DEADLINE_OUTCOME_HEADER = "X-Nexus-Deadline-Outcome";

    /**
     * The one wire shape for a {@link dev.nexus.service.vectors.RequestDeadlineExceededException}
     * on every route that embeds (nexus-8hdg9, nexus-qajw7): 503, inside the client's gateway
     * retry codes, with {@code Retry-After}, and the outcome as a header and a body field so
     * the client widens its retries for a refusal (nothing embedded) and not for an abort
     * (embedded work discarded). Shared so the vector and catalog handlers cannot drift.
     */
    public static void sendRequestDeadlineExceeded(
            HttpExchange exchange, dev.nexus.service.vectors.RequestDeadlineExceededException e)
            throws IOException {
        String outcome = e.outcome().wire();
        exchange.getResponseHeaders().set("Retry-After", Long.toString(e.retryAfterSeconds()));
        exchange.getResponseHeaders().set(DEADLINE_OUTCOME_HEADER, outcome);
        send(exchange, 503, "{\"error\":" + jsonString(e.getMessage())
                + ",\"retry_after_seconds\":" + e.retryAfterSeconds()
                + ",\"deadline_outcome\":" + jsonString(outcome) + "}");
    }

    /**
     * Minimal JSON string escaping (backslash, double-quote, control chars).
     * For structured responses use Jackson; this is for error detail strings only.
     */
    public static String jsonString(String value) {
        if (value == null) return "null";
        var sb = new StringBuilder("\"");
        for (char c : value.toCharArray()) {
            switch (c) {
                case '"'  -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                default   -> {
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
                }
            }
        }
        sb.append('"');
        return sb.toString();
    }

    /**
     * Walk the cause chain for a {@link SQLException} whose SQLSTATE is class 23
     * (integrity-constraint violation: 23502 not-null, 23503 foreign-key, 23505
     * unique, 23514 check). Returns the offending SQLSTATE string, or {@code null}
     * if no class-23 cause exists.
     *
     * <p>Extracted from {@code AspectHandler} (RDR-172 P3.1, nexus-gfl3y) to a
     * shared home so sibling handlers with a client-supplied id hitting a DB
     * constraint (RDR-172 follow-up, nexus-7e057) map it to a typed 409 AHEAD of
     * the generic 500, instead of duplicating the walk per handler.
     *
     * <p>jOOQ wraps the driver exception in a {@code DataAccessException}, so the
     * constraint violation is a cause of the thrown runtime exception, not the
     * top-level throwable — hence the chain walk. The walk is depth-bounded to
     * tolerate a malformed (self- or mutually-referential) cause chain.
     *
     * <p>Walks the {@link Throwable#getCause()} chain only — correct for the
     * PostgreSQL JDBC driver, which wraps via {@code initCause()}. It does NOT
     * traverse {@link SQLException#getNextException()} (used by some other
     * drivers for chained violations); generalise here if a non-PG driver is
     * ever introduced.
     */
    public static String sqlState23(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLException se) {
                String state = se.getSQLState();
                if (state != null && state.startsWith("23")) {
                    return state;
                }
            }
        }
        return null;
    }

    /**
     * Walk the cause chain for a {@link SQLException} whose SQLSTATE is class 22
     * (data exception — e.g. {@code 22021 character_not_in_repertoire}, the
     * NUL byte Postgres {@code text}/{@code jsonb} cannot store; {@code 22P05
     * untranslatable_character}; and siblings). Returns the offending SQLSTATE
     * string, or {@code null} if no class-22 cause exists.
     *
     * <p>Bead nexus-dmrkm, split out of nexus-yvzhz (the PDF-with-NUL-bytes
     * page_text 500). Class-wide (matches the whole {@code 22*} family), not a
     * {@code 22021}-only allowlist — mirrors {@link #sqlState23}'s class-wide
     * class-23 match rather than enumerating individual codes: the same
     * "caller-supplied data the database legitimately refuses is a 4xx, not a
     * 500" reasoning applies uniformly across class 22, not only to the NUL
     * case that happened to surface it first. Walks {@link Throwable#getCause()}
     * only, depth-bounded, same shape as {@link #sqlState23}.
     */
    public static String sqlStateDataException(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLException se) {
                String state = se.getSQLState();
                if (state != null && state.startsWith("22")) {
                    return state;
                }
            }
        }
        return null;
    }

    /**
     * Walk the cause chain for a {@link SQLTransientConnectionException} — HikariCP's
     * "Connection is not available, request timed out" signal, thrown from
     * {@code dataSource.getConnection()} when every pooled connection is checked out
     * (or blocked waiting on a DB-side lock) longer than {@code connectionTimeout}.
     *
     * <p>Bead nexus-h8rf6.2: this condition is RETRYABLE (the pool recovers as soon as
     * a connection frees up) and distinct from a genuine server fault — it deserves a
     * typed 503, not the opaque 500 catch-all, so callers on the client retry ladder
     * back off and retry instead of treating it as a hard failure. {@code TenantScope}
     * wraps the driver exception in a {@code RuntimeException}, so the transient
     * exception is a cause of the thrown exception, not the top-level throwable —
     * hence the chain walk (mirrors {@link #sqlState23}).
     *
     * @return true if a {@link SQLTransientConnectionException} appears anywhere in
     *         {@code t}'s cause chain
     */
    public static boolean isPoolExhausted(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLTransientConnectionException) {
                return true;
            }
        }
        return false;
    }

    /**
     * Terminal typed-DB-error mapper for handler catch-alls (wave review, Java-tree
     * audit High-2): pool exhaustion → retryable 503 (a local ONNX admission timeout gets its own event and body, GH #1716); class-23 integrity violation →
     * typed 409. Returns {@code true} when a typed response was sent; the caller's
     * catch block falls through to its own opaque-500 branch on {@code false}.
     *
     * <p>Exists so every handler shares ONE mapping instead of copy-pasting the
     * {@code isPoolExhausted}/{@code sqlState23} ladder — pre-fix only 2 of 15
     * handlers mapped pool exhaustion and 4 of 15 mapped class-23, so which typed
     * error a client saw depended on which handler it happened to hit. Client body
     * is a fixed message (+ sqlstate for 409); the raw driver message goes to the
     * server log only, never to the client.
     *
     * <p><b>The {@code reason} vocabulary (nexus-bgvnx).</b> {@code reason} is the
     * discriminator for a typed 4xx body: a stable, machine-readable, lower_snake
     * string a client decides on INSTEAD of matching the prose in {@code error}. The
     * prose may be reworded; a {@code reason} value, once shipped, never changes
     * meaning and is never reused. A body with no {@code reason} is either an older
     * engine or a typed body that has not needed one. Current values:
     * <ul>
     *   <li>{@code unregistered_collection} (422): a request named a
     *       {@code (tenant, collection)} with no catalog row
     *       ({@link #UNREGISTERED_COLLECTION_REASON}); the body also carries
     *       {@code tenant}, {@code collection} and {@code remedy}.</li>
     *   <li>{@code ownerless_chunk_write} (422): {@code upsert-chunks}
     *       was asked to write a chash with no live manifest row in the collection
     *       ({@link #OWNERLESS_CHUNK_WRITE_REASON}, RDR-223 Phase 3 Step 2); the body also
     *       carries {@code unowned_count}, {@code requested_count} and {@code unowned_chashes}
     *       (a sample), and {@code error} names the combined write routes that replace it.</li>
     *   <li>{@code chunk_metadata_key_refused} (422): a chunk write ({@code upsert-chunks}, {@code update-metadata}, or the
     *       combined {@code manifest/append}, {@code append_many}, {@code write_many}) carried chunk metadata naming a key outside
     *       the CHUNK set, for a collection outside the bypass prefixes, with the engine in {@code enforce} mode
     *       ({@link #CHUNK_METADATA_KEY_REFUSED_REASON}, RDR-236 Phase 4 Step 2c, {@code NX_CHUNK_KEY_CHECK_MODE}). Nothing was
     *       written, embedded or recorded. The body also carries {@code route}, {@code collection}, {@code collection_id} (the id
     *       the request named, else null), {@code refused} (an array of {@code {key, class, home}}, {@code class} one of
     *       DOCUMENT, POSITION, LEGACY, UNKNOWN and {@code home} one of catalog, manifest, retired, none), {@code refused_chunks}
     *       and {@code requested_count}; {@code error} stands on its own (an older client shows only it): each key's home, the
     *       client version the request carried, the upgrade to {@link #CHUNK_KEY_CLIENT_MIN_VERSION} or later, and that
     *       retrying will not help. Not retryable: the same keys are refused again.</li>
     *   <li>{@code collection_model_mismatch} (409): a re-home ({@code POST /v1/chash/rename_collection},
     *       {@code POST /v1/catalog/collections/rehome}) would file chunks of one embedding model under a
     *       collection of another ({@link #COLLECTION_MODEL_MISMATCH_REASON}, RDR-225); the body also
     *       carries {@code source_collection}, {@code source_model}, {@code target_collection} and
     *       {@code target_model}. Not retryable: a move between models is a cross-model migration.
     *       Also {@code POST /v1/catalog/collections/rename} (nexus-ucagi) when the request's optional
     *       {@code embedding_model} (the token the client read off the new name) differs from the source
     *       row's: {@code target_collection} is then the new name and {@code target_model} the token.</li>
     *   <li>{@code rename_refused} (409): a collection rename (the catalog's, or a per-store {@code rename_collection} route)
     *       while gate 3 holds and the one-row rename cannot run yet, RDR-229 P3.5a ({@link #RENAME_REFUSED_REASON}). The body
     *       carries {@code missing}: {@code name_key_drop_move} while the name-key drop move has no {@code completed_at},
     *       {@code p35b_list_missing} when this build ships no P3.5b changeset list, {@code readiness_unreadable} when what the rename waits for cannot
     *       be read, {@code p35c_readers_absent} while this engine's readers still select by name,
     *       else {@code restart} (a P3.5b changeset has not applied), {@code latch_row_missing} when the readiness says the
     *       move is complete but the install has no gate 3 latch row (an inconsistency, as after a partial restore), or
     *       {@code gate3_latch} when there is no latch row yet (the name path is retired: no rename runs before the latch). Nothing was renamed. The collection routes also answer
     *       404 {@code unknown_collection_id} ({@link #UNKNOWN_COLLECTION_ID_REASON}, naming {@code collection_id}) for an id
     *       no row has, and 409 {@code collection_superseded} for the id of a retired row (the body also carries {@code collection_id}
     *       and, when a live row bears the successor's label, {@code successor_collection_id}), and 500
     *       {@code collection_id_mismatch} ({@link #COLLECTION_ID_MISMATCH_REASON}) for a registry row of another id, all from
     *       {@code CollectionSelectorFilter}; the delete answers 409
     *       {@code collection_label_ambiguous} ({@link #COLLECTION_LABEL_AMBIGUOUS_REASON}, listing {@code collection_ids}).</li>
     *   <li>{@code rename_busy} (503, with {@code Retry-After} and {@code retry_after_seconds}): a catalog rename or a collection
     *       supersede could not lock its registry row within 10 s because writers still held it ({@link #RENAME_BUSY_REASON},
     *       RDR-229 P3.5a), or a gc route's read of the registry row was held by such a verb past the route's statement bound
     *       (25 s unless the route sets its own; {@code GcCollectionReads}; quarantine-restore answers
     *       {@code quarantine_restore_busy} instead), or a write that follows a rename gave up after the
     *       collection was renamed repeatedly while it waited ({@code RenameFollow}). Nothing was changed; retry.</li>
     *   <li>{@code rename_path_mismatch} (409): a catalog rename reached the one-row regime with no one-row rename to run
     *       ({@link #RENAME_PATH_MISMATCH_REASON}, RDR-229 P3.5a). Nothing was renamed.</li>
     *   <li>{@code rename_not_in_registry} (409): a per-store rename in the one-row regime, where it is a no-op because the
     *       registry rename moved the label, found the registry did not ({@link #RENAME_NOT_IN_REGISTRY_REASON}): the new label
     *       is not a live row, or the old one still is. Nothing was changed.</li>
     *   <li>{@code label_reserved} (409): a label a collection was renamed away from, which stays reserved until P4.1 drops the name columns
     *       ({@link #LABEL_RESERVED_REASON}, RDR-229 P3.7); the body carries {@code label}. Nothing was written.</li>
     *   <li>{@code label_held_by_retired_content} (409): a registration of a label that a retired collection still holding content bears
     *       ({@link #LABEL_HELD_BY_RETIRED_CONTENT_REASON}, RDR-229 P4.1 step 5); the body carries {@code label} and {@code retired_collection_ids}. Nothing was written.</li>
     *   <li>{@code restore_origin_unregistered} (409): a restore ({@code restore-rereferenced}, bounded or not, or {@code quarantine-restore}) from
     *       gate 3 named quarantined chunks tagged with the origin's label whose {@code origin_collection_id} is the JSON null marker, an origin
     *       that had no registry row when they were quarantined ({@link #RESTORE_ORIGIN_UNREGISTERED_REASON}, RDR-229 P3.7); the body carries
     *       {@code label} and {@code rows} (how many). The whole call is refused before anything moves; the chunks stay quarantined.</li>
     *   <li>{@code collection_superseded} (409): a chunk write (upsert-chunks, or the combined
     *       write_many / append / append_many) named a collection whose row carries {@code superseded_by}
     *       ({@link #COLLECTION_SUPERSEDED_REASON}, nexus-mp8ys). {@code error} carries the same value; the body
     *       also carries {@code collection}, {@code superseded_by} (the successor) and {@code message}. NOT a
     *       "not registered" 422 on purpose: a client retries that one by re-registering, which revives the
     *       retired name. Not retryable; only an explicit registration revives the name.</li>
     *   <li>{@code retired_no_successor} (409): a request named a retired collection whose successor was deleted, so it names none
     *       ({@link #RETIRED_NO_SUCCESSOR_REASON}, RDR-229 R7). {@code error} stays {@code collection_superseded}; the body carries
     *       {@code collection}, {@code collection_id} and {@code message}, never {@code superseded_by} or {@code successor_collection_id}.
     *       Not retryable.</li>
     *   <li>{@code unregistered_embedding_model} (422): a chunk or centroid write named a collection whose
     *       embedding model is registered in no {@code nexus.embedding_models} row and has no partition
     *       ({@link #UNREGISTERED_EMBEDDING_MODEL_REASON}, RDR-225); the body carries {@code model}.</li>
     *   <li>{@code model_partition_missing} (500): the model is registered but its changeset never created
     *       the partition ({@link #MODEL_PARTITION_MISSING_REASON}, RDR-225); an engine or deploy defect,
     *       not a caller error. The body carries {@code model} and the remedy.</li>
     *   <li>{@code tenant_partition_missing} (500): PostgreSQL found no partition for the row (SQLSTATE
     *       23514, "no partition of relation ... found for row"): a tenant's leaf was dropped or the
     *       {@code service_tokens} trigger was disabled ({@link #TENANT_PARTITION_MISSING_REASON}, RDR-225).
     *       An engine invariant, so a 500 and not the 409 a CHECK violation gets; the body names the
     *       tenant and the model when the server's detail carries them.</li>
     *   <li>{@code tenant_creation_busy} (503): a token insert waited on a lock, ran past its statement
     *       bound or lost a deadlock on every attempt (a tenant's first token also creates its partitions
     *       and is the usual cause), past the bound {@code TokenStore} gives it
     *       ({@link #TENANT_CREATION_BUSY_REASON}, RDR-225). Nothing was issued; retryable, the body
     *       carries {@code retry_after_seconds}.</li>
     *   <li>{@code quarantine_restore_busy} (503): {@code POST /gc/quarantine-restore} could not take the
     *       collection's sweep gate (or an owning document's index-run lock) inside its 2 s bound, or ran past
     *       its statement bound, or was the victim of a deadlock ({@link #QUARANTINE_RESTORE_BUSY_REASON}); the
     *       statement that tripped rolled back, and each quarantine sibling is its own transaction, so the body
     *       carries {@code retry_after_seconds}, {@code nothing_moved} (false when an earlier sibling had already
     *       committed), {@code audit_ids} and {@code moved_chashes} (what those earlier siblings committed).
     *       Retryable.</li>
     *   <li>{@code quarantine_sibling_not_quarantine} (409): a SQL quarantine mover refused a non-quarantine row bearing the sibling's name, or (pre-drop) chunks of another collection that still carry it ({@link QuarantineSiblingRefusalBody#REASON}).</li>
     *   <li>The tenant export routes ({@code /v1/tenant/export}, nexus-csayy.2, RDR-248) answer their own typed
     *       bodies from {@code TenantExportHandler}, whose class javadoc is the contract: {@code
     *       export_scope_forbidden} (403), {@code no_such_session} (404), {@code unknown_table} and {@code
     *       malformed_after} (400), {@code export_session_exists} and {@code page_in_flight} (409, the
     *       latter with {@code Retry-After}), {@code
     *       session_closed} (410), {@code export_capacity_full} (503, with {@code retry_after_seconds}) and
     *       {@code export_page_busy} (503, with {@code Retry-After}: a lock bound, or an earlier page read of the session still ending) and {@code export_page_over_budget} (503, no {@code Retry-After}: the page's database time budget, or the page wall, whose value {@code page_budget_ms} then carries). The client's copy of these values lands with the client half of
     *       RDR-248 (nexus-csayy.3).</li>
     * </ul>
     * The typed 409 bodies predate the rule and discriminate on {@code status}
     * ({@code conflict_running}, {@code stale_run}) or on {@code constraint}; those
     * are grandfathered and are not renamed, since released clients read them. A NEW
     * typed 4xx body adds a {@code reason} value here in the same change, and the
     * client's copy of the vocabulary ({@code nexus.db.engine_reasons}) with it.
     *
     * @param exchange the exchange to respond on
     * @param e        the caught exception (cause chain is walked)
     * @param log      the HANDLER's logger, so log events keep their per-handler source
     * @param event    handler event prefix (e.g. {@code "memory_handler"})
     * @param context  preformatted log context (e.g. {@code "op=/put tenant=t1"})
     * @return true if a typed 503/409 was sent; false if the caller must 500
     */
    public static boolean sendTypedDbError(HttpExchange exchange, Throwable e,
                                           org.slf4j.Logger log, String event,
                                           String context) throws IOException {
        if (isPoolExhausted(e)) {
            if (OnnxAdmissionReply.sendIfOnnxTimeout(exchange, e, log, event, context)) return true;
            // Bead nexus-h8rf6.2: HikariCP pool exhaustion is retryable; a typed 503 lets the client's retry ladder back off.
            log.warn("event={}_pool_exhausted {} error={}", event, context, e.getMessage());
            send(exchange, 503, "{\"error\":\"database connection pool exhausted, retry\"}");
            return true;
        }
        // nexus-0ehwe arbiter class: a DELIBERATE refusal to give one identity to two
        // addresses. Mapped ahead of the generic class-23 branch because it is raised by
        // the repository BEFORE the statement runs, so it carries no SQLSTATE — but it
        // is the same 409 story with a diagnosable body (which key, what already holds
        // it, what was refused) instead of a bare "integrity constraint violation".
        var conflict = identityConflict(e);
        if (conflict != null) {
            log.warn("event={}_identity_conflict {} constraint={} identity={} existing={} attempted={}",
                event, context, conflict.constraint(), conflict.identity(),
                conflict.existingAddress(), conflict.attemptedAddress());
            send(exchange, 409,
                "{\"error\":" + jsonString(conflict.getMessage())
                + ",\"constraint\":" + jsonString(conflict.constraint())
                + ",\"identity\":" + jsonString(conflict.identity())
                + ",\"existing\":" + jsonString(conflict.existingAddress())
                + ",\"attempted\":" + jsonString(conflict.attemptedAddress())
                + "}");
            return true;
        }
        // nexus-lcmbp: a create() retry against a 'running' row with a fresh heartbeat
        // is a business-logic refusal (no SQLSTATE — the repository throws before any
        // statement conflicts), mapped ahead of the generic class-23 branch for the
        // same reason as the identity-conflict branch above: a diagnosable typed body
        // instead of falling through to an opaque 500, and — the defect this exists to
        // close — never a 200 "skip" the caller can mistake for success.
        //
        // nexus-lcmbp fix-list #5: the "remedy" literal below must stay TEXTUALLY
        // IDENTICAL to PipelineConflictException's message tail — the client
        // (HttpPipelineDB.create_pipeline / PipelineConflictRunning) dedups by
        // checking `remedy in error` before appending it to the exception message; a
        // drift here makes the user-facing text double up the remedy.
        var pipelineConflict = pipelineConflict(e);
        if (pipelineConflict != null) {
            log.warn("event={}_pipeline_conflict {} content_hash={} heartbeat_age_s={} "
                    + "stale_threshold_s={}",
                event, context, pipelineConflict.contentHash(),
                pipelineConflict.heartbeatAgeSeconds(), pipelineConflict.staleThresholdSeconds());
            send(exchange, 409,
                "{\"error\":" + jsonString(pipelineConflict.getMessage())
                + ",\"status\":\"conflict_running\""
                + ",\"content_hash\":" + jsonString(pipelineConflict.contentHash())
                + ",\"started_at\":" + jsonString(pipelineConflict.startedAt().toString())
                + ",\"heartbeat_age_seconds\":" + pipelineConflict.heartbeatAgeSeconds()
                + ",\"stale_threshold_seconds\":" + pipelineConflict.staleThresholdSeconds()
                + ",\"remedy\":\"wait for the resume window (retry after the heartbeat "
                + "exceeds the stale threshold) or inspect the pipeline row via "
                + "GET /v1/pipeline/state (engine route; requires service auth)\""
                + "}");
            return true;
        }
        // nexus-8vu8p: a pipeline write carried a run_epoch the row no longer has
        // (a newer resume took the run over). Same business-logic-refusal shape as
        // pipelineConflict above; the "remedy" literal is PipelineStaleRunException
        // .REMEDY itself, so the two cannot drift.
        var staleRun = staleRun(e);
        if (staleRun != null) {
            log.warn("event={}_pipeline_stale_run {} pipeline_id={} run_epoch={} current_epoch={}",
                event, context, staleRun.pipelineId(), staleRun.runEpoch(), staleRun.currentEpoch());
            send(exchange, 409,
                "{\"error\":" + jsonString(staleRun.getMessage())
                + ",\"status\":\"stale_run\""
                + ",\"pipeline_id\":" + staleRun.pipelineId()
                + ",\"content_hash\":" + jsonString(staleRun.contentHash())
                + ",\"run_epoch\":" + staleRun.runEpoch()
                + ",\"current_epoch\":" + staleRun.currentEpoch()
                + ",\"remedy\":" + jsonString(dev.nexus.service.db.PipelineStaleRunException.REMEDY)
                + "}");
            return true;
        }
        // RDR-204 Phase 1 (bead nexus-ft04v.7): the seven stub-insert paths that used
        // to auto-create a blank-attribute catalog_collections row on first write are
        // retired. CollectionRegistry.requireRegistered throws this INSTEAD of writing
        // one, from inside the repository's TenantScope.withTenant lambda before any
        // mutating statement runs — same business-logic-refusal shape as identityConflict
        // and pipelineConflict above, no SQLSTATE, mapped ahead of the generic class-23
        // branch. 422 (not 409): this is a well-formed request that cannot be processed
        // because a precondition — registration — is unmet, the same story as the
        // profile-mismatch 422 (Technical Design step 2), not a genuine conflict.
        var unregisteredCollection = unregisteredCollection(e);
        if (unregisteredCollection != null) {
            log.warn("event={}_unregistered_collection {} tenant={} collection={}",
                event, context, unregisteredCollection.tenant(), unregisteredCollection.collection());
            // nexus-bgvnx: "reason" is the stable, machine-readable key. A client that
            // needs to recognise this refusal (the write path's register-and-retry, the
            // read tools' "does not exist" rewrite) keys on it instead of the prose in
            // "error". The prose STAYS, unchanged: a client that predates "reason"
            // still matches "is not registered" in it.
            send(exchange, 422,
                "{\"error\":" + jsonString(unregisteredCollection.getMessage())
                + ",\"reason\":\"" + UNREGISTERED_COLLECTION_REASON + "\""
                + ",\"tenant\":" + jsonString(unregisteredCollection.tenant())
                + ",\"collection\":" + jsonString(unregisteredCollection.collection())
                + ",\"remedy\":\"register the collection first via "
                + "POST /v1/catalog/collections/upsert\""
                + "}");
            return true;
        }
        // nexus-4a8pn taxonomy-017: the doc_count posture tripwire (RAISE EXCEPTION
        // inside topics_doc_count_recount_ins/_del, SQLSTATE P0001, fired when the
        // calling session's nexus.tenant GUC does not cover the tenant_id(s) a
        // topic_assignments INSERT/DELETE just touched) is a caller-diagnosable
        // posture refusal, not a server fault -- typed 409 ahead of the generic
        // class-23 branch below (P0001 is not class 23 anyway, but grouped here
        // with the other business-refusal branches) so the remedy text already
        // embedded in the PG message reaches the CLIENT, not only the server log.
        // Narrowly scoped to this one message prefix: every OTHER P0001 (any other
        // plpgsql RAISE EXCEPTION anywhere else in this codebase) keeps the
        // generic-500 policy unchanged.
        String tripwireDetail = docCountPostureTripwireMessage(e);
        if (tripwireDetail != null) {
            log.warn("event={}_doc_count_posture_tripwire {} error={}", event, context, tripwireDetail);
            send(exchange, 409,
                "{\"error\":\"doc_count posture tripwire\",\"sqlstate\":\""
                + SQLSTATE_RAISE_EXCEPTION + "\",\"detail\":" + jsonString(tripwireDetail) + "}");
            return true;
        }
        // nexus-p2m1x.39: a SQL quarantine mover's sibling refusal (22023, matched with its message marker) is a typed 409 with the remedy, ahead of the class-22 arm.
        String siblingNotQuarantine = dev.nexus.service.db.QuarantineOrigin.siblingRefusalMessage(e);
        if (siblingNotQuarantine != null) {
            log.warn("event={}_quarantine_sibling_not_quarantine {} error={}", event, context, siblingNotQuarantine);
            send(exchange, 409, QuarantineSiblingRefusalBody.of(siblingNotQuarantine)); return true;
        }
        // nexus-mp8ys: an implicit chunk write to a retired (superseded) collection name. 409, and
        // deliberately NOT the "not registered" 422 above: a client's register-and-retry recognises
        // that exact reason and wording, and a retry would re-register (revive) the retired name.
        // "error" is the stable key here (as on the idempotency-key 4xx bodies), "reason" repeats it
        // for a client that dispatches on reason, and "message" carries the prose.
        var collectionSuperseded = collectionSuperseded(e);
        if (collectionSuperseded != null) {
            log.warn("event={}_collection_superseded {} tenant={} collection={} superseded_by={}",
                event, context, collectionSuperseded.tenant(), collectionSuperseded.collection(),
                collectionSuperseded.supersededBy());
            // RDR-229 R7: a retired name with no live successor carries the retired_no_successor reason and no superseded_by
            send(exchange, 409,
                "{\"error\":\"" + COLLECTION_SUPERSEDED_REASON + "\""
                + ",\"reason\":\"" + (collectionSuperseded.hasSuccessor() ? COLLECTION_SUPERSEDED_REASON : RETIRED_NO_SUCCESSOR_REASON) + "\""
                + ",\"message\":" + jsonString(collectionSuperseded.getMessage())
                + ",\"collection\":" + jsonString(collectionSuperseded.collection())
                + (collectionSuperseded.hasSuccessor() ? ",\"superseded_by\":" + jsonString(collectionSuperseded.supersededBy()) : "")
                + "}");
            return true;
        }
        // RDR-229 P3.5a: a request that named a collection by collection_id, read by that id inside the handler's transaction
        // (ExpectedCollectionIds): no row is the typed 404, a retired row the typed 409 naming its successor by
        // superseded_by_id (the body the route boundary sends for the same id), and a registry row of another id a typed 500.
        var unknownId = causeOf(e, dev.nexus.service.db.UnknownCollectionIdException.class);
        if (unknownId != null) {
            log.warn("event={}_unknown_collection_id {} tenant={} collection_id={}", event, context, unknownId.tenant(),
                unknownId.collectionId());
            send(exchange, 404, CollectionSelectorFilter.unknownBody(unknownId.collectionId()));
            return true;
        }
        var retiredId = causeOf(e, dev.nexus.service.db.CollectionRetiredIdException.class);
        if (retiredId != null) {
            log.warn("event={}_collection_superseded {} tenant={} collection_id={}", event, context, retiredId.tenant(),
                retiredId.collectionId());
            send(exchange, 409, CollectionSupersededBody.of(retiredId.collectionId(), retiredId.label(), retiredId.successor()));
            return true;
        }
        var idMismatch = causeOf(e, dev.nexus.service.db.CollectionIdMismatchException.class);
        if (idMismatch != null && idMismatch.labelDisagreement()) {
            // the request sent an id AND a label, and by the time of the write they no longer named one collection: the client's own
            // statement contradicts itself, a 409 that names both and writes nothing
            log.warn("event={}_collection_id_mismatch_label {} tenant={} collection_id={} requested_label={} current_label={}", event, context,
                RequestContext.tenant(), idMismatch.requested(), LogText.escapeControl(idMismatch.requestedLabel()),
                LogText.escapeControl(idMismatch.currentLabel()));
            send(exchange, 409, "{\"error\":" + jsonString(idMismatch.getMessage())
                + ",\"reason\":\"" + COLLECTION_ID_MISMATCH_REASON + "\""
                + ",\"collection_id\":" + idMismatch.requested()
                + ",\"requested_label\":" + jsonString(idMismatch.requestedLabel())
                + ",\"current_label\":" + jsonString(idMismatch.currentLabel()) + "}");
            return true;
        }
        if (idMismatch != null) {
            log.error("event={}_collection_id_mismatch {} requested={} resolved={}", event, context, idMismatch.requested(),
                idMismatch.resolved());
            send(exchange, 500, CollectionSelectorFilter.mismatchBody(idMismatch.requested(), idMismatch.resolved(), idMismatch.getMessage()));
            return true;
        }
        // RDR-229 P3.5a: a rename (the catalog's or one of the per-store rename_collection routes) from gate 3 until the
        // one-row rename can run. Raised by the shared rename primitive before anything is written; 409 naming the
        // missing condition, the name-key drop move or the restart that applies P3.5b's changesets.
        var renameRefused = renameRefused(e);
        if (renameRefused != null) {
            log.warn("event={}_rename_refused {} missing={}", event, context, renameRefused.wireValue());
            send(exchange, 409,
                "{\"error\":" + jsonString(renameRefused.getMessage())
                + ",\"reason\":\"" + RENAME_REFUSED_REASON + "\""
                + ",\"missing\":" + jsonString(renameRefused.wireValue())
                + "}");
            return true;
        }
        // RDR-229 P3.5a (linda Q3): a rename or supersede could not lock its registry row within its bound; nothing changed. Retryable.
        if (renameBusy(e) != null) {
            log.warn("event={}_rename_busy {}", event, context);
            exchange.getResponseHeaders().set("Retry-After", Long.toString(dev.nexus.service.db.RenameBusyException.RETRY_AFTER_SECONDS));
            send(exchange, 503,
                "{\"error\":" + jsonString(renameBusy(e).getMessage())
                + ",\"reason\":\"" + RENAME_BUSY_REASON + "\""
                + ",\"retry_after_seconds\":" + dev.nexus.service.db.RenameBusyException.RETRY_AFTER_SECONDS + "}");
            return true;
        }
        // RDR-229 P3.5a (linda Q-A): a per-store rename in the one-row regime whose label pair does not match the registry.
        if (renameNotInRegistry(e) != null) {
            log.warn("event={}_rename_not_in_registry {}", event, context);
            send(exchange, 409,
                "{\"error\":" + jsonString(renameNotInRegistry(e).getMessage())
                + ",\"reason\":\"" + RENAME_NOT_IN_REGISTRY_REASON + "\"}");
            return true;
        }
        // RDR-229 P3.5a (linda R-A): a catalog rename reached the one-row regime with no one-row rename to run
        // (OneRowRename.failClosed, until P3.7 supplies one). Raised in the rename's transaction before any write; 409.
        var renamePathMismatch = renamePathMismatch(e);
        if (renamePathMismatch != null) {
            log.warn("event={}_rename_path_mismatch {}", event, context);
            send(exchange, 409,
                "{\"error\":" + jsonString(renamePathMismatch.getMessage())
                + ",\"reason\":\"" + RENAME_PATH_MISMATCH_REASON + "\"}");
            return true;
        }
        // RDR-229 P3.7 (linda 2026-11-23, addendum 8): a label a collection was renamed away from is reserved until P4.1 drops the name
        // columns; refused before anything is written, a 409 naming the label.
        var labelReserved = labelReserved(e);
        if (labelReserved != null) {
            log.warn("event={}_label_reserved {} label={}", event, context, labelReserved.label());
            send(exchange, 409,
                "{\"error\":" + jsonString(labelReserved.getMessage())
                + ",\"reason\":\"" + LABEL_RESERVED_REASON + "\""
                + ",\"label\":" + jsonString(labelReserved.label())
                + "}");
            return true;
        }
        // RDR-229 P4.1 step 5 (ask p41-label-reuse-scope, option A): a retired collection that still has content bears the label; refused before anything is written.
        var heldByRetired = labelHeldByRetiredContent(e);
        if (heldByRetired != null) {
            log.warn("event={}_label_held_by_retired_content {} label={} table={}", event, context, heldByRetired.label(), heldByRetired.contentTable());
            send(exchange, 409,
                "{\"error\":" + jsonString(heldByRetired.getMessage())
                + ",\"reason\":\"" + LABEL_HELD_BY_RETIRED_CONTENT_REASON + "\""
                + ",\"label\":" + jsonString(heldByRetired.label())
                + ",\"retired_collection_ids\":" + heldByRetired.retiredCollectionIds()
                + "}");
            return true;
        }
        // RDR-229 P3.7 (linda 2026-11-23): a restore named quarantined chunks whose origin tag is the null marker (the origin had no registry
        // row when they were quarantined); from gate 3 they are not restorable by id. Refused before anything moves; 409 naming the label.
        var restoreOrigin = restoreOriginUnregistered(e);
        if (restoreOrigin != null) {
            log.warn("event={}_restore_origin_unregistered {} label={} rows={}", event, context, restoreOrigin.label(), restoreOrigin.rows());
            send(exchange, 409,
                "{\"error\":" + jsonString(restoreOrigin.getMessage())
                + ",\"reason\":\"" + RESTORE_ORIGIN_UNREGISTERED_REASON + "\""
                + ",\"label\":" + jsonString(restoreOrigin.label())
                + ",\"rows\":" + restoreOrigin.rows()
                + "}");
            return true;
        }
        // RDR-210 Phase 6 Step 2 (bead nexus-f98bg): a name-rewriting verb (a rename of the chash, taxonomy,
        // telemetry or aspect rows, a rehome) named a collection a re-embed job in a lock state holds as its
        // source or target. Raised by the repository before any row changes (no SQLSTATE); a 409 naming the job.
        var heldByReembed = collectionHeldByReembedJob(e);
        if (heldByReembed != null) {
            log.warn("event={}_collection_held_by_reembed_job {} job_id={}", event, context, heldByReembed.jobId());
            send(exchange, 409,
                "{\"error\":" + jsonString(heldByReembed.getMessage())
                + ",\"job_id\":" + jsonString(heldByReembed.jobId().toString()) + "}");
            return true;
        }
        // RDR-225 (nexus-3wh8d.13): the partitioned-chunks refusals, all ahead of the generic class-23
        // walk. Each is raised by the repository before its statement runs (no SQLSTATE) except the
        // PostgreSQL no-partition error, which IS a 23514 and must be told apart from a CHECK violation.
        var collectionModelMismatch = collectionModelMismatch(e);
        if (collectionModelMismatch != null) {
            log.warn("event={}_collection_model_mismatch {} source={} source_model={} target={} target_model={}",
                event, context, collectionModelMismatch.sourceCollection(), collectionModelMismatch.sourceModel(),
                collectionModelMismatch.targetCollection(), collectionModelMismatch.targetModel());
            send(exchange, 409,
                "{\"error\":" + jsonString(collectionModelMismatch.getMessage())
                + ",\"reason\":\"" + COLLECTION_MODEL_MISMATCH_REASON + "\""
                + ",\"source_collection\":" + jsonString(collectionModelMismatch.sourceCollection())
                + ",\"source_model\":" + jsonString(collectionModelMismatch.sourceModel())
                + ",\"target_collection\":" + jsonString(collectionModelMismatch.targetCollection())
                + ",\"target_model\":" + jsonString(collectionModelMismatch.targetModel())
                + "}");
            return true;
        }
        var modelPartitionMissing = modelPartitionMissing(e);
        if (modelPartitionMissing != null) {
            if (modelPartitionMissing.registered()) {
                // The model has an embedding_models row and no partition: its changeset forgot
                // create_model_partition. Nothing a caller can change, so a 500 that names the model.
                log.error("event={}_model_partition_missing {} model={} parent={}",
                    event, context, modelPartitionMissing.model(), modelPartitionMissing.parent());
                send(exchange, 500,
                    "{\"error\":" + jsonString(modelPartitionMissing.getMessage())
                    + ",\"reason\":\"" + MODEL_PARTITION_MISSING_REASON + "\""
                    + ",\"model\":" + jsonString(modelPartitionMissing.model()) + "}");
            } else {
                log.warn("event={}_unregistered_embedding_model {} model={} parent={}",
                    event, context, modelPartitionMissing.model(), modelPartitionMissing.parent());
                send(exchange, 422,
                    "{\"error\":" + jsonString(modelPartitionMissing.getMessage())
                    + ",\"reason\":\"" + UNREGISTERED_EMBEDDING_MODEL_REASON + "\""
                    + ",\"model\":" + jsonString(modelPartitionMissing.model()) + "}");
            }
            return true;
        }
        var tenantCreationBusy = tenantCreationBusy(e);
        if (tenantCreationBusy != null) {
            log.warn("event={}_tenant_creation_busy {} tenant={} attempts={}",
                event, context, tenantCreationBusy.tenant(), tenantCreationBusy.attempts());
            // the header and the body's retry_after_seconds are one value (RDR-248, nexus-csayy.6): 30 s while a
            // tenant restore load holds the restore key, the creation's own 2 s otherwise
            long retryAfter = tenantCreationBusy.restoreHeld()
                ? TENANT_CREATION_RESTORE_RETRY_AFTER_SECONDS : TENANT_CREATION_RETRY_AFTER_SECONDS;
            exchange.getResponseHeaders().set("Retry-After", Long.toString(retryAfter));
            send(exchange, 503,
                "{\"error\":" + jsonString(tenantCreationBusy.getMessage())
                + ",\"reason\":\"" + TENANT_CREATION_BUSY_REASON + "\""
                + ",\"retry_after_seconds\":" + retryAfter + "}");
            return true;
        }
        String noPartition = noPartitionMessage(e);
        if (noPartition != null) {
            String[] keyed = partitionKeyOf(noPartition);   // {tenant-or-null, model-or-null}
            log.error("event={}_tenant_partition_missing {} tenant={} model={} error={}",
                event, context, keyed[0], keyed[1], noPartition);
            send(exchange, 500,
                "{\"error\":" + jsonString("no partition exists for tenant "
                    + (keyed[0] == null ? "(not reported by the server)" : "'" + keyed[0] + "'")
                    + (keyed[1] == null ? "" : " and embedding model '" + keyed[1] + "'")
                    + "; the write was refused before it landed. This is an engine invariant, not a request error")
                + ",\"reason\":\"" + TENANT_PARTITION_MISSING_REASON + "\""
                + (keyed[0] == null ? "" : ",\"tenant\":" + jsonString(keyed[0]))
                + (keyed[1] == null ? "" : ",\"model\":" + jsonString(keyed[1]))
                + ",\"remedy\":\"an operator runs nexus.create_tenant_partitions for the tenant\"}");
            return true;
        }
        String sqlState = sqlState23(e);
        if (sqlState != null) {
            // nexus-7e057: class-23 integrity violations are caller errors (bad FK id
            // etc.), not server faults — typed 409 ahead of the generic 500.
            // nexus-0ehwe item 6: carry the CONSTRAINT NAME. A bare "integrity
            // constraint violation" is undiagnosable from the client — it cost
            // the entire nexus-pbawi investigation, where the real answer
            // (catalog_documents_pkey, i.e. a TUMBLER collision, not the
            // source_uri arbiter the insert declares) was sitting in the
            // driver's exception the whole time and was being discarded here.
            String constraint = constraintName(e);
            log.warn("event={}_integrity_violation {} sqlstate={} constraint={} error={}",
                event, context, sqlState, constraint, e.getMessage());
            String remedy = ttlDaysCheckRemedy(constraint);
            if (remedy == null) remedy = manifestLabelsCheckRemedy(constraint);
            send(exchange, 409,
                "{\"error\":\"integrity constraint violation\",\"sqlstate\":"
                + jsonString(sqlState)
                + (constraint == null ? "" : ",\"constraint\":" + jsonString(constraint))
                + (remedy == null ? "" : ",\"remedy\":" + jsonString(remedy))
                + "}");
            return true;
        }
        String dataExceptionState = sqlStateDataException(e);
        if (dataExceptionState != null) {
            // nexus-dmrkm: class-22 data exceptions (22021 the NUL byte Postgres
            // text/jsonb cannot store — nexus-yvzhz; 22P05 untranslatable
            // character; siblings) are caller-data problems, not server faults —
            // typed 422 ahead of the generic 500, mirroring the class-23 branch
            // above. Unlike a constraint violation, Postgres's encoding-layer
            // rejection carries no column/table context in the driver exception
            // (it fires below the row, at client-encoding conversion), so the
            // body can only name the SQLSTATE, not the specific field — the raw
            // driver message (which does include the offending byte) goes to the
            // log only, never the client, same info-disclosure discipline as the
            // class-23 branch.
            log.warn("event={}_data_exception {} sqlstate={} error={}",
                event, context, dataExceptionState, e.getMessage());
            send(exchange, 422,
                "{\"error\":\"unrepresentable data rejected by the database\",\"sqlstate\":"
                + jsonString(dataExceptionState) + "}");
            return true;
        }
        return false;
    }

    /**
     * The violated constraint's name, walking the cause chain, or null
     * (nexus-0ehwe item 6).
     *
     * <p>Delegates to {@link dev.nexus.service.db.SqlConstraints#violated}. The
     * extraction moved to the {@code db} package when the repository layer also had to
     * branch on WHICH unique key fired (nexus-0ehwe arbiter class) — one implementation,
     * so a driver-shape change cannot fix the 409 body and leave the repository's
     * converge-vs-refuse decision reading a stale copy.
     */
    static String constraintName(Throwable e) {
        return dev.nexus.service.db.SqlConstraints.violated(e);
    }

    /**
     * A caller-facing remedy hint for a {@code *_ttl_days_positive_chk}
     * violation, or {@code null} for any other constraint (nexus-tk070.p6a
     * fix-pass, substantive-critic MINOR finding, 2026-08-20).
     *
     * <p>{@code memory_ttl_days_positive_chk} (memory-003-ttl-days.xml) and
     * {@code plans_ttl_days_positive_chk} (plans-003-ttl-days.xml) both mean
     * the identical thing: {@code ttl_days<=0} was rejected. {@code memory}'s
     * {@code /put}/{@code /put_or_merge} paths never reach this branch at all
     * — {@code MemoryHandler.requirePositiveOrNullTtl} rejects the same input
     * earlier, with a 400 that already names the fix. {@code plans} has no
     * such boundary validation by design (RDR-194 D5 names only memory_put +
     * frecency as needing a NEW loud rejection — see plans-003-ttl-days.xml's
     * header for that scope decision), so an explicit {@code ttl=0} to
     * {@code POST /v1/plans/save} falls all the way through to THIS class-23
     * branch and got only a bare "integrity constraint violation" + the raw
     * constraint name — diagnosable by a developer, not self-explanatory to a
     * caller. A wildcard match on the constraint-name SUFFIX (rather than an
     * enumerated {@code memory}/{@code plans} pair) covers every current and
     * future {@code ttl_days} CHECK the same way, mirroring
     * {@link #pipelineConflict}'s own textual remedy field rather than
     * inventing a new response shape.
     */
    static String ttlDaysCheckRemedy(String constraint) {
        if (constraint != null && constraint.endsWith("_ttl_days_positive_chk")) {
            return "ttl_days must be omitted, null, or a positive integer number "
                + "of days — 0 does NOT mean permanent; null does";
        }
        return null;
    }

    /**
     * nexus-6pfgb.42: the remedy of the manifest labels CHECK ({@code labels_written OR the three section labels are
     * NULL}), once an operator has added it. A manifest write that sends {@code labels_written: false} beside a section
     * label is refused 23514; the body says what to send instead.
     */
    static String manifestLabelsCheckRemedy(String constraint) {
        if (dev.nexus.service.db.ManifestCheck.LABELS.constraint().equals(constraint)) {
            return "a manifest row may carry section_title, section_type or page_number only with labels_written true: "
                + "send labels_written true with the labels, or omit labels_written (a row that carries a label key is "
                + "written), or send no label keys for a legacy row";
        }
        return null;
    }

    /**
     * The {@link dev.nexus.service.db.CatalogIdentityConflictException} in {@code t}'s
     * cause chain, or null. Depth-bounded like the sibling walks — the repository throws
     * it inside {@code TenantScope.withTenant}, which wraps on the way out.
     */
    static dev.nexus.service.db.CatalogIdentityConflictException identityConflict(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.CatalogIdentityConflictException ce) {
                return ce;
            }
        }
        return null;
    }

    /**
     * The {@link dev.nexus.service.db.PipelineConflictException} in {@code t}'s cause
     * chain, or null. {@code TenantScope} propagates a {@code RuntimeException} thrown
     * from inside {@code withTenant}'s work lambda UNCHANGED (no wrapping), so this
     * exception is typically the top-level throwable itself — the walk still covers the
     * general case for symmetry with {@link #identityConflict}.
     */
    static dev.nexus.service.db.PipelineConflictException pipelineConflict(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.PipelineConflictException pe) {
                return pe;
            }
        }
        return null;
    }

    /** The {@link dev.nexus.service.db.PipelineStaleRunException} in {@code t}'s
     *  cause chain, or null (nexus-8vu8p; same walk as {@link #pipelineConflict}). */
    static dev.nexus.service.db.PipelineStaleRunException staleRun(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.PipelineStaleRunException se) {
                return se;
            }
        }
        return null;
    }

    /**
     * The {@link dev.nexus.service.db.UnregisteredCollectionException} in {@code t}'s
     * cause chain, or null (RDR-204 Phase 1, bead nexus-ft04v.7). {@code
     * CollectionRegistry.requireRegistered} throws it inside {@code TenantScope
     * .withTenant}'s work lambda, which wraps on the way out — same walk shape as
     * {@link #identityConflict} and {@link #pipelineConflict}.
     */
    static dev.nexus.service.db.UnregisteredCollectionException unregisteredCollection(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.UnregisteredCollectionException uce) {
                return uce;
            }
        }
        return null;
    }

    /** {@code error} (and {@code reason}) on the 409 for a chunk write to a superseded collection name (nexus-mp8ys). Wire contract. */
    static final String COLLECTION_SUPERSEDED_REASON = "collection_superseded";

    /**
     * {@code reason} of the 409 for a request that names a retired collection with no live successor (RDR-229 R7, nexus-p2m1x.25): its
     * {@code superseded_by_id} is its own id, because its successor was deleted. {@code error} stays {@code collection_superseded}; the body
     * carries no {@code superseded_by} and no {@code successor_collection_id}. Wire contract.
     */
    static final String RETIRED_NO_SUCCESSOR_REASON = "retired_no_successor";

    /** The {@link dev.nexus.service.db.CollectionSupersededException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.CollectionSupersededException collectionSuperseded(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.CollectionSupersededException s) {
                return s;
            }
        }
        return null;
    }

    /** The first {@code type} in {@code t}'s cause chain, or null. */
    private static <T extends Throwable> T causeOf(Throwable t, Class<T> type) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (type.isInstance(c)) {
                return type.cast(c);
            }
        }
        return null;
    }

    /** {@code reason} of the 404 for a {@code collection_id} no row of the tenant has (RDR-229 P3.5a). Wire contract. */
    static final String UNKNOWN_COLLECTION_ID_REASON = "unknown_collection_id";

    /**
     * {@code reason} of the 500 for a registry row that is not the row of the {@code collection_id} asked for (RDR-229 P3.5a):
     * a registry inconsistency, an engine defect and never a caller mistake. Wire contract. It is also the {@code reason} of the 409 for a
     * request that sent both an id and a label which no longer name one collection (the 409 body names {@code requested_label} and
     * {@code current_label}; a request by id alone follows a rename and is never refused for its label).
     */
    static final String COLLECTION_ID_MISMATCH_REASON = "collection_id_mismatch";

    /** {@code reason} of the 409 for a rename refused from gate 3 until the one-row rename can run (RDR-229 P3.5a). Wire contract. */
    static final String RENAME_REFUSED_REASON = "rename_refused";

    /** {@code reason} of the 409 for a delete by a label that more than one live row holds (RDR-229 P3.5a). Wire contract. */
    static final String COLLECTION_LABEL_AMBIGUOUS_REASON = "collection_label_ambiguous";

    /**
     * {@code reason} on the 409 for a collection delete refused while a re-embed job in a non-terminal state holds the collection as its source
     * or target (RDR-229 P3.5a row 14); the body also carries {@code collection} and {@code job_id}. Nothing was removed. Wire contract.
     */
    static final String COLLECTION_BUSY_REASON = "collection_busy";

    /** {@code reason} on the 409 for a rename that reached the one-row regime with no one-row rename to run. Wire contract. */
    static final String RENAME_PATH_MISMATCH_REASON = "rename_path_mismatch";

    /** {@code reason} on the 503 for a rename or supersede that could not lock its registry row within its bound. Wire contract. */
    static final String RENAME_BUSY_REASON = "rename_busy";

    /** The {@link dev.nexus.service.db.RenameBusyException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.RenameBusyException renameBusy(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.RenameBusyException r) {
                return r;
            }
        }
        return null;
    }

    /** {@code reason} on the 409 for a per-store rename whose label pair does not match the registry in the one-row regime. Wire contract. */
    static final String RENAME_NOT_IN_REGISTRY_REASON = "rename_not_in_registry";

    /** The {@link dev.nexus.service.db.RenameNotInRegistryException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.RenameNotInRegistryException renameNotInRegistry(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.RenameNotInRegistryException r) {
                return r;
            }
        }
        return null;
    }

    /** The {@link dev.nexus.service.db.RenamePathMismatchException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.RenamePathMismatchException renamePathMismatch(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.RenamePathMismatchException r) {
                return r;
            }
        }
        return null;
    }

    /** {@code reason} of the 409 for a restore whose named chunks carry the null origin marker (RDR-229 P3.7). Wire contract. */
    static final String RESTORE_ORIGIN_UNREGISTERED_REASON = "restore_origin_unregistered";

    /** The {@link dev.nexus.service.db.RestoreOriginUnregisteredException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.RestoreOriginUnregisteredException restoreOriginUnregistered(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.RestoreOriginUnregisteredException r) {
                return r;
            }
        }
        return null;
    }

    /**
     * {@code reason} of the 503 a collection-scoped route answers while the engine serves migration-only, before its boot floor holds (RDR-229 P4.0
     * stage A, nexus-p2m1x.34), with {@code Retry-After}. Wire contract; {@code BootFloor} sends it.
     */
    public static final String BOOT_FLOOR_REASON = "boot_floor";

    /** {@code reason} of the 409 for a label that is reserved until P4.1 (RDR-229 P3.7). Wire contract. */
    static final String LABEL_RESERVED_REASON = "label_reserved";

    /** The {@link dev.nexus.service.db.LabelReservedException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.LabelReservedException labelReserved(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.LabelReservedException r) {
                return r;
            }
        }
        return null;
    }

    /** {@code reason} of the 409 for a label a retired collection that still has content bears (RDR-229 P4.1 step 5, ask p41-label-reuse-scope). Wire contract. */
    static final String LABEL_HELD_BY_RETIRED_CONTENT_REASON = "label_held_by_retired_content";

    /** The {@link dev.nexus.service.db.LabelHeldByRetiredContentException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.LabelHeldByRetiredContentException labelHeldByRetiredContent(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.LabelHeldByRetiredContentException r) {
                return r;
            }
        }
        return null;
    }

    /** The {@link dev.nexus.service.db.RenameRefusedException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.RenameRefusedException renameRefused(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.RenameRefusedException r) {
                return r;
            }
        }
        return null;
    }

    /** The {@link dev.nexus.service.db.CatalogRepository.CollectionHeldByReembedJob} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.CatalogRepository.CollectionHeldByReembedJob collectionHeldByReembedJob(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.CatalogRepository.CollectionHeldByReembedJob h) {
                return h;
            }
        }
        return null;
    }

    /** {@code reason} on the 409 for a re-home across embedding models (RDR-225). Wire contract. */
    static final String COLLECTION_MODEL_MISMATCH_REASON = "collection_model_mismatch";

    /** {@code reason} on the 422 for a write naming a model that is registered nowhere (RDR-225). Wire contract. */
    static final String UNREGISTERED_EMBEDDING_MODEL_REASON = "unregistered_embedding_model";

    /** {@code reason} on the 500 for a registered model whose partition was never created (RDR-225). Wire contract. */
    static final String MODEL_PARTITION_MISSING_REASON = "model_partition_missing";

    /** {@code reason} on the 500 for PostgreSQL's "no partition of relation found for row" (RDR-225). Wire contract. */
    static final String TENANT_PARTITION_MISSING_REASON = "tenant_partition_missing";

    /** {@code reason} on the retryable 503 for a first token that waited on partition-creation locks (RDR-225). Wire contract. */
    static final String TENANT_CREATION_BUSY_REASON = "tenant_creation_busy";

    /** {@code Retry-After} on {@link #TENANT_CREATION_BUSY_REASON}: one {@code lock_timeout} of the creation. */
    static final long TENANT_CREATION_RETRY_AFTER_SECONDS = 2;

    /** {@code Retry-After} on the same answer while a tenant restore load holds the restore key (RDR-248): a load lasts minutes. */
    static final long TENANT_CREATION_RESTORE_RETRY_AFTER_SECONDS = 30;

    /** The {@link dev.nexus.service.db.CollectionModelMismatchException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.CollectionModelMismatchException collectionModelMismatch(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.CollectionModelMismatchException m) {
                return m;
            }
        }
        return null;
    }

    /** The {@link dev.nexus.service.db.ModelPartitions.ModelPartitionMissingException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.ModelPartitions.ModelPartitionMissingException modelPartitionMissing(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.ModelPartitions.ModelPartitionMissingException m) {
                return m;
            }
        }
        return null;
    }

    /** The {@link dev.nexus.service.db.TenantCreationBusyException} in {@code t}'s cause chain, or null. */
    static dev.nexus.service.db.TenantCreationBusyException tenantCreationBusy(Throwable t) {
        for (Throwable c = t; c != null; c = c.getCause()) {
            if (c instanceof dev.nexus.service.db.TenantCreationBusyException b) {
                return b;
            }
        }
        return null;
    }

    /** The message of PostgreSQL's "no partition of relation ... found for row" error, or null. */
    private static final String NO_PARTITION_MESSAGE = "no partition of relation";

    /**
     * RDR-225: the driver message of a SQLSTATE 23514 whose text is "no partition of relation ... found
     * for row" (tuple routing found no partition), or null. The dimension CHECK on a model partition
     * raises 23514 too, so the SQLSTATE alone cannot tell them apart; this keys on the message, as the
     * doc-count tripwire does on its prefix. The same locale caveat applies: a server reporting in
     * another language degrades this to the class-23 409 (wrong status, never a wrong success).
     */
    static String noPartitionMessage(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLException se
                    && "23514".equals(se.getSQLState())
                    && se.getMessage() != null
                    && se.getMessage().contains(NO_PARTITION_MESSAGE)) {
                return se.getMessage();
            }
        }
        return null;
    }

    private static final java.util.regex.Pattern PARTITION_KEY_DETAIL = java.util.regex.Pattern.compile(
        "Partition key of the failing row contains \\(([^)]*)\\) = \\((.*)\\)");

    /**
     * The tenant and model out of the server's detail line, {@code Partition key of the failing row
     * contains (embedding_model, tenant_id) = (m, t)} (the model partition missing) or
     * {@code (tenant_id) = (t)} (a leaf missing under an existing model partition). Either element is
     * null when the detail does not carry it.
     */
    static String[] partitionKeyOf(String message) {
        var m = PARTITION_KEY_DETAIL.matcher(message);
        String tenant = null;
        String model = null;
        if (m.find()) {
            String[] cols = m.group(1).split(", ");
            String[] vals = m.group(2).split(", ", cols.length);
            for (int i = 0; i < cols.length && i < vals.length; i++) {
                if ("tenant_id".equals(cols[i])) tenant = vals[i];
                if ("embedding_model".equals(cols[i])) model = vals[i];
            }
        }
        return new String[] {tenant, model};
    }

    /** The {@code reason} value on the typed 422 for an unregistered collection
     *  (nexus-bgvnx). Part of the wire contract: clients key on it. */
    static final String UNREGISTERED_COLLECTION_REASON = "unregistered_collection";

    /** The {@code reason} value on the typed 422 for a chunk write that names a metadata key outside the CHUNK set
     *  (RDR-236 Phase 4 Step 2c, nexus-6pfgb.66). Part of the wire contract: clients key on it. */
    static final String CHUNK_METADATA_KEY_REFUSED_REASON = "chunk_metadata_key_refused";

    /** The first client release that writes chunk metadata with the CHUNK keys only (RDR-236 Step 1, first in nx 8.0.0). The
     *  422 prose of {@link #CHUNK_METADATA_KEY_REFUSED_REASON} tells an older client to upgrade to it, because a client
     *  that old shows that text and nothing else of the body. A client at or above it that is still refused has a bug,
     *  and the prose says so instead. */
    static final String CHUNK_KEY_CLIENT_MIN_VERSION = "8.0.0";

    /** Longest client version the 422 prose repeats. */
    private static final int CLIENT_VERSION_PROSE_MAX = 40;

    /**
     * The {@code error} text of the typed 422 {@link #CHUNK_METADATA_KEY_REFUSED_REASON}. It stands on its own, since an
     * older client shows only this text. Every body says that nothing was written, names each refused key with its home,
     * says what a chunk row keeps, and says that a retry will not help. It then takes one of two branches on the
     * request's {@code X-Nexus-Client-Version}:
     * <ul>
     *   <li>at or above {@link #CHUNK_KEY_CLIENT_MIN_VERSION}: the client should not send these keys, so it is a bug in
     *       the client, and the text asks that it be reported;</li>
     *   <li>below it, or the header missing or not parseable as major.minor.patch: the client is older than the engine
     *       requires, and the text says to upgrade nx to the floor or later ({@code nx self install}, or {@code uv tool
     *       upgrade conexus}).</li>
     * </ul>
     * {@code clientVersion} is repeated in the text when present; it is the client's own text, so it is cut and reduced
     * to version characters first.
     */
    static String chunkKeyRefusedError(dev.nexus.service.vectors.ChunkKeyAllowlistCheck.Refusal refusal,
                                       String clientVersion) {
        StringBuilder b = new StringBuilder("This engine refused the write and nothing was written: the chunk metadata names keys a chunk row does not keep: ");
        boolean first = true;
        for (var k : refusal.keys()) {
            b.append(first ? "" : ", ").append(k.key()).append(" (").append(switch (k.home()) {
                case "catalog" -> "belongs to the catalog document, not the chunk";
                case "manifest" -> "belongs to the manifest row, not the chunk";
                case "retired" -> "retired, drop it";
                default -> "not a chunk key, drop it";
            }).append(')');
            first = false;
        }
        if (refusal.keysTotal() > refusal.keys().size()) {
            b.append(", and ").append(refusal.keysTotal() - refusal.keys().size()).append(" more");
        }
        b.append(". A chunk row keeps only ")
            .append(String.join(", ", new java.util.TreeSet<>(dev.nexus.service.vectors.ChunkMetadataKeys.CHUNK)))
            .append(". Your client");
        String v = clientVersion == null ? "" : clientVersion.replaceAll("[^A-Za-z0-9._+-]", "");
        if (v.length() > CLIENT_VERSION_PROSE_MAX) {
            v = v.substring(0, CLIENT_VERSION_PROSE_MAX);
        }
        if (!v.isEmpty()) {
            b.append(" (version ").append(v).append(')');
        }
        if (atOrAboveClientFloor(v)) {
            b.append(" should not send these keys: this is a bug in that client, please report it.");
        } else {
            b.append(" is older than this engine requires: upgrade nx to ").append(CHUNK_KEY_CLIENT_MIN_VERSION)
                .append(" or later (nx self install, or uv tool upgrade conexus).");
        }
        b.append(" Retrying the same request will not help: it is refused every time.");
        return b.toString();
    }

    /** True when {@code version} (already reduced to version characters) parses as major.minor.patch at or above {@link #CHUNK_KEY_CLIENT_MIN_VERSION}. */
    private static boolean atOrAboveClientFloor(String version) {
        var m = java.util.regex.Pattern.compile("^(\\d+)\\.(\\d+)\\.(\\d+)").matcher(version);
        var f = java.util.regex.Pattern.compile("^(\\d+)\\.(\\d+)\\.(\\d+)").matcher(CHUNK_KEY_CLIENT_MIN_VERSION);
        if (!m.find() || !f.find()) {
            return false;
        }
        for (int i = 1; i <= 3; i++) {
            int have = Integer.parseInt(m.group(i).length() > 9 ? "999999999" : m.group(i));
            int need = Integer.parseInt(f.group(i));
            if (have != need) {
                return have > need;
            }
        }
        return true;
    }

    /**
     * Answer the typed 422 {@code chunk_metadata_key_refused} for an ENFORCE-mode refusal (RDR-236 Phase 4 Step 2c).
     * Sent before any write, embed or ledger effect; the body is the one {@link #CHUNK_METADATA_KEY_REFUSED_REASON}'s
     * javadoc in the reason list describes.
     */
    static void sendChunkKeyRefused(HttpExchange exchange,
                                    dev.nexus.service.vectors.ChunkKeyAllowlistCheck.Refusal refusal) throws IOException {
        var id = dev.nexus.service.db.ExpectedCollectionIds.requested(refusal.collection());
        StringBuilder b = new StringBuilder(256);
        b.append("{\"reason\":").append(jsonString(CHUNK_METADATA_KEY_REFUSED_REASON))
            .append(",\"error\":").append(jsonString(chunkKeyRefusedError(refusal,
                exchange.getRequestHeaders().getFirst(VectorHandler.CLIENT_VERSION_HEADER))))
            .append(",\"route\":").append(jsonString(refusal.route()))
            .append(",\"collection\":").append(jsonString(refusal.collection()))
            .append(",\"collection_id\":").append(id.isPresent() ? Long.toString(id.getAsLong()) : "null")
            .append(",\"refused\":[");
        boolean first = true;
        for (var k : refusal.keys()) {
            b.append(first ? "" : ",").append("{\"key\":").append(jsonString(k.key()))
                .append(",\"class\":").append(jsonString(k.keyClass()))
                .append(",\"home\":").append(jsonString(k.home())).append('}');
            first = false;
        }
        b.append("],\"refused_chunks\":").append(refusal.refusedChunks())
            .append(",\"requested_count\":").append(refusal.requested()).append('}');
        send(exchange, 422, b.toString());
    }

    /** The {@code reason} value on the typed 422 for an ownerless chunk write
     *  (RDR-223 Phase 3 Step 2, nexus-z0o2p.24). Part of the wire contract: clients key on it. */
    static final String OWNERLESS_CHUNK_WRITE_REASON = "ownerless_chunk_write";

    /** The {@code reason} value on the typed 503 of {@code POST /v1/vectors/gc/quarantine-restore} when the
     *  restore's lock or statement bound tripped (nexus-wbfpw.49). Retryable; the body also carries
     *  {@code retry_after_seconds}, {@code nothing_moved}, {@code audit_ids} and {@code moved_chashes}
     *  (nexus-wbfpw.55: false and non-empty when an earlier quarantine sibling of the call had committed).
     *  Part of the wire contract. */
    static final String QUARANTINE_RESTORE_BUSY_REASON = "quarantine_restore_busy";

    /** PostgreSQL SQLSTATE for a plain {@code RAISE EXCEPTION} with no explicit
     *  {@code ERRCODE} (the {@code raise_exception} default class). */
    private static final String SQLSTATE_RAISE_EXCEPTION = "P0001";

    /** The message prefix {@code topics_doc_count_recount_ins}/{@code _del}'s
     *  taxonomy-017 posture-tripwire {@code RAISE EXCEPTION} always carries
     *  (see {@link #docCountPostureTripwireMessage}). */
    private static final String DOC_COUNT_TRIPWIRE_MESSAGE_PREFIX = "topics_doc_count_recount_";

    /**
     * Walk the cause chain for a {@link SQLException} whose SQLSTATE is {@code
     * P0001} and whose message starts with {@code topics_doc_count_recount_} —
     * the nexus-4a8pn taxonomy-017-doc-count-posture-tripwire.xml {@code RAISE
     * EXCEPTION} inside {@code topics_doc_count_recount_ins}/{@code _del}, fired
     * when the calling session's {@code nexus.tenant} GUC does not cover the
     * tenant_id(s) a {@code topic_assignments} INSERT/DELETE just touched (see
     * that changeset's own header for the full derivation). Returns the
     * offending exception's message (the PG error text, already naming the
     * tenant(s) and the remedy) or {@code null} if no such cause exists.
     *
     * <p>Narrowly scoped to this ONE message prefix, deliberately: {@code
     * P0001} is the generic code for EVERY plpgsql {@code RAISE EXCEPTION} in
     * this codebase that does not set an explicit {@code ERRCODE} — matching on
     * the bare SQLSTATE alone would reclassify any other such RAISE as a typed
     * 409 too. Same cause-chain-walk shape as {@link #sqlState23}.
     */
    static String docCountPostureTripwireMessage(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLException se
                    && SQLSTATE_RAISE_EXCEPTION.equals(se.getSQLState())
                    && se.getMessage() != null
                    && se.getMessage().startsWith(DOC_COUNT_TRIPWIRE_MESSAGE_PREFIX)) {
                return se.getMessage();
            }
        }
        return null;
    }

    /**
     * Reject a caller-supplied JSON-string field that fails to parse. Shared by every
     * handler writing a jsonb-typed column (schema type-hygiene arc, epic nexus-cefa1)
     * so the same malformed body 400s at the handler instead of reaching the repository
     * and aborting mid-write as a class-22 SQLSTATE 422.
     *
     * <p>Originated as a private method in {@code AspectHandler} (nexus-cefa1.4, P3) for
     * {@code extras}/{@code salient_sentences}; extracted here when {@code PlanHandler}
     * (nexus-cefa1.5, P4) needed the identical check for {@code plan_json}/{@code
     * default_bindings} — ONE shared helper, not a second copy.
     *
     * <p>A blank/null value is fine (either the column's own {@code NULLIF(...,'')
     * ::jsonb} USING clause maps it to SQL NULL, or the caller's own required-field
     * check already rejected a blank required value); a non-blank value that fails
     * {@code ObjectMapper#readTree} is not valid JSON and throws here.
     *
     * @param mapper the calling handler's Jackson {@code ObjectMapper}
     * @param field  the field name, for the error message
     * @param value  the caller-supplied value (only a non-blank {@code String} is checked)
     * @throws IllegalArgumentException if value is a non-blank String that is not valid JSON
     */
    public static void rejectMalformedJson(com.fasterxml.jackson.databind.ObjectMapper mapper,
                                            String field, Object value) {
        if (!(value instanceof String s) || s.isBlank()) return;
        try {
            mapper.readTree(s);
        } catch (Exception e) {
            throw new IllegalArgumentException(
                "field '" + field + "' must be valid JSON: " + e.getMessage());
        }
    }

    /** PostgreSQL SQLSTATE for insufficient_privilege — what an RLS refusal raises. */
    private static final String SQLSTATE_INSUFFICIENT_PRIVILEGE = "42501";

    /**
     * True when *t* wraps a PostgreSQL row-level-security REFUSAL of a specific row,
     * as opposed to a genuine privilege misconfiguration.
     *
     * <p>Bead nexus-asaod. A fidelity-ETL import carries a CLIENT-SUPPLIED id
     * (``POST /v1/taxonomy/import/topic`` preserves ids verbatim so a migration
     * round-trips). ``nexus.topics`` has a global ``BIGSERIAL`` primary key — global
     * because its self-referential parent FK (``fk_topics_parent_tenant`` since
     * RDR-194 P5a/taxonomy-014-2, formerly ``topics_parent_fk``) means a composite
     * ``(tenant_id, id)`` PRIMARY KEY would force every ``parent_id`` to carry a
     * tenant too. RDR-194 D4 instead added a separate ``UNIQUE (tenant_id, id)``
     * alongside the unchanged global PK and repointed the parent FK onto that
     * composite — the PK itself never moved.
     * When two tenants supply the same id, the second INSERT is refused by the RLS
     * policy rather than by the PK, because RLS is evaluated first: the row exists but
     * is invisible to this tenant.
     *
     * <p>That is tenant isolation WORKING, and it is a caller-resolvable conflict — so
     * it deserves a 409, not the opaque 500 it produced before this fix. It does NOT
     * come through {@link #sqlState23}: an RLS refusal is SQLSTATE 42501
     * (insufficient_privilege), not class 23, so the shared ladder correctly declined
     * it and it fell through.
     *
     * <p>DISCRIMINATION, and why it is not a bare SQLSTATE check: 42501 ALSO fires when
     * the connecting role genuinely lacks a table privilege — a deployment fault that
     * must stay a 500 so it is not silently reported to callers as their conflict.
     * The PostgreSQL RLS refusal is distinguished by its message ("row-level security
     * policy"), so both signals are required. This couples to a PG message string; if
     * a future PG release rewords it this returns false and the behaviour degrades to
     * the previous 500 — wrong status, never a wrong success. The paired
     * ``rejectsCrossTenantIdWith409`` test pins the live wording so the coupling
     * cannot rot silently.
     *
     * <p>LOCALE COUPLING (review, 2026-07-25): the message match assumes the PG
     * server reports in English. A server with a non-English {@code lc_messages}
     * localises "row-level security policy", the match silently fails, and every
     * RLS refusal degrades back to an opaque 500 — the exact defect this exists to
     * remove, reappearing as a config-dependent regression rather than a crash.
     * Acceptable for a controlled hosted instance; state it rather than rediscover
     * it. Same fragility class as a future PG rewording.
     */
    public static boolean isRlsRowRejection(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof SQLException se
                    && SQLSTATE_INSUFFICIENT_PRIVILEGE.equals(se.getSQLState())) {
                String msg = se.getMessage();
                if (msg != null && msg.contains("row-level security policy")) {
                    return true;
                }
            }
        }
        return false;
    }
}
