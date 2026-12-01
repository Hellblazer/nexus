# SPDX-License-Identifier: AGPL-3.0-or-later
"""A constraint added to the engine's schema cannot pass an in-process fake in silence (nexus-clfse.3).

Incident: STEP-6 of the 0.1.202/0.1.203 cut. Its simulator took every write; the real 0.1.203 engine refused them (the
live-tuple unique index, the ``collection_id`` NOT NULL/CHECK, the id foreign keys), and the first run that met the
engine was the production one. Each fake that stores rows declares a ``ConstraintLedger`` (``nexus.db.fake_engine.constraints``):
every constraint the changelogs put on the tables it fakes, ENFORCED (and probed, ``tests/_fake_constraint_probes.py``) or
WAIVED with a reason. ``tests/_engine_constraint_scan.py`` reads the net constraints out of the Liquibase changelogs.

Two kinds of test live here, on purpose:

* The accounting check, ``test_the_engine_holds_no_constraint_a_fake_ledger_does_not_name``, is REPORT MODE (RDR-258
  rule (h): a new accounting check lands in report mode; ``class_a`` beside ``lint``, so ``test-lint`` skips it and the
  advisory ``test-class-a-report`` job lists each offender as a warning). It has no numeric value, so no alarm line.
  Owner: nexus-clfse.3 (epic nexus-clfse); Sam's 2-week review decides whether it blocks. Locally a plain run still
  fails on an offender, which is what the bead's ship condition asks for ("adding a constraint to the engine without
  the fake fails a test").
* The scan's own honesty and the probe coverage stay BLOCKING (``test-lint``): a scan that read nothing, or a ledger that
  marks a constraint enforced with no probe, is a defect of this check, not a finding about the engine.

Not covered, and said so: DDL the engine builds at run time (``EXECUTE format``), triggers, RLS policies, and the fakes
the fakes not yet ledgered, which nexus-clfse.3 lists (``LEDGERS`` in ``tests/_fake_constraint_probes.py`` is where each is added).
"""
from __future__ import annotations

import functools

import pytest

from nexus.db.fake_engine.constraints import ConstraintLedger
from tests._engine_constraint_scan import Scan, scan
from tests._fake_constraint_probes import LEDGERS, PROBES

pytestmark = pytest.mark.lint

#: Floors for the scan's own non-vacuity: the changelog set read, and its statements, may only grow.
MIN_CHANGELOG_FILES = 250
MIN_STATEMENTS = 2000


@functools.cache
def _scan() -> Scan:
    return scan({t for ledger in LEDGERS for t in ledger.tables})


def test_the_scan_read_the_changelogs_and_every_ledger_table_has_constraints() -> None:
    result = _scan()
    assert result.files >= MIN_CHANGELOG_FILES, f"read {result.files} changelog files, expected at least {MIN_CHANGELOG_FILES}"
    assert result.statements >= MIN_STATEMENTS, f"read {result.statements} statements, expected at least {MIN_STATEMENTS}"
    for ledger in LEDGERS:
        for table in ledger.tables:
            assert result.of(table), f"{ledger.fake}: the changelogs hold no constraint on {table!r}; a renamed or dropped table?"


def test_no_statement_on_a_ledger_table_is_in_a_shape_the_scan_cannot_read() -> None:
    assert _scan().unparsed == [], (
        "extend tests/_engine_constraint_scan.py (a rename, a partition attach...) before trusting a pass over these tables")


def test_every_enforced_constraint_has_a_probe_and_every_probe_a_ledger() -> None:
    enforced = {k for ledger in LEDGERS for k in ledger.enforced}
    assert enforced - set(PROBES) == set(), "enforced with no probe in tests/_fake_constraint_probes.py"
    assert set(PROBES) - enforced == set(), "a probe no ledger marks enforced"


def test_two_fakes_never_own_one_table() -> None:
    tables = [t for ledger in LEDGERS for t in ledger.tables]
    assert len(tables) == len(set(tables))


def _offenders(ledger: ConstraintLedger, result: Scan) -> list[tuple[str, str]]:
    held = {k: v for t in ledger.tables for k, v in result.of(t).items()}
    out = [(k, f"the engine holds `{v}`; {ledger.fake} neither enforces nor waives it") for k, v in sorted(held.items())
           if k not in ledger.named()]
    out += [(k, f"{ledger.fake} names a constraint the changelogs no longer hold (dropped or renamed)")
            for k in sorted(ledger.named() - set(held))]
    return out


@pytest.mark.class_a
def test_the_engine_holds_no_constraint_a_fake_ledger_does_not_name() -> None:
    """Report mode (see the module docstring). One ``CLASS_A_ITEM <key>\\t<detail>`` line per offender."""
    items = [(k, detail, ledger.fake) for ledger in LEDGERS for k, detail in _offenders(ledger, _scan())]
    assert not items, (
        "a fake does not account for an engine constraint (enforce it and add a probe, or waive it with the reason):\n"
        + "\n".join(f"CLASS_A_ITEM {k}\t{detail}" for k, detail, _ in items))


def test_the_accounting_check_sees_a_new_engine_constraint() -> None:
    """The check's own self-test (it would otherwise pass a world with no constraints): plant a constraint, see it named."""
    ledger = ConstraintLedger("Planted", ("t",), {"t:notnull:a": "x"})
    planted = Scan(constraints={"t:notnull:a": "NOT NULL", "t:unique:t_new_uq": "UNIQUE (a, b)"})
    assert [k for k, _ in _offenders(ledger, planted)] == ["t:unique:t_new_uq"]
    stale = Scan(constraints={})
    assert [k for k, _ in _offenders(ledger, stale)] == ["t:notnull:a"]
