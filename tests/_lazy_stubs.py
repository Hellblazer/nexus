# SPDX-License-Identifier: AGPL-3.0-or-later
"""Autouse stubs that must not import the module they stub (moved out of ``tests/conftest.py``, nexus-zzbtl).

Two autouse fixtures used to import ``nexus.mcp.core`` and ``nexus.plans.request_coverage`` in every test
process. ``nexus.mcp.core`` reads ``src/nexus/procedures/*.lua`` at import and ``request_coverage`` reads
``src/nexus/tables/rdr-lifecycle.toml``, so every meta-test surface recorded those reads and a ``.lua`` edit
selected 258 of 269 meta-tests. ``tests/conftest.py`` keeps thin autouse wrappers that delegate here.

The rule: a stub is applied at once to a module that is already in ``sys.modules``, and for one that is
not, a ``sys.meta_path`` finder lives for the test's duration and applies the stub right after the
module's own ``exec_module``. A test that imports the module in its body therefore still gets the stub,
and a test that never imports it never loads it. The finder is removed at teardown; the patch is
undone by the test's ``monkeypatch``.
"""
from __future__ import annotations

import functools
import sys
from collections.abc import Callable, Iterator, Mapping
from importlib.machinery import ModuleSpec
from types import ModuleType
from typing import Any

import pytest

GENERALIZER_MODULE = "nexus.mcp.core"
GENERALIZER_NAME = "_generalize_grown_match_description"
REQUEST_COVERAGE_MODULE = "nexus.plans.request_coverage"


class PostExecPatchFinder:
    """A ``sys.meta_path`` finder that runs a hook on a named module right after the module executes.

    ``find_spec`` asks the other finders for the real spec and puts the hook behind the loader's
    ``exec_module``, so the hook sees the finished module, once per execution (a test that pops the
    module from ``sys.modules`` and imports it again gets the hook again). Names it has no hook for
    return ``None`` at once.
    """

    def __init__(self, hooks: Mapping[str, Callable[[ModuleType], None]]) -> None:
        self._hooks = dict(hooks)

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> ModuleSpec | None:
        hook = self._hooks.get(fullname)
        if hook is None:
            return None
        spec: ModuleSpec | None = None
        for finder in sys.meta_path:
            if finder is self:
                continue
            find = getattr(finder, "find_spec", None)
            if find is None:
                continue
            spec = find(fullname, path, target)
            if spec is not None:
                break
        if spec is None:
            return None
        loader = spec.loader
        if loader is None or not hasattr(loader, "exec_module"):
            raise RuntimeError(f"cannot hook {fullname}: its loader {loader!r} has no exec_module")
        original = loader.exec_module

        def exec_module(module: ModuleType) -> None:
            original(module)
            hook(module)

        loader.exec_module = exec_module  # type: ignore[method-assign]  # one loader per spec, so per import
        return spec


def stub_plan_grow_generalizer(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Stub the grow-time match-text generalizer (nexus-93cc6 D2) without importing ``nexus.mcp.core`` up front."""
    if request.node.get_closest_marker("plan_grow_generalizer"):
        yield
        return
    from unittest.mock import AsyncMock  # noqa: PLC0415 — test-only import

    stub = AsyncMock(return_value=None)

    def apply(module: ModuleType) -> None:
        monkeypatch.setattr(module, GENERALIZER_NAME, stub)

    loaded = sys.modules.get(GENERALIZER_MODULE)
    if loaded is not None:
        apply(loaded)
    finder = PostExecPatchFinder({GENERALIZER_MODULE: apply})
    installed_in = sys.meta_path  # held, so a test that replaces sys.meta_path wholesale cannot leave the finder in this list
    installed_in.insert(0, finder)
    try:
        yield
    finally:
        for finders in (installed_in, sys.meta_path):
            if finder in finders:
                finders.remove(finder)


def guard_live_structured_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    """Body of the ``_no_live_structured_extraction`` autouse fixture; its contract is in the conftest wrapper's docstring."""
    from nexus.operators import dispatch as _dispatch  # noqa: PLC0415 — test-only import
    from nexus.plans import eligibility as _eligibility  # noqa: PLC0415 — test-only import
    from nexus.plans import switches as _switches  # noqa: PLC0415 — test-only import

    monkeypatch.delenv("NX_ANSWER_STRUCTURED_EXTRACT", raising=False)
    monkeypatch.delenv("NX_ANSWER_KIND_ELIGIBILITY", raising=False)
    monkeypatch.delenv("NX_ANSWER_RESOLUTION_REPAIR", raising=False)  # RDR-147: tests read the shipped default (on since Phase 2); a developer's export must not change it
    monkeypatch.delenv("NX_ANSWER_POOL_KEY_SCAN", raising=False)  # RDR-250: ships off; a developer's export must not turn the pool scan on in a test
    monkeypatch.setenv("NX_ANSWER_COVERAGE", "0")
    real = _dispatch.claude_dispatch

    @functools.wraps(real)
    async def _guarded(*args, **kwargs):
        if kwargs.get("operator") == "request_coverage_extract":
            raise RuntimeError("a unit test must not make the live structured extraction call; patch claude_dispatch")
        # RDR-232 Phase 3 (nexus-jypmj.3.3): nx_answer now hands the runner a coverage boundary, whose facet
        # assessment is an operator_check call. A unit test that drives the real runner with its own operator stubs
        # must not reach a live model through it either: the call fails the way an assessor outage does (state
        # unassessed). A test about the assessment stubs the dispatcher or patches claude_dispatch, as the ledger tests do.
        prompt = str(args[0]) if args else str(kwargs.get("prompt", ""))
        # The marker is the ledger module's own constant, so retuning the prompt cannot silently unguard the suite
        # (tests/test_rdr232_coverage_ledger.py pins that the built instruction carries it).
        from nexus.plans.coverage_ledger import INSTRUCTION_MARKER  # noqa: PLC0415 — test-only import, taken when an operator_check is dispatched

        if kwargs.get("operator") == "operator_check" and INSTRUCTION_MARKER in prompt:
            raise RuntimeError("a unit test must not make the live coverage assessment call; stub the dispatcher or patch claude_dispatch")
        return await real(*args, **kwargs)

    monkeypatch.setattr(_dispatch, "claude_dispatch", _guarded)
    _eligibility.reset_library_memo()
    _eligibility._warned_libraries.clear()
    _switches.reset_warned()
    # nexus-jypmj.16: the guard above makes every extraction in the suite fail (outcome ``error``), which is the
    # failure run the process-level warning counts; each test starts with no run counted and the warning unspent.
    # Only a module that is already loaded holds a count: one imported later in the test body starts at zero, and
    # the next test's setup resets it, so this fixture never imports the module (it reads a lifecycle table at import).
    loaded = sys.modules.get(REQUEST_COVERAGE_MODULE)
    if loaded is not None:
        loaded.reset_extraction_health()
