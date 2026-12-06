// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.db;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collection;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;

/**
 * The tenant export's table registry (RDR-248 Technical Design "The table registry", bead nexus-csayy.1).
 *
 * <p>One {@link ExportTable} per row-level-security parent table ({@code relrowsecurity AND NOT
 * relispartition}). {@link #TABLES} is in load order: every table comes after each registered table it
 * refers to, by foreign key or by a reference with no foreign key. {@code TenantExportRegistryParityTest}
 * checks the registry against a Liquibase-migrated database, so a schema change that adds an RLS table, a
 * foreign key, a serial primary key, a trigger, or an id-shaped column fails that test until the entry
 * says what the export and the restore do with it.
 *
 * <p>The registry is also the export's closed table whitelist (RDR-248 gate S4): {@link #exportable}
 * answers only a table classed {@link ExportClass#DATA} or {@link ExportClass#DERIVED}.
 */
public final class TenantExport {

    private TenantExport() {
    }

    /** What the export does with a table. */
    public enum ExportClass {
        /** User data: always exported and restored. */
        DATA,
        /** Rebuildable, exported because it is cheap and saves a rebuild. */
        DERIVED,
        /** Operational state, never exported; the entry carries the reason. */
        EXCLUDED
    }

    /** A column and its type as {@code format_type} prints it ({@code bigint}, {@code text}, ...). */
    public record Column(String name, String type) {
    }

    /**
     * What a restore does with a soft reference value that has no entry in the parent's id map, because its parent
     * was gone before the export (RDR-248 "S1, soft references"). A value that is NULL, 0 or negative is a sentinel
     * and passes through whatever the rule; only a positive value with no map entry reaches the rule.
     */
    public enum SoftRule {
        /**
         * The value becomes {@code -old_id}: it names no row, as a reaped parent already is, the array keeps its
         * length (a CHECK on {@code memory_summaries.source_ids} needs it non-empty), and because negatives pass
         * through, a second backup and restore leaves it negative.
         */
        NEGATE_DANGLING,
        /** The whole row is dropped and counted ({@code taxonomy_centroids}: derived, the key holds the id). */
        DROP_ROW
    }

    /**
     * A row the engine itself writes for a tenant before any user write (RDR-248 "Not empty"), so the emptiness
     * test does not count it and the load inserts the file's copy of it with {@code ON CONFLICT DO NOTHING}.
     * {@code values} are the primary-key columns after {@code tenant_id}, as text, in key order.
     * {@code defaultTenantOnly}: the engine writes it for the local default tenant only (the boot's
     * {@code embedding_profile} rows). {@code mustMatch}: the file's row must equal the seeded one on every
     * non-tenant column, or the load fails naming the key and the column.
     */
    public record SeededKey(List<String> values, boolean defaultTenantOnly, boolean mustMatch) {
        public SeededKey {
            values = List.copyOf(values);
        }
    }

    /**
     * A table or column that a later migration removed (RDR-248 "Derived tables and cross-release"). A file's data
     * in it is skipped and reported, not refused. {@code column} is null when the whole table is retired;
     * {@code changeset} names the changeset that removed it.
     */
    public record Retired(String table, String column, String changeset) {
        public Retired {
            if (table == null || table.isBlank() || changeset == null || changeset.isBlank()) {
                throw new IllegalArgumentException("a retired entry names its table and the changeset that removed it");
            }
        }
    }

    /** Stands for the registering engine's version in a retired entry's changeset: the entry names the family, not one engine's row. */
    private static final String RETIRED_VERSION_ANY = "*";

    /**
     * The {@code changeset_id} family the chunk family's drop move carries ({@code dev.nexus.service.datamove.P41DropMove}), in the run-time form of
     * every engine-registered move ({@code engine:<label>:<engine version>}, as {@code P41DropMove#changesetId} writes it). The version is the
     * registering engine's and is not known here, so the entry names the family with {@code *} for it; a retired entry's changeset is documentation.
     */
    public static final String P41_DROP_CHANGESET = dev.nexus.service.datamove.P41DropMove.changesetId(RETIRED_VERSION_ANY);

    /**
     * What retires {@code catalog_collections.superseded_by} (step 5, the registry changeset) and each non-chunk table's name column
     * (step 4, one CONTINUE changeset per table, written by Phase E: the table entries name their own ids) of RDR-229 P4.1. Their ids are the
     * changesets' own once Phases E and F write them; the registry's stands for it until then, and a retired entry's changeset is documentation (nothing matches on it). They are placeholders, and
     * {@code TenantExportRetiredPlaceholderTest} fails once the real class or changeset exists and a placeholder survives: the move's class
     * {@code dev.nexus.service.datamove.P41DropMove} (for {@link #P41_DROP_CHANGESET}), or a changeset in {@code db/changelog} whose id
     * starts {@code rdr229-p41-step4-} (the table entries) or {@code rdr229-p41-step5-} (the registry entry). Phases B, E and F replace the placeholders with the real ids in the change that adds them.
     */
    public static final String P41_REGISTRY_CHANGESET = "rdr229-p41-step5-registry";
    /**
     * The id prefix of the step-4 changesets of {@code vectors-094-rdr229-p41-step4-continue.xml} (Phase E): one per table, {@code rdr229-p41-step4-<table>}, which each table's retired entries name.
     */
    public static final String P41_TABLE_CHANGESET_PREFIX = "rdr229-p41-step4-";

    /**
     * Tables and columns removed since the export format shipped. A migration that drops an exported table or
     * column adds its entry here in the same change, with the changeset id; {@code TenantExportRegistryParityTest}
     * fails an entry that names something still live.
     *
     * <p>{@code frecency}: {@code telemetry-019-1} (nexus-6pfgb.42) dropped {@code nexus.frecency}, which had no
     * writer or reader left. An export file written by an engine that still had it carries a {@code frecency}
     * section; the import skips that table and reports it, it does not refuse the file.
     *
     * <p>{@code catalog_collections.legacy_grandfathered}: {@code catalog-054-1} (RDR-229 P4.2, nexus-p2m1x.36) dropped the column,
     * which no reader consulted since P2.8 and no writer set since P3.8. A file written before it carries the column in its
     * {@code catalog_collections} section; the import skips that one column and reports it, and loads the rest of the table.
     *
     * <p>RDR-229 P4.1 (nexus-p2m1x.35): the 17 collection-name columns of {@code db/rdr229/p31-checks.tsv} and
     * {@code catalog_collections.superseded_by}. Unlike the entries above they are listed BEFORE the drop, and an install the drop has
     * not reached still has the columns: the import consults an entry only for a file column the target lacks, so a listed column the
     * target still has loads as always, and {@code TenantExportRegistryParityTest} lets a P4.1 entry be live while its id twin is there
     * ({@link #retiredByP41}). A file older than P3.1 carries the names and no ids; the restore stages the names, reports them as
     * skipped, and writes every id from them ({@code RestoreIdFill}), so a backup taken before P3.1 still restores after P4.1.
     */
    public static final List<Retired> RETIRED = List.of(new Retired("frecency", null, "telemetry-019-1"),
        new Retired("catalog_collections", "legacy_grandfathered", "catalog-054-1"),
        // RDR-229 P4.1 (nexus-p2m1x.35): the collection-name columns. The chunk family's four go with the drop move (step 2)
        new Retired("chunks", "collection", P41_DROP_CHANGESET),
        new Retired("catalog_document_chunks", "collection", P41_DROP_CHANGESET),
        new Retired("chunk_orphaned_at", "collection", P41_DROP_CHANGESET),
        new Retired("topic_assignments", "source_collection", P41_DROP_CHANGESET),
        // the other eleven tables' thirteen columns each go with one CONTINUE changeset (step 4)
        new Retired("taxonomy_centroids", "collection", P41_TABLE_CHANGESET_PREFIX + "taxonomy_centroids"),
        new Retired("document_aspects", "collection", P41_TABLE_CHANGESET_PREFIX + "document_aspects"),
        new Retired("topics", "collection", P41_TABLE_CHANGESET_PREFIX + "topics"),
        new Retired("taxonomy_meta", "collection", P41_TABLE_CHANGESET_PREFIX + "taxonomy_meta"),
        new Retired("document_highlights", "collection", P41_TABLE_CHANGESET_PREFIX + "document_highlights"),
        new Retired("canary_query_ring", "collection", P41_TABLE_CHANGESET_PREFIX + "canary_query_ring"),
        new Retired("aspect_extraction_queue", "collection", P41_TABLE_CHANGESET_PREFIX + "aspect_extraction_queue"),
        new Retired("catalog_documents", "physical_collection", P41_TABLE_CHANGESET_PREFIX + "catalog_documents"),
        new Retired("chash_remap", "source_collection", P41_TABLE_CHANGESET_PREFIX + "chash_remap"),
        new Retired("chash_remap", "target_collection", P41_TABLE_CHANGESET_PREFIX + "chash_remap"),
        new Retired("pdf_pipeline", "collection", P41_TABLE_CHANGESET_PREFIX + "pdf_pipeline"),
        new Retired("reembed_jobs", "source_collection", P41_TABLE_CHANGESET_PREFIX + "reembed_jobs"),
        new Retired("reembed_jobs", "target_collection", P41_TABLE_CHANGESET_PREFIX + "reembed_jobs"),
        // and the registry's successor name goes with the registry changeset (step 5)
        new Retired("catalog_collections", "superseded_by", P41_REGISTRY_CHANGESET));

    /** True when {@code r} is a column RDR-229 P4.1 drops: it may still be live on an install the drop has not reached. */
    public static boolean retiredByP41(Retired r) {
        return r.column() != null && (P41_DROP_CHANGESET.equals(r.changeset()) || P41_REGISTRY_CHANGESET.equals(r.changeset())
            || r.changeset().startsWith(P41_TABLE_CHANGESET_PREFIX));
    }

    /**
     * Columns of this table that hold a key of {@code parentSchema.parentTable}. {@code foreignKey} is true
     * when a foreign key constraint enforces it and false for a reference the schema does not enforce
     * (RDR-248: {@code nx_answer_runs.plan_id}, {@code taxonomy_centroids.topic_id}). {@code array} is true
     * for an array column whose elements are the parent's keys ({@code memory_summaries.source_ids}).
     * {@code jsonPath} is set when the key sits inside a jsonb column ({@code nx_answer_runs.run_summary}
     * at {@code run.plan_id}), dot-separated, and is null otherwise. A restore rewrites a reference only
     * when the parent's key is reassigned; whether it rewrites the array and jsonb ones or keeps them as
     * provenance is the Phase 2 design's decision (bead nexus-csayy.5).
     */
    public record Reference(List<String> columns, String parentSchema, String parentTable,
                            List<String> parentColumns, boolean foreignKey, boolean array, String jsonPath,
                            SoftRule softRule) {
        public Reference {
            columns = List.copyOf(columns);
            parentColumns = List.copyOf(parentColumns);
        }

        /** A reference with no soft rule: a foreign key, or a soft reference whose rule is not yet decided. */
        public Reference(List<String> columns, String parentSchema, String parentTable,
                         List<String> parentColumns, boolean foreignKey, boolean array, String jsonPath) {
            this(columns, parentSchema, parentTable, parentColumns, foreignKey, array, jsonPath, null);
        }

        public String parentName() {
            return qualify(parentSchema, parentTable);
        }

        static Reference fk(List<String> columns, String parentTable, List<String> parentColumns) {
            return new Reference(columns, "nexus", parentTable, parentColumns, true, false, null);
        }

        static Reference soft(String column, String parentTable, String parentColumn) {
            return soft(column, parentTable, parentColumn, null);
        }

        static Reference soft(String column, String parentTable, String parentColumn, SoftRule rule) {
            return new Reference(List.of(column), "nexus", parentTable, List.of(parentColumn), false, false,
                null, rule);
        }

        static Reference softArray(String column, String parentTable, String parentColumn) {
            return softArray(column, parentTable, parentColumn, null);
        }

        static Reference softArray(String column, String parentTable, String parentColumn, SoftRule rule) {
            return new Reference(List.of(column), "nexus", parentTable, List.of(parentColumn), false, true,
                null, rule);
        }

        static Reference softJson(String column, String jsonPath, String parentTable, String parentColumn) {
            return softJson(column, jsonPath, parentTable, parentColumn, null);
        }

        static Reference softJson(String column, String jsonPath, String parentTable, String parentColumn,
                                  SoftRule rule) {
            return new Reference(List.of(column), "nexus", parentTable, List.of(parentColumn), false, false,
                jsonPath, rule);
        }
    }

    /**
     * One RLS parent table.
     *
     * @param reassignedId      the primary-key column a restore gives new values from the table's own
     *                          sequence (a global serial or identity key), or {@code null}
     * @param references        every column that holds another table's key, foreign key or not
     * @param triggers          every non-internal trigger on the table: name to its firing, the timing,
     *                          events and level as {@code pg_get_triggerdef} prints them ({@code BEFORE
     *                          UPDATE FOR EACH ROW}), so a trigger that starts firing on insert fails
     *                          the parity test even when its name is kept
     * @param loadsAfter        registered tables this one must load after with no reference to them: a
     *                          trigger on this table reads or writes them during the load. This and
     *                          {@code triggerMaintained} come from reading the trigger functions; the
     *                          parity test checks each trigger's firing, not what its body reads or writes
     * @param triggerMaintained columns a trigger rewrites, which a restore's verification skips
     * @param notReferences     id-shaped columns (bigint, bigint[], jsonb: every reassigned id is a
     *                          bigint) that hold no other row's key; with {@code reassignedId} and
     *                          {@code references} this classifies every such column (RDR-248 gate S1,
     *                          census half)
     * @param seededKeys        rows the engine writes for a tenant before any user write (see {@link SeededKey})
     */
    public record ExportTable(String schema, String table, ExportClass exportClass, String reason,
                              List<Column> primaryKey, String reassignedId, List<Reference> references,
                              Map<String, String> triggers, Set<String> loadsAfter,
                              Set<String> triggerMaintained, Set<String> notReferences,
                              List<SeededKey> seededKeys) {
        public ExportTable {
            primaryKey = List.copyOf(primaryKey);
            references = List.copyOf(references);
            triggers = Map.copyOf(triggers);
            loadsAfter = Set.copyOf(loadsAfter);
            triggerMaintained = Set.copyOf(triggerMaintained);
            notReferences = Set.copyOf(notReferences);
            seededKeys = List.copyOf(seededKeys);
            if ((exportClass == ExportClass.EXCLUDED) == (reason == null || reason.isBlank())) {
                throw new IllegalArgumentException(qualify(schema, table)
                    + ": an excluded table needs a reason, and only an excluded table has one");
            }
        }

        /** An entry with no seeded rows. */
        public ExportTable(String schema, String table, ExportClass exportClass, String reason,
                           List<Column> primaryKey, String reassignedId, List<Reference> references,
                           Map<String, String> triggers, Set<String> loadsAfter,
                           Set<String> triggerMaintained, Set<String> notReferences) {
            this(schema, table, exportClass, reason, primaryKey, reassignedId, references, triggers, loadsAfter,
                triggerMaintained, notReferences, List.of());
        }

        public String name() {
            return qualify(schema, table);
        }

        public boolean exported() {
            return exportClass != ExportClass.EXCLUDED;
        }

        /**
         * References from this table to itself ({@code topics.parent_id}, a non-deferrable foreign key).
         * Table load order says nothing about them. Postgres checks such a key at the end of each
         * statement, so one {@code INSERT ... SELECT} of the whole table satisfies it in any row order; a
         * load that splits the table over several statements must put parents first, and id order does
         * not do that (taxonomy-004 can leave a child with a lower id than its parent). The Phase 2
         * design (nexus-csayy.5) owns the import's statement shape.
         */
        public List<Reference> selfReferences() {
            return references.stream().filter(r -> r.parentName().equals(name())).toList();
        }

        /** Every column this entry names, for the check that each still exists. */
        public Set<String> namedColumns() {
            Set<String> named = new LinkedHashSet<>();
            primaryKey.forEach(c -> named.add(c.name()));
            if (reassignedId != null) named.add(reassignedId);
            references.forEach(r -> named.addAll(r.columns()));
            named.addAll(triggerMaintained);
            named.addAll(notReferences);
            return named;
        }
    }

    /** The registry's key after P4.1 step 5 (RDR-229, the registry changeset's last statement): the id beside the tenant, no name. */
    static final List<Column> REGISTRY_ID_KEY = List.of(new Column("tenant_id", "text"), new Column("collection_id", "bigint"));

    /**
     * True for the registry entry on a store step 5 has run on: the changeset that drops {@code superseded_by} ({@link #P41_REGISTRY_CHANGESET}) ends with
     * the primary key swap to {@code (tenant_id, collection_id)}, so the column's absence is the shape's mark. The name column stays (it is the label), so
     * the key cannot be read off {@link #keyedFor}'s name-gone rule. The key is the export's only: the import keeps the declared name key, because a file
     * written before step 5 has no {@code collection_id} to key on and the load computes the id itself ({@link Entry#importComputed}).
     */
    static boolean registryOnIdKey(ExportTable t, Collection<String> liveColumns) {
        return "catalog_collections".equals(t.name()) && liveColumns.contains("collection_id")
            && RETIRED.stream().anyMatch(r -> "catalog_collections".equals(r.table()) && P41_REGISTRY_CHANGESET.equals(r.changeset())
                && r.column() != null && !liveColumns.contains(r.column()));
    }

    /**
     * The entry as it keys on a store whose live columns are {@code liveColumns} (RDR-229 P4.1). The chunk family's declared key names the
     * collection by name; the drop move removes that column, and the key is then the collection id beside it ({@code chunks}:
     * {@code tenant_id, collection_id, chash, embedding_model}, the UNIQUE key the drop leaves; {@code chunk_orphaned_at}: its new primary
     * key). A key column whose name is not live and whose id twin is ({@link RestoreIdFill#idTwin}) is swapped for the twin, in place; any
     * other key is returned as declared. The export's header, pages and cursors read the key through this; the import does not (it stages by the file's columns and fills the id twins itself, {@link RestoreIdFill}).
     */
    public static ExportTable keyedFor(ExportTable t, Collection<String> liveColumns) {
        if (registryOnIdKey(t, liveColumns)) {
            return new ExportTable(t.schema(), t.table(), t.exportClass(), t.reason(), REGISTRY_ID_KEY, t.reassignedId(), t.references(),
                t.triggers(), t.loadsAfter(), t.triggerMaintained(), t.notReferences(), t.seededKeys());
        }
        List<Column> key = new ArrayList<>();
        boolean swapped = false;
        for (Column c : t.primaryKey()) {
            var twin = liveColumns.contains(c.name()) ? java.util.Optional.<String>empty() : RestoreIdFill.idTwin(t.name(), c.name());
            if (twin.isPresent() && liveColumns.contains(twin.get())) {
                key.add(new Column(twin.get(), "bigint"));
                swapped = true;
            } else {
                key.add(c);
            }
        }
        return !swapped ? t : new ExportTable(t.schema(), t.table(), t.exportClass(), t.reason(), key, t.reassignedId(), t.references(),
            t.triggers(), t.loadsAfter(), t.triggerMaintained(), t.notReferences(), t.seededKeys());
    }

    /**
     * The entry as it describes a store whose live columns are {@code liveColumns} (RDR-229 P4.1, Phase E restore-ids): {@link #keyedFor}, and without any
     * reference that names a collection-name column the store no longer has. A name column is gone when it is not live, P4.1 retires it
     * ({@link #retiredByP41}) and its id twin ({@link RestoreIdFill#idTwin}) is live: the entry declares the id reference beside it (the id foreign key,
     * {@code importComputedRef}), and a name reference to a column the store does not have is neither read nor enforced there. A column that is not live and
     * not so retired stays named, so the parity check still finds it. The export and the import read an entry this way; a store that still has the name
     * column keeps every reference as declared.
     */
    public static ExportTable forStore(ExportTable t, Collection<String> liveColumns) {
        ExportTable keyed = keyedFor(t, liveColumns);
        List<Reference> kept = new ArrayList<>();
        for (Reference r : keyed.references()) {
            if (r.columns().stream().noneMatch(c -> goneNameColumn(t.name(), c, liveColumns))) kept.add(r);
        }
        return kept.size() == keyed.references().size() ? keyed : new ExportTable(keyed.schema(), keyed.table(), keyed.exportClass(), keyed.reason(),
            keyed.primaryKey(), keyed.reassignedId(), kept, keyed.triggers(), keyed.loadsAfter(), keyed.triggerMaintained(), keyed.notReferences(), keyed.seededKeys());
    }

    private static boolean goneNameColumn(String table, String column, Collection<String> liveColumns) {
        if (liveColumns.contains(column)) return false;
        boolean retired = RETIRED.stream().anyMatch(r -> retiredByP41(r) && r.table().equals(table) && column.equals(r.column()));
        return retired && RestoreIdFill.idTwin(table, column).filter(liveColumns::contains).isPresent();
    }

    /**
     * The key {@code t} has once every collection-name column of it is gone: {@link #keyedFor} against a store that holds only the id twins.
     * A cursor the declared key does not decode may still be a cursor of this one (the drop move changes the key's types), so the export route
     * accepts either before it opens a read; the read itself decodes against the key of its own snapshot.
     */
    public static List<Column> idTwinKey(ExportTable t) {
        List<String> twins = new ArrayList<>();
        for (Column c : t.primaryKey()) {
            RestoreIdFill.idTwin(t.name(), c.name()).ifPresent(twins::add);
        }
        return keyedFor(t, twins).primaryKey();
    }

    /** {@code memory}, or {@code t1.scratch} for a table outside the {@code nexus} schema. */
    static String qualify(String schema, String table) {
        return "nexus".equals(schema) ? table : schema + "." + table;
    }

    /** Builds one entry; a primary-key column is written "name type". */
    private static final class Entry {
        private final String schema;
        private final String table;
        private final ExportClass exportClass;
        private final String reason;
        private final List<Column> pk = new ArrayList<>();
        private String reassigned;
        private final List<Reference> refs = new ArrayList<>();
        private final Map<String, String> triggers = new java.util.LinkedHashMap<>();
        private final Set<String> loadsAfter = new LinkedHashSet<>();
        private final Set<String> maintained = new LinkedHashSet<>();
        private final Set<String> notRefs = new LinkedHashSet<>();
        private final List<SeededKey> seeded = new ArrayList<>();

        private Entry(String schema, String table, ExportClass exportClass, String reason) {
            this.schema = schema;
            this.table = table;
            this.exportClass = exportClass;
            this.reason = reason;
        }

        Entry pk(String... columns) {
            for (String c : columns) {
                int space = c.indexOf(' ');
                pk.add(new Column(c.substring(0, space), c.substring(space + 1)));
            }
            return this;
        }

        Entry reassigned(String column) {
            reassigned = column;
            return this;
        }

        /**
         * An id twin (RDR-229 P3.1): a nullable bigint beside a collection name column, or the registry's own
         * {@code collection_id}. The import never reads it from the file: it computes it from the loaded registry (by name, or
         * from the registry id's own sequence). So it is declared maintained (a column the load rewrites: the file's value is
         * never the one inserted) and as an id-shaped column that holds no other row's key.
         */
        Entry importComputed(String column) {
            maintained(column);
            return notRefs(column);
        }

        /**
         * An id twin under an id foreign key (RDR-229 P3.3a, P3.3c): computed by the import as {@link #importComputed} is, and
         * a reference, because the key makes it hold another row's key. {@code columns} are the key's columns, the twin among
         * them (the one ending in {@code collection_id}). The load inserts it from the stage the fill wrote: neither
         * {@code catalog_collections} nor {@code chunks} has a reassigned id, so the load maps nothing through the key.
         */
        Entry importComputedRef(String columns, String parent, String parentColumns) {
            List<String> twins = Arrays.stream(columns.split(",")).filter(c -> c.endsWith("collection_id")).toList();
            if (twins.size() != 1) {
                throw new IllegalArgumentException(table + ": an id key names exactly one id twin, not " + twins);
            }
            maintained(twins.get(0));
            return fk(columns, parent, parentColumns);
        }

        Entry ref(Reference r) {
            refs.add(r);
            return this;
        }

        Entry fk(String columns, String parent, String parentColumns) {
            return ref(Reference.fk(List.of(columns.split(",")), parent, List.of(parentColumns.split(","))));
        }

        Entry trigger(String name, String firing) {
            triggers.put(name, firing);
            return this;
        }

        Entry loadsAfter(String... tables) {
            loadsAfter.addAll(List.of(tables));
            return this;
        }

        Entry maintained(String... columns) {
            maintained.addAll(List.of(columns));
            return this;
        }

        Entry notRefs(String... columns) {
            notRefs.addAll(List.of(columns));
            return this;
        }

        Entry seeded(boolean defaultTenantOnly, boolean mustMatch, String... keyValues) {
            seeded.add(new SeededKey(List.of(keyValues), defaultTenantOnly, mustMatch));
            return this;
        }

        ExportTable build() {
            return new ExportTable(schema, table, exportClass, reason, pk, reassigned, refs, triggers,
                loadsAfter, maintained, notRefs, seeded);
        }
    }

    private static Entry data(String table) {
        return new Entry("nexus", table, ExportClass.DATA, null);
    }

    private static Entry derived(String table) {
        return new Entry("nexus", table, ExportClass.DERIVED, null);
    }

    private static Entry excluded(String table, String reason) {
        return excluded("nexus", table, reason);
    }

    private static Entry excluded(String schema, String table, String reason) {
        return new Entry(schema, table, ExportClass.EXCLUDED, reason);
    }

    private static final String COLLECTION_KEY = "tenant_id,collection,embedding_model";
    private static final String CHUNK_KEY = "tenant_id,collection,chash,embedding_model";

    private static final String IN_FLIGHT = "in-flight work: an unfinished pipeline or job; the restored tenant "
        + "re-runs it";
    private static final String COORDINATION = "coordination state: its ids hash the tenant, and its claims "
        + "would be stale in a restore";
    private static final String OPERATIONAL = "operational log of this engine's own activity, not user data";

    /**
     * The registry, in load order (RDR-248 Technical Design; classes from the spike, T2
     * {@code nexus/rdr248-local-spike-2026-11-11}). Exported tables first, parents before children.
     */
    public static final List<ExportTable> TABLES = List.of(
        // ── catalog ──
        data("catalog_owners").pk("tenant_id text", "tumbler_prefix text")
            .notRefs("next_seq")
            .build(),
        data("catalog_collections").pk("tenant_id text", "name text")
            .ref(new Reference(List.of("embedding_model"), "nexus", "embedding_models",
                List.of("embedding_model"), true, false, null))
            // catalog-044: owner_id is recomputed from the collection's documents on insert, and again
            // when documents load (catalog_documents_owner_to_collection); the curator check reads
            // catalog_owners.
            .trigger("catalog_collections_owner_from_docs",
                "BEFORE INSERT OR UPDATE OF owner_id, content_type FOR EACH ROW")
            .loadsAfter("catalog_owners")
            .maintained("owner_id")
            
            .importComputed("collection_id")
            .importComputed("superseded_by_id")
            .build(),
        data("embedding_profile").pk("tenant_id text", "content_type text")
            .ref(new Reference(List.of("embedding_model"), "nexus", "embedding_models",
                List.of("embedding_model"), true, false, null))
            // A local engine's boot writes one row per content type for the default tenant (Main, EmbedderRouter
            // #seedEmbeddingProfile). A restored row must equal it: a different profile means the restored
            // vectors do not match the engine's embedder. Any other tenant's row is a user write (collection
            // register), so it counts.
            .seeded(true, true, "knowledge").seeded(true, true, "docs").seeded(true, true, "rdr")
            .seeded(true, true, "code").seeded(true, true, "unknown")
            .build(),
        data("catalog_documents")
            // RDR-229 P4.1 step 0, A3a (vectors-090) gave each table with a collection name column a trg_<table>_name_from_id BEFORE INSERT OR UPDATE row trigger. The ten
            // tables of step 4 (vectors-094) that had one drop it with the name column, so none declares it: TenantExportRegistryParityP41Test counts the live
            // one for none of them until the changeset applies. The chunk family's four (chunks, catalog_document_chunks, chunk_orphaned_at, topic_assignments) stay declared.
            .pk("tenant_id text", "tumbler text")
            // catalog-044's owner trigger reads catalog_owners and rewrites catalog_collections.owner_id.
            .trigger("catalog_documents_owner_to_collection",
                "AFTER INSERT OR UPDATE OF physical_collection, deleted_at FOR EACH ROW")
            .loadsAfter("catalog_owners", "catalog_collections")
            .notRefs("metadata")
            
            .importComputed("physical_collection_id")
            .build(),
        data("catalog_meta").pk("tenant_id text", "key text")
            // AuthFilter writes it on a tenant's first authenticated request (CatalogRepository#ensureGhostSweepRanOnce).
            .seeded(false, false, "rdr204_ghost_sweep_v1")
            .build(),
        data("catalog_sensitivity_changes").pk("id bigint").reassigned("id")
            .build(),
        data("chunks")
            .trigger("trg_chunks_name_from_id", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            .pk("tenant_id text", "collection text", "chash bytea", "embedding_model text")
            .fk(COLLECTION_KEY, "catalog_collections", "tenant_id,name,embedding_model")
            .notRefs("metadata")
            
            .importComputedRef("tenant_id,collection_id,embedding_model", "catalog_collections",
                "tenant_id,collection_id,embedding_model")
            .build(),
        data("catalog_document_chunks")
            .trigger("trg_catalog_document_chunks_name_from_id", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            .pk("tenant_id text", "doc_id text", "position integer")
            .fk("tenant_id,doc_id", "catalog_documents", "tenant_id,tumbler")
            .fk(CHUNK_KEY, "chunks", CHUNK_KEY)
            // The stamp triggers fire on delete and update only; the clear trigger (vectors-061, nexus-z0o2p.29)
            // fires on insert, and so on every load statement, but deletes from chunk_orphaned_at only the
            // records of the keys it inserts. No loadsAfter for it: chunk_orphaned_at is registered below this
            // table, so it loads after the manifest, the trigger finds it empty and deletes nothing, and the
            // file's records are then restored as they were (a record on a chunk that has an owner is allowed,
            // and harmless to the reaper). Loading it first would let the manifest insert delete the file's
            // stale records of owned chunks: also harmless, but a needless difference from the source tenant.
            // The chunk_index default fires only when the inserted value is null, which an exported row never is.
            .trigger("trg_catalog_chunks_stamp_on_delete",
                "AFTER DELETE REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT")
            .trigger("trg_catalog_chunks_stamp_on_update",
                "AFTER UPDATE REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows FOR EACH STATEMENT")
            .trigger("trg_catalog_chunks_clear_orphan_on_insert",
                "AFTER INSERT REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT")
            .trigger("trg_catalog_document_chunks_chunk_index_default", "BEFORE INSERT FOR EACH ROW")
            // RDR-229 P3.7 (vectors-079): sets the row's name from the chunk it references, when the row has a collection id. An exported row's name
            // already equals its chunk's (the chunk name key held it, and this trigger since), so a load replaces nothing.
            .trigger("trg_catalog_document_chunks_name_from_chunk", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            
            .importComputedRef("tenant_id,collection_id,chash,embedding_model", "chunks",
                "tenant_id,collection_id,chash,embedding_model")
            .build(),
        derived("chunk_orphaned_at")
            .trigger("trg_chunk_orphaned_at_name_from_id", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            .pk("tenant_id text", "collection text", "chash bytea")
            .fk(CHUNK_KEY, "chunks", CHUNK_KEY)
            // RDR-229 P3.7 (vectors-079): the same name-from-chunk rule as the manifest's; a load replaces nothing: its rows carry their chunk's name.
            .trigger("trg_chunk_orphaned_at_name_from_chunk", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            .importComputedRef("tenant_id,collection_id,chash,embedding_model", "chunks",
                "tenant_id,collection_id,chash,embedding_model")
            .build(),
        data("catalog_links").pk("tenant_id text", "id bigint").reassigned("id")
            .fk("tenant_id,from_tumbler", "catalog_documents", "tenant_id,tumbler")
            .fk("tenant_id,to_tumbler", "catalog_documents", "tenant_id,tumbler")
            .notRefs("metadata")
            .build(),
        data("document_aspects")
            .pk("id bigint").reassigned("id")
            .fk("tenant_id,collection", "catalog_collections", "tenant_id,name")
            .fk("tenant_id,doc_id", "catalog_documents", "tenant_id,tumbler")
            // BEFORE UPDATE only: a load inserts, so updated_at keeps the exported value.
            .trigger("trg_document_aspects_updated_at", "BEFORE UPDATE FOR EACH ROW")
            .notRefs("extras", "salient_sentences")
            
            .importComputedRef("tenant_id,collection_id", "catalog_collections", "tenant_id,collection_id")
            .build(),
        data("document_highlights")
            .pk("id bigint").reassigned("id")
            .fk("tenant_id,collection", "catalog_collections", "tenant_id,name")
            .fk("tenant_id,doc_id", "catalog_documents", "tenant_id,tumbler")
            
            .importComputedRef("tenant_id,collection_id", "catalog_collections", "tenant_id,collection_id")
            .build(),
        // ── T2 ──
        data("memory").pk("id bigint").reassigned("id")
            .build(),
        data("memory_summaries").pk("id bigint").reassigned("id")
            .ref(Reference.softArray("source_ids", "memory", "id", SoftRule.NEGATE_DANGLING)).build(),
        data("plans").pk("id bigint").reassigned("id")
            .notRefs("plan_json", "default_bindings")
            .build(),
        derived("nx_answer_runs").pk("id bigint").reassigned("id")
            .ref(Reference.soft("plan_id", "plans", "id", SoftRule.NEGATE_DANGLING))
            .ref(Reference.softJson("run_summary", "run.plan_id", "plans", "id", SoftRule.NEGATE_DANGLING))
            .notRefs("duration_ms")
            .build(),
        derived("nx_answer_steps").pk("run_id bigint", "step_index integer")
            .fk("run_id", "nx_answer_runs", "id")
            .build(),
        // ── taxonomy ──
        data("topics")
            .pk("id bigint").reassigned("id")
            .fk("tenant_id,parent_id", "topics", "tenant_id,id")
            .fk("tenant_id,collection", "catalog_collections", "tenant_id,name")
            // doc_count is kept by topic_assignments' triggers, and that update restamps updated_at.
            .trigger("trg_topics_updated_at", "BEFORE UPDATE FOR EACH ROW")
            .maintained("updated_at", "doc_count")
            
            .importComputedRef("tenant_id,collection_id", "catalog_collections", "tenant_id,collection_id")
            .build(),
        data("topic_assignments")
            .trigger("trg_topic_assignments_name_from_id", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            .pk("tenant_id text", "doc_id bytea", "topic_id bigint")
            .fk("tenant_id,topic_id", "topics", "tenant_id,id")
            .fk("tenant_id,source_collection,doc_id,embedding_model", "chunks", CHUNK_KEY)
            .fk("tenant_id,source_collection", "catalog_collections", "tenant_id,name")
            .trigger("trg_topic_assignments_doc_count_del",
                "AFTER DELETE REFERENCING OLD TABLE AS old_rows FOR EACH STATEMENT")
            .trigger("trg_topic_assignments_doc_count_ins",
                "AFTER INSERT REFERENCING NEW TABLE AS new_rows FOR EACH STATEMENT")
            // RDR-229 P3.7 (vectors-079): the same name-from-chunk rule on source_collection; a load replaces nothing: its rows carry their chunk's name.
            .trigger("trg_topic_assignments_name_from_chunk", "BEFORE INSERT OR UPDATE FOR EACH ROW")
            
            .importComputedRef("tenant_id,source_collection_id", "catalog_collections", "tenant_id,collection_id")
            .importComputedRef("tenant_id,source_collection_id,doc_id,embedding_model", "chunks",
                "tenant_id,collection_id,chash,embedding_model")
            .build(),
        data("topic_links").pk("tenant_id text", "from_topic_id bigint", "to_topic_id bigint")
            .fk("tenant_id,from_topic_id", "topics", "tenant_id,id")
            .fk("tenant_id,to_topic_id", "topics", "tenant_id,id")
            .notRefs("link_types")
            .build(),
        data("taxonomy_meta")
            .pk("tenant_id text", "collection text")
            .fk("tenant_id,collection", "catalog_collections", "tenant_id,name")
            
            .importComputedRef("tenant_id,collection_id", "catalog_collections", "tenant_id,collection_id")
            .build(),
        derived("taxonomy_centroids")
            .pk("tenant_id text", "collection text", "topic_id bigint", "embedding_model text")
            .ref(Reference.soft("topic_id", "topics", "id", SoftRule.DROP_ROW))
            .importComputed("collection_id")
            .build(),
        // ── telemetry and consent ──
        derived("search_telemetry")
            .pk("tenant_id text", "ts timestamp with time zone", "query_hash text", "collection text")
            
            .importComputed("collection_id")
            .build(),
        derived("relevance_log").pk("id bigint").reassigned("id")
            
            .importComputed("collection_id")
            .build(),
        data("claude_assisted_remediation_consents").pk("id bigint").reassigned("id")
            .build(),
        // ── session identity (RDR-253): seats, aliases, the binding log and the session index. DATA: a seat is a
        // long-lived name the user created, and the counter must survive a restore or an id would be issued twice.
        // A restored holder's process is gone, so lapse and the SessionStart sweep settle its state.
        data("identity_counters").pk("tenant_id text")
            .notRefs("last_n")
            .build(),
        data("identity_records").pk("tenant_id text", "id text")
            // parent is a label naming an identity that retention may have tombstoned, not a reference.
            .notRefs("holder_started_at")
            .build(),
        data("identity_aliases").pk("tenant_id text", "name text")
            .fk("tenant_id,identity_id", "identity_records", "tenant_id,id")
            .build(),
        data("identity_bindings").pk("tenant_id text", "identity_id text", "seq integer")
            .fk("tenant_id,identity_id", "identity_records", "tenant_id,id")
            .notRefs("started_at", "holder_gone")
            .build(),
        data("identity_sessions").pk("tenant_id text", "session_id text")
            .fk("tenant_id,identity_id", "identity_records", "tenant_id,id")
            .build(),
        data("identity_work").pk("tenant_id text", "identity_id text", "kind text", "ref text")
            .fk("tenant_id,identity_id", "identity_records", "tenant_id,id")
            .build(),
        data("identity_memberships").pk("tenant_id text", "identity_id text", "group_name text")
            .fk("tenant_id,identity_id", "identity_records", "tenant_id,id")
            .build(),
        // RDR-252 Step 1: the permanent group record. DATA: a group is made by Sam's request and lives until it is disbanded.
        // leader is an identity id kept as a label (the override exists for a leader that is gone), not a reference.
        data("group_records").pk("tenant_id text", "name text")
            // serves is a JSON array of topic base names and ack_deadline_by_topic maps them to minutes: not references.
            .notRefs("ack_deadline_by_topic", "serves")
            .build(),
        // ── excluded ──
        excluded("pdf_pipeline", IN_FLIGHT)
            .pk("tenant_id text", "pipeline_id bigint")
            .reassigned("pipeline_id")
            
            .importComputed("collection_id")
            .build(),
        excluded("pdf_pages", IN_FLIGHT).pk("tenant_id text", "pipeline_id bigint", "page_index integer")
            .fk("tenant_id,pipeline_id", "pdf_pipeline", "tenant_id,pipeline_id")
            .build(),
        excluded("pdf_chunks", IN_FLIGHT).pk("tenant_id text", "pipeline_id bigint", "chunk_index integer")
            .fk("tenant_id,pipeline_id", "pdf_pipeline", "tenant_id,pipeline_id")
            .build(),
        excluded("reembed_jobs", IN_FLIGHT)
            .pk("tenant_id text", "job_id uuid")
            
            .importComputed("source_collection_id")
            .importComputed("target_collection_id")
            .build(),
        excluded("reembed_job_moves", IN_FLIGHT).pk("tenant_id text", "job_id uuid", "doc_id text")
            .fk("tenant_id,job_id", "reembed_jobs", "tenant_id,job_id")
            .build(),
        excluded("tuples", COORDINATION).pk("id bytea")
            .build(),
        excluded("tuple_claim_log", COORDINATION).pk("log_id bigint").reassigned("log_id")
            .fk("tuple_id", "tuples", "id")
            .build(),
        excluded("tuple_deliveries", COORDINATION)
            .pk("tenant_id text", "subspace text", "subscriber text", "tuple_id bytea")
            .fk("tuple_id", "tuples", "id")
            .build(),
        excluded("t1", "scratch", "session scratch: it lives for one session").pk("id text")
            .build(),
        excluded("agent_dispatches", OPERATIONAL).pk("id bigint").reassigned("id")
            .build(),
        excluded("aspect_promotion_log", OPERATIONAL).pk("id bigint").reassigned("id")
            .build(),
        excluded("canary_query_ring", OPERATIONAL)
            .pk("tenant_id text", "collection text", "vector_digest bytea")
            .fk(COLLECTION_KEY, "catalog_collections", "tenant_id,name,embedding_model")
            
            .importComputedRef("tenant_id,collection_id,embedding_model", "catalog_collections",
                "tenant_id,collection_id,embedding_model")
            .build(),
        excluded("capability_census", OPERATIONAL).pk("tenant_id text", "session_id text")
            .build(),
        excluded("catalog_reconcile_runs", OPERATIONAL).pk("tenant_id text", "run_id text")
            .build(),
        excluded("catalog_reconcile_rows", OPERATIONAL)
            .pk("tenant_id text", "run_id text", "file_path text")
            .build(),
        excluded("chash_remap", OPERATIONAL)
            .pk("tenant_id text", "source_collection text", "old_id text")
            
            .importComputed("source_collection_id")
            .importComputed("target_collection_id")
            .build(),
        excluded("gc_audit", OPERATIONAL).pk("id bigint").reassigned("id")
            
            .importComputed("collection_id")
            .build(),
        excluded("hook_failures", OPERATIONAL).pk("id bigint").reassigned("id")
            
            .importComputed("collection_id")
            .build(),
        excluded("index_failures", OPERATIONAL).pk("id bigint").reassigned("id")
            .build(),
        excluded("ladder_completions", OPERATIONAL).pk("tenant_id text", "rung_name text")
            .build(),
        excluded("request_ledger", OPERATIONAL).pk("tenant_id text", "request_id uuid")
            .trigger("trg_request_ledger_register_tenant", "BEFORE INSERT FOR EACH ROW")
            .build(),
        excluded("retention_markers", OPERATIONAL).pk("tenant_id text", "relation text")
            .build(),
        excluded("routing_events", OPERATIONAL).pk("id bigint").reassigned("id")
            .build(),
        excluded("tier_writes", OPERATIONAL).pk("id bigint").reassigned("id").build());

    private static final Map<String, ExportTable> BY_NAME = index(TABLES);

    private static Map<String, ExportTable> index(List<ExportTable> tables) {
        Map<String, ExportTable> m = new HashMap<>();
        for (ExportTable t : tables) {
            if (m.put(t.name(), t) != null) {
                throw new IllegalStateException("TenantExport.TABLES names " + t.name() + " twice");
            }
        }
        return Map.copyOf(m);
    }

    /** The entry for {@code name}, any class. */
    public static Optional<ExportTable> entry(String name) {
        if (name == null || name.isBlank()) return Optional.empty();
        return Optional.ofNullable(BY_NAME.get(name));
    }

    /**
     * The entry for {@code name} when the export may read it ({@code data} or {@code derived}); empty for
     * an excluded table and for any name the registry does not hold (gate S4's closed whitelist).
     */
    public static Optional<ExportTable> exportable(String name) {
        return entry(name).filter(ExportTable::exported);
    }

    /**
     * Load-order violations in {@code tables}: one line per reference whose parent is a registered table
     * that does not come before the child. A table's reference to itself ({@code topics.parent_id}) orders
     * rows within the table, not tables, so it is not an edge here; see {@link ExportTable#selfReferences}.
     */
    public static List<String> loadOrderViolations(List<ExportTable> tables) {
        Map<String, Integer> position = new HashMap<>();
        for (int i = 0; i < tables.size(); i++) position.put(tables.get(i).name(), i);
        List<String> violations = new ArrayList<>();
        for (int i = 0; i < tables.size(); i++) {
            ExportTable child = tables.get(i);
            for (Reference r : child.references()) {
                Integer parent = position.get(r.parentName());
                if (parent == null) continue;
                if (parent > i) {
                    violations.add(child.name() + "." + String.join(",", r.columns()) + " refers to "
                        + r.parentName() + ", which loads after it");
                }
            }
            for (String before : child.loadsAfter()) {
                Integer p = position.get(before);
                if (p == null || p > i) {
                    violations.add(child.name() + " must load after " + before
                        + (p == null ? ", which is not registered" : ", which loads after it"));
                }
            }
        }
        return violations;
    }
}
