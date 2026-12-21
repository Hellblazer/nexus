// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Recorded tuples for the owner decision tests: push, done and owner rows on a fixed clock that each row advances by
 * ten seconds, a group, and the identity facts. Nothing here reads a clock or a database.
 */
final class OwnerFixture {

    static final ObjectMapper MAPPER = new ObjectMapper();
    static final String BASE = "nexus-develop";
    static final Instant T0 = Instant.parse("2026-11-18T12:00:00Z");

    Instant clock = T0;
    int seq;
    final List<BoardRow> pushes = new ArrayList<>();
    final List<BoardRow> dones = new ArrayList<>();
    final List<BoardRow> owners = new ArrayList<>();
    final Map<String, String> stamps = new LinkedHashMap<>();
    final Map<String, Identities.Presence> presence = new LinkedHashMap<>();
    String leader = "L";
    List<String> members = new ArrayList<>(List.of("L"));
    int deadlineMinutes = 20;
    int stallFactor = GroupView.DEFAULT_STALL_FACTOR;
    Map<String, Integer> byTopic = new LinkedHashMap<>();
    boolean served = true;
    Instant now = T0.plus(Duration.ofHours(1));

    OwnerFixture() {
        seat("L");   // the leader is a live, leased seat unless a test says otherwise
    }

    /** A live, leased identity that a session {@code s<id>} maps to, joined to the group. */
    OwnerFixture seat(String id) {
        stamps.put("s" + id, id);
        presence.put(id, new Identities.Presence("live", "leased", "seat"));
        if (!members.contains(id)) {
            members.add(id);
        }
        return this;
    }

    /** A live, leased ephemeral identity that a session {@code s<id>} maps to; it is not in the group. */
    OwnerFixture ephemeral(String id) {
        stamps.put("s" + id, id);
        presence.put(id, new Identities.Presence("live", "leased", "ephemeral"));
        return this;
    }

    OwnerFixture state(String id, String state, String lease) {
        presence.put(id, new Identities.Presence(state, lease, "seat"));
        return this;
    }

    /** An identity of this kind (a roster can hold an ephemeral or delegated identity that joined early). */
    OwnerFixture kind(String id, String kind) {
        Identities.Presence p = presence.get(id);
        presence.put(id, new Identities.Presence(p.state(), p.lease(), kind));
        return this;
    }

    OwnerFixture now(Instant t) {
        now = t;
        return this;
    }

    /** Records what a decision posted at {@code now}, then moves the clock to {@code at}. */
    OwnerFixture recordNow(OwnerDecision.Decision d) {
        return record(d, now);
    }

    OwnerFixture notMember(String id) {
        members.remove(id);
        return this;
    }

    private Instant tick() {
        clock = clock.plusSeconds(10);
        return clock;
    }

    /** A push record by the session of {@code pusher} ({@code null}: no stamp). */
    OwnerFixture push(String sha, String base, String pusherSeat) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", pusherSeat == null ? "unknown" : pusherSeat);
        dims.put("kind", "push");
        dims.put("sha", sha);
        pushes.add(new BoardRow("p" + (++seq), tick(), dims,
            "{\"base\":\"" + base + "\",\"n\":1}", pusherSeat == null ? null : "s" + pusherSeat));
        return this;
    }

    /** A push record stamped with a session of its own, whatever it maps to. */
    OwnerFixture pushStamped(String sha, String base, String session) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "x");
        dims.put("kind", "push");
        dims.put("sha", sha);
        pushes.add(new BoardRow("p" + (++seq), tick(), dims, "{\"base\":\"" + base + "\",\"n\":1}", session));
        return this;
    }

    /** The code the Codex push script prints, and the sha256 of it that the script writes into its record (nexus-o5x5r). */
    static final String CODE = "0123456789abcdef0123456789abcdef";
    static final String CODE_SHA256 = "3eb1bd439947eb762998e566ccc2e099c791118b2f40579cc4f7da2b5061b7f9";

    /**
     * A push record as the Codex push script writes it: the base, the commitment to {@link #CODE}, and the stamp of
     * {@code pusherSeat} ({@code null}: unstamped, as a Codex shell's is).
     */
    OwnerFixture pushCommitted(String sha, String base, String pusherSeat) {
        return pushBody(sha, pusherSeat == null ? null : "s" + pusherSeat,
            "{\"base\":\"" + base + "\",\"n\":1,\"claim_sha256\":\"" + CODE_SHA256 + "\"}");
    }

    /** A push row with a body of the caller's, stamped with the session {@code stamp} (null: unstamped). */
    OwnerFixture pushBody(String sha, String stamp, String body) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", stamp == null ? "unknown" : stamp);
        dims.put("kind", "push");
        dims.put("sha", sha);
        pushes.add(new BoardRow("p" + (++seq), tick(), dims, body, stamp));
        return this;
    }

    /** The claim row the {@code ci_push_claim} tool writes: the earliest row's base and sha, and the code, stamped by {@code seat}. */
    OwnerFixture claim(String sha, String base, String code, String seat) {
        return pushBody(sha, "s" + seat,
            "{\"base\":\"" + base + "\",\"sha\":\"" + sha + "\",\"claim\":\"" + code + "\"}");
    }

    /** A done row with {@code dims.outcome}. */
    OwnerFixture done(String sha, String outcome) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        dims.put("sha", sha);
        dims.put("outcome", outcome);
        dones.add(new BoardRow("d" + (++seq), tick(), dims, "{\"state\":\"concluded\",\"sha\":\"" + sha + "\"}", null));
        return this;
    }

    /** A done row with {@code dims.outcome} and {@code dims.branch_outcome}; a null {@code branchOutcome} omits the dim. */
    OwnerFixture doneBranch(String sha, String outcome, String branchOutcome) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        dims.put("sha", sha);
        dims.put("outcome", outcome);
        if (branchOutcome != null) {
            dims.put("branch_outcome", branchOutcome);
        }
        dones.add(new BoardRow("d" + (++seq), tick(), dims, "{\"state\":\"concluded\",\"sha\":\"" + sha + "\"}", null));
        return this;
    }

    /** A done row with {@code dims.outcome}, no {@code branch_outcome}, and a body whose {@code carried} is null. */
    OwnerFixture doneCarriedNull(String sha, String outcome) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        dims.put("sha", sha);
        dims.put("outcome", outcome);
        dones.add(new BoardRow("d" + (++seq), tick(), dims,
            "{\"state\":\"concluded\",\"sha\":\"" + sha + "\",\"carried\":null}", null));
        return this;
    }

    /**
     * A done row as the adapter writes it today: {@code dims.outcome}, {@code dims.branch_outcome} when not null, and a
     * body with {@code runs} named by workflow ({@code workflowAndConclusion} alternates name and conclusion; a null
     * conclusion is a run not finished) and the given {@code carried} JSON (null: the key is left out).
     */
    OwnerFixture doneWorkflows(String sha, String outcome, String branchOutcome, String carriedJson,
                               String... workflowAndConclusion) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        dims.put("sha", sha);
        dims.put("outcome", outcome);
        if (branchOutcome != null) {
            dims.put("branch_outcome", branchOutcome);
        }
        StringBuilder runs = new StringBuilder();
        for (int i = 0; i < workflowAndConclusion.length; i += 2) {
            String c = workflowAndConclusion[i + 1];
            runs.append(i == 0 ? "" : ",").append("[").append(200 + seq * 10 + i).append(",1,\"")
                .append(workflowAndConclusion[i]).append("\",").append(c == null ? "null" : "\"" + c + "\"").append("]");
        }
        dones.add(new BoardRow("d" + (++seq), tick(), dims, "{\"state\":\"concluded\",\"sha\":\"" + sha + "\",\"runs\":["
            + runs + "]" + (carriedJson == null ? "" : ",\"carried\":" + carriedJson) + "}", null));
        return this;
    }

    /** A done row with the given dims and a body of the caller's, for a shape {@link #doneWorkflows} does not write. */
    OwnerFixture doneRaw(String sha, String outcome, String branchOutcome, String body) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        dims.put("sha", sha);
        dims.put("outcome", outcome);
        if (branchOutcome != null) {
            dims.put("branch_outcome", branchOutcome);
        }
        dones.add(new BoardRow("d" + (++seq), tick(), dims, body, null));
        return this;
    }

    /** A done row before the adapter's result dims: the verdict is in {@code runs} only. */
    OwnerFixture doneRuns(String sha, String... conclusions) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "github");
        dims.put("kind", "sha");
        StringBuilder runs = new StringBuilder();
        for (int i = 0; i < conclusions.length; i++) {
            runs.append(i == 0 ? "" : ",").append("[").append(100 + i).append(",1,\"CI\",")
                .append(conclusions[i] == null ? "null" : "\"" + conclusions[i] + "\"").append("]");
        }
        dones.add(new BoardRow("d" + (++seq), tick(), dims,
            "{\"state\":\"concluded\",\"sha\":\"" + sha + "\",\"runs\":[" + runs + "]}", null));
        return this;
    }

    /** An owner row as the stamper posted it earlier. */
    OwnerFixture ownerRow(OwnerDecision.Post post) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "engine");
        dims.put("kind", post.kind());
        dims.put("sha", post.sha());
        owners.add(new BoardRow("o" + (++seq), tick(), dims, post.bodyJson(), null));
        return this;
    }

    /** The row a decision posted, recorded as if the stamper had written it at {@code now}. */
    OwnerFixture record(OwnerDecision.Decision d, Instant at) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", "engine");
        dims.put("kind", d.post().kind());
        dims.put("sha", d.post().sha());
        Instant last = owners.isEmpty() ? null : owners.getLast().createdAt();
        Instant when = last != null && !at.isAfter(last) ? last.plusSeconds(1) : at;   // rows land in order
        owners.add(new BoardRow(String.format("o%05d", ++seq), when, dims, d.post().bodyJson(), null));
        clock = when;
        return this;
    }

    OwnerFixture ack(String pusherSeat, String sha) {
        return ack(pusherSeat, sha, "s" + pusherSeat);
    }

    /** An ack row with the given {@code from} dim and sender session (null: no session stamp). */
    OwnerFixture ack(String from, String sha, String senderSession) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", from);
        dims.put("kind", "ack");
        dims.put("sha", sha);
        owners.add(new BoardRow("a" + (++seq), tick(), dims, "{}", senderSession));
        return this;
    }

    /** An ack row with the given sender session and an extra {@code via} dim (nexus-gpuil: {@code wake} is seen, not taken). */
    OwnerFixture ackVia(String from, String sha, String senderSession, String via) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", from);
        dims.put("kind", "ack");
        dims.put("sha", sha);
        dims.put("via", via);
        owners.add(new BoardRow("a" + (++seq), tick(), dims, "{}", senderSession));
        return this;
    }

    /** The next row lands at {@code t}. */
    OwnerFixture at(Instant t) {
        clock = t.minusSeconds(10);
        return this;
    }

    /** A {@code disclaim} row on the owner subspace, sent by the session of {@code seat}. */
    OwnerFixture disclaim(String seat, String sha) {
        Map<String, String> dims = new LinkedHashMap<>();
        dims.put("from", seat);
        dims.put("kind", "disclaim");
        dims.put("sha", sha);
        owners.add(new BoardRow("a" + (++seq), tick(), dims, "{}", "s" + seat));
        return this;
    }

    OwnerDecision.Input input() {
        GroupView group = served
            ? new GroupView("push-train", leader, List.copyOf(members), deadlineMinutes, Map.copyOf(byTopic), stallFactor) : null;
        return new OwnerDecision.Input(BASE, List.copyOf(pushes), List.copyOf(dones), List.copyOf(owners), group,
            new Identities(Map.copyOf(stamps), Map.copyOf(presence)), now);
    }

    OwnerDecision.Decision decide() {
        return OwnerDecision.decide(input(), OwnerDecision.Trigger.DONE);
    }

    OwnerDecision.Decision onDeadline() {
        return OwnerDecision.decide(input(), OwnerDecision.Trigger.DEADLINE);
    }

    static Map<String, Object> bodyOf(OwnerDecision.Post post) {
        return MAPPER.convertValue(post.body(), new TypeReference<Map<String, Object>>() { });
    }
}
