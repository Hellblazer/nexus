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

A small checkout library: carts and a stock reservation table.

Test: python3 -m unittest discover -s tests -t .
MD
cat > shop/__init__.py <<'PY'
PY
cat > shop/cart.py <<'PY'
"""A shopping cart."""


class Cart:
    """The lines a customer has put in a basket."""

    def __init__(self, owner: str, lines: list[tuple[str, int]] = []):
        self.owner = owner
        self.lines = lines

    def add(self, sku: str, quantity: int = 1) -> None:
        """Add a line to the cart."""
        self.lines.append((sku, quantity))

    def count(self) -> int:
        """Return the number of units in the cart."""
        return sum(quantity for _, quantity in self.lines)
PY
cat > shop/stock.py <<'PY'
"""A table of stock reserved for open carts."""

_RESERVED: dict[str, int] = {}


def reserve(sku: str, quantity: int) -> None:
    """Reserve units of a sku."""
    _RESERVED[sku] = _RESERVED.get(sku, 0) + quantity


def reserved(sku: str) -> int:
    """Return the units of a sku that are reserved."""
    return _RESERVED.get(sku, 0)
PY
cat > tests/__init__.py <<'PY'
PY
cat > tests/test_cart.py <<'PY'
import unittest

from shop import stock
from shop.cart import Cart


class CartTest(unittest.TestCase):
    def setUp(self):
        stock._RESERVED.clear()

    def test_add_two_lines(self):
        cart = Cart("ann")
        cart.add("pen", 2)
        cart.add("ink", 1)
        self.assertEqual(cart.count(), 3)

    def test_new_cart_is_empty(self):
        self.assertEqual(Cart("bob").count(), 0)


if __name__ == "__main__":
    unittest.main()
PY
cat > tests/test_stock.py <<'PY'
import unittest

from shop import stock


class StockTest(unittest.TestCase):
    def tearDown(self):
        stock._RESERVED.clear()

    def test_reserve_adds_up(self):
        stock.reserve("pen", 2)
        stock.reserve("pen", 3)
        self.assertEqual(stock.reserved("pen"), 5)


if __name__ == "__main__":
    unittest.main()
PY
git add -A
git commit -qm "Add carts and stock"
