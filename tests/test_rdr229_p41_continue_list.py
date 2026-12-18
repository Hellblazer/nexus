# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: engine
# guards: nexus-p2m1x.35, RDR-229; service/src/main/resources/db/changelog
# class: U
"""RDR-229 P4.1 A1 (nexus-p2m1x.35): db/rdr229/p41-continue-changesets.txt names exactly the changesets a fresh walk leaves pending.

vectors-088-13 to -19 and -21 VALIDATE an id NOT NULL CHECK behind a CONTINUE precondition that waits for the table's stamp move
(``rdr229-stamp-*`` completed), which a fresh install has not finished at its first boot, so a skip records nothing and the changeset
stays pending by design. Three readers need that set and none may type it: the Windows engine smoke (FRESH_BOOT_PENDING), the Java
fresh-walk census (P35bContinueChangesets.P41_VALIDATE_WAITS) and this lint. A CONTINUE changeset that passes on a fresh install is
recorded and is NOT listed: vectors-088-10, vectors-088-20 and vectors-090-15 (the retired queue is absent there, so their gate passes).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.lint

_ROOT = Path(__file__).resolve().parents[1] / "service/src/main/resources"
_FILES = (
    _ROOT / "db/changelog/vectors-088-rdr229-p41-id-not-null.xml",
    _ROOT / "db/changelog/vectors-090-rdr229-p41-name-from-id-triggers.xml",
    _ROOT / "db/changelog/vectors-094-rdr229-p41-step4-continue.xml",
    _ROOT / "db/changelog/vectors-095-rdr229-p41-step5-name-lookup-functions.xml",
    _ROOT / "db/changelog/vectors-095-rdr229-p41-step5-registry.xml",
    _ROOT / "db/changelog/vectors-099-rdr229-p4g-quarantine-mover-refuse.xml",
)
_LIST = _ROOT / "db/rdr229/p41-continue-changesets.txt"
_CONTINUE = re.compile(r'<preConditions onFail="CONTINUE" onError="CONTINUE"[^>]*>\s*<sqlCheck expectedResult="(\d)">(.*?)</sqlCheck>', re.S)
# The four CONTINUE changesets that a fresh install records: the gate holds with the queue absent (no stamp wait, or an IS NULL arm).
_RECORDED_ON_FRESH = {"vectors-088-10", "vectors-088-20", "vectors-090-15", "rdr229-p41-step4-aspect_extraction_queue"}


def _listed() -> list[str]:
    return [ln.strip() for ln in _LIST.read_text().splitlines() if ln.strip() and not ln.startswith("#")]


def _continue_gates() -> dict[str, str]:
    """Every changeset of the P4.1 files that carries a CONTINUE precondition, by id, with its gate SQL."""
    gates: dict[str, str] = {}
    for f in _FILES:
        text = re.sub(r"<!--.*?-->", "", f.read_text(), flags=re.S)
        for m in re.finditer(r'(?s)<changeSet id="([^"]+)".*?</changeSet>', text):
            g = _CONTINUE.search(m.group(0))
            if g:
                gates[m.group(1)] = g.group(2)
    return gates


def _waits_for_a_stamp(gate: str) -> bool:
    """A gate that holds a fresh install's changeset back: it needs a completed rdr229-stamp-* move or the drop move rdr229-p41-drop (a fresh install has
    completed neither at its first boot) and has no arm that passes without one."""
    return ("rdr229-stamp-" in gate or "'rdr229-p41-drop'" in gate) and "IS NULL THEN 1" not in gate


def test_the_list_is_not_empty_and_has_no_duplicates() -> None:
    listed = _listed()
    assert listed, f"{_LIST} is empty"
    assert len(listed) == len(set(listed)), f"duplicate ids in {_LIST}"


def test_every_stamp_waiting_continue_changeset_is_listed_and_every_listed_one_exists() -> None:
    gates = _continue_gates()
    waiting = {cid for cid, gate in gates.items() if _waits_for_a_stamp(gate)}
    assert set(_listed()) == waiting, (
        f"{_LIST.name} and the P4.1 changelogs differ: only in the list {sorted(set(_listed()) - waiting)}, "
        f"only in the changelogs {sorted(waiting - set(_listed()))}")


def test_the_continue_changesets_that_are_not_listed_are_exactly_the_recorded_on_fresh_ones() -> None:
    """A new CONTINUE changeset must be classified: listed (it waits) or named here (it records on a fresh install)."""
    gates = _continue_gates()
    assert set(gates) - set(_listed()) == _RECORDED_ON_FRESH
