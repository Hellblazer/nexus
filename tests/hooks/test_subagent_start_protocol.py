# SPDX-License-Identifier: AGPL-3.0-or-later
"""The protocol block and the 9,900-character cap on the conexus SubagentStart string (RDR-261 Phase 1 Steps 3 and 4).

``_AGENT_PROTOCOL`` (about 1.5 KB) is the text every agent body repeated: read the tiers before work, validate the relay and
recover a missing field, write findings back, skip the nexus steps when the tools are absent. It replaces ``_RELAY`` for a
``conexus:`` agent type and for a type the project lists in ``subagent_rules_agents``; every other type gets ``_RELAY`` and every
other block as before. The cap test measures the hook's emitted JSON, the longer unit, against 9,900 characters, the largest size
Phase 0 Step 2 saw arrive whole (a 10,500-character string became a file path and a preview).

Storage-free: the driver stubs the one engine registration (``tests/hooks/start_cap_harness.py``).
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from nexus.hooks import _audience
from nexus.hooks import subagent_start
from nexus.hooks.subagent_start import _AGENT_PROTOCOL, _AGENT_PROTOCOL_BEADS, _NX_TIERS, _PROTOCOL_RDR_FACTS, _RELAY
from tests.hooks.budget_caps_harness import _assert_every_subagent_start_text_is_labelled, _project_at_caps, _user_at_caps
from tests.hooks.start_cap_harness import capped_project, context, emit, with_rules_keys

REPO_ROOT = Path(__file__).resolve().parents[2]
CAP = 9_900


def _repo(root: Path, name: str, project: "dict | None") -> Path:
    repo = root / name
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    if project is not None:
        (repo / ".nexus").mkdir()
        (repo / ".nexus" / "project.json").write_text(json.dumps(project), encoding="utf-8")
    return repo


def test_the_protocol_carries_the_shared_text_and_not_the_next_step() -> None:
    p = _AGENT_PROTOCOL
    # the relay table, whole
    for row in ("| Task |", "| Bead |", "| Input Artifacts |", "| Deliverable |", "| Quality Criteria |"):
        assert row in p, row
    # the three tiers read before work, siblings included, and the skip when the tools are absent
    for tier_call in ("search", "memory_search", "scratch", "answer_plan_search"):
        assert f"mcp__plugin_conexus_nexus__{tier_call}" in p, tier_call
    assert "tools are absent" in p
    # the recovery steps the bodies name, in order, then the flag
    assert p.index("T3") < p.index("T2") < p.index("T1") < p.index("flag"), "search T3, then T2, then T1, then flag the gap"
    # the write-back before returning
    for write in ("scratch", "memory_put", "store_put"):
        assert write in p, write
    assert "before you return" in p.lower()
    # each body keeps its own Next Step
    assert "Next Step" not in p and "Recommended" not in p
    assert 1_000 <= len(p) <= 1_800, f"about 1.5 KB by design, measured {len(p)}"
    assert _RELAY not in p, "the block replaces the relay constant, it does not contain it"


@pytest.mark.parametrize(
    ("agent_type", "project_has_keys", "gets_protocol"),
    [
        ("conexus:developer", False, True),
        ("conexus:code-review-expert", False, True),
        ("conexus:substantive-critic", True, True),
        ("nexus-code-review-expert", True, True),
        ("nexus-test-validator", True, True),
        ("conexus:nexus-code-review-expert", True, True),
        ("nexus-code-review-expert", False, False),
        ("nexus-code-review-expert-2", True, False),
        ("general-purpose", False, False),
        ("general-purpose", True, False),
        ("Explore", True, False),
        ("my-nexus-code-review-expert-helper", True, False),
    ],
)
def test_a_conexus_or_listed_type_gets_the_protocol_and_every_other_type_the_relay(tmp_path, agent_type, project_has_keys, gets_protocol) -> None:
    repo = _repo(tmp_path, "r", with_rules_keys({"version": 1}) if project_has_keys else None)
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type))
    assert (_AGENT_PROTOCOL in ctx) is gets_protocol, agent_type
    assert (_RELAY in ctx) is (not gets_protocol), agent_type
    assert "## Orchestration (Required)" in ctx and "| Completion |" in ctx, "every other block is sent as before"


def test_a_code_review_type_still_skips_the_storage_docs_with_the_protocol_and_a_developer_does_not(tmp_path) -> None:
    repo = _repo(tmp_path, "r", with_rules_keys({"version": 1}))
    for agent_type, storage_docs in (
        ("conexus:code-review-expert", False), ("nexus-code-review-expert", False), ("nexus-codebase-deep-analyzer", False),
        ("conexus:developer", True), ("nexus-substantive-critic", True), ("nexus-test-validator", True),
    ):
        ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type))
        assert _AGENT_PROTOCOL in ctx, agent_type
        assert (_NX_TIERS in ctx) is storage_docs, agent_type


#: The five cases the cap is held for, each with what its type receives, written out and not derived: ``general-purpose`` keeps the
#: relay table and gets the brief check; the two code-review types skip the storage docs (and so the Knowledge Map);
#: ``conexus:developer`` is an implementer with the storage docs (the largest case that carries the block); the critic has the
#: storage docs and no brief check.
_TYPES: "dict[str, tuple[bool, bool, bool]]" = {  # type -> (protocol, storage docs, brief check)
    "general-purpose": (False, True, True),
    "conexus:code-review-expert": (True, False, False),
    "nexus-code-review-expert": (True, False, False),
    "conexus:developer": (True, True, True),
    "nexus-substantive-critic": (True, True, False),
}


def _seeded_repo(tmp_path: Path) -> Path:
    """This checkout's tracked project file (every project key on), with the rules keys the Activation commit will add."""
    project = json.loads((REPO_ROOT / ".nexus" / "project.json").read_text(encoding="utf-8"))
    return _repo(tmp_path, "seeded", with_rules_keys(project))


def _assert_what_the_type_gets(ctx: str, agent_type: str) -> None:
    """Non-vacuity: the measured string carries every section its type receives, so the cap bounds the case it names."""
    protocol, storage_docs, brief_check = _TYPES[agent_type]
    assert (_AGENT_PROTOCOL in ctx) is protocol and (_RELAY in ctx) is (not protocol), agent_type
    assert "search-telemetry-measurements-2026-10-01" in ctx, "the seeded T2 rendering did not reach the hook's output"
    assert "[t1seed07]" in ctx and "(12 more)" in ctx, "the seeded T1 index did not reach the hook's output"
    assert ("Code topic label number 1" in ctx) is storage_docs and (_NX_TIERS in ctx) is storage_docs, agent_type
    assert ("\n5. " in ctx) is brief_check, "the project's own questions follow the four generic ones: " + agent_type
    assert "| Git |" not in ctx and "| Search scope |" in ctx and "| Preflight |" in ctx, "a project key is missing from the measured string"


@pytest.mark.parametrize("agent_type", sorted(_TYPES))
def test_the_emitted_json_is_under_9900_at_the_seeded_worst_case(tmp_path, agent_type, capsys) -> None:
    emitted = emit(home=tmp_path / "home", cwd=_seeded_repo(tmp_path), agent_type=agent_type)
    ctx = context(emitted)
    _assert_what_the_type_gets(ctx, agent_type)
    with capsys.disabled():
        print(f"\nCAP seeded  {agent_type:<28} emitted JSON {len(emitted):>5}  decoded {len(ctx):>5}  (cap {CAP})")  # noqa: T201 -- the RDR asks the test to print each count
    assert len(emitted) < CAP, f"{agent_type}: {len(emitted)} characters of emitted JSON >= {CAP}"
    assert len(emitted.encode("utf-8")) < CAP, f"{agent_type}: {len(emitted.encode())} bytes of emitted JSON >= {CAP}"


@pytest.mark.parametrize("agent_type", sorted(_TYPES))
def test_the_emitted_json_is_under_9900_with_every_settings_key_at_its_cap(tmp_path, agent_type, capsys) -> None:
    """The caps fixture pads each text with two-byte characters, which is the worst case of the JSON unit when each is escaped
    (six characters for one): the hook writes them as themselves."""
    repo = _repo(tmp_path, "capped", capped_project())
    emitted = emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type, user_settings=_user_at_caps())
    ctx = context(emitted)
    _assert_what_the_type_gets(ctx, agent_type)
    if _TYPES[agent_type][2]:
        _assert_every_subagent_start_text_is_labelled(ctx)
    else:
        assert _project_at_caps()["preflight"] in ctx and "\u00e9" in ctx, "the at-cap texts reached the measured string"
    with capsys.disabled():
        print(f"\nCAP at-caps {agent_type:<28} emitted JSON {len(emitted):>5}  decoded {len(ctx):>5}  (cap {CAP})")  # noqa: T201 -- the RDR asks the test to print each count
    assert len(emitted) < CAP, f"{agent_type}: {len(emitted)} characters of emitted JSON >= {CAP}"
    assert len(emitted.encode("utf-8")) < CAP, f"{agent_type}: {len(emitted.encode())} bytes of emitted JSON >= {CAP}"


# -- the `bd` recovery step is sent only where the project has a `.beads/` directory (nexus-y1ijm.2: the plugin behaviour leg forbids
# -- the word outside a beads project, because a user's repository has none) ------------------------------------------------------

_BD_WORD = re.compile(r"\bbd\b")
_BD_CLAUSE = "`bd list --status=in_progress`"


@pytest.mark.parametrize("agent_type", ["conexus:developer", "conexus:code-review-expert", "nexus-code-review-expert"])
def test_a_dispatch_in_a_project_without_beads_never_names_bd(tmp_path, agent_type) -> None:
    repo = _repo(tmp_path, "r", with_rules_keys({"version": 1}))   # the listed type reaches the protocol through the rules keys
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type))
    assert _AGENT_PROTOCOL in ctx, agent_type
    assert not _BD_WORD.search(ctx) and ".beads" not in ctx, [m for m in _BD_WORD.finditer(ctx)]
    assert "for the missing context. Then flag the gap" in ctx, "the recover sentence stays, without the bd step"


@pytest.mark.parametrize("agent_type", ["conexus:developer", "conexus:code-review-expert", "nexus-code-review-expert"])
def test_a_dispatch_in_a_project_with_beads_names_the_bd_step(tmp_path, agent_type) -> None:
    repo = _repo(tmp_path, "r", with_rules_keys({"version": 1}))
    (repo / ".beads").mkdir()
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type))
    assert _AGENT_PROTOCOL_BEADS in ctx and _AGENT_PROTOCOL not in ctx, agent_type
    assert _BD_CLAUSE in ctx


def test_a_cwd_below_the_project_root_finds_the_beads_directory(tmp_path) -> None:
    repo = _repo(tmp_path, "r", None)
    (repo / ".beads").mkdir()
    deep = repo / "src" / "pkg"
    deep.mkdir(parents=True)
    ctx = context(emit(home=tmp_path / "home", cwd=deep, agent_type="conexus:developer"))
    assert _BD_CLAUSE in ctx


def test_a_beads_directory_above_the_repository_root_does_not_count(tmp_path) -> None:
    outer = tmp_path / "outer"
    outer.mkdir()
    (outer / ".beads").mkdir()
    repo = _repo(outer, "inner", None)
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type="conexus:developer"))
    assert not _BD_WORD.search(ctx)


def test_the_two_variants_differ_by_the_bd_step_alone() -> None:
    assert _BD_CLAUSE in _AGENT_PROTOCOL_BEADS and not _BD_WORD.search(_AGENT_PROTOCOL)
    assert len(_AGENT_PROTOCOL_BEADS) - len(_AGENT_PROTOCOL) < 80


def test_the_beads_case_is_under_9900_at_the_seeded_and_the_capped_worst_cases(tmp_path, capsys) -> None:
    for name, repo in (("seeded", _seeded_repo(tmp_path)), ("capped", _repo(tmp_path, "capped", capped_project()))):
        (repo / ".beads").mkdir()
        emitted = emit(home=tmp_path / "home", cwd=repo, agent_type="conexus:developer", user_settings=_user_at_caps() if name == "capped" else None)
        ctx = context(emitted)
        assert _AGENT_PROTOCOL_BEADS in ctx, name
        with capsys.disabled():
            print(f"\nCAP beads {name:<8} conexus:developer emitted JSON {len(emitted):>5}  (cap {CAP})")  # noqa: T201 -- the RDR asks the test to print each count
        assert len(emitted) < CAP and len(emitted.encode("utf-8")) < CAP, name


# -- the RDR-facts line is sent only where the project has an RDR directory (Sam 2026-12-10, RDR facts from T2) ------------------

def test_the_rdr_facts_line_names_the_real_t2_titles_the_file_fallback_and_the_decision_route() -> None:
    """The titles are the ones ``nx rdr`` writes: the project is named for the MAIN checkout, ``<id>`` holds status and epic,
    ``<id>-gate-latest`` the gate outcome, ``<id>-research-<n>`` research; with no T2 record the file's frontmatter is read."""
    line = _PROTOCOL_RDR_FACTS
    for needle in ("`memory_get`", "`<main checkout>_rdr`", "`<id>` status+epic", "`<id>-gate-latest`", "`<id>-research-<n>`",
                   "no record: the file's frontmatter", "decisions: `search` corpus `rdr`"):
        assert needle in line, needle
    assert "<repo>" not in line and "grep" not in line, "no reading of the file is forbidden"
    assert "nexus" not in line.lower(), "plugin text names no nexus-specific project; <main checkout> is the agent's to fill"
    assert len(line.encode("utf-8")) <= 190


def test_the_questions_give_back_what_the_rdr_line_costs() -> None:
    """The line's cost is carved from the added questions' budget (3 in all, 160 bytes each), so the worst case stays where it was."""
    assert _audience.MAX_BRIEF_QUESTIONS == subagent_start._MAX_ADDED_QUESTIONS
    assert subagent_start._brief_question_bytes(False) == subagent_start._BRIEF_QUESTION_BYTES == 160
    kept = subagent_start._brief_question_bytes(True)
    assert (160 - kept) * _audience.MAX_BRIEF_QUESTIONS >= len(_PROTOCOL_RDR_FACTS.encode("utf-8")) > (159 - kept) * _audience.MAX_BRIEF_QUESTIONS


def test_a_long_question_is_cut_in_an_rdr_project_and_reads_whole_in_another(tmp_path) -> None:
    long_q, short_q = "q" * 150, "Does it hold in both modes?"
    for has_rdr, expect in ((False, long_q), (True, "q" * (subagent_start._brief_question_bytes(True) - 3) + "...")):
        repo = _repo(tmp_path, f"r{int(has_rdr)}", {"version": 1, "brief_questions": [long_q, short_q]})
        if has_rdr:
            (repo / "docs" / "rdr").mkdir(parents=True)
        ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type="conexus:developer"))
        assert f"5. {expect}\n" in ctx and f"6. {short_q}\n" in ctx, has_rdr


@pytest.mark.parametrize("agent_type", ["conexus:developer", "conexus:deep-research-synthesizer", "nexus-code-review-expert"])
def test_a_dispatch_in_a_project_with_an_rdr_directory_gets_the_rdr_facts_line(tmp_path, agent_type) -> None:
    repo = _repo(tmp_path, "r", with_rules_keys({"version": 1}))
    (repo / "docs" / "rdr").mkdir(parents=True)
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type))
    assert _AGENT_PROTOCOL + _PROTOCOL_RDR_FACTS in ctx, agent_type
    assert ctx.count("RDR facts,") == 1


@pytest.mark.parametrize("agent_type", ["conexus:developer", "conexus:deep-research-synthesizer"])
def test_a_dispatch_in_a_project_without_an_rdr_directory_never_gets_it(tmp_path, agent_type) -> None:
    repo = _repo(tmp_path, "r", with_rules_keys({"version": 1}))
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type=agent_type))
    assert _AGENT_PROTOCOL in ctx and "RDR facts" not in ctx and "_rdr/" not in ctx, agent_type


def test_the_rdr_facts_line_follows_the_beads_protocol_in_a_project_with_both(tmp_path) -> None:
    repo = _repo(tmp_path, "r", None)
    (repo / ".beads").mkdir()
    (repo / "docs" / "rdr").mkdir(parents=True)
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type="conexus:developer"))
    assert _AGENT_PROTOCOL_BEADS + _PROTOCOL_RDR_FACTS in ctx


def test_a_cwd_below_the_project_root_and_a_configured_rdr_path_both_count(tmp_path) -> None:
    repo = _repo(tmp_path, "r", None)
    (repo / "design" / "records").mkdir(parents=True)
    (repo / ".nexus.yml").write_text("indexing:\n  rdr_paths: [design/records]\n", encoding="utf-8")
    deep = repo / "src" / "pkg"
    deep.mkdir(parents=True)
    ctx = context(emit(home=tmp_path / "home", cwd=deep, agent_type="conexus:developer"))
    assert _PROTOCOL_RDR_FACTS in ctx


def test_an_rdr_directory_above_the_repository_root_does_not_count(tmp_path) -> None:
    outer = tmp_path / "outer"
    (outer / "docs" / "rdr").mkdir(parents=True)
    repo = _repo(outer, "inner", None)
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type="conexus:developer"))
    assert "RDR facts" not in ctx


def test_a_type_without_the_protocol_gets_no_rdr_facts_line(tmp_path) -> None:
    repo = _repo(tmp_path, "r", None)
    (repo / "docs" / "rdr").mkdir(parents=True)
    ctx = context(emit(home=tmp_path / "home", cwd=repo, agent_type="general-purpose"))
    assert _RELAY in ctx and "RDR facts" not in ctx


@pytest.mark.parametrize("beads", [False, True], ids=["rdr", "beads+rdr"])
def test_the_rdr_cases_are_under_9900_in_characters_and_bytes_at_the_seeded_and_the_capped_worst_cases(tmp_path, capsys, beads) -> None:
    """A project with an RDR directory (and, in the second case, beads too: the largest protocol block). The cap holds in characters
    (RDR-261: a 9,900-character string arrived whole) AND in UTF-8 bytes. The capped project's texts are padded with two-byte
    characters, so its byte count is the longer unit: it is 10,026 B (RDR only) and 10,067 B (beads and RDR) with the line sent
    and the questions whole, which is why the line takes its cost from the added questions (``_brief_question_bytes``)."""
    label = "beads+rdr" if beads else "rdr"
    for name, repo in (("seeded", _seeded_repo(tmp_path)), ("capped", _repo(tmp_path, "capped", capped_project()))):
        if beads:
            (repo / ".beads").mkdir()
        (repo / "docs" / "rdr").mkdir(parents=True)
        emitted = emit(home=tmp_path / "home", cwd=repo, agent_type="conexus:developer", user_settings=_user_at_caps() if name == "capped" else None)
        ctx = context(emitted)
        assert (_AGENT_PROTOCOL_BEADS if beads else _AGENT_PROTOCOL) + _PROTOCOL_RDR_FACTS in ctx, name
        if name == "capped":
            assert ctx.count("...\n") >= 3, "the three added questions are at their cap, so each is cut to give back the line's cost"
        with capsys.disabled():
            print(f"\nCAP {label:<9} {name:<8} conexus:developer emitted JSON {len(emitted):>5} chars {len(emitted.encode('utf-8')):>5} bytes  (cap {CAP})")  # noqa: T201 -- the RDR asks the test to print each count
        assert len(emitted) < CAP, f"{name}: {len(emitted)} characters of emitted JSON >= {CAP}"
        assert len(emitted.encode("utf-8")) < CAP, f"{name}: {len(emitted.encode())} bytes of emitted JSON >= {CAP}"


# -- a user-scope agent composed from a conexus body (`nx agents install`) carries the body's cut, so it gets the protocol too -----

_MARK = "<!-- generated by `nx agents install worktree-developer` from sn 1.0.0 + conexus 8.5.11; inputs sha256 0123456789abcdef. Do not edit; re-run to refresh. -->"
_FRONT = "---\nname: {name}\nmodel: opus\n---\n"


def _installed(home: Path, rel: str, text: str) -> None:
    """Write ``~/.claude/agents/<rel>`` (``rel`` may climb out of the directory, as a hostile type name would)."""
    target = home / ".claude" / "agents" / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    ("agent_type", "planted", "file_text", "gets_protocol"),
    [
        ("worktree-developer", "worktree-developer.md", _FRONT.format(name="worktree-developer") + _MARK + "\nbody\n", True),
        ("some-composed-agent", "some-composed-agent.md", _FRONT.format(name="some-composed-agent") + _MARK + "\nbody\n", True),
        ("worktree-developer", None, "", False),  # nothing installed: a plain type
        ("my-agent", "my-agent.md", _FRONT.format(name="my-agent") + "No marker here.\n", False),
        ("my-agent", "my-agent.md", _FRONT.format(name="my-agent") + "<!-- generated by `nx agents install my-agent` from sn 1.0.0; inputs sha256 ab. -->\n", False),
        ("my-agent", "my-agent.md", _FRONT.format(name="my-agent") + "A note quoting " + _MARK + " mid-line.\n", False),
        # a type that climbs out of the agents directory: the marked file is really there, so only the name check refuses it
        ("../outside", "../outside.md", _FRONT.format(name="outside") + _MARK + "\n", False),
        ("sub/dir", "sub/dir.md", _FRONT.format(name="dir") + _MARK + "\n", False),
    ],
)
def test_a_user_agent_composed_from_a_conexus_body_gets_the_protocol_and_an_unrelated_one_the_relay(tmp_path, agent_type, planted, file_text, gets_protocol) -> None:
    home = tmp_path / "home"
    if planted is not None:
        _installed(home, planted, file_text)
    repo = _repo(tmp_path, "r", None)
    ctx = context(emit(home=home, cwd=repo, agent_type=agent_type))
    assert (_AGENT_PROTOCOL in ctx) is gets_protocol, agent_type
    assert (_RELAY in ctx) is (not gets_protocol), agent_type


@pytest.mark.parametrize("settings", ["seeded", "capped"])
def test_a_composed_agent_stays_under_the_cap_at_the_worst_cases(tmp_path, settings) -> None:
    home = tmp_path / "home"
    _installed(home, "worktree-developer.md", _FRONT.format(name="worktree-developer") + _MARK + "\nbody\n")
    if settings == "seeded":
        emitted = emit(home=home, cwd=_seeded_repo(tmp_path), agent_type="worktree-developer")
    else:
        emitted = emit(home=home, cwd=_repo(tmp_path, "capped", capped_project()), agent_type="worktree-developer", user_settings=_user_at_caps())
    ctx = context(emitted)
    assert _AGENT_PROTOCOL in ctx and _NX_TIERS in ctx and "\n5. " in ctx, "a composed developer gets the protocol, the storage docs and the brief check"
    assert len(emitted) < CAP and len(emitted.encode("utf-8")) < CAP, f"{len(emitted)} characters of emitted JSON >= {CAP}"


# -- the text the cut bodies stopped carrying that the hook must (RDR-261 Phase 2 review) ---------------------------------------------


def test_the_autolink_recipe_gives_the_json_shape_the_auto_linker_reads() -> None:
    """The cut bodies (debugger, deep-analyst, architect-planner) no longer show the link-context entry's JSON, and
    ``catalog/auto_linker.py`` skips anything that is not ``{"targets": [{"tumbler"|"target_tumbler", "link_type"}]}``."""
    import re

    from nexus.catalog.auto_linker import read_link_contexts
    from nexus.hooks.subagent_start import _NX_AUTOLINK

    found = re.search(r"\{\"targets\".*\}", _NX_AUTOLINK)
    assert found, "the recipe shows no JSON entry"
    entry = json.loads(found.group(0))
    target = entry["targets"][0]
    assert entry["source_agent"] and target["link_type"]
    key = next((k for k in ("tumbler", "target_tumbler") if k in target), None)
    assert key, "the recipe's entry names no tumbler key the auto-linker reads"
    # replace only the placeholder VALUE: the key under test is the recipe's own
    contexts = read_link_contexts([{"content": json.dumps({**entry, "targets": [{**target, key: "1.2.3"}]})}])
    assert [(c.target_tumbler, c.link_type) for c in contexts] == [("1.2.3", target["link_type"])]


def test_the_protocol_write_back_agrees_with_the_t1_section() -> None:
    """nexus-y1ijm.2: the T1 section is the rule (T2 only for a record the brief or the agent definition requires); the protocol
    block's write-back line used to send every agent to T2 for 'decisions and findings'."""
    from nexus.hooks.subagent_start import _NX_T1

    assert "T2 memory_put only for a record your brief or your agent definition requires" in _NX_T1
    for block in (_AGENT_PROTOCOL, _AGENT_PROTOCOL_BEADS):
        assert "`memory_put` only for a record your brief or agent definition requires" in block
        assert "decisions and findings" not in block and "Findings not stored are lost" not in block


def test_the_protocol_keeps_the_pre_flight_reads_mandatory_and_names_the_only_valid_skip() -> None:
    p = _AGENT_PROTOCOL.lower()
    assert "mandatory" in p and "feels directly available" in p
    assert "structural" in p and "only valid skip" in p


@pytest.mark.parametrize("agent_type", ["conexus:developer", "conexus:code-review-expert"])
def test_the_dispatched_start_of_work_t3_read_names_the_knowledge_corpus(tmp_path, agent_type) -> None:
    """The T3 read before work is for prior work, which lives in ``knowledge``. ``search`` with no corpus covers every ``code__``
    collection of the tenant, and a dispatch that does it ran a statement over dozens of collections to the engine's 30 s bound
    (search-503). Agents read code with Read and Grep ("code: Read, Grep"); every conexus agent has Serena disallowed, so
    the sentence must not point at it."""
    ctx = context(emit(home=tmp_path / "home", cwd=_repo(tmp_path, "r", None), agent_type=agent_type))
    sentence = ctx.split("Before substantive work", 1)[1].split("T2 `mcp__plugin_conexus_nexus__memory_search`", 1)[0]
    assert "`mcp__plugin_conexus_nexus__search`" in sentence
    assert 'corpus="knowledge"' in sentence, sentence
    assert "code: Read, Grep" in sentence, "the sentence says where code is read instead"
    assert "Serena" not in sentence, "every conexus agent disallows Serena"
