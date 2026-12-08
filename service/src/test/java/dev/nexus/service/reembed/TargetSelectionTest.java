// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (c) 2026 Hal Hildebrand. All rights reserved.
package dev.nexus.service.reembed;

import static org.assertj.core.api.Assertions.assertThat;

import dev.nexus.service.db.ReembedJobRepository.Job;
import dev.nexus.service.reembed.TargetSelection.Absent;
import dev.nexus.service.reembed.TargetSelection.CollectionRow;
import dev.nexus.service.reembed.TargetSelection.Decision;
import dev.nexus.service.reembed.TargetSelection.Live;
import dev.nexus.service.reembed.TargetSelection.LockHolder;
import dev.nexus.service.reembed.TargetSelection.Refuse;
import dev.nexus.service.reembed.TargetSelection.Register;
import dev.nexus.service.reembed.TargetSelection.Revive;
import dev.nexus.service.reembed.TargetSelection.Superseded;
import dev.nexus.service.reembed.TargetSelection.UseLive;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

class TargetSelectionTest {

    private static final String CT = "docs";
    private static final String OWNER = "1-7";
    private static final String MODEL = "bge-base-en-v15-768";
    private static final String SOURCE = "docs__1-7__voyage-context-3__v1";

    /** For a row built without an id: {@code decide} judges it by its successor text and never asks. */
    private static final TargetSelection.Successors NO_LOOKUP = id -> {
        throw new AssertionError("a row with no id is judged by its text, not by a lookup of " + id);
    };

    private static CollectionRow row(String name, String version) {
        return new CollectionRow(name, CT, OWNER, MODEL, version, "", "live");
    }

    private static CollectionRow superseded(String name, String version, String by) {
        return new CollectionRow(name, CT, OWNER, MODEL, version, by, "live");
    }

    private static TargetSelection.Result select(CollectionRow... rows) {
        return TargetSelection.select(List.of(rows), CT, OWNER, MODEL);
    }

    // ---- selection: which rows are candidates ----

    @Test
    void noRowsIsAbsent() {
        assertThat(select()).isEqualTo(new Absent());
    }

    @Test
    void aRowOfAnotherOwnerModelOrContentTypeIsNotACandidate() {
        var otherOwner = new CollectionRow("a", CT, "1-8", MODEL, "v1", "", "live");
        var otherModel = new CollectionRow("b", CT, OWNER, "voyage-context-3", "v1", "", "live");
        var otherType = new CollectionRow("c", "code", OWNER, MODEL, "v1", "", "live");
        assertThat(select(otherOwner, otherModel, otherType)).isEqualTo(new Absent());
    }

    @ParameterizedTest
    @ValueSource(strings = {"quarantine", "dormant", "disputed", ""})
    void aRowThatIsNotLiveIsNotACandidate(String lifecycle) {
        var r = new CollectionRow("a", CT, OWNER, MODEL, "v1", "", lifecycle);
        assertThat(select(r)).isEqualTo(new Absent());
    }

    /** RDR-229 P2.8 (engine 0.1.200): a pre-RDR-103 slug is a candidate, as it is for collectionForTuple. */
    @Test
    void aNonConformantNameIsACandidate() {
        var r = new CollectionRow("a", CT, OWNER, MODEL, "v1", "", "live");
        assertThat(select(r)).isEqualTo(new Live("a"));
    }

    @Test
    void aNonConformantNameTiesByTheSameOrderAsAnyOther() {
        var g = new CollectionRow("a-grand", CT, OWNER, MODEL, "v1", "", "live");
        assertThat(select(row("b-conformant", "v1"), g)).as("equal version: the lexically lower name").isEqualTo(new Live("a-grand"));
        var g2 = new CollectionRow("z-grand", CT, OWNER, MODEL, "v2", "", "live");
        assertThat(select(row("a-conformant", "v1"), g2)).as("version dominates").isEqualTo(new Live("z-grand"));
    }

    @Test
    void aSupersededRowWithNoOtherCandidateIsSuperseded() {
        assertThat(select(superseded("t", "v1", SOURCE))).isEqualTo(new Superseded("t", SOURCE));
    }

    @Test
    void aSupersededRowThatIsNotLiveStaysOutAndANonConformantOneDoesNot() {
        var q = new CollectionRow("q", CT, OWNER, MODEL, "v1", SOURCE, "quarantine");
        var g = new CollectionRow("g", CT, OWNER, MODEL, "v1", SOURCE, "live");
        assertThat(select(q)).as("a quarantine row stays out").isEqualTo(new Absent());
        assertThat(select(q, g)).as("a superseded non-conformant row is the Superseded candidate (RDR-229 P2.8)")
            .isEqualTo(new Superseded("g", SOURCE));
    }

    // ---- selection: which candidate wins ----

    @Test
    void aNonSupersededRowBeatsASupersededOneEvenAtALowerVersion() {
        assertThat(select(superseded("hi", "v9", SOURCE), row("lo", "v1"))).isEqualTo(new Live("lo"));
    }

    @Test
    void theHighestNumericVersionWinsNotTheLexicallyHighest() {
        // "v10" sorts below "v9" as text and above it as a number.
        assertThat(select(row("nine", "v9"), row("ten", "v10"), row("two", "v2"))).isEqualTo(new Live("ten"));
    }

    @Test
    void equalVersionsGoToTheLexicallyLowerName() {
        assertThat(select(row("b", "v2"), row("a", "v2"), row("c", "v2"))).isEqualTo(new Live("a"));
    }

    @Test
    void aHigherVersionBeatsALowerNameAtALowerVersion() {
        assertThat(select(row("a", "v1"), row("z", "v2"))).isEqualTo(new Live("z"));
    }

    @Test
    void anUnparseableVersionCountsAsZero() {
        assertThat(select(row("odd", "x"), row("blank", ""), row("v1row", "v1"))).isEqualTo(new Live("v1row"));
        assertThat(select(row("b", "x"), row("a", "v0"))).isEqualTo(new Live("a"));
        assertThat(TargetSelection.versionNumber(null)).isZero();
        assertThat(TargetSelection.versionNumber("v007")).isEqualTo(7);
        assertThat(TargetSelection.versionNumber("v99999999999999999999")).isEqualTo(Integer.MAX_VALUE);
    }

    @Test
    void amongSupersededRowsTheSameOrderApplies() {
        assertThat(select(superseded("old", "v1", SOURCE), superseded("newer", "v3", "other"),
            superseded("also3", "v3", SOURCE))).isEqualTo(new Superseded("also3", SOURCE));
    }

    @Test
    void theInputOrderDoesNotMatter() {
        var a = row("a", "v1");
        var b = row("b", "v3");
        var c = row("c", "v3");
        assertThat(select(a, b, c)).isEqualTo(select(c, b, a)).isEqualTo(new Live("b"));
    }

    @Test
    void aNullSupersededByMeansNotSuperseded() {
        var r = new CollectionRow("n", CT, OWNER, MODEL, "v1", null, "live");
        assertThat(select(r)).isEqualTo(new Live("n"));
    }

    @Test
    void aRowBuiltFromTheListRouteMapKeepsItsFields() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", "t");
        m.put("content_type", CT);
        m.put("owner_id", OWNER);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v4");
        m.put("superseded_by", "s");
        m.put("lifecycle_state", "live");
        m.put("display_name", "ignored");
        assertThat(CollectionRow.fromMap(m)).isEqualTo(superseded("t", "v4", "s"));
        m.put("legacy_grandfathered", Boolean.TRUE);   // an older engine's row: the key is ignored (RDR-229 P4.2)
        assertThat(CollectionRow.fromMap(m)).isEqualTo(superseded("t", "v4", "s"));
    }

    // ---- the tie at equal version: the first registered, then the name (nexus-p2m1x.4) ----

    private static CollectionRow rowAt(String name, String createdAt) {
        return new CollectionRow(name, CT, OWNER, MODEL, "v1", "", "live", createdAt, null);
    }

    @Test
    void atEqualVersionTheFirstRegisteredWinsNotTheLowerName() {
        var older = rowAt("z-older", "2026-01-01 00:00:00+00");
        var newer = rowAt("a-newer", "2026-02-01 00:00:00+00");
        assertThat(select(older, newer)).isEqualTo(select(newer, older)).isEqualTo(new Live("z-older"));
    }

    @Test
    void stampsAreComparedAsInstantsNotAsText() {
        // "a" sorts lower as text, but 08:00-02 is 10:00 UTC, later than "b"'s 09:00 UTC, so "b" was
        // registered first and wins. The fraction and the half-hour offset are the other Postgres shapes.
        assertThat(select(rowAt("a", "2026-01-01 08:00:00-02"), rowAt("b", "2026-01-01 09:00:00+00")))
            .isEqualTo(new Live("b"));
        assertThat(select(rowAt("a", "2026-01-01 00:00:00.5+00"), rowAt("b", "2026-01-01 00:00:00+00")))
            .isEqualTo(new Live("b"));
        assertThat(select(rowAt("a", "2026-01-01 05:30:00+05:30"), rowAt("b", "2026-01-01 00:00:01+00")))
            .isEqualTo(new Live("a"));
    }

    @Test
    void equalOrBlankStampsFallToTheName() {
        assertThat(select(rowAt("b", "2026-01-01 00:00:00+00"), rowAt("a", "2026-01-01 00:00:00+00")))
            .isEqualTo(new Live("a"));
        assertThat(select(rowAt("b", ""), rowAt("a", ""))).isEqualTo(new Live("a"));
    }

    /**
     * A blank stamp, one that does not parse and Postgres's {@code infinity} sort AFTER a real stamp, so the
     * real row wins whatever the names; if {@code registeredAt} mapped them to {@code Instant.MIN} or
     * {@code EPOCH} the odd row ("a", the lower name) would win in either input order.
     */
    @ParameterizedTest
    @ValueSource(strings = {"", "garbage", "infinity"})
    void aBlankOrUnparseableStampSortsAfterARealOne(String odd) {
        var real = rowAt("z", "2026-01-01 00:00:00+00");
        var strange = rowAt("a", odd);
        assertThat(select(real, strange)).isEqualTo(select(strange, real)).isEqualTo(new Live("z"));
    }

    @Test
    void aHigherVersionStillBeatsAnOlderRow() {
        var newerV2 = new CollectionRow("n", CT, OWNER, MODEL, "v2", "", "live", "2026-05-01 00:00:00+00", null);
        assertThat(select(rowAt("o", "2026-01-01 00:00:00+00"), newerV2)).isEqualTo(new Live("n"));
    }

    @Test
    void theListRouteMapCarriesItsCreatedAt() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", "t");
        m.put("content_type", CT);
        m.put("owner_id", OWNER);
        m.put("embedding_model", MODEL);
        m.put("model_version", "v1");
        m.put("lifecycle_state", "live");
        m.put("created_at", "2026-01-01 00:00:00+00");
        assertThat(CollectionRow.fromMap(m).createdAt()).isEqualTo("2026-01-01 00:00:00+00");
    }

    // ---- decision ----

    @Test
    void absentIsRegistered() {
        assertThat(TargetSelection.decide(new Absent(), SOURCE, null, NO_LOOKUP)).isEqualTo(new Register());
    }

    @Test
    void aLiveTargetIsUsed() {
        assertThat(TargetSelection.decide(new Live("t"), SOURCE, null, NO_LOOKUP)).isEqualTo(new UseLive("t"));
    }

    @Test
    void aLiveTargetThatAnotherLockStateJobHasAsItsSourceIsRefusedNamingTheJob() {
        var holder = new LockHolder(UUID.randomUUID(), "running");
        Decision d = TargetSelection.decide(new Live("t"), SOURCE, holder, NO_LOOKUP);
        assertThat(d).isInstanceOf(Refuse.class);
        assertThat(((Refuse) d).reason()).contains(holder.jobId().toString()).contains("running").contains("t");
    }

    @Test
    void aSupersededTargetNamingTheSourceIsRevived() {
        Decision d = TargetSelection.decide(new Superseded("t", SOURCE), SOURCE, null, NO_LOOKUP);
        assertThat(d).isEqualTo(new Revive("t"));
    }

    @Test
    void aSupersededTargetNamingAnotherSuccessorIsRefusedNamingBoth() {
        Decision d = TargetSelection.decide(new Superseded("t", "docs__1-7__other__v1"), SOURCE, null, NO_LOOKUP);
        assertThat(d).isInstanceOf(Refuse.class);
        assertThat(((Refuse) d).reason()).contains("t").contains("docs__1-7__other__v1").contains(SOURCE);
    }

    @Test
    void aSupersededTargetNamingAnotherSuccessorIsRefusedEvenWithNoLockHolder() {
        // The successor mismatch is the more basic refusal; a holder does not turn it into a revive or change it.
        var holder = new LockHolder(UUID.randomUUID(), "failed");
        Decision d = TargetSelection.decide(new Superseded("t", "elsewhere"), SOURCE, holder, NO_LOOKUP);
        assertThat(((Refuse) d).reason()).contains("elsewhere");
    }

    @ParameterizedTest
    @CsvSource({"planned", "running", "paused", "cutover", "failed"})
    void aLockStateJobWithTheTargetAsItsSourceBlocksTheRevive(String holderState) {
        var holder = new LockHolder(UUID.randomUUID(), holderState);
        Decision d = TargetSelection.decide(new Superseded("t", SOURCE), SOURCE, holder, NO_LOOKUP);
        assertThat(d).isInstanceOf(Refuse.class);
        assertThat(((Refuse) d).reason()).contains(holder.jobId().toString()).contains(holderState).contains("t");
    }

    // ---- R7: a retired row with no live successor names none ----

    @Test
    void aSupersededTargetWithNoLiveSuccessorIsRefusedAsRetired_neverNamingItsOwnDeadLabelAsASuccessor() {
        // the stored text of a tombstone whose successor was deleted is a label nothing bears
        Decision d = TargetSelection.decide(new Superseded("t", "docs__dead__successor__v1", 7L), SOURCE, null,
            id -> java.util.Optional.empty());
        assertThat(d).isInstanceOf(Refuse.class);
        assertThat(((Refuse) d).reason()).contains("collection t was retired and has no successor")
            .doesNotContain("docs__dead__successor__v1").doesNotContain("superseded by");
    }

    @Test
    void aRetiredTargetWithNoSuccessorIsRefusedEvenWhenItsTextNamesTheSource() {
        // the text can name any label (a deleted successor's, then registered again as this job's source): only the id's walk counts
        Decision d = TargetSelection.decide(new Superseded("t", SOURCE, 7L), SOURCE, null, id -> java.util.Optional.empty());
        assertThat(d).isInstanceOf(Refuse.class);
        assertThat(((Refuse) d).reason()).contains("collection t was retired and has no successor");
    }

    @Test
    void aSupersededTargetWithALiveSuccessorNamesItByItsCurrentLabel_notByTheStoredText() {
        Decision d = TargetSelection.decide(new Superseded("t", "stale-text", 7L), SOURCE, null,
            id -> id == 7L ? java.util.Optional.of("docs__1-7__renamed__v1") : java.util.Optional.empty());
        assertThat(((Refuse) d).reason()).contains("docs__1-7__renamed__v1").contains(SOURCE).doesNotContain("stale-text");
    }

    @Test
    void aSupersededTargetWhoseLiveSuccessorIsTheSourceIsRevivedByTheIdsWalk() {
        assertThat(TargetSelection.decide(new Superseded("t", "stale-text", 7L), SOURCE, null, id -> java.util.Optional.of(SOURCE)))
            .isEqualTo(new Revive("t"));
    }

    @Test
    void selectKeepsTheSupersededRowsId_soDecideCanFollowIt() {
        var tombstone = new CollectionRow("t", CT, OWNER, MODEL, "v1", "dead", "live", "", 7L);
        assertThat(select(tombstone)).isEqualTo(new Superseded("t", "dead", 7L));
    }

    // ---- ruling 2 as narrowed: an earlier done or aborted job is marked revived; a failed one holds the lock ----

    @ParameterizedTest
    @ValueSource(strings = {"done", "aborted"})
    void theEarlierJobIsMarkedRevivedWhenDoneOrAborted(String earlierState) {
        assertThat(Revive.markEarlierJob(earlierState)).isTrue();
    }

    @ParameterizedTest
    @ValueSource(strings = {"failed", "planned", "running", "paused", "cutover", "done_with_skips", "", "bogus"})
    void anyOtherEarlierJobStateIsNotMarked(String earlierState) {
        // failed and the other lock states hold the lock, so the start refuses before marking; done_with_skips
        // never superseded its source.
        assertThat(Revive.markEarlierJob(earlierState)).isFalse();
    }

    @Test
    void theEarlierDoneJobRevivesButAFailedOneHoldsTheLockAndRefuses() {
        // done: kept_by_flag or kept_tombstoned left the target superseded by this source and holds no lock.
        assertThat(TargetSelection.decide(new Superseded("t", SOURCE), SOURCE, null, NO_LOOKUP)).isEqualTo(new Revive("t"));
        // aborted in cutover after the supersede: also no lock, same decision.
        assertThat(TargetSelection.decide(new Superseded("t", SOURCE), SOURCE, null, NO_LOOKUP)).isEqualTo(new Revive("t"));
        // failed (parity_mismatch) after the supersede: the failed job keeps the source's lock, so the revive
        // is refused naming it until it is aborted; once aborted the lock is gone and the revive proceeds.
        var failed = new LockHolder(UUID.randomUUID(), "failed");
        assertThat(TargetSelection.decide(new Superseded("t", SOURCE), SOURCE, failed, NO_LOOKUP)).isInstanceOf(Refuse.class);
        assertThat(TargetSelection.decide(new Superseded("t", SOURCE), SOURCE, null, NO_LOOKUP)).isEqualTo(new Revive("t"));
    }

    // ---- nexus-p2m1x.28: two sources on one tuple must not meet in one target ----

    private static CollectionRow sourceRow(String name, String version) {
        return new CollectionRow(name, CT, OWNER, "voyage-context-3", version, "", "live");
    }

    @Test
    void aSourceAloneOnItsTupleHasNoMates() {
        assertThat(TargetSelection.tupleMates(List.of(sourceRow(SOURCE, "v1")), SOURCE, CT, OWNER,
            "voyage-context-3")).isEmpty();
    }

    @Test
    void anotherLiveRowOnTheSourcesTupleIsAMate_butASupersededQuarantinedOrForeignRowIsNot() {
        var mate = sourceRow("docs__wow-addon-dev__voyage-context-3__v1", "");
        var superseded = new CollectionRow("docs__old__voyage-context-3__v1", CT, OWNER, "voyage-context-3", "v1", SOURCE, "live");
        var quarantined = new CollectionRow("docs__q__voyage-context-3__v1", CT, OWNER, "voyage-context-3", "v1", "", "quarantine");
        var otherOwner = new CollectionRow("docs__o__voyage-context-3__v1", CT, "1-8", "voyage-context-3", "v1", "", "live");
        var otherModel = new CollectionRow("docs__m__bge__v1", CT, OWNER, MODEL, "v1", "", "live");
        // The one held predicate (not superseded, not quarantine): a dormant holder is a mate too.
        var dormant = new CollectionRow("docs__d__voyage-context-3__v1", CT, OWNER, "voyage-context-3", "v1", "", "dormant");
        assertThat(TargetSelection.tupleMates(
            List.of(sourceRow(SOURCE, "v1"), mate, superseded, quarantined, otherOwner, otherModel, dormant), SOURCE,
            CT, OWNER, "voyage-context-3")).containsExactly(dormant.name(), mate.name());
    }

    private static final String VC3 = "voyage-context-3";
    private static final String TARGET = "docs__1-7__bge-base-en-v15-768__v1";

    /**
     * A job of the log: {@code source} moved {@code moved} documents into {@link #TARGET}, out of a source whose model the job row recorded
     * as {@code sourceModel} ({@code reembed_jobs.source_embedding_model}, RDR-229 P4.3; null for a row no backfill could fill).
     */
    private static Job job(String source, long moved, String sourceModel) {
        return new Job(UUID.randomUUID(), source, TARGET, "done", "deleted", "", 1, null, moved, 0, 0, 0, 0, null,
            false, false, null, null, null, null, null, null, null, false, false, sourceModel);
    }

    /** The job of a source whose model the log recorded as {@link #VC3}. */
    private static Job job(String source, long moved) {
        return job(source, moved, VC3);
    }

    private static CollectionRow rowOf(String name, String owner, String model) {
        return new CollectionRow(name, CT, owner, model, "v1", "", "live");
    }

    private static Job foreign(List<Job> jobs, List<CollectionRow> rows) {
        return TargetSelection.foreignOrigin(jobs, rows, TARGET, SOURCE, VC3);
    }

    @Test
    void aForeignJobWhoseSourceHasTheSameTupleIsTheOrigin_evenWhenItsRowIsSuperseded() {
        Job moved = job("docs__wow-addon-dev__voyage-context-3__v1", 3);
        var rows = List.of(new CollectionRow(moved.sourceCollection(), CT, OWNER, VC3, "v1", TARGET, "live"));
        assertThat(foreign(List.of(moved), rows)).isSameAs(moved);
    }

    @Test
    void aSiblingOnAnotherModelIsNotATwin_whetherItsRowIsThereOrGone() {
        Job moved = job("docs__1-7__bge-base-en-v15-768__v1", 3, "bge-base-en-v15-768");
        assertThat(foreign(List.of(moved), List.of(rowOf(moved.sourceCollection(), OWNER, "bge-base-en-v15-768"))))
            .as("row present").isNull();
        assertThat(foreign(List.of(moved), List.of())).as("row gone: the model the job row recorded").isNull();
    }

    /** RDR-229 P4.3 (Sam, 2026-12-05): the model of a job's source is the job row's own column, never the source's name. */
    @Test
    void aTwinWhoseRowIsGoneIsReadByTheModelTheJobRecorded_notByItsName() {
        assertThat(foreign(List.of(job("docs__wow-addon-dev__voyage-context-3__v1", 3, VC3)), List.of())).isNotNull();
        // the name says voyage, the job recorded bge: the record wins, so this is no twin
        assertThat(foreign(List.of(job("docs__wow-addon-dev__voyage-context-3__v1", 3, "bge-base-en-v15-768")), List.of()))
            .as("the column, not the name's model token").isNull();
        // the name says this source's model, the job recorded nothing: unknown counts, the name is not read
        assertThat(foreign(List.of(job("docs__wow-addon-dev__bge-base-en-v15-768__v1", 3, null)), List.of()))
            .as("an unrecorded model is unknown, and unknown refuses; the name is not consulted").isNotNull();
        assertThat(foreign(List.of(job("docs__legacy", 3, null)), List.of())).as("model unknown: refuse, never merge")
            .isNotNull();
    }

    /** A job the backfill could not fill but whose source row is still there is read by that row, as before the column. */
    @Test
    void aJobWithNoRecordedModelIsReadByItsSourceRowWhileThereIsOne() {
        Job unrecorded = job("docs__1-7__bge-base-en-v15-768__v1", 3, null);
        assertThat(foreign(List.of(unrecorded), List.of(rowOf(unrecorded.sourceCollection(), OWNER, "bge-base-en-v15-768"))))
            .as("the row says bge: another model, no twin").isNull();
        assertThat(foreign(List.of(unrecorded), List.of(rowOf(unrecorded.sourceCollection(), OWNER, VC3))))
            .as("the row says this source's model: a twin").isSameAs(unrecorded);
    }

    @Test
    void aForeignSourceReOwnedSinceItsJobStillCounts_itsDocumentsAreInTheTarget() {
        Job moved = job("docs__wow-addon-dev__voyage-context-3__v1", 3);
        assertThat(foreign(List.of(moved), List.of(rowOf(moved.sourceCollection(), "1-9", VC3)))).isSameAs(moved);
        assertThat(foreign(List.of(moved), List.of(new CollectionRow(moved.sourceCollection(), "code", "1-9", VC3,
            "v1", "", "live")))).as("nor does its content type matter: only the model").isSameAs(moved);
    }

    @Test
    void aJobThatMovedNoDocumentIsNotAnOrigin_andNeitherIsOneIntoAnotherTargetOrFromThisSource() {
        assertThat(foreign(List.of(job("docs__wow-addon-dev__voyage-context-3__v1", 0)), List.of())).isNull();
        var other = new Job(UUID.randomUUID(), "docs__wow-addon-dev__voyage-context-3__v1", "docs__elsewhere__v1",
            "done", "deleted", "", 1, null, 3, 0, 0, 0, 0, null, false, false, null, null, null, null, null, null, null, false,
            false, VC3);
        assertThat(foreign(List.of(other), List.of())).isNull();
        assertThat(foreign(List.of(job(SOURCE, 3)), List.of())).isNull();
    }

    @Test
    void aV2OfAMovedSourceIsRefused_aDeliberateConservativeRefusal() {
        Job moved = job("docs__1-7__voyage-context-3__v1", 3);
        // The v1 row is gone and the job recorded this source's model; the log is keyed by name, so v2 is another source.
        assertThat(TargetSelection.foreignOrigin(List.of(moved), List.of(), TARGET,
            "docs__1-7__voyage-context-3__v2", VC3)).isSameAs(moved);
    }

    @Test
    void theRefusalsNameBothCollections_sayWhy_andGiveTheOwnerIsSourceExit() {
        String shared = TargetSelection.sharedSourceTupleReason(SOURCE, List.of("docs__wow-addon-dev__x__v1"), CT,
            OWNER, VC3);
        assertThat(shared).contains(SOURCE).contains("docs__wow-addon-dev__x__v1").contains(OWNER)
            .contains("same owner").contains("client cannot change a collection's owner in place")
            .contains("engine data move").contains("rename that re-homes the collection")
            .contains("owner-is-source").contains("re-owned or superseded")
            .contains("rdr229_reown_skipped").contains(TargetSelection.REOWN_SKIPPED_QUERY);
        Job origin = job("docs__other__x__v1", 3);
        String foreign = TargetSelection.foreignOriginReason(SOURCE, TARGET, origin);
        assertThat(foreign).contains(SOURCE).contains(TARGET).contains("docs__other__x__v1")
            .contains("the job log shows").contains(origin.jobId().toString()).contains("3 document(s) moved")
            .contains("engine data move").contains("rename that re-homes the collection")
            .contains(SOURCE + " is re-owned, which gives it a different target tuple")
            .contains("re-owning docs__other__x__v1 does not take its documents out of the target")
            .contains("earlier version of " + SOURCE).doesNotContain("holds documents")
            .doesNotContain("superseded");
    }

    /**
     * 8.7.1: the other source of a foreign-origin 409 is shown by the label its job recorded, marked deleted, not by the "(deleted collection N)"
     * stand-in; the match itself still runs on the stand-in (a re-taken label must not read as the old source).
     */
    @Test
    void theForeignOriginReasonShowsTheRecordedLabel_andTheMatchStillRunsOnTheStandIn() {
        String standIn = "(deleted collection 77)";
        Job gone = new Job(UUID.randomUUID(), standIn, TARGET, "done", "deleted", "", 1, null, 3, 0, 0, 0, 0, null,
            false, false, null, null, null, null, null, 77L, 5L, true, false, VC3, "docs__other__x__v1");
        assertThat(foreign(List.of(gone), List.of())).as("matched on sourceCollection, as before").isSameAs(gone);
        String reason = TargetSelection.foreignOriginReason(SOURCE, TARGET, gone);
        assertThat(reason).contains("docs__other__x__v1 (deleted)").doesNotContain("deleted collection").doesNotContain(standIn)
            .contains("re-owning docs__other__x__v1 (deleted) does not take its documents out of the target");

        Job unrecorded = new Job(UUID.randomUUID(), standIn, TARGET, "done", "deleted", "", 1, null, 3, 0, 0, 0, 0, null,
            false, false, null, null, null, null, null, 77L, 5L, true, false, VC3, null);
        assertThat(TargetSelection.foreignOriginReason(SOURCE, TARGET, unrecorded)).as("no recorded label: the stand-in, as before").contains(standIn);
    }

    // ---- selection: the registry id breaks a tie at one version (RDR-229 P3.8) ----

    private static CollectionRow withId(String name, String version, String createdAt, Long id) {
        return new CollectionRow(name, CT, OWNER, MODEL, version, "", "live", createdAt, id);
    }

    @Test
    void atOneVersionTheLowestCollectionIdWinsWhateverTheAgeOrTheName() {
        var lowId = withId("z-late-low-id", "v1", "2026-03-01 00:00:00+00", 3L);
        var highId = withId("a-early-high-id", "v1", "2026-01-01 00:00:00+00", 9L);
        assertThat(select(highId, lowId)).isEqualTo(new Live("z-late-low-id"));
        assertThat(select(lowId, highId)).as("the order of the rows is not the order of the answer").isEqualTo(new Live("z-late-low-id"));
    }

    @Test
    void aHigherVersionStillBeatsALowerCollectionId() {
        assertThat(select(withId("v1-low-id", "v1", "", 1L), withId("v2-high-id", "v2", "", 50L)))
            .isEqualTo(new Live("v2-high-id"));
    }

    @Test
    void aRowWithNoIdSortsAfterEveryRowWithOneAndTiesAmongThemByAgeThenName() {
        var noId = withId("a-no-id", "v1", "2026-01-01 00:00:00+00", null);
        assertThat(select(noId, withId("z-has-id", "v1", "2026-09-01 00:00:00+00", 40L))).isEqualTo(new Live("z-has-id"));
        assertThat(select(withId("b-newer", "v1", "2026-02-01 00:00:00+00", null),
            withId("c-older", "v1", "2026-01-01 00:00:00+00", null))).as("no ids: age, as before").isEqualTo(new Live("c-older"));
        assertThat(select(withId("b", "v1", "", null), withId("a", "v1", "", null))).as("no ids, no age: name, as before")
            .isEqualTo(new Live("a"));
    }

    @Test
    void fromMapReadsTheCollectionIdTheCallerAdded() {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("name", "n");
        m.put("collection_id", 17L);
        assertThat(CollectionRow.fromMap(m).collectionId()).isEqualTo(17L);
        m.remove("collection_id");
        assertThat(CollectionRow.fromMap(m).collectionId()).isNull();
    }
}
