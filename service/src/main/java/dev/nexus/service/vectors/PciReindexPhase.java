// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.vectors;

import dev.nexus.service.vectors.PciBuilderSession.DdlOutcome;
import dev.nexus.service.vectors.PciCatalog.Leaf;
import dev.nexus.service.vectors.PciReconcilePlanner.Build;
import dev.nexus.service.vectors.PciReconcilePlanner.Reindex;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Clock;
import java.time.Instant;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;

/**
 * The execution of one per-collection REINDEX (RDR-230 Technical Design 4), moved out of {@link PciReconciler} so that
 * file stays under its size cap: the statement, the bookkeeping of its outcome ({@link PciReindexState}), the fresh
 * anchor and its retry, the leaf's VACUUM after a bulk delete, and the canary again. What to run, and in what order, is
 * the reconciler's ({@code runReindexes}); a leaf's own HNSW index is its {@code reindexLeafIndex}.
 *
 * <p>It logs under {@link PciReconciler}'s logger name, so one filter sees the whole REINDEX story.
 */
final class PciReindexPhase {

    private static final Logger log = LoggerFactory.getLogger(PciReconciler.class);

    /** Writes the fresh anchor of a built index; the reconciler's counting transaction and COMMENT. */
    @FunctionalInterface
    interface Anchorer {
        /** @return whether the anchor is written; false leaves the index's old anchor in place */
        boolean write(PciBuilderSession.Pass pass, Leaf leaf, int dimension, Build build, boolean afterReindex);
    }

    /**
     * Records {@code red_unfixed} in the anchor of an index whose red-canary REINDEX re-measured still red. It is given the index itself
     * (of either family): an id index's REINDEX names its collection {@code "#id:<id>"}, which no name index carries, so a write keyed
     * on that label is refused as not the builder's index.
     */
    @FunctionalInterface
    interface RedMarker {
        /** @return whether the field is written */
        boolean mark(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at, List<String> queries);

        /**
         * As above with the canary's mean recall of the re-measure that held the index ({@code null} when it has none), which
         * {@code red_unfixed} keeps (nexus-enew7 step 3). A marker that does not keep it need not override this.
         */
        default boolean mark(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at, List<String> queries,
                             Double recall) {
            return mark(pass, leaf, index, at, queries);
        }
    }

    /**
     * What the remedy ({@link PciRedRemedyPolicy}) needs of the anchor's ledger: the anchor the engine holds for an index, and the
     * two fields a remedy writes. {@link PciAnchorLedger} is the production one.
     */
    interface RemedyMarks {
        /** The anchor the engine holds for the index (its fresh one after a REINDEX), or null when it holds none. */
        PciCatalog.Anchor anchor(Leaf leaf, String index);

        /**
         * The engine's reading of the index, which includes one whose anchor this pass wrote after its look (an adoption, or a rebuild by
         * someone else), or null. A look leaves those out: the job falls back to this so it still judges them (nexus-w47y6.19).
         */
        default PciReconciler.IndexReading reading(Leaf leaf, String index) {
            return null;
        }

        /** Records {@code red_unfixed} with {@code reason}; @return whether the field is written */
        boolean unfixed(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at, List<String> queries,
                        String reason);

        /** As above with the canary's mean recall at the hold, or null (nexus-enew7 step 3); a ledger that keeps it overrides this. */
        default boolean unfixed(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at, List<String> queries,
                                String reason, Double recall) {
            return unfixed(pass, leaf, index, at, queries, reason);
        }

        /**
         * The remedy rebuilt the index at {@code params}: the engine's anchor for it records them, and {@code prior} (the pair it replaced, which a
         * rollback that does not land restores; null: legacy or none), before its fresh anchor is written.
         */
        void noteBuild(Leaf leaf, String index, PciCatalog.BuildParams params, PciCatalog.BuildParams prior);

        /** Records the {@code exact_route}; @return whether the field is written */
        boolean route(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at, int maxRows);
    }

    private static final RemedyMarks NO_MARKS = new RemedyMarks() {
        @Override public PciCatalog.Anchor anchor(Leaf leaf, String index) {
            return null;
        }

        @Override public boolean unfixed(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at,
                                         List<String> queries, String reason) {
            return false;
        }

        @Override public boolean route(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Instant at,
                                       int maxRows) {
            return false;
        }

        @Override public void noteBuild(Leaf leaf, String index, PciCatalog.BuildParams params, PciCatalog.BuildParams prior) { }
    };

    private final PciReindexState state;
    private final PciCanarySchedule canary;
    private final Clock clock;
    private final Anchorer anchorer;
    private final RedMarker redMarker;
    private final RemedyMarks marks;
    /** The remedy's rebuild: {@link PciBuilderSession.Pass#rebuildAt}; a test replaces it to script an outcome. */
    @FunctionalInterface
    interface Rebuilder {
        DdlOutcome rebuild(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, PciCatalog.BuildParams params);
    }

    private volatile Rebuilder rebuilder = PciBuilderSession.Pass::rebuildAt;

    void rebuilderForTests(Rebuilder replacement) {
        this.rebuilder = Objects.requireNonNull(replacement, "replacement");
    }
    /** Whether the canary measures id indexes now: the reconciler's latch (gate 3 latched, id readers present). Before it an id REINDEX is not re-measured. */
    private volatile java.util.function.BooleanSupplier idCanary = () -> false;

    /** @param canary the canary's schedule, or null (a reconciler built without one measures nothing) */
    PciReindexPhase(PciReindexState state, PciCanarySchedule canary, Clock clock, Anchorer anchorer) {
        this(state, canary, clock, anchorer, (pass, leaf, index, at, ring) -> false);
    }

    PciReindexPhase(PciReindexState state, PciCanarySchedule canary, Clock clock, Anchorer anchorer,
                    RedMarker redMarker) {
        this(state, canary, clock, anchorer, redMarker, NO_MARKS);
    }

    PciReindexPhase(PciReindexState state, PciCanarySchedule canary, Clock clock, Anchorer anchorer,
                    RedMarker redMarker, RemedyMarks marks) {
        this.marks = Objects.requireNonNull(marks, "marks");
        this.state = Objects.requireNonNull(state, "state");
        this.canary = canary;
        this.clock = Objects.requireNonNull(clock, "clock");
        this.anchorer = Objects.requireNonNull(anchorer, "anchorer");
        this.redMarker = Objects.requireNonNull(redMarker, "redMarker");
    }

    void idCanaryWhen(java.util.function.BooleanSupplier latched) {
        this.idCanary = Objects.requireNonNull(latched, "latched");
    }

    /**
     * Retry every fresh anchor a finished REINDEX left unwritten, for the indexes the snapshot still lists: a count
     * timeout, the COMMENT's lock timeout or an ended pass can leave the old anchor in place, which would re-fire the
     * deletes rule every pass (the size rule would not: a fresh graph is no bigger per row than the old anchor's).
     * {@link PciReindexState#candidates} skips an owed index until this lands, and the pass whose retry lands.
     *
     * @return the names whose anchor was written now
     */
    Set<String> retryOwedAnchors(PciBuilderSession.Pass pass, Set<String> snapshotIndexes) {
        Set<String> written = new HashSet<>();
        for (Map.Entry<String, PciReindexState.Owed> e : state.owedAnchors().entrySet()) {
            if (!pass.live() || Thread.currentThread().isInterrupted()) {
                break;
            }
            PciReindexState.Owed owed = e.getValue();
            if (!snapshotIndexes.contains(e.getKey())) {
                continue;   // gone: the state forgets it with the snapshot
            }
            if (writeAnchor(pass, owed.leaf(), owed.dimension(),
                new Build(e.getKey(), owed.collection(), owed.collectionId()))) {
                state.anchorWritten(e.getKey());
                written.add(e.getKey());
                log.info("event=pci_anchor_retried index={} leaf={}", e.getKey(), PciReconciler.leafId(owed.leaf()));
            }
        }
        return written;
    }

    /** The anchor write; a runtime failure (a pass that ended between the liveness check and the transaction) is "not written". */
    private boolean writeAnchor(PciBuilderSession.Pass pass, Leaf leaf, int dimension, Build build) {
        try {
            return pass.live() && anchorer.write(pass, leaf, dimension, build, true);
        } catch (RuntimeException e) {
            log.warn("event=pci_anchor_not_written origin=built index={} leaf={} reason=error error={} "
                + "detail=\"the next pass retries it\"", build.name(), PciReconciler.leafId(leaf),
                PciQueryRing.sanitize(e));
            return false;
        }
    }

    /**
     * The collection the canary's target and the fresh anchor's Build name: a name index's own, an id index's registry label (null when
     * the pass read none), never the REINDEX's {@code #id:} state key. An id Build is written by its id whatever this holds.
     */
    private static String canaryCollection(Reindex r, Long id, String idLabel) {
        return id == null ? r.collection() : idLabel;
    }

    /**
     * The registry's current label for {@code collectionId} on {@code leaf}, as the pass's counting transaction read it into
     * {@code idLabels} (keyed by {@link PciCatalog#idKey}), or null when it read none. The canary's id targets are named by it.
     */
    static String idLabel(Map<String, String> idLabels, Leaf leaf, long collectionId) {
        return idLabels == null ? null : idLabels.get(PciCatalog.idKey(leaf.model(), leaf.tenant(), collectionId));
    }

    /**
     * REINDEX {@code subject}'s index for {@code r}, then its fresh anchor, then (a bulk delete) the leaf's VACUUM, then
     * the canary again.
     *
     * <p>{@code idLabels} are the registry labels the pass's counting transaction read, by {@link PciCatalog#idKey} (null reads as
     * none). The REINDEX names an id index's collection {@code "#id:<id>"} ({@link PciReindexState#collectionLabel}), which is no
     * registry label; the canary's id target resolves its label to the id as the serving path does, so it is given the label read for
     * the subject's id, and an id index with none is not re-measured, as {@code runCanaries} skips it.
     *
     * @return whether the REINDEX finished
     */
    boolean reindexOne(PciBuilderSession.Pass pass, PciReindexState.Subject subject, Reindex r, Map<String, String> idLabels) {
        Long subjectId = subject.index().collectionId();
        String idLabel = subjectId == null ? null : idLabel(idLabels, subject.leaf(), subjectId);
        if (r.trigger() == PciReconcilePlanner.Trigger.REBUILD_ROLLBACK) {
            return retryRollback(pass, subject, r, idLabel);
        }
        Leaf leaf = subject.leaf();
        String name = r.name();
        // Red counts only when it met the floor that makes a red actionable: a red on fewer queries is shown, and is
        // neither a reason to REINDEX nor a reason to hold the 24 hour limit or red_after_reindex against the index.
        PciCanary.Result latest = canary == null ? null : canary.latest(name);
        boolean wasRed = latest != null && latest.state() == PciCanary.State.RED
            && latest.queries() >= PciReindexPolicy.RED_CANARY_MIN_QUERIES;
        log.info("event=pci_reindex_started leaf={} index={} collection={} trigger={} bytes={}",
            PciReconciler.leafId(leaf), name, r.collection(), r.trigger().label(), r.bytes());
        state.running(name);
        DdlOutcome outcome;
        try {
            outcome = pass.reindex(leaf, subject.index());
        } finally {
            state.running(null);
        }
        switch (outcome) {
            case DONE -> {
                state.finished(name, r.trigger(), clock.instant(), wasRed);
                log.info("event=pci_index_reindexed leaf={} index={} collection={} trigger={} bytes_before={}",
                    PciReconciler.leafId(leaf), name, r.collection(), r.trigger().label(), r.bytes());
                // A fresh graph, a fresh anchor (built, rows and bytes now). One that is not written is retried at the
                // start of the next pass, and the index is not judged against its old anchor meanwhile.
                Long id = subject.index().collectionId();
                boolean anchored = writeAnchor(pass, leaf, subject.dimension(), new Build(name, canaryCollection(r, id, idLabel), id));
                if (!anchored) {
                    state.anchorOwed(name, leaf, subject.dimension(), canaryCollection(r, id, idLabel), id);
                }
                if (r.vacuumAfter() && pass.live()) {
                    vacuumLeaf(pass, leaf);
                }
                // The canary measures the family the serving statement selects by: a name index before the latch, an id index once it holds.
                if ((id != null) == idCanary.getAsBoolean()) {
                    String measured = canaryCollection(r, id, idLabel);
                    if (measured != null) {
                        remeasure(pass, subject, r, wasRed, id, measured);
                    } else {
                        log.info("event=pci_canary_skipped stage=after_reindex index={} reason=no_label detail=\"the pass read no "
                            + "registry label for the id; a scheduled run measures it once a pass reads its label again\"", name);
                    }
                }
                return true;
            }
            case FAILED, REJECTED -> {
                int n = state.failed(name, clock.instant());
                log.warn("event=pci_reindex_failed leaf={} index={} collection={} trigger={} consecutive_failures={} "
                    + "next_retry_at={}", PciReconciler.leafId(leaf), name, r.collection(), r.trigger().label(), n,
                    state.nextRetryAt(name));
            }
            // The pass ended before the statement went out, or the backend was ended under it (a migration walk): not
            // this index's fault, so no backoff. The invalid copy it may have left is the leftover rule's.
            default -> log.info("event=pci_reindex_not_done leaf={} index={} outcome={}", PciReconciler.leafId(leaf),
                name, outcome);
        }
        return false;
    }

    // -- the operator's rebuild job (nexus-w47y6.19) -----------------------------------------------------------------------

    private final PciRebuildJob rebuildJob = new PciRebuildJob();

    /** The job an operator starts through {@code /v1/admin/pci-rebuild}; this phase carries it out. */
    PciRebuildJob rebuildJob() {
        return rebuildJob;
    }

    /**
     * The most one pass spends on the rebuild job before it hands the pass back: required-set rows expire at three sweep periods, so a job that
     * held the pass for hours would make every leaf read {@code no_snapshot} and park the builds, drops and canary. After this long the job
     * ends the run (the index it is on finishes), goes back to {@code requested} and the next pass resumes from the anchors.
     */
    static final java.time.Duration REBUILD_PASS_BUDGET = java.time.Duration.ofMinutes(10);

    private volatile java.time.Duration rebuildPassBudget = REBUILD_PASS_BUDGET;

    void rebuildPassBudgetForTests(java.time.Duration budget) {
        this.rebuildPassBudget = Objects.requireNonNull(budget, "budget");
    }

    /** The anchor to judge an index on: the engine's current one (a remedy's rebuild earlier in this pass has written a fresh one), else the pass's look. */
    private PciCatalog.Anchor currentAnchor(Leaf leaf, String name, PciReconciler.IndexReading reading) {
        PciCatalog.Anchor held = marks.anchor(leaf, name);
        return held != null ? held : reading.anchor();
    }

    /**
     * Carry out the operator's {@link PciRebuildJob}, if one is requested: rebuild, smallest first, every valid index the pass read whose
     * current anchor does not record a build the partitioned search takes ({@link PciBuildGate}), at {@link PciRedRemedy#NEW_BUILD}. It does
     * what the remedy's rebuild does ({@link PciBuilderSession.Pass#rebuildAt}, then the anchor with the new build recorded), and none of the
     * canary's judging: the operator chose the target. Each index is judged on the anchor the engine holds now, not the pass's look, so a
     * red-canary remedy that rebuilt one at 16/400 earlier in this pass is left alone. One index failing does not stop the rest; it is
     * reported, and the next request rebuilds it again. The run ends after {@link #REBUILD_PASS_BUDGET} and the job resumes next pass; the
     * pass being cut short does the same. Anchors a REINDEX owed are written first and again at the end. Never throws.
     *
     * @param looks   what the pass read of each leaf it counted: an index of a leaf the pass skipped is not here, and is counted in {@code leavesSkipped}
     * @param dropped the indexes this pass dropped
     */
    void runRebuildJob(PciBuilderSession.Pass pass, List<PciReindexState.Look> looks, Set<String> dropped, int leavesSkipped) {
        if (!rebuildJob.take()) {
            return;
        }
        boolean dry = rebuildJob.dryRun();
        boolean complete = false;
        String reason = "pass_cut_short";
        try {
            Set<String> present = new java.util.HashSet<>();
            for (PciReindexState.Look look : looks) {
                look.leaf().indexes().forEach(i -> present.add(i.name()));
            }
            if (!dry) {
                retryOwedAnchors(pass, present);   // an earlier REINDEX's anchor, before any index is judged on it
            }
            List<PciReindexState.Subject> todo = new java.util.ArrayList<>();
            for (PciReindexState.Look look : looks) {
                for (PciCatalog.Index index : look.leaf().indexes()) {
                    PciReconciler.IndexReading reading = look.readings().get(index.name());
                    if (reading == null) {
                        // An index whose anchor this pass wrote after the look (adopted, or rebuilt by someone else) is in no look: judged on
                        // that anchor, or a request in this pass would report it found 0 while the gate leaves it out (nexus-w47y6.19).
                        reading = marks.reading(look.leaf(), index.name());
                    }
                    if (reading != null && (index.parsed() || index.idParsed()) && index.valid() && !dropped.contains(index.name())
                        && !PciBuildGate.passes(java.util.Optional.ofNullable(currentAnchor(look.leaf(), index.name(), reading)))) {
                        todo.add(new PciReindexState.Subject(look.leaf(), look.dimension(), index, reading));
                    }
                }
            }
            todo.sort(java.util.Comparator.comparingLong((PciReindexState.Subject s) -> s.reading().bytes())
                .thenComparing(s -> s.index().name()));
            rebuildJob.found(todo.stream().map(s -> s.index().name()).toList(), leavesSkipped);
            log.info("event=pci_rebuild_job_started dry_run={} found={} leaves_skipped={} target={}/{} pass_budget_seconds={}", dry, todo.size(),
                leavesSkipped, PciRedRemedy.NEW_BUILD.m(), PciRedRemedy.NEW_BUILD.efConstruction(), rebuildPassBudget.toSeconds());
            complete = true;
            java.time.Instant began = clock.instant();
            int attempted = 0;
            Map<String, PciRebuildJob.Entry> owed = new java.util.LinkedHashMap<>();
            for (PciReindexState.Subject s : todo) {
                if (rebuildJob.stopRequested()) {
                    break;
                }
                if (!pass.live() || Thread.currentThread().isInterrupted()) {
                    complete = false;
                    break;
                }
                if (attempted > 0 && clock.instant().isAfter(began.plus(rebuildPassBudget))) {
                    complete = false;
                    reason = "pass_budget";
                    break;
                }
                PciRebuildJob.Entry e = rebuildForGate(pass, s, dry);
                rebuildJob.record(e);
                attempted++;
                if (e.outcome().equals("rebuilt_anchor_owed")) {
                    owed.put(e.index(), e);
                }
            }
            if (!owed.isEmpty() && pass.live()) {
                // The job's own retry of the anchors its rebuilds owe, so they do not wait on the reindex phase (which may be off).
                for (String name : retryOwedAnchors(pass, present)) {
                    PciRebuildJob.Entry e = owed.get(name);
                    if (e != null) {
                        rebuildJob.record(new PciRebuildJob.Entry(e.index(), e.leaf(), e.collection(), e.from(), "rebuilt", e.ms()));
                    }
                }
            }
            log.info("event=pci_rebuild_job_{} dry_run={} found={} attempted={} complete={}{}", complete ? "ended" : "interrupted", dry,
                todo.size(), attempted, complete, complete ? "" : " reason=" + reason);
        } catch (RuntimeException e) {
            log.warn("event=pci_rebuild_job_failed error={}", PciQueryRing.sanitize(e));
            rebuildJob.fail(PciQueryRing.sanitize(e));
            return;
        }
        rebuildJob.end(complete);
    }

    private PciRebuildJob.Entry rebuildForGate(PciBuilderSession.Pass pass, PciReindexState.Subject s, boolean dry) {
        Leaf leaf = s.leaf();
        PciCatalog.Index index = s.index();
        String name = index.name();
        String leafId = PciReconciler.leafId(leaf);
        String collection = PciReindexState.collectionLabel(index);
        PciCatalog.Anchor current = currentAnchor(leaf, name, s.reading());
        String from = PciBuildGate.describe(java.util.Optional.ofNullable(current));
        java.util.function.Function<String, PciRebuildJob.Entry> entry = outcome ->
            new PciRebuildJob.Entry(name, leafId, collection, from, outcome, 0);
        if (PciBuildGate.passes(java.util.Optional.ofNullable(current))) {
            // Something earlier in this run or pass (a remedy's rebuild at 16/400, a REINDEX that wrote its anchor) has made it pass since it was listed.
            log.info("event=pci_rebuild_index index={} leaf={} from={} outcome=skipped detail=\"the anchor now records a build the gate takes\"",
                name, leafId, from);
            return entry.apply("skipped:passes_gate");
        }
        if (state.owedAnchors().containsKey(name)) {
            log.info("event=pci_rebuild_index index={} leaf={} from={} outcome=skipped detail=\"an earlier REINDEX owes its anchor; the next pass writes it\"",
                name, leafId, from);
            return entry.apply("skipped:anchor_owed");
        }
        if (dry) {
            log.info("event=pci_rebuild_index index={} leaf={} collection={} from={} outcome=would_rebuild", name, leafId, collection, from);
            return entry.apply("would_rebuild");
        }
        long t0 = System.nanoTime();
        rebuildJob.running(name);
        log.info("event=pci_rebuild_index_started index={} leaf={} collection={} from={} bytes={}", name, leafId, collection, from,
            s.reading().bytes());
        state.running(name);
        DdlOutcome outcome;
        try {
            outcome = rebuilder.rebuild(pass, leaf, index, PciRedRemedy.NEW_BUILD);
        } finally {
            state.running(null);
        }
        long ms = (System.nanoTime() - t0) / 1_000_000L;
        if (outcome != DdlOutcome.DONE) {
            log.warn("event=pci_rebuild_index index={} leaf={} from={} outcome=failed ddl={} ms={} detail=\"the graph and the anchor are as they were; "
                + "if the failure came after ALTER INDEX the index's options may already be m=16 ef_construction=200, and the next REINDEX "
                + "builds at them; a new request tries the index again\"", name, leafId, from, outcome, ms);
            return new PciRebuildJob.Entry(name, leafId, collection, from, "failed:" + outcome.name().toLowerCase(java.util.Locale.ROOT), ms);
        }
        marks.noteBuild(leaf, name, PciRedRemedy.NEW_BUILD, null);   // the fresh anchor carries the new build; none to roll back to
        Long id = index.collectionId();
        boolean anchored = writeAnchor(pass, leaf, s.dimension(), new Build(name, id == null ? index.collection() : null, id));
        if (!anchored) {
            state.anchorOwed(name, leaf, s.dimension(), id == null ? index.collection() : null, id);
        }
        log.info("event=pci_rebuild_index index={} leaf={} collection={} from={} outcome=rebuilt anchored={} ms={}", name, leafId, collection,
            from, anchored, ms);
        return new PciRebuildJob.Entry(name, leafId, collection, from, anchored ? "rebuilt" : "rebuilt_anchor_owed", ms);
    }

    /**
     * An earlier rollback did not land: the index stands at the remedy's rebuild, which the planner does not use
     * ({@link PciReindexPolicy#rollbackOwed}). No REINDEX first: put it back at what the anchor's {@code prior_build}
     * says it was before the remedy (a new build's pair), or at {@link PciRedRemedy#LEGACY_BUILD} when the anchor holds none (an index
     * with no record is a legacy one) and
     * re-measure. Green is cured; red is held as the first rollback would have held it; anything else records nothing, and the index
     * is no longer at the remedy's numbers, so this trigger does not fire again.
     * The hold's reason names the pair the anchor records (the one the planner skipped), which may be a pair the policy has left.
     *
     * @return whether the rollback's REINDEX finished
     */
    private boolean retryRollback(PciBuilderSession.Pass pass, PciReindexState.Subject subject, Reindex r, String idLabel) {
        Leaf leaf = subject.leaf();
        String name = r.name();
        Long id = subject.index().collectionId();
        String measured = canaryCollection(r, id, idLabel);
        if (measured == null) {
            // Counted as the remedy's attempt, so rollbackOwed waits its day instead of firing (and taking a REINDEX slot) every pass.
            state.redAttempted(name, clock.instant());
            log.info("event=pci_red_remedy_rollback_retry_deferred index={} reason=no_label detail=\"the pass read no registry "
                + "label for the id, so the rollback could not be re-measured; it is tried again a day on\"", name);
            return false;
        }
        // This restores the anchor's prior_build (16/64 when it holds none), not the policy's pair. If the hold it writes names a pair other
        // than the one the remedy would now try, that hold is stale and the remedy retries at the policy's pair a day later.
        // the pair the planner skipped is the one the anchor records (the rebuild wrote it), which the policy may have left since
        PciCatalog.Anchor standing = marks.anchor(leaf, name);
        PciCatalog.BuildParams tried = standing != null && standing.buildParams() != null
            ? standing.buildParams() : PciRedRemedyPolicy.current().rebuildAt();
        log.info("event=pci_red_remedy_rollback_retry index={} leaf={} collection={} detail=\"an earlier rollback did not land; the "
            + "index is still at the remedy's numbers, which the planner does not use\"", name, PciReconciler.leafId(leaf),
            r.collection());
        state.redAttempted(name, clock.instant());
        Rebuilt done;
        try {
            // As the REINDEX's own re-measure (reindexOne): a name index is measured before the latch and an id index once it holds. The canary cannot measure the
            // other two cases: a name index after the latch (selector() refuses a name target once gate 3 holds) and an id index before it (an id target throws
            // unless gate 3 holds). In both the numbers are restored and nothing is measured (a null target).
            var target = (id != null) == idCanary.getAsBoolean()
                ? new PciCanary.Target(PciReconciler.leafId(leaf), leaf.tenant(), leaf.model(), measured, name, id) : null;
            done = rollback(pass, subject, r, target, measured, null, id, tried, standing == null ? null : standing.priorBuild());
        } catch (RuntimeException e) {
            log.warn("event=pci_red_remedy_rollback_retry_failed index={} error={}", name, PciQueryRing.sanitize(e));
            return false;
        }
        boolean ran = done.reason() == null || !done.reason().startsWith(PciRedRemedy.ROLLBACK_FAILED);
        if (!done.cured() && done.after() != null) {
            state.stillRed(name);
            log.warn("event=pci_red_after_reindex leaf={} index={} collection={} queries={} detail=\"still red after the "
                + "rollback; no red-canary REINDEX while the index, the red queries and the collection's size are unchanged\" "
                + "reason=\"{}\"", PciReconciler.leafId(leaf), name, r.collection(), done.after().queries(), done.reason());
            markRedUnfixed(pass, leaf, subject.index(), r, done.after(), done.reason());
        }
        return ran;
    }

    private void vacuumLeaf(PciBuilderSession.Pass pass, Leaf leaf) {
        DdlOutcome outcome = pass.vacuum(leaf);
        if (outcome == DdlOutcome.DONE) {
            log.info("event=pci_leaf_vacuumed leaf={}", PciReconciler.leafId(leaf));
        } else {
            log.info("event=pci_leaf_vacuum_not_done leaf={} outcome={} detail=\"autovacuum reaps it in time\"",
                PciReconciler.leafId(leaf), outcome);
        }
    }

    /**
     * The second COMMENT: its own failure is logged as its own event and never charged to the canary. With no {@code reason}
     * (no remedy in force) it is the one {@link RedMarker} writes, as before the remedies; with one it is {@link RemedyMarks}'s.
     */
    private void markRedUnfixed(PciBuilderSession.Pass pass, Leaf leaf, PciCatalog.Index index, Reindex r,
                                PciCanary.Result after, String reason) {
        try {
            if (after.redQueries() != null && pass.live()) {
                List<String> ids = PciQueryRing.queryIds(after.redQueries());
                if (reason == null) {
                    redMarker.mark(pass, leaf, index, clock.instant(), ids, after.meanRecall());
                } else {
                    marks.unfixed(pass, leaf, index, clock.instant(), ids, reason, after.meanRecall());
                }
            }
        } catch (RuntimeException e) {
            log.warn("event=pci_red_unfixed_failed index={} leaf={} error={} detail=\"the REINDEX and its anchor stand; "
                + "the next red-canary REINDEX records it\"", r.name(), PciReconciler.leafId(leaf), PciQueryRing.sanitize(e));
        }
    }

    /**
     * The canary again on the REINDEXed index, with a red run's own queries when there are some (the same in-memory
     * queries, so before and after are comparable). When the canary was red at the start (on at least ten queries),
     * whatever the trigger's label, a re-measure that is still red is {@code red_after_reindex} ({@link #stillRed}): the
     * remedy in force ({@link PciRedRemedyPolicy}) is tried, and what it does not cure is reported and recorded in the
     * index's anchor as {@code red_unfixed} (a second COMMENT, after the fresh anchor the REINDEX wrote), which stops
     * the daily red-canary trigger while the index, the queries that read red and the collection's size stay as they
     * were. A later green run clears the flag and the field; the 24 hour floor, which holds the index's next red-canary
     * REINDEX whatever the canary reads (a REINDEX of a graph under a day old rebuilds essentially the same graph), is
     * independent of both.
     */
    private void remeasure(PciBuilderSession.Pass pass, PciReindexState.Subject subject, Reindex r, boolean wasRed,
                           Long id, String measured) {
        if (canary == null) {
            return;
        }
        Leaf leaf = subject.leaf();
        String name = r.name();
        try {
            PciCanary.Result before = canary.latest(name);
            List<float[]> sample = before != null && before.state() == PciCanary.State.RED ? before.redSample() : null;
            var target = new PciCanary.Target(PciReconciler.leafId(leaf), leaf.tenant(), leaf.model(), measured, name, id);
            PciCanary.Result after = canary.remeasure(target, sample);
            if (wasRed && after.state() == PciCanary.State.RED) {
                stillRed(pass, subject, r, target, sample, after, id);
            }
        } catch (RuntimeException e) {
            log.warn("event=pci_canary_failed stage=after_reindex index={} error={}", name, PciQueryRing.sanitize(e));
        }
    }

    /**
     * A red-canary REINDEX re-measured still red: do what {@link PciRedRemedyPolicy} says, and report and record what is left.
     * With {@link PciRedRemedyPolicy.Remedy#NONE} that is what this phase did before the remedies: {@code state.stillRed}, the
     * {@code pci_red_after_reindex} warning and {@code red_unfixed} with no reason.
     */
    private void stillRed(PciBuilderSession.Pass pass, PciReindexState.Subject subject, Reindex r, PciCanary.Target target,
                          List<float[]> sample, PciCanary.Result after, Long id) {
        Leaf leaf = subject.leaf();
        String name = r.name();
        PciRedRemedy.Decision d = PciRedRemedy.decide(PciRedRemedyPolicy.current(), marks.anchor(leaf, name));
        String reason = d.reason();
        PciCanary.Result last = after;
        switch (d.kind()) {
            case ROUTE -> {
                if (pass.live() && marks.route(pass, leaf, subject.index(), clock.instant(), d.maxRows())) {
                    log.info("event=pci_red_remedied remedy=exact_route index={} leaf={} collection={} max_rows={} "
                        + "detail=\"the router sends this collection exact while it has at most that many rows\"", name,
                        PciReconciler.leafId(leaf), r.collection(), d.maxRows());
                    return;
                }
                reason = "route_not_written";
            }
            case REBUILD -> {
                Rebuilt rebuilt = rebuild(pass, subject, r, target, sample, id, d.params());
                if (rebuilt.cured()) {
                    return;
                }
                if (rebuilt.retry()) {
                    // A lock timeout, a deadlock or an ended pass says nothing about the index: no hold, so the normal
                    // 24 hour REINDEX floor decides when the remedy is tried again.
                    log.warn("event=pci_red_remedy_retry remedy=rebuild index={} leaf={} reason=\"{}\" detail=\"the index stands "
                        + "as the REINDEX left it; the remedy is tried at the next red-canary REINDEX\"", name,
                        PciReconciler.leafId(leaf), rebuilt.reason());
                    return;
                }
                last = rebuilt.after() != null ? rebuilt.after() : after;
                reason = rebuilt.reason();
            }
            default -> { }
        }
        state.stillRed(name);
        log.warn("event=pci_red_after_reindex leaf={} index={} collection={} queries={} detail=\"still red "
            + "after the REINDEX; no red-canary REINDEX while the index, the red queries and the collection's "
            + "size are unchanged\"{}", PciReconciler.leafId(leaf), name, r.collection(), last.queries(),
            reason == null ? "" : " reason=\"" + reason + "\"");
        markRedUnfixed(pass, leaf, subject.index(), r, last, reason);
    }

    /** The end of a remedy rebuild: cured, or not and why; {@code after} is the red re-measure when there is one. */
    private record Rebuilt(boolean cured, PciCanary.Result after, String reason, boolean retry) {
        Rebuilt(boolean cured, PciCanary.Result after, String reason) {
            this(cured, after, reason, false);
        }
    }

    /** Remedy A: rebuild at {@code params}, record the parameters in the fresh anchor, and re-measure with the same queries. */
    private Rebuilt rebuild(PciBuilderSession.Pass pass, PciReindexState.Subject subject, Reindex r,
                            PciCanary.Target target, List<float[]> sample, Long id, PciCatalog.BuildParams params) {
        Leaf leaf = subject.leaf();
        String name = r.name();
        log.info("event=pci_red_remedy remedy=rebuild index={} leaf={} collection={} m={} ef_construction={}", name,
            PciReconciler.leafId(leaf), r.collection(), params.m(), params.efConstruction());
        state.running(name);
        DdlOutcome outcome;
        try {
            outcome = rebuilder.rebuild(pass, leaf, subject.index(), params);
        } finally {
            state.running(null);
        }
        if (outcome != DdlOutcome.DONE) {
            log.warn("event=pci_red_remedy_failed remedy=rebuild index={} leaf={} outcome={} detail=\"the index stands as "
                + "the REINDEX left it\"", name, PciReconciler.leafId(leaf), outcome);
            return new Rebuilt(false, null, "rebuild_" + outcome.name().toLowerCase(java.util.Locale.ROOT),
                PciRedRemedy.retryable(outcome));
        }
        PciCatalog.Anchor prior = marks.anchor(leaf, name);
        PciCatalog.BuildParams priorBuild = prior == null ? null : prior.buildParams();
        marks.noteBuild(leaf, name, params, priorBuild);
        state.finished(name, PciReconcilePlanner.Trigger.RED_CANARY, clock.instant(), true);
        if (!writeAnchor(pass, leaf, subject.dimension(), new Build(name, canaryCollection(r, id, target.collection()), id))) {
            state.anchorOwed(name, leaf, subject.dimension(), canaryCollection(r, id, target.collection()), id);
        }
        PciCanary.Result again = canary.remeasure(target, sample);
        if (again.state() == PciCanary.State.UNMEASURED && PciCanary.INDEX_NOT_USED.equals(again.reason())) {
            return rollback(pass, subject, r, target, target.collection(), sample, id, params, priorBuild);
        }
        if (again.state() == PciCanary.State.GREEN) {
            log.info("event=pci_red_remedied remedy=rebuild index={} leaf={} collection={} m={} ef_construction={} "
                + "mean_recall={} min_recall={}", name, PciReconciler.leafId(leaf), r.collection(), params.m(),
                params.efConstruction(), again.meanRecall(), again.minRecall());
            return new Rebuilt(true, again, null);
        }
        boolean red = again.state() == PciCanary.State.RED;
        return new Rebuilt(false, red ? again : null, red
            ? "rebuild_exhausted m=" + params.m() + " ef_construction=" + params.efConstruction()
            : "rebuild_remeasure_" + again.state().wire());
    }

    /**
     * The planner does not use the index the remedy just built ({@code index_not_used} on the re-measure), so every search over
     * the collection would scan: put the index back at what it had, the anchor's earlier {@code build} or, when the anchor held
     * none, a legacy build's parameters ({@link PciRedRemedy#LEGACY_BUILD}; a new build's anchor records its pair, so it is restored to that), with the same {@code ALTER INDEX} and
     * {@code REINDEX CONCURRENTLY} the remedy used, and re-measure. The engine does not read reloptions, so "what it had" is what
     * the anchor says; an index someone built at other parameters comes back at the defaults. The retry after a rollback that did not land
     * ({@link #retryRollback}) passes the anchor's {@code prior_build}, which the remedy's rebuild recorded, since the index's reloptions then hold the remedy's pair.
     *
     * <p>Green is cured and nothing is held (a fresh graph at the earlier numbers reads green: more likely build variance than a
     * weaker graph curing it). Anything else ends held as {@code red_unfixed} with the reason {@code rebuild_unused_rolled_back},
     * which lifts on the collection's growth ({@link PciReindexPolicy#RED_UNFIXED_GROWTH_PERCENT}%) or a rebuild, not on a new red
     * query: the planner skipping the rebuilt index is a fact about the size. If the rollback itself fails the index stands unused,
     * the hold (written when the pass is still live) says {@code rebuild_unused_rollback_<outcome>}, and
     * {@link PciReindexPolicy#rollbackOwed} fires the next day so {@link #retryRollback} tries again, with or without that hold.
     * {@code label} is the registry label the anchor carries: the target's, or the retry's own read when its target is null.
     */
    private Rebuilt rollback(PciBuilderSession.Pass pass, PciReindexState.Subject subject, Reindex r, PciCanary.Target target,
                             String label, List<float[]> sample, Long id, PciCatalog.BuildParams tried, PciCatalog.BuildParams priorBuild) {
        Leaf leaf = subject.leaf();
        String name = r.name();
        PciCatalog.BuildParams back = priorBuild != null ? priorBuild : PciRedRemedy.LEGACY_BUILD;
        String reason = PciRedRemedy.rolledBackReason(tried);
        log.warn("event=pci_red_remedy_rollback index={} leaf={} collection={} tried_m={} tried_ef_construction={} m={} "
            + "ef_construction={} detail=\"the planner does not use the rebuilt index; restoring the earlier parameters\"", name,
            PciReconciler.leafId(leaf), r.collection(), tried.m(), tried.efConstruction(), back.m(), back.efConstruction());
        state.running(name);
        DdlOutcome outcome;
        try {
            outcome = rebuilder.rebuild(pass, leaf, subject.index(), back);
        } finally {
            state.running(null);
        }
        if (outcome != DdlOutcome.DONE) {
            log.warn("event=pci_red_remedy_rollback_failed index={} leaf={} outcome={} detail=\"the index stands at m={} "
                + "ef_construction={}, which the planner does not use\"", name, PciReconciler.leafId(leaf), outcome, tried.m(),
                tried.efConstruction());
            state.redAttempted(name, clock.instant());   // a rollback that cannot run is tried again a day on, not every pass
            return new Rebuilt(false, null, PciRedRemedy.ROLLBACK_FAILED + outcome.name().toLowerCase(java.util.Locale.ROOT));
        }
        marks.noteBuild(leaf, name, priorBuild, PciRedRemedy.priorFor(priorBuild));
        state.finished(name, PciReconcilePlanner.Trigger.RED_CANARY, clock.instant(), true);
        if (!writeAnchor(pass, leaf, subject.dimension(), new Build(name, canaryCollection(r, id, label), id))) {
            state.anchorOwed(name, leaf, subject.dimension(), canaryCollection(r, id, label), id);
        }
        if (target == null) {
            // a null target (see retryRollback): a name index after the latch, or an id index before it. The numbers are back, the canary cannot measure
            // the index in either case, so nothing says it is cured or red
            return new Rebuilt(false, null, PciRedRemedy.ROLLED_BACK + "_unmeasured m=" + back.m() + " ef_construction=" + back.efConstruction());
        }
        PciCanary.Result restored = canary.remeasure(target, sample);
        if (restored.state() == PciCanary.State.GREEN) {
            // The earlier parameters read green on a fresh graph (an index someone built below the build's own numbers): cured, not held.
            log.info("event=pci_red_remedied remedy=rebuild_rolled_back index={} leaf={} collection={} m={} ef_construction={} "
                + "mean_recall={} min_recall={}", name, PciReconciler.leafId(leaf), r.collection(), back.m(), back.efConstruction(),
                restored.meanRecall(), restored.minRecall());
            return new Rebuilt(true, restored, null);
        }
        return new Rebuilt(false, restored.state() == PciCanary.State.RED ? restored : null, reason);
    }
}
