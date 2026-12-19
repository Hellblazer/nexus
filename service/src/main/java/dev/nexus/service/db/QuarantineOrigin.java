// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import static dev.nexus.service.jooq.nexus.Tables.CATALOG_COLLECTIONS;
import static dev.nexus.service.jooq.nexus.Tables.CHUNKS;

import dev.nexus.service.datamove.Gate3;
import dev.nexus.service.vectors.PgVectorRepository;
import org.jooq.Condition;
import org.jooq.DSLContext;
import org.jooq.Field;
import org.jooq.JSONB;
import org.jooq.impl.DSL;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;

/**
 * The quarantine rows of one ORIGIN collection, found, deleted and retagged inside the caller's transaction
 * (nexus-wbfpw.68 producer half, nexus-wbfpw.71; Sam, 2026-10-03, option (b)).
 *
 * <p>RDR-192 Day 2 says every move and expiry of a quarantined chunk is audited. Collection delete and rename
 * were the paths that broke it: delete removed the origin's rows by {@code collection = name} and left its
 * {@code quarantine-} sibling behind, rename left the sibling's rows tagged for a name that no longer exists.
 * Both produce rows that nothing expires. Here the delete takes them with the origin and the rename retags them,
 * each with one {@code gc_audit} row per sibling, written in the same transaction as the change it documents.
 *
 * <p><strong>Which rows are an origin's.</strong> A quarantine row belongs to {@code X} when it sits in a
 * registered quarantine collection and either carries {@code metadata.origin_collection = X} (what the engine's
 * move and the client's move both write), or carries no tag at all and can be attributed to {@code X} alone:
 * it sits in {@code quarantine-X} (the reaper's name, which embeds the origin exactly, so this arm is
 * unconditional), or it sits in the sibling derived from {@code X}'s catalog ROW
 * ({@code quarantine-<content_type>__<owner_id>__<embedding_model>__<model_version>}, the client's name) AND
 * {@code X} is the only registered live collection ({@code superseded_by = ''}, not a quarantine collection)
 * with those row attributes. When another live collection shares them (a slug twin and a conformant twin, say)
 * an untagged row in the shared sibling could be either's, so neither claims it: it stays where it is instead
 * of being deleted with, or retagged for, the wrong origin. A rename tombstone does not count as a twin (it is
 * retired), and a rename leaves its own target out of the count, because the target is registered with
 * {@code X}'s attributes by the time the retag runs. A row tagged for another origin is never {@code X}'s,
 * whichever sibling it sits in, so two origins that share a sibling each take only their own tagged rows. The
 * set is the one {@link PgVectorRepository#resolveQuarantineSiblings} and the restore function already use,
 * plus the untagged case they treat as "any origin that asks".
 *
 * <p>Statements are typed jOOQ, no SQL template ({@code RawSqlGateTest}). Nothing here writes a manifest table,
 * so none of it needs {@code DeadlockRetry} of its own; the two callers that matter are already inside
 * {@code manifestWriteTxn}.
 */
public final class QuarantineOrigin {

    /**
     * The name prefix a quarantine collection is LABELLED with (the reaper's {@code quarantine-<origin>}, the
     * client's row-derived sibling). Since RDR-229 P2.5 it builds and finds names; whether a collection IS a
     * quarantine collection is its row's {@code lifecycle_state} ({@link #isQuarantine}).
     */
    public static final String PREFIX = "quarantine-";

    /**
     * The text of the SQL movers' refusal ({@code gc_quarantine_orphans}, its bounded twin and {@code reaper_quarantine_chunks}, vectors-099, nexus-p2m1x.39, RDR-229 P4.G): a row that is
     * not a quarantine collection bears the {@code quarantine-<origin>} name, so the move refuses it with SQLSTATE 22023 and moves nothing. The SQL carries the same words; the HTTP layer
     * and the reaper recognise the refusal by this marker together with the SQLSTATE, because 22023 is also what other functions raise for a bad argument.
     */
    public static final String SIBLING_NOT_QUARANTINE_MARKER = "is not a quarantine collection (it bears the quarantine sibling name of origin";

    /**
     * Words the three PRE-DROP bodies add to the first refusal and the post-drop bodies do not (round 7, R3): after a rename the move can still refuse with the held-name message, because the renamed row's
     * chunks still carry the name until the RDR-229 P4.1 name-column drop. The refusal's own text says which era raised it, so {@link #siblingRefusalRemedy} reads the era from the message and the caller needs
     * no state. Free of an apostrophe.
     */
    public static final String SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER = "its chunks still carry the name until the RDR-229 P4.1 name-column drop";

    /**
     * What an operator does about {@link #SIBLING_NOT_QUARANTINE_MARKER} on a store the RDR-229 P4.1 name-column drop has run on (the post-drop bodies), for a response body or an audit row: the
     * refusal's own message names the row and the origin. A rename frees the name for good there. A row with no chunks cannot be renamed through the CLI (it reports it not found: rename probes T3,
     * which lists only collections that hold a chunk); deleting it removes no vectors. No command here counts a row's documents (nx collection info cannot see a chunkless row), so the remedy says
     * what delete removes and names no check.
     */
    public static final String SIBLING_NOT_QUARANTINE_REMEDY =
        "free the name: `nx collection rename --force-prefix-change <name> <new name>` (the flag is needed because a quarantine- label reads as another type prefix); "
        + "if the rename reports the collection not found, the row holds no chunks, and `nx collection delete <name>` removes no vectors; "
        + "delete removes the row's chunks (if any), catalog documents, aspects, highlights and topics, and its own quarantined copies (its quarantine- rows); then retry";

    /**
     * What an operator does about {@link #SIBLING_NOT_QUARANTINE_MARKER} on a store the RDR-229 P4.1 name-column drop has NOT run on (the pre-drop bodies, the shape of every install today). The
     * name-column drop is held and not yet released; it has no date. The rename is offered first: a row with no chunks is not found by the CLI rename (delete then removes no vectors); a row with chunks keeps
     * the old name on those chunks through a rename, so the move can refuse again with the held-name message, whose remedy waits for the drop or deletes the renamed row (by its new name). A rename the engine
     * refuses (rename_refused: gate3_latch, or name_key_drop_move) leaves delete as the only way to free the name before the drop. No command here counts a row's documents, so the remedy says what delete removes.
     */
    public static final String SIBLING_NOT_QUARANTINE_PRE_DROP_REMEDY =
        "free the name: rename it away (`nx collection rename --force-prefix-change <name> <new name>`); if the move then refuses with the held-name message, "
        + "its chunks still carry the name until the RDR-229 P4.1 name-column drop (held, not yet released, no date), so quarantine for that origin waits for that drop, or you delete it by its new name (`nx collection delete <new name>`); "
        + "if the rename reports the collection not found, the row holds no chunks, and `nx collection delete <name>` removes no vectors; "
        + "if the rename is refused (gate3_latch or name_key_drop_move), delete is the only way to free the name before the drop; "
        + "delete removes the row's chunks (if any), catalog documents, aspects, highlights and topics, and its own quarantined copies (its quarantine- rows); then retry";

    /**
     * The text of the pre-drop movers' second refusal (vectors-099-1, -2, -3, nexus-p2m1x.39 round 4): the sibling's name is still the {@code collection} name column of chunks that belong to another
     * collection. A one-row rename keeps a chunk's name column at the old label, and the pre-drop chunk upsert arbitrates on that name, so moving the origin's orphans would re-point such a chunk to the
     * new sibling. The move refuses with SQLSTATE 22023, before any chunk write, and moves nothing. Post-drop a chunk has no name column, so only the pre-drop bodies carry this text. Free of an apostrophe so
     * the SQL's doubled quote cannot split it from the Java constant.
     */
    public static final String SIBLING_NAME_HELD_MARKER = "quarantine sibling name is still carried by chunks of another collection";

    /**
     * What an operator does about {@link #SIBLING_NAME_HELD_MARKER}. A rename cannot free the name here (it leaves the chunks' name column alone) and is not offered; the name is free once the
     * RDR-229 P4.1 name-column drop has run (held, not yet released, no date), or once the collection that holds the chunks is deleted, which also deletes its catalog documents, aspects, highlights and topics
     * and its own quarantined copies.
     */
    public static final String SIBLING_NAME_HELD_REMEDY =
        "a collection that was renamed away from that name still has chunks that carry it until the RDR-229 P4.1 name-column drop (held, not yet released, no date), and a rename does not change that, "
        + "so quarantine for this origin waits for that drop; to free the name now, delete the collection that holds those chunks (`nx collection delete <its name>`), "
        + "which deletes its chunks, catalog documents, aspects, highlights and topics, and its own quarantined copies (its quarantine- rows); then retry";

    private static final String SQLSTATE_INVALID_PARAMETER_VALUE = "22023";

    /**
     * The message of either of the SQL movers' sibling refusals ({@link #SIBLING_NOT_QUARANTINE_MARKER} or {@link #SIBLING_NAME_HELD_MARKER}) when {@code t} (or a cause) is one, with SQLSTATE 22023;
     * null otherwise. Both are answered the same way (nothing moved, a remedy to apply, retry), so the HTTP layer and the reaper ask this one.
     */
    public static String siblingRefusalMessage(Throwable t) {
        Throwable c = t;
        for (int depth = 0; c != null && depth < 32; depth++, c = c.getCause()) {
            if (c instanceof java.sql.SQLException se
                    && SQLSTATE_INVALID_PARAMETER_VALUE.equals(se.getSQLState())
                    && se.getMessage() != null
                    && (se.getMessage().contains(SIBLING_NOT_QUARANTINE_MARKER) || se.getMessage().contains(SIBLING_NAME_HELD_MARKER))) {
                return se.getMessage();
            }
        }
        return null;
    }

    /**
     * The remedy that is true for {@code refusalMessage}, a message {@link #siblingRefusalMessage} returned: the held-name refusal has its own; the first refusal is answered by the era its message
     * names ({@link #SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER}), so a pre-drop store is told the pre-drop remedy and a post-drop store the rename remedy, never both.
     */
    public static String siblingRefusalRemedy(String refusalMessage) {
        if (refusalMessage == null) {
            return SIBLING_NOT_QUARANTINE_REMEDY;
        }
        if (refusalMessage.contains(SIBLING_NAME_HELD_MARKER)) {
            return SIBLING_NAME_HELD_REMEDY;
        }
        return refusalMessage.contains(SIBLING_NOT_QUARANTINE_PRE_DROP_MARKER) ? SIBLING_NOT_QUARANTINE_PRE_DROP_REMEDY : SIBLING_NOT_QUARANTINE_REMEDY;
    }

    /**
     * The metadata key beside {@code origin_collection} that holds the origin's registry {@code collection_id}
     * (RDR-229 P3.1). A JSONB key, not a column; the SQL move (nexus.gc_quarantine_orphans, vectors-069/077) writes both tags, and a retag
     * writes both. A dangling tag is marked by the key present with JSON null (the backfill), never absent: gate 3 does not hold while a
     * quarantine chunk lacks the key ({@code CompletionCheck}).
     */
    public static final String ORIGIN_ID_KEY = "origin_collection_id";

    /** Origin collection deleted: its rows were taken out of one sibling. */
    public static final String OP_DELETE_ORIGIN = "collection_delete_quarantine";
    /** A quarantine collection itself was deleted. */
    public static final String OP_DELETE_QUARANTINE = "quarantine_collection_delete";
    /** Origin collection renamed: its rows in one sibling were retagged. */
    public static final String OP_RETAG = "quarantine_retag";

    /** The actor of an engine-side audit row, as the SQL-side producers write it. */
    private static final String ACTOR = "engine";

    private static final JSONB EMPTY_OBJECT = JSONB.jsonb("{}");

    private static final Field<String> ORIGIN_TAG = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, "origin_collection");
    /**
     * A chunk row whose {@code metadata} names {@code origin} as its origin: from gate 3 by the origin's registry id
     * ({@code origin_collection_id}) alone, before it by the label tag. A row with no origin id after the latch (the key absent, or present
     * and JSON null, which a dangling tag is backfilled to) is no sibling of the label's current holder: the arm
     * {@code origin_collection_id IS NULL AND origin_collection = label} is refused (linda 2026-11-23), because a label names whichever row
     * holds it now. Gate 3 does not hold while a quarantine chunk lacks the key ({@code CompletionCheck}), so every row has it AT the latch.
     * It does not stay so: a mover racing a rename resolves the origin by name a second time and can write a row without the key (vectors-077),
     * and the reaper's two expiries (vectors-086) leave such a row alone from the latch: never expired, never counted as protected.
     * {@link #taggedWithoutId} finds the refused rows, to count and WARN. One definition for {@code rowsOf} and the restore's sibling lookup.
     */
    public static Condition taggedWith(boolean byId, String tenant, String origin) {
        return byId
            ? ORIGIN_ID.eq(CollectionIds.idOf(tenant, origin).cast(String.class))
            : ORIGIN_TAG.eq(origin);
    }

    /** A row the label tag names as origin and that carries no origin id: what {@link #taggedWith} refuses from gate 3. */
    public static Condition taggedWithoutId(String origin) {
        return ORIGIN_ID.isNull().and(ORIGIN_TAG.eq(origin));
    }

    /** How many sibling reads skipped quarantine rows that carry a label tag and no origin id (RDR-229 P3.5c); process-wide, no tenant state. */
    public static final java.util.concurrent.atomic.AtomicLong NO_ORIGIN_ID_SKIPPED = new java.util.concurrent.atomic.AtomicLong();

    private static final org.slf4j.Logger LOG = org.slf4j.LoggerFactory.getLogger(QuarantineOrigin.class);

    /**
     * From gate 3 a quarantine row that carries the label tag and no origin id is no sibling of the label's current holder (it is skipped by
     * {@link #taggedWith}): count it and say so, so a pending backfill is seen (linda 2026-11-23). Existence only, bounded by the quarantine
     * collections the sibling read walks.
     */
    public static void warnOfRowsWithNoOriginId(DSLContext ctx, String tenant, String origin) {
        boolean any = ctx.fetchExists(DSL.selectOne().from(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(tenant))
            .and(CHUNKS.COLLECTION_ID.in(DSL.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
                .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq("quarantine"))))
            .and(taggedWithoutId(origin)));
        if (any) {
            NO_ORIGIN_ID_SKIPPED.incrementAndGet();
            LOG.warn("quarantine chunks tagged origin_collection={} carry no origin_collection_id: skipped as siblings of the label's current holder (pre-id quarantine; backfill pending)", origin);
        }
    }

    /** The origin's registry id as the tag carries it (text); null on a row written before the id key. */
    private static final Field<String> ORIGIN_ID = DSL.jsonbGetAttributeAsText(CHUNKS.METADATA, ORIGIN_ID_KEY);

    private QuarantineOrigin() {
    }

    /**
     * True for a {@code quarantine-*} collection NAME. Private since RDR-229 P2.5: it is the rule for a name that
     * has no catalog row (a rename or rehome TARGET, where no row exists yet, and a name nothing registered), and
     * nothing outside this class asks a bare name any more. A collection that has a row is judged by the row.
     */
    private static boolean isQuarantineName(String name) {
        return name != null && name.startsWith(PREFIX);
    }

    /**
     * Whether a collection is a quarantine collection, given the {@code lifecycle_state} of its catalog row
     * ({@link CollectionRegistry#lifecycleState}) or empty when it has none (RDR-229 P2.5). A row decides: a
     * {@code quarantine-} name whose row is {@code live} is not one, and a name with no prefix whose row says
     * {@code quarantine} is. With no row the name is judged by its prefix, which is what every guard did before
     * the row was consulted, so a name nothing registered keeps its old outcome.
     */
    public static boolean isQuarantine(Optional<String> lifecycleState, String name) {
        return lifecycleState.map("quarantine"::equals).orElseGet(() -> isQuarantineName(name));
    }

    /** {@link #isQuarantine(Optional, String)} with the row read on the caller's own transaction. */
    public static boolean isQuarantine(DSLContext ctx, String tenant, String name) {
        return isQuarantine(CollectionRegistry.lifecycleState(ctx, tenant, name), name);
    }

    /** {@link #isQuarantine(Optional, String)} with the row read through the registry cache or a short read. */
    public static boolean isQuarantine(TenantScope scope, String tenant, String name) {
        return isQuarantine(CollectionRegistry.lifecycleState(scope, tenant, name), name);
    }

    /**
     * Refuses a collection that is a quarantine collection, naming the sanctioned verbs (RDR-229 P2.5; store-delete,
     * and BOTH ends of rename and rehome). The catalog row decides ({@link #isQuarantine}): the registry cache when
     * the row is cached, else one single-column read in a short transaction. A name with no row, such as a rename or
     * rehome target not yet registered, is judged by its prefix, as it always was. (The allow-list CHECK, a name
     * rule, is a separate guard and is not touched.)
     *
     * @param verb what the caller asked for, as the message names it ({@code store-delete}, {@code rename}, ...)
     * @throws IllegalArgumentException when {@code name} is a quarantine collection (a 400 on every route)
     */
    public static void requireNotQuarantine(TenantScope scope, String tenant, String verb, String name) {
        if (isQuarantine(scope, tenant, name)) {
            throw refused(verb, name);
        }
    }

    /**
     * The manifest-less census and reapable listing's refusal (RDR-192 MVV (a)): a quarantine collection is out of
     * both by construction. {@code lifecycleState} is the collection's row state, or empty for a name with no row
     * (RDR-229 P2.5; such a name is judged by its prefix, as before).
     */
    public static void requireOutOfCensus(String collection, Optional<String> lifecycleState) {
        if (isQuarantine(lifecycleState, collection)) {
            throw new IllegalArgumentException(
                "collection " + collection + " is a quarantine collection; quarantine rows "
                + "are out of the manifest-less census and the reapable listing by construction (RDR-192 MVV (a))");
        }
    }

    /**
     * The sibling a mover route names ({@code POST /v1/vectors/gc/quarantine-orphans}): the SQL mover registers whatever
     * it is given as a {@code quarantine} collection, so a name without the prefix would mint a quarantine row
     * with a plain name. Refused, a registration-side name guard like the client route's (RDR-229 P2.5).
     */
    public static void requireMoverSibling(String quarantineCollection) {
        if (!isQuarantineName(quarantineCollection)) {
            throw new IllegalArgumentException("quarantine_collection " + quarantineCollection + " must start with the "
                + "prefix quarantine- : the move registers it as a quarantine collection, and only a quarantine- name "
                + "may be one");
        }
    }

    private static IllegalArgumentException refused(String verb, String name) {
        return new IllegalArgumentException(
            verb + " is refused on the quarantine collection " + name + ": it would move or delete quarantined "
            + "chunks outside the audited paths. Return chunks to their origin with `nx t3 quarantine restore`, "
            + "let `nx t3 gc` expire them (client expiry), or delete the whole quarantine collection with "
            + "collection delete, which writes a gc_audit row.");
    }

    /**
     * The rows of {@code origin} in every registered quarantine collection of {@code tenant}.
     *
     * <p>The "untagged" arm: the reaper's own sibling is found by NAME ({@code quarantine-} + the origin's
     * name, which embeds the origin exactly). The client's sibling is found by the origin's catalog ROW, not by
     * a name this class would have to build: a registered quarantine collection whose own registered
     * {@code owner_id}, {@code embedding_model} and {@code model_version} equal the origin row's, and whose
     * {@code content_type} is the origin's or {@code quarantine-} + the origin's (the two shapes the engine's
     * registration has written: the older functions split the sibling name, the later ones copy the origin's
     * row). The engine never parses or renders collection names ({@code CollectionParseGateTest}), and this is
     * the same relation, read from the registry. That arm applies only when the origin is the sole live
     * collection with those row attributes (see the class doc). An origin with no catalog row (the production
     * dead-origin shape) has only the reaper's name.
     *
     * @param exceptName a live collection to leave out of the sole-claimant count (a rename's target, which
     *                   shares the origin's attributes once its row is written), or {@code null}
     */
    private static Condition rowsOf(String tenant, String origin, String exceptName, Gate3 gate3) {
        return rowsOf(tenant, origin, exceptName, gate3, null);
    }

    /**
     * {@link #rowsOf(String, String, String, Gate3)} with the origin's registry row named by id: a one-row rename has already moved that row to the new label
     * when it retags, so the attribute-derived sibling clause finds the origin by {@code originIdKnown}, not by the old label no row carries any more (folio's r3
     * review F4). Null finds it by label, as before.
     */
    private static Condition rowsOf(String tenant, String origin, String exceptName, Gate3 gate3, Long originIdKnown) {
        return rowsOf(tenant, origin, exceptName, gate3, originIdKnown, true);
    }

    /**
     * {@link #rowsOf(String, String, String, Gate3, Long)} with the untagged rows of {@code quarantine-<origin>} optional: they are found by LABEL, so when
     * the label's live holder is not the origin acted on (a retired source whose label a new row took, RDR-229 P4.1 A5) they are the holder's, and the
     * caller leaves them out ({@code untaggedByLabel} false). The siblings derived from the origin row's own attributes stay: they are found by its id.
     */
    private static Condition rowsOf(String tenant, String origin, String exceptName, Gate3 gate3, Long originIdKnown, boolean untaggedByLabel) {
        // RDR-229 P3.5c, id-only since P4.0 stage B (the boot floor serves no route before gate 3 latches): the origin is found by the tag's id
        // ({@code origin_collection_id}, see taggedWith), which a rename does not change, and a row with no id is no sibling.
        // the origin's id: the live-first resolver (a label may name a live row and tombstones)
        // a one-row rename passes the id it renamed (its registry row no longer carries the label, P3.7), which wins over the resolver
        final Field<Long> originId = originIdKnown != null ? DSL.val(originIdKnown) : CollectionIds.idOf(tenant, origin);
        var sib = CATALOG_COLLECTIONS.as("quarantine_sibling");
        var org = CATALOG_COLLECTIONS.as("quarantine_origin");
        var twin = CATALOG_COLLECTIONS.as("quarantine_twin");
        // RDR-229 P3.5c: a chunk is in a quarantine collection by the collection's id, not its name
        Condition quarantineRows = CATALOG_COLLECTIONS.TENANT_ID.eq(tenant).and(CATALOG_COLLECTIONS.LIFECYCLE_STATE.eq("quarantine"));
        Condition inQuarantine =
            CHUNKS.COLLECTION_ID.in(DSL.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS).where(quarantineRows));
        Condition anotherLiveTwin = twin.TENANT_ID.eq(tenant)
            .and(twin.COLLECTION_ID.ne(originId))
            .and(exceptName == null ? DSL.noCondition() : twin.NAME.ne(exceptName))
            .and(twin.LIFECYCLE_STATE.ne("quarantine"))
            .and(RegistryLive.of(twin))
            .and(twin.OWNER_ID.eq(org.OWNER_ID))
            .and(twin.EMBEDDING_MODEL.eq(org.EMBEDDING_MODEL))
            .and(twin.MODEL_VERSION.eq(org.MODEL_VERSION))
            .and(twin.CONTENT_TYPE.eq(org.CONTENT_TYPE));
        Condition siblingRows = sib.TENANT_ID.eq(tenant)
                   .and(org.COLLECTION_ID.eq(originId))
                   .and(sib.LIFECYCLE_STATE.eq("quarantine"))
                   .and(sib.OWNER_ID.eq(org.OWNER_ID))
                   .and(sib.EMBEDDING_MODEL.eq(org.EMBEDDING_MODEL))
                   .and(sib.MODEL_VERSION.eq(org.MODEL_VERSION))
                   .and(sib.CONTENT_TYPE.eq(org.CONTENT_TYPE)
                       .or(sib.CONTENT_TYPE.eq(DSL.val(PREFIX).concat(org.CONTENT_TYPE))))
                   .and(DSL.notExists(DSL.selectOne().from(twin).where(anotherLiveTwin)));
        Condition inRowDerivedSibling =
            CHUNKS.COLLECTION_ID.in(DSL.select(sib.COLLECTION_ID).from(sib).join(org).on(org.TENANT_ID.eq(sib.TENANT_ID)).where(siblingRows));
        Condition untaggedHere = ORIGIN_TAG.isNull()
            .and(untaggedByLabel ? CollectionIdReads.is(tenant, CHUNKS.COLLECTION_ID, PREFIX + origin).or(inRowDerivedSibling) : inRowDerivedSibling);
        // The tag names the origin by its id ({@code origin_collection_id}, which retagRowsOf writes); a row that carries no id key is no sibling
        // of the label's current holder (taggedWith).
        // a one-row rename names the origin by the id it renamed: the old label no longer resolves to that row, so the tag is read by that id
        Condition tagged = originIdKnown != null ? ORIGIN_ID.eq(DSL.val(String.valueOf(originIdKnown))) : taggedWith(true, tenant, origin);
        return CHUNKS.TENANT_ID.eq(tenant).and(inQuarantine).and(tagged.or(untaggedHere));
    }

    /**
     * True when {@code name} is a registered, live ({@code superseded_by_id IS NULL}) collection of {@code tenant}.
     * A live origin keeps its quarantine rows: it is still the place a restore returns them to.
     */
    static boolean isLiveRegistered(DSLContext ctx, String tenant, String name) {
        return isLiveRegistered(ctx, tenant, name, Gate3.never());
    }

    /** {@link #isLiveRegistered(DSLContext, String, String)}; the gate is not read (id-only, P4.0 stage B). */
    static boolean isLiveRegistered(DSLContext ctx, String tenant, String name, Gate3 gate3) {
        return ctx.fetchExists(ctx.selectOne().from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)
                .and(CATALOG_COLLECTIONS.NAME.eq(name))
                .and(RegistryLive.ofRegistry())));
    }

    /**
     * True when any registered quarantine collection of {@code tenant} still holds a row that is {@code origin}'s
     * by the rule in the class doc. The ghost sweep's hold: an origin whose chunks all sit in quarantine has no
     * content of its own, but deleting its registry row would leave those rows with no live origin (restore
     * refuses a non-live origin, the engine's expiry skips it, and {@code nx t3 gc} refuses its name).
     */
    static boolean holdsRowsOf(DSLContext ctx, String tenant, String origin, Gate3 gate3) {
        return holdsRowsOf(ctx, tenant, origin, CollectionRegistry.lifecycleState(ctx, tenant, origin), gate3);
    }

    /** {@link #holdsRowsOf(DSLContext, String, String, Gate3)} for a caller that already holds the origin's row state. */
    static boolean holdsRowsOf(DSLContext ctx, String tenant, String origin, Optional<String> lifecycleState, Gate3 gate3) {
        return !isQuarantine(lifecycleState, origin)
            && ctx.fetchExists(ctx.selectOne().from(CHUNKS).where(rowsOf(tenant, origin, null, gate3)));
    }

    /**
     * True when a registered quarantine collection of {@code tenant} holds a row of the RETIRED row {@code originId} that bears {@code label}, by the same rule as
     * {@link #rowsOf}: a row tagged with that id, or an untagged one in {@code quarantine-<label>} (or in the row-derived sibling, while no live twin other than the row named {@code label}, the one being registered,
     * shares the row's attributes). The origin is named by id, because the label now resolves to the live row (the label-reuse guard, {@link LabelReuseGuard}).
     */
    static boolean holdsRowsOfRetired(DSLContext ctx, String tenant, String label, long originId, Gate3 gate3) {
        return ctx.fetchExists(ctx.selectOne().from(CHUNKS).where(rowsOf(tenant, label, label, gate3, originId)));
    }

    /**
     * How many quarantine rows are {@code origin}'s: what {@link #deleteRowsOf} would remove. Read-only; the
     * re-embed plan states it before a job deletes its source (RDR-210 Cutover). A quarantine name has none.
     */
    static int countRowsOf(DSLContext ctx, String tenant, String origin) {
        return countRowsOf(ctx, tenant, origin, Gate3.never());
    }

    /** {@link #countRowsOf(DSLContext, String, String)} reading the id from gate 3 (RDR-229 P3.5c). */
    static int countRowsOf(DSLContext ctx, String tenant, String origin, Gate3 gate3, Long originIdKnown, boolean untaggedByLabel) {
        return isQuarantine(ctx, tenant, origin) ? 0 : ctx.fetchCount(CHUNKS, rowsOf(tenant, origin, null, gate3, originIdKnown, untaggedByLabel));
    }

    /** {@link #countRowsOf(DSLContext, String, String)} reading the id from gate 3 (RDR-229 P3.5c). */
    static int countRowsOf(DSLContext ctx, String tenant, String origin, Gate3 gate3) {
        return isQuarantine(ctx, tenant, origin) ? 0 : ctx.fetchCount(CHUNKS, rowsOf(tenant, origin, null, gate3));
    }

    /** How many rows only the label arm of {@link #rowsOf} reaches (the untagged rows of {@code quarantine-<origin>}): what a delete by id skips when the label is reused. */
    static int untaggedByLabelRows(DSLContext ctx, String tenant, String origin, Gate3 gate3, Long originIdKnown) {
        return ctx.fetchCount(CHUNKS, rowsOf(tenant, origin, null, gate3, originIdKnown, true))
            - ctx.fetchCount(CHUNKS, rowsOf(tenant, origin, null, gate3, originIdKnown, false));
    }

    /** One quarantine collection that holds rows of an origin: its registry id and its label (output only). */
    private record Sibling(Long id, String label) { }

    /** The quarantine collections that hold at least one row of {@code origin}, by the chunk's collection id. */
    private static List<Sibling> siblingsHolding(DSLContext ctx, Condition rows) {
        // a sibling is a collection id; its label is the registry's current name of that id, for output only
        var c = CATALOG_COLLECTIONS.as("quarantine_label");
        Field<String> label = DSL.coalesce(DSL.field(DSL.select(c.NAME).from(c)
            .where(c.TENANT_ID.eq(CHUNKS.TENANT_ID).and(c.COLLECTION_ID.eq(CHUNKS.COLLECTION_ID)))), DSL.inline("")).as("label");
        return ctx.selectDistinct(CHUNKS.COLLECTION_ID, label).from(CHUNKS).where(rows.and(CHUNKS.COLLECTION_ID.isNotNull()))
            .orderBy(label, CHUNKS.COLLECTION_ID)
            .fetch(r -> new Sibling(r.value1(), r.value2()));
    }

    private static List<String> sorted(List<String> hex) {
        var out = new ArrayList<>(hex);
        java.util.Collections.sort(out);
        return out;
    }

    /**
     * Deletes the quarantine rows of {@code origin} and writes one {@link #OP_DELETE_ORIGIN} audit row per sibling
     * that lost rows, in the caller's transaction.
     *
     * @return sibling name to rows deleted, for the siblings that lost rows, in name order
     */
    static Map<String, Integer> deleteRowsOf(DSLContext ctx, String tenant, String origin, Gate3 gate3) {
        return deleteRowsOf(ctx, tenant, origin, gate3, null);
    }

    /**
     * {@link #deleteRowsOf(DSLContext, String, String, Gate3)} for the origin row the delete acts on, named by id (RDR-229 P4.1 A5): a retired source
     * whose label a new live row now bears must not take that row's quarantine rows with it. Null finds the origin by label, as before.
     */
    static Map<String, Integer> deleteRowsOf(DSLContext ctx, String tenant, String origin, Gate3 gate3, Long originIdKnown) {
        return deleteRowsOf(ctx, tenant, origin, gate3, originIdKnown, true);
    }

    /** {@link #deleteRowsOf(DSLContext, String, String, Gate3, Long)} that leaves the untagged rows found by label alone when {@code untaggedByLabel} is false. */
    static Map<String, Integer> deleteRowsOf(DSLContext ctx, String tenant, String origin, Gate3 gate3, Long originIdKnown, boolean untaggedByLabel) {
        Condition rows = rowsOf(tenant, origin, null, gate3, originIdKnown, untaggedByLabel);
        Map<String, Integer> out = new LinkedHashMap<>();
        for (Sibling sib : siblingsHolding(ctx, rows)) {
            String sibling = sib.label();
            // by the sibling's id: a tombstone and a live row may share the label, and only the id tells their rows apart
            List<String> hex = sorted(ctx.deleteFrom(CHUNKS)
                .where(rows.and(CHUNKS.COLLECTION_ID.eq(sib.id())))
                .returningResult(ChashHex.hex(CHUNKS.CHASH)).fetch(ChashHex.hex(CHUNKS.CHASH)));
            if (hex.isEmpty()) {
                continue;
            }
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("origin_collection", origin);
            details.put("count", hex.size());
            CatalogRepository.insertGcAuditRow(ctx, tenant, OP_DELETE_ORIGIN, sibling, ACTOR, false, hex, details);
            out.put(sibling, hex.size());
        }
        return out;
    }

    /**
     * Retags the quarantine rows of {@code from} to {@code to} (an untagged row in one of {@code from}'s siblings
     * is tagged {@code to}) and writes one {@link #OP_RETAG} audit row per sibling that held rows. Sibling names
     * are not renamed: the engine finds siblings by this tag.
     *
     * @return rows retagged
     */
    static int retagRowsOf(DSLContext ctx, String tenant, String from, String to) {
        return retagRowsOf(ctx, tenant, from, to, Gate3.never());
    }

    /** {@link #retagRowsOf(DSLContext, String, String, String)} reading the id from gate 3 (RDR-229 P3.5c). */
    static int retagRowsOf(DSLContext ctx, String tenant, String from, String to, Gate3 gate3) {
        return retagRowsOf(ctx, tenant, from, to, gate3, null);
    }

    /**
     * {@link #retagRowsOf(DSLContext, String, String, String, Gate3)} for a one-row rename (RDR-229 P3.7): {@code originIdKnown} is the renamed collection's id,
     * whose registry row already carries {@code to}, so the attribute-derived siblings are found through it, not through a label no row carries any more
     * (folio's r3 review F4). Null reads the origin as the other callers do.
     */
    static int retagRowsOf(DSLContext ctx, String tenant, String from, String to, Gate3 gate3, Long originIdKnown) {
        Condition rows = rowsOf(tenant, from, to, gate3, originIdKnown);
        keyShareSiblings(ctx, tenant, rows);
        // RDR-229 P3.1 stage 2b (nexus-p2m1x.17): the tag names the origin by id as well as by name, so a reader can
        // follow a rename by id. A metadata key, not a column. The id is the registry's now, in this transaction (the
        // rename registers its target before the retag runs); a target with no registry row is tagged by name alone.
        // a one-row rename passes the id of the row it moved onto the new label, which is that label's live holder: no second read of the registry
        Long toId = originIdKnown != null ? originIdKnown : ctx.select(CATALOG_COLLECTIONS.COLLECTION_ID).from(CATALOG_COLLECTIONS)
            .where(CATALOG_COLLECTIONS.TENANT_ID.eq(tenant)).and(CATALOG_COLLECTIONS.NAME.eq(to))
            // RDR-229 P4.1 A5: the origin the tag names is the new label's live holder (the row the rename just registered); a tombstone may
            // share the label once step 5 swaps the key
            .and(RegistryLive.ofRegistry())
            .fetchOne(CATALOG_COLLECTIONS.COLLECTION_ID);
        var tag = CatalogRepository.MAPPER.createObjectNode().put("origin_collection", to);
        if (toId != null) {
            tag.put(ORIGIN_ID_KEY, toId);
        }
        JSONB incoming = JSONB.jsonb(tag.toString());
        int total = 0;
        for (Sibling sib : siblingsHolding(ctx, rows)) {
            String sibling = sib.label();
            // Shallow merge, so every other key the move wrote (quarantined_at, quarantined_by, ...) survives.
            // COALESCE: jsonb_concat(NULL, x) is NULL, which would leave a NULL-metadata row untagged while
            // counting and auditing it as retagged. Only rows whose tag actually changes are returned.
            // Does not touch last_written_at: a retag is maintenance, never a client re-write.
            // The row keeps its own id, selected by it.
            var update = ctx.update(CHUNKS)
                .set(CHUNKS.METADATA, PgVectorRepository.mergeMetadata(
                    DSL.coalesce(CHUNKS.METADATA, DSL.val(EMPTY_OBJECT)), DSL.val(incoming), null));
            List<String> hex = sorted(update
                .where(rows.and(CHUNKS.COLLECTION_ID.eq(sib.id()))
                    .and(ORIGIN_TAG.isDistinctFrom(to)))
                .returningResult(ChashHex.hex(CHUNKS.CHASH)).fetch(ChashHex.hex(CHUNKS.CHASH)));
            if (hex.isEmpty()) {
                continue;
            }
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("from", from);
            details.put("to", to);
            details.put("count", hex.size());
            CatalogRepository.insertGcAuditRow(ctx, tenant, OP_RETAG, sibling, ACTOR, false, hex, details);
            total += hex.size();
        }
        return total;
    }

    /** Passes of read-lock-reread of {@link #keyShareSiblings}: a sibling that appears while the locks are taken is locked on the next pass. */
    private static final int SIBLING_LOCK_PASSES = 3;

    /**
     * The registry rows of the quarantine collections that hold rows of the origin, {@code FOR KEY SHARE} in {@code collection_id} order, before the
     * retag reads or writes any of their rows (nexus-p2m1x.27 residual, linda 2026-11-24). The origin's own row is held by the caller. Without it a
     * sibling renamed or retired in the retag's window was read and written under a label or id the registry no longer gave it. A key share does not
     * conflict with another key share (a second retag, a writer), only with the row's rename, retire or delete, which is what must wait.
     *
     * <p>The set is read, locked and read again (up to {@link #SIBLING_LOCK_PASSES}) so a sibling that appeared between the first read and the locks
     * is locked too; one that is created after the last read is a new move into a collection that did not exist, not a row this retag meant to find.
     * The locks come after the origin's, so a delete of the same origin that holds a sibling {@code FOR UPDATE} and waits for the origin cycles with
     * the retag: PostgreSQL ends one with 40P01 and the caller's {@code DeadlockRetry} runs it again.
     */
    private static void keyShareSiblings(DSLContext ctx, String tenant, Condition rows) {
        java.util.Set<Long> held = new java.util.HashSet<>();
        for (int pass = 0; pass < SIBLING_LOCK_PASSES; pass++) {
            List<Long> ids = siblingsHolding(ctx, rows).stream().map(Sibling::id).toList();
            List<Long> todo = ids.stream().filter(held::add).toList();
            if (todo.isEmpty()) {
                return;
            }
            RegistryRowLocks.keyShareIfPresent(ctx, tenant, todo, List.of());
        }
    }

    /**
     * Deletes every chunk of the quarantine collection {@code name} and writes one {@link #OP_DELETE_QUARANTINE}
     * audit row, in the caller's transaction. The row carries the chashes (truncated at the audit cap, the count
     * exact), so the rows a deliberate delete removed are on record.
     *
     * @return rows deleted
     */
    static int deleteQuarantineCollectionRows(DSLContext ctx, String tenant, String name, Gate3 gate3) {
        List<String> hex = sorted(ctx.deleteFrom(CHUNKS)
            .where(CHUNKS.TENANT_ID.eq(tenant).and(CollectionIdReads.is(tenant, CHUNKS.COLLECTION_ID, name)))
            .returningResult(ChashHex.hex(CHUNKS.CHASH)).fetch(ChashHex.hex(CHUNKS.CHASH)));
        if (!hex.isEmpty()) {
            CatalogRepository.insertGcAuditRow(ctx, tenant, OP_DELETE_QUARANTINE, name, ACTOR, false, hex,
                Map.of("count", hex.size()));
        }
        return hex.size();
    }

    /** The quarantine collections that hold at least one row of {@code origin}, by name: the siblings {@link #deleteRowsOf} reaches. */
    static List<String> siblingsHolding(DSLContext ctx, String tenant, String origin, Gate3 gate3) {
        return siblingsHolding(ctx, rowsOf(tenant, origin, null, gate3)).stream().map(Sibling::label).toList();
    }
}
