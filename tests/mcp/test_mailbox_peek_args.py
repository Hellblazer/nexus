# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-c6t9v.1.19: ``mailbox_peek`` takes no arguments, and a call that passes one is refused.

FastMCP drops an argument a tool does not declare. For this tool that was not harmless: a call such as
``{"subspace": "mailbox/other"}`` did one engine read of the caller's own mailbox and moved the caller's per-thread
cursor, so the reference was gone from the next prompt. These tests drive the tool through the server's ``call_tool``
(argument validation included) and pin that a refused call reaches nothing: no tool body, no token lookup, no engine
request, and the cursor stays where it was.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase

from nexus.mcp import core
from nexus.mcp import mail_peek as mp
from tests.mcp.test_mailbox_peek import REF_A, World, context, ref


@pytest.fixture(autouse=True)
def _fresh_state():
    mp.reset_for_tests()
    yield
    mp.reset_for_tests()


class _Tripwire:
    """Stands in for ``mail_peek.default_deps``: counts how many times the tool body got as far as asking for its deps."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.calls = 0

    def __call__(self) -> mp.Deps:
        self.calls += 1
        return self.world.deps()


def _call(arguments: dict[str, Any]) -> Any:
    return asyncio.run(core.mcp.call_tool("mailbox_peek", arguments))


def _text(result: Any) -> str:
    return "".join(block.text for block in result.content if getattr(block, "type", "") == "text")


@pytest.mark.parametrize("arguments", [{"subspace": "mailbox/other"}, {"x": 1}, {"subspace": "mailbox/other", "x": 1}])
def test_a_call_that_passes_an_argument_is_refused_before_any_read_and_the_cursor_stays(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any],
) -> None:
    w = World(answers=[{"messages": [ref(REF_A)]}])
    trip = _Tripwire(w)
    monkeypatch.setattr(mp, "default_deps", trip)

    with pytest.raises(ToolError) as refused:
        _call(arguments)

    assert "mailbox_peek" in str(refused.value)
    assert trip.calls == 0, "the tool body must not run"
    assert w.reads == [] and w.probes == 0 and w.lookups == [], "no engine request of any kind"

    shown = context(_text(_call({})))
    assert f"Nexus mailbox reference {REF_A}" in shown, "the refused call did not consume the reference"
    assert len(w.reads) == 1


def test_a_call_with_no_arguments_still_reads_once_and_returns_the_references(monkeypatch: pytest.MonkeyPatch) -> None:
    w = World(answers=[{"messages": [ref(REF_A)]}])
    trip = _Tripwire(w)
    monkeypatch.setattr(mp, "default_deps", trip)

    result = _call({})

    assert not result.is_error
    assert f"Nexus mailbox reference {REF_A}" in context(_text(result))
    assert trip.calls == 1 and len(w.reads) == 1


def test_the_published_input_schema_still_has_no_properties() -> None:
    tool = {t.name: t for t in asyncio.run(core.mcp.list_tools())}["mailbox_peek"]
    assert tool.input_schema.get("properties", {}) == {}


def test_only_this_tool_forbids_extra_arguments() -> None:
    """The refusal is per tool: FastMCP's shared argument base and every other tool keep dropping unknown arguments."""
    forbidding = sorted(
        t.name for t in core.mcp._tool_manager.list_tools() if t.fn_metadata.arg_model.model_config.get("extra") == "forbid"
    )
    assert forbidding == ["mailbox_peek"]
    assert ArgModelBase.model_config.get("extra") != "forbid"
