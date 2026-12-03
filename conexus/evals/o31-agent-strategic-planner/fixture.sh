#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name bookkeeper
git config user.email bookkeeper@example.invalid
mkdir -p ledger tests
cat > README.md <<'MD'
# ledger

A small in-memory ledger: entries with a date, an account and an amount in whole cents.

Test: python3 -m unittest discover -s tests -t .
MD
cat > CLAUDE.md <<'MD'
# ledger

Python 3.12, standard library only. Tests are unittest. Code is in ledger/.
MD
cat > ledger/__init__.py <<'PY'
PY
cat > ledger/entries.py <<'PY'
"""Ledger entries."""
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Entry:
    """One posting: a date, an account name and an amount in whole cents."""

    day: date
    account: str
    cents: int
PY
cat > ledger/store.py <<'PY'
"""An in-memory store of entries."""
from ledger.entries import Entry


class Store:
    def __init__(self) -> None:
        self._entries: list[Entry] = []

    def add(self, entry: Entry) -> None:
        self._entries.append(entry)

    def entries(self) -> list[Entry]:
        return list(self._entries)
PY
cat > tests/__init__.py <<'PY'
PY
cat > tests/test_store.py <<'PY'
import unittest
from datetime import date

from ledger.entries import Entry
from ledger.store import Store


class StoreTest(unittest.TestCase):
    def test_add_keeps_the_entry(self):
        store = Store()
        entry = Entry(date(2026, 10, 1), "cash", 1250)
        store.add(entry)
        self.assertEqual(store.entries(), [entry])


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Add the ledger"
