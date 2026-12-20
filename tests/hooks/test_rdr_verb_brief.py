# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``nexus.hooks.rdr_verb`` after SessionStart progressive disclosure (T2 nexus/design-sessionstart-progressive-disclosure-2026-11-20).

A healthy RDR tree is silent at session start: its count line is built and not printed (the ``rdr`` topic of ``nx brief``
was removed, nexus-hczdo). What still prints
at session start is every line that asks for an action or says a check was cut short: the not-indexed verdict and remedy, the
unknown-index-state verdict, the late-T2 note, and the unchecked-fix pointers. The rest of the verb is tested in
``tests/hooks/test_rdr_verb.py``.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from nexus.hooks import rdr_verb as rdr_hook_module

#: ``docs/rdr`` as the hook prints it: relative, with the platform separator.
_RDR_REL = os.path.join("docs", "rdr")


@pytest.fixture()
def rdr_hook_mod():
    return rdr_hook_module


@pytest.fixture(autouse=True)
def _reset_module_state(monkeypatch):
    """``rdr_verb`` is one shared module, so its module-level run state must not leak between tests. ``_run`` starts
    the T2 fetch thread before anything a test stubs, so the read under it answers empty here and no thread opens the
    engine (the storage-touch guard's thread_touch)."""
    monkeypatch.setattr("nexus.db.t2_reads.rdr_rows", lambda project: [])
    state = (rdr_hook_module._RESOLUTION_FAILURES, rdr_hook_module._T2_ROWS_CACHE, rdr_hook_module._T2_LATE, rdr_hook_module._T2_PENDING)
    for each in state:
        each.clear()
    yield
    for each in state:
        each.clear()


def _rdr_tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "docs" / "rdr").mkdir(parents=True)
    (root / "docs" / "rdr" / "rdr-001-x.md").write_text("---\nstatus: draft\n---\n# x\n", encoding="utf-8")
    return root


def _stub_tree(mod, monkeypatch, root, *, indexed, statuses=None) -> None:
    monkeypatch.setattr(mod, "_repo_root", lambda: root)
    monkeypatch.setattr(mod, "_repo_name", lambda r: "repo")
    monkeypatch.setattr(mod, "_resolve_rdr_collection", lambda r: "rdr__1-1__voyage-context-3__v1")
    monkeypatch.setattr(mod, "_collection_exists", lambda target: indexed)
    monkeypatch.setattr(mod, "_load_all_t2_statuses", lambda repo: statuses if statuses is not None else {})


def test_a_healthy_start_prints_nothing_and_a_late_t2_still_says_so(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    """Indexed tree, T2 statuses late: the count line is gone from the hook but the late note (a fire-only notice
    that the fix pointers may be incomplete) still prints, unindented now that no count line precedes it."""
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    _stub_tree(mod, monkeypatch, root, indexed=True)
    monkeypatch.setattr(mod, "_load_all_t2_statuses", lambda repo: (mod._T2_LATE.add(repo), {})[1])
    out = mod.run(None).stdout or ""
    assert out == mod._T2_LATE_NOTE, out


def test_not_indexed_still_prints_the_count_line_and_the_remedy_at_session_start(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    _stub_tree(mod, monkeypatch, root, indexed=False)
    out = mod.run(None).stdout or ""
    assert out.startswith(f"RDR: 1 documents (1 RDRs) in {_RDR_REL} but NOT indexed."), out
    assert f"Run: nx index repo {root}" in out


def test_a_not_indexed_tree_prints_the_remedy_but_not_the_fix_check_pointer_when_nothing_was_edited(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    _stub_tree(mod, monkeypatch, root, indexed=False, statuses={"1": "draft"})
    monkeypatch.setattr(mod, "_load_gated_commits", lambda repo: {})
    monkeypatch.setattr(mod, "_load_gated_blobs", lambda repo: {})
    monkeypatch.setattr(mod, "configure_hook_logging", lambda: None)
    lines = mod._summary().lines
    assert lines[0] == f"RDR: 1 documents (1 RDRs: 1 draft) in {_RDR_REL} but NOT indexed.", lines
    assert any("Run: nx index repo" in ln for ln in lines)


def test_the_hook_verb_configures_its_own_logging_before_it_starts_workers(rdr_hook_mod, tmp_path, monkeypatch) -> None:
    mod = rdr_hook_mod
    root = _rdr_tree(tmp_path)
    _stub_tree(mod, monkeypatch, root, indexed=True)
    configured: list[str] = []
    monkeypatch.setattr(mod, "configure_hook_logging", lambda: configured.append("hook"))
    mod.run(None)
    assert configured == ["hook"]
