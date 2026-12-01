# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stand-in serves what the released app's tool definitions say (nexus-scmcs.3): names, descriptions, input schemas
and the stale status; and a rule can script staleness the way a user's own edit would make it happen."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client

from tests.prose_edit.test_markup_standin import ACC, _proposed, _session, _write_fixture_doc, standin, suggest


def test_a_rule_can_mark_a_suggestion_stale_and_the_reply_says_why_as_the_app_does(tmp_path: Path) -> None:
    app = _proposed(tmp_path, decisions={"accepted": [1], "stale": [2], "default": "rejected"})
    listed = app.list_suggestions()["suggestions"]
    by_edit = {int(s["note"].split()[1].rstrip(":")): s for s in listed}
    assert by_edit[2]["status"] == "stale" and by_edit[2]["reason"] == "edited"
    assert all("reason" not in by_edit[n] for n in (1, 3, 6))      # no other status carries a reason
    # the review treats a stale suggestion as held, as list_suggestions' own description tells the skill to
    sent = [{"n": n, "id": s["id"], "find": s["find"], "replace": s["replace"]} for n, s in by_edit.items()]
    mapped = suggest.map_statuses(sent, listed)
    assert mapped["accept"] == [1] and mapped["reject"] == [3, 6] and mapped["hold"] == [2]


def test_a_stale_reply_is_flagged_as_invented_in_the_calls_log_and_an_edit_has_one_decision(tmp_path: Path) -> None:
    log = tmp_path / "calls.jsonl"
    app = _proposed(tmp_path / "d", decisions={"stale": [1]}, calls_path=log)
    app.list_suggestions()
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert any("stale" in why for r in rows if r["tool"] == "list_suggestions" for why in r.get("invented", []))
    for bad in ({"stale": [1], "accepted": [1]}, {"stale": [1], "rejected": [1]}, {"stale": "1"}):
        with pytest.raises(ValueError):
            standin.check_rule(bad)
    assert standin.check_rule({"default": "stale"}) == {"default": "stale"}


def test_get_document_refuses_a_format_it_does_not_serve_and_says_the_reply_was_invented(tmp_path: Path) -> None:
    log = tmp_path / "calls.jsonl"
    app = standin.Standin(calls_path=log)
    app.open_document(str(_write_fixture_doc(tmp_path)))
    assert app.get_document(format="markdown")["blocks"]
    with pytest.raises(standin.StandinError, match="html"):
        app.get_document(format="html")
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["ok"] is False and rows[-1]["invented"]


async def _tools(tmp_path: Path) -> dict[str, Any]:
    params = StdioServerParameters(command=sys.executable, args=[str(ACC / "markup_standin.py")],
                                   env={**get_default_environment(), "MARKUP_STANDIN_STATE": str(tmp_path / "s.json")})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()
        return {t.name: t for t in (await session.list_tools()).tools}


def test_the_server_names_the_apps_tools_with_the_apps_descriptions_and_no_app_state(tmp_path: Path) -> None:
    tools = asyncio.run(_tools(tmp_path))
    # app_state is a Debug-build tool the released app does not serve, and the skill is told not to call it
    assert set(tools) == {"open_document", "get_document", "propose_edits", "list_suggestions", "undo", "save_document"}
    for name, text in (("open_document", standin.OPEN_DESCRIPTION), ("get_document", standin.GET_DESCRIPTION),
                       ("propose_edits", standin.PROPOSE_DESCRIPTION), ("list_suggestions", standin.LIST_DESCRIPTION),
                       ("undo", standin.UNDO_DESCRIPTION), ("save_document", standin.SAVE_DESCRIPTION)):
        assert tools[name].description == text, name
    assert "pending (waiting for the user), accepted, rejected, or stale" in tools["list_suggestions"].description
    assert "expected (that block's hash)" in tools["propose_edits"].description


def test_the_input_schemas_are_the_apps_expected_hash_required_and_from_limit_format_on_get_document(tmp_path: Path) -> None:
    tools = asyncio.run(_tools(tmp_path))
    schema = tools["propose_edits"].input_schema
    edit = schema["$defs"]["Edit"]
    assert schema["required"] == ["edits"]
    assert schema["properties"]["edits"]["minItems"] == 1 and schema["properties"]["edits"]["maxItems"] == 200
    assert sorted(edit["required"]) == ["block", "expected", "find", "replace"]
    assert {k: v["type"] for k, v in edit["properties"].items()} == {"block": "integer", "expected": "string", "find": "string",
                                                                    "replace": "string", "note": "string"}
    assert set(tools["get_document"].input_schema["properties"]) == {"from", "limit", "format"}
    assert tools["get_document"].input_schema.get("required", []) == []
    assert tools["open_document"].input_schema["required"] == ["path"]
    for name in ("list_suggestions", "undo", "save_document"):
        assert tools[name].input_schema["properties"] == {}


def test_an_edit_without_expected_is_refused_by_the_schema_and_nothing_is_proposed(tmp_path: Path) -> None:
    doc = _write_fixture_doc(tmp_path)
    no_hash = {"block": 1, "find": "basically ordered", "replace": "ordered", "note": "Edit 1: hedge"}
    got = asyncio.run(_session(tmp_path, "x", None, [("open_document", {"path": str(doc)}), ("propose_edits", {"edits": [no_hash]}),
                                                     ("list_suggestions", {})]))
    assert got[1][0] is True and "expected" in got[1][1]          # a validation error naming the missing field
    assert got[2][1]["suggestions"] == []                         # and nothing was proposed
