# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail-closed checks for the real major-upgrade fixture's SQL boundary."""
import json

import pytest

from tests.daemon import _major_seed


def test_seed_refuses_a_short_insert() -> None:
    calls = []

    def sql(statement: str) -> str:
        calls.append(statement)
        return "1"

    with pytest.raises(AssertionError, match="seed wrote"):
        _major_seed.seed(sql)
    assert len(calls) == 1


@pytest.mark.parametrize("result", ["", "0|", "8191|" + "a" * 32, "8192|"])
def test_digest_refuses_an_incomplete_fixture(result: str) -> None:
    with pytest.raises(AssertionError, match="chunk digest"):
        _major_seed.digest(lambda _statement: result)


@pytest.mark.parametrize(
    "plan_node",
    [
        {"Node Type": "Seq Scan", "Actual Rows": 10},
        {"Node Type": "Index Scan", "Index Name": "pci_other", "Actual Rows": 10},
        {"Node Type": "Index Scan", "Index Name": "pci_major_upgrade", "Actual Rows": 0},
    ],
)
def test_index_probe_refuses_fallback_or_empty_scan(plan_node: dict[str, str | int]) -> None:
    plan = json.dumps([{"Plan": {"Node Type": "Limit", "Plans": [plan_node]}}])
    with pytest.raises(AssertionError, match="pci_major_upgrade"):
        _major_seed._assert_index_scan(plan, "pci_major_upgrade", 10)


def test_index_probe_accepts_a_populated_bitmap_scan() -> None:
    plan = json.dumps([{"Plan": {
        "Node Type": "Bitmap Heap Scan",
        "Plans": [{"Node Type": "Bitmap Index Scan", "Index Name": "gin_major_upgrade_metadata", "Actual Rows": 128}],
    }}])
    _major_seed._assert_index_scan(plan, "gin_major_upgrade_metadata", 128)
