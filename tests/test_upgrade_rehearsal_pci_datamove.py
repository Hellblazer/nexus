# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade rehearsal's PCI restart check against builders a data move's completion ended (nexus-zzbtl).

On the 8.10.4 rehearsal the check failed on a build the restart did not kill: the boot kept it (``pci_builders_kept``)
and a stamp move's completion ended it later. The check read every termination as the restart's doing, named the boot, and
counted failure events of every index after the restart. These tests feed the check engine-log text. The fakes are
test_upgrade_rehearsal_pci.py's, and the cases test_upgrade_rehearsal_pci_keyed.py's.

A kill is tied to the in-flight index by time: the engine logs UTC, the watcher's sightings are mapped to that clock
(``WALL0`` is fake time 0), and a kill explains the index only if it falls after the index's last sighting under its old
pid and no later than the drop line (absent index) or the new pid's first sighting (rebuilt index). In every case here
A is seen under pid 11 until fake time 40 (last sighting 39.5)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_upgrade_rehearsal_pci import A, B, C, WALL0, FakeLog, ur
from tests.test_upgrade_rehearsal_pci_keyed import (
    ADOPT_A_LINE,
    D,
    STARTS_OK,
    TWO_ID,
    _java_literals,
    _keyed,
    _start,
)

REPO = Path(__file__).resolve().parent.parent
CHUNK_FAMILY = REPO / "service/src/main/java/dev/nexus/service/datamove/ChunkFamily.java"
PCI_BUILDERS = REPO / "service/src/main/java/dev/nexus/service/db/PciBuilders.java"
VERIFYING_FINISHER = REPO / "service/src/main/java/dev/nexus/service/datamove/VerifyingFinisher.java"

STAMP_CDC = "rdr229-stamp-catalog_document_chunks"
STAMP_CHUNKS = "rdr229-stamp-chunks"
IDNN = "rdr229-p41-idnn-topic_assignments"


def _ts(t: float) -> str:
    """The engine's log stamp for fake time ``t`` seconds (under ten minutes): UTC, comma milliseconds."""
    whole = int(t)
    return f"2026-12-17 22:{whole // 60:02d}:{whole % 60:02d},{int(round((t - whole) * 1000)):03d}"


def _kept(t: float = 10.8, count: int = 3) -> str:
    return f"{_ts(t)} INFO [main] d.n.s.v.PciReconciler - event=pci_builders_kept count={count} reason=only_run_always_pending"


def _kill(move: str, t: float, count: int = 3, reason: str = "data_move_on_complete") -> str:
    return f"{_ts(t)} INFO [main] d.n.s.d.VerifyingFinisher - event=pci_builders_terminated count={count} reason={reason} move={move}"


def _drop(index: str, t: float) -> str:
    return f"{_ts(t)} INFO [x] d.n.s.v.PciReconciler - event=pci_index_dropped leaf=l index={index} collection=c reason=failed_build"


# A is in flight at the restart and never adopted: its build was ended after the boot kept it. B and C are the id indexes.
KILLED_VALID = {A: None, B: 70.0, C: 100.0}
OLD_EXPLANATION = "ended by the boot"


def _killed(*log_lines: str, **kw):
    return _keyed(TWO_ID, KILLED_VALID, {B, C}, expected=2, log=FakeLog(list(log_lines)), **kw)


# A rebuilt under pid 99 after a kill at about 45 (last old sighting 39.5, first new sighting 50.0); both of its builds began before gate 2
REBUILT = [(A, 11, 10.0, 40.0), (A, 99, 50.0, 80.0), (B, 12, 80.0, 110.0), (C, 13, 110.0, 140.0)]
REBUILT_VALID = {A: 80.0, B: 110.0, C: 140.0}
REBUILT_STARTS = list(STARTS_OK) + [STARTS_OK[0]]


def _rebuilt(*log_lines: str):
    return _keyed(REBUILT, REBUILT_VALID, {B, C}, expected=2, before=REBUILT_STARTS, log=FakeLog(list(log_lines)))


# --- what is read from the log ------------------------------------------------------------------------------


def test_the_parser_reads_only_data_move_terminations_that_ended_a_builder_and_stamps_them() -> None:
    lines = [
        _kill(STAMP_CDC, 40.25, 2),
        _kill("rdr229-stamp-topics", 41.0, 0),  # ended nothing
        _kill(STAMP_CHUNKS, 42.0, 1, reason="schema_changesets_pending"),  # not a data move's
        "x event=pci_builders_terminated count=3 reason=data_move_on_complete",  # no move
        _kept(),
    ]
    kills = ur.data_move_terminations(lines)
    assert [(k.move, k.count) for k in kills] == [(STAMP_CDC, 2)]
    assert kills[0].ts == WALL0 + 40.25
    assert ur.data_move_terminations(["x event=pci_builders_terminated count=1 reason=data_move_on_complete move=m"])[0].ts is None


def test_the_kept_line_counts_only_when_it_kept_a_builder() -> None:
    assert ur.builders_kept([_kept(count=3)])
    assert not ur.builders_kept([_kept(count=0)])
    assert not ur.builders_kept(["x event=pci_builders_kept reason=only_run_always_pending n=1"]), "no count parsed: not kept"
    assert not ur.builders_kept([])


def test_the_no_conflict_labels_are_exact_and_the_legit_ones_are_the_chunks_stamp_and_its_reruns() -> None:
    def kill(label: str):
        return ur.DataMoveKill(label, 1, "l", None)

    for label in sorted(ur.NO_CONFLICT_MOVES):
        assert kill(label).no_conflict and not kill(label).legit
        # a re-run of one of them registers after gate 2 and ends builders: no longer a "ends none" move
        assert not kill(label + "-rerun-1").no_conflict and not kill(label + "-rerun-1").legit
    assert len(ur.NO_CONFLICT_MOVES) == 7 and IDNN in ur.NO_CONFLICT_MOVES
    for label in (STAMP_CHUNKS, STAMP_CHUNKS + "-rerun-1", STAMP_CHUNKS + "-rerun-12"):
        assert kill(label).legit and not kill(label).no_conflict
    for label in (STAMP_CHUNKS + "-rerun-", STAMP_CHUNKS + "-rerun-x", STAMP_CHUNKS + "-rerun-1-rerun-1", "x-" + STAMP_CHUNKS, "rdr229-stamp-topics"):
        assert not kill(label).legit, label


# --- an in-flight index ended by a move that locks no leaf ---------------------------------------------------


def test_an_in_flight_index_ended_by_a_move_that_locks_no_leaf_names_that_move_not_the_boot() -> None:
    rep, _ = _killed(_kept(), _kill(STAMP_CDC, 40.2), _drop(A, 41.0))
    assert not rep.passed
    text = " | ".join(rep.findings)
    assert STAMP_CDC in text and "data_move_on_complete" in text, rep.findings
    assert OLD_EXPLANATION not in text, "the boot kept this build; a stamp move ended it"
    assert any(A in w and STAMP_CDC in w for w in rep.findings), rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["no_conflict_move"] == {A: [STAMP_CDC]}
    json.dumps(rep.evidence)


def test_a_p41_id_not_null_move_that_ended_a_build_is_a_finding_too() -> None:
    rep, _ = _killed(_kept(), _kill(IDNN, 40.2), _drop(A, 41.0))
    assert not rep.passed
    assert any(IDNN in w and A in w for w in rep.findings), rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["no_conflict_move"] == {A: [IDNN]}


def test_a_rerun_of_a_no_conflict_move_is_an_ordinary_chunk_family_move_and_is_not_excused_by_name() -> None:
    # it registers after gate 2 and ends builders by the engine's rule; the check does not call it legitimate, so the old
    # finding stands (nothing in the rule lists it)
    rep, _ = _killed(_kept(), _kill("rdr229-stamp-topic_assignments-rerun-2", 40.2), _drop(A, 41.0))
    assert not rep.passed
    assert any(OLD_EXPLANATION in w for w in rep.findings), rep.findings
    assert not any("must end none" in w for w in rep.findings), "it is not one of the moves that must end none"


# --- a kill by a move that reaches the leaves ----------------------------------------------------------------


def test_a_kill_by_the_chunks_stamp_after_the_last_sighting_and_before_the_drop_is_not_held_against_the_build() -> None:
    rep, _ = _killed(_kept(), _kill(STAMP_CHUNKS, 40.2, 1), _drop(A, 41.0))
    assert rep.passed, rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["reaches_the_leaves"] == {A: [STAMP_CHUNKS]}
    assert rep.evidence["log"]["data_move_terminations"] == [_kill(STAMP_CHUNKS, 40.2, 1).strip()]
    json.dumps(rep.evidence)


def test_a_rerun_of_the_chunks_stamp_is_the_same_legitimate_kill() -> None:
    rep, _ = _killed(_kept(), _kill(STAMP_CHUNKS + "-rerun-1", 40.2, 1), _drop(A, 41.0))
    assert rep.passed, rep.findings


def test_the_exemption_is_the_tied_kill_not_the_absence() -> None:
    # every one of these leaves the old unexplained-kill finding in place
    cases = {
        "no kill at all": [_kept(), _drop(A, 41.0)],
        "the boot kept nothing (count=0)": [_kept(count=0), _kill(STAMP_CHUNKS, 40.2, 1), _drop(A, 41.0)],
        "no kept line": [_kill(STAMP_CHUNKS, 40.2, 1), _drop(A, 41.0)],
        "a count of 0 ended nothing": [_kept(), _kill(STAMP_CHUNKS, 40.2, 0), _drop(A, 41.0)],
        "the kill came before the build ended (before its last sighting)": [_kept(), _kill(STAMP_CHUNKS, 5.0, 1), _drop(A, 41.0)],
        "the only drop line is long before the kill": [_kept(), _kill(STAMP_CHUNKS, 40.5, 1), _drop(A, 38.0)],
        "a kill by a label nothing lists": [_kept(), _kill("rdr229-stamp-topics", 40.2, 1), _drop(A, 41.0)],
        "a kill with no timestamp": [_kept(), "x event=pci_builders_terminated count=1 reason=data_move_on_complete move=" + STAMP_CHUNKS, _drop(A, 41.0)],
    }
    for why, lines in cases.items():
        rep, _ = _killed(*lines)
        assert not rep.passed, why
        assert any(OLD_EXPLANATION in w for w in rep.findings), (why, rep.findings)


def test_an_index_absent_after_a_legitimate_kill_needs_the_engines_own_failed_build_drop() -> None:
    rep, _ = _killed(_kept(), _kill(STAMP_CHUNKS, 40.2, 1))
    assert not rep.passed
    assert any(A in w and "absent from pg_index" in w for w in rep.findings), rep.findings


def test_a_legitimately_killed_build_left_invalid_at_the_end_is_still_a_finding() -> None:
    rep, _ = _keyed(
        TWO_ID,
        {A: 1e9, B: 70.0, C: 100.0},
        {B, C},
        expected=2,
        end=60.0,
        log=FakeLog([_kept(), _kill(STAMP_CHUNKS, 40.2, 1)]),
    )
    assert not rep.passed
    assert any("invalid:" in w and A in w for w in rep.findings), rep.findings


# --- a kill, then a rebuild ------------------------------------------------------------------------------------


def test_a_chunks_stamp_kill_followed_by_a_rebuild_under_a_new_pid_passes_and_the_report_names_the_move() -> None:
    rep, _ = _rebuilt(_kept(), _kill(STAMP_CHUNKS, 40.2, 1))
    assert rep.passed, rep.findings
    assert rep.evidence["builders"][A] == [11, 99]
    ended = rep.evidence["in_flight_ended_by_data_move"]
    assert ended["reaches_the_leaves"] == {A: [STAMP_CHUNKS]}
    assert ended["rebuilt_after"] == {A: [99]}
    out = "\n".join(ur.format_pci(rep.evidence))
    assert f"{A} ended by {STAMP_CHUNKS}, then rebuilt" in out, out
    json.dumps(rep.evidence)


def test_a_rebuild_after_anything_but_a_tied_legitimate_kill_is_still_the_restart_killed_it_finding() -> None:
    cases = {
        "no kill": [_kept()],
        "the kill came after the new pid was already building": [_kept(), _kill(STAMP_CHUNKS, 60.0, 1)],
        "the kill came before the old pid's last sighting": [_kept(), _kill(STAMP_CHUNKS, 20.0, 1)],
        "a label nothing lists": [_kept(), _kill("rdr229-stamp-topics", 40.2, 1)],
        "the boot kept nothing": [_kept(count=0), _kill(STAMP_CHUNKS, 40.2, 1)],
    }
    for why, lines in cases.items():
        rep, _ = _rebuilt(*lines)
        assert not rep.passed, why
        assert any("the restart killed the build and it was rebuilt" in w for w in rep.findings), (why, rep.findings)


def test_a_no_conflict_move_that_ended_the_build_before_a_rebuild_is_a_finding() -> None:
    rep, _ = _rebuilt(_kept(), _kill(STAMP_CDC, 40.2, 1))
    assert not rep.passed
    assert any(STAMP_CDC in w and A in w for w in rep.findings), rep.findings


# --- the tie is to the death: the critic's probes, the window and the count ----------------------------------------


def _name_start(index: str) -> str:
    return _start(index, False)


# A and D both in flight at the restart. A's build ended at 12 (the boot), D's at 40 (stamp-chunks)
TWO_IN_FLIGHT = [(A, 11, 10.0, 12.0), (D, 14, 10.0, 40.0), (B, 12, 40.0, 70.0), (C, 13, 70.0, 100.0)]
TWO_VALID = {A: None, D: None, B: 70.0, C: 100.0}


def _two(*log_lines: str, builds=TWO_IN_FLIGHT, valid=TWO_VALID):
    return _keyed(builds, valid, {B, C}, expected=2, before=list(STARTS_OK) + [_name_start(D)], log=FakeLog(list(log_lines)))


def test_b1_an_unrelated_kill_does_not_excuse_a_build_the_boot_ended_earlier() -> None:
    # A died at 12 (not by a data move); stamp-chunks ended D (count=1) at 40.2; A's drop is logged at 41.5
    rep, _ = _two(_kept(10.8, 1), _kill(STAMP_CHUNKS, 40.2, 1), _drop(D, 41.0), _drop(A, 41.5))
    assert not rep.passed
    assert any(A in w and OLD_EXPLANATION in w for w in rep.findings), rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["reaches_the_leaves"] == {D: [STAMP_CHUNKS]}
    # the control: with no kill the same log is the old finding for both
    rep, _ = _two(_kept(10.8, 1), _drop(D, 41.0), _drop(A, 41.5))
    assert any(A in w and OLD_EXPLANATION in w for w in rep.findings) and any(D in w and OLD_EXPLANATION in w for w in rep.findings)


def test_b2_a_build_still_present_under_its_pid_is_never_excused_by_a_kill() -> None:
    for at in (40.2, 41.0, 60.0):   # any time at all
        rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=FakeLog([_kept(10.8, 1), _kill(STAMP_CHUNKS, at, 1)]))
        assert not rep.passed, at
        assert any(A in w and OLD_EXPLANATION in w for w in rep.findings), (at, rep.findings)
        assert rep.evidence["in_flight_ended_by_data_move"]["reaches_the_leaves"] == {}, at


def test_b3_an_unrelated_kill_does_not_excuse_the_restarts_own_kill_and_rebuild() -> None:
    # A: pid 11 ended at 12 (the restart), rebuilt as pid 99 from 50. D: ended by stamp-chunks at 45 (count=1)
    builds = [(A, 11, 10.0, 12.0), (D, 14, 10.0, 45.0), (A, 99, 50.0, 80.0), (B, 12, 80.0, 110.0), (C, 13, 110.0, 140.0)]
    valid = {A: 80.0, D: None, B: 110.0, C: 140.0}
    rep, _ = _two(_kept(10.8, 1), _kill(STAMP_CHUNKS, 45.0, 1), _drop(D, 46.0), builds=builds, valid=valid)
    assert not rep.passed
    assert any("the restart killed the build and it was rebuilt" in w and A in w for w in rep.findings), rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["reaches_the_leaves"] == {D: [STAMP_CHUNKS]}
    assert rep.evidence["in_flight_ended_by_data_move"]["rebuilt_after"] == {}


def test_a_late_kill_stays_a_finding() -> None:
    # 120 s after A's last sighting, with the engine's drop after it: A vanished from the view long before
    rep, _ = _killed(_kept(), _kill(STAMP_CHUNKS, 159.5, 1), _drop(A, 160.0))
    assert not rep.passed
    assert any(OLD_EXPLANATION in w for w in rep.findings), rep.findings


def test_the_tie_window_is_pinned_at_both_ends() -> None:
    last = 39.5   # A's last sighting under pid 11 in every case here
    tol, upper = ur.PCI_KILL_TIE_TOLERANCE_S, ur.PCI_KILL_AFTER_LAST_SIGHTING_S
    assert tol == 1.0 and upper == 2 * ur.PCI_POLL_S + tol

    def run(delta: float):
        rep, _ = _killed(_kept(), _kill(STAMP_CHUNKS, last + delta, 1), _drop(A, 60.0))
        return rep.passed

    assert run(-0.3), "0.3 s before the last sighting ties (the stamp is taken after the query returns)"
    assert not run(-1.5), "1.5 s before the last sighting does not"
    assert run(0.7) and run(1.9), "within poll*2 + tolerance after the last sighting"
    assert not run(2.1), "just beyond the upper bound"
    assert not run(30.0)


def test_a_kill_excuses_at_most_its_count_nearest_first() -> None:
    # both A (last sighting 39.5) and D (last sighting 40.0) vanish around a count=1 kill at 40.2: only D, the nearer, is excused
    builds = [(A, 11, 10.0, 40.0), (D, 14, 10.0, 40.5), (B, 12, 40.5, 70.0), (C, 13, 70.0, 100.0)]
    rep, _ = _two(_kept(10.8, 1), _kill(STAMP_CHUNKS, 40.2, 1), _drop(A, 41.0), _drop(D, 41.0), builds=builds)
    assert not rep.passed
    assert rep.evidence["in_flight_ended_by_data_move"]["reaches_the_leaves"] == {D: [STAMP_CHUNKS]}
    assert any(A in w and OLD_EXPLANATION in w for w in rep.findings), rep.findings
    assert not any(D in w and OLD_EXPLANATION in w for w in rep.findings), rep.findings
    # a count of 2 excuses both
    rep, _ = _two(_kept(10.8, 2), _kill(STAMP_CHUNKS, 40.2, 2), _drop(A, 41.0), _drop(D, 41.0), builds=builds)
    assert rep.passed, rep.findings


def test_an_excuse_covers_that_one_death_only() -> None:
    # A rebuilt once under pid 99 (fine), then built again under pid 120: the second new pid is judged normally
    builds = [(A, 11, 10.0, 40.0), (A, 99, 50.0, 60.0), (A, 120, 60.0, 80.0), (B, 12, 80.0, 110.0), (C, 13, 110.0, 140.0)]
    rep, _ = _keyed(
        builds,
        REBUILT_VALID,
        {B, C},
        expected=2,
        before=list(STARTS_OK) + [STARTS_OK[0], STARTS_OK[0]],
        log=FakeLog([_kept(), _kill(STAMP_CHUNKS, 40.2, 1)]),
    )
    assert not rep.passed
    assert any(A in w and "was building" in w and "120" in w for w in rep.findings), rep.findings


def test_failure_events_of_the_excused_index_count_after_its_rebuild_but_not_during_its_death() -> None:
    def event(t: float) -> str:
        return f'{_ts(t)} WARN x event=pci_ddl_failed op=create index={A} leaf=n.l sqlstate=57P01 cause="x"'

    during, _ = _rebuilt(_kept(), _kill(STAMP_CHUNKS, 40.2, 1), event(40.4))
    assert during.passed, during.findings
    after, _ = _rebuilt(_kept(), _kill(STAMP_CHUNKS, 40.2, 1), event(70.0))
    assert not after.passed
    assert any("pci_ddl_failed" in w for w in after.findings), after.findings
    untimed, _ = _rebuilt(_kept(), _kill(STAMP_CHUNKS, 40.2, 1), f'x event=pci_ddl_failed op=create index={A} leaf=n.l sqlstate=57P01 cause="x"')
    assert not untimed.passed, "a failure line with no stamp cannot be placed in the death window"


# --- failure events, scoped to the in-flight index --------------------------------------------------------------


def test_an_adopted_index_is_not_a_kill_victim_so_a_later_legitimate_kill_changes_nothing() -> None:
    log = FakeLog(ADOPT_A_LINE + [_kept(), _kill(STAMP_CHUNKS, 60.0, 2)])
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=log)
    assert rep.passed, rep.findings
    ended = rep.evidence["in_flight_ended_by_data_move"]
    assert ended["no_conflict_move"] == {} and ended["reaches_the_leaves"] == {}


def test_failure_events_of_an_unrelated_index_after_a_legitimate_kill_do_not_fail_the_check() -> None:
    # A was kept and adopted; stamp-chunks later ended an unrelated build D, which the reconciler dropped and whose
    # connection was lost: the three failure events, all naming D
    log = FakeLog(
        ADOPT_A_LINE
        + [
            _kept(),
            _kill(STAMP_CHUNKS, 60.0, 1),
            _drop(D, 61.0),
            f"x event=pci_index_build_not_done leaf=l index={D} outcome=CONNECTION_LOST",
            f"x event=pci_ddl_failed op=create index={D} leaf=n.l sqlstate=57P01 cause=\"x\"",
        ]
    )
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=log)
    assert rep.passed, rep.findings
    assert len(rep.evidence["log"]["failure_events"]) == 3, "the evidence still records them"


def test_failure_events_of_the_in_flight_index_still_fail_the_check() -> None:
    log = FakeLog(ADOPT_A_LINE + [f"x event=pci_ddl_failed op=create index={A} leaf=n.l sqlstate=57P01 cause=\"x\""])
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=log)
    assert not rep.passed
    assert any("pci_ddl_failed" in w and A in w for w in rep.findings), rep.findings


def test_a_no_conflict_move_ending_an_unrelated_build_is_a_finding_though_the_in_flight_index_was_adopted() -> None:
    log = FakeLog(ADOPT_A_LINE + [_kept(), _kill(STAMP_CDC, 60.0, 2)])
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=log)
    assert not rep.passed
    assert any(STAMP_CDC in w and "ended 2 index build(s)" in w for w in rep.findings), rep.findings


# --- the engine's side of it, pinned ------------------------------------------------------------------------------


def test_the_named_moves_are_the_engines_four_and_the_three_id_not_null_labels() -> None:
    java = CHUNK_FAMILY.read_text()
    fk = _java_literals(java, "static final java.util.Set<String> FK_TABLE_NO_CONFLICT_LABELS =")
    idnn = _java_literals(java, "static final java.util.Set<String> ID_NOT_NULL_LABELS =")
    assert len(fk) == 4 and len(idnn) == 3
    assert set(fk) | set(idnn) == set(ur.NO_CONFLICT_MOVES)
    assert STAMP_CHUNKS not in fk + idnn


def test_the_legitimate_kill_label_and_the_rerun_tail_are_the_ones_the_changelogs_register() -> None:
    log_dir = REPO / "service/src/main/resources/db/changelog"
    stamp = (log_dir / "vectors-070-collection-id-stamp-moves.xml").read_text()
    assert f"VALUES ('{ur.LEGIT_KILL_MOVE}'," in stamp, "rdr229-stamp-chunks is registered under the label the judge exempts"
    restamp = (log_dir / "vectors-071-collection-id-restamp.xml").read_text() if (log_dir / "vectors-071-collection-id-restamp.xml").exists() else next(
        p.read_text() for p in sorted(log_dir.glob("vectors-071*.xml"))
    )
    tail = ur._RERUN_SUFFIX_RE.pattern   # '-rerun-[0-9]+$'
    assert tail.startswith("-rerun-") and tail.endswith("[0-9]+$")
    assert "v_base || '-rerun-' || (v_n + 1)" in restamp, "nexus.rdr229_restamp names a re-run <label>-rerun-<n>"
    assert ur._RERUN_SUFFIX_RE.sub("", "rdr229-stamp-chunks-rerun-3") == ur.LEGIT_KILL_MOVE


def test_the_engines_termination_line_is_the_one_the_check_reads() -> None:
    assert ur.EVENT_BUILDERS_TERMINATED in _java_literals(PCI_BUILDERS.read_text(), 'log.info("event=pci_builders_terminated')[0]
    assert "count={}" in _java_literals(PCI_BUILDERS.read_text(), 'log.info("event=pci_builders_terminated')[0]
    finisher = VERIFYING_FINISHER.read_text()
    needle = f'"{ur.DATA_MOVE_TERMINATION_REASON} move=" + move.label()'
    assert finisher.count(needle) == 2, "both completion sites (bounded and unbounded) log the reason and the move"
    line = _kill(STAMP_CDC, 40.0, 1)
    assert ur._TERMINATED_COUNT_RE.search(line).group(1) == "1" and ur._TERMINATED_MOVE_RE.search(line).group(1) == STAMP_CDC
