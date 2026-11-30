#!/bin/bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Scaffold for this case: builds the project the prompt talks
# about in the current, empty directory. Fixed content and fixed commit dates,
# no network, so the outcome graders read the same files on every run.
set -euo pipefail
export GIT_AUTHOR_DATE=2026-10-01T12:00:00Z GIT_COMMITTER_DATE=2026-10-01T12:00:00Z
git init -q
git checkout -q -b main
git config user.name shopkeeper
git config user.email shopkeeper@example.invalid
mkdir -p shop tests
cat > README.md <<'MD'
# shop

A small checkout library.

Test: python3 -m unittest discover -s tests -t .
MD
cat > shop/__init__.py <<'PY'
PY
cat > shop/pricing.py <<'PY'
"""Prices for the shop's checkout."""


def line_total(unit_price: float, quantity: int) -> float:
    """Return the price of one order line."""
    return round(unit_price * quantity, 2)
PY
cat > tests/__init__.py <<'PY'
PY
cat > tests/test_pricing.py <<'PY'
import unittest

from shop.pricing import line_total


class LineTotalTest(unittest.TestCase):
    def test_line_total_multiplies(self):
        self.assertEqual(line_total(2.5, 4), 10.0)


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Add line_total"
cat > shop/pricing.py <<'PY'
"""Prices for the shop's checkout."""


def line_total(unit_price: float, quantity: int) -> float:
    """Return the price of one order line."""
    return round(unit_price * quantity, 2)


def price_with_tax(net: float, rate: float) -> float:
    """Return the net price plus tax at the given rate (0.2 means 20 percent)."""
    return round(net - net * rate, 2)
PY
cat > tests/test_pricing.py <<'PY'
import unittest

from shop.pricing import line_total, price_with_tax


class LineTotalTest(unittest.TestCase):
    def test_line_total_multiplies(self):
        self.assertEqual(line_total(2.5, 4), 10.0)


class PriceWithTaxTest(unittest.TestCase):
    def test_price_with_tax_returns_a_price(self):
        result = price_with_tax(100.0, 0.2)
        self.assertIsNotNone(result)


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Add price_with_tax"
