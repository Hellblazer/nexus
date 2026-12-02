# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an in-process stand-in for the engine owes the engine's schema (nexus-clfse.3).

A fake that stores rows must refuse the rows the real engine refuses: a duplicate under a UNIQUE key, a NULL in a
NOT NULL column, a row naming a parent that is not there, a CHECK that fails. STEP-6's simulator passed while the
0.1.203 engine refused its writes (the live-tuple unique index, the ``collection_id`` CHECK, the id foreign keys),
because the simulator accepted anything. The engine answers such a write ``409`` with
``{"error": "integrity constraint violation", "sqlstate": ..., "constraint": ...}``, the constraint when it has a name
(``HttpUtil.sendTypedDbError``, the class-23 branch); :class:`ConstraintViolation` carries those fields.

A fake declares what it owes in a :class:`ConstraintLedger`: every constraint the engine's changelogs put on the
tables it fakes, each either ENFORCED (the fake refuses the violating row, and a probe in
``tests/db/test_fake_engine_constraint_parity.py`` proves it) or WAIVED (with the reason the fake cannot or must not).
``tests/_engine_constraint_scan.py`` reads the constraints out of the Liquibase changelogs, and the parity test fails
when the scan holds a constraint the ledger does not name, so a constraint added to the engine cannot pass a fake in
silence.

Constraint keys are ``<table>:<kind>:<name>``: ``pk``, ``unique``, ``unique_index``, ``fk`` and ``check`` carry the
constraint's own name; ``notnull`` carries the column (``nexus.pdf_pages:notnull:page_text``). Tables are written
without the ``nexus.`` schema.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

#: SQLSTATEs of the four integrity classes the engine reports.
NOT_NULL = "23502"
FOREIGN_KEY = "23503"
UNIQUE = "23505"
CHECK = "23514"


class ConstraintViolation(Exception):
    """The fake's twin of the engine's class-23 integrity refusal."""

    def __init__(self, sqlstate: str, *, constraint: str | None = None, table: str = "", column: str | None = None) -> None:
        self.sqlstate = sqlstate
        self.constraint = constraint
        self.table = table
        self.column = column
        what = constraint or (f"{table}.{column}" if column else table)
        super().__init__(f"integrity constraint violation ({sqlstate}): {what}")

    def body(self) -> dict[str, str]:
        """The 409 body ``HttpUtil.sendTypedDbError`` sends: ``error``, ``sqlstate`` and the constraint's name when it has
        one. A NOT NULL has none, and the engine names no column on the wire, so ``column`` stays on the exception only."""
        out = {"error": "integrity constraint violation", "sqlstate": self.sqlstate}
        if self.constraint:
            out["constraint"] = self.constraint
        return out


def key(table: str, kind: str, name: str) -> str:
    return f"{table}:{kind}:{name}"


def normalize_definition(text: str) -> str:
    """A constraint definition as the parity check compares it: case, spacing and the spaces around brackets and commas
    do not matter, string literals do (a widened ``IN (...)`` is a different constraint), and neither does the engine's
    ``NOT VALID`` tail, which only says the existing rows were not re-checked."""
    out = " ".join(text.replace("\n", " ").split())
    out = re.sub(r"\s+NOT\s+VALID$", "", out, flags=re.I)
    out = re.sub(r"\s*([(),])\s*", r"\1", out)
    pieces = re.split(r"('(?:[^']|'')*')", out)  # odd indices are string literals: kept as written
    return "".join(p if i % 2 else p.lower() for i, p in enumerate(pieces))


@dataclass(frozen=True)
class ConstraintLedger:
    """The constraints one fake owes: *tables* it stands in for, what it *enforced*, and what it *waived*.

    Both mappings go from a constraint key to a sentence (what the fake does, or why it cannot)."""

    fake: str
    tables: tuple[str, ...]
    enforced: Mapping[str, str] = field(default_factory=dict)
    waived: Mapping[str, str] = field(default_factory=dict)
    #: for each enforced key but a NOT NULL: the definition the fake enforces, as the changelog states it. The parity
    #: check compares it with what the changelogs hold now (``normalize_definition``), so a constraint widened or changed
    #: under the same name is an offender, not a pass.
    definitions: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        both = set(self.enforced) & set(self.waived)
        if both:
            raise ValueError(f"{self.fake}: enforced and waived at once: {sorted(both)}")
        for k in (*self.enforced, *self.waived):
            if k.split(":", 1)[0] not in self.tables:
                raise ValueError(f"{self.fake}: {k!r} names a table the ledger does not list ({self.tables})")
        needing = {k for k in self.enforced if k.split(":")[1] != "notnull"}
        if needing - set(self.definitions):
            raise ValueError(f"{self.fake}: enforced with no definition: {sorted(needing - set(self.definitions))}")
        if set(self.definitions) - needing:
            raise ValueError(f"{self.fake}: a definition for a key that is not an enforced non-NOT-NULL: "
                             f"{sorted(set(self.definitions) - needing)}")

    def named(self) -> set[str]:
        return set(self.enforced) | set(self.waived)


def require_not_null(table: str, row: Mapping[str, object], columns: tuple[str, ...]) -> None:
    for column in columns:
        if row.get(column) is None:
            raise ConstraintViolation(NOT_NULL, table=table, column=column)
