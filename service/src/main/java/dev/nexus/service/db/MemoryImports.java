package dev.nexus.service.db;

import org.jooq.DSLContext;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.OffsetDateTime;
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
        return notices.inTransaction(tenantScope, tenant, (ctx, changes) -> doImport(
                ctx, changes, tenant, project, title, content, tags, session, agent,
                ttlDays, timestamp, accessCount, lastAccessed));
    }

    /**
     * One row of a fidelity-preserving batch import. Tags null → "" (matches
     * {@link #doImport}); fidelity fields (timestamp/accessCount/lastAccessed)
     * are written verbatim.
     */
    public record ImportRow(String project, String title, String content, String tags,
                            String session, String agent, Integer ttlDays,
                            OffsetDateTime timestamp, int accessCount,
                            OffsetDateTime lastAccessed) {}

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
            var insert = ctx.insertInto(MEMORY,
                    MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE, MEMORY.CONTENT,
                    MEMORY.TAGS, MEMORY.SESSION, MEMORY.AGENT, MEMORY.TIMESTAMP,
                    MEMORY.TTL_DAYS, MEMORY.ACCESS_COUNT, MEMORY.LAST_ACCESSED);
            var step = insert.values(
                    tenant, rows.get(0).project(), rows.get(0).title(), rows.get(0).content(),
                    rows.get(0).tags() != null ? rows.get(0).tags() : "", rows.get(0).session(),
                    rows.get(0).agent(), rows.get(0).timestamp(), rows.get(0).ttlDays(),
                    rows.get(0).accessCount(), rows.get(0).lastAccessed());
            for (int i = 1; i < rows.size(); i++) {
                ImportRow r = rows.get(i);
                step = step.values(
                        tenant, r.project(), r.title(), r.content(),
                        r.tags() != null ? r.tags() : "", r.session(), r.agent(),
                        r.timestamp(), r.ttlDays(), r.accessCount(), r.lastAccessed());
            }
            step.onConflict(MEMORY.TENANT_ID, MEMORY.PROJECT, MEMORY.TITLE)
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
                .set(IdentityLine.overwriteClears())
                .returning(MEMORY.PROJECT, MEMORY.TITLE, MEMORY.TIMESTAMP)
                .fetch().forEach(r -> changes.add(new MemoryNotices.Change(
                    r.get(MEMORY.PROJECT), r.get(MEMORY.TITLE), MemoryNotices.Op.UPSERT, r.get(MEMORY.TIMESTAMP))));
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
                          OffsetDateTime lastAccessed) {
        String normalizedTags = tags != null ? tags : "";

        var result = ctx.insertInto(MEMORY)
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
                        .set(MEMORY.LAST_ACCESSED, lastAccessed)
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
                        .set(IdentityLine.overwriteClears())
                        .returning(MEMORY.ID, MEMORY.TIMESTAMP)
                        .fetchOne();

        long id = result != null ? result.getId() : -1L;
        if (result != null) {
            changes.add(new MemoryNotices.Change(project, title, MemoryNotices.Op.UPSERT, result.getTimestamp()));
        }
        log.debug("event=memory_import tenant={} project={} title={} id={}", tenant, project, title, id);
        return id;
    }
}
