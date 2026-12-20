// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.board;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import dev.nexus.service.db.TokenHashing;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Function;
import java.util.regex.Pattern;

/**
 * Develop's tips in commit order (RDR-252 "Develop's state from commit order"). Push records link each {@code base}
 * to its tip, and the chain, never arrival time, orders two tips it links. A tip that a verdict names but no push
 * record does is a node too (a hand push, a back-merge), found only through its CI post.
 *
 * <p>A node whose {@code base} matches no node starts a segment. Segments are placed by the time of their first node
 * (the push record's, or the CI post's for a node with no record), and each segment but the first is marked
 * {@code gapBefore}: the chain has a gap there, and what lies past it is ordered by the posts' own times, best
 * effort. A base that equals a verdict-only node links to it, so a green tip with no push record still anchors the
 * pushes after it without a gap.
 */
public final class PushChain {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    /**
     * A tip: its sha, its push record (null when none names it), whether the chain has a gap before it, and the
     * tip's later push rows in (createdAt, id) order (a claim row of a Codex thread; see {@link #pusherOf}).
     */
    public record Node(String sha, BoardRow push, boolean gapBefore, List<BoardRow> later) {
        public Node(String sha, BoardRow push, boolean gapBefore) {
            this(sha, push, gapBefore, List.of());
        }

        public boolean recorded() {
            return push != null;
        }
    }

    private static final Pattern HEX32 = Pattern.compile("[0-9a-fA-F]{32}");
    private static final Pattern HEX64 = Pattern.compile("[0-9a-fA-F]{64}");

    private PushChain() {
    }

    /**
     * The tips in commit order.
     *
     * @param pushes        the rows of the {@code --push} subspace
     * @param verdictTimes  for each sha with a success or failure verdict, the time of its earliest verdict post (it keys a tip no push record names)
     */
    public static List<Node> order(List<BoardRow> pushes, Map<String, Instant> verdictTimes) {
        Map<String, BoardRow> recorded = new LinkedHashMap<>();
        Map<String, String> baseOf = new LinkedHashMap<>();
        Map<String, List<BoardRow>> laterOf = new LinkedHashMap<>();
        List<BoardRow> sorted = new ArrayList<>(pushes);
        sorted.sort(Comparator.comparing(BoardRow::createdAt).thenComparing(BoardRow::id));
        for (BoardRow p : sorted) {
            String sha = p.sha();
            if (sha == null || sha.isBlank()) {
                continue;
            }
            if (recorded.containsKey(sha)) {
                laterOf.computeIfAbsent(sha, k -> new ArrayList<>()).add(p);
                continue;
            }
            recorded.put(sha, p);
            baseOf.put(sha, baseOf(p));
        }
        Map<String, Instant> key = new LinkedHashMap<>();
        recorded.forEach((sha, p) -> key.put(sha, p.createdAt()));
        verdictTimes.forEach((sha, at) -> key.putIfAbsent(sha, at));

        Map<String, String> parent = new LinkedHashMap<>();
        Map<String, List<String>> children = new LinkedHashMap<>();
        baseOf.forEach((sha, base) -> {
            if (base != null && !base.equals(sha) && key.containsKey(base)) {
                parent.put(sha, base);
                children.computeIfAbsent(base, b -> new ArrayList<>()).add(sha);
            }
        });
        Comparator<String> byKey = Comparator.<String, Instant>comparing(key::get).thenComparing(s -> s);
        children.values().forEach(c -> c.sort(byKey));

        List<String> roots = new ArrayList<>();
        key.keySet().stream().filter(s -> !parent.containsKey(s)).sorted(byKey).forEach(roots::add);
        List<Node> out = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        boolean first = true;
        for (String root : roots) {
            walk(root, !first, recorded, laterOf, children, seen, out);
            first = false;
        }
        // A cycle of bases (never produced by a push) has no root; place what is left by time, each as a gap.
        key.keySet().stream().filter(s -> !seen.contains(s)).sorted(byKey)
            .forEach(s -> walk(s, true, recorded, laterOf, children, seen, out));
        return out;
    }

    private static void walk(String start, boolean gapBefore, Map<String, BoardRow> recorded,
                             Map<String, List<BoardRow>> laterOf, Map<String, List<String>> children,
                             Set<String> seen, List<Node> out) {
        // Depth-first, children in time order; iterative, so a long chain cannot overflow the stack.
        java.util.ArrayDeque<String> stack = new java.util.ArrayDeque<>();
        stack.push(start);
        boolean gap = gapBefore;
        while (!stack.isEmpty()) {
            String sha = stack.pop();
            if (!seen.add(sha)) {
                continue;
            }
            out.add(new Node(sha, recorded.get(sha), gap, laterOf.getOrDefault(sha, List.of())));
            gap = false;
            List<String> kids = children.getOrDefault(sha, List.of());
            for (int i = kids.size() - 1; i >= 0; i--) {
                stack.push(kids.get(i));
            }
        }
    }

    /**
     * The tips the push rows name, each with its earliest row and its later rows in (createdAt, id) order, keyed by
     * sha, no chain and no gap marks. For a reader that asks who pushed a tip without ordering the tips
     * ({@link UnrecordedTips}).
     */
    static Map<String, Node> nodesBySha(List<BoardRow> pushes) {
        Map<String, BoardRow> first = new LinkedHashMap<>();
        Map<String, List<BoardRow>> later = new LinkedHashMap<>();
        List<BoardRow> sorted = new ArrayList<>(pushes);
        sorted.sort(Comparator.comparing(BoardRow::createdAt).thenComparing(BoardRow::id));
        for (BoardRow p : sorted) {
            String sha = p.sha();
            if (sha == null || sha.isBlank()) {
                continue;
            }
            if (first.containsKey(sha)) {
                later.computeIfAbsent(sha, k -> new ArrayList<>()).add(p);
            } else {
                first.put(sha, p);
            }
        }
        Map<String, Node> out = new LinkedHashMap<>();
        first.forEach((sha, p) -> out.put(sha, new Node(sha, p, false, later.getOrDefault(sha, List.of()))));
        return out;
    }

    /**
     * Who pushed a tip (nexus-o5x5r): the identity the earliest row's own stamp maps to, as ever; else the identity of
     * the first later row, in (createdAt, id) order, that claims the push, else null. A row claims the push only when
     * the earliest row carries {@code claim_sha256} (the push script writes it only under a Codex marker), the row's
     * {@code claim} is exactly 32 hex digits whose sha256 is that commitment, its {@code base} equals the earliest
     * row's and is not null, and its stamp maps to an identity. A claim with no mapped stamp is skipped, so a thread
     * whose stamp did not land can call again. Every pusher without a commitment gets the answer it always got.
     *
     * @param identityOf the identity a stamp maps to, or null (a null or blank stamp too)
     */
    static String pusherOf(Node node, Function<String, String> identityOf) {
        if (node.push() == null) {
            return null;
        }
        String own = identityOf.apply(node.push().senderSession());
        return own != null ? own : claimant(node, identityOf);
    }

    /** Whether {@link #pusherOf} names the pusher through a claim row and not through the earliest row's own stamp. */
    static boolean namedByClaim(Node node, Function<String, String> identityOf) {
        return node.push() != null && identityOf.apply(node.push().senderSession()) == null
            && claimant(node, identityOf) != null;
    }

    /** The earliest row's {@code claim_sha256} (64 hex digits, lower-cased), or null when it carries none. */
    static String commitment(Node node) {
        if (node.push() == null) {
            return null;
        }
        String c = text(node.push(), "claim_sha256");
        return c != null && HEX64.matcher(c).matches() ? c.toLowerCase(java.util.Locale.ROOT) : null;
    }

    private static String claimant(Node node, Function<String, String> identityOf) {
        String commitment = commitment(node);
        String base = commitment == null ? null : baseOf(node.push());
        if (base == null || base.isBlank()) {
            return null;
        }
        for (BoardRow r : node.later()) {
            String claim = text(r, "claim");
            if (claim == null || !HEX32.matcher(claim).matches() || !base.equals(baseOf(r))
                || !commitment.equals(TokenHashing.sha256Hex(claim))) {
                continue;
            }
            String id = identityOf.apply(r.senderSession());
            if (id != null) {
                return id;
            }
        }
        return null;
    }

    private static String text(BoardRow row, String field) {
        try {
            JsonNode body = row.body() == null ? null : MAPPER.readTree(row.body());
            return body != null && body.hasNonNull(field) && body.get(field).isTextual() ? body.get(field).asText() : null;
        } catch (java.io.IOException e) {
            return null;
        }
    }

    static String baseOf(BoardRow push) {
        try {
            JsonNode body = push.body() == null ? null : MAPPER.readTree(push.body());
            return body != null && body.hasNonNull("base") ? body.get("base").asText() : null;
        } catch (java.io.IOException e) {
            return null;
        }
    }
}
