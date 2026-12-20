// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.SerializationFeature;
import com.fasterxml.jackson.datatype.jsr310.JavaTimeModule;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.BoardReadParkCapException;
import dev.nexus.service.db.SchemaViolationException;
import dev.nexus.service.db.TokenStore;
import dev.nexus.service.db.TooLargeException;
import dev.nexus.service.db.TupleException;
import dev.nexus.service.db.TupleLimits;
import dev.nexus.service.db.TupleRepository;
import dev.nexus.service.tuples.TemplateDoc;
import dev.nexus.service.tuples.TemplateRegistry;
import dev.nexus.service.tuples.TemplateSchema;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.io.InputStream;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;

/**
 * RDR-205 Phase 1 Step 4 (bead nexus-em75s.4) — the Linda tuple space's HTTP
 * surface.
 *
 * <p>Routes (all under {@code /v1/tuples/}), every one POST except the two
 * census reads which are GET (mirroring {@code AspectHandler}'s GET-for-
 * simple-reads / POST-for-everything-else convention — these two carry a
 * query-string parameter, not a JSON pattern body):
 * <pre>
 *   POST /v1/tuples/out             {subspace, keys, dims?, body?, nonce?, ttl_seconds?, delay_s?} -&gt; {"id": "&lt;hex&gt;"}
 *                                   delay_s (bead nexus-5r2sc.2.1, RDR-235 E1): optional whole seconds, 0 &lt;= delay_s &lt;=
 *                                   the template's retention_seconds; the new row cannot be claimed (in/inp) until the
 *                                   database clock reaches now() + delay_s. Absent or 0 is no delay. A negative,
 *                                   fractional or non-numeric value is a 400; above retention is a 400 SchemaViolation.
 *                                   mode (bead nexus-5r2sc.2.2, RDR-235 E4): optional, absent or "replace", any other
 *                                   value is a 400. "replace" is allowed only on an id_from=keys+nonce template (else a
 *                                   400 naming it) and answers {"id": "&lt;hex&gt;", "outcome": "created"|"replaced"|"dirtied"}:
 *                                   the newest body wins on the deterministic id; a claimed row (claim_state 'claimed',
 *                                   its lease live or lapsed and unswept; nexus-7h2jj) is marked dirty and a live holder's
 *                                   ack returns it to available instead of consuming it. A plain out (no mode)
 *                                   keeps the {"id": ...} response.
 *   POST /v1/tuples/rd              {subspace, keys_pattern?, n?, since?, timeout_s?, order?} -&gt; {"tuples": [...], "order"?, "limit"?}
 *   POST /v1/tuples/rdp             {subspace, keys_pattern?, n?, since?, order?} -&gt; {"tuples": [...], "order"?, "limit"?}
 *                                   order (bead nexus-kp5q3): "asc" (default) or "desc". desc returns the
 *                                   NEWEST n rows strictly after since, newest first, and echoes
 *                                   "order":"desc" -- the client's capability signal, since an engine that
 *                                   predates the field ignores it and answers ascending with no echo -- and
 *                                   "limit", the row limit the read ran with (n clamped to the read cap), so
 *                                   a page short of n is known to be either the whole subspace or cap-trimmed.
 *                                   An ascending response carries neither key. Any other order is a 400.
 *   POST /v1/tuples/wait            {subspaces: [{subspace, keys_pattern?, n?, since?, announce?}, ...], timeout_s?}
 *                                   announce: {interval_s, max, subscriber?, waiter?} -- subscriber (bead nexus-q82tk)
 *                                   keys the stamp per reader in nexus.tuple_deliveries; absent, the stamp
 *                                   is the row's own announced_at/announce_count (bead nexus-vsipz); waiter
 *                                   (bead nexus-rxuiq) is the reader's supersession token, newest wins;
 *                                   since alongside a row-level announce (no subscriber) is refused -- alongside
 *                                   a PER-SUBSCRIBER announce (bead nexus-n36sw) it is honoured as a subscriber
 *                                   start watermark and {@code created_at} alone is enough ({@code id} may be
 *                                   omitted; the general rd/rdp since still requires both)
 *                                    -&gt; {"results": [{"subspace", "tuples": [...], "subscriber"?, "superseded"?}, ...]}
 *                                    subscriber echoes the announce.subscriber the engine honoured (nexus-q82tk);
 *                                    superseded:true means a newer waiter owns the spec, nothing was stamped
 *                                    (RDR-211 Phase 1 Step 1, bead nexus-rplay.4 -- a multi-subspace {@code rd};
 *                                    parks with NO claimant, one global slot regardless of subspace count; a
 *                                    subspace with no match is simply absent from "results", never present
 *                                    with an empty "tuples" list; see {@link TupleRepository#waitAny})
 *   POST /v1/tuples/in              {subspace, keys_pattern, claimant, lease_s?, timeout_s?} -&gt; {"tuple": ..|null, "claim_id": ..|null}
 *   POST /v1/tuples/inp             {subspace, keys_pattern, claimant, lease_s?} -&gt; same shape as /in
 *   POST /v1/tuples/ack             {claim_id, claimant, reply?{subspace, keys, dims?, body?, ttl_seconds?}}
 *                                   -&gt; {"acked": true, "reply_id": "&lt;hex&gt;"|null}
 *   POST /v1/tuples/nack            {claim_id, claimant, retry_after_s?, dead?} -&gt; {"nacked": true}
 *                                   retry_after_s (bead nexus-5r2sc.2.1): optional whole seconds, validated as delay_s;
 *                                   the task returns to available but cannot be claimed until now() + retry_after_s
 *                                   on the database clock. The attempt counts as it does without the field; a
 *                                   dead-lettering nack ignores it.
 *                                   dead (bead nexus-5r2sc.2.3, RDR-235 E4): optional boolean, default false; a
 *                                   non-boolean value is a 400. true dead-letters the claim at once (the attempt
 *                                   counted, claim log nack then dead), and wins over retry_after_s; on a row
 *                                   replaced while claimed (dirty) it requeues the new body instead, attempts 0,
 *                                   claim log nack only (nexus-7rwaj).
 *   POST /v1/tuples/renew           {claim_id, claimant, lease_s} -&gt; {"lease_until": "&lt;ISO-8601&gt;"}
 *   POST /v1/tuples/release         {claim_id, claimant} -&gt; {"released": true}
 *   GET  /v1/tuples/registry        ?doc=1 -&gt; {"digest", "sources", "templates": [...]}
 *                                   {@code doc=1} (bead nexus-mdbds.2.12, RDR-239 S4 Q1 = B) adds each template's
 *                                   {@code doc} block (summary, writers, readers, fields, body, example, see_also;
 *                                   only the parts it declares) to the template object; a template with no doc
 *                                   block has no {@code doc} key either way. Without {@code doc=1} (the default,
 *                                   and any other value) no template carries {@code doc}, so the hot callers see the
 *                                   response they always did. The digest is the same either way and covers doc
 *                                   (S4 Q2 = A).
 *   GET  /v1/tuples/subspace_list   ?prefix=&amp;limit=&amp;after= -&gt; {"subspaces": [...], "next_cursor"?: "&lt;subspace&gt;"}
 *                                   each subspace is a census {subspace, total, available, claimed, dead, consumed,
 *                                   expired_unpurged, oldest_created_at, newest_created_at, lapsed, delayed,
 *                                   oldest_claimable_created_at, template}; {@code template} (nexus-mdbds.2.13)
 *                                   is the name of the template the subspace resolves to, e.g.
 *                                   {@code board/ci/<topic>}, null when none does
 *   GET  /v1/tuples/subspace_stats  ?subspace= -&gt; the same census object for one subspace
 *   GET  /v1/tuples/park_stats      -&gt; {max_global, max_per_claimant, global_in_use, refused_global,
 *                                        refused_claimant, board_read_park_cap, per_claimant: {claimant: slots}}
 *                                       (board_read_park_cap, RDR-264 Step 5: refusals by the per-bearer limit)
 *                                       (RDR-211 Phase 1 Step 1, bead nexus-rplay.7 -- process-wide counters,
 *                                       never per-tenant; see {@link TupleRepository#parkStats})
 * </pre>
 *
 * <p>{@code lease_s} on {@code /in}/{@code /inp} is OPTIONAL (nexus-xapt8,
 * additive): omitted, it falls through to the matched template's own {@code
 * take.default_lease_seconds}; a template with no default configured refuses
 * exactly as an explicit missing {@code lease_s} always has (a {@code
 * SchemaViolation}, not a bare 400). The max-lease and expiry clamps apply
 * unchanged either way.
 *
 * <p>{@code subspace_list}'s {@code limit}/{@code after} are OPTIONAL and
 * ADDITIVE (nexus-xapt8): omitted, the response is every matching subspace
 * with no {@code next_cursor} -- byte-identical to the pre-paging response
 * shape. {@code after} is a subspace-name cursor (the last subspace name
 * from a prior truncated page); results are ordered by subspace name.
 *
 * <p>A tuple's {@code id} and a {@code since} cursor's id half are lowercase
 * hex on the wire (the RDR-086 chunk-identity convention this repo already
 * uses at every other bytea-identity boundary); {@code keys}/{@code dims}
 * are plain JSON objects of string values.
 *
 * <p>Errors: the fifteen RDR-205/RDR-211/RDR-235/RDR-264-family typed errors ({@link TupleException} and its
 * subtypes) are caught ahead of the generic ladder and rendered as {@code
 * {"error": "<code>", "detail": "<message>"}} at each exception's own
 * {@link TupleException#httpStatus()} — {@code BoardReadParkCap} (RDR-264 Step 5) additionally
 * carries the (always-empty, by construction) probe-result shape the endpoint would otherwise
 * have returned: {@code "tuples": []} for {@code /rd}, {@code "results": []} for {@code /wait}.
 * ({@code ParkCapExceeded}'s javadoc says the same of itself, but it has never been rendered
 * that way: it falls to the generic rendering.) {@code
 * IllegalArgumentException} (malformed request body) maps to 400, same as
 * every other handler in this package; anything else falls through to
 * {@link HttpUtil#sendTypedDbError}.
 *
 * <p>All endpoints require {@code Authorization: Bearer <token>} and
 * {@code X-Nexus-Tenant}.
 */
public final class TupleHandler implements HttpHandler {

    private static final Logger log = LoggerFactory.getLogger(TupleHandler.class);

    static final ObjectMapper MAPPER = new ObjectMapper()
            .registerModule(new JavaTimeModule())
            .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
            .configure(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES, false)
            .setSerializationInclusion(JsonInclude.Include.ALWAYS);

    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() {
    };
    private static final HexFormat HEX = HexFormat.of();

    /**
     * nexus-r3ur5: the ONLY template a board-ci-scoped credential may write to
     * via {@code /out}. Matched against {@link TupleRepository#resolveTemplateName}'s
     * result, never the raw subspace string (the template pins the shape, the
     * subspace's own {@code <topic>} segment varies per caller).
     */
    private static final String BOARD_CI_TEMPLATE_NAME = "board/ci/<topic>";

    private final TupleRepository repo;
    /** RDR-253 Step 2: the ownership and generation checks of the owner's mailbox claims. */
    private final IdentityFence fence;
    private final dev.nexus.service.board.OwnerOutHook ownerHook;
    private final dev.nexus.service.board.AckIdentity ackIdentity;

    public TupleHandler(TupleRepository repo, IdentityFence fence) {
        this(repo, fence, dev.nexus.service.board.OwnerOutHook.NONE);
    }

    /** {@code ownerHook} runs after a committed write has been answered (RDR-252's owner stamper); it never throws. */
    public TupleHandler(TupleRepository repo, IdentityFence fence, dev.nexus.service.board.OwnerOutHook ownerHook) {
        this(repo, fence, ownerHook, dev.nexus.service.board.AckIdentity.NONE);
    }

    /** {@code ackIdentity} names the identity an ack to a {@code --owner} topic is stamped with (RDR-252, nexus-igea9.4). */
    public TupleHandler(TupleRepository repo, IdentityFence fence, dev.nexus.service.board.OwnerOutHook ownerHook,
                        dev.nexus.service.board.AckIdentity ackIdentity) {
        this.ackIdentity = ackIdentity;
        this.ownerHook = ownerHook;
        this.repo = repo;
        this.fence = fence;
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        String tenant = RequestContext.tenant();
        if (tenant == null) {
            HttpUtil.send(exchange, 500, "{\"error\":\"internal: tenant not set\"}");
            return;
        }

        String path = exchange.getRequestURI().getPath();
        String op = path.replaceFirst("^/v1/tuples", "");
        String method = exchange.getRequestMethod().toUpperCase(Locale.ROOT);

        // nexus-r3ur5 (defense in depth; AuthFilter's exact-path-and-method choke
        // point is the primary enforcement, and on every deployed route it fires
        // first so this branch is normally unreachable over HTTP — same posture as
        // TokenAdminHandler's mint/data guard). A board-ci-scoped credential may
        // call ONLY /out; every other tuples op (rd, in, ack, registry, ...) is
        // refused here too, so a future route wired ahead of the filter, or a
        // direct-dispatch test, still holds.
        if (TokenStore.SCOPE_BOARD_CI.equals(RequestContext.scope()) && !"/out".equals(op)) {
            log.debug("event=tuples_handler_denied op={} reason=board_ci_scope_op_forbidden", op);
            HttpUtil.send(exchange, 403,
                    "{\"error\":\"forbidden: a 'board-ci'-scoped credential may only call out\"}");
            return;
        }

        // RDR-264 Step 5 (defense in depth layer 2; AuthFilter's BoardReadGuard.admitsRequest is the primary): a board-read
        // credential may POST /rd and /wait and nothing else, and its key is the credentialHash of the Principal, never an
        // exchange attribute (those live on the shared HttpContext, so concurrent requests race on them). A missing hash is a
        // refusal, not a call that skips the count. The body is judged where it is read, in handleRd and handleWait.
        final String boardReadKey = TokenStore.SCOPE_BOARD_READ.equals(RequestContext.scope())
                ? RequestContext.credentialHash() : null;
        if (TokenStore.SCOPE_BOARD_READ.equals(RequestContext.scope())
                && (boardReadKey == null || !"POST".equals(method) || !("/rd".equals(op) || "/wait".equals(op)))) {
            refuseBoardRead(exchange, op, boardReadKey == null ? "no_credential_hash" : "op_forbidden");
            return;
        }

        try {
            switch (op) {
                case "/out" -> handleOut(exchange, tenant, method);
                case "/rd" -> handleRd(exchange, tenant, method, boardReadKey);
                case "/rdp" -> handleRdp(exchange, tenant, method);
                case "/mailbox_peek" -> handleMailboxPeek(exchange, tenant, method);
                case "/wait" -> handleWait(exchange, tenant, method, boardReadKey);
                case "/in" -> handleIn(exchange, tenant, method);
                case "/inp" -> handleInp(exchange, tenant, method);
                case "/ack" -> handleAck(exchange, tenant, method);
                case "/nack" -> handleNack(exchange, tenant, method);
                case "/renew" -> handleRenew(exchange, tenant, method);
                case "/release" -> handleRelease(exchange, tenant, method);
                case "/registry" -> handleRegistry(exchange, method);
                case "/subspace_list" -> handleSubspaceList(exchange, tenant, method);
                case "/subspace_stats" -> handleSubspaceStats(exchange, tenant, method);
                case "/park_stats" -> handleParkStats(exchange, method);
                default -> HttpUtil.send(exchange, 404, "{\"error\":\"unknown tuples op: " + op + "\"}");
            }
        } catch (dev.nexus.service.db.TenantResetException e) {
            // nexus-0bl77: a parked wait whose tenant the test-only reset route just reset; not a TupleException.
            log.info("event=tuples_handler_tenant_reset op={}", op);
            HttpUtil.send(exchange, e.httpStatus(),
                    "{\"error\":" + HttpUtil.jsonString(e.code())
                            + ",\"detail\":" + HttpUtil.jsonString(e.getMessage()) + "}");
        } catch (dev.nexus.service.db.IdentityException e) {
            IdentityFence.refuse(exchange, e);
        } catch (TupleException e) {
            log.warn("event=tuples_handler_typed_error op={} code={} detail={}", op, e.code(), e.getMessage());
            HttpUtil.send(exchange, e.httpStatus(),
                    "{\"error\":" + HttpUtil.jsonString(e.code())
                            + ",\"detail\":" + HttpUtil.jsonString(e.getMessage()) + "}");
        } catch (IllegalArgumentException e) {
            HttpUtil.send(exchange, 400, "{\"error\":" + HttpUtil.jsonString(e.getMessage()) + "}");
        } catch (Exception e) {
            if (!HttpUtil.sendTypedDbError(exchange, e, log, "tuples_handler", "op=" + op)) {
                log.error("event=tuples_handler_error op={} error={}", op, e.getMessage(), e);
                HttpUtil.send(exchange, 500, "{\"error\":\"internal server error\"}");
            }
        }
    }

    // ── out ──────────────────────────────────────────────────────────────────

    @SuppressWarnings("unchecked")
    private void handleOut(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        String subspace = requireString(body, "subspace");
        // RDR-264 Step 3: an engine-only template is not a client's to write, whatever the credential; judged first,
        // so a board-ci token gets this code and not the scope refusal below, which has none.
        String resolved = repo.resolveTemplateName(subspace);
        if (ReservedTemplateGuard.isReserved(resolved)) {
            log.info("event=tuples_out_denied subspace={} reason=reserved_template", subspace);
            HttpUtil.send(ex, 403, ReservedTemplateGuard.refusalBody(resolved));
            return;
        }
        // nexus-r3ur5: a board-ci-scoped credential may write ONLY the
        // board/ci/<topic> template — the security-critical narrowing this scope
        // exists for. Checked by the RESOLVED template name, not the raw subspace
        // string, so e.g. board/nexus-dev (the two-segment board/<topic> template)
        // is refused exactly like an unrelated subspace such as mailbox/<addr>.
        if (TokenStore.SCOPE_BOARD_CI.equals(RequestContext.scope())
                && !BOARD_CI_TEMPLATE_NAME.equals(repo.resolveTemplateName(subspace))) {
            log.debug("event=tuples_out_denied subspace={} reason=board_ci_scope_template_forbidden",
                    subspace);
            HttpUtil.send(ex, 403, "{\"error\":\"forbidden: a 'board-ci'-scoped credential may only "
                    + "write the board/ci/<topic> template\"}");
            return;
        }
        Map<String, String> keys = stringMap((Map<String, Object>) body.get("keys"));
        // RDR-252 Step 1: within board/ci/<topic>, the --owner and --push topics are not the adapter's. The topic
        // judged is the one written, so the subspace's segment and keys.topic are both checked (BoardCiGuard).
        String ciRefusal = TokenStore.SCOPE_BOARD_CI.equals(RequestContext.scope())
                ? BoardCiGuard.refusal(subspace, keys) : null;
        if (ciRefusal != null) {
            log.debug("event=tuples_out_denied subspace={} reason=board_ci_scope_topic_forbidden", subspace);
            HttpUtil.send(ex, 403, "{\"error\":" + HttpUtil.jsonString("forbidden: a 'board-ci'-scoped credential may "
                    + "not write this board/ci topic: " + ciRefusal) + "}");
            return;
        }
        Map<String, String> dims = stringMap((Map<String, Object>) body.get("dims"));
        // RDR-252 S3: from=engine on the board is the stamper's own mark (it writes through the repository, not this
        // route), so no client write may carry it, whatever its scope.
        if (BOARD_CI_TEMPLATE_NAME.equals(repo.resolveTemplateName(subspace))) {
            String reserved = BoardCiGuard.reservedDimRefusal(dims);
            if (reserved != null) {
                log.info("event=tuples_out_denied subspace={} reason=reserved_dim", subspace);
                HttpUtil.send(ex, 403, "{\"error\":" + HttpUtil.jsonString(reserved) + ",\"code\":\"reserved_dim\"}");
                return;
            }
        }
        // nexus-fetre (F3 step 2, JDR-002): sender_session is a server-written fact. It comes
        // ONLY from what AuthFilter resolved, never from the request body (a "sender_session" body
        // field is not read), and its absence is not a refusal. RDR-253 Step 2: with an identity
        // token it is the session id of the identity's newest binding row under the token's
        // generation (IdentityFence.senderSession); otherwise the minted session's, as before.
        // A send is not a fenced operation: it is open to any caller, token or none. Its one check is of the target
        // (nexus-7zu1h): mail to an identity the engine has no record of is refused, since nobody can claim it.
        fence.mailboxTarget(tenant, subspace);
        String senderSession = fence.senderSession(tenant);
        // RDR-252 (nexus-igea9.4): an ack on --owner has its from set to the identity the owner decision counts this
        // stamp for (the session index's, a delegated one as its parent), whatever the client typed.
        if (BOARD_CI_TEMPLATE_NAME.equals(repo.resolveTemplateName(subspace)) && BoardCiGuard.isOwnerAck(subspace, dims)) {
            dims = BoardCiGuard.stampAckFrom(subspace, dims, ackIdentity.of(tenant, senderSession));
        }
        String tupleBody = (String) body.get("body");
        String nonce = (String) body.get("nonce");
        Long ttlSeconds = wholeSecondsOrNull("ttl_seconds", body.get("ttl_seconds"));
        // nexus-5r2sc.2.1 (RDR-235 E1): optional, whole seconds. Range checks live in the repository.
        Long delaySeconds = wholeSecondsOrNull("delay_s", body.get("delay_s"));
        // nexus-5r2sc.2.2 (RDR-235 E4): absent or "replace" only. The value is not echoed back.
        Object modeRaw = body.get("mode");
        if (modeRaw != null && !"replace".equals(modeRaw)) {
            throw new SchemaViolationException("mode", "must be absent or \"replace\"");
        }

        if (modeRaw != null) {
            var res = repo.outReplace(tenant, subspace, keys, dims, tupleBody, nonce, ttlSeconds, senderSession,
                    delaySeconds);
            try {
                HttpUtil.send(ex, 200, "{\"id\":" + HttpUtil.jsonString(HEX.formatHex(res.id()))
                        + ",\"outcome\":" + HttpUtil.jsonString(res.outcome().wire()) + "}");
            } finally {
                ownerHook.afterOut(tenant, subspace, dims, tupleBody);   // committed row: stamp even if the answer fails
            }
            return;
        }
        byte[] id = repo.out(tenant, subspace, keys, dims, tupleBody, nonce, ttlSeconds, senderSession,
                delaySeconds);
        try {
            HttpUtil.send(ex, 200, "{\"id\":" + HttpUtil.jsonString(HEX.formatHex(id)) + "}");
        } finally {
            ownerHook.afterOut(tenant, subspace, dims, tupleBody);   // RDR-252: after the answer attempt, even if it throws
        }
    }

    // ── rd / rdp ─────────────────────────────────────────────────────────────

    @SuppressWarnings("unchecked")
    private void handleRd(HttpExchange ex, String tenant, String method, String boardReadKey) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        if (boardReadKey != null && !BoardReadGuard.admitsTupleBody("/rd", body)) {
            refuseBoardRead(ex, "/rd", "body_forbidden");
            return;
        }
        String subspace = requireString(body, "subspace");
        Map<String, String> pattern = stringMap((Map<String, Object>) body.get("keys_pattern"));
        int n = intOrDefault("n", body.get("n"), 1);
        long timeoutS = longOrDefault("timeout_s", body.get("timeout_s"), 0);
        TupleRepository.ReadCursor since = readCursor(body.get("since"));
        TupleRepository.ReadOrder order = readOrder(body.get("order"));

        List<TupleRepository.TupleRow> rows;
        try {
            rows = repo.rd(tenant, subspace, pattern, n, since, timeoutS, order, boardReadKey);
        } catch (BoardReadParkCapException e) {
            sendParkRefusal(ex, e, tuplesBody(List.of(), order, n));   // the empty probe of /rd, beside the error
            return;
        }
        HttpUtil.send(ex, 200, renderTuples(rows, order, n));
    }

    /** RDR-264 Step 5: the 403 of a board-read credential, naming the scope. */
    private static void refuseBoardRead(HttpExchange ex, String op, String reason) throws IOException {
        log.debug("event=tuples_handler_denied op={} reason=board_read_{}", op, reason);
        HttpUtil.send(ex, 403, BoardReadGuard.REFUSAL_BODY);
    }

    /** RDR-264 Step 5: a 429 that carries the empty probe the call would have returned, with {@code error} and {@code detail}. */
    private void sendParkRefusal(HttpExchange ex, TupleException e, Map<String, Object> emptyProbe) throws IOException {
        log.warn("event=tuples_handler_typed_error code={} detail={}", e.code(), e.getMessage());
        Map<String, Object> out = new LinkedHashMap<>(emptyProbe);
        out.put("error", e.code());
        out.put("detail", e.getMessage());
        HttpUtil.send(ex, e.httpStatus(), MAPPER.writeValueAsString(out));
    }

    @SuppressWarnings("unchecked")
    private void handleRdp(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        String subspace = requireString(body, "subspace");
        Map<String, String> pattern = stringMap((Map<String, Object>) body.get("keys_pattern"));
        int n = intOrDefault("n", body.get("n"), 1);
        TupleRepository.ReadCursor since = readCursor(body.get("since"));
        TupleRepository.ReadOrder order = readOrder(body.get("order"));

        List<TupleRepository.TupleRow> rows = repo.rdp(tenant, subspace, pattern, n, since, order);
        HttpUtil.send(ex, 200, renderTuples(rows, order, n));
    }

    // ── mailbox_peek (RDR-268 Step 3) ─────────────────────────────────────────

    /** The most references one peek returns: one read window. */
    static final int MAILBOX_PEEK_WINDOW = 8;

    /** Test seam: runs between the read and the second owner check of {@code mailbox_peek}, so a test can rebind or end the seat there. */
    private static volatile Runnable testOnlyMailboxPeekAfterRead;

    public static void setTestOnlyMailboxPeekAfterRead(Runnable hook) {
        testOnlyMailboxPeekAfterRead = hook;
    }

    /**
     * {@code POST /v1/tuples/mailbox_peek}: the caller's own mailbox, read without claiming anything. The mailbox
     * and the recipient come from the identity token, never from the body: the only field the body may carry is
     * {@code since} (the {@code created_at} and {@code id} of the last reference already shown, which the read moves
     * past; RDR-268 OQ4), and any other field, a {@code subspace} or a {@code timeout_s} included, is a 400. The route
     * never parks. It returns references only ({@code id}, {@code created_at}, the claimed {@code from} and the
     * {@code sender_session}), never a body. The owner checks run before the read and again after it, and a refusal
     * the second time discards the references; a change that commits after the second check can overlap the send.
     * Generic {@code /rd}, {@code /rdp} and {@code /wait} stay tenant-scoped and are not touched.
     */
    @SuppressWarnings("unchecked")
    private void handleMailboxPeek(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        for (String key : body.keySet()) {
            if (!"since".equals(key)) {
                throw new IllegalArgumentException("mailbox_peek reads the caller's own mailbox and takes only 'since', not '"
                        + key + "'");
            }
        }
        TupleRepository.ReadCursor since = readCursor(body.get("since"));
        String owner = fence.requireMailboxReader(ex, tenant);
        List<TupleRepository.TupleRow> rows = repo.rdp(tenant, "mailbox/" + owner, Map.of("to", owner),
                MAILBOX_PEEK_WINDOW, since, TupleRepository.ReadOrder.ASC);
        List<Map<String, Object>> refs = new ArrayList<>(rows.size());
        for (TupleRepository.TupleRow row : rows) {
            Map<String, Object> ref = new LinkedHashMap<>();
            ref.put("id", HEX.formatHex(row.id()));
            ref.put("created_at", row.createdAt());
            ref.put("from", row.dims() == null ? null : row.dims().get("from"));
            ref.put("sender_session", row.senderSession());
            refs.add(ref);
        }
        String buffered = MAPPER.writeValueAsString(Map.of("messages", refs));
        Runnable afterRead = testOnlyMailboxPeekAfterRead;
        if (afterRead != null) {
            afterRead.run();
        }
        fence.requireMailboxReader(ex, tenant);   // a fresh snapshot, immediately before the response is made visible
        HttpUtil.send(ex, 200, buffered);
    }

    // ── wait (multiplexed rd, RDR-211 Phase 1 Step 1, bead nexus-rplay.4) ──────

    /**
     * {@code POST /v1/tuples/wait}: see this class's own route-table javadoc above
     * and {@link TupleRepository#waitAny} for the full contract. {@code subspaces}
     * is required and non-empty (refused as a plain 400 {@code IllegalArgumentException}
     * before the request ever reaches {@link TupleRepository#waitAny}, same mapping
     * every other missing-required-field case in this handler uses); the per-entry
     * cap ({@link TupleRepository#MAX_WAIT_SUBSPACES}) and per-subspace/pattern
     * validation are {@code waitAny}'s own {@code SchemaViolation}/{@code
     * UnknownSubspace} refusals, not re-checked here.
     */
    @SuppressWarnings("unchecked")
    private void handleWait(HttpExchange ex, String tenant, String method, String boardReadKey) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        if (boardReadKey != null && !BoardReadGuard.admitsTupleBody("/wait", body)) {
            refuseBoardRead(ex, "/wait", "body_forbidden");
            return;
        }
        Object rawSpecs = body.get("subspaces");
        if (!(rawSpecs instanceof List<?> rawList) || rawList.isEmpty()) {
            throw new IllegalArgumentException("subspaces required");
        }
        List<TupleRepository.WaitSpec> specs = new ArrayList<>(rawList.size());
        for (Object rawSpec : rawList) {
            if (!(rawSpec instanceof Map)) {
                throw new SchemaViolationException("subspaces", "each entry must be an object");
            }
            Map<String, Object> spec = (Map<String, Object>) rawSpec;
            String subspace = requireString(spec, "subspace");
            Map<String, String> pattern = stringMap((Map<String, Object>) spec.get("keys_pattern"));
            int n = intOrDefault("n", spec.get("n"), 1);
            TupleRepository.WaitSpec.Announce announce = readAnnounce(spec.get("announce"));
            // RDR-264 Phase 1 review (CR-S1): an announce stamps the rows it returns (announced_at and announce_count,
            // or a tuple_deliveries row), a write to the template, so an engine-only template refuses it as out does.
            if (announce != null) {
                String resolved = repo.resolveTemplateName(subspace);
                if (ReservedTemplateGuard.isReserved(resolved)) {
                    log.info("event=tuples_wait_denied subspace={} reason=reserved_template", subspace);
                    HttpUtil.send(ex, 403, ReservedTemplateGuard.refusalBody(resolved));
                    return;
                }
            }
            // bead nexus-n36sw: a per-subscriber announce (a board arm) honours since
            // as a bare created_at watermark -- the client (SubscriptionSet) records
            // only the topic's subscribe TIME, never a tuple id to pair it with, so
            // the general readCursor()'s both-fields-required parse would silently
            // drop it. Every other spec keeps the strict parse: rd/rdp's own since and
            // a row-level announce's refusal both depend on a missing id meaning "no
            // cursor", not "cursor with an absent id".
            TupleRepository.ReadCursor since = (announce != null && announce.perSubscriber())
                    ? readSinceWatermark(spec.get("since"))
                    : readCursor(spec.get("since"));
            specs.add(new TupleRepository.WaitSpec(subspace, pattern, n, since, announce));
        }
        long timeoutS = longOrDefault("timeout_s", body.get("timeout_s"), 0);

        List<TupleRepository.WaitResult> results;
        try {
            results = repo.waitAny(tenant, specs, timeoutS, boardReadKey);
        } catch (BoardReadParkCapException e) {
            sendParkRefusal(ex, e, Map.of("results", List.of()));   // the empty probe of /wait, beside the error
            return;
        }
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("results", results.stream().map(this::renderWaitResult).toList());
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(out));
    }

    private Map<String, Object> renderWaitResult(TupleRepository.WaitResult r) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", r.subspace());
        m.put("tuples", r.tuples().stream().map(this::renderTuple).toList());
        if (r.subscriber() != null) {
            // bead nexus-q82tk: the subscriber this engine honoured for the spec,
            // additive; absent whenever the spec carried none.
            m.put("subscriber", r.subscriber());
        }
        if (r.superseded()) {
            // bead nexus-rxuiq: a newer waiter owns this spec; additive, absent otherwise.
            m.put("superseded", true);
        }
        return m;
    }

    // ── in / inp ─────────────────────────────────────────────────────────────

    @SuppressWarnings("unchecked")
    private void handleIn(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        String subspace = requireString(body, "subspace");
        Map<String, String> pattern = stringMap((Map<String, Object>) body.get("keys_pattern"));
        String claimant = requireString(body, "claimant");
        fence.mailboxClaim(ex, tenant, subspace);
        Long leaseS = wholeSecondsOrNull("lease_s", body.get("lease_s"));
        long timeoutS = longOrDefault("timeout_s", body.get("timeout_s"), 0);

        Optional<TupleRepository.ClaimedTuple> result = repo.in(tenant, subspace, pattern, claimant, leaseS, timeoutS);
        if (result.isPresent() && timeoutS > 0) {
            // RDR-253: the claim may have waited minutes, and the seat may have changed hands meanwhile. Check the
            // fence again; a refused claim is handed back (a release counts no attempt) and the refusal is the answer.
            try {
                fence.mailboxClaim(ex, tenant, subspace);
            } catch (dev.nexus.service.db.IdentityException e) {
                try {
                    repo.release(tenant, result.get().claimId(), claimant);
                } catch (RuntimeException re) {
                    log.warn("event=identity_fence_release_failed tenant={} subspace={} error={}", tenant, subspace,
                        re.getMessage());
                }
                throw e;
            }
        }
        HttpUtil.send(ex, 200, renderClaim(result));
    }

    @SuppressWarnings("unchecked")
    private void handleInp(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        String subspace = requireString(body, "subspace");
        Map<String, String> pattern = stringMap((Map<String, Object>) body.get("keys_pattern"));
        String claimant = requireString(body, "claimant");
        fence.mailboxClaim(ex, tenant, subspace);
        // nexus-xapt8: optional, same as /in (below the handler layer both
        // route through TupleRepository.claimOnce, which resolves an absent
        // lease_s against the template's take.default_lease_seconds) --
        // kept symmetric with /in rather than leaving the probe form as the
        // one endpoint that still hard-requires it.
        Long leaseS = wholeSecondsOrNull("lease_s", body.get("lease_s"));

        Optional<TupleRepository.ClaimedTuple> result = repo.inp(tenant, subspace, pattern, claimant, leaseS);
        HttpUtil.send(ex, 200, renderClaim(result));
    }

    // ── ack / nack ───────────────────────────────────────────────────────────

    private void handleAck(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        String claimId = requireString(body, "claim_id");
        String claimant = requireString(body, "claimant");
        fence.mailboxClaimById(ex, tenant, claimId);
        TupleRepository.ReplySpec reply = parseReply(body.get("reply"));
        String replyTemplate = reply == null ? null : repo.resolveTemplateName(reply.subspace());
        if (ReservedTemplateGuard.isReserved(replyTemplate)) {   // RDR-264 Step 3: refused before repo.ackWithReply, so the claim stays
            log.info("event=tuples_ack_denied subspace={} reason=reserved_template", reply.subspace());
            HttpUtil.send(ex, 403, ReservedTemplateGuard.refusalBody(replyTemplate));
            return;
        }
        if (reply != null && BOARD_CI_TEMPLATE_NAME.equals(repo.resolveTemplateName(reply.subspace()))) {
            String reserved = BoardCiGuard.reservedDimRefusal(reply.dims());   // a reply is a client write too
            if (reserved != null) {
                log.info("event=tuples_ack_denied subspace={} reason=reserved_dim", reply.subspace());
                HttpUtil.send(ex, 403, "{\"error\":" + HttpUtil.jsonString(reserved) + ",\"code\":\"reserved_dim\"}");
                return;
            }
        }
        // nexus-7zu1h: a reply to an identity the engine has no record of is refused before the ack, so the claim stays.
        if (reply != null) {
            fence.mailboxTarget(tenant, reply.subspace());
        }
        // nexus-g2ckl: a reply is stamped with the acker's session, as out stamps its rows (an identity
        // token's current session, else the minted one); never read from the body.
        String senderSession = fence.senderSession(tenant);
        if (reply != null && BOARD_CI_TEMPLATE_NAME.equals(repo.resolveTemplateName(reply.subspace()))
            && BoardCiGuard.isOwnerAck(reply.subspace(), reply.dims())) {
            Map<String, String> stamped = BoardCiGuard.stampAckFrom(reply.subspace(), reply.dims(), ackIdentity.of(tenant, senderSession));
            if (stamped != reply.dims()) {
                reply = new TupleRepository.ReplySpec(reply.subspace(), reply.keys(), stamped, reply.body(), reply.ttlSeconds());
            }
        }
        byte[] replyId = repo.ackWithReply(tenant, claimId, claimant, reply, senderSession);
        HttpUtil.send(ex, 200, "{\"acked\":true,\"reply_id\":"
                + (replyId == null ? "null" : HttpUtil.jsonString(HEX.formatHex(replyId)))
                + "}");
    }

    /**
     * The optional {@code reply} object on {@code POST /v1/tuples/ack}: the fields
     * {@code out} accepts, MINUS the nonce (RDR-206 Phase 1 Step 2).
     *
     * <p>A {@code nonce} key here is REFUSED rather than ignored. The engine sets a
     * reply's nonce to {@code hex(consumed request id)}, which makes the reply's id a
     * function of the request it answers, and no caller, tool or flag carries one (Sam's decision
     * 2026-09-11). Silently dropping a supplied nonce would leave a caller believing it
     * had chosen the reply's identity, which is exactly the kind of ignored input that
     * only surfaces as a mystery much later. {@code validateOut} cannot catch this: it
     * checks for a nonce that is MISSING, and nothing there rejects an extra one. This
     * is also the only layer where "absent" and "explicitly supplied" are still
     * distinguishable, since the repository is handed a record that has no nonce field
     * at all.
     */
    @SuppressWarnings("unchecked")
    private TupleRepository.ReplySpec parseReply(Object raw) {
        if (raw == null) {
            return null;
        }
        if (!(raw instanceof Map)) {
            throw new SchemaViolationException("reply", "must be an object");
        }
        Map<String, Object> r = (Map<String, Object>) raw;
        if (r.containsKey("nonce")) {
            throw new SchemaViolationException("reply.nonce",
                    "must not be supplied: the engine sets a reply's nonce to the id of the "
                    + "request it answers, so the reply's id follows from that request");
        }
        return new TupleRepository.ReplySpec(
                requireString(r, "subspace"),
                stringMap((Map<String, Object>) r.get("keys")),
                stringMap((Map<String, Object>) r.get("dims")),
                (String) r.get("body"),
                wholeSecondsOrNull("reply.ttl_seconds", r.get("ttl_seconds")));
    }

    private void handleNack(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        fence.mailboxClaimById(ex, tenant, requireString(body, "claim_id"));
        // nexus-5r2sc.2.1 (RDR-235 E1): optional, whole seconds, read as lease_s is. Range checks
        // (negative, above retention) are the repository's SchemaViolation, answered 400 by the ladder.
        // nexus-5r2sc.2.3 (RDR-235 E4): dead is an optional JSON boolean; anything else is a 400, never
        // coerced ("yes", "true" and 1 are refused rather than guessed at).
        Object deadRaw = body.get("dead");
        if (deadRaw != null && !(deadRaw instanceof Boolean)) {
            throw new IllegalArgumentException("dead must be a boolean");
        }
        repo.nack(tenant, requireString(body, "claim_id"), requireString(body, "claimant"),
                wholeSecondsOrNull("retry_after_s", body.get("retry_after_s")), Boolean.TRUE.equals(deadRaw));
        HttpUtil.send(ex, 200, "{\"nacked\":true}");
    }

    /**
     * {@code POST /v1/tuples/renew} (RDR-206 Phase 1 Step 3). Extends a live claim's
     * lease; the response carries the resulting deadline, which may be EARLIER than
     * {@code now + lease_s} because a claim is clamped to its tuple's own expiry.
     * Serialised by {@code MAPPER}, whose {@code JavaTimeModule} renders it ISO-8601.
     *
     * <p>No new typed error: the four this can raise — ClaimNotFound, ClaimOwnership,
     * LeaseTooLong, SchemaViolation — already exist with their statuses.
     */
    private void handleRenew(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        fence.mailboxClaimById(ex, tenant, requireString(body, "claim_id"));
        var leaseUntil = repo.renew(tenant, requireString(body, "claim_id"),
                requireString(body, "claimant"), requireWholeSeconds(body, "lease_s"));
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(Map.of("lease_until", leaseUntil)));
    }

    /**
     * {@code POST /v1/tuples/release} (RDR-211 Phase 1 Step 1, bead nexus-rplay.2). A
     * hand-back that is NOT a failure: ends a live claim without counting an attempt.
     *
     * <p>No new typed error: the two this can raise -- ClaimNotFound, ClaimOwnership --
     * already exist with their statuses, the same reasoning {@link #handleRenew}'s own
     * javadoc gives.
     */
    private void handleRelease(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"POST".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"POST required\"}");
            return;
        }
        Map<String, Object> body = readBody(ex);
        fence.mailboxClaimById(ex, tenant, requireString(body, "claim_id"));
        repo.release(tenant, requireString(body, "claim_id"), requireString(body, "claimant"));
        HttpUtil.send(ex, 200, "{\"released\":true}");
    }

    // ── registry / census ────────────────────────────────────────────────────

    private void handleRegistry(HttpExchange ex, String method) throws IOException {
        if (!"GET".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"GET required\"}");
            return;
        }
        TemplateRegistry.Snapshot snap = repo.registry();
        // No guard for a malformed percent-escape: the JDK HttpServer rejects such a request line
        // (?x=%zz, ?x=%) with its own 400 before any handler runs, so parseQuery never sees one
        // (measured 2026-11-01, nexus-mdbds.2.14 L2; it was a 400 before this route read the query too).
        boolean withDoc = "1".equals(parseQuery(ex.getRequestURI()).get("doc"));
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("digest", snap.digest());
        out.put("sources", snap.sources());
        List<Map<String, Object>> templates =
                snap.templates().stream().map(t -> renderTemplate(t, withDoc)).toList();
        out.put("templates", templates);
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(out));
    }

    /**
     * nexus-em75s.36: a Phase 2 client learns a template's shape solely from this
     * response, so it must carry everything {@code out()} validates against — the
     * original omitted {@code dimensions} entirely (a client could not learn a
     * template's required dims) and {@code keys} carried no hint that a key's value
     * is pinned to a set. {@code key_values} is present only for templates that pin
     * at least one key (mirrors {@link TemplateRegistry}'s canonical-map digest
     * shape, which also omits it when empty).
     */
    private Map<String, Object> renderTemplate(TemplateSchema t, boolean withDoc) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", t.name());
        m.put("keys", t.keys());
        if (!t.keyValues().isEmpty()) {
            m.put("key_values", t.keyValues());
        }
        Map<String, Object> dims = new LinkedHashMap<>();
        for (var e : t.dimensions().entrySet()) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("type", e.getValue().type());
            d.put("values", e.getValue().values());
            d.put("required", e.getValue().required());
            dims.put(e.getKey(), d);
        }
        m.put("dimensions", dims);
        m.put("id_from", t.idFrom().wire());
        m.put("id_dims", t.idDims());
        Map<String, Object> take = new LinkedHashMap<>();
        take.put("enabled", t.take().enabled());
        take.put("default_lease_seconds", t.take().defaultLeaseSeconds());
        take.put("max_lease_seconds", t.take().maxLeaseSeconds());
        take.put("max_attempts", t.take().maxAttempts());
        m.put("take", take);
        m.put("retention_seconds", t.retentionSeconds());
        if (!t.retentionBySuffix().isEmpty()) {
            m.put("retention_by_suffix", new java.util.TreeMap<>(t.retentionBySuffix()));   // RDR-252: --owner rows live longer
        }
        if (t.maxBodyBytes() != null) {
            m.put("max_body_bytes", t.maxBodyBytes());
        }
        // nexus-rplay.17 (code-review-expert finding 1): lock/max_live_rows/
        // claim_log_ttl_seconds were entirely absent from this response, so a
        // Phase 2 client could never learn a template carries the lock flag or
        // either RDR-211 scale-limit ceiling -- this method's own javadoc says a
        // client learns a template's shape SOLELY from here. lock is a boolean
        // that is ALWAYS rendered (false is a real answer, not an absence);
        // max_live_rows/claim_log_ttl_seconds mirror max_body_bytes's existing
        // conditional above -- present only when the template declares one.
        m.put("lock", t.lock());
        if (t.maxLiveRows() != null) {
            m.put("max_live_rows", t.maxLiveRows());
        }
        if (t.claimLogTtlSeconds() != null) {
            m.put("claim_log_ttl_seconds", t.claimLogTtlSeconds());
        }
        if (t.replaceRestartsClock()) {
            m.put("replace_restarts_clock", true);   // RDR-265: present only when true, like retention_by_suffix
        }
        // nexus-mdbds.2.12 (RDR-239 S4 Q1 = B): doc rides only when the caller asked (?doc=1) and
        // the template declares one; the default response keeps the size the hot callers rely on.
        if (withDoc && t.doc() != null) {
            m.put("doc", renderDoc(t.doc()));
        }
        return m;
    }

    /**
     * A template's doc block as a plain JSON map in the RDR-239 field order (summary, writers,
     * readers, fields, body, example, see_also), each part present only when the block declares it.
     * The example is rendered exactly as the parser holds it (keys and dims already strings).
     */
    private static Map<String, Object> renderDoc(TemplateDoc d) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("summary", d.summary());
        if (d.writers() != null) {
            m.put("writers", d.writers());
        }
        if (d.readers() != null) {
            m.put("readers", d.readers());
        }
        if (d.fields() != null) {
            m.put("fields", d.fields());
        }
        if (d.body() != null) {
            m.put("body", d.body());
        }
        if (d.example() != null) {
            TemplateDoc.Example e = d.example();
            Map<String, Object> ex = new LinkedHashMap<>();
            ex.put("subspace", e.subspace());
            if (e.nonce() != null) {
                ex.put("nonce", e.nonce());
            }
            ex.put("keys", e.keys());
            ex.put("dims", e.dims());
            if (e.body() != null) {
                ex.put("body", e.body());
            }
            m.put("example", ex);
        }
        if (d.seeAlso() != null) {
            m.put("see_also", d.seeAlso());
        }
        return m;
    }

    private void handleSubspaceList(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"GET required\"}");
            return;
        }
        Map<String, String> q = parseQuery(ex.getRequestURI());
        String prefix = q.get("prefix");
        // nexus-xapt8: limit/after are OPTIONAL and additive -- absent, this
        // is exactly the pre-paging call (repo.subspaceListPage(tenant,
        // prefix, null, null) is what repo.subspaceList itself delegates to),
        // so an old client sending neither param sees the old response
        // shape verbatim (no "next_cursor" key at all).
        Integer limit = q.containsKey("limit") ? parseIntQueryParam(q.get("limit")) : null;
        String after = q.get("after");
        TupleRepository.SubspacePage page = repo.subspaceListPage(tenant, prefix, limit, after);
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("subspaces", page.items().stream().map(this::renderCensus).toList());
        if (page.nextCursor() != null) {
            out.put("next_cursor", page.nextCursor());
        }
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(out));
    }

    private static int parseIntQueryParam(String v) {
        try {
            return Integer.parseInt(v.trim());
        } catch (NumberFormatException e) {
            throw new SchemaViolationException("limit", "must be an integer");
        }
    }

    private void handleSubspaceStats(HttpExchange ex, String tenant, String method) throws IOException {
        if (!"GET".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"GET required\"}");
            return;
        }
        String subspace = parseQuery(ex.getRequestURI()).get("subspace");
        if (subspace == null || subspace.isBlank()) {
            HttpUtil.send(ex, 400, "{\"error\":\"subspace required\"}");
            return;
        }
        TupleRepository.SubspaceCensus census = repo.subspaceStats(tenant, subspace);
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(renderCensus(census)));
    }

    /**
     * {@code GET /v1/tuples/park_stats} (RDR-211 Phase 1 Step 1, bead
     * nexus-rplay.7). No tenant scoping -- mirrors {@link #handleRegistry}: the
     * counters {@link TupleRepository#parkStats} reports live on the JVM
     * process, not per-tenant, so there is nothing here to filter by {@code
     * X-Nexus-Tenant} even though the header is still required to reach this
     * handler at all (see {@link #handle}'s tenant resolution above).
     */
    private void handleParkStats(HttpExchange ex, String method) throws IOException {
        if (!"GET".equals(method)) {
            HttpUtil.send(ex, 405, "{\"error\":\"GET required\"}");
            return;
        }
        TupleRepository.ParkStats stats = repo.parkStats();
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("max_global", stats.maxGlobal());
        out.put("max_per_claimant", stats.maxPerClaimant());
        out.put("global_in_use", stats.globalInUse());
        out.put("refused_global", stats.refusedGlobal());
        out.put("refused_claimant", stats.refusedClaimant());
        out.put("board_read_park_cap", stats.refusedBoardRead());
        out.put("per_claimant", stats.perClaimant());
        HttpUtil.send(ex, 200, MAPPER.writeValueAsString(out));
    }

    private Map<String, Object> renderCensus(TupleRepository.SubspaceCensus c) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("subspace", c.subspace());
        m.put("total", c.total());
        m.put("available", c.available());
        m.put("claimed", c.claimed());
        m.put("dead", c.dead());
        m.put("consumed", c.consumed());
        m.put("expired_unpurged", c.expiredUnpurged());
        m.put("oldest_created_at", c.oldestCreatedAt());
        m.put("newest_created_at", c.newestCreatedAt());
        // Bead nexus-5fpkh: additive. Claims whose lease has passed but the lazy reclaim has
        // not yet released; a SUBSET of "claimed", which keeps counting them.
        m.put("lapsed", c.lapsed());
        // nexus-p909o (RDR-235): additive. "delayed" is the part of "available" still waiting out an
        // available_at (a retry or an out delay_s); "available" keeps counting it. The oldest created_at
        // among live unclaimed rows a claim could take now: null when there are none.
        m.put("delayed", c.delayed());
        m.put("oldest_claimable_created_at", c.oldestClaimableCreatedAt());
        // nexus-mdbds.2.13 (RDR-239): additive. The name of the template TemplateRegistry.resolve returns
        // for this subspace (e.g. "board/ci/<topic>"), JSON null when none resolves: a subspace_list row
        // can outlive its template. The key is always written. Appended last, so no existing field moves.
        m.put("template", repo.resolveTemplateName(c.subspace()));
        return m;
    }

    // ── rendering ────────────────────────────────────────────────────────────

    /** {@code order} and {@code limit} are echoed ONLY for a descending read: an
     *  ascending response stays byte-identical to what every released client
     *  already reads. {@code limit} is the row limit the read really ran with
     *  ({@link TupleRepository#readLimit}, the requested {@code n} clamped to the
     *  read cap), so a client can tell a page short of {@code n} because the
     *  subspace ran out from one the cap trimmed. */
    private String renderTuples(List<TupleRepository.TupleRow> rows,
                                TupleRepository.ReadOrder order, int n) throws IOException {
        return MAPPER.writeValueAsString(tuplesBody(rows, order, n));
    }

    private Map<String, Object> tuplesBody(List<TupleRepository.TupleRow> rows, TupleRepository.ReadOrder order, int n) {
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("tuples", rows.stream().map(this::renderTuple).toList());
        if (order == TupleRepository.ReadOrder.DESC) {
            out.put("order", "desc");
            out.put("limit", repo.readLimit(n));
        }
        return out;
    }

    private String renderClaim(Optional<TupleRepository.ClaimedTuple> result) throws IOException {
        Map<String, Object> out = new LinkedHashMap<>();
        if (result.isPresent()) {
            out.put("tuple", renderTuple(result.get().tuple()));
            out.put("claim_id", result.get().claimId());
        } else {
            out.put("tuple", null);
            out.put("claim_id", null);
        }
        return MAPPER.writeValueAsString(out);
    }

    private Map<String, Object> renderTuple(TupleRepository.TupleRow t) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("id", HEX.formatHex(t.id()));
        m.put("subspace", t.subspace());
        m.put("template", t.template());
        m.put("keys", t.keys());
        m.put("dims", t.dims());
        m.put("body", t.body());
        m.put("claim_state", t.claimState());
        m.put("claimant", t.claimant());
        // nexus-em75s.35 (RDR-205 review, M5): claim_id is the ack/nack credential --
        // never readable off a probe/read response (/rd, /rdp). This same method also
        // renders the tuple embedded in /in and /inp's response, but those already
        // deliver the credential via their own top-level "claim_id" field (see
        // renderClaim), so dropping it here loses nothing there and closes the leak
        // for every other caller who reads a claimed row without having won the claim.
        m.put("lease_until", t.leaseUntil());
        m.put("attempts", t.attempts());
        m.put("consumed_at", t.consumedAt());
        m.put("consumed_by", t.consumedBy());
        m.put("expires_at", t.expiresAt());
        m.put("created_at", t.createdAt());
        // nexus-vsipz (RDR-213 engine half): additive wire fields, present on every
        // tuple this handler renders, not only an announce-mode result -- a row
        // nothing has ever announced simply carries announced_at=null,
        // announce_count=0, the column defaults.
        m.put("announced_at", t.announcedAt());
        m.put("announce_count", t.announceCount());
        // nexus-fetre (F3 step 2): the server-resolved session that first wrote the row, null
        // when the writer (or, for an ack reply, the acker; nexus-g2ckl) presented no minted
        // session, or the row predates the column. A claim,
        // not authentication: JDR-002.
        m.put("sender_session", t.senderSession());
        // nexus-x907o: when the CURRENT claim started (set by the claim, never moved by renew,
        // cleared with claim_id); null on an unclaimed row or a claim that predates the column.
        // claim_id itself stays unrendered (see above); this is a time, not a credential.
        m.put("claimed_at", t.claimedAt());
        // nexus-p909o (RDR-235): when a delayed or retry-pending row becomes claimable; null when unset.
        // A claim leaves the (by then past) stamp; release, nack and the sweeps clear it.
        m.put("available_at", t.availableAt());
        return m;
    }

    // ── request parsing ──────────────────────────────────────────────────────

    /**
     * Bounded read (bead nexus-r7xao): the whole serialised request body on every
     * {@code /v1/tuples} route is capped at {@link TupleLimits#MAX_REQUEST_BODY_BYTES},
     * refused BEFORE any JSON parsing — same pattern as {@code InstallPingHandler}'s own
     * {@code MAX_BODY_BYTES} guard ({@code readNBytes(cap + 1)}, refuse on overflow).
     * A present {@code Content-Length} header above the cap is refused immediately,
     * without touching the stream; a missing, malformed, or under-cap header falls
     * through to the bounded read either way, so a caller cannot bypass the cap by
     * lying about (or omitting) the header.
     *
     * <p>CRE minor (accepted trade-off, not a bug): on refusal, this does NOT drain
     * whatever bytes remain beyond the cap before the try-with-resources closes the
     * stream — the JDK httpserver most likely closes rather than reuses the
     * keep-alive connection for an oversized request, same as {@code
     * InstallPingHandler}'s identical shape. Deliberate: draining an attacker-sized
     * body just to preserve a connection that refused the request buys the client
     * nothing and costs the server the exact unbounded read this guard exists to
     * avoid.
     */
    private Map<String, Object> readBody(HttpExchange ex) throws IOException {
        String contentLength = ex.getRequestHeaders().getFirst("Content-Length");
        if (contentLength != null) {
            try {
                long declared = Long.parseLong(contentLength.trim());
                if (declared > TupleLimits.MAX_REQUEST_BODY_BYTES) {
                    throw new TooLargeException("request body", declared, TupleLimits.MAX_REQUEST_BODY_BYTES);
                }
            } catch (NumberFormatException ignored) {
                // Malformed header: fall through to the bounded read below, which
                // enforces the cap regardless of what the header claimed.
            }
        }
        try (InputStream is = ex.getRequestBody()) {
            byte[] raw = is.readNBytes(TupleLimits.MAX_REQUEST_BODY_BYTES + 1);
            if (raw.length > TupleLimits.MAX_REQUEST_BODY_BYTES) {
                throw new TooLargeException("request body", raw.length, TupleLimits.MAX_REQUEST_BODY_BYTES);
            }
            return MAPPER.readValue(raw, MAP_TYPE);
        }
    }

    private static Map<String, String> parseQuery(java.net.URI uri) {
        Map<String, String> out = new LinkedHashMap<>();
        String raw = uri.getRawQuery();
        if (raw == null || raw.isBlank()) {
            return out;
        }
        for (String pair : raw.split("&")) {
            int eq = pair.indexOf('=');
            if (eq < 0) {
                continue;
            }
            out.put(java.net.URLDecoder.decode(pair.substring(0, eq), java.nio.charset.StandardCharsets.UTF_8),
                    java.net.URLDecoder.decode(pair.substring(eq + 1), java.nio.charset.StandardCharsets.UTF_8));
        }
        return out;
    }

    private static String requireString(Map<String, Object> body, String field) {
        Object v = body.get(field);
        if (!(v instanceof String s) || s.isBlank()) {
            throw new IllegalArgumentException(field + " required");
        }
        return s;
    }

    private static long requireLong(Map<String, Object> body, String field) {
        Long v = numberOrNull(field, body.get(field));
        if (v == null) {
            throw new IllegalArgumentException(field + " required");
        }
        return v;
    }

    private static long requireWholeSeconds(Map<String, Object> body, String field) {
        Long v = wholeSecondsOrNull(field, body.get(field));
        if (v == null) {
            throw new IllegalArgumentException(field + " required");
        }
        return v;
    }

    private static Map<String, String> stringMap(Map<String, Object> raw) {
        if (raw == null) {
            return Map.of();
        }
        Map<String, String> out = new LinkedHashMap<>();
        for (var e : raw.entrySet()) {
            out.put(e.getKey(), e.getValue() == null ? null : String.valueOf(e.getValue()));
        }
        return out;
    }

    /** {@link #numberOrNull} for a field that must be a whole number of seconds: {@code lease_s},
     *  {@code ttl_seconds}, {@code delay_s}, {@code retry_after_s} (nexus-5r2sc.2.1, nexus-14xl5).
     *  One rule for all four: a fractional JSON number is refused rather than truncated, so
     *  {@code lease_s: 1.5} is a 400 and not a silent 1, and an integer beyond long range is refused
     *  rather than wrapped (2^64+60 is not 60). A non-numeric string is refused naming the field
     *  (nexus-wy51x). Every refusal is an {@link IllegalArgumentException} -&gt; 400. */
    private static Long wholeSecondsOrNull(String field, Object v) {
        if (v instanceof Number n && !(n instanceof Byte || n instanceof Short
                || n instanceof Integer || n instanceof Long)) {
            java.math.BigDecimal d = exactDecimal(n);
            if (d == null || d.signum() != 0 && d.stripTrailingZeros().scale() > 0) {
                throw new IllegalArgumentException(field + " must be a whole number of seconds, got: " + v);
            }
        }
        return numberOrNull(field, v, "must be a whole number of seconds");
    }

    /** The exact decimal value of a non-primitive-integer JSON number, or null when it has none
     *  (NaN, an infinity). */
    private static java.math.BigDecimal exactDecimal(Number n) {
        try {
            return n instanceof java.math.BigDecimal bd ? bd : new java.math.BigDecimal(n.toString());
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static Long numberOrNull(String field, Object v) {
        return numberOrNull(field, v, "must be a whole number");
    }

    /** A non-numeric value (a string such as {@code "x"}, a boolean, a list) is a caller error that
     *  names the field, like every other refusal here (nexus-wy51x); the raw {@code NumberFormatException}
     *  text ({@code For input string: "x"}) never reaches the response. */
    private static Long numberOrNull(String field, Object v, String requirement) {
        if (v == null) {
            return null;
        }
        if (v instanceof Number n) {
            if (n instanceof Byte || n instanceof Short || n instanceof Integer || n instanceof Long) {
                return n.longValue();
            }
            // Never wrap or saturate (nexus-14xl5): a BigInteger beyond long range, or a double
            // beyond it, is a caller error. A fraction still truncates here; the whole-seconds
            // fields refuse it first in wholeSecondsOrNull.
            java.math.BigDecimal d = exactDecimal(n);
            try {
                if (d != null) {
                    return d.toBigInteger().longValueExact();
                }
            } catch (ArithmeticException e) {
                // fall through to the refusal
            }
            throw new IllegalArgumentException(field + " " + requirement + ", got: " + v);
        }
        try {
            return Long.parseLong(String.valueOf(v));
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(field + " " + requirement + ", got: " + v);
        }
    }

    /** {@code order} (bead nexus-kp5q3): absent is ascending; a value that is not a
     *  string {@code asc}/{@code desc} is a caller error, {@link IllegalArgumentException}
     *  -&gt; 400 like every other malformed field here. */
    private static TupleRepository.ReadOrder readOrder(Object raw) {
        if (raw != null && !(raw instanceof String)) {
            throw new IllegalArgumentException("order must be \"asc\" or \"desc\", got: " + raw);
        }
        return TupleRepository.ReadOrder.parse((String) raw);
    }

    private static int intOrDefault(String field, Object v, int def) {
        Long l = numberOrNull(field, v);
        if (l == null) {
            return def;
        }
        // nexus-14xl5: l.intValue() wrapped, so n = 2^32+5000 read as 5000.
        if (l < Integer.MIN_VALUE || l > Integer.MAX_VALUE) {
            throw new IllegalArgumentException(field + " must be a whole number within int range, got: " + v);
        }
        return l.intValue();
    }

    private static long longOrDefault(String field, Object v, long def) {
        Long l = numberOrNull(field, v);
        return l == null ? def : l;
    }

    @SuppressWarnings("unchecked")
    private static TupleRepository.ReadCursor readCursor(Object raw) {
        if (raw == null) {
            return null;
        }
        Map<String, Object> m = (Map<String, Object>) raw;
        Object createdAtRaw = m.get("created_at");
        Object idRaw = m.get("id");
        if (createdAtRaw == null || idRaw == null) {
            return null;
        }
        OffsetDateTime createdAt = parseCreatedAtStrict(createdAtRaw);
        byte[] id;
        try {
            id = HEX.parseHex(String.valueOf(idRaw));
        } catch (IllegalArgumentException e) {
            // Bead nexus-o9gt2: HexFormat's own message ("string length not even: 1") names
            // neither the field nor what a valid value is.
            throw new IllegalArgumentException("since.id: not a tuple id (hex); pass the 'id' of a row "
                    + "from a prior read, paired with that row's 'created_at'", e);
        }
        return new TupleRepository.ReadCursor(createdAt, id);
    }

    /**
     * Strict {@code created_at} parse (code-review round, bead nexus-n36sw),
     * the same convention {@code CatalogRepository.parseCreatedAtBeforeStrict}
     * uses: {@link OffsetDateTime#parse} throws {@link DateTimeParseException}
     * on a malformed value, which is NOT an {@link IllegalArgumentException} and
     * would otherwise fall through this class's generic catch-all to a bare 500
     * -- a caller-supplied field that fails to parse is a caller error and must
     * 400, exactly like every other malformed-field case this handler already
     * maps via {@link IllegalArgumentException}.
     */
    private static OffsetDateTime parseCreatedAtStrict(Object createdAtRaw) {
        try {
            return OffsetDateTime.parse(String.valueOf(createdAtRaw));
        } catch (java.time.format.DateTimeParseException e) {
            throw new IllegalArgumentException("created_at: not a parseable timestamp: " + createdAtRaw, e);
        }
    }

    /** {@code since} on a PER-SUBSCRIBER announce spec (bead nexus-n36sw): {@code
     *  created_at} alone, {@code id} never required and never read even when
     *  present. Unlike {@link #readCursor}, a bare {@code created_at} is not
     *  silently dropped -- the caller (a board subscriber's subscribe-time
     *  watermark) has no tuple id to pair it with by construction, so requiring
     *  one would make the feature unreachable from its one real caller. The
     *  returned {@link TupleRepository.ReadCursor#id()} is an empty array,
     *  never read by {@link TupleRepository}'s per-subscriber path (it compares
     *  only {@code createdAt}), kept solely so this method can still produce the
     *  existing {@code ReadCursor} type rather than a parallel one-field record. */
    private static TupleRepository.ReadCursor readSinceWatermark(Object raw) {
        if (raw == null) {
            return null;
        }
        @SuppressWarnings("unchecked")
        Map<String, Object> m = (Map<String, Object>) raw;
        Object createdAtRaw = m.get("created_at");
        if (createdAtRaw == null) {
            return null;
        }
        OffsetDateTime createdAt = parseCreatedAtStrict(createdAtRaw);
        return new TupleRepository.ReadCursor(createdAt, EMPTY_ID);
    }

    private static final byte[] EMPTY_ID = new byte[0];

    /** {@code announce: {interval_s, max}} on one {@code wait} spec (bead
     *  nexus-vsipz, RDR-213 engine half) -- {@code null} (the field absent) is
     *  today's unchanged semantics for every existing caller; present, both
     *  sub-fields are required, same "missing required field" shape {@link
     *  #requireLong} uses everywhere else in this class. */
    @SuppressWarnings("unchecked")
    private static TupleRepository.WaitSpec.Announce readAnnounce(Object raw) {
        if (raw == null) {
            return null;
        }
        Map<String, Object> m = (Map<String, Object>) raw;
        long intervalS = requireLong(m, "interval_s");
        long max = requireLong(m, "max");
        // subscriber (bead nexus-q82tk, RDR-213 boards half): optional. Present,
        // the stamp is kept per (subspace, subscriber, tuple) in
        // nexus.tuple_deliveries instead of on the row; absent, the row-level
        // nexus-vsipz shape. A non-string value is a malformed request, the same
        // shape requireString gives every other string field.
        Object subRaw = m.get("subscriber");
        String subscriber = null;
        if (subRaw != null) {
            if (!(subRaw instanceof String s)) {
                throw new IllegalArgumentException("subscriber must be a string");
            }
            subscriber = s;
        }
        // waiter (bead nexus-rxuiq): optional, the reader's supersession token.
        Object waiterRaw = m.get("waiter");
        String waiter = null;
        if (waiterRaw != null) {
            if (!(waiterRaw instanceof String w)) {
                throw new IllegalArgumentException("waiter must be a string");
            }
            waiter = w;
        }
        return new TupleRepository.WaitSpec.Announce(intervalS, (int) max, subscriber, waiter);
    }
}
