# SPDX-License-Identifier: AGPL-3.0-or-later
"""The autouse stubs of ``tests/conftest.py`` do not import the modules they stub (nexus-zzbtl).

``nexus.mcp.core`` reads the ``.lua`` procedures at import and ``nexus.plans.request_coverage`` reads the
lifecycle table, so a process that imports them for every test makes every meta-test surface depend on both.
The stubs now patch a loaded module at once and a module imported later in the test body right after its exec
(``tests/_lazy_stubs.py``). The subprocess tests run real pytest on a tiny project whose conftest wraps the
same helpers the repo conftest wraps, so ``sys.modules`` is the process's own and not this suite's.
"""
from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import nexus.mcp.core as core  # imported at collection on purpose: the "collection import" case
from nexus.operators import dispatch
from tests._lazy_stubs import PostExecPatchFinder

REPO = Path(__file__).resolve().parent.parent


# --- in-process, under the repo's own autouse fixtures -------------------------------------------------


def test_collection_import_gets_the_generalizer_stub() -> None:
    """A module imported at collection is patched at setup: the live generalizer is never the one called."""
    assert asyncio.run(core._generalize_grown_match_description(question="q", plan_json="{}")) is None
    assert core._generalize_grown_match_description.__class__.__name__ == "AsyncMock"


@pytest.mark.plan_grow_generalizer
def test_marker_releases_the_generalizer_stub() -> None:
    assert core._generalize_grown_match_description.__class__.__name__ != "AsyncMock"
    assert asyncio.iscoroutinefunction(core._generalize_grown_match_description)


def test_live_structured_extraction_still_fails_loudly() -> None:
    with pytest.raises(RuntimeError, match="live structured extraction"):
        asyncio.run(dispatch.claude_dispatch("prompt", operator="request_coverage_extract"))


# --- the finder, on a synthetic module ----------------------------------------------------------------


@pytest.fixture
def synthetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "lazy_stub_probe_mod.py").write_text("SEEN = 'exec-finished'\n\ndef live():\n    return 'live'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "lazy_stub_probe_mod", raising=False)
    yield "lazy_stub_probe_mod"
    sys.modules.pop("lazy_stub_probe_mod", None)


def test_finder_runs_the_hook_after_exec_and_only_for_its_name(synthetic: str) -> None:
    calls: list[str] = []

    def hook(module) -> None:
        calls.append(module.SEEN)  # the module body has run when the hook sees it
        module.live = lambda: "stub"

    finder = PostExecPatchFinder({synthetic: hook})
    sys.meta_path.insert(0, finder)
    try:
        mod = importlib.import_module(synthetic)
        assert calls == ["exec-finished"]
        assert mod.live() == "stub"
        importlib.import_module("json.tool")  # a name with no hook is untouched
        assert calls == ["exec-finished"]
        sys.modules.pop(synthetic)  # a re-import executes again, so the hook runs again
        assert importlib.import_module(synthetic).live() == "stub"
        assert calls == ["exec-finished", "exec-finished"]
    finally:
        sys.meta_path.remove(finder)
    sys.modules.pop(synthetic)
    assert importlib.import_module(synthetic).live() == "live"  # removed finder: no hook


def test_finder_leaves_a_missing_module_to_the_normal_error() -> None:
    finder = PostExecPatchFinder({"lazy_stub_no_such_module": lambda m: None})
    sys.meta_path.insert(0, finder)
    try:
        with pytest.raises(ModuleNotFoundError):
            __import__("lazy_stub_no_such_module")
    finally:
        sys.meta_path.remove(finder)


# --- a real pytest run on a tiny project: what is in sys.modules, and the mid-body import ---------------

_CONFTEST = """
import sys
from collections.abc import Iterator
import pytest
sys.path.insert(0, {repo!r})
from tests import _lazy_stubs

@pytest.fixture(autouse=True)
def _stub_plan_grow_generalizer(request, monkeypatch) -> Iterator[None]:
    yield from _lazy_stubs.stub_plan_grow_generalizer(request, monkeypatch)

@pytest.fixture(autouse=True)
def _no_live_structured_extraction(monkeypatch) -> None:
    _lazy_stubs.guard_live_structured_extraction(monkeypatch)
"""

_NEVER = """
import sys

def test_neither_module_is_loaded():
    assert "nexus.mcp.core" not in sys.modules
    assert "nexus.plans.request_coverage" not in sys.modules

def test_still_not_loaded_after_a_second_test():
    assert "nexus.mcp.core" not in sys.modules
    assert "nexus.plans.request_coverage" not in sys.modules
"""

_MIDBODY = """
import asyncio
import pytest

def test_1_import_in_the_body_gets_the_stub():
    import nexus.mcp.core as core
    from nexus.plans import request_coverage as rc
    assert core._generalize_grown_match_description.__class__.__name__ == "AsyncMock"
    assert asyncio.run(core._generalize_grown_match_description(question="q", plan_json="{}")) is None
    rc._consecutive_failures = 3  # a failure run left by this test

def test_2_next_test_sees_the_stub_on_the_loaded_module_and_a_reset_run():
    import nexus.mcp.core as core
    from nexus.plans import request_coverage as rc
    assert core._generalize_grown_match_description.__class__.__name__ == "AsyncMock"
    assert rc._consecutive_failures == 0

@pytest.mark.plan_grow_generalizer
def test_3_marker_sees_the_live_function_so_the_patch_was_undone():
    import nexus.mcp.core as core
    assert core._generalize_grown_match_description.__class__.__name__ != "AsyncMock"

def test_4_after_the_marker_the_stub_is_back():
    import nexus.mcp.core as core
    assert core._generalize_grown_match_description.__class__.__name__ == "AsyncMock"

def _finders_left():
    import sys
    return [f for f in sys.meta_path if type(f).__name__ == "PostExecPatchFinder"]

def test_5_the_finder_is_removed_at_teardown():
    assert len(_finders_left()) == 1  # this test's own, installed at setup; the earlier tests' are gone

def test_6_a_test_that_replaces_sys_meta_path_wholesale_leaves_no_finder_behind(monkeypatch):
    import sys
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))  # a copy: the fixture's finder is in both lists

def test_7_the_wholesale_replacement_left_nothing_in_the_original_list():
    assert len(_finders_left()) == 1
"""

_COLLECTION = """
import asyncio
import nexus.mcp.core as core

def test_collection_import_gets_the_stub():
    assert core._generalize_grown_match_description.__class__.__name__ == "AsyncMock"
    assert asyncio.run(core._generalize_grown_match_description(question="q", plan_json="{}")) is None
"""


def _run_project(tmp_path: Path, body: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "conftest.py").write_text(_CONFTEST.format(repo=str(REPO)))
    (tmp_path / "test_case.py").write_text(textwrap.dedent(body))
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n    plan_grow_generalizer: opt out of the generalizer stub\n")
    env = {**os.environ, "NX_TEST_T2_SUBSTRATE": "none"}  # the tiny project needs no engine, so it takes no build lease
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
         "-c", str(tmp_path / "pytest.ini"), "--rootdir", str(tmp_path), str(tmp_path / "test_case.py")],
        cwd=tmp_path, capture_output=True, text=True, timeout=120, env=env,
    )


@pytest.mark.parametrize(
    ("body", "passed"),
    [(_NEVER, 2), (_MIDBODY, 7), (_COLLECTION, 1)],
    ids=["never-imported", "imported-mid-body", "imported-at-collection"],
)
def test_real_pytest_run(tmp_path: Path, body: str, passed: int) -> None:
    done = _run_project(tmp_path, body)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"{passed} passed" in done.stdout, done.stdout
