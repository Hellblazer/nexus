// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HexFormat;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;

/**
 * RDR-236 Phase 4 Step 2 (nexus-6pfgb.66): the engine's chunk-metadata allow-list. A client write that names a
 * metadata key outside {@link ChunkMetadataKeys#CHUNK} is counted ({@link ChunkKeyAllowlistActivity}) and logged as
 * one rate-limited {@code chunk_metadata_key_would_refuse} line in either mode (Steps 2a and 2b). What follows is the
 * runtime {@link ChunkKeyCheckMode} (Step 2c, {@code NX_CHUNK_KEY_CHECK_MODE}):
 * <ul>
 *   <li>{@link ChunkKeyCheckMode#LOG_ONLY} (the default when the variable is unset): the write proceeds exactly as
 *       before; nothing here refuses, rewrites or drops a key;</li>
 *   <li>{@link ChunkKeyCheckMode#ENFORCE}: {@link #observe} returns a {@link Refusal} and the handler answers the typed
 *       422 {@code chunk_metadata_key_refused} before any write, embed or ledger effect. The refusal is a property of
 *       the request's own metadata keys as sent; it does not hang off the count (see seam 2 below).</li>
 * </ul>
 *
 * <p><b>Which keys.</b> The client may write the CHUNK keys only. Every other key is an offender, and its class
 * names where it belongs: {@code document} (the catalog document), {@code position} (the manifest row), {@code
 * legacy} (retired, swept), or {@code other}. The engine-owned row keys are deliberately not a class: this source
 * may not name them ({@code EngineOwnedPredicateIntegrationTest}), and a client that sends one is {@code other}.
 *
 * <p><b>Which collections.</b> A collection named with one of {@link ChunkKeyPlan#BYPASS_PREFIXES} is skipped, the
 * same exemption the database CHECK carries. The prefixes come from that constant and are not written here.
 *
 * <p><b>Which routes.</b> The handlers call {@link #observe} before the write on every client route that writes
 * chunk metadata: {@code upsert-chunks} and {@code update-metadata} (vector handler), and {@code write_many},
 * {@code append} and {@code append_many} when they carry {@code chunks} (catalog handler, through the combined write
 * service). {@code delete_keys} and {@code metadata_delete_keys} are not inspected: they only remove keys.
 *
 * <p><b>Never fails a write by itself: fail open, and count it.</b> The check catches every RuntimeException, counts it
 * ({@link ChunkKeyAllowlistActivity#checkFailedTotal}, {@code chunk_metadata_key_check_failed_total} on {@code
 * /v1/status}) and logs it (debug in log mode, warn in enforce, where it means a request that should have been refused
 * was let through), and the write proceeds; a failure of the check never becomes a 5xx. Sam's ruling of 2026-11-28
 * (T2 nexus [50250]): fail open and count, in enforce too. Failing closed later is one line in the catch.
 *
 * <p><b>The log line in enforce.</b> The event keeps its name {@code chunk_metadata_key_would_refuse} in both modes, so
 * the Step 2b reader and its filters keep working; in enforce the line ends with {@code refused=true}, and a log-only
 * line is byte for byte what Step 2a wrote.
 *
 * <p><b>What the line and the counters name.</b> Step 2b reads the log to find who writes which key, so the line
 * names the writer. The line carries the route, tenant, collection, the offending keys (the {@code other} keys
 * first, then the known classes, see {@link #keyList}), the client's {@code User-Agent} and {@code
 * X-Nexus-Client-Version}, and the {@code source_agent} of the first offending chunk (the ownerless line names its
 * first unowned chunk the same way). The limiter key is route, tenant, collection, a signature of the offending key
 * set and the client, so a second client or a second key set in the same collection logs its own line in the same
 * minute; the limiter's bound ({@link OwnerlessLogLimiter#MAX_KEYS} keys plus one overflow bucket) is what keeps the
 * log finite. {@link ChunkKeyAllowlistActivity} keeps the total and the counts by route and class, and those are the
 * complete signal; the line is a sample. The status route carries no key name and no client text, because it has no
 * tenant scope and that text is one tenant's; the per-key and per-client detail is in this line only. Every
 * client-controlled text (collection, user agent, version, source agent, key names) is cleaned and cut by {@link
 * OwnerlessLogText}, so none can forge a field.
 *
 * <p><b>Seams: what the count is, and is not.</b> Read the numbers with these in mind.
 * <ol>
 *   <li>The check runs before the write, so a request is counted even when a later step refuses or fails it: the
 *       ownerless 422, an embed failure, an unregistered collection, a supersede refusal in the combined write. A
 *       request the client retries or re-sends is counted each time it arrives; these routes keep no replay ledger.
 *       The count is requests that offered a key, not writes that stored one.</li>
 *   <li>The append routes ({@code append}, {@code append_many}) observe every chunk in the body. The combined write
 *       later drops a chunk no manifest row references, and keeps the first of two chunks with one chash, so those
 *       routes can count an offending chunk the service never stores. Enforce refuses on the request's metadata
 *       keys as sent, so a request carrying an offending chunk the combined write would have dropped is refused all
 *       the same; the refusal does not depend on what the service would store.</li>
 *   <li>Writers inside the engine are not seen: {@code ReembedRunner.moveDocsCombined} and the {@code gc} restore
 *       SQL copy stored metadata verbatim and never pass a handler. A PDF pipeline row staged before an upgrade is
 *       uploaded later by a client, through {@code upsert-chunks}; it is seen only then, and only if that client
 *       sends the staged keys.</li>
 *   <li>The test tree seeds legacy-keyed rows through these routes on purpose (dozens of test files): an engine
 *       booted by a test counts them, and only a production engine's counters mean anything.</li>
 * </ol>
 */
public final class ChunkKeyAllowlistCheck {

    private static final Logger log = LoggerFactory.getLogger(ChunkKeyAllowlistCheck.class);

    /** Longest user-agent, client-version and key text the line carries (the ownerless line's bound). */
    static final int FIELD_MAX = 120;
    /** Longest single offending key the line carries. */
    static final int KEY_MAX = 64;
    /** Most offending keys the line names; the count of the rest follows. */
    static final int KEYS_MAX = 16;

    /** Where an offending key belongs. */
    enum KeyClass {
        DOCUMENT("document", "DOCUMENT", "catalog"),
        POSITION("position", "POSITION", "manifest"),
        LEGACY("legacy", "LEGACY", "retired"),
        OTHER("other", "UNKNOWN", "none");

        private final String wire;
        private final String refusedClass;
        private final String home;

        KeyClass(String wire, String refusedClass, String home) {
            this.wire = wire;
            this.refusedClass = refusedClass;
            this.home = home;
        }

        String wire() {
            return wire;
        }
    }

    /** Most offending keys the 422 body names; {@link Refusal#keysTotal} says how many offended. */
    static final int REFUSED_KEYS_MAX = 100;
    /** Longest offending key the 422 body carries (a longer one is cut). */
    static final int REFUSED_KEY_MAX = 256;

    /** One offending key as the 422 body names it: the key, its class and the place it belongs. */
    public record RefusedKey(String key, String keyClass, String home) { }

    /**
     * What {@link #observe} found in ENFORCE mode: the data of the typed 422 {@code chunk_metadata_key_refused}.
     *
     * @param route          the route constant the handler passed
     * @param collection     the collection the request named, as sent
     * @param keys           the distinct offending keys in key order, at most {@link #REFUSED_KEYS_MAX}
     * @param keysTotal      how many distinct keys offended (more than {@code keys.size()} when the list was cut)
     * @param refusedChunks  chunks of the request that carried at least one offending key
     * @param requested      chunks the request carried
     */
    public record Refusal(String route, String collection, List<RefusedKey> keys, int keysTotal, int refusedChunks,
                          int requested) {
    }

    private final OwnerlessLogLimiter limiter;
    private final ChunkKeyCheckPolicy policy;
    /** Test seam: when set, runs inside the check's try block, so a test can force an internal error. */
    private volatile Runnable faultForTests;

    /** The mode comes from {@value ChunkKeyCheckMode#ENV}; an invalid value fails here, as the boot does. */
    public ChunkKeyAllowlistCheck() {
        this(ChunkKeyCheckPolicy.fromEnv());
    }

    public ChunkKeyAllowlistCheck(ChunkKeyCheckPolicy policy) {
        this(new OwnerlessLogLimiter(System::currentTimeMillis, ChunkKeyAllowlistActivity::recordLogOverflow), policy);
    }

    ChunkKeyAllowlistCheck(OwnerlessLogLimiter limiter) {
        this(limiter, ChunkKeyCheckPolicy.fromEnv());
    }

    ChunkKeyAllowlistCheck(OwnerlessLogLimiter limiter, ChunkKeyCheckPolicy policy) {
        this.limiter = limiter;
        this.policy = java.util.Objects.requireNonNull(policy, "policy");
    }

    /** Test seam: {@code null} clears. Production never sets it. */
    public void setFaultForTests(Runnable fault) {
        this.faultForTests = fault;
    }

    /** The mode holder this check applies; the status route reports it and tests flip it. */
    public ChunkKeyCheckPolicy policy() {
        return policy;
    }

    /** Drops this check's log windows for {@code tenant} (the test-only tenant reset route); returns how many. */
    public int evictTenant(String tenant) {
        return limiter.evictTenant(tenant);
    }

    /** True when {@code collection} carries a bypass prefix: its rows are outside the allow-list. */
    static boolean isBypass(String collection) {
        if (collection == null) {
            return false;
        }
        for (String prefix : ChunkKeyPlan.BYPASS_PREFIXES) {
            if (collection.startsWith(prefix)) {
                return true;
            }
        }
        return false;
    }

    /** The class of a key that is not a CHUNK key. */
    static KeyClass classify(String key) {
        if (ChunkMetadataKeys.DOCUMENT.contains(key)) {
            return KeyClass.DOCUMENT;
        }
        if (ChunkMetadataKeys.POSITION.contains(key)) {
            return KeyClass.POSITION;
        }
        if (ChunkMetadataKeys.LEGACY.contains(key)) {
            return KeyClass.LEGACY;
        }
        return KeyClass.OTHER;
    }

    /**
     * Observe one chunk-write request's metadata objects. A null or non-map element is skipped. The request is counted
     * and logged in either mode; in ENFORCE the caller gets a {@link Refusal} and must answer 422 before any write.
     *
     * @param metadatas     the incoming metadata object of each chunk of the request
     * @param requested     how many chunks the request carries (the line names it beside the offending count)
     * @param userAgent     the request's {@code User-Agent}; may be null
     * @param clientVersion the request's {@code X-Nexus-Client-Version}; null or blank reads as {@code absent}
     * @return the refusal to send, or null: nothing offended, the collection is a bypass, the mode is log-only, or the
     *         check itself failed (it never fails a write)
     */
    public Refusal observe(String tenant, String collection, String route, Collection<?> metadatas, int requested,
                        String userAgent, String clientVersion) {
        ChunkKeyCheckMode mode = policy.mode();   // read once: one request sees one mode
        try {
            if (metadatas == null || metadatas.isEmpty() || isBypass(collection)) {
                return null;
            }
            Runnable fault = faultForTests;
            if (fault != null) {
                fault.run();
            }
            Map<String, KeyClass> offending = new TreeMap<>();   // raw key -> class
            Map<?, ?> firstOffending = null;
            int offendingChunks = 0;
            for (Object m : metadatas) {
                if (!(m instanceof Map<?, ?> meta)) {
                    continue;
                }
                boolean offends = false;
                for (Object k : meta.keySet()) {
                    if (k instanceof String key && !ChunkMetadataKeys.CHUNK.contains(key)) {
                        offending.put(key, classify(key));
                        offends = true;
                    }
                }
                if (offends) {
                    offendingChunks++;
                    if (firstOffending == null) {
                        firstOffending = meta;
                    }
                }
            }
            ChunkKeyAllowlistActivity.recordChecked();
            if (offending.isEmpty()) {
                return null;
            }
            String ua = OwnerlessLogText.quoted(userAgent, FIELD_MAX);
            String version = OwnerlessLogText.quoted(clientVersion, FIELD_MAX);
            Map<String, KeyClass> cleaned = new TreeMap<>();     // cleaned key text -> class
            offending.forEach((k, c) -> cleaned.put(keyText(k), c));
            ChunkKeyAllowlistActivity.recordWouldRefuse(route, cleaned);
            Refusal refusal = null;
            if (mode == ChunkKeyCheckMode.ENFORCE) {
                ChunkKeyAllowlistActivity.recordRefused();
                refusal = refusal(route, collection, offending, offendingChunks, requested);
            }
            // One line per route, tenant, collection, key set and client per window: a second writer or a second
            // key set in the same collection is not the first one's suppressed repeat. The delimiter is stripped
            // from client text so a tenant-keyed eviction (which matches |tenant|) reads only the tenant field.
            // The refusal is decided above: a failure of the limiter or the log line must never let a refused
            // request through, so it is contained here.
            try {
                String limiterKey = route + "|" + tenant + "|" + OwnerlessLogText.quoted(collection, FIELD_MAX) + "|"
                    + signature(offending.keySet()) + "|" + ua.replace('|', '/') + "|" + version.replace('|', '/');
                long suppressed = limiter.tryAcquire(limiterKey);
                if (suppressed >= 0) {
                    log.warn("event=chunk_metadata_key_would_refuse route={} tenant={} collection=\"{}\" offending_keys=\"{}\" "
                            + "offending_chunks={} requested={} user_agent=\"{}\" client_version=\"{}\" source_agent=\"{}\" "
                            + "suppressed_since_last={}" + (refusal != null ? " refused=true" : ""),
                        route, tenant, OwnerlessLogText.quoted(collection, 256), keyList(cleaned), offendingChunks,
                        requested, ua, version, sourceAgent(firstOffending), suppressed);
                }
            } catch (RuntimeException e) {
                log.debug("event=chunk_metadata_key_log_failed route={} error={}", route, e.toString());
            }
            return refusal;
        } catch (RuntimeException e) {
            ChunkKeyAllowlistActivity.recordCheckFailed();
            if (mode == ChunkKeyCheckMode.ENFORCE) {
                log.warn("event=chunk_metadata_key_check_failed route={} mode=enforce error={}", route, e.toString());
            } else {
                log.debug("event=chunk_metadata_key_check_failed route={} error={}", route, e.toString());
            }
            // Fail open (Sam, T2 nexus [50250]): the write proceeds. To fail closed in enforce instead, add here:
            //   if (mode == ChunkKeyCheckMode.ENFORCE) throw e;   (the handlers' catch-all answers 500, nothing written)
            return null;
        }
    }

    private static Refusal refusal(String route, String collection, Map<String, KeyClass> offending,
                                   int offendingChunks, int requested) {
        List<RefusedKey> keys = new ArrayList<>();
        for (var e : offending.entrySet()) {
            if (keys.size() == REFUSED_KEYS_MAX) {
                break;
            }
            String key = e.getKey();
            keys.add(new RefusedKey(key.length() > REFUSED_KEY_MAX ? key.substring(0, REFUSED_KEY_MAX) : key,
                e.getValue().refusedClass, e.getValue().home));
        }
        return new Refusal(route, collection, List.copyOf(keys), offending.size(), offendingChunks, requested);
    }

    /** The first offending chunk's {@code source_agent}, cleaned like the other client fields; {@code absent} if none. */
    private static String sourceAgent(Map<?, ?> chunkMetadata) {
        Object v = chunkMetadata == null ? null : chunkMetadata.get("source_agent");
        return OwnerlessLogText.quoted(v instanceof String s ? s : null, FIELD_MAX);
    }

    /** A short stable digest of the offending key set, bounded however many keys offend. */
    private static String signature(Collection<String> sortedKeys) {
        try {
            MessageDigest sha = MessageDigest.getInstance("SHA-256");
            for (String k : sortedKeys) {
                sha.update(k.getBytes(StandardCharsets.UTF_8));
                sha.update((byte) '\n');
            }
            return HexFormat.of().formatHex(sha.digest(), 0, 8);
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);   // SHA-256 is mandatory on every JVM; caught by observe
        }
    }

    /**
     * {@code class:key} pairs, comma separated. The {@code other} keys, the ones a reader has to classify, come first
     * and in full up to {@link #KEYS_MAX}, then {@code other:+N} for the rest. A known class (document, position,
     * legacy) follows as its keys when they all fit in the slots {@code other} left, and otherwise as one {@code
     * class:+N} count, so a client that sends twenty retired keys and one unknown key still has the unknown key
     * named. Keys are already cleaned by {@link #keyText}.
     */
    static String keyList(Map<String, KeyClass> offending) {
        Map<KeyClass, TreeSet<String>> byClass = new java.util.EnumMap<>(KeyClass.class);
        for (var e : offending.entrySet()) {
            byClass.computeIfAbsent(e.getValue(), c -> new TreeSet<>()).add(e.getKey());
        }
        List<String> parts = new ArrayList<>();
        TreeSet<String> others = byClass.getOrDefault(KeyClass.OTHER, new TreeSet<>());
        int listed = 0;
        for (String k : others) {
            if (listed == KEYS_MAX) {
                break;
            }
            parts.add("other:" + k);
            listed++;
        }
        if (others.size() > listed) {
            parts.add("other:+" + (others.size() - listed));
        }
        for (KeyClass c : new KeyClass[] {KeyClass.DOCUMENT, KeyClass.POSITION, KeyClass.LEGACY}) {
            TreeSet<String> keys = byClass.get(c);
            if (keys == null) {
                continue;
            }
            if (listed + keys.size() <= KEYS_MAX) {
                keys.forEach(k -> parts.add(c.wire + ":" + k));
                listed += keys.size();
            } else {
                parts.add(c.wire + ":+" + keys.size());
            }
        }
        return String.join(",", parts);
    }

    /**
     * A key is client text: cleaned, cut, and stripped of the two delimiters of {@link #keyList}, of {@code =} and of
     * spaces, so it cannot start a {@code key=value} field of its own inside the quotes.
     */
    static String keyText(String key) {
        String text = OwnerlessLogText.plain(key, KEY_MAX)
            .replace(',', '.').replace(':', '.').replace('=', '~').replace(' ', '_')
            .replace('"', '\'').replace('\\', '/');
        return text.isEmpty() ? "empty" : text;
    }
}
