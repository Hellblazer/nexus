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
    assert served - full == codex_profile.CODEX_ONLY_TOOLS
    assert {"hook_auto_approve", "hook_subagent_rules", "hook_subagent_start", "daemon_uninstall"} <= full
    assert _by_name(codex["nexus-catalog"]).keys() == _by_name(claude["nexus-catalog"]).keys()


def test_only_codex_nexus_offers_self_promotion_with_just_a_name(codex, claude) -> None:
    tool = _by_name(codex["nexus"])["identity_promote"]
    assert "identity_promote" not in _by_name(claude["nexus"]) | _by_name(codex["nexus-catalog"])
    assert set(tool["inputSchema"]["properties"]) == {"name"}
    assert tool["inputSchema"]["required"] == ["name"]
    assert tool["annotations"]["readOnlyHint"] is False
    assert tool["annotations"]["destructiveHint"] is True


def test_the_tools_a_codex_user_needs_are_still_served(codex) -> None:
    served = set(_by_name(codex["nexus"]))
    assert {"search", "query", "store_put", "store_get", "memory_put", "memory_get", "scratch", "scratch_manage",
            "nx_answer", "mailbox_send", "mailbox_peek", "tuple_in", "tuple_out", "tuple_ack", "tuple_subscriptions",
            "answer_plan_search", "procedure_run", "setup", "setup_status", "traverse"} <= served


_STRUCTURE = ("type", "enum", "default", "const", "items", "anyOf", "oneOf", "allOf", "additionalProperties", "minimum", "maximum",
              "minItems", "maxItems", "format", "$ref")


def _words(text: str) -> str:
    return " ".join(text.split())


def test_a_codex_tool_keeps_its_arguments_and_the_start_of_its_description(codex, claude) -> None:
    """Every argument of every tool: the same names and the same shape (type, enum, default, items, the unions), a description
    that still starts as the original did, and a description cut only to the argument limit, unless the profile keeps it whole."""
    arguments = cut = whole = 0
    for server in ("nexus", "nexus-catalog"):
        full = _by_name(claude[server])
        for tool in codex[server]:
            if tool["name"] in codex_profile.CODEX_ONLY_TOOLS:
                continue  # no Claude original to compare with; test_the_push_claim_tool_is_served_to_codex_only
            original = full[tool["name"]]
            where = f"{server}/{tool['name']}"
            kept_whole = codex_profile.KEEP_FULL_ARGUMENTS.get(tool["name"], frozenset())
            assert tool["inputSchema"].get("required") == original["inputSchema"].get("required"), where
            new_props, old_props = tool["inputSchema"].get("properties", {}), original["inputSchema"].get("properties", {})
            assert new_props.keys() == old_props.keys(), where
            for name, prop in old_props.items():
                got = new_props[name]
                for key in _STRUCTURE:
                    assert got.get(key) == prop.get(key), f"{where}.{name}.{key}"
                arguments += 1
                old_text, new_text = _words(prop.get("description", "")), got.get("description", "")
                assert bool(old_text) == bool(new_text), f"{where}.{name} lost or gained a description"
                if kept_whole is None or name in kept_whole:
                    assert new_text == old_text, f"{where}.{name} is kept whole"
                    whole += 1
                else:
                    assert len(new_text) <= codex_profile.ARGUMENT_LIMIT + 3, f"{where}.{name} ({len(new_text)})"
                    assert old_text.startswith(new_text.removesuffix("...").rstrip()), f"{where}.{name} starts otherwise"
                    cut += new_text != old_text
            description = tool["description"]
            assert description.strip(), where
            first = _words(codex_profile.codex_text(original["description"]).split("\n\n")[0])
            assert _words(description).startswith(first[:60]), where
            assert len(description) <= max(codex_profile.DESCRIPTION_LIMIT + 3, len(codex_profile.codex_text(
                original["description"].strip().split("\n\n")[0]))), where
    assert arguments > 150 and cut > 20 and whole >= 2, (arguments, cut, whole)  # a pass over nothing is not a pass


def test_setups_mode_description_stays_whole_and_another_long_argument_is_cut(codex, claude) -> None:
    served, original = _by_name(codex["nexus"]), _by_name(claude["nexus"])
    mode_old = _words(original["setup"]["inputSchema"]["properties"]["mode"]["description"])
    assert len(mode_old) > codex_profile.ARGUMENT_LIMIT + 3, "non-vacuous: setup's mode is longer than the argument limit"
    assert served["setup"]["inputSchema"]["properties"]["mode"]["description"] == mode_old
    scope_old = _words(original["nx_answer"]["inputSchema"]["properties"]["scope"]["description"])
    scope_new = served["nx_answer"]["inputSchema"]["properties"]["scope"]["description"]
    assert len(scope_old) > 500 and len(scope_new) <= codex_profile.ARGUMENT_LIMIT + 3 and scope_old.startswith(scope_new.rstrip("."))
    reply = _words(original["tuple_ack"]["inputSchema"]["properties"]["reply"]["description"])
    assert served["tuple_ack"]["inputSchema"]["properties"]["reply"]["description"] == reply


def test_the_claude_profile_is_unchanged(claude) -> None:
    nexus = _by_name(claude["nexus"])
    assert len(claude["nexus"]) == 53 and len(claude["nexus-catalog"]) == 10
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


def test_shortening_cuts_at_a_sentence_end_else_at_a_word_and_never_at_an_abbreviation() -> None:
    cut = codex_profile._shorten  # noqa: SLF001
    assert cut("Short text.") == "Short text."
    assert cut("A full first sentence is here. Then " + "tail " * 60, 60) == "A full first sentence is here."
    early = cut("Hi. Then " + "word " * 60, 60)  # a full stop under 12 characters in is no place to cut
    assert early.endswith("...") and early.startswith("Hi. Then word")
    for abbreviation in ("e.g.", "i.e.", "etc.", "vs."):
        text = f"Use this form of it, {abbreviation} A thing here and then more words " + "w " * 80
        cut_text = cut(text, 70)
        assert cut_text.endswith("..."), (abbreviation, cut_text)
    assert cut("x" * 300, 50) == "x" * 49 + "..."  # one long word still gets cut


def test_an_empty_description_stays_empty_and_a_title_argument_is_not_a_schema_title() -> None:
    assert codex_profile.compact_description("") == "" and codex_profile.compact_description("  \n\n ") == ""
    out = codex_profile.compact_schema({"properties": {"enum_like": {"enum": ["a" * 200], "description": "d " * 100,
                                                                     "examples": ["e" * 200]}}})
    prop = out["properties"]["enum_like"]
    assert prop["enum"] == ["a" * 200] and prop["examples"] == ["e" * 200], "data values are never touched"
    assert len(prop["description"]) <= codex_profile.ARGUMENT_LIMIT + 3
    data = {"title": "a value, not a schema title", "description": "d " * 200}
    kept = codex_profile.compact_schema({"properties": {"p": {"type": "object", "default": data, "examples": [data]}}})
    assert kept["properties"]["p"]["default"] == data and kept["properties"]["p"]["examples"] == [data]


def test_only_a_codex_host_is_told_the_setup_tools_hints(codex, claude) -> None:
    """RDR-228 gave the setup tools no annotations; Codex needs them so the status read does not prompt."""
    served, kept = _by_name(codex["nexus"]), _by_name(claude["nexus"])
    assert served["setup_status"]["annotations"] == {"readOnlyHint": True}
    assert served["setup"]["annotations"] == {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True}
    assert "annotations" not in kept["setup"] and "annotations" not in kept["setup_status"]


def test_a_schema_keyword_holding_a_list_is_compacted_item_by_item_and_other_values_stay() -> None:
    schema = {"type": "object", "properties": {"x": {"anyOf": [
        {"type": "string", "title": "S", "description": "Cut at the end of this sentence. Then " + "w " * 200}, {"type": "null"}, "bare", 3]}}}
    out = codex_profile.compact_schema(schema)["properties"]["x"]["anyOf"]
    assert out[0] == {"type": "string", "description": "Cut at the end of this sentence."}, "a list of schemas is compacted in each item"
    assert out[1:] == [{"type": "null"}, "bare", 3], "a value that is not a schema is left as it is"
    whole = codex_profile.compact_schema(schema, keep=None)["properties"]["x"]["anyOf"][0]["description"]
    assert whole.startswith("Cut at the end of this sentence. Then w w") and len(whole) > 300, "an argument in keep keeps its whole description"


def test_only_the_setup_tools_get_annotations_of_their_own_and_every_other_tool_keeps_its_own() -> None:
    from mcp.types import ToolAnnotations  # noqa: PLC0415

    own = ToolAnnotations(readOnlyHint=True, idempotentHint=True)
    assert codex_profile.codex_annotations("search", own) is own and codex_profile.codex_annotations("search", None) is None
    assert codex_profile.codex_annotations("setup", own) is codex_profile.CODEX_ANNOTATIONS["setup"]
    assert codex_profile.codex_annotations("setup_status", None).read_only_hint is True


def _needs_approval(tool: dict) -> bool:
    """Codex's Auto rule for an MCP tool call (codex-rs/core mcp_tool_call.rs ``requires_mcp_tool_approval``): a read-only tool
    never asks; any other asks unless it says it is neither destructive nor open-world (an absent hint counts as true)."""
    hints = tool.get("annotations", {})
    if hints.get("readOnlyHint", False):
        return False
    return hints.get("destructiveHint", True) or hints.get("openWorldHint", True)


#: The arguments the wake marker spells out for each tool it names. Each must be a parameter the server serves, or the model is told
#: to pass one the tool refuses.
MARKER_ARGUMENTS = {
    "tuple_in": ("subspace", "keys_pattern", "claimant", "lease_s", "timeout_s"),
    "tuple_ack": ("claim_id", "claimant", "reply"),
    "tuple_release": ("claim_id", "claimant"),
    "ci_owner_ack": ("base", "sha", "nonce"),
}
#: The mailbox tools docs/cli-reference.md (nx codex wake) says Codex does not ask approval for.
DOCUMENTED_NO_PROMPT = ("tuple_subscriptions", "tuple_in", "tuple_rd", "tuple_ack", "tuple_release", "mailbox_send")


def _marker_text() -> str:
    path = Path(__file__).resolve().parents[1] / "codex/conexus/hooks/mail-wake.md"
    return " ".join(path.read_text(encoding="utf-8").split())


def test_every_tool_the_wake_marker_names_runs_without_an_approval_prompt(codex) -> None:
    """nexus-c6t9v.3.5: a wake turn has nobody to answer an approval prompt, and a call that raises one stops the turn there
    (real-model probe, Codex 0.178.0-alpha.5, approvalPolicy on-request: an unannotated tool raised
    mcpServer/elicitation/request and the turn never completed; read-only and non-destructive tools ran). The rule used is
    that release's Auto mode; another Codex release may differ."""
    import re  # noqa: PLC0415

    named = set(re.findall(r"mcp__nexus__(\w+)", _marker_text()))
    served = _by_name(codex["nexus"])
    # The tool set of an unattended wake turn, exactly: a tool added to mail-wake.md has to be added here by a person who read why.
    assert named == {"tuple_subscriptions", "tuple_in", "tuple_ack", "tuple_release", "ci_owner_ack"}, named
    assert not named - served.keys(), f"the marker names tools the server does not serve: {sorted(named - served.keys())}"
    checked = named | set(DOCUMENTED_NO_PROMPT)
    assert not checked - served.keys(), sorted(checked - served.keys())
    prompting = sorted(n for n in checked if _needs_approval(served[n]))
    assert not prompting, f"these tools ask Codex for approval and would stop an unattended wake turn: {prompting}"
    assert _needs_approval({"name": "unannotated"}) and _needs_approval(served["memory_delete"])  # the rule does bite


def test_every_argument_the_wake_marker_spells_out_is_a_served_parameter(codex) -> None:
    served = _by_name(codex["nexus"])
    text = _marker_text()
    for tool, names in MARKER_ARGUMENTS.items():
        assert f"mcp__nexus__{tool}" in text
        properties = served[tool]["inputSchema"]["properties"]
        for name in names:
            assert name in properties, f"the marker tells the model to pass {name} to {tool}, which does not take it ({sorted(properties)})"
            assert name in text, f"{name} is expected in the marker for {tool}"


def test_the_push_claim_tool_is_served_to_codex_only_and_never_asks_for_approval(codex, claude) -> None:
    """nexus-o5x5r: a Claude host lists no ci_push_claim; a Codex host lists exactly the codex-only set, and the tool runs without
    an approval prompt (it writes one row and reaches nothing outside the engine), as an unattended turn cannot answer one."""
    assert codex_profile.CODEX_ONLY_TOOLS == {"ci_push_claim", "ci_owner_ack", "identity_promote"}
    served, kept = _by_name(codex["nexus"]), _by_name(claude["nexus"])
    assert "ci_push_claim" not in kept and "ci_owner_ack" not in kept
    assert set(served) - set(kept) == codex_profile.CODEX_ONLY_TOOLS
    tool = served["ci_push_claim"]
    assert not _needs_approval(tool) and tool["annotations"]["readOnlyHint"] is False, "a write, said so, and still no prompt"
    assert set(tool["inputSchema"]["properties"]) == {"base", "sha", "code"} and set(tool["inputSchema"]["required"]) == {"base", "sha", "code"}


def test_the_owner_ack_tool_is_served_to_codex_only_and_never_asks_for_approval(codex, claude) -> None:
    """nexus-gpuil: the one board write a mail-woken turn may make runs without an approval prompt, as an unattended turn cannot answer one."""
    served, kept = _by_name(codex["nexus"]), _by_name(claude["nexus"])
    assert "ci_owner_ack" in served and "ci_owner_ack" not in kept
    tool = served["ci_owner_ack"]
    assert not _needs_approval(tool) and tool["annotations"]["readOnlyHint"] is False
    assert set(tool["inputSchema"]["properties"]) == {"base", "sha", "nonce"} and set(tool["inputSchema"]["required"]) == {"base", "sha", "nonce"}
