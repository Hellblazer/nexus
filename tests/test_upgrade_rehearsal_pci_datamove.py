# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade rehearsal's PCI restart check against builders a data move's completion ended (nexus-zzbtl).

On the 8.10.4 rehearsal the check failed on a build the restart did not kill: the boot kept it (``pci_builders_kept``)
and a stamp move's completion ended it later. The check read every termination as the restart's doing, named the boot, and
counted failure events of every index after the restart. These tests feed the check engine-log text. The fakes are
test_upgrade_rehearsal_pci.py's, and the cases test_upgrade_rehearsal_pci_keyed.py's."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_upgrade_rehearsal_pci import A, B, C, FakeLog, ur
from tests.test_upgrade_rehearsal_pci_keyed import (
    ADOPT_A_LINE,
    D,
    TWO_ID,
    _java_literals,
    _keyed,
)

REPO = Path(__file__).resolve().parent.parent
CHUNK_FAMILY = REPO / "service/src/main/java/dev/nexus/service/datamove/ChunkFamily.java"
PCI_BUILDERS = REPO / "service/src/main/java/dev/nexus/service/db/PciBuilders.java"
VERIFYING_FINISHER = REPO / "service/src/main/java/dev/nexus/service/datamove/VerifyingFinisher.java"

KEPT = "x event=pci_builders_kept count=3 reason=only_run_always_pending"
STAMP_CDC = "rdr229-stamp-catalog_document_chunks"
STAMP_CHUNKS = "rdr229-stamp-chunks"


def _kill(move: str, count: int = 3, reason: str = "data_move_on_complete") -> str:
    return f"x event=pci_builders_terminated count={count} reason={reason} move={move}"


def _drop(index: str) -> str:
    return f"x event=pci_index_dropped leaf=l index={index} collection=c reason=failed_build"


# A is in flight at the restart and never adopted: its build was ended after the boot kept it. B and C are the id indexes.
KILLED_BUILDS = TWO_ID
KILLED_VALID = {A: None, B: 70.0, C: 100.0}


def _killed(*log_lines: str, **kw):
    return _keyed(KILLED_BUILDS, KILLED_VALID, {B, C}, expected=2, log=FakeLog(list(log_lines)), **kw)


def test_the_parser_reads_only_data_move_terminations_that_ended_a_builder() -> None:
    lines = [
        _kill(STAMP_CDC, 2),
        _kill("rdr229-stamp-topics", 0),  # ended nothing
        _kill("rdr229-stamp-chunks", 1, reason="schema_changesets_pending"),  # not a data move's
        "x event=pci_builders_terminated count=3 reason=data_move_on_complete",  # no move
        "x event=pci_builders_kept count=3 reason=only_run_always_pending",
    ]
    kills = ur.data_move_terminations(lines)
    assert [(k.move, k.count) for k in kills] == [(STAMP_CDC, 2)]
    assert kills[0].no_conflict


def test_a_rerun_is_judged_by_its_base_label_and_by_the_exact_suffix_only() -> None:
    def no_conflict(label: str) -> bool:
        return ur.DataMoveKill(label, 1, "l").no_conflict

    for base in sorted(ur.NO_CONFLICT_MOVES):
        assert no_conflict(base) and no_conflict(base + "-rerun-1") and no_conflict(base + "-rerun-12")
        assert not no_conflict(base + "-rerun-") and not no_conflict(base + "-rerun-x")
        assert not no_conflict(base + "-rerun-1-rerun-1") and not no_conflict("x-" + base)
    assert not no_conflict(STAMP_CHUNKS) and not no_conflict(STAMP_CHUNKS + "-rerun-1")


def test_an_in_flight_index_ended_by_a_move_that_locks_no_leaf_names_that_move_not_the_boot() -> None:
    rep, _ = _killed(KEPT, _kill(STAMP_CDC), _drop(A))
    assert not rep.passed
    text = " | ".join(rep.findings)
    assert STAMP_CDC in text and "data_move_on_complete" in text, rep.findings
    assert "ended by the boot" not in text, "the boot kept this build; a stamp move ended it"
    assert any(A in w and STAMP_CDC in w for w in rep.findings), rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["no_conflict_move"] == {A: [STAMP_CDC]}
    json.dumps(rep.evidence)


def test_a_rerun_of_a_no_conflict_move_that_ended_builders_is_the_same_finding() -> None:
    rep, _ = _killed(KEPT, _kill("rdr229-stamp-topic_assignments-rerun-2"), _drop(A))
    assert not rep.passed
    assert any("rdr229-stamp-topic_assignments-rerun-2" in w for w in rep.findings), rep.findings


def test_a_kill_by_a_move_that_reaches_the_leaves_is_not_held_against_the_in_flight_build() -> None:
    # rdr229-stamp-chunks validates on nexus.chunks and legitimately ends the builders; the branch does not rebuild a
    # name index after gate 2, so A is absent at the end and the engine dropped it as failed_build
    rep, _ = _killed(KEPT, _kill(STAMP_CHUNKS, 1), _drop(A))
    assert rep.passed, rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"]["reaches_the_leaves"] == {A: [STAMP_CHUNKS]}
    assert rep.evidence["log"]["data_move_terminations"] == [_kill(STAMP_CHUNKS, 1).strip()]
    json.dumps(rep.evidence)


def test_the_exemption_is_the_kill_not_the_absence() -> None:
    # nothing says a move ended it: the old finding stands, absence and all
    plain, _ = _killed(KEPT, _drop(A))
    assert not plain.passed
    assert any("ended by the boot" in w for w in plain.findings), plain.findings
    # a kill the boot had no hand in needs the boot to have kept the build: no pci_builders_kept line, no exemption
    not_kept, _ = _killed(_kill(STAMP_CHUNKS, 1), _drop(A))
    assert not not_kept.passed
    assert any("ended by the boot" in w for w in not_kept.findings), not_kept.findings
    # a count of 0 ended nothing
    zero, _ = _killed(KEPT, _kill(STAMP_CHUNKS, 0), _drop(A))
    assert not zero.passed


def test_an_index_absent_after_a_legitimate_kill_needs_the_engines_own_failed_build_drop() -> None:
    rep, _ = _killed(KEPT, _kill(STAMP_CHUNKS, 1))
    assert not rep.passed
    assert any(A in w and "failed_build" in w and "nothing says who dropped it" in w for w in rep.findings), rep.findings


def test_a_legitimately_killed_build_left_invalid_at_the_end_is_still_a_finding() -> None:
    # the exemption is for the build's absence, not for an end state that never converged: the INVALID row stays reported
    rep, _ = _keyed(
        KILLED_BUILDS,
        {A: 1e9, B: 70.0, C: 100.0},
        {B, C},
        expected=2,
        end=60.0,
        log=FakeLog([KEPT, _kill(STAMP_CHUNKS, 1)]),
    )
    assert not rep.passed
    assert any("invalid:" in w and A in w for w in rep.findings), rep.findings


def test_an_adopted_index_is_not_a_kill_victim_so_a_later_legitimate_kill_changes_nothing() -> None:
    log = FakeLog(ADOPT_A_LINE + [KEPT, _kill(STAMP_CHUNKS, 2)])
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=log)
    assert rep.passed, rep.findings
    assert rep.evidence["in_flight_ended_by_data_move"] == {"no_conflict_move": {}, "reaches_the_leaves": {}}


def test_failure_events_of_an_unrelated_index_after_a_legitimate_kill_do_not_fail_the_check() -> None:
    # A was kept and adopted; stamp-chunks later ended an unrelated build D, which the reconciler dropped and whose
    # connection was lost: the three failure events, all naming D
    log = FakeLog(
        ADOPT_A_LINE
        + [
            KEPT,
            _kill(STAMP_CHUNKS, 1),
            _drop(D),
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
    log = FakeLog(ADOPT_A_LINE + [KEPT, _kill(STAMP_CDC, 2)])
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2, log=log)
    assert not rep.passed
    assert any(STAMP_CDC in w and "ended 2 index build(s)" in w for w in rep.findings), rep.findings


def test_the_named_moves_and_the_suffix_are_the_engines() -> None:
    java = CHUNK_FAMILY.read_text()
    named = _java_literals(java, "static final java.util.Set<String> FK_TABLE_NO_CONFLICT_LABELS =")
    assert set(named) == set(ur.NO_CONFLICT_MOVES) and len(named) == 4
    assert _java_literals(java, "private static final Pattern RERUN_SUFFIX =") == [ur._RERUN_SUFFIX_RE.pattern]
    assert STAMP_CHUNKS not in named


def test_the_engines_termination_line_is_the_one_the_check_reads() -> None:
    assert ur.EVENT_BUILDERS_TERMINATED in _java_literals(PCI_BUILDERS.read_text(), 'log.info("event=pci_builders_terminated')[0]
    assert "count={}" in _java_literals(PCI_BUILDERS.read_text(), 'log.info("event=pci_builders_terminated')[0]
    finisher = VERIFYING_FINISHER.read_text()
    needle = f'"{ur.DATA_MOVE_TERMINATION_REASON} move=" + move.label()'
    assert finisher.count(needle) == 2, "both completion sites (bounded and unbounded) log the reason and the move"
    line = _kill(STAMP_CDC, 1)
    assert ur._TERMINATED_COUNT_RE.search(line).group(1) == "1" and ur._TERMINATED_MOVE_RE.search(line).group(1) == STAMP_CDC
