# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-hxa24; src/nexus/mcp/codex_profile.py
# class: U
"""The Codex tool profile (RDR-268): ``NX_MCP_HOST=codex`` serves tool specs that fit Codex's agent-plugin budget.

Codex shows the model an agent plugin's MCP tools only while each spec is at most 8,000 bytes and every agent-plugin
spec together is under 64,000 (openai/codex#44308; ``mcp_tool_exposure.rs`` at rust-v0.177.4). The servers are started
in a child process, once with the Codex host and once without, and their ``tools/list`` entries are measured as the
compact JSON a client receives. The Claude profile must stay what it was.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from nexus.mcp import codex_profile

ROOT = Path(__file__).resolve().parent.parent

_LIST = """
import asyncio, json
from nexus.mcp import catalog, core

async def wire(server):
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in await server.list_tools()]

print(json.dumps({"nexus": asyncio.run(wire(core.mcp)), "nexus-catalog": asyncio.run(wire(catalog.mcp))}))
"""


def _served(host: str | None) -> dict[str, list[dict]]:
    env = {k: v for k, v in os.environ.items() if k != "NX_MCP_HOST"}
    if host is not None:
        env["NX_MCP_HOST"] = host
    done = subprocess.run([sys.executable, "-c", _LIST], env=env, cwd=ROOT, capture_output=True, text=True, timeout=240)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


@pytest.fixture(scope="module")
def codex() -> dict[str, list[dict]]:
    return _served("codex")


@pytest.fixture(scope="module")
def claude() -> dict[str, list[dict]]:
    return _served(None)


def _size(spec: dict) -> int:
    return len(json.dumps(spec, separators=(",", ":"), ensure_ascii=False).encode())


def _sequential_thinking_spec() -> dict:
    path = ROOT / "conexus" / "mcp" / "sequential_thinking.py"
    spec = importlib.util.spec_from_file_location("conexus_sequential_thinking_budget", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return {**module.TOOL, "inputSchema": module.INPUT_SCHEMA}


def _by_name(tools: list[dict]) -> dict[str, dict]:
    return {t["name"]: t for t in tools}


def test_every_codex_spec_fits_and_the_conexus_plugin_fits_the_shared_budget(codex) -> None:
    nexus, catalog = codex["nexus"], codex["nexus-catalog"]
    assert len(nexus) >= 40 and len(catalog) == 10, "the sweep must see the servers' tools, or it passes on nothing"
    sizes = {f"{server}/{t['name']}": _size(t) for server, tools in codex.items() for t in tools}
    over = {name: n for name, n in sizes.items() if n > codex_profile.MAX_TOOL_SPEC_BYTES}
    assert over == {}
    sequential = _size(_sequential_thinking_spec())
    total = sum(sizes.values()) + sequential
    assert total <= codex_profile.PLAN_TOTAL_SPEC_BYTES, (
        f"nexus {sum(_size(t) for t in nexus)}, catalog {sum(_size(t) for t in catalog)}, sequential-thinking {sequential}")
    assert codex_profile.PLAN_TOTAL_SPEC_BYTES < codex_profile.MAX_TOTAL_SPEC_BYTES


def test_the_budget_check_would_fail_for_the_claude_profile(claude) -> None:
    # Non-vacuity: the unprofiled roster is what Codex hides, so the same measure must reject it.
    total = sum(_size(t) for tools in claude.values() for t in tools) + _size(_sequential_thinking_spec())
    assert total > codex_profile.MAX_TOTAL_SPEC_BYTES


def test_codex_drops_only_the_claude_only_and_deprecated_tools(codex, claude) -> None:
    served, full = set(_by_name(codex["nexus"])), set(_by_name(claude["nexus"]))
    assert full - served == codex_profile.DROPPED_TOOLS
    assert {"hook_auto_approve", "hook_subagent_rules", "hook_subagent_start", "daemon_uninstall"} <= full
    assert _by_name(codex["nexus-catalog"]).keys() == _by_name(claude["nexus-catalog"]).keys()


def test_the_tools_a_codex_user_needs_are_still_served(codex) -> None:
    served = set(_by_name(codex["nexus"]))
    assert {"search", "query", "store_put", "store_get", "memory_put", "memory_get", "scratch", "scratch_manage",
            "nx_answer", "mailbox_send", "tuple_in", "tuple_out", "tuple_ack", "tuple_subscriptions",
            "answer_plan_search", "procedure_run", "setup", "setup_status", "traverse"} <= served


def test_a_codex_tool_keeps_its_arguments_and_the_start_of_its_description(codex, claude) -> None:
    for server in ("nexus", "nexus-catalog"):
        full = _by_name(claude[server])
        for tool in codex[server]:
            original = full[tool["name"]]
            where = f"{server}/{tool['name']}"
            assert set(tool["inputSchema"].get("properties", {})) == set(original["inputSchema"].get("properties", {})), where
            assert tool["inputSchema"].get("required") == original["inputSchema"].get("required"), where
            assert (tool["description"].split("\n\n")[0][:60]
                    == codex_profile.codex_text(original["description"]).split("\n\n")[0][:60]), where
            assert tool["description"].strip(), where


def test_the_claude_profile_is_unchanged(claude) -> None:
    nexus = _by_name(claude["nexus"])
    assert len(claude["nexus"]) == 52 and len(claude["nexus-catalog"]) == 10
    assert {"hook_auto_approve", "hook_subagent_start", "daemon_uninstall", "plan_save"} <= nexus.keys()
    answer = nexus["nx_answer"]
    assert len(answer["description"]) > 1500 and "Constraints:" in answer["description"]
    assert "title" in answer["inputSchema"]["properties"]["question"]
    assert len(answer["inputSchema"]["properties"]["scope"]["description"]) > 500


def test_the_profile_is_applied_only_for_the_codex_host(monkeypatch) -> None:
    class Server:
        applied = 0

    server = Server()
    monkeypatch.setattr(codex_profile, "apply_codex_profile", lambda s: setattr(s, "applied", s.applied + 1))
    for value, expected in (("", False), ("claude", False), ("codex", True), (" Codex ", True)):
        monkeypatch.setenv("NX_MCP_HOST", value)
        assert codex_profile.apply_if_codex(server) is expected
    assert server.applied == 2


def test_compaction_keeps_whole_paragraphs_and_cuts_arguments_at_a_sentence() -> None:
    text = "First line.\n\nSecond paragraph.\n\n" + "Constraints: " + "x " * 400
    assert codex_profile.compact_description(text) == "First line.\n\nSecond paragraph."
    assert len(codex_profile.compact_description("y " * 900)) <= codex_profile.DESCRIPTION_LIMIT + 3
    schema = {"title": "T", "type": "object", "required": ["a"], "properties": {
        "title": {"title": "Title", "type": "string", "description": "The note title (e.g. 'a'). Then " + "z " * 200, "default": "keep"}}}
    out = codex_profile.compact_schema(schema)
    assert "title" in out["properties"] and "title" not in out and "title" not in out["properties"]["title"]
    assert out["properties"]["title"]["description"] == "The note title (e.g. 'a')."
    assert out["properties"]["title"]["default"] == "keep" and out["required"] == ["a"]


def test_only_a_codex_host_is_told_the_setup_tools_hints(codex, claude) -> None:
    """RDR-228 gave the setup tools no annotations; Codex needs them so the status read does not prompt."""
    served, kept = _by_name(codex["nexus"]), _by_name(claude["nexus"])
    assert served["setup_status"]["annotations"] == {"readOnlyHint": True}
    assert served["setup"]["annotations"] == {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True}
    assert "annotations" not in kept["setup"] and "annotations" not in kept["setup_status"]
