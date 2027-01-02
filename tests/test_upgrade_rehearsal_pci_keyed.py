# SPDX-License-Identifier: AGPL-3.0-or-later
"""The upgrade rehearsal's PCI end state judged by key (nexus-zzbtl); the rest of the PCI check is in
test_upgrade_rehearsal_pci.py, whose fakes this file reuses."""

from __future__ import annotations

import json
import re
from pathlib import Path

from tests.test_upgrade_rehearsal_pci import (
    A,
    B,
    C,
    FakeCluster,
    FakeLog,
    _check,
    ur,
)

# --- the end state by key (nexus-zzbtl) -----------------------------------------------------------
#
# A pre-PCI start's engine builds no name index once gate 2 holds, so every name-keyed index must have BEGUN building
# before gate 2, whether it is still valid or the gate-3 retire dropped it, and the engine log says which: each build
# logs `event=pci_build_start ... index=<name> by_id=<b> gate2=<b>` as it begins. A is the build the restart interrupts
# (built before the stamp, adopted); B and C are id-keyed indexes; D and E are further name-keyed indexes.

D = "pci_" + "d" * 24
E = "pci_" + "e" * 24


class KeyedCluster(FakeCluster):
    """FakeCluster whose validity read carries the third column: whether the index is id-keyed."""

    def __init__(self, builds, valid_at, id_keyed):
        super().__init__(builds, valid_at)
        self.id_keyed = set(id_keyed)

    def sql(self, query: str):
        rows = super().sql(query)
        if rows is not None and "indisvalid" in query:
            return [r + ["t" if r[0] in self.id_keyed else "f"] for r in rows]
        return rows


def _start(index, gate2, by_id=False):
    g = "" if gate2 is None else f" gate2={'true' if gate2 else 'false'}"
    return (
        f"2026-12-17 01:25:10 INFO [x] d.n.s.v.PciReconciler - event=pci_build_start leaf=l index={index}"
        f" collection=c by_id={'true' if by_id else 'false'}{g}"
    )


ADOPT_A_LINE = [
    "x event=pci_anchor_adopted reason=missing index=" + A + " leaf=l rows=27001 bytes=1"
]
RETIRE_A_LINE = [
    "x event=pci_index_dropped leaf=l index=" + A + " collection=c reason=replaced_by_id"
]
RETIRE_D_LINE = [
    "x event=pci_index_dropped leaf=l index=" + D + " collection=c reason=replaced_by_id"
]
# the pre-restart engine began A before gate 2; B and C are id builds (gate 2 held)
STARTS_OK = [_start(A, False), _start(B, True, by_id=True), _start(C, True, by_id=True)]


def _keyed(builds, valid_at, id_keyed, *, before=None, **kw):
    log = kw.pop("log", None) or FakeLog(ADOPT_A_LINE)
    log.before = before if before is not None else STARTS_OK
    return _check(KeyedCluster(builds, valid_at, id_keyed), key_aware=True, log=log, **kw)


TWO_ID = [(A, 11, 10.0, 40.0), (B, 12, 40.0, 70.0), (C, 13, 70.0, 100.0)]


def test_the_validity_read_asks_for_the_key_and_the_parsers_read_it() -> None:
    assert "pg_get_expr(i.indpred, i.indrelid)" in ur.VALIDITY_SQL
    assert "collection\\_id = %" in ur.VALIDITY_SQL
    rows = [[A, "t", "f"], [B, "t", "t"], [C, "f", "t"], ["not_pci", "t", "t"]]
    assert ur.parse_validity(rows) == {A: True, B: True, C: False}
    assert ur.parse_id_keyed(rows) == {B, C}
    # a two-column row (an old reader) is an error for the key reader, never "name-keyed"
    try:
        ur.parse_id_keyed([[A, "t"]])
    except ValueError:
        pass
    else:
        raise AssertionError("a row without the key column must not read as name-keyed")


def test_the_build_start_parser_reads_the_gate_and_skips_id_builds() -> None:
    lines = [
        _start(A, False),
        _start(A, True),
        _start(D, None),
        _start(B, True, by_id=True),
        "event=pci_index_built index=" + E,
    ]
    assert ur.name_build_starts(lines) == {A: [False, True], D: [None]}


def test_the_end_state_is_the_in_flight_name_index_plus_exactly_the_expected_id_indexes() -> None:
    rep, _ = _keyed(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=2)
    assert rep.passed, rep.findings
    assert rep.evidence["id_keyed_valid_at_end"] == sorted([B, C])
    assert rep.evidence["name_keyed_valid_at_end"] == [A]
    assert rep.evidence["log"]["name_build_starts"] == {A: [False]}
    json.dumps(rep.evidence)


def test_several_name_builds_before_gate_2_all_pass_valid_or_retired() -> None:
    # a first pass builds a name index per large collection while the stamp runs: A (kept through the restart), D, E
    builds = [(A, 11, 10.0, 40.0), (D, 12, 40.0, 70.0), (B, 13, 70.0, 100.0), (C, 14, 100.0, 130.0)]
    pre = STARTS_OK + [_start(D, False), _start(E, False)]
    rep, _ = _keyed(
        builds, {A: 40.0, D: 70.0, E: 71.0, B: 100.0, C: 130.0}, {B, C}, expected=2, before=pre
    )
    assert rep.passed, rep.findings
    assert rep.evidence["name_keyed_valid_at_end"] == sorted([A, D, E])
    # the same pre-stamp builds with D dropped by the retire: still a pass
    rep2, _ = _keyed(
        builds,
        {A: 40.0, E: 71.0, B: 100.0, C: 130.0},
        {B, C},
        expected=2,
        before=pre,
        log=FakeLog(ADOPT_A_LINE + RETIRE_D_LINE),
    )
    assert rep2.passed, rep2.findings


def test_a_name_index_the_retire_dropped_may_be_absent_at_the_end_when_the_log_says_so() -> None:
    rep, _ = _keyed(
        TWO_ID,
        {B: 70.0, C: 100.0},  # A was dropped: no pg_index row
        {B, C},
        expected=2,
        log=FakeLog(ADOPT_A_LINE + RETIRE_A_LINE),
    )
    assert rep.passed, rep.findings
    assert rep.evidence["log"]["retired_indexes"] == [A]
    assert rep.evidence["name_keyed_valid_at_end"] == []


def test_a_name_index_absent_at_the_end_without_a_retire_event_is_still_a_finding() -> None:
    rep, _ = _keyed(TWO_ID, {B: 70.0, C: 100.0}, {B, C}, expected=2)
    assert not rep.passed
    assert any("is not valid at the end" in w and A in w for w in rep.findings)


def test_a_name_build_that_began_after_gate_2_is_a_finding_though_the_floor_would_pass() -> None:
    builds = [(A, 11, 10.0, 40.0), (D, 12, 40.0, 70.0), (B, 13, 70.0, 100.0), (C, 14, 100.0, 130.0)]
    valid_at = {A: 40.0, D: 70.0, B: 100.0, C: 130.0}
    rep, _ = _keyed(builds, valid_at, {B, C}, expected=2, before=STARTS_OK + [_start(D, True)])
    assert not rep.passed
    assert any(D in w and "after gate 2" in w for w in rep.findings), rep.findings
    # the old floor, which counts either key, passes the same end state: that is what this rule tightens
    old, _ = _check(FakeCluster(builds, valid_at), expected=2, log=FakeLog(ADOPT_A_LINE))
    assert old.passed, old.findings


def test_a_post_gate_2_name_build_the_retire_already_dropped_is_still_a_finding() -> None:
    # D began after gate 2 (the engine should not have built it) and the retire dropped it before the end read: invisible by key alone
    builds = [(A, 11, 10.0, 40.0), (B, 13, 70.0, 100.0), (C, 14, 100.0, 130.0)]
    rep, _ = _keyed(
        builds,
        {A: 40.0, B: 100.0, C: 130.0},
        {B, C},
        expected=2,
        before=STARTS_OK + [_start(D, True)],
        log=FakeLog(ADOPT_A_LINE + RETIRE_D_LINE),
    )
    assert not rep.passed
    assert any(D in w and "after gate 2" in w and "dropped by the gate-3 retire" in w for w in rep.findings), rep.findings


def test_with_one_expected_index_a_post_gate_2_name_build_is_a_finding_even_when_it_is_the_in_flight_one() -> None:
    # expected=1: the in-flight name index used to be the one exemption, so a regression that built it after the stamp passed
    builds = [(A, 11, 10.0, 40.0), (B, 12, 40.0, 70.0)]
    rep, _ = _keyed(
        builds,
        {A: 40.0, B: 70.0},
        {B},
        expected=1,
        before=[_start(A, True), _start(B, True, by_id=True)],
    )
    assert not rep.passed
    assert any(A in w and "after gate 2" in w for w in rep.findings), rep.findings
    ok, _ = _keyed(
        builds, {A: 40.0, B: 70.0}, {B}, expected=1, before=[_start(A, False), _start(B, True, by_id=True)]
    )
    assert ok.passed, ok.findings


def test_a_name_index_with_no_start_line_or_no_gate2_field_fails_closed() -> None:
    valid_at = {A: 40.0, B: 70.0, C: 100.0}
    none_at_all, _ = _keyed(TWO_ID, valid_at, {B, C}, expected=2, before=[])
    assert not none_at_all.passed
    assert any(A in w and "no event=pci_build_start line" in w for w in none_at_all.findings), none_at_all.findings
    no_field, _ = _keyed(
        TWO_ID, valid_at, {B, C}, expected=2, before=[_start(A, None), _start(B, True, by_id=True)]
    )
    assert not no_field.passed
    assert any(A in w and "no gate2 field" in w for w in no_field.findings), no_field.findings
    # a start line for another index does not stand in for A's
    other, _ = _keyed(TWO_ID, valid_at, {B, C}, expected=2, before=[_start(D, False)])
    assert not other.passed


def test_too_few_or_too_many_id_keyed_indexes_is_a_finding() -> None:
    builds = [(A, 11, 10.0, 40.0), (B, 12, 40.0, 70.0)]
    few, _ = _keyed(builds, {A: 40.0, B: 70.0}, {B}, expected=2, end=60.0)
    assert not few.passed
    assert any("1 id-keyed" in w and "expected exactly 2" in w for w in few.findings), few.findings
    many, _ = _keyed(
        builds + [(C, 13, 70.0, 100.0)], {A: 40.0, B: 70.0, C: 100.0}, {B, C}, expected=1
    )
    assert not many.passed
    assert any("2 id-keyed" in w and "expected exactly 1" in w for w in many.findings), many.findings


def test_a_read_without_the_key_column_fails_a_key_aware_check_rather_than_passing_it() -> None:
    cluster = FakeCluster([(A, 11, 10.0, 40.0), (B, 12, 40.0, 70.0)], {A: 40.0, B: 70.0})
    rep, _ = _check(cluster, expected=1, log=FakeLog(ADOPT_A_LINE), key_aware=True)
    assert not rep.passed
    assert any("cannot tell the key" in w for w in rep.findings), rep.findings


# --- the log format the check reads, pinned against the engine (nexus-zzbtl) ---------------------------------------

REPO = Path(__file__).resolve().parent.parent
RECONCILER = REPO / "service/src/main/java/dev/nexus/service/vectors/PciReconciler.java"
JAVA_TEST = REPO / "service/src/test/java/dev/nexus/service/vectors/PciIdIndexIntegrationTest.java"


def _java_literals(text: str, start: str) -> list[str]:
    """The string literals, decoded, of the Java statement that begins at ``start`` (up to its semicolon)."""
    body = text[text.index(start) :]
    body = body[: body.index(";")]
    return [
        bytes(m, "utf-8").decode("unicode_escape")
        for m in re.findall(r'"((?:[^"\\]|\\.)*)"', body)
    ]


def _java_const(text: str, name: str) -> str:
    return "".join(_java_literals(text, f"static final String {name} ="))


def test_the_engines_build_start_format_is_the_one_the_check_parses() -> None:
    src = RECONCILER.read_text()
    fmt = _java_literals(src, 'log.info("event=pci_build_start')[0]
    index = "pci_" + "e" * 24
    for by_id, gate2 in (("false", "false"), ("false", "true"), ("true", "true")):
        values = iter(["l", index, "c", by_id, gate2])
        line = "2026-12-17 01:25:10 INFO [x] d.n.s.v.PciReconciler - " + re.sub(
            r"\{\}", lambda _m: next(values), fmt
        )
        parsed = ur.name_build_starts([line])
        assert parsed == ({} if by_id == "true" else {index: [gate2 == "true"]}), line
    skipped = _java_literals(src, 'log.info("event=pci_build_skipped reason={}')[0]
    assert "index={}" in skipped
    hold = RECONCILER.with_name("NameBuildHold.java").read_text()
    assert _java_const(hold, "STOPPED") == "name_family_stopped"
    assert ur.EVENT_BUILD_START == "event=pci_build_start"


def test_the_java_test_asserts_the_same_patterns_the_script_reads() -> None:
    java = JAVA_TEST.read_text()
    assert _java_const(java, "REHEARSAL_BUILD_START") == ur.EVENT_BUILD_START
    assert _java_const(java, "REHEARSAL_INDEX_FIELD") == ur._INDEX_FIELD_RE.pattern
    assert _java_const(java, "REHEARSAL_BY_ID_FIELD") == ur._BY_ID_RE.pattern
    assert _java_const(java, "REHEARSAL_GATE2_FIELD") == ur._GATE2_RE.pattern


def test_the_java_test_runs_the_scripts_validity_sql_against_real_pg() -> None:
    assert _java_const(JAVA_TEST.read_text(), "REHEARSAL_VALIDITY_SQL") == ur.VALIDITY_SQL


class _AppendingLog(ur.EngineLog):
    """A real EngineLog that appends ``lines`` to the current file just after the mark, as the restarted engine does."""

    def __init__(self, config_dir: Path, lines: list[str]) -> None:
        super().__init__(config_dir)
        self._after = lines

    def mark(self):
        marks = super().mark()
        with (self._dir / "storage_service_native.log").open("a") as f:
            f.write("".join(ln + "\n" for ln in self._after))
        return marks


def test_a_build_start_line_only_in_the_rotated_file_is_found_and_the_check_passes(tmp_path: Path) -> None:
    d = tmp_path / "logs"
    d.mkdir()
    (d / "storage_service_native.log.1").write_text("\n".join(STARTS_OK) + "\n")
    (d / "storage_service_native.log").write_text("boot line, no build start in this file\n")
    log = _AppendingLog(tmp_path, ADOPT_A_LINE)
    assert not any("pci_build_start" in ln for ln in (d / "storage_service_native.log").read_text().splitlines())
    assert set(ur.name_build_starts(log.all_lines())) == {A}
    rep, _ = _check(
        KeyedCluster(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}), key_aware=True, log=log, expected=2
    )
    assert rep.passed, rep.findings
    assert rep.evidence["log"]["name_build_starts"] == {A: [False]}
    # the same cluster with the rotated file gone: nothing says when A began, so it fails closed
    (d / "storage_service_native.log.1").unlink()
    rep2, _ = _check(
        KeyedCluster(TWO_ID, {A: 40.0, B: 70.0, C: 100.0}, {B, C}),
        key_aware=True,
        log=_AppendingLog(tmp_path, ADOPT_A_LINE),
        expected=2,
    )
    assert not rep2.passed
    assert any(A in w and "no event=pci_build_start line" in w for w in rep2.findings), rep2.findings
