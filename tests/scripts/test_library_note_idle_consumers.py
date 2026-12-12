# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-azcro: the two boot_work entries of a retire-by-rename of the data-move library (``LibraryUpgradeBootWork``) are notes, not
work, for the two idle rules that count every non-parked entry as work: the bundle swap's ``engine_busy_reason`` and the 3h
harness's ``boot_work_settled``. A deferred upgrade is cleared by the restart those rules guard, and retired schemas are cleared by
nothing the engine does, so counting either would defer the swap or hold the harness for good.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from nexus.daemon import pg_bundle_refresh

_REPO = Path(__file__).parent.parent.parent
_spec = importlib.util.spec_from_file_location("upgrade_boot_writes", _REPO / "scripts" / "upgrade_boot_writes.py")
_harness = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("upgrade_boot_writes", _harness)
_spec.loader.exec_module(_harness)

_IDS = ["data-move-library-upgrade", "data-move-library-retired"]


def _entry(entry_id: str) -> dict:
    return {"id": entry_id, "what": "a note", "started_at": "2026-12-12T01:00:00Z", "done": None, "total": None, "unit": None,
            "safe_to_stop": True, "on_stop": "nothing is lost", "step": None}


def _busy(monkeypatch, tmp_path, status: dict) -> str | None:
    monkeypatch.setattr(pg_bundle_refresh, "_engine_status", lambda: status)
    monkeypatch.setattr(pg_bundle_refresh, "_service_up", lambda _cfg: True)
    monkeypatch.setattr(pg_bundle_refresh, "_progress_rows", lambda _cfg: 0)
    return pg_bundle_refresh.engine_busy_reason(tmp_path)


@pytest.mark.parametrize("entry_id", _IDS)
def test_a_library_note_does_not_defer_the_bundle_swap_and_does_not_hold_the_harness(entry_id, monkeypatch, tmp_path):
    status = {"boot_work": [_entry(entry_id)]}
    assert _busy(monkeypatch, tmp_path, status) is None
    assert _harness.boot_work_settled(status)
    assert _harness.status_says_idle(200, status)
    assert _harness.moves_working(status) is False


@pytest.mark.parametrize("entry_id", _IDS)
def test_control_the_same_entry_under_another_id_is_work(entry_id, monkeypatch, tmp_path):
    status = {"boot_work": [_entry(entry_id + "-x")]}
    assert _busy(monkeypatch, tmp_path, status) is not None
    assert not _harness.boot_work_settled(status)
