# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.6, nexus-c6t9v.2.7; scripts/build_codex_plugins.py, codex/conexus/agents
# class: U
"""The generated Codex agent profiles (RDR-268 Steps 9, 10 and 12).

Codex 0.177.4 reads a role file through ``codex-rs/agent-roles/src/agent_role_config.rs``: a key it does not know drops
the whole role, and it says so only on the App Server's stderr. Of the keys it does know, ``apply_role_to_config`` in
``codex-rs/core/src/agent/role.rs`` applies ``developer_instructions``, ``model``, ``model_reasoning_effort``,
``model_reasoning_summary``, ``model_verbosity``, ``personality``, ``service_tier``, ``features`` and ``skills``. These
profiles emit three: ``name``, ``description`` and ``developer_instructions``.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

import pytest
from tests._codex_skills import skill_text
from mcp.server.mcpserver import MCPServer

from nexus.mcp import catalog, codex_profile, core
from tests import _codex_loopback as lb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import build_codex_plugins as builder  # noqa: E402

TREE = ROOT / "codex"
EMIT = {"name", "description", "developer_instructions"}
#: The Claude-only role keys of 268-research-18, plus the two a role file ignores or rejects (268-research-19).
CLAUDE_ONLY = {"color", "effort", "version", "memory", "disallowedTools", "omitClaudeMd", "tools", "model",
               "mcp_servers", "disabled_tools"}
CLAUDE_FORM = re.compile(
    r"mcp__plugin_|CLAUDE_PLUGIN_ROOT|\$\{PLUGIN_ROOT\}|\bSubagentHandback\b|\bSendMessage\b|\bToolSearch\b|"
    r"\bAskUserQuestion\b|\bAgent tool\b|subagent_type|\bTodoWrite\b|`Skill`|\bClaude\b|CLAUDE\.md|~/\.claude")
READ_ONLY = ("code-review-expert", "substantive-critic")
#: A Nexus write the reviewers do not make: called out by name only inside the read-only block.
WRITE_CALL = re.compile(r"mcp__nexus__(?:memory_put|memory_delete|store_put|scratch_manage|tuple_out|mailbox_send)\b|"
                        r"mcp__nexus__scratch\(action=\"put\"|mcp__nexus_catalog__(?:link|update|register)\b")
WRITE_NAME = re.compile(r"\b(?:store_put|memory_put|scratch_manage|tuple_out|mailbox_send)\b")
#: A bead command that writes; the reviewers name a bead to their parent and never run one.
BEAD_WRITE = re.compile(r"\bbd (?:create|update|close|dep|comment)\b")
BINARY = lb.BINARY
#: The load test skips when the binary is absent (the CI hosts); ``test_the_only_declared_skip_is_the_binary_one`` bounds it.
_MAX_SKIP = 1


def _sources() -> dict[str, Path]:
    found = {}
    for directory in ("conexus/agents", "prose-edit/agents"):
        found.update({p.stem: p for p in sorted((ROOT / directory).glob("*.md"))})
    return found


def _profiles() -> dict[str, Path]:
    return {p.stem: p for p in sorted(TREE.glob("*/agents/*.toml"))}


def _load(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_every_shared_role_has_one_profile_and_nothing_else_is_generated() -> None:
    sources = _sources()
    assert len(sources) == 11, "the 10 conexus roles and the prose-edit line editor"
    assert set(_profiles()) == {"nexus-" + stem for stem in sources}


def test_a_profile_emits_only_the_keys_codex_applies_and_all_three_are_filled() -> None:
    profiles = _profiles()
    assert profiles
    for stem, path in profiles.items():
        data = _load(path)
        assert set(data) == EMIT, stem
        assert data["name"] == stem
        assert all(isinstance(data[k], str) and data[k].strip() for k in EMIT), stem
        assert not CLAUDE_ONLY & set(data), stem


def test_a_profile_has_no_claude_form_tool_name_or_path() -> None:
    bad = []
    for stem, path in _profiles().items():
        text = _load(path)["developer_instructions"]
        bad += [f"{stem}: {m[0]}" for m in CLAUDE_FORM.finditer(text)]
    assert not bad, bad[:20]


def test_the_role_body_is_the_shared_source_in_its_codex_form() -> None:
    """The profile carries the whole role (268-research-18 loaded ~20 KB bodies): tool names are the Codex form and the
    plugin's resource links read as plain names, because a role file has no plugin root to resolve them against."""
    text = _load(_profiles()["nexus-developer"])["developer_instructions"]
    assert "mcp__nexus__memory_put" in text and "mcp__nexus__search" in text
    assert "Shared Context Protocol" in text and "](" not in text.split("Shared Context Protocol", 1)[1][:4]
    assert len(text) > 10_000


def test_a_profile_is_a_toml_file_that_round_trips_its_body() -> None:
    """The multi-line string escaping holds for a backslash, a triple quote and a trailing quote."""
    for value in ['a\\b "q" end"', 'x """ y', 'tab\tand\nnewline"', "plain"]:
        assert tomllib.loads("k = " + builder._toml_text(value) + "\n")["k"] == value


def _rule_block(text: str) -> str:
    """The read-only rule inside a rendered reviewer profile or skill: from its title to the next level-2 heading."""
    start = text.index(builder.REVIEWER_RULE_TITLE)
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else len(text)]


def _live_write_tools() -> set[str]:
    """Every tool the Codex-served Nexus servers do not mark read-only, from the live tool list (the annotations a Codex host is shown)."""
    # Pick up Codex-exclusive tools without mutating the default registries that other tests share.
    exclusive = MCPServer("nexus")
    codex_profile.apply_codex_profile(exclusive)
    out: set[str] = set()
    for server in (core.mcp, catalog.mcp, exclusive):
        for tool in server._tool_manager.list_tools():
            if tool.name in codex_profile.DROPPED_TOOLS:
                continue
            hints = codex_profile.codex_annotations(tool.name, tool.annotations)
            if not (hints and hints.read_only_hint):
                out.add("mcp__" + server.name.replace("-", "_") + "__" + tool.name)
    # A tool only a Codex host registers (ci_push_claim, nexus-o5x5r) is not on this process's server, which runs as the Claude host;
    # it writes one row and is not read-only (tests/test_mcp_codex_profile.py holds its annotations).
    out.update("mcp__nexus__" + name for name in codex_profile.CODEX_ONLY_TOOLS)
    return out


def test_the_reviewer_rule_forbids_exactly_the_tools_the_servers_mark_not_read_only() -> None:
    """The list is derived from the servers' annotations, so a tool added to them is in the rule with no edit to the builder."""
    live = _live_write_tools()
    assert len(live) >= 20 and "mcp__nexus__memory_put" in live and "mcp__nexus_catalog__link" in live, "the sweep saw both servers"
    assert "mcp__nexus__search" not in live and "mcp__nexus__tuple_subscriptions" not in live
    assert set(builder.nexus_write_tools()) == live
    for stem in READ_ONLY:
        named = set(re.findall(r"`(mcp__nexus(?:_catalog)?__\w+)`", _rule_block(_load(_profiles()["nexus-" + stem])["developer_instructions"])))
        assert live <= named, sorted(live - named)
        assert named == live, sorted(named ^ live)


@pytest.mark.parametrize("stem", READ_ONLY)
def test_the_rule_states_scratch_as_a_read_and_write_tool_not_as_a_forbidden_one(stem: str) -> None:
    """``scratch`` is one tool with read and write actions: it is not in the forbidden list, and its read actions are named as the reviewer's."""
    block = " ".join(_rule_block(_load(_profiles()["nexus-" + stem])["developer_instructions"]).split())
    forbidden = block.split("and you call none of them:", 1)[1].split("One tool does both", 1)[0]
    assert "mcp__nexus__scratch`" not in forbidden and "mcp__nexus__memory_put" in forbidden
    assert ("`mcp__nexus__scratch` has read and write actions: its `search`, `list`, `get` actions are yours and every other "
            "action is not") in block


def test_nx_answer_is_forbidden_because_it_writes_not_because_it_lacks_an_annotation() -> None:
    """``nx_answer`` saves the plan it grows and a telemetry row, and ``nx_answer_report`` writes one: both are correctly not read-only,
    so the rule names them and tells the reviewer to retrieve with ``search`` and ``query``."""
    tools = {t.name: t for t in core.mcp._tool_manager.list_tools()}
    for name in ("nx_answer", "nx_answer_report"):
        assert tools[name].annotations is not None and tools[name].annotations.read_only_hint is False, name
        assert f"mcp__nexus__{name}" in builder.nexus_write_tools()
    assert "`search` and `query` retrieve" in builder.reviewer_rule(builder.nexus_write_tools())


@pytest.mark.parametrize("stem", READ_ONLY)
def test_a_reviewer_profile_carries_the_read_only_rule_and_leaves_every_record_to_the_parent(stem: str) -> None:
    text = _load(_profiles()["nexus-" + stem])["developer_instructions"]
    assert text.startswith(builder.REVIEWER_RULE_TITLE), "the rule comes first"
    for needle in ("read-only", "Change no file", "Your parent stores every record", "memory_put", "tuple_out",
                   "mailbox_send", "advisory", "carry your thread's identity", "none of those can be told from your parent's", "TARGET_OK", "TARGET_MISMATCH", "uncommitted change"):
        assert needle in " ".join(text.split()), needle
    outside = text.replace(_rule_block(text), "").replace(builder.REVIEWER_GATE_RECORD, "")
    assert not WRITE_CALL.search(outside), WRITE_CALL.search(outside)[0]
    assert not WRITE_NAME.search(outside), WRITE_NAME.search(outside)[0]
    assert not BEAD_WRITE.search(outside), BEAD_WRITE.search(outside)[0]
    assert "Persist Findings" not in outside
    assert "## Gate record" in text, "the verdict record is returned in the final message for the parent to store"


@pytest.mark.parametrize("stem", READ_ONLY)
def test_no_rendered_reviewer_skill_keeps_a_mandatory_write_step(stem: str) -> None:
    """The role skill is what a child reads when no profile is installed, which is the default until `nx codex install-agents`
    runs, so it holds to the same rule as the profile: the same trims, the rule itself, and no write the child must make."""
    skill = skill_text(TREE / "conexus/skills" / stem / "SKILL.md")
    assert builder.REVIEWER_RULE_TITLE in skill and "Your parent stores every record" in skill
    outside = skill.replace(_rule_block(skill), "")
    writes = _live_write_tools() - {"mcp__nexus__scratch"}  # scratch reads too: its put and delete are checked on the next line
    assert len(writes) >= 19
    leaked = [t for t in sorted(writes) if re.search(re.escape(t) + r"\b", outside)]
    assert not leaked, leaked
    assert not re.search(r"mcp__nexus__scratch\(action=\"(?:put|delete)\"", outside)
    assert not WRITE_NAME.search(outside), WRITE_NAME.search(outside)[0]
    assert not BEAD_WRITE.search(outside), BEAD_WRITE.search(outside)[0]
    for needle in ("Persist Findings", "scratch_manage", "Pass `agent=\"" + stem):
        assert needle not in outside, needle
    assert "## Gate record\n\nYou write no record" in skill, "the gate-record section tells the child to return it"
    # the same trims reach the skill body as the profile body: neither carries the shared protocol's persistence steps
    profile = _load(_profiles()["nexus-" + stem])["developer_instructions"]
    for line in ("Name any bead update in your final message", "Name each finding that deserves a bead"):
        assert (line in profile) == (line in skill), line


#: The skills a Codex parent reads when it dispatches a reviewer, and the reviewer each dispatches (``builder._spawn`` renders the
#: dispatch half); the orchestration skill's Review Gate names both.
PARENT_SKILLS = {"review-code": ("code-review-expert",), "substantive-critique": ("substantive-critic",),
                 "rdr-gate-checklist": ("substantive-critic",)}


def _skill_text(name: str) -> str:
    return " ".join(skill_text(TREE / "conexus/skills" / name / "SKILL.md").split())


@pytest.mark.parametrize("name", sorted(PARENT_SKILLS))
def test_a_parent_skill_tells_the_parent_to_store_each_reviewers_record_as_itself(name: str) -> None:
    """The reviewer writes no record, so the step that stores it is the parent's: build it from the child's `## Gate record`
    section with `gate_record`, passing `role`, and write it with `memory_put`."""
    text = _skill_text(name)
    for role in PARENT_SKILLS[name]:
        assert f"A `{role}` reviewer writes no record to Nexus" in text, role
        assert f"`role` set to `{role}`" in text, role
    assert "you store the record yourself, as you" in text and "`## Gate record` section" in text
    assert 'procedure_run(name="gate_record"' in text and "`mcp__nexus__memory_put` passing the returned" in text
    assert ("When a reviewer's final message has no `## Gate record` section, build the record from that reviewer's Verdict "
            "and findings, still passing `role`") in text


def test_the_orchestration_review_gate_has_the_parent_store_each_confirmation_with_its_role() -> None:
    text = _skill_text("orchestration")
    assert "which you store from the reviewer's `## Gate record` section (a Codex reviewer writes none)" in text
    assert "pass `role` (`code-review-expert` or `substantive-critic`) to `gate_record`" in text
    assert "the reviewers pass `role` to `gate_record`" not in text


@pytest.mark.parametrize("name", ["substantive-critique", "rdr-gate-checklist", "rdr-fix-checklist"])
def test_a_parent_skill_does_not_credit_the_critic_with_a_nexus_write(name: str) -> None:
    text = _skill_text(name)
    assert "Outputs generated by the substantive-critic agent" not in text
    assert "The substantive-critic agent writes nothing to Nexus in Codex" in text and "you, its parent, store them as yourself" in text
    assert "T2 memory updated with session findings" not in text
    assert "the value you pass as `agent=`" not in text
    assert 'Critique note: {finding}' not in text


def test_no_codex_skill_credits_a_reviewer_with_a_nexus_write_it_does_not_make() -> None:
    for path in sorted((TREE / "conexus/skills").glob("*/SKILL.md")):
        text = skill_text(path)
        for role in READ_ONLY:
            assert f"Outputs generated by the {role} agent" not in text, path


@pytest.mark.parametrize("stem", READ_ONLY)
def test_the_profile_orders_the_verdict_then_the_gate_record_and_names_no_t2_memory_template_line(stem: str) -> None:
    profile = _load(_profiles()["nexus-" + stem])["developer_instructions"]
    skill = skill_text(TREE / "conexus/skills" / stem / "SKILL.md")
    for text in (profile, skill):
        assert "The Verdict block is always the last thing you emit" not in text
        assert "MANDATORY terminal block" not in text and "MUST end every review with this block" not in text
        assert "your `## Gate record` section follows it" in text
        assert "T2 memory path" not in text and "T2 memory keys" not in text
    from nexus import codex_review  # noqa: PLC0415

    brief = " ".join(codex_review.EXPECTED_VERDICT.split())
    assert "as the last block of your findings" in brief and "`## Gate record` section as its last section" in brief
    assert "ends with a `## Verdict`" not in brief


def test_the_reviewer_rule_refuses_an_empty_tool_list() -> None:
    with pytest.raises(AssertionError, match="no Nexus write tool"):
        builder.reviewer_rule(())


def test_orchestration_reference_has_the_parent_store_each_round_two_confirmation() -> None:
    text = " ".join((TREE / "conexus/skills/orchestration/reference.md").read_text(encoding="utf-8").split())
    assert "because you store one round-2 confirmation for the code reviewer and another for the critic on one commit" in text
    assert "each write a round-2 confirmation" not in text
    assert "(the reviewer's role name, `code-review-expert` or `substantive-critic`)" in text


def test_a_parent_stores_entry_no_file_used_fails_the_build(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setitem(builder.PARENT_STORES, "a-skill-that-was-renamed", [("old text", "new text")])
    with pytest.raises(ValueError, match="a-skill-that-was-renamed"):
        builder.build(tmp_path, verify_ref=False)
    monkeypatch.delitem(builder.PARENT_STORES, "a-skill-that-was-renamed")
    builder.build(tmp_path, verify_ref=False)  # every real entry is applied


def test_a_parent_skill_source_that_moved_fails_the_build_loudly() -> None:
    with pytest.raises(ValueError, match="PARENT_STORES"):
        builder._parent_stores_text("substantive-critique", "nothing of the source is here\n")  # noqa: SLF001


def test_a_reviewer_skill_names_no_write_while_the_other_role_skills_keep_theirs() -> None:
    other = skill_text(TREE / "conexus/skills/developer/SKILL.md")
    assert builder.REVIEWER_RULE_TITLE not in other and "mcp__nexus__memory_put" in other


@pytest.mark.parametrize("stem", sorted(set(_sources()) - set(READ_ONLY)))
def test_the_other_roles_keep_their_nexus_writes(stem: str) -> None:
    text = _load(_profiles()["nexus-" + stem])["developer_instructions"]
    assert builder.REVIEWER_RULE_TITLE not in text
    if stem not in {"line-editor"}:
        assert "mcp__nexus__memory_put" in text or "mcp__nexus__store_put" in text, stem


def test_a_role_states_its_tool_restrictions_as_text() -> None:
    text = _load(_profiles()["nexus-test-validator"])["developer_instructions"]
    assert "Serena" in text and "Context7" in text
    assert "change nothing" in _load(_profiles()["nexus-line-editor"])["developer_instructions"]


def test_the_committed_tree_is_what_the_build_renders(tmp_path: Path) -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts/build_codex_plugins.py"), "--output", str(tmp_path),
                    "--skip-ref-check"], cwd=tmp_path, check=True)
    rendered = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.glob("codex/*/agents/*.toml")}
    committed = {p.relative_to(ROOT): p.read_bytes() for p in TREE.glob("*/agents/*.toml")}
    assert rendered and rendered == committed, "run scripts/build_codex_plugins.py and commit codex/"


def test_every_profile_names_its_source_and_carries_the_managed_marker() -> None:
    for stem, path in _profiles().items():
        first = path.read_text(encoding="utf-8").splitlines()[0]
        assert first.startswith(builder.MANAGED_MARKER), stem


# --- the binary: every generated role loads (268-research-18) -----------------------------------------------------------

MALFORMED = "Ignoring malformed agent role definition"


def _listed_roles(home: Path, work: Path) -> tuple[set[str], str]:
    """Start the App Server with *home* as CODEX_HOME, run one turn against the loopback model, and return the roles
    ``spawn_agent`` lists for ``agent_type`` in that request (what the model is offered) and the App Server's stderr."""
    with lb.Loopback(lambda _request: [lb.answer("ok")]) as model:
        (home / "config.toml").write_text(lb.config(model.port, projects=(work,), features=lb.V2), encoding="utf-8")
        with lb.AppServer(home, work) as app:
            assert app.turn("list your agent types")["status"] == "completed"
            stderr = app.stderr_text()
    description = lb.spawn_agent_schema(model.requests[0])["properties"]["agent_type"]["description"]
    return set(re.findall(r"^([\w-]+): \{$", description, re.M)), stderr


def test_every_generated_role_loads_in_codex_and_is_offered_to_the_model_and_a_bad_key_is_seen(tmp_path: Path) -> None:
    lb.require_binary(BINARY, "the Codex 0.177.4 binary is absent (RDR268_CODEX names one)")
    home, work = tmp_path / "home", tmp_path / "work"
    (home / "agents").mkdir(parents=True)
    work.mkdir()
    for path in _profiles().values():
        shutil.copy2(path, home / "agents" / path.name)
    listed, stderr = _listed_roles(home, work)
    assert MALFORMED not in stderr, stderr[-600:]
    assert set(_profiles()) <= listed, f"spawn_agent does not offer {sorted(set(_profiles()) - listed)}"
    assert {"default"} <= listed, "the sweep read the real role list, not an empty one"
    # the control: the same capture drops a role whose file carries a Claude-only key, and says so, so the clean result above is a measurement
    (home / "agents" / "probe-color.toml").write_text(
        'name = "probe-color"\ndescription = "probe"\ndeveloper_instructions = "x"\ncolor = "red"\n', encoding="utf-8")
    listed, stderr = _listed_roles(home, work)
    assert MALFORMED in stderr and "probe-color" not in listed
    assert set(_profiles()) <= listed, "one bad role does not take the good ones with it"


def test_the_only_declared_skip_is_the_binary_one() -> None:
    import inspect  # noqa: PLC0415

    declared = [name for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)
                and ("require_binary(" in inspect.getsource(obj) or any(m.name == "skipif" for m in getattr(obj, "pytestmark", [])))
                and name != "test_the_only_declared_skip_is_the_binary_one"]
    assert declared == ["test_every_generated_role_loads_in_codex_and_is_offered_to_the_model_and_a_bad_key_is_seen"]
    assert len(declared) == _MAX_SKIP
