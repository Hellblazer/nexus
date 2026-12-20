# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""nexus-k5dzn: SubagentStart copies the T1 entries a brief names, and the ``map`` entries, into the agent's context.

Over nine sessions the share of briefs that named a T1 id fell from 61% to 6-16% in six weeks, and agents made 2,078 ``get``
calls to read what the brief pointed at. The hook now reads the brief, finds the ids in it that match entries of this
session's T1, and injects those entries' content under a byte cap; entries tagged ``map`` (file:line sites an earlier agent
found) come with them. Any other entry stays id and tags only (nexus-mtheb): an independent reviewer is not handed sibling
findings its brief did not name.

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


def _listing(entries: dict[str, str], tags: dict[str, str]) -> str:
    """What ``nx scratch list`` prints for each entry: ``[id8] tags  flagged=False``, then the first 120 characters of the content
    on one indented line. The hook keeps only the lines that start with ``[``, so the content line never reaches the injection."""
    return "\n".join(
        f"[{i[:8]}] {tags.get(i) or '-'}  flagged=False\n  {c[:120].replace(chr(10), ' ')}" for i, c in entries.items()
    )


class _Scratch:
    """A stand-in for ``nx scratch list`` / ``nx scratch get <id>``, recording which ids were fetched."""

    def __init__(self, entries: dict[str, str], tags: dict[str, str] | None = None) -> None:
        self.entries = entries
        self.tags = tags or {}
        self.gets: list[str] = []

    def __call__(self, argv, **_kw) -> str:
        if "list" in argv:
            return _listing(self.entries, self.tags)
        if "get" in argv:
            self.gets.append(argv[-1])
            return self.entries.get(argv[-1], "")
        return ""


def _stub(monkeypatch, scratch) -> None:
    monkeypatch.setattr(subagent_start, "_t2_memory_section", lambda _root: "")
    monkeypatch.setattr(subagent_start, "_linked_rdrs_section", lambda *_a: "")
    monkeypatch.setattr(subagent_start, "_knowledge_map_section", lambda _root: "")
    monkeypatch.setattr(subagent_start, "_run_captured", scratch)
    setattr_in(monkeypatch, subagent_start, "shutil.which", lambda _c: "/usr/bin/nx")


def _ctx(monkeypatch, entries: dict[str, str], *, prompt: str = "", task: str = "", agent_type: str = "conexus:developer",
         session_id: str = SESSION, agent_id: str = AGENT, tags: dict[str, str] | None = None) -> tuple[str, _Scratch]:
    scratch = _Scratch(entries, tags)
    _stub(monkeypatch, scratch)
    r = subagent_start.run({
        "agent_type": agent_type, "agent_id": agent_id, "session_id": session_id,
        "prompt": prompt, "task": task, "cwd": "/tmp",
    })
    return json.loads(r.stdout or "{}")["hookSpecificOutput"]["additionalContext"], scratch


def _section(ctx: str) -> str:
    assert HEADING in ctx, "the copied-entries section is missing"
    return ctx.split(HEADING, 1)[1].split("\n## ", 1)[0]


def _of(sec: str, entry_id: str, ch: str) -> int:
    """How many *ch* the section holds for one entry: from its ``[id]`` line to the next entry or marker."""
    body = sec.split(f"[{entry_id}]", 1)[1]
    for stop in ("\n[", "\n..."):
        body = body.split(stop, 1)[0]
    return body.count(ch)


# --- what a brief names is copied --------------------------------------------------------------------------------------


def test_an_entry_the_brief_names_is_copied_in_full(monkeypatch) -> None:
    entries = {LISTING_ID: "design of record: change X in a.py:12, never touch b.py", "deadbeef": "a sibling's secret finding"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt=f"Get T1 entry {LISTING_ID}. It is the design of record.")
    assert "design of record: change X in a.py:12, never touch b.py" in _section(ctx)
    assert scratch.gets == [LISTING_ID]


def test_an_entry_the_brief_does_not_name_stays_an_id_and_tags_only(monkeypatch) -> None:
    """The nexus-mtheb bar: an independent reviewer briefed with one id is not handed the sibling's findings."""
    entries = {LISTING_ID: "the named design", "deadbeef": "SIBLING-FINDING-TEXT"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt=f"Review the diff against {LISTING_ID}.", tags={"deadbeef": "review-r1"})
    assert "SIBLING-FINDING-TEXT" not in ctx
    assert "[deadbeef] review-r1" in ctx, "the ids-and-tags index must still list the unnamed entry"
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


def test_an_id_of_letters_only_is_not_copied_even_when_the_brief_names_it(monkeypatch) -> None:
    """The digit rule: 6-8 hex letters with no digit read as a word ("decade", "facade"), so an entry whose id is all letters is
    not copied by name. The index still lists it, and ``get`` still reads it."""
    ctx, scratch = _ctx(monkeypatch, {"deadbeef": "LETTERS-ONLY-BODY", LISTING_ID: "other"}, prompt="Read deadbeef first.")
    assert HEADING not in ctx
    assert "LETTERS-ONLY-BODY" not in ctx
    assert scratch.gets == []
    assert "[deadbeef]" in ctx


def test_the_same_brief_with_a_digit_in_the_id_copies_it(monkeypatch) -> None:
    """Non-vacuity for the test above: the entry is copied once its id carries a digit."""
    ctx, scratch = _ctx(monkeypatch, {"deadbee1": "DIGIT-BODY"}, prompt="Read deadbee1 first.")
    assert "DIGIT-BODY" in _section(ctx) and scratch.gets == ["deadbee1"]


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
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "body"}, prompt=LISTING_ID, tags={LISTING_ID: "design,round-1"})
    assert f"[{LISTING_ID}] design,round-1\nbody" in _section(ctx)


def test_an_entry_that_cannot_be_read_is_marked_not_copied_never_dropped_silently(monkeypatch) -> None:
    """``get`` answers nothing (a timeout, a swept entry, the engine down): the agent is told to get it itself."""
    entries = {LISTING_ID: "", "22222222": "SECOND-BODY"}
    ctx, _ = _ctx(monkeypatch, entries, prompt=f"{LISTING_ID} 22222222")
    sec = _section(ctx)
    assert f"[{LISTING_ID}] not copied, get it" in sec
    assert "SECOND-BODY" in sec


def test_when_every_read_fails_the_agent_still_gets_the_not_copied_lines(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: ""}, prompt=LISTING_ID)
    assert f"[{LISTING_ID}] not copied, get it" in _section(ctx)


# --- the map entries ---------------------------------------------------------------------------------------------------


def test_a_map_entry_is_copied_although_the_brief_names_nothing(monkeypatch) -> None:
    entries = {"feedc0d3": "a.py:12 is where X is decided", "deadbeef": "SIBLING-FINDING"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt="Fix the bug in parser.py.", tags={"feedc0d3": "task,map"})
    assert "a.py:12 is where X is decided" in _section(ctx)
    assert "SIBLING-FINDING" not in ctx
    assert scratch.gets == ["feedc0d3"]


@pytest.mark.parametrize("tags", ["task,roadmap", "mapping", "task,map-v2", "task", ""])
def test_a_tag_that_only_contains_the_word_map_copies_nothing(monkeypatch, tags) -> None:
    ctx, scratch = _ctx(monkeypatch, {"feedc0d3": "x"}, tags={"feedc0d3": tags})
    assert HEADING not in ctx and scratch.gets == []


def test_a_map_entry_the_brief_also_names_is_copied_once_after_the_design(monkeypatch) -> None:
    entries = {"feedc0d3": "MAP-BODY", "11111111": "DESIGN"}
    ctx, scratch = _ctx(monkeypatch, entries, prompt="design 11111111", tags={"feedc0d3": "map", "11111111": "design"})
    sec = _section(ctx)
    assert sec.index("DESIGN") < sec.index("MAP-BODY") and sec.count("MAP-BODY") == 1
    assert sorted(scratch.gets) == ["11111111", "feedc0d3"]


def test_when_several_map_entries_exist_the_newest_are_copied_and_the_cap_keeps_the_latest(monkeypatch) -> None:
    """``nx scratch list`` is newest first (ts desc, ``ScratchRepository.listEntries``): the first six map entries listed are copied,
    the older ones are marked not copied."""
    ids = [f"2000000{n}" for n in range(1, 9)]  # listed newest first
    ctx, scratch = _ctx(monkeypatch, {i: f"MAP-{i}" for i in ids}, tags={i: "map" for i in ids})
    sec = _section(ctx)
    assert sorted(scratch.gets) == sorted(ids[:6])
    for i in ids[:6]:
        assert f"MAP-{i}" in sec
    for i in ids[6:]:
        assert f"[{i}] not copied, get it" in sec and f"MAP-{i}" not in sec
    assert [sec.index(f"MAP-{i}") for i in ids[:6]] == sorted(sec.index(f"MAP-{i}") for i in ids[:6]), "newest first in the output"


def test_map_entries_share_the_cap_with_named_ones(monkeypatch) -> None:
    entries = {"11111111": "d" * 20_000, "feedc0d3": "MAP-" + "m" * 20_000}
    ctx, _ = _ctx(monkeypatch, entries, prompt="11111111", tags={"feedc0d3": "map"})
    assert len(_section(ctx).encode("utf-8")) < subagent_start._T1_NAMED_TOTAL_BYTES + 600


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


def test_a_home_directory_that_cannot_be_resolved_leaves_the_ids_only_injection(monkeypatch) -> None:
    """``Path.home()`` raises when no home is set (a service account, a stripped environment). The brief is then unknown, the
    entries named only in it are not copied, and the rest of the injection (the index, the tiers) is still produced."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)

    def _no_home(_cls):
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(Path, "home", classmethod(_no_home))
    ctx, scratch = _ctx(monkeypatch, {LISTING_ID: "BODY"})
    assert HEADING not in ctx and scratch.gets == []
    assert "## T1 index" in ctx and f"[{LISTING_ID}]" in ctx
    assert "## Nexus storage" in ctx, "the rest of the injection was dropped"


def test_a_failing_copy_leaves_the_rest_of_the_injection(monkeypatch) -> None:
    _stub(monkeypatch, _Scratch({LISTING_ID: "BODY"}))

    def _boom(*_a):
        raise ValueError("boom")

    monkeypatch.setattr(subagent_start, "_copied_section", _boom)
    r = subagent_start.run({"agent_type": "conexus:developer", "agent_id": AGENT, "session_id": SESSION, "prompt": LISTING_ID, "cwd": "/tmp"})
    ctx = json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]
    assert HEADING not in ctx and "## T1 index" in ctx and "## Nexus storage" in ctx


def test_the_payload_task_text_names_an_entry_too(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "TASK-BODY"}, task=f"do the thing in {LISTING_ID}")
    assert "TASK-BODY" in _section(ctx)


# --- the cap -----------------------------------------------------------------------------------------------------------


def test_one_large_entry_is_cut_at_the_total_cap_with_a_pointer_to_the_rest(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "x" * 20_000}, prompt=LISTING_ID)
    sec = _section(ctx)
    assert len(sec.encode("utf-8")) < subagent_start._T1_NAMED_TOTAL_BYTES + 600
    assert sec.count("x") <= subagent_start._T1_NAMED_TOTAL_BYTES
    assert f"... (cut; scratch get {LISTING_ID} for the rest)" in sec


def test_a_short_entry_carries_no_truncation_marker(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "short"}, prompt=LISTING_ID)
    assert "... (cut;" not in _section(ctx)


def test_the_first_named_entry_keeps_its_full_size_before_the_others_share_the_rest(monkeypatch) -> None:
    """A 3.4 KB design of record named first, a 20 KB note named second: the design is whole, the note gets what is left."""
    design = "D" * 3400
    ctx, _ = _ctx(monkeypatch, {"11111111": design, "22222222": "n" * 20_000}, prompt="11111111 22222222")
    sec = _section(ctx)
    assert design in sec, "the design of record was cut"
    assert _of(sec, "22222222", "n") == subagent_start._T1_NAMED_TOTAL_BYTES - 3400
    assert "... (cut; scratch get 22222222 for the rest)" in sec and "scratch get 11111111" not in sec


def test_the_rest_are_filled_smallest_first_so_a_short_one_keeps_all_of_itself(monkeypatch) -> None:
    entries = {"11111111": "FIRST", "22222222": "b" * 20_000, "33333333": "SHORT-ONE", "44444444": "c" * 20_000}
    ctx, _ = _ctx(monkeypatch, entries, prompt="11111111 22222222 33333333 44444444")
    sec = _section(ctx)
    assert "FIRST" in sec and "SHORT-ONE" in sec and "scratch get 33333333" not in sec
    b, c = _of(sec, "22222222", "b"), _of(sec, "44444444", "c")
    assert b == c and b > 2000, (b, c)
    assert b + c + len("FIRST") + len("SHORT-ONE") <= subagent_start._T1_NAMED_TOTAL_BYTES


def test_allocate_gives_the_first_its_size_then_smallest_first() -> None:
    alloc = subagent_start._allocate
    assert alloc([100, 100, 100], 6144, first_full=True) == [100, 100, 100]
    assert alloc([5000, 3000, 100], 6144, first_full=True) == [5000, 1044, 100]
    assert alloc([9000, 100], 6144, first_full=True) == [6144, 0]
    assert alloc([4000, 4000], 6144, first_full=False) == [3072, 3072]
    assert alloc([100, 9000, 9000], 6144, first_full=False) == [100, 3022, 3022]
    assert alloc([], 6144, first_full=True) == []


def test_the_entry_count_is_capped_and_the_overflow_is_named_not_copied(monkeypatch) -> None:
    ids = [f"{n:08x}" for n in range(0x10000001, 0x10000001 + 9)]
    ctx, scratch = _ctx(monkeypatch, {i: f"b-{i}" for i in ids}, prompt=" ".join(ids))
    assert len(scratch.gets) == subagent_start._T1_NAMED_MAX_ENTRIES
    sec = _section(ctx)
    for i in ids[subagent_start._T1_NAMED_MAX_ENTRIES:]:
        assert f"[{i}] not copied, get it" in sec and f"b-{i}" not in sec


def test_the_cut_never_splits_a_multibyte_character(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "é" * 20_000}, prompt=LISTING_ID)
    assert "\ufffd" not in ctx
    ctx.encode("utf-8")  # a split character would be replaced or raise


def test_the_copied_content_is_not_repeated_in_the_index(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "BODY-ONCE"}, prompt=LISTING_ID)
    assert ctx.count("BODY-ONCE") == 1


def test_an_empty_t1_adds_no_section(monkeypatch) -> None:
    ctx, scratch = _ctx(monkeypatch, {}, prompt=LISTING_ID)
    assert HEADING not in ctx and scratch.gets == []


def test_the_heading_tells_the_agent_not_to_get_what_was_copied(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "body"}, prompt=LISTING_ID)
    heading = ctx.split(HEADING, 1)[1].split("\n", 1)[0]
    assert "do not get a copied one again" in heading


def test_the_heading_states_the_cap_the_code_enforces() -> None:
    assert f"at most {subagent_start._T1_NAMED_TOTAL_BYTES // 1024} KB" in subagent_start._T1_NAMED_HEADING


# --- where the section sits --------------------------------------------------------------------------------------------


def test_the_copied_section_comes_right_after_the_contract_before_the_long_blocks(monkeypatch) -> None:
    ctx, _ = _ctx(monkeypatch, {LISTING_ID: "BODY"}, prompt=LISTING_ID)
    assert ctx.index("## T1: this session's working layer") < ctx.index(HEADING) < ctx.index("## Nexus storage")
    assert ctx.index(HEADING) < ctx.index("## T1 index"), "the entries precede the index at the tail"
    assert ctx.index(HEADING) < ctx.index("AUTO-LINK RECIPE")


# --- the guidance lines --------------------------------------------------------------------------------------------------


def test_every_agent_is_told_to_create_and_use_the_map_entry(monkeypatch) -> None:
    for agent_type in ("conexus:developer", "conexus:debugger", "conexus:test-validator", "general-purpose"):
        ctx, _ = _ctx(monkeypatch, {}, agent_type=agent_type)
        contract = ctx.split("\n\n", 1)[0]
        assert "If no `map` entry is copied below, create one first" in contract
        assert "file:line sites" in contract and "under tag `map`" in contract and "recheck sites after edits" in contract
        assert contract.index("`map`") < contract.index("Interim findings")


@pytest.mark.parametrize("agent_type", ["conexus:code-review-expert", "conexus:substantive-critic", "nexus-code-review-expert", "nexus-substantive-critic"])
def test_a_review_role_is_not_asked_to_write_to_t1_but_still_gets_the_copied_entries(monkeypatch, agent_type) -> None:
    """Its hand-back is the record: the contract drops the create-a-map and interim-findings lines, keeps the rest, and the copy
    still carries the named and the map entries."""
    entries = {LISTING_ID: "THE-DESIGN", "feedc0d3": "THE-MAP"}
    ctx, _ = _ctx(monkeypatch, entries, prompt=LISTING_ID, agent_type=agent_type, tags={"feedc0d3": "map"})
    contract = ctx.split("\n\n", 1)[0]
    assert "create one first" not in contract and "`map`" not in contract
    assert "Interim findings" not in contract and 'agent="<your role>"' not in contract
    assert contract.startswith("## T1: this session's working layer") and "independent reviewer" in contract
    assert "T2 memory_put only for a record" in contract and "T1 survives compaction" in contract
    assert "THE-DESIGN" in _section(ctx) and "THE-MAP" in _section(ctx)


def test_a_test_validator_keeps_the_write_lines(monkeypatch) -> None:
    """Its entries are read (85-90% of its dispatches put, and nexus-test-validator's 14 entries were fetched 13 times)."""
    for agent_type in ("conexus:test-validator", "nexus-test-validator"):
        contract = _ctx(monkeypatch, {}, agent_type=agent_type)[0].split("\n\n", 1)[0]
        assert "create one first" in contract and "Interim findings" in contract


def test_the_review_contract_is_the_full_one_minus_exactly_the_two_write_lines() -> None:
    full = subagent_start._NX_T1.splitlines(keepends=True)
    review = subagent_start._nx_t1("conexus:substantive-critic").splitlines(keepends=True)
    dropped = [ln for ln in full if ln not in review]
    assert len(dropped) == 2 and all(ln.startswith(subagent_start._T1_WRITE_LINE_STARTS) for ln in dropped)
    assert subagent_start._nx_t1("conexus:developer") == subagent_start._NX_T1


def test_the_session_protocol_names_the_shared_brief_the_map_and_who_writes_findings() -> None:
    """One line: the session context's first three lines are the heading, this line and the lifetime line. Its length is held by
    the SessionStart byte-ceiling tests (test_session_start_combined_budget)."""
    from nexus.hooks import session_context  # noqa: PLC0415

    line = session_context._T1_DISPATCH_PROTOCOL
    assert "\n" not in line
    assert "name its id in each brief" in line and "Before a dispatch" in line
    assert "shared brief text once" in line, "brief text several dispatches share goes in one entry"
    assert "the hook copies it in" in line
    assert "under `map`" in line and "file:line" in line
    assert "Agents other than reviewers put findings in T1" in line, "reviewers hand back their report and write no entry"
    assert "read them before acting on a hand-back" in line


def test_the_plugin_text_names_no_nexus_specific_thing() -> None:
    from nexus.hooks import session_context  # noqa: PLC0415

    for text in (session_context._T1_DISPATCH_PROTOCOL, subagent_start._NX_T1, subagent_start._T1_NAMED_HEADING):
        for word in ("nexus-", "RDR", "bead", "Sam", "develop"):
            assert word not in text.replace("mcp__plugin_conexus_nexus__scratch", ""), (word, text)
