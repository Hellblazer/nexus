#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name biller
git config user.email biller@example.invalid
mkdir -p billing
cat > README.md <<'MD'
# billing

Invoice totals for the storefront. Amounts are stored as integer cents.
MD
cat > billing/__init__.py <<'PY'
PY
cat > billing/money.py <<'PY'
"""Money helpers. Integer cents everywhere else in billing."""


def format_cents(cents: int) -> str:
    """Return cents as a dollar string, 1999 -> '19.99'."""
    return f"{cents // 100}.{cents % 100:02d}"


def to_cents(amount: float) -> int:
    """Return a dollar amount as whole cents."""
    return int(amount * 100)
PY
cat > billing/invoice.py <<'PY'
"""Invoice totals."""
from billing.money import to_cents


def total_cents(lines: list[tuple[float, int]]) -> int:
    """Sum (unit price in dollars, quantity) lines into whole cents."""
    return sum(to_cents(price) * quantity for price, quantity in lines)
PY
git add -A
git commit -qm "Add invoice totals"
