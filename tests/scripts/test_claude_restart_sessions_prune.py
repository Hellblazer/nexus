# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""scripts/claude-restart-sessions: old continuation files are pruned when a roll is about to write new ones
(nexus-2v7da). Which names and ages the prune takes is the core module's rule (tests/test_restart_continuation.py);
here: the roll prunes first, under the nexus config directory, and a failing prune never stops it.
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import os
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "claude-restart-sessions"
_DAY = 24 * 3600.0


@pytest.fixture(scope="module")
def crs():
    loader = importlib.machinery.SourceFileLoader("claude_restart_sessions_prune", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _aged(path: Path, days: float, now: float) -> Path:
    path.write_text("x", encoding="utf-8")
    os.utime(path, (now - days * _DAY, now - days * _DAY))
    return path


def test_a_roll_that_writes_handoffs_prunes_first(crs, monkeypatch, tmp_path) -> None:
    calls: list[str] = []
    monkeypatch.setattr(crs, "_prune_handoffs_at_write", lambda: calls.append("prune"))
    monkeypatch.setattr(crs, "write_handoffs", lambda *_a, **_k: calls.append("write") or {})
    monkeypatch.setattr(crs, "converge", lambda *_a, **_k: True)
    a = argparse.Namespace(fresh=True, wait=1, handoff_timeout=1, nx=None, fallback_resume=True,
                           repo=str(tmp_path), endpoint="")
    try:
        crs._roll(a, [], [], [], {"idle"}, None)
    except Exception:  # noqa: BLE001 -- only the order of the first two calls is under test
        pass
    assert calls[:2] == ["prune", "write"]


class TestTheWriteTimeWrapper:
    """`_prune_handoffs_at_write` is what `_roll` really calls: it must prune, log, and never raise."""

    @pytest.fixture()
    def logged(self, crs, monkeypatch, tmp_path):
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(tmp_path))
        lines: list[str] = []
        monkeypatch.setattr(crs, "log", lines.append)
        return lines

    def test_it_prunes_the_continuations_directory_and_logs_the_count(self, crs, logged, tmp_path) -> None:
        directory = tmp_path / "continuations" / "i1"
        directory.mkdir(parents=True)
        now = time.time()
        old = _aged(directory / f"{'a' * 32}.md", 9, now)
        fresh = _aged(directory / f"{'b' * 32}.md", 1, now)
        outside = _aged(tmp_path / f"{'c' * 32}.md", 30, now)
        crs._prune_handoffs_at_write()
        assert not old.exists() and fresh.exists() and outside.exists()
        assert any("pruned 1 continuation file(s)" in line for line in logged)

    def test_a_failing_prune_is_logged_and_never_raised(self, crs, logged, monkeypatch) -> None:
        def boom(*_a, **_k):
            raise RuntimeError("disk on fire")

        monkeypatch.setattr(crs._cont(), "prune", boom)
        crs._prune_handoffs_at_write()  # must not raise
        assert any("handoff prune skipped" in line and "disk on fire" in line for line in logged)
