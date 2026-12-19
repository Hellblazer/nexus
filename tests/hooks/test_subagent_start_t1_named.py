# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-k5dzn: SubagentStart copies the T1 entries a brief names into the agent's context.

Over nine sessions the share of briefs that named a T1 id fell from 61% to 6-16% in six weeks, and agents made 2,078 ``get``
calls to read what the brief pointed at. The hook now reads the brief, finds the ids in it that match entries of this
session's T1, and injects those entries' content under a byte cap. Unnamed entries stay ids and tags only (nexus-mtheb): an
independent reviewer is not handed sibling findings its brief did not name.

The real SubagentStart payload carries no brief text (``session_id``, ``agent_id``, ``agent_type``, ``task``, ``cwd``), so the
brief is read from the first user entry of the agent's own transcript as well.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from nexus.hooks import subagent_start
from tests._module_seam import setattr_in

HEADING = "## T1 entries your brief names"
LISTING_ID = "f2fb0682"
SESSION = "70143923-485c-43dc-8505-bdd863368f17"
AGENT = "a461159bceb01e4cf"


def _listing(entries: dict[str, str]) -> str:
    return "\n".join(f"[{i}] tags-{n}  flagged=False\n  {c[:40]!r}" for n, (i, c) in enumerate(entries.items()))


class _Scratch:
    """A stand-in for ``nx scratch list`` / ``nx scratch get <id>``, recording which ids were fetched."""

    def __init__(self, entries: dict[str, str]) -> None:
        self.entries = entries
        self.gets: list[str] = []

    def __call__(self, argv, **_kw) -> str:
        if "list" in argv:
            return _listing(self.entries)
        if "get" in argv:
            self.gets.append(argv[-1])
            return self.entries.get(argv[-1], "")
        return ""


def _ctx(monkeypatch, entries: dict[str, str], *, prompt: str = "", task: str = "", agent_type: str = "conexus:developer",
         session_id: str = SESSION, agent_id: str = AGENT) -> tuple[str, _Scratch]:
    scratch = _Scratch(entries)
    monkeypatch.setattr(subagent_start, "_t2_memory_section", lambda _root: "")
    monkeypatch.setattr(subagent_start, "_linked_rdrs_section", lambda *_a: "")
    monkeypatch.setattr(subagent_start, "_knowledge_map_section", lambda _root: "")
    monkeypatch.setattr(subagent_start, "_run_captured", scratch)
    setattr_in(monkeypatch, subagent_start, "shutil.which", lambda _c: "/usr/bin/nx")
    r = subagent_start.run({
        "agent_type": agent_type, "agent_id": agent_id, "session_id": session_id,
        "prompt": prompt, "task": task, "cwd": "/tmp",
    })
    return json.loads(r.stdout or "{}")["hookSpecificOutput"]["additionalContext"], scratch


def _index_ctx(monkeypatch, tags: str) -> str:
    monkeypatch.setattr(subagent_start, "_run_captured", lambda argv, **k: _map_listing(tags) if "list" in argv else "")
    monkeypatch.setattr(subagent_start, "_t2_memory_section", lambda _root: "")
    monkeypatch.setattr(subagent_start, "_linked_rdrs_section", lambda *_a: "")
    monkeypatch.setattr(subagent_start, "_knowledge_map_section", lambda _root: "")
    setattr_in(monkeypatch, subagent_start, "shutil.which", lambda _c: "/usr/bin/nx")
    r = subagent_start.run({"agent_type": "conexus:developer", "agent_id": AGENT, "session_id": SESSION, "cwd": "/tmp"})
    return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]


def _section(ctx: str) -> str:
    assert HEADING in ctx, "the named-entries section is missing"
    return ctx.split(HEADING, 1)[1].split("\n## ", 1)[0]


# --- what a brief names is copied --------------------------------------------------------------------------------------


def test_an_entry_the_brief_names_is_copied_in_full(monkeypatch) -> None:
    entries = {LISTING_ID: "design of record: change X in a.py:12, never touch b.py", "deadbeef": "a sibling's secret finding"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt=f"Get T1 entry {LISTING_ID}. It is the design of record.")
    assert "design of record: change X in a.py:12, never touch b.py" in _section(ctx)
    assert scratch.gets == [LISTING_ID]


def test_an_entry_the_brief_does_not_name_stays_an_id_and_tags_only(monkeypatch) -> None:
    """The nexus-mtheb bar: an independent reviewer briefed with one id is not handed the sibling's findings."""
    entries = {LISTING_ID: "the named design", "deadbeef": "SIBLING-FINDING-TEXT"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt=f"Review the diff against {LISTING_ID}.")
    assert "SIBLING-FINDING-TEXT" not in ctx
    assert "[deadbeef] tags-1" in ctx, "the ids-and-tags index must still list the unnamed entry"
    assert "deadbeef" not in scratch.gets


def test_a_brief_that_names_nothing_adds_no_section_and_fetches_nothing(monkeypatch) -> None:
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "content"}, prompt="Fix the bug in parser.py; no T1 id here.")
    assert HEADING not in ctx
    assert "## T1 index" in ctx
    assert scratch.gets == []


def test_a_hex_looking_word_that_is_not_an_entry_is_never_fetched(monkeypatch) -> None:
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "content"}, prompt="The decade-old facade, deadbeef and cafe1234 are not entries.")
    assert HEADING not in ctx
    assert scratch.gets == []


def test_a_prefix_of_six_hex_characters_names_its_entry(monkeypatch) -> None:
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "the design"}, prompt="Read f2fb06 first.")
    assert "the design" in _section(ctx)
    assert scratch.gets == [LISTING_ID]


def test_a_prefix_two_entries_share_names_neither(monkeypatch) -> None:
    ctx, scratch = _ctx(monkeypatch, {"f2fb0682": "one", "f2fb0683": "two"}, prompt="Read f2fb06 first.")
    assert HEADING not in ctx
    assert scratch.gets == []


def test_a_full_uuid_in_the_brief_names_the_entry_by_its_first_segment(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {"b7bf6011": "found it"}, prompt="See b7bf6011-0c2b-412a-a4c9-d18acf2da3af for the finding.")
    assert "found it" in _section(ctx)


def test_an_id_named_twice_is_copied_once_and_the_order_is_the_briefs(monkeypatch) -> None:
    entries = {"11111111": "FIRST-BODY", "22222222": "SECOND-BODY"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt="Read 22222222, then 11111111, then 22222222 again.")
    sec = _section(ctx)
    assert sec.count("SECOND-BODY") == 1 and sec.index("SECOND-BODY") < sec.index("FIRST-BODY")
    assert sorted(scratch.gets) == ["11111111", "22222222"]


def test_the_section_names_the_entry_and_its_tags(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "body"}, prompt=LISTING_ID)
    assert f"[{LISTING_ID}] tags-0" in _section(ctx)


def test_an_entry_that_cannot_be_read_is_left_out_without_a_section(monkeypatch) -> None:
    entries = {LISTING_ID: ""}  # listed, but `get` answers nothing (swept, or the engine is down)
    ctx, _ = _ctx(monkeypatch, entries, prompt=LISTING_ID)
    assert HEADING not in ctx


# --- where the brief comes from ----------------------------------------------------------------------------------------


def _write_transcript(config: Path, brief: object, *, session: str = SESSION, agent: str = AGENT) -> Path:
    path = config / "projects" / "-Users-x-git-proj" / session / "subagents" / f"agent-{agent}.jsonl"
    path.parent.mkdir(parents=True)
    first = {"type": "user", "isSidechain": True, "sessionId": session, "message": {"role": "user", "content": brief}}
    later = {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "9a8b7c6d is not in the brief"}]}}
    path.write_text(json.dumps(first) + "\n" + json.dumps(later) + "\n", encoding="utf-8")
    return path


def test_the_brief_is_read_from_the_agents_own_transcript_when_the_payload_has_none(monkeypatch, tmp_path) -> None:
    """The real payload has no prompt: the brief is the first user entry of ``<projects>/<proj>/<session>/subagents/agent-<id>.jsonl``."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write_transcript(tmp_path, f"Get T1 entry {LISTING_ID} (scratch action=get). It is the design of record.")
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "TRANSCRIPT-NAMED-BODY", "9a8b7c6d": "NOT-NAMED"})
    assert "TRANSCRIPT-NAMED-BODY" in _section(ctx)
    assert "NOT-NAMED" not in ctx
    assert scratch.gets == [LISTING_ID]


def test_a_transcript_brief_in_content_blocks_is_read(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write_transcript(tmp_path, [{"type": "text", "text": "Read"}, {"type": "text", "text": f"entry {LISTING_ID}"}])
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "BLOCK-BODY"})
    assert "BLOCK-BODY" in _section(ctx)


def test_only_the_first_user_entry_is_the_brief(monkeypatch, tmp_path) -> None:
    """Later turns of the agent's own transcript (tool output, its own notes) name ids the brief never did."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write_transcript(tmp_path, "no id in the brief")
    ctx, scratch = _ctx(monkeypatch, {"9a8b7c6d": "NOT-NAMED"})
    assert HEADING not in ctx and scratch.gets == []


def test_another_agents_transcript_is_never_read(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write_transcript(tmp_path, f"sibling brief names {LISTING_ID}", agent="a999999999999999")
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "SIBLING-NAMED"})
    assert HEADING not in ctx and scratch.gets == []


@pytest.mark.parametrize("session_id,agent_id", [("../..", AGENT), (SESSION, "../../x"), ("*", AGENT), (SESSION, "*"), ("", AGENT), (SESSION, "")])
def test_an_id_with_path_characters_never_reaches_the_filesystem(monkeypatch, tmp_path, session_id, agent_id) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    _write_transcript(tmp_path, f"brief names {LISTING_ID}")
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "BODY"}, session_id=session_id, agent_id=agent_id)
    assert HEADING not in ctx and scratch.gets == []


def test_a_missing_or_garbled_transcript_is_no_brief_not_a_crash(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    path = tmp_path / "projects" / "p" / SESSION / "subagents" / f"agent-{AGENT}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\xff\xfe not json at all\n{broken")
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "BODY"})
    assert HEADING not in ctx and "## T1 index" in ctx


def test_the_payload_task_text_names_an_entry_too(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "TASK-BODY"}, task=f"do the thing in {LISTING_ID}")
    assert "TASK-BODY" in _section(ctx)


# --- the cap -----------------------------------------------------------------------------------------------------------


def test_one_large_entry_is_cut_at_the_total_cap_with_a_pointer_to_the_rest(monkeypatch) -> None:
    body = "x" * 20_000
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: body}, prompt=LISTING_ID)
    sec = _section(ctx)
    assert len(sec.encode("utf-8")) < subagent_start._T1_NAMED_TOTAL_BYTES + 600
    assert sec.count("x") <= subagent_start._T1_NAMED_TOTAL_BYTES
    assert f"... (cut; scratch get {LISTING_ID} for the rest)" in sec


def test_a_short_entry_carries_no_truncation_marker(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "short"}, prompt=LISTING_ID)
    assert "... (cut;" not in _section(ctx)


def test_several_large_entries_share_the_cap_and_each_keeps_a_share(monkeypatch) -> None:
    ids = [f"{n}{n}{n}{n}{n}{n}{n}{n}" for n in range(1, 5)]
    entries = {i: f"BODY-{i}-" + "y" * 20_000 for i in ids}
    ctx, _ = _ctx(monkeypatch, entries, prompt=" ".join(ids))
    sec = _section(ctx)
    assert len(sec.encode("utf-8")) < subagent_start._T1_NAMED_TOTAL_BYTES + 6 * 300
    for i in ids:
        assert f"BODY-{i}-" in sec, "an entry listed late lost its whole share"
        assert f"... (cut; scratch get {i} for the rest)" in sec


def test_a_short_entry_hands_its_unused_share_to_a_later_large_one(monkeypatch) -> None:
    entries = {"11111111": "tiny", "22222222": "z" * 20_000}
    ctx, _ = _ctx(monkeypatch, entries, prompt="11111111 22222222")
    assert _section(ctx).count("z") > subagent_start._T1_NAMED_TOTAL_BYTES // 2


def test_the_entry_count_is_capped_and_the_overflow_is_named(monkeypatch) -> None:
    ids = [f"{n:08x}" for n in range(0x10000001, 0x10000001 + 9)]
    ctx, scratch = _ctx(monkeypatch, {i: f"b-{i}" for i in ids}, prompt=" ".join(ids))
    assert len(scratch.gets) == subagent_start._T1_NAMED_MAX_ENTRIES
    sec = _section(ctx)
    for i in ids[subagent_start._T1_NAMED_MAX_ENTRIES:]:
        assert i in sec and f"b-{i}" not in sec


def test_the_cut_never_splits_a_multibyte_character(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "é" * 20_000}, prompt=LISTING_ID)
    assert "\ufffd" not in ctx
    ctx.encode("utf-8")  # a split character would be replaced or raise


def test_the_named_content_is_not_copied_into_the_ids_only_index(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "BODY-ONCE"}, prompt=LISTING_ID)
    assert ctx.count("BODY-ONCE") == 1


def test_an_empty_t1_adds_no_section(monkeypatch) -> None:
    ctx, scratch = _ctx(monkeypatch, {}, prompt=LISTING_ID)
    assert HEADING not in ctx and scratch.gets == []


def test_the_heading_tells_the_agent_not_to_get_what_was_copied(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "body"}, prompt=LISTING_ID)
    heading = ctx.split(HEADING, 1)[1].split("\n", 1)[0]
    assert "do not get a copied one again" in heading


# --- the guidance lines (items 6 and 8) ----------------------------------------------------------------------------------


def _map_listing(tags: str) -> str:
    return f"[feedc0de] {tags}  flagged=False\n  file:line sites"


def test_a_map_entry_in_t1_adds_the_read_it_first_note_to_the_index(monkeypatch) -> None:
    ctx = _index_ctx(monkeypatch, "task,map")
    index = ctx.split("## T1 index", 1)[1]
    assert "A `map` entry holds this session's discovery map" in index
    assert "read it before you grep or read files" in index and "under the same tag" in index
    assert index.index("A `map` entry") < index.index("[feedc0de]")


@pytest.mark.parametrize("tags", ["task,roadmap", "mapping", "task,map-v2", "task", ""])
def test_a_tag_that_only_contains_the_word_map_adds_no_note(monkeypatch, tags) -> None:
    assert subagent_start._T1_MAP_NOTE not in _index_ctx(monkeypatch, tags)


def test_with_no_map_entry_the_contract_and_index_carry_no_map_text(monkeypatch) -> None:
    """The SubagentStart text has a byte budget that does not rise: the map guidance costs bytes only where a map exists."""
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "x"})
    assert "`map`" not in ctx


def test_the_session_protocol_names_the_map_the_shared_brief_and_reading_the_round() -> None:
    """One line, and no longer than it was: the SessionStart budget tests hold the always-on context to a ceiling that does not rise."""
    from nexus.hooks import session_context  # noqa: PLC0415

    line = session_context._T1_DISPATCH_PROTOCOL
    assert "\n" not in line, "the session context's first lines are the heading, this line and the lifetime line"
    assert "name its id in each brief" in line and "Before a dispatch" in line
    assert "shared brief text once" in line, "brief text several dispatches share goes in one entry"
    assert "the hook copies it in" in line
    assert "tagged `map`" in line and "file:line" in line
    assert "read them before acting on a hand-back" in line
    assert len(line.encode("utf-8")) <= 279


def test_the_plugin_text_names_no_nexus_specific_thing() -> None:
    from nexus.hooks import session_context  # noqa: PLC0415

    for text in (session_context._T1_DISPATCH_PROTOCOL, subagent_start._NX_T1, subagent_start._T1_NAMED_HEADING):
        for word in ("nexus-", "RDR", "bead", "Sam", "develop"):
            assert word not in text.replace("mcp__plugin_conexus_nexus__scratch", ""), (word, text)


def test_the_heading_states_the_cap_the_code_enforces() -> None:
    assert f"at most {subagent_start._T1_NAMED_TOTAL_BYTES // 1024} KB" in subagent_start._T1_NAMED_HEADING
