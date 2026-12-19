package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

import static dev.nexus.service.jooq.nexus.Tables.MEMORY;
import static org.jooq.impl.DSL.excluded;

/**
 * The fidelity-preserving T2 import writes (bead nexus-gmiaf.8, RDR-176 P3), moved out of
 * {@link MemoryRepository} unchanged (RDR-264 Step 1) so that file, which sat at its size ceiling,
 * has room for the board notices added after it. Same tenant scope, same statements, same log events.
 */
public final class MemoryImports {

    private static final Logger log = LoggerFactory.getLogger(MemoryImports.class);

    private final TenantScope tenantScope;

    /** RDR-264: the poster of the notices every {@code threads} and {@code asks} write leaves. */
    private final MemoryNotices notices;

    public MemoryImports(TenantScope tenantScope, MemoryNotices notices) {
        this.tenantScope = tenantScope;
        this.notices = notices;
    }

    /**
     * Fidelity-preserving import for ETL use (bead nexus-gmiaf.8, RDR-152 P1.8).
     *
     * <p>Unlike {@link MemoryRepository#upsert}, which stamps {@code timestamp=now()} and resets
     * {@code access_count=0}, this method copies the source row's
     * {@code timestamp}, {@code access_count}, and {@code last_accessed} verbatim.
     *
     * <p>ON CONFLICT (tenant_id, project, title) DO UPDATE propagates the source
     * values for ALL fields including timestamp/access_count/last_accessed via
     * {@code EXCLUDED.*} semantics — so re-running the ETL with the same source
     * data is a no-op, and running it after a source content change applies the
     * new content while preserving the source timestamp.
     *
     * <p>Still routes through {@link TenantScope#withTenant} so RLS and tenant
     * stamping are enforced identically to normal upserts.
     *
     * @param tenant       tenant to stamp (DEFAULT_TENANT for single-tenant SQLite migration)
     * @param project      source project namespace
     * @param title        source entry title (upsert key with project)
     * @param content      source entry content
     * @param tags         source tags; null normalised to ""
     * @param session      source session (may be null)
     * @param agent        source agent (may be null)
     * @param ttlDays      source TTL in days (may be null)
     * @param timestamp    source creation timestamp (non-null; required for fidelity)
     * @param accessCount  source access count (0 if never accessed)
     * @param lastAccessed source last-accessed timestamp (null when source value was "")
     * @return the id of the inserted/updated row
     */
    public long importRow(String tenant,
                          String project,
                          String title,
                          String content,
                          String tags,
                          String session,
                          String agent,
                          Integer ttlDays,
                          OffsetDateTime timestamp,
                          int accessCount,
                          OffsetDateTime lastAccessed) {
        return importRow(tenant, project, title, content, tags, session, agent, ttlDays, timestamp,
                accessCount, lastAccessed, null, null);
    }

    /**
     * RDR-271: {@code chosenCount} null means the row did not carry the chosen pair; the insert then stores the
     * defaults (0, NULL) and a conflict leaves the stored pair as it is. Non-null writes both
     * {@code chosenCount} and {@code chosenAt} (null stores NULL) on insert and on conflict.
     */
    public long importRow(String tenant,
                          String project,
                          String title,
                          String content,
                          String tags,
                          String session,
                          String agent,
                          Integer ttlDays,
                          OffsetDateTime timestamp,
                          int accessCount,
                          OffsetDateTime lastAccessed,
                          Integer chosenCount,
                          OffsetDateTime chosenAt) {
        return notices.inTransaction(tenantScope, tenant, (ctx, changes) -> doImport(
                ctx, changes, tenant, project, title, content, tags, session, agent,
                ttlDays, timestamp, accessCount, lastAccessed, chosenCount, chosenAt));
    }

    /**
     * One row of a fidelity-preserving batch import. Tags null → "" (matches
     * {@link #doImport}); fidelity fields (timestamp/accessCount/lastAccessed)
     * are written verbatim.
     */
    public record ImportRow(String project, String title, String content, String tags,
                            String session, String agent, Integer ttlDays,
                            OffsetDateTime timestamp, int accessCount,
                            OffsetDateTime lastAccessed,
                            Integer chosenCount, OffsetDateTime chosenAt) {
        /** A row that carries no chosen pair (RDR-271): a conflict keeps the stored one. */
        public ImportRow(String project, String title, String content, String tags,
                         String session, String agent, Integer ttlDays,
                         OffsetDateTime timestamp, int accessCount, OffsetDateTime lastAccessed) {
            this(project, title, content, tags, session, agent, ttlDays, timestamp, accessCount,
                 lastAccessed, null, null);
        }
    }

    /**
     * RDR-176 P3 (Gap 1, bead nexus-t9rmg.18): fidelity-preserving BULK import.
     *
     * <p>Collapses a batch of rows to ONE round-trip and ONE Postgres statement:
     * a single multi-row {@code INSERT ... ON CONFLICT (tenant_id, project, title)
     * DO UPDATE SET … = EXCLUDED.*} inside ONE {@link TenantScope#withTenant}
     * transaction — so the RLS GUC ({@code nexus.tenant}) is set ONCE per batch,
     * not once per row, and the whole batch commits or rolls back atomically
     * (idempotent re-run on rollback). The ON CONFLICT clause matches the
     * per-row {@link #doImport} exactly: content fields propagate from EXCLUDED,
     * fidelity fields (timestamp/access_count/last_accessed) copy verbatim.
     *
     * <p>Mirrors {@code ChashRepository.upsertMany}. Empty batch is a no-op.
     * Client-side batching keeps each call ≤ the per-write quota.
     *
     * @return the number of rows submitted (== rows.size()).
     */
    public int importBatch(String tenant, List<ImportRow> rows) {
        if (rows == null || rows.isEmpty()) return 0;
        return notices.inTransaction(tenantScope, tenant, (ctx, changes) -> {
            // RDR-271: one multi-row statement cannot omit columns for some rows only, so the rows that carry the
            // chosen pair and the rows that do not each get one statement, in this one transaction.
            for (boolean withPair : new boolean[] {false, true}) {
                List<ImportRow> group = rows.stream().filter(r -> (r.chosenCount() != null) == withPair).toList();
                if (group.isEmpty()) continue;
                List<org.jooq.Field<?>> columns = new ArrayList<>(List.of(
                    MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE, MEMORY.CONTENT,
                    MEMORY.TAGS, MEMORY.SESSION, MEMORY.AGENT, MEMORY.TIMESTAMP,
                    MEMORY.TTL_DAYS, MEMORY.ACCESS_COUNT, MEMORY.LAST_ACCESSED));
                if (withPair) {
                    columns.add(MEMORY.CHOSEN_COUNT);
                    columns.add(MEMORY.CHOSEN_AT);
                }
                var step = ctx.insertInto(MEMORY, columns);
                for (ImportRow r : group) {
                    List<Object> values = new ArrayList<>(Arrays.asList(
                        tenant, r.project(), r.title(), r.content(),
                        r.tags() != null ? r.tags() : "", r.session(), r.agent(),
                        r.timestamp(), r.ttlDays(), r.accessCount(), r.lastAccessed()));
                    if (withPair) {
                        values.add(r.chosenCount());
                        values.add(r.chosenAt());
                    }
                    step = step.values(values);
                }
                var conflict = step.onConflict(MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE)
                    .doUpdate()
                    .set(MEMORY.CONTENT,       excluded(MEMORY.CONTENT))
                    .set(MEMORY.TAGS,          excluded(MEMORY.TAGS))
                    .set(MEMORY.SESSION,       excluded(MEMORY.SESSION))
                    .set(MEMORY.AGENT,         excluded(MEMORY.AGENT))
                    .set(MEMORY.TTL_DAYS,           excluded(MEMORY.TTL_DAYS))
                    .set(MEMORY.TIMESTAMP,     excluded(MEMORY.TIMESTAMP))
                    .set(MEMORY.ACCESS_COUNT,  excluded(MEMORY.ACCESS_COUNT))
                    .set(MEMORY.LAST_ACCESSED, excluded(MEMORY.LAST_ACCESSED))
                    // RDR-207 (bead .4): a write naming an existing title is a decision to keep it, so the
                    // conflict branch clears both quarantine stamps (and, RDR-253, the identity stamp).
                    .set(IdentityLine.overwriteClears());
                // RDR-271: only a row group that carried the chosen pair overwrites the stored one.
                if (withPair) {
                    conflict = conflict.set(MEMORY.CHOSEN_COUNT, excluded(MEMORY.CHOSEN_COUNT))
                                       .set(MEMORY.CHOSEN_AT, excluded(MEMORY.CHOSEN_AT));
                }
                conflict.returning(MEMORY.PROJECT, MEMORY.TITLE, MEMORY.TIMESTAMP)
                    .fetch().forEach(r -> changes.add(new MemoryNotices.Change(
                        r.get(MEMORY.PROJECT), r.get(MEMORY.TITLE), MemoryNotices.Op.UPSERT, r.get(MEMORY.TIMESTAMP))));
            }
            log.debug("event=memory_import_batch tenant={} rows={}", tenant, rows.size());
            return rows.size();
        });
    }

    private long doImport(DSLContext ctx,
                          java.util.List<MemoryNotices.Change> changes,
                          String tenant,
                          String project,
                          String title,
                          String content,
                          String tags,
                          String session,
                          String agent,
                          Integer ttlDays,
                          OffsetDateTime timestamp,
                          int accessCount,
                          OffsetDateTime lastAccessed,
                          Integer chosenCount,
                          OffsetDateTime chosenAt) {
        String normalizedTags = tags != null ? tags : "";
        boolean withPair = chosenCount != null;

        var insert = ctx.insertInto(MEMORY)
                        .set(MEMORY.TENANT_ID,    tenant)
                        .set(MEMORY.PROJECT,      project)
                        .set(MEMORY.TITLE,        title)
                        .set(MEMORY.CONTENT,      content)
                        .set(MEMORY.TAGS,         normalizedTags)
                        .set(MEMORY.SESSION,      session)
                        .set(MEMORY.AGENT,        agent)
                        .set(MEMORY.TIMESTAMP,    timestamp)
                        .set(MEMORY.TTL_DAYS,          ttlDays)
                        .set(MEMORY.ACCESS_COUNT, accessCount)
                        .set(MEMORY.LAST_ACCESSED, lastAccessed);
        // RDR-271: the chosen pair is written only when the row carried it; an omitting row inserts the
        // defaults (0, NULL) and leaves a stored pair alone on conflict.
        if (withPair) {
            insert = insert.set(MEMORY.CHOSEN_COUNT, chosenCount).set(MEMORY.CHOSEN_AT, chosenAt);
        }
        var conflict = insert
                        .onConflict(MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE)
                        .doUpdate()
                        // Content fields: propagate source values (idempotent on same data,
                        // applies source mutations on re-run)
                        .set(MEMORY.CONTENT,       excluded(MEMORY.CONTENT))
                        .set(MEMORY.TAGS,          excluded(MEMORY.TAGS))
                        .set(MEMORY.SESSION,       excluded(MEMORY.SESSION))
                        .set(MEMORY.AGENT,         excluded(MEMORY.AGENT))
                        .set(MEMORY.TTL_DAYS,           excluded(MEMORY.TTL_DAYS))
                        // Fidelity fields: copy verbatim from source (not now(), not 0)
                        .set(MEMORY.TIMESTAMP,     excluded(MEMORY.TIMESTAMP))
                        .set(MEMORY.ACCESS_COUNT,  excluded(MEMORY.ACCESS_COUNT))
                        .set(MEMORY.LAST_ACCESSED, excluded(MEMORY.LAST_ACCESSED))
                        // RDR-207 (bead .4): a write naming an existing title is a decision to keep it, so the
                        // conflict branch clears both quarantine stamps (and, RDR-253, the identity stamp).
                        .set(IdentityLine.overwriteClears());
        if (withPair) {
            conflict = conflict.set(MEMORY.CHOSEN_COUNT, excluded(MEMORY.CHOSEN_COUNT))
                               .set(MEMORY.CHOSEN_AT, excluded(MEMORY.CHOSEN_AT));
        }
        var result = conflict.returning(MEMORY.ID, MEMORY.TIMESTAMP).fetchOne();

        long id = result != null ? result.getId() : -1L;
        if (result != null) {
            changes.add(new MemoryNotices.Change(project, title, MemoryNotices.Op.UPSERT, result.getTimestamp()));
        }
        log.debug("event=memory_import tenant={} project={} title={} id={}", tenant, project, title, id);
        return id;
    }
}
