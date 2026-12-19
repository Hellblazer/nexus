// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The verdict of a tip whose done row is a per-sha success with an unknown carry ({@link DoneVerdict#REASON_CARRY_FAILED}:
 * {@code carried: null}, no {@code branch_outcome}), read again from its ancestors' rows once they settle.
 *
 * <p>The adapter writes {@code carried: null} when a gated workflow's latest run is still in flight on an earlier tip, and
 * its nonce makes that row final, so without this the tip stays verdict-less for good and a green descendant never
 * closes the red on its ancestors (2026-12-16: 02a3bbe17a over the red at 78754fad47, Service CI running on 26692cd178).
 *
 * <p>The tip {@code D} gets a success verdict when its own runs all concluded success, neutral or skipped, the push
 * records link it, base by base, back to a tip {@code L} that has a success verdict, every tip strictly between them has a
 * done row whose runs all concluded, and every workflow named in those rows that did not succeed on {@code D} concluded
 * {@code success} on the newest of them that ran it. A workflow that succeeded on {@code D} is {@code D}'s own result, so a
 * red of it on an ancestor is closed by {@code D}'s green; a workflow {@code D} ran and did not succeed on (skipped,
 * neutral) covers nothing, as in the carry rule. A red tip between whose done row names no failing run and no non-success
 * carry blocks too: its red is not explained, so it is not known to be covered. Anything that cannot be read (a missing
 * record, a hand push between, an unfinished run, an old row with no {@code runs}) leaves no verdict, as before. A
 * workflow that ran on no tip between {@code L} and {@code D} stands as {@code L} left it, green; a row between that omits
 * a workflow altogether is read the same way (it names no result for it). This never makes a red: it only turns an unknown
 * into a success, on the rows read at that moment, so a red row posted later for a tip between (a rerun that fails)
 * withdraws the success the next time the topic is evaluated, and the red it covered can open again.
 *
 * <p><b>What this rests on, and what is not in this repository.</b> The rows are written by the CI adapter (the conexus
 * GitHub board adapter, a separate repository and deployment), and this class reads them as the adapter shapes them today.
 * It assumes that (1) a row that reads as red names its cause, a failing run in {@code runs} or a non-success entry in
 * {@code carried}; (2) a {@code runs} list is complete when its {@code n} equals its size (a larger {@code n} means entries
 * were dropped); (3) a workflow carries the same name in every row, cut to 64 characters; (4) a run still in flight is a
 * null conclusion, and the early rows of a tip carry nulls until its runs settle. When one of these does not hold the
 * class fails toward no verdict: the tip stays as it was and the red stays open, never the reverse. The root fix is in
 * the adapter, which should post D's done row again (a new nonce) once the carried run settles; this class is the
 * engine-side backstop for an adapter that does not.
 */
final class LateCarry {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final Set<String> NOT_A_FAILURE = Set.of("success", "neutral", "skipped");
    /** How far back the base links are followed before giving up (more pushes than a red's suspects ever hold). */
    static final int MAX_LINKS = 50;

    private LateCarry() {
    }

    /**
     * Adds a success verdict to {@code verdicts} for each tip of {@code chain} that has none and whose newest done row is a
     * per-sha success with an unknown carry, when its ancestors' rows show the carry green. Tips are visited in chain
     * order, so a tip resolved here can be the green {@code L} of a later one.
     *
     * @param newestDone the newest done row of each sha
     * @return each tip resolved here, with the tip {@code L} whose success verdict its derivation rests on
     */
    static Map<String, String> resolve(List<PushChain.Node> chain, List<BoardRow> pushes, Map<String, BoardRow> newestDone,
                        Map<String, DoneVerdict.Verdict> verdicts) {
        Map<String, BoardRow> recorded = new HashMap<>();
        pushes.stream().sorted(java.util.Comparator.comparing(BoardRow::createdAt).thenComparing(BoardRow::id))
            .forEach(p -> {
                if (p.sha() != null && !p.sha().isBlank()) {
                    recorded.putIfAbsent(p.sha(), p);
                }
            });
        Map<String, String> resolved = new LinkedHashMap<>();
        for (PushChain.Node n : chain) {
            String sha = n.sha();
            BoardRow row = newestDone.get(sha);
            if (verdicts.containsKey(sha) || row == null
                || !DoneVerdict.REASON_CARRY_FAILED.equals(DoneVerdict.resolve(row).reason())) {
                continue;
            }
            String from = greenFromAncestors(sha, row, recorded, newestDone, verdicts);
            if (from != null) {
                verdicts.put(sha, new DoneVerdict.Verdict(sha, DoneVerdict.OK));
                resolved.put(sha, from);
            }
        }
        return resolved;
    }

    /** The tip {@code L} the derivation rests on, or null when no success can be derived. */
    private static String greenFromAncestors(String tip, BoardRow tipRow, Map<String, BoardRow> recorded,
                                              Map<String, BoardRow> newestDone, Map<String, DoneVerdict.Verdict> verdicts) {
        Map<String, String> ran = runs(tipRow);
        if (ran == null || ran.isEmpty()
            || ran.values().stream().anyMatch(c -> c == null || !NOT_A_FAILURE.contains(c))) {
            return null;   // no runs listed, or a run of its own that is unfinished or did not pass: outcome=success is not backed
        }
        Set<String> covered = new HashSet<>();   // what the tip's own green answers for: a success, not a skip
        ran.forEach((workflow, conclusion) -> {
            if (DoneVerdict.OK.equals(conclusion)) {
                covered.add(workflow);
            }
        });
        // The tips between the green and this one, newest first, by push-record base links only.
        List<String> between = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        String cur = tip;
        String green;
        for (int i = 0; ; i++) {
            BoardRow push = recorded.get(cur);
            String base = push == null ? null : PushChain.baseOf(push);
            if (base == null || i >= MAX_LINKS || !seen.add(base)) {
                return null;   // no record, a hand push, a cycle, or too far: what ran between cannot be read
            }
            DoneVerdict.Verdict v = verdicts.get(base);
            if (v != null && DoneVerdict.OK.equals(v.outcome())) {
                green = base;
                break;
            }
            between.add(base);
            cur = base;
        }
        Map<String, String> latest = new LinkedHashMap<>();
        for (String sha : between) {
            BoardRow row = newestDone.get(sha);
            Map<String, String> theirs = row == null ? null : runs(row);
            if (theirs == null) {
                return null;   // the tip has not settled, or its row lists no runs
            }
            for (Map.Entry<String, String> e : theirs.entrySet()) {
                if (e.getValue() == null) {
                    return null;   // a run on it is not finished
                }
                if (!covered.contains(e.getKey())) {
                    latest.putIfAbsent(e.getKey(), e.getValue());   // newest first: the first seen is the latest
                }
            }
            if (!redIsExplained(row, theirs)) {
                return null;
            }
        }
        // A workflow no tip between ran, but that a row between carried as anything but success, blocks too: L's green
        // should have covered it, and the carry says otherwise.
        for (String sha : between) {
            for (Map.Entry<String, String> e : carried(newestDone.get(sha)).entrySet()) {
                if (!covered.contains(e.getKey()) && !latest.containsKey(e.getKey()) && !DoneVerdict.OK.equals(e.getValue())) {
                    return null;
                }
            }
        }
        return latest.values().stream().allMatch(DoneVerdict.OK::equals) ? green : null;
    }

    /**
     * Whether a row that reads as a red names its cause: a run that did not conclude success, neutral or skipped, or a
     * carried entry that is not success. A red tip's own failing workflow is then judged by the caller (covered by the
     * tip, or the newest result); a red nobody can account for (a {@code branch_outcome} with no visible cause) is not
     * known to be covered.
     */
    private static boolean redIsExplained(BoardRow row, Map<String, String> theirs) {
        DoneVerdict.Verdict v = DoneVerdict.of(row).orElse(null);
        if (v == null || !DoneVerdict.RED.equals(v.outcome())) {
            return true;
        }
        return theirs.values().stream().anyMatch(c -> !NOT_A_FAILURE.contains(c))
            || carried(row).values().stream().anyMatch(c -> !DoneVerdict.OK.equals(c));
    }

    /** Each workflow's conclusion in a done row's readable {@code carried} list ({@code [workflow, run, conclusion, sha]}). */
    private static Map<String, String> carried(BoardRow row) {
        Map<String, String> out = new LinkedHashMap<>();
        try {
            JsonNode body = row.body() == null ? null : MAPPER.readTree(row.body());
            if (body != null && body.path("carried").isArray()) {
                for (JsonNode e : body.get("carried")) {
                    if (e.isArray() && e.size() >= 3 && e.get(0).isTextual()) {
                        out.merge(e.get(0).asText(), e.get(2).isTextual() ? e.get(2).asText() : "unknown",
                            (a, b) -> DoneVerdict.OK.equals(a) ? b : a);
                    }
                }
            }
        } catch (java.io.IOException e) {
            out.put("", "unknown");   // unreadable: block, whatever the tip ran
        }
        return out;
    }

    /**
     * Each workflow's conclusion in a done row's {@code runs} ({@code [run, attempt, workflow, conclusion]}; null for a run
     * not finished), or null when the body has no readable runs. Of two runs of one workflow, a conclusion other than
     * success wins.
     */
    static Map<String, String> runs(BoardRow row) {
        JsonNode body;
        try {
            body = row.body() == null ? null : MAPPER.readTree(row.body());
        } catch (java.io.IOException e) {
            return null;
        }
        if (body == null || !body.path("runs").isArray()) {
            return null;
        }
        long n = body.path("n").isNumber() ? body.get("n").asLong() : 0;
        if (n > body.get("runs").size()) {
            return null;   // trailing runs were dropped: an unlisted one may be the gated workflow
        }
        Map<String, String> out = new LinkedHashMap<>();
        for (JsonNode run : body.get("runs")) {
            if (!run.isArray() || run.size() < 4 || !run.get(2).isTextual()) {
                return null;
            }
            String name = run.get(2).asText();
            String c = run.get(3).isTextual() ? run.get(3).asText() : null;
            if (!out.containsKey(name) || DoneVerdict.OK.equals(out.get(name))) {
                out.put(name, c);   // of two runs of one workflow, anything but success wins
            }
        }
        return out;
    }
}
