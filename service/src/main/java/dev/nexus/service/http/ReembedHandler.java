// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.http;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpHandler;
import dev.nexus.service.db.CatalogRepository;
import dev.nexus.service.db.ReembedJobRepository;
import dev.nexus.service.db.ReembedJobRepository.Job;
import dev.nexus.service.db.ReembedJobRepository.JobLockHeld;
import dev.nexus.service.db.ReembedJobRepository.LockContention;
import dev.nexus.service.db.ReembedJobRepository.Transition;
import dev.nexus.service.db.ReembedSourceReader;
import dev.nexus.service.reembed.ReembedStateMachine;
import dev.nexus.service.reembed.ReembedStateMachine.Applied;
import dev.nexus.service.reembed.ReembedStateMachine.Event;
import dev.nexus.service.reembed.ReembedStateMachine.Refused;
import dev.nexus.service.reembed.ReembedStateMachine.State;
import dev.nexus.service.reembed.ReembedStateMachine.Unchanged;
import dev.nexus.service.reembed.TargetSelection;
import dev.nexus.service.reembed.TargetSelection.Absent;
import dev.nexus.service.reembed.TargetSelection.CollectionRow;
import dev.nexus.service.reembed.TargetSelection.Live;
import dev.nexus.service.reembed.TargetSelection.LockHolder;
import dev.nexus.service.reembed.TargetSelection.Refuse;
import dev.nexus.service.reembed.TargetSelection.Result;
import dev.nexus.service.reembed.TargetSelection.Revive;
import dev.nexus.service.reembed.TargetSelection.Superseded;
import dev.nexus.service.reembed.TargetSelection.UseLive;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import java.util.function.Predicate;
import java.util.function.Supplier;

/**
 * RDR-210 Phase 6 Step 2 (bead nexus-f98bg): the control routes of the cross-model re-embed job, on
 * {@code /v1/vectors/reembed} (the longest-prefix context, so it wins over {@code /v1/vectors}).
 *
 * <ul>
 *   <li>{@code POST /plan} {@code {source_collection, target_collection?}}: what a job on the source would do, with
 *       every refusal a start would make, writing nothing (200). The plan states the chosen target and what would
 *       happen to it ({@code existing}, {@code revive} or {@code register}), the documents and chunks it moves, the
 *       token estimate, the counts the source's delete would destroy (RDR-210 Cutover), and {@code token_cap}, the
 *       cap a start that sends none would apply (null for a local target).</li>
 *   <li>{@code GET /status}: every job row of the tenant, newest first, as {@code {"jobs": [...]}}. With {@code
 *       ?counts=true} each row also carries {@code delete_counts}: for a job with a delete ahead of it (a lock
 *       state) or one that kept its source ({@code kept_by_flag}, {@code kept_tombstoned}, {@code kept_residue}) and
 *       whose source still exists, the quarantine rows, cross-collection topic assignments, topic links and
 *       unmatched satellite rows that source's delete takes; null for any other job. Off by default: the counts
 *       read the source's tables, and {@code --wait} polls this route.</li>
 *   <li>{@code POST /jobs} {@code {source_collection, target_collection?, token_cap?, keep_source?, force_delete?}}:
 *       plan the target, then start the job (201 with the job row). A start that sends no {@code token_cap} gets
 *       {@link #DEFAULT_TOKEN_CAP} unless the target model is a local one (bge, MiniLM), which has no cap; a value
 *       sent is kept as sent, higher or lower than the default. A start whose plan's token estimate is above the cap
 *       it will carry is refused with a 409 before anything is written. A start whose {@code source_collection} is the
 *       kept source of a {@code done}/{@code kept_tombstoned} job re-enters that job instead (RDR-210 Cutover,
 *       "Tombstoned documents"): {@code running} when a live document is in the source, {@code cutover} when no
 *       tombstone is left, 409 while only trash is; 201 with the same job row, {@code target_action}
 *       {@code reentered} and {@code reentry}. The body is {@code source_collection} alone: the job keeps its target,
 *       cap and flags.</li>
 *   <li>{@code POST /jobs/{id}/pause}, {@code /resume} ({@code {token_cap?}}), {@code /abort}: 200 with the job
 *       row; a repeat of what the job already is answers 200 with {@code "unchanged": true} and touches nothing; a
 *       transition the state machine refuses is 409 naming the state.</li>
 * </ul>
 *
 * <p>The job row is flat snake_case JSON. A body carries collection names ({@code source_collection},
 * {@code target_collection}) and no tenant: the tenant comes only from {@link RequestContext#tenant()}, the
 * authenticated one.
 *
 * <p><b>Local engine only.</b> The routes are registered always and answer {@code 503} naming local mode when the
 * engine has no runner ({@code NX_ENGINE_LOCAL} unset, or no embedder), never a 404: a missing capability is a
 * refusal. {@code unavailable} is that message, null when the runner exists.
 *
 * <p><b>Choosing the target</b> ({@link TargetSelection} over the tenant's collection rows, superseded ones
 * included), for the source's content type and owner and the tenant's profile model for that content type:
 * <ul>
 *   <li>none exists: register {@code target_collection} through the profile-gated upsert (the gate fixes the
 *       model), then check that the registered row is a live collection of exactly that tuple, else 409. A name
 *       that is already registered, and so cannot be a fresh tuple-conformant row, is refused before anything is
 *       written, so a registration is never repointed;</li>
 *   <li>a live row exists: use it ({@code target_collection} is ignored);</li>
 *   <li>a superseded row naming this source as its successor: revive it (the upsert clears the supersession), then
 *       mark the earlier {@code done} or {@code aborted} job that went the other way {@code revived}. The mark is
 *       made before the start and also when the target is found live, and it is idempotent, so a revive whose start
 *       or mark failed is healed by the retry;</li>
 *   <li>otherwise 409 naming the row, its successor, or the job that holds it.</li>
 * </ul>
 * Two more refusals (nexus-p2m1x.28), because the lookup tuple (content type, owner, model) is not unique when two
 * sources share a curator owner. The first runs before the target is looked at: a source with another live
 * collection on its own tuple is 409. The second runs after the decision and only when the target is live
 * ({@code UseLive}; a revive names this source as the successor): a live target that the job log shows another
 * source with this source's embedding model was moved into is 409 ({@link TargetSelection#foreignOrigin}: only a job
 * that moved a document counts, by {@code documents_moved}; the other source's model is read from its row, or from
 * its name when the row is gone; its current owner is never read). A v2 of an already-moved source is refused too, deliberately: the log is keyed by name. Both
 * name the collections involved and say that a client cannot change an owner in place, and that an owner changes
 * through an engine data move or a rename that re-homes the collection. These guards close same-model twins only.
 * The refusals that need no write all run before the first write. The source lock is taken by the start itself; a
 * start that loses it to a concurrent start after a registration or a revive leaves that in place and answers 409
 * naming the winner.
 *
 * <p><b>Resume</b> applies the transition and wakes the runner. The profile re-check "on every entry into running"
 * is the runner's, at the head of every drive of a running job, so a resume into a changed profile answers 200
 * {@code running} and the job is failed ({@code profile_changed}) by the drive the wake-up starts. A
 * {@code token_cap} on a resume may only raise the job's cap, and only takes effect when the resume applies.
 */
public final class ReembedHandler implements HttpHandler {

    public static final String PATH = "/v1/vectors/reembed";

    /** The token cap of a start on a billed (Voyage) target that sends none: 10 million (RDR-210 Cost). */
    public static final long DEFAULT_TOKEN_CAP = 10_000_000L;

    private static final Logger log = LoggerFactory.getLogger(ReembedHandler.class);
    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final TypeReference<Map<String, Object>> MAP_TYPE = new TypeReference<>() { };

    // RDR-229 P4.3 (Sam 2026-12-05): model_version is the version of a target the request registers, so the engine need not read it
    // off the target's name; a request without it (a client that predates it) keeps the name read as the fallback.
    private static final Set<String> START_FIELDS = Set.of(
        "source_collection", "target_collection", "token_cap", "keep_source", "force_delete", "model_version");
    private static final Set<String> PLAN_FIELDS = Set.of("source_collection", "target_collection", "model_version");
    private static final Set<String> RESUME_FIELDS = Set.of("token_cap");
    private static final Set<String> NO_FIELDS = Set.of();

    /** How many times a control request re-reads a job whose state changed between its read and its update. */
    private static final int CONTROL_ATTEMPTS = 3;

    private final ReembedJobRepository jobs;
    private final CatalogRepository catalog;
    private final ReembedSourceReader reader;
    private final String unavailable;
    private final Runnable wakeRunner;
    private final Supplier<List<String>> servedModels;

    /**
     * @param reader       counts the plan states ({@link ReembedSourceReader#planCounts})
     * @param unavailable  null when a runner exists; else the message of the 503 every route answers
     * @param wakeRunner   asks the runner to run now ({@code NexusService#kickReembed}); called after a start or a
     *                     resume has committed
     * @param servedModels the model tokens the engine's embedder router can embed for, the list {@code GET /version}
     *                     reports as {@code embedding_models}. Null, or a supplier that returns null or throws, is a
     *                     router that cannot answer: the plan and the start REFUSE (fail closed, see {@link
     *                     #requireServed}) rather than read it as serving every model
     */
    public ReembedHandler(ReembedJobRepository jobs, CatalogRepository catalog, ReembedSourceReader reader,
                          String unavailable, Runnable wakeRunner, Supplier<List<String>> servedModels) {
        this.jobs = jobs;
        this.catalog = catalog;
        this.reader = reader;
        this.unavailable = unavailable;
        this.wakeRunner = wakeRunner;
        this.servedModels = servedModels;
    }

    /** A complete response, thrown to stop a request where a refusal is decided. No stack: it is control flow. */
    private static final class Reply extends RuntimeException {
        private final int status;
        private final String json;

        Reply(int status, String json) {
            super(json, null, false, false);
            this.status = status;
            this.json = json;
        }
    }

    @Override
    public void handle(HttpExchange exchange) throws IOException {
        String tenant = RequestContext.tenant();
        if (tenant == null) {
            HttpUtil.send(exchange, 500, "{\"error\":\"internal: tenant not set\"}");
            return;
        }
        if (unavailable != null) {
            HttpUtil.send(exchange, 503, MAPPER.writeValueAsString(Map.of("error", unavailable)));
            return;
        }
        String op = exchange.getRequestURI().getPath().substring(PATH.length());
        String method = exchange.getRequestMethod().toUpperCase(Locale.ROOT);
        try {
            if (op.equals("/jobs")) {
                requirePost(method);
                start(exchange, tenant);
            } else if (op.equals("/plan")) {
                requirePost(method);
                plan(exchange, tenant);
            } else if (op.equals("/status")) {
                if (!"GET".equals(method)) {
                    throw new Reply(405, "{\"error\":\"method not allowed\"}");
                }
                status(exchange, tenant);
            } else if (op.startsWith("/jobs/")) {
                String[] parts = op.substring("/jobs/".length()).split("/", -1);
                Event event = parts.length == 2 ? controlEvent(parts[1]) : null;
                if (event == null) {
                    throw new Reply(404, error("not found: " + op));
                }
                requirePost(method);
                control(exchange, tenant, parseJobId(parts[0]), event);
            } else {
                throw new Reply(404, error("not found: " + op));
            }
        } catch (Reply r) {
            HttpUtil.send(exchange, r.status, r.json);
        } catch (JsonProcessingException e) {
            HttpUtil.send(exchange, 400, error("malformed JSON body: " + e.getOriginalMessage()));
        } catch (IllegalArgumentException e) {
            HttpUtil.send(exchange, 400, error(e.getMessage()));
        } catch (JobLockHeld e) {
            HttpUtil.send(exchange, 409, held(e.getMessage(), e.existingJobId(), e.existingState()));
        } catch (ReembedJobRepository.EndRefused e) {
            HttpUtil.send(exchange, 409, MAPPER.writeValueAsString(orderedMap(
                "error", e.getMessage(), "job_id", e.jobId().toString())));
        } catch (LockContention e) {
            exchange.getResponseHeaders().set("Retry-After", "1");
            HttpUtil.send(exchange, 409, MAPPER.writeValueAsString(orderedMap(
                "error", e.getMessage(), "retryable", true)));
        } catch (CatalogRepository.EmbeddingProfileConflictException e) {
            // RDR-229 P3.1 (nexus-p2m1x.17): a typed reason beside the message when the refusal carries one.
            HttpUtil.send(exchange, 422, e.reason() == null ? error(e.getMessage())
                : MAPPER.writeValueAsString(orderedMap("error", e.getMessage(), "reason", e.reason())));
        } catch (dev.nexus.service.db.CollectionMint.LiveTupleConflict e) {
            // RDR-229 P3.8: registering or reviving the target would give its tuple a second live collection; the message
            // names both, and nothing was written.
            HttpUtil.send(exchange, 409, error(e.getMessage()));
        } catch (Exception e) {
            if (!HttpUtil.sendTypedDbError(exchange, e, log, "reembed_handler", "op=" + op + " tenant=" + tenant)) {
                log.error("event=reembed_handler_error op={} tenant={} error={}", op, tenant, e.getMessage(), e);
                HttpUtil.send(exchange, 500, "{\"error\":\"internal server error\"}");
            }
        }
    }

    private static void requirePost(String method) {
        if (!"POST".equals(method)) {
            throw new Reply(405, "{\"error\":\"method not allowed\"}");
        }
    }

    private static Event controlEvent(String verb) {
        return switch (verb) {
            case "pause" -> Event.PAUSE;
            case "resume" -> Event.RESUME;
            case "abort" -> Event.ABORT;
            default -> null;
        };
    }

    private static UUID parseJobId(String raw) {
        try {
            return UUID.fromString(raw);
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException("malformed job id: " + raw);
        }
    }

    // ── GET /status ──────────────────────────────────────────────────────────

    private void status(HttpExchange exchange, String tenant) throws IOException {
        boolean withCounts = queryFlag(exchange, "counts");
        List<Map<String, Object>> rows = new java.util.ArrayList<>();
        for (Job j : jobs.listAll(tenant)) {
            Map<String, Object> m = row(j);
            m.put("skipped_documents", skippedDocuments(tenant, j));
            if (withCounts) {
                m.put("delete_counts", deleteCounts(tenant, j));
            }
            rows.add(m);
        }
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(orderedMap("jobs", rows)));
    }

    /**
     * The documents the job left in the source, each with its reason and (RDR-231: a taken source_uri) the holder's
     * document id, so the report names what was skipped and why. Empty without a query when nothing was skipped; the
     * list stops at {@link ReembedJobRepository#SKIPPED_REPORT_LIMIT} and {@code documents_skipped} is the full count.
     */
    private List<Map<String, Object>> skippedDocuments(String tenant, Job j) {
        List<Map<String, Object>> out = new java.util.ArrayList<>();
        if (j.documentsSkipped() <= 0) {
            return out;
        }
        for (ReembedJobRepository.SkippedDocument s : jobs.skippedDocuments(tenant, j.jobId())) {
            Map<String, Object> d = new LinkedHashMap<>();
            d.put("doc_id", s.docId());
            d.put("reason", s.reason());
            d.put("holder", s.holder());
            out.add(d);
        }
        return out;
    }

    /** The jobs whose source still exists and whose delete has not happened: the ones {@code delete_counts} describes. */
    private static final Set<String> KEPT_DISPOSITIONS = Set.of("kept_by_flag", "kept_tombstoned", "kept_residue");

    /**
     * What the source's delete takes besides its own documents and chunks (RDR-210 Cutover), read now, for a job
     * that has a delete ahead of it or kept the source it would have deleted; null for every other job (a finished
     * delete has nothing left to count, an aborted or skipped job's source stays as it is). The numbers are the
     * ones {@code POST /plan} shows and the delete removes.
     */
    private Map<String, Object> deleteCounts(String tenant, Job j) {
        boolean pending = ReembedJobRepository.LOCK_STATES.contains(j.state());
        boolean kept = ReembedJobRepository.DONE.equals(j.state()) && KEPT_DISPOSITIONS.contains(j.disposition());
        if (!pending && !kept) {
            return null;
        }
        // by the id the job stored (RDR-229 P4.1 A5): the source a job retired may share its label with a new live collection
        if ((j.sourceCollectionId() != null ? catalog.getCollectionById(tenant, j.sourceCollectionId())
                : catalog.getCollection(tenant, j.sourceCollection())) == null) {
            return null;
        }
        ReembedSourceReader.DeleteCounts n = reader.deleteCounts(tenant, j.sourceCollection(), j.sourceCollectionId());
        return orderedMap(
            "quarantine_rows", n.quarantineRows(),
            "foreign_topic_assignments", n.foreignTopicAssignments(),
            "topic_links", n.topicLinks(),
            "unmatched_satellite_rows", n.unmatchedSatelliteRows());
    }

    private static boolean queryFlag(HttpExchange exchange, String name) {
        String query = exchange.getRequestURI().getRawQuery();
        if (query == null) {
            return false;
        }
        for (String pair : query.split("&")) {
            if (pair.equals(name) || pair.equals(name + "=true")) {
                return true;
            }
        }
        return false;
    }

    // ── POST /plan, POST /jobs ───────────────────────────────────────────────

    /**
     * What a start decides before it writes: the source's row, the profile model, the target the job would use and
     * what would happen to it. Every refusal a start makes without writing is made here ({@link Reply}), so the plan
     * and the start refuse identically.
     *
     * @param decision {@link UseLive}, {@link Revive} or {@link Absent}'s outcome (neither of those: a register)
     */
    private record Resolved(String source, String sourceModel, String contentType, String owner,
                            String profileModel, TargetSelection.Decision decision) {
    }

    private Resolved resolve(String tenant, String source, String requestedTarget, Long modelVersion)
        throws JsonProcessingException {
        if (source.equals(requestedTarget)) {
            throw new IllegalArgumentException("target_collection must differ from source_collection");
        }

        // The source's lock, first, so a resent start or a start on a failed job's source answers with the job it
        // met and nothing is read or written for it. The repository's start re-checks inside its transaction.
        List<Job> locked = jobs.listByStates(tenant, ReembedJobRepository.LOCK_STATES);
        Job onSource = firstMatch(locked, j -> j.sourceCollection().equals(source) || j.targetCollection().equals(source));
        if (onSource != null) {
            throw heldBy(onSource, onSource.sourceCollection().equals(source)
                ? "source " + source + " is held by"
                : "source " + source + " is the target of");
        }

        Map<String, Object> srcRow = catalog.getCollection(tenant, source);
        if (srcRow == null) {
            throw new Reply(404, error("source collection " + source + " is not registered"));
        }
        String contentType = String.valueOf(srcRow.get("content_type"));
        String owner = String.valueOf(srcRow.get("owner_id"));
        String successor = String.valueOf(srcRow.get("superseded_by"));
        if (!successor.isEmpty()) {
            // RDR-229 R7: the successor is found by id and named by its CURRENT label. The text of a tombstone whose successor was
            // deleted is its own dead label, which is no successor: that source is refused as retired, naming none.
            Optional<String> live = reader.liveSuccessorLabel(tenant, srcRow);
            if (live.isEmpty()) {
                throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                    "error", TargetSelection.retiredWithNoSuccessor(source) + "; a retired collection is not re-embedded",
                    "reason", HttpUtil.RETIRED_NO_SUCCESSOR_REASON,
                    "collection", source)));
            }
            throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                "error", "source collection " + source + " is already superseded by " + live.get()
                    + "; a superseded collection is not re-embedded",
                "collection", source, "superseded_by", live.get())));
        }
        String profileModel = profileModel(tenant, contentType);
        if (profileModel == null) {
            throw new Reply(409, error("the tenant has no embedding profile for content type " + contentType
                + "; there is no model to re-embed " + source + " into"));
        }
        String sourceModel = String.valueOf(srcRow.get("embedding_model"));
        if (profileModel.equals(sourceModel)) {
            throw new Reply(409, error("source collection " + source + " already holds the profile model "
                + profileModel + " for content type " + contentType + "; nothing to re-embed"));
        }

        // Before the target is looked at, let alone registered: a model the router cannot embed for would leave a
        // registered, empty sibling and a job that fails at its first batch (nexus-q6t89, S-R2-4). The plan runs this
        // too, so it refuses what the start would.
        requireServed(profileModel);

        List<CollectionRow> tenantRows = rows(tenant, contentType);
        // nexus-p2m1x.28: the tuple is not unique when two sources share a curator owner, and the target is chosen by
        // it. A source with a live twin on its tuple is refused before any target is looked at or registered.
        List<String> mates = TargetSelection.tupleMates(tenantRows, source, contentType, owner, sourceModel);
        if (!mates.isEmpty()) {
            throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                "error", TargetSelection.sharedSourceTupleReason(source, mates, contentType, owner, sourceModel),
                "collection", source, "tuple_mates", mates)));
        }

        Result found = TargetSelection.select(tenantRows, contentType, owner, profileModel);
        String candidate = switch (found) {
            case Live l -> l.name();
            case Superseded s -> s.name();
            case Absent a -> null;
        };
        LockHolder holder = candidate == null ? null
            : Optional.ofNullable(firstMatch(locked, j -> j.sourceCollection().equals(candidate)))
                .map(j -> new LockHolder(j.jobId(), j.state())).orElse(null);

        TargetSelection.Decision decision = TargetSelection.decide(found, source, holder,
            id -> reader.liveSuccessorLabel(tenant, id));
        if (decision instanceof Refuse r) {
            Map<String, Object> refusal = orderedMap("error", r.reason(), "collection", candidate);
            if (r.retiredNoSuccessor()) {
                refusal.put("reason", HttpUtil.RETIRED_NO_SUCCESSOR_REASON);
            }
            if (holder != null) {
                refusal.put("job_id", holder.jobId().toString());
                refusal.put("state", holder.state());
            }
            throw new Reply(409, MAPPER.writeValueAsString(refusal));
        }
        if (decision instanceof UseLive u) {
            // The job log is the record of where a target's documents came from: a live target that another source
            // sharing this source's tuple was moved into is not this source's to join. A Revive names this source as
            // the successor, so it is exempt.
            Job foreign = TargetSelection.foreignOrigin(jobs.listAll(tenant), tenantRows, u.name(), source,
                sourceModel);
            if (foreign != null) {
                throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                    "error", TargetSelection.foreignOriginReason(source, u.name(), foreign),
                    "collection", u.name(), "origin_source", foreign.sourceCollection(),
                    "job_id", foreign.jobId().toString(), "state", foreign.state())));
            }
        }
        if (!(decision instanceof UseLive) && !(decision instanceof Revive)) {
            requireRegistrable(tenant, requestedTarget, contentType, owner, profileModel, locked, modelVersion);
        }
        return new Resolved(source, sourceModel, contentType, owner, profileModel, decision);
    }

    /** {@code POST /plan}: the start's decision and refusals, the counts the cutover will destroy, and no write. */
    private void plan(HttpExchange exchange, String tenant) throws IOException {
        Map<String, Object> body = readBody(exchange, PLAN_FIELDS);
        String source = requireString(body, "source_collection");
        String requestedTarget = optionalString(body, "target_collection");
        Long modelVersion = optionalModelVersion(body);
        Resolved r = resolve(tenant, source, requestedTarget, modelVersion);

        final String target;
        final String action;
        if (r.decision() instanceof UseLive u) {
            target = u.name();
            action = "existing";
        } else if (r.decision() instanceof Revive v) {
            target = v.name();
            action = "revive";
        } else {
            target = requestedTarget;
            action = "register";
        }
        ReembedSourceReader.PlanCounts n = reader.planCounts(tenant, source);
        Map<String, Object> out = orderedMap(
            "source_collection", source,
            "content_type", r.contentType(),
            "owner_id", r.owner(),
            "source_model", r.sourceModel(),
            "target_model", r.profileModel(),
            "target_collection", target,
            "target_action", action,
            "documents", n.documents(),
            "tombstoned_documents", n.tombstonedDocuments(),
            "chunks", n.chunks(),
            "ownerless_chunks", n.ownerlessChunks(),
            "token_estimate", n.tokenEstimate(),
            "quarantine_rows", n.quarantineRows(),
            "foreign_topic_assignments", n.foreignTopicAssignments(),
            "topic_links", n.topicLinks(),
            "unmatched_satellite_rows", n.unmatchedSatelliteRows(),
            "live_homed_elsewhere", n.liveHomedElsewhere(),
            "token_cap", defaultTokenCap(r.profileModel()));
        log.info("event=reembed_plan tenant={} source={} target={} target_action={} documents={} chunks={} "
                + "token_estimate={} quarantine_rows={} foreign_topic_assignments={} topic_links={} "
                + "unmatched_satellite_rows={} live_homed_elsewhere={} token_cap={}", tenant, source, target, action,
            n.documents(), n.chunks(), n.tokenEstimate(), n.quarantineRows(), n.foreignTopicAssignments(),
            n.topicLinks(), n.unmatchedSatelliteRows(), n.liveHomedElsewhere(), out.get("token_cap"));
        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
    }

    private void start(HttpExchange exchange, String tenant) throws IOException {
        Map<String, Object> body = readBody(exchange, START_FIELDS);
        String source = requireString(body, "source_collection");
        String requestedTarget = optionalString(body, "target_collection");
        Long requestedCap = optionalPositiveLong(body, "token_cap");
        Long modelVersion = optionalModelVersion(body);
        boolean keepSource = optionalBoolean(body, "keep_source");
        boolean forceDelete = optionalBoolean(body, "force_delete");

        Job earlierJob = keptTombstonedJobOf(tenant, source);
        if (earlierJob != null) {
            if (body.size() > 1) {
                throw new IllegalArgumentException("source " + source + " is the kept_tombstoned source of job "
                    + earlierJob.jobId() + "; starting it re-enters that job, which keeps its own target, token cap, "
                    + "keep_source and force_delete. Send source_collection alone");
            }
            reenter(exchange, tenant, earlierJob);
            return;
        }

        Resolved resolved = resolve(tenant, source, requestedTarget, modelVersion);
        // An explicit cap wins, higher or lower; none on a billed target is the RDR's default; none on a local one
        // stays none. The runner and the repository read null as "no cap", so the default is applied here.
        Long tokenCap = requestedCap != null ? requestedCap : defaultTokenCap(resolved.profileModel());
        if (tokenCap != null) {
            // RDR-210 Cost: a plan above the cap is refused before any write, unless the request raises it.
            long estimate = reader.planCounts(tenant, source).tokenEstimate();
            if (estimate > tokenCap) {
                throw new Reply(409, jsonOf(orderedMap(
                    "error", String.format(Locale.ROOT, "the plan for %s needs about %,d tokens, above the cap of "
                        + "%,d. A billed re-embed bills them; send a higher token_cap to run it.",
                        source, estimate, tokenCap),
                    "collection", source, "token_estimate", estimate, "token_cap", tokenCap)));
            }
        }
        TargetSelection.Decision decision = resolved.decision();
        String contentType = resolved.contentType();
        String owner = resolved.owner();
        final String target;
        final String action;
        if (decision instanceof UseLive u) {
            target = u.name();
            action = "existing";
        } else if (decision instanceof Revive v) {
            // The collection is the source of no lock-state job (decide refused otherwise). Since RDR-229 P4.1 step 5 the upsert no longer clears a
            // supersession: a label only a tombstone holds gets a new live row, so the request carries the retired row's model and version, and the
            // label-reuse guard may refuse it (409) while the retired row still has content.
            catalog.upsertCollection(tenant, TargetSelection.reviveRequest(catalog.getCollection(tenant, v.name()), contentType, owner));
            target = v.name();
            action = "revived";
        } else {
            target = register(tenant, requestedTarget, contentType, owner, resolved.profileModel(),
                jobs.listByStates(tenant, ReembedJobRepository.LOCK_STATES), modelVersion);
            action = "registered";
        }

        // The earlier job is marked in the start's own transaction (RDR-229 P3.5a row 14), on the live branch as on the revived one: the
        // revive is the upsert that cleared the supersession, so the mark follows it. A start that then loses (a lock, a crash) leaves the
        // target live and the earlier job unmarked; the retry arrives here as a live target and marks it (idempotent). A registered target
        // is new, so no earlier job went target to source.
        ReembedJobRepository.Started started = jobs.startMarking(tenant, source, target, tokenCap, keepSource, forceDelete,
            !"registered".equals(action));
        Job job = started.job();
        Optional<Job> earlier = started.revived();
        log.info("event=reembed_job_started tenant={} job={} source={} target={} target_action={} token_cap={} "
                + "keep_source={} force_delete={} earlier_job_revived={}", tenant, job.jobId(), source, target,
            action, tokenCap, keepSource, forceDelete, earlier.map(j -> j.jobId().toString()).orElse("none"));
        wakeRunner.run();
        Map<String, Object> out = row(job);
        out.put("target_action", action);
        earlier.ifPresent(j -> out.put("revived_job_id", j.jobId().toString()));
        HttpUtil.send(exchange, 201, MAPPER.writeValueAsString(out));
    }

    // ── a kept_tombstoned re-entry (a start whose source is a finished job's kept source) ───

    /**
     * The job a start on {@code source} would re-enter, or null when {@code source} is not that kind of source: the
     * source's newest job is {@code done} with disposition {@code kept_tombstoned}, and the source is still
     * superseded BY THAT JOB'S TARGET. A source a later job revived (it names no successor, or another one) and a
     * job a later job marked {@code revived} are never re-entered: re-entering them could delete a live collection
     * (nexus-f98bg critique, significant 2).
     */
    private Job keptTombstonedJobOf(String tenant, String source) {
        Job newest = firstMatch(jobs.listAll(tenant), j -> j.sourceCollection().equals(source));
        if (newest == null || !ReembedJobRepository.DONE.equals(newest.state())
            || !ReembedStateMachine.DISPOSITION_KEPT_TOMBSTONED.equals(newest.disposition())) {
            return null;
        }
        Map<String, Object> row = catalog.getCollection(tenant, source);
        if (!dev.nexus.service.db.SupersededByTarget.is(row, newest.targetCollection(), newest.targetCollectionId(), l -> catalog.getCollection(tenant, l))) {
            return null;
        }
        return newest;
    }

    /**
     * Re-enter {@code earlier} ({@code done}, {@code kept_tombstoned}): {@code running} when a live document is in
     * the source again (a restore), {@code cutover} when no tombstone is left, else 409: the trash is still there
     * and nothing has changed. The source's lock and the profile re-check are the repository's and the runner's, as
     * for any entry into a lock state. The job keeps its target and its stored cap and flags.
     */
    private void reenter(HttpExchange exchange, String tenant, Job earlier) throws IOException {
        String source = earlier.sourceCollection();
        List<Job> locked = jobs.listByStates(tenant, ReembedJobRepository.LOCK_STATES);
        Job onSource = firstMatch(locked, j -> j.sourceCollection().equals(source) || j.targetCollection().equals(source));
        if (onSource != null) {
            throw heldBy(onSource, onSource.sourceCollection().equals(source)
                ? "source " + source + " is held by"
                : "source " + source + " is the target of");
        }
        // By LABEL, on purpose (RDR-229 P4.1 A8, I3): after label reuse the label can name another collection, which this check lets through,
        // and the repository's re-entry (it locks both ends by their stored ids) then refuses with its own EndRefused body, "its target T is
        // no longer registered", as it did before. The job's target IS matched by id where keptTombstonedJobOf decided to re-enter at all.
        Map<String, Object> targetRow = catalog.getCollection(tenant, earlier.targetCollection());
        if (targetRow == null || !String.valueOf(targetRow.get("superseded_by")).isEmpty()) {
            throw new Reply(409, jsonOf(orderedMap(
                "error", "job " + earlier.jobId() + " kept " + source + " superseded by " + earlier.targetCollection()
                    + ", which is "
                    + (targetRow == null ? "no longer registered"
                        : reader.liveSuccessorLabel(tenant, targetRow).map(l -> "itself superseded by " + l)
                            .orElse("itself retired and has no successor"))
                    + "; the source is not re-entered",
                "job_id", earlier.jobId().toString(), "state", earlier.state())));
        }
        // A re-entry moves documents into the target again: the engine must be able to embed for its model, as a
        // start requires (nexus-6zchp; this path never ran through resolve).
        requireServed(String.valueOf(targetRow.get("embedding_model")));
        final Event event;
        final State next;
        if (reader.anyCandidate(tenant, source)) {
            event = Event.REENTER_RUNNING;
            next = State.RUNNING;
        } else if (reader.tombstonedDocuments(tenant, source) == 0) {
            event = Event.REENTER_CUTOVER;
            next = State.CUTOVER;
        } else {
            throw new Reply(409, jsonOf(orderedMap(
                "error", "source " + source + " still holds " + reader.tombstonedDocuments(tenant, source)
                    + " tombstoned document(s) and no live one; purge or restore them first",
                "job_id", earlier.jobId().toString(), "state", earlier.state())));
        }
        if (!(ReembedStateMachine.decide(State.DONE, event, earlier.cutoverStep(), earlier.disposition())
            instanceof Applied)) {
            throw new Reply(409, error("job " + earlier.jobId() + " cannot be re-entered"));
        }
        Job job = jobs.reenter(tenant, earlier.jobId(), next.wire()).orElseThrow(() ->
            new Reply(409, error("job " + earlier.jobId() + " changed state while the re-entry was applied; retry")));
        log.info("event=reembed_job_reentered tenant={} job={} source={} target={} to={}", tenant, job.jobId(), source,
            job.targetCollection(), next.wire());
        wakeRunner.run();
        Map<String, Object> out = row(job);
        out.put("target_action", "reentered");
        out.put("reentry", next.wire());
        HttpUtil.send(exchange, 201, MAPPER.writeValueAsString(out));
    }

    /**
     * The cap a start applies when the request sends none (RDR-210 Cost): {@link #DEFAULT_TOKEN_CAP} for a billed
     * target model, null (no cap) only for a model embedded on this machine, which bills nothing ({@link
     * #isLocalModel}); any other model is treated as billed.
     */
    static Long defaultTokenCap(String targetModel) {
        return isLocalModel(targetModel) ? null : DEFAULT_TOKEN_CAP;
    }

    /**
     * Whether a model token names a family this engine embeds on this machine (bge, the bundled MiniLM), which bills
     * nothing. Fails closed: a model of any other family, or none, is treated as billed and gets the default cap.
     * ({@code EmbedderRouter} tests {@code voyage-} and {@code bge-} separately for its own routing; the set of
     * families that bill nothing is this predicate's alone.)
     */
    private static boolean isLocalModel(String model) {
        return model != null && (model.startsWith("bge-") || model.startsWith("minilm-"));
    }

    /**
     * Refuse with 409 when the engine's embedder router cannot embed for {@code model} (a degraded boot, RDR-210
     * Technical Design 2, serves one family and answers 422 for the other). The text is the client's {@code
     * reembed_job.missing_piece} word for word, so a caller that read {@code /version} first and one that did not
     * are told the same thing; {@code tests/test_reembed_job.py} pins the two against each other.
     *
     * <p>A router that cannot answer (no supplier, a null list, a throw) is NOT read as "serves everything": that
     * reading is how a job gets started into a family that cannot embed. It is refused, naming the cause.
     */
    private void requireServed(String model) {
        List<String> served = null;
        try {
            served = servedModels == null ? null : servedModels.get();
        } catch (RuntimeException e) {
            log.warn("event=reembed_served_models_unreadable error={}", e.toString());
        }
        if (served == null) {
            throw new Reply(409, error("the engine cannot tell which embedding models it serves, so it cannot "
                + "check that it can serve " + model + "; restart the service: " + RESTART_COMMAND));
        }
        if (!served.contains(model)) {
            throw new Reply(409, error(missingPiece(model, served)));
        }
    }

    /** {@code corpus._SERVICE_RESTART_COMMAND}; pinned against it by {@code tests/test_reembed_job.py}. */
    static final String RESTART_COMMAND = "nx daemon service stop, then nx daemon service start";

    /** The sentence naming what the engine lacks for {@code model}: {@code reembed_job.missing_piece}'s text. */
    static String missingPiece(String model, List<String> served) {
        String listed = served.isEmpty() ? "no model" : String.join(", ", served);
        String piece;
        if (model.startsWith("voyage")) {
            piece = "it has no Voyage key. Persist one with `nx config set voyage_api_key --stdin` (or export "
                + "VOYAGE_API_KEY), then restart the service: " + RESTART_COMMAND;
        } else if (model.startsWith("bge")) {
            piece = "it found no bge model files. Run `nx init --service` to provision them, then restart the "
                + "service: " + RESTART_COMMAND;
        } else {
            piece = "'" + model + "' is not a model it can load";
        }
        return "the engine does not serve " + model + " (it serves " + listed + "): " + piece;
    }

    /**
     * The {@code model_version} a new target is registered with: the request's {@code model_version} as the row stores it
     * ({@code v<n>}), else the {@code v<n>} of a conformant target name, else null. The name read is the fallback for a client that
     * predates the request field (RDR-229 P4.3, Sam 2026-12-05); it is the engine's one remaining name read in this route, a
     * legacy fallback, and retires when no supported client lacks the field.
     */
    private static String targetModelVersion(String requestedTarget, Long modelVersion) {
        return modelVersion != null ? "v" + modelVersion
            : dev.nexus.service.db.CollectionRegistration.versionOfConformantName(requestedTarget);
    }

    private static String needOf(String contentType, String owner, String profileModel) {
        return "content type " + contentType + ", owner " + owner + ", model " + profileModel;
    }

    /**
     * The refusals that stand before a target is registered, none of which writes: no name sent, the name held as a
     * lock-state job's source, the name already registered. The plan runs them too, so it refuses what the start would.
     */
    private void requireRegistrable(String tenant, String requested, String contentType, String owner,
                                    String profileModel, List<Job> locked, Long modelVersion) {
        String need = needOf(contentType, owner, profileModel);
        if (requested == null) {
            throw new IllegalArgumentException("no registered collection has " + need
                + "; send target_collection to register one");
        }
        // RDR-229 P3.6: a NUL cannot be bound into the lookups below (a database error, not a 400).
        dev.nexus.service.db.CollectionLabel.requireStorable(requested);
        if (targetModelVersion(requested, modelVersion) == null) {
            // A new row needs a model_version (D1). A request without one (a client that predates the field) gets it off the
            // target's minted name, so that name must have one. This applies only when a NEW row would be registered: an
            // existing live target is used as-is.
            throw new IllegalArgumentException("target_collection " + requested + " is not a conformant collection "
                + "name: a re-embed target is registered under a conformant name (content type, owner, model and a "
                + "v<n> version, joined by double underscores), unless the request sends model_version");
        }
        if (requested.startsWith(dev.nexus.service.db.QuarantineOrigin.PREFIX)) {
            // The prefix is the engine's own: a target registered under it would be a live row named like a quarantine.
            throw new IllegalArgumentException("target_collection " + requested + " starts with quarantine-, a name "
                + "prefix only the engine's own quarantine siblings carry; choose another target name");
        }
        Job asSource = firstMatch(locked, j -> j.sourceCollection().equals(requested));
        if (asSource != null) {
            throw heldBy(asSource, "target_collection " + requested + " is held as the source of");
        }
        Map<String, Object> existing = catalog.getCollection(tenant, requested);
        if (existing != null) {
            throw new Reply(409, jsonOf(orderedMap(
                "error", "target_collection " + requested + " is already registered as content type "
                    + existing.get("content_type") + ", owner " + existing.get("owner_id") + ", model "
                    + existing.get("embedding_model") + ", which is not a live collection of " + need,
                "collection", requested)));
        }
        // RDR-229 P3.6: the target is a NEW label the engine registers on the user's say-so, so the label rule applies.
        // After the existing-row lookup: a row that exists keeps its label whatever it is (a live one is used as-is
        // and never reaches here; a retired one is refused above for what it is).
        dev.nexus.service.db.CollectionLabel.validateUserLabel(requested);
    }

    /**
     * Register {@code requested} as the job's target and check what was registered. Returns the name.
     * Nothing is written when the name is missing, held as a lock-state job's source, or already registered.
     */
    private String register(String tenant, String requested, String contentType, String owner, String profileModel,
                            List<Job> locked, Long modelVersion) {
        requireRegistrable(tenant, requested, contentType, owner, profileModel, locked, modelVersion);
        String need = needOf(contentType, owner, profileModel);
        // D1 (Sam 2026-11-20): a new row needs a model_version: the request's, else (a client that predates the field) the one
        // the client minted into the name; a request with neither was refused above.
        catalog.upsertCollection(tenant, orderedMap("name", requested, "content_type", contentType, "owner_id", owner,
            "model_version", targetModelVersion(requested, modelVersion)));
        // The profile gate fixed the model and a trigger may have settled the owner: check what is there now.
        Result registered = TargetSelection.select(rows(tenant, contentType), contentType, owner, profileModel);
        if (registered instanceof Live l && l.name().equals(requested)) {
            return requested;
        }
        Map<String, Object> now = catalog.getCollection(tenant, requested);
        throw new Reply(409, jsonOf(orderedMap(
            "error", "target_collection " + requested + " was registered but is not a live collection of " + need
                + (now == null ? "" : "; the row holds content type " + now.get("content_type") + ", owner "
                    + now.get("owner_id") + ", model " + now.get("embedding_model"))
                + ". The registration was left in place",
            "collection", requested)));
    }

    private List<CollectionRow> rows(String tenant, String contentType) {
        return catalog.listCollections(tenant, contentType, null).stream().map(CollectionRow::fromMap).toList();
    }

    private String profileModel(String tenant, String contentType) {
        String model = null;
        for (Map<String, Object> row : catalog.embeddingProfile(tenant)) {
            if (contentType.equals(row.get("content_type"))) {
                model = String.valueOf(row.get("embedding_model"));
            }
        }
        return model;
    }

    // ── POST /jobs/{id}/pause|resume|abort ───────────────────────────────────

    private void control(HttpExchange exchange, String tenant, UUID jobId, Event event) throws IOException {
        Map<String, Object> body = readBody(exchange, event == Event.RESUME ? RESUME_FIELDS : NO_FIELDS);
        Long tokenCap = event == Event.RESUME ? optionalPositiveLong(body, "token_cap") : null;
        for (int attempt = 0; attempt < CONTROL_ATTEMPTS; attempt++) {
            Job job = jobs.get(tenant, jobId).orElse(null);
            if (job == null) {
                throw new Reply(404, error("no re-embed job " + jobId));
            }
            State from = State.fromWire(job.state());
            switch (ReembedStateMachine.decide(from, event, job.cutoverStep(), job.disposition())) {
                case Unchanged u -> {
                    // Answered from the row as read, with no write: updated_at is the stored one.
                    Map<String, Object> out = row(job);
                    out.put("unchanged", true);
                    HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(out));
                    return;
                }
                case Refused r -> throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                    "error", r.reason(), "job_id", job.jobId().toString(), "state", job.state())));
                case Applied a -> {
                    if (tokenCap != null) {
                        if (job.tokenCap() == null) {
                            throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                                "error", "job " + jobId + " has no token cap to raise",
                                "job_id", job.jobId().toString(), "state", job.state())));
                        }
                        if (tokenCap < job.tokenCap()) {
                            throw new Reply(409, MAPPER.writeValueAsString(orderedMap(
                                "error", "token_cap can only be raised: the job's cap is " + job.tokenCap(),
                                "job_id", job.jobId().toString(), "state", job.state())));
                        }
                    }
                    if (event == Event.RESUME) {
                        // Refuse up front a resume into a family the engine cannot embed for (nexus-6zchp). A target
                        // that is gone needs no check here: the runner fails the job loud for it.
                        Map<String, Object> targetRow = catalog.getCollection(tenant, job.targetCollection());
                        if (targetRow != null) {
                            requireServed(String.valueOf(targetRow.get("embedding_model")));
                        }
                    }
                    Optional<Job> updated = jobs.applyTransition(tenant, jobId, from.wire(), job.cutoverStep(),
                        a.next().wire(), new Transition(null, null, null, tokenCap));
                    if (updated.isPresent()) {
                        log.info("event=reembed_job_{} tenant={} job={} from={} to={}",
                            event.name().toLowerCase(Locale.ROOT), tenant, jobId, from.wire(), a.next().wire());
                        if (event == Event.RESUME) {
                            wakeRunner.run();
                        }
                        HttpUtil.send(exchange, 200, MAPPER.writeValueAsString(row(updated.get())));
                        return;
                    }
                    // The job moved (the runner, or another request) between the read and the update: decide again.
                }
            }
        }
        throw new Reply(409, error("job " + jobId + " kept changing state while the request was applied; retry"));
    }

    // ── responses ────────────────────────────────────────────────────────────

    /** The job as the wire shows it: flat, snake_case, timestamps in UTC. */
    static Map<String, Object> row(Job j) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("job_id", j.jobId().toString());
        m.put("source_collection", j.sourceCollection());
        // 8.7.1, [additive]: the label a deleted source had when the job started, beside the stand-in source_collection keeps for it; absent otherwise
        if (j.sourceLabel() != null) {
            m.put("source_label", j.sourceLabel());
        }
        m.put("target_collection", j.targetCollection());
        m.put("state", j.state());
        m.put("disposition", j.disposition());
        m.put("failure_reason", j.failureReason());
        m.put("last_error", j.lastError());
        m.put("doc_cursor", j.docCursor());
        m.put("pass_number", j.passNumber());
        m.put("cutover_step", j.cutoverStep());
        m.put("documents_moved", j.documentsMoved());
        m.put("documents_skipped", j.documentsSkipped());
        m.put("chunks_embedded", j.chunksEmbedded());
        m.put("chunks_reused", j.chunksReused());
        m.put("tokens_billed", j.tokensBilled());
        m.put("token_cap", j.tokenCap());
        m.put("keep_source", j.keepSource());
        m.put("force_delete", j.forceDelete());
        m.put("started_at", utc(j.startedAt()));
        m.put("updated_at", utc(j.updatedAt()));
        m.put("finished_at", utc(j.finishedAt()));
        return m;
    }

    private static String utc(OffsetDateTime t) {
        return t == null ? null : t.toInstant().toString();
    }

    private static String error(String message) {
        try {
            return MAPPER.writeValueAsString(Map.of("error", String.valueOf(message)));
        } catch (JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String jsonOf(Map<String, Object> m) {
        try {
            return MAPPER.writeValueAsString(m);
        } catch (JsonProcessingException e) {
            throw new IllegalStateException(e);
        }
    }

    private static String held(String message, UUID jobId, String state) {
        return jsonOf(orderedMap("error", message, "job_id", jobId.toString(), "state", state));
    }

    private static Reply heldBy(Job job, String relation) {
        return new Reply(409, held("re-embed job " + job.jobId() + " (" + job.state() + "): " + relation
            + " " + job.sourceCollection() + " to " + job.targetCollection(), job.jobId(), job.state()));
    }

    private static Job firstMatch(List<Job> jobs, Predicate<Job> test) {
        for (Job j : jobs) {
            if (test.test(j)) {
                return j;
            }
        }
        return null;
    }

    /** Alternating key, value pairs into an insertion-ordered map; a null value stays (JSON null). */
    private static Map<String, Object> orderedMap(Object... kv) {
        Map<String, Object> m = new LinkedHashMap<>();
        for (int i = 0; i < kv.length; i += 2) {
            m.put((String) kv[i], kv[i + 1]);
        }
        return m;
    }

    // ── request bodies ───────────────────────────────────────────────────────

    /** The body as a JSON object (an empty body is {}); a field outside {@code allowed} is a 400, not ignored. */
    private static Map<String, Object> readBody(HttpExchange exchange, Set<String> allowed) throws IOException {
        byte[] bytes = exchange.getRequestBody().readAllBytes();
        Map<String, Object> body = bytes.length == 0 ? Map.of() : MAPPER.readValue(bytes, MAP_TYPE);
        if (body == null) {
            body = Map.of();
        }
        for (String key : body.keySet()) {
            if (!allowed.contains(key)) {
                throw new IllegalArgumentException("unknown field " + key
                    + (allowed.isEmpty() ? "; this request takes no body" : "; allowed: " + new java.util.TreeSet<>(allowed)));
            }
        }
        return body;
    }

    private static String requireString(Map<String, Object> body, String key) {
        String s = optionalString(body, key);
        if (s == null) {
            throw new IllegalArgumentException("missing required string field: " + key);
        }
        return s;
    }

    private static String optionalString(Map<String, Object> body, String key) {
        Object v = body.get(key);
        if (v == null) {
            return null;
        }
        if (!(v instanceof String s) || s.isBlank()) {
            throw new IllegalArgumentException(key + " must be a non-empty string");
        }
        return s;
    }

    private static Long optionalPositiveLong(Map<String, Object> body, String key) {
        Object v = body.get(key);
        if (v == null) {
            return null;
        }
        if (!(v instanceof Integer || v instanceof Long) || ((Number) v).longValue() < 1) {
            throw new IllegalArgumentException(key + " must be a positive integer");
        }
        return ((Number) v).longValue();
    }

    /**
     * The request's {@code model_version}: a positive integer no larger than {@link Integer#MAX_VALUE}, because the newest-version ordering
     * ({@code CatalogRepository.COL_VERSION_NUM}) casts the stored digits to a 32-bit integer, so a registered row above that fails every read
     * that orders its owner's collections.
     */
    private static Long optionalModelVersion(Map<String, Object> body) {
        Long v = optionalPositiveLong(body, "model_version");
        if (v != null && v > Integer.MAX_VALUE) {
            throw new IllegalArgumentException("model_version must be a positive integer no greater than " + Integer.MAX_VALUE);
        }
        return v;
    }

    private static boolean optionalBoolean(Map<String, Object> body, String key) {
        Object v = body.get(key);
        if (v == null) {
            return false;
        }
        if (!(v instanceof Boolean b)) {
            throw new IllegalArgumentException(key + " must be true or false");
        }
        return b;
    }
}
