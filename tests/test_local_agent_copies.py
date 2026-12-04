# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-y1ijm.3,nexus-y1ijm.4; .claude/agents,.nexus/project.json
# class: A
"""The local copies of the five read-only conexus agents are what ``scripts/gen_local_agents.py`` writes (RDR-261 Phase 2 Step 4).

nexus keeps ``.claude/agents/nexus-<name>.md`` for ``code-review-expert``, ``substantive-critic``, ``deep-analyst``,
``codebase-deep-analyzer`` and ``test-validator``: the plugin agent with ``omitClaudeMd: true`` (it starts without CLAUDE.md and
gets the project's rules file from the rules hook), the Skill tool disallowed on the two reviewers, and the dispatch references
renamed. A copy that silently falls behind the plugin agent it was built from is the incident this test answers: it fails develop
when a copy differs from what the generator would write, when a copy is missing, when ``.claude/agents/`` holds a ``nexus-`` file the
generator would not write, or when ``subagent_rules_agents`` in ``.nexus/project.json`` does not name exactly the five.

It is file-only and runs in the default loop, and it fails CI rather than reporting: Sam's narrowing of RDR-258 rule (h) for this
test (T2 ``nexus/sam-ruling-rdr261-scope-agentsmd-drift-2026-11-29``, item 3). It compares the agent text nexus's reviewers run, not a
counted quantity, so it needs no baseline. Owner: RDR-261's epic (nexus-y1ijm).

``SITES`` is the fixed site list of the rename table: every occurrence of one of the five names in the five cut sources, written
here by hand, with the row that decides it (R1 to R5 rename, K1 to K6 keep). The generator finds the occurrences by pattern; this
list is the oracle, so a missed rename, a wrong rename or an occurrence nobody listed fails naming the file and line.
"""
from __future__ import annotations

import difflib
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nexus.hooks import subagent_rules

REPO = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("gen_local_agents", REPO / "scripts" / "gen_local_agents.py")
assert _spec and _spec.loader
gen = importlib.util.module_from_spec(_spec)
sys.modules["gen_local_agents"] = gen
_spec.loader.exec_module(gen)

SOURCE_DIR = REPO / "conexus" / "agents"
DEST_DIR = REPO / ".claude" / "agents"
PROJECT_JSON = REPO / ".nexus" / "project.json"
FIVE = ("code-review-expert", "substantive-critic", "deep-analyst", "codebase-deep-analyzer", "test-validator")
REVIEWERS = ("code-review-expert", "substantive-critic")

#: (source file, a fragment of the line that is unique to that site, the agent name at the site, the row)
SITES: tuple[tuple[str, str, str, str], ...] = (
    ("code-review-expert.md", "dispatch substantive-critic alongside it", "substantive-critic", "R2"),
    ("code-review-expert.md", 'agent="code-review-expert"', "code-review-expert", "K1"),
    ("code-review-expert.md", "the same convention `test-validator` uses", "test-validator", "K6"),
    ("code-review-expert.md", "Dispatch `test-validator` only for coverage analysis", "test-validator", "R3"),
    ("code-review-expert.md", "dispatch `test-validator`. Skip when", "test-validator", "R3"),
    ("code-review-expert.md", "**Rationale**: test-validator owns coverage analysis", "test-validator", "K6"),
    ("code-review-expert.md", "## Next Step: test-validator", "test-validator", "R4"),
    ("code-review-expert.md", "same vocabulary `substantive-critic` emits", "substantive-critic", "K6"),
    ("substantive-critic.md", "dispatch code-review-expert alongside it", "code-review-expert", "R2"),
    ("substantive-critic.md", 'agent="substantive-critic"', "substantive-critic", "K1"),
    ("deep-analyst.md", 'tags="analysis,deep-analyst"', "deep-analyst", "K4"),
    ("deep-analyst.md", 'created_by="deep-analyst"', "deep-analyst", "K2"),
    ("deep-analyst.md", "deep-analyst findings link to debugger findings", "deep-analyst", "K6"),
    ("codebase-deep-analyzer.md", "Use codebase-deep-analyzer for comprehensive structure analysis", "codebase-deep-analyzer", "R5"),
    ("codebase-deep-analyzer.md", "Use codebase-deep-analyzer to document structure", "codebase-deep-analyzer", "R5"),
    ("codebase-deep-analyzer.md", "Use codebase-deep-analyzer for architecture review", "codebase-deep-analyzer", "R5"),
    ("codebase-deep-analyzer.md", 'agent="codebase-deep-analyzer"', "codebase-deep-analyzer", "K1"),
    ("codebase-deep-analyzer.md", '"source_agent": "codebase-deep-analyzer"', "codebase-deep-analyzer", "K3"),
    ("codebase-deep-analyzer.md", 'link_type="relates", created_by="codebase-deep-analyzer"', "codebase-deep-analyzer", "K2"),
    ("codebase-deep-analyzer.md", 'link_type="supersedes", created_by="codebase-deep-analyzer"', "codebase-deep-analyzer", "K2"),
)


def _lf(path: Path) -> str:
    return path.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")


def _tree(tmp_path: Path) -> tuple[Path, Path]:
    """A throwaway ``(source_dir, dest_dir)``: the five real sources, and the copies the generator writes from them."""
    src, dest = tmp_path / "agents", tmp_path / "dest"
    src.mkdir()
    for n in FIVE:
        shutil.copyfile(SOURCE_DIR / f"{n}.md", src / f"{n}.md")
    gen.write_all(src, dest)
    return src, dest


def listed_agents_problems(project_json: Path) -> list[str]:
    """What is wrong with ``subagent_rules_agents``: it must name exactly the five generated agents, each once."""
    try:
        listed = json.loads(project_json.read_text(encoding="utf-8")).get("subagent_rules_agents")
    except (OSError, ValueError) as exc:
        return [f"{project_json.name}: unreadable ({exc})"]
    want = sorted(f"{gen.PREFIX}{n}" for n in FIVE)
    if not isinstance(listed, list) or sorted(str(x) for x in listed) != want:
        return [f"subagent_rules_agents is {listed!r}, not exactly the five generated agents {want}"]
    return []


# -- the tree itself ---------------------------------------------------------------------------------------------------


def test_the_copies_on_disk_are_what_the_generator_writes() -> None:
    copies = sorted(p.name for p in DEST_DIR.glob(f"{gen.PREFIX}*.md"))
    assert len(copies) == 5, f"found {len(copies)} copies to check, not five: {copies}"
    assert gen.check(SOURCE_DIR, DEST_DIR) == []


def test_the_rules_hook_is_listed_for_exactly_the_five_copies_once_activated() -> None:
    """Activation Step 2 has landed: a tree with any generated copy must set ``subagent_rules`` (to a file in the tree) and
    ``subagent_rules_agents`` (exactly the five), because a copy starts with neither CLAUDE.md nor the rules file otherwise."""
    copies = sorted(p.name for p in DEST_DIR.glob(f"{gen.PREFIX}*.md"))
    assert copies, "no generated copy found, so there is nothing for the rules hook to be listed for"
    keys = json.loads(PROJECT_JSON.read_text(encoding="utf-8"))
    assert "subagent_rules_agents" in keys, f"the copies {copies} start without CLAUDE.md and subagent_rules_agents is not set"
    assert "subagent_rules" in keys, "subagent_rules_agents is set but subagent_rules is not: the rules hook injects for nobody"
    assert listed_agents_problems(PROJECT_JSON) == []
    assert (REPO / keys["subagent_rules"]).is_file(), "the list is set but its rules file is not in the tree"


@pytest.mark.parametrize("name", FIVE)
def test_the_real_rules_hook_hands_each_copy_the_repositorys_own_rules_file(name: str) -> None:
    """RDR-261 close critique r2, S5: no test ran the rules hook on the real ``.nexus/subagent-rules.md``, so a file that grew
    past the hook's cap would turn into a one-line size notice for all five copies and nothing would go red. This runs the real
    hook on this repository's own settings for each of the five and asserts the rules text itself arrives (its last line), not
    the notice, and that the emitted JSON is inside the hook's own bound."""
    keys = json.loads(PROJECT_JSON.read_text(encoding="utf-8"))
    rules = REPO / keys["subagent_rules"]
    last_line = [ln for ln in rules.read_text(encoding="utf-8").splitlines() if ln.strip()][-1].strip()
    payload = {"session_id": "s", "agent_id": "a", "agent_type": f"{gen.PREFIX}{name}", "hook_event_name": "SubagentStart", "cwd": str(REPO)}
    result = subagent_rules.run(payload)
    assert result.stdout is not None, f"the rules hook said nothing for {gen.PREFIX}{name}"
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "was not injected" not in context, f"the rules file did not arrive, the hook sent: {context[:300]}"
    assert context.rstrip().endswith(last_line), f"the rules file's last line is missing from what {gen.PREFIX}{name} receives"
    assert len(result.stdout) <= subagent_rules.MAX_EMITTED_CHARS
    assert len(rules.read_text(encoding="utf-8")) <= subagent_rules.MAX_RULES_CHARS


def test_the_generators_agent_list_is_the_five_this_test_names() -> None:
    assert tuple(gen.AGENTS) == FIVE
    assert gen.REVIEWERS == frozenset(REVIEWERS)


# -- the drift test is not vacuous: each way a copy goes wrong turns it red, naming the file ----------------------------------


def test_a_clean_throwaway_tree_agrees(tmp_path: Path) -> None:
    src, dest = _tree(tmp_path)
    assert gen.check(src, dest) == []


def test_a_one_character_edit_to_a_source_agent_fails_naming_its_copy(tmp_path: Path) -> None:
    src, dest = _tree(tmp_path)
    path = src / "deep-analyst.md"
    path.write_text(path.read_text(encoding="utf-8") + "x", encoding="utf-8")
    assert [p.split(":")[0] for p in gen.check(src, dest)] == ["nexus-deep-analyst.md"]


def test_a_hand_edit_to_a_copy_fails_naming_it(tmp_path: Path) -> None:
    src, dest = _tree(tmp_path)
    path = dest / "nexus-test-validator.md"
    path.write_text(path.read_text(encoding="utf-8").replace("omitClaudeMd: true", "omitClaudeMd: false"), encoding="utf-8")
    assert [p.split(":")[0] for p in gen.check(src, dest)] == ["nexus-test-validator.md"]


def test_a_deleted_copy_fails_naming_it(tmp_path: Path) -> None:
    src, dest = _tree(tmp_path)
    (dest / "nexus-substantive-critic.md").unlink()
    assert gen.check(src, dest) == ["nexus-substantive-critic.md: missing"]


def test_a_stray_nexus_file_fails_naming_it(tmp_path: Path) -> None:
    src, dest = _tree(tmp_path)
    (dest / "nexus-developer.md").write_text("---\nname: nexus-developer\n---\n", encoding="utf-8")
    problems = gen.check(src, dest)
    assert len(problems) == 1 and problems[0].startswith("nexus-developer.md:"), problems


def test_an_empty_destination_reports_all_five_missing(tmp_path: Path) -> None:
    src, _ = _tree(tmp_path)
    assert sorted(p.split(":")[0] for p in gen.check(src, tmp_path / "nowhere")) == sorted(f"nexus-{n}.md" for n in FIVE)


@pytest.mark.parametrize("listed", [
    ["nexus-code-review-expert", "nexus-substantive-critic", "nexus-deep-analyst", "nexus-codebase-deep-analyzer"],
    ["nexus-code-review-expert", "nexus-substantive-critic", "nexus-deep-analyst", "nexus-codebase-deep-analyzer",
     "nexus-test-validator", "nexus-developer"],
    ["nexus-code-review-expert", "nexus-code-review-expert", "nexus-deep-analyst", "nexus-codebase-deep-analyzer",
     "nexus-test-validator"],
    ["code-review-expert", "substantive-critic", "deep-analyst", "codebase-deep-analyzer", "test-validator"],
    "nexus-code-review-expert",
    None,
])
def test_a_rules_agent_list_that_is_not_exactly_the_five_fails(tmp_path: Path, listed: object) -> None:
    path = tmp_path / "project.json"
    path.write_text(json.dumps({"version": 1, "subagent_rules_agents": listed} if listed is not None else {"version": 1}))
    assert len(listed_agents_problems(path)) == 1


# -- what the generator changes, against an oracle written here ---------------------------------------------------------------


def _expected_copy(name: str) -> str:
    """The copy of ``name`` built by string edits from ``SITES`` and the design's frontmatter rules, not from the generator."""
    src = SOURCE_DIR / f"{name}.md"
    blob = subprocess.run(["git", "hash-object", str(src)], capture_output=True, text=True, check=True).stdout.strip()
    lines = _lf(src).split("\n")
    fences = [i for i, line in enumerate(lines) if line == "---"]
    assert fences[0] == 0 and len(fences) >= 2
    close = fences[1]
    mine = [(frag, who) for f, frag, who, row in SITES if f == f"{name}.md" and row.startswith("R")]
    out = ["---", f"# Generated by scripts/gen_local_agents.py from conexus/agents/{name}.md (git blob {blob}); do not edit by hand."]
    for i, line in enumerate(lines[1:], 1):
        if i == close:
            out += ["omitClaudeMd: true", "---"]
            continue
        if i < close:
            if line == f"name: {name}":
                line = f"name: nexus-{name}"
            elif line == "disallowedTools: [mcp__plugin_sn_serena]" and name in REVIEWERS:
                line = "disallowedTools: [mcp__plugin_sn_serena, Skill]"
        for frag, who in mine:
            if frag in line:
                line = line.replace(frag, frag.replace(who, f"nexus-{who}"))
        out.append(line)
    return "\n".join(out)


@pytest.mark.parametrize("name", FIVE)
def test_each_copy_is_the_source_with_only_the_designed_changes(name: str) -> None:
    got = _lf(DEST_DIR / f"nexus-{name}.md")
    want = _expected_copy(name)
    if got != want:
        diff = "\n".join(difflib.unified_diff(want.split("\n"), got.split("\n"), "expected", "copy", n=0, lineterm=""))
        pytest.fail(f"nexus-{name}.md is not the source plus the designed changes:\n{diff}")


def _frontmatter_lines(text: str) -> list[str]:
    return text.split("\n---\n")[0].split("\n")


@pytest.mark.parametrize("name", FIVE)
def test_the_generator_adds_skill_to_disallowed_tools_on_the_two_reviewers_only(name: str) -> None:
    """What the generator writes for each real source (RDR-261): the reviewers lose the Skill tool, nobody else does."""
    copy = gen.render_all(SOURCE_DIR)[f"{gen.PREFIX}{name}.md"]
    src = next(line for line in _lf(SOURCE_DIR / f"{name}.md").split("\n") if line.startswith("disallowedTools:"))
    got = next(line for line in _frontmatter_lines(copy) if line.startswith("disallowedTools:"))
    assert got == (src.replace("]", ", Skill]") if name in REVIEWERS else src)
    assert ("Skill" in got) == (name in REVIEWERS)


@pytest.mark.parametrize("name", FIVE)
def test_the_generator_drops_claude_md_and_keeps_the_plugin_agent_memory_setting(name: str) -> None:
    copy = gen.render_all(SOURCE_DIR)[f"{gen.PREFIX}{name}.md"]
    src_front = _lf(SOURCE_DIR / f"{name}.md").split("\n---\n")[0].split("\n")
    front = _frontmatter_lines(copy)
    assert "omitClaudeMd: true" in front and f"name: {gen.PREFIX}{name}" in front
    assert ("memory: user" in src_front) == ("memory: user" in front)


def test_the_generator_refuses_a_reviewer_source_whose_tool_line_it_cannot_extend(tmp_path: Path) -> None:
    """The disallowed-tools rule cannot be skipped quietly: a reviewer whose line changed is an error, not a copy."""
    source = _lf(SOURCE_DIR / "code-review-expert.md").replace("disallowedTools: [mcp__plugin_sn_serena]", "disallowedTools: []")
    with pytest.raises(ValueError, match="disallowedTools"):
        gen.render("code-review-expert", source.encode("utf-8"))


# -- the fixed site list of the rename table -----------------------------------------------------------------------------------


def _found_sites() -> list:
    return [s for n in FIVE for s in gen.find_sites(n, _lf(SOURCE_DIR / f"{n}.md"))]


def test_the_occurrences_the_generator_found_are_the_listed_sites() -> None:
    found = _found_sites()
    assert len(found) >= 15, f"only {len(found)} occurrences found: the census is blind"
    unlisted, used = [], set()
    for s in found:
        hits = [i for i, (f, frag, who, row) in enumerate(SITES)
                if f == s.file and frag in s.text and who == s.name and row == s.row and i not in used]
        if not hits:
            unlisted.append(f"{s.file}:{s.line}: {s.name!r} as {s.row} is not in SITES: {s.text.strip()[:100]}")
        else:
            used.add(hits[0])
    missing = [f"{SITES[i][0]}: {SITES[i][1]!r} ({SITES[i][3]}) was not found by the generator" for i in range(len(SITES)) if i not in used]
    assert not unlisted and not missing, "\n".join(unlisted + missing)


def test_every_renamed_site_reads_the_nexus_name_and_every_kept_site_reads_the_plugin_name() -> None:
    checked = 0
    for f, frag, who, row in SITES:
        copy = _lf(DEST_DIR / f"{gen.PREFIX}{f[:-3]}.md")
        want = frag.replace(who, f"nexus-{who}") if row.startswith("R") else frag
        assert want in copy, f"{f}: site {frag!r} ({row}) should read {want!r} in the copy"
        if row.startswith("R"):
            assert frag not in copy, f"{f}: renamed site {frag!r} survives unrenamed in the copy"
        checked += 1
    assert checked == len(SITES) >= 15


def test_the_plugin_name_never_survives_in_a_renamed_conexus_prefix() -> None:
    for n in FIVE:
        assert "conexus:" + n not in _lf(DEST_DIR / f"nexus-{n}.md")


# -- the rows, on synthetic text (a row that matches nothing today still works) ----------------------------------------------------


def _fake(name: str, body: str, description: str = "d") -> bytes:
    tools = "disallowedTools: [mcp__plugin_sn_serena]\n" if name in REVIEWERS else ""
    return (f"---\nname: {name}\ndescription: {description}\n{tools}---\n\n{body}\n").encode()


@pytest.mark.parametrize("line,row,out", [
    ("Start conexus:test-validator for it.", "R1", "Start nexus-test-validator for it."),
    ("Dispatch `test-validator` now.", "R3", "Dispatch `nexus-test-validator` now."),
    ("## Next Step: deep-analyst", "R4", "## Next Step: nexus-deep-analyst"),
    ("Use deep-analyst to look.", "R5", "Use nexus-deep-analyst to look."),
    ('store_put(..., agent="deep-analyst")', "K1", None),
    ("It attributes this write to the deep-analyst role so tier-status slices.", "K1", None),
    ('link(created_by="deep-analyst")', "K2", None),
    ('{"source_agent": "deep-analyst"}', "K3", None),
    ('store_put(tags="a,deep-analyst,b")', "K4", None),
    ("- **vs deep-analyst**: investigates.", "K5", None),
    ("- **vs x**: unlike deep-analyst here.", "K5", None),
    ("the same convention `test-validator` uses", "K6", None),
    ("`test-validator` emits a table", "K6", None),
    ("test-validator owns coverage analysis", "K6", None),
    ("deep-analyst findings link to the others", "K6", None),
])
def test_each_row_on_a_synthetic_line(line: str, row: str, out: str | None) -> None:
    sites = gen.find_sites("code-review-expert", _fake("code-review-expert", line).decode())
    assert [s.row for s in sites] == [row], (line, sites)
    text = gen.render("code-review-expert", _fake("code-review-expert", line))
    assert (out if out is not None else line) in text


def test_the_description_row_applies_in_the_description_only() -> None:
    text = gen.render("code-review-expert", _fake("code-review-expert", "No names here.",
                                                 description="Do x; dispatch substantive-critic alongside it."))
    assert "description: Do x; dispatch nexus-substantive-critic alongside it." in text
    with pytest.raises(gen.UnmatchedName):  # the same words in the body match no row, so the generator refuses
        gen.render("code-review-expert", _fake("code-review-expert", "dispatch substantive-critic alongside it."))


def test_a_name_that_matches_no_row_stops_the_generator_naming_the_file_and_line(tmp_path: Path) -> None:
    src, dest = _tree(tmp_path)
    path = src / "code-review-expert.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nAsk deep-analyst about the cause.\n", encoding="utf-8")
    n_lines = len(path.read_text(encoding="utf-8").split("\n"))
    with pytest.raises(gen.UnmatchedName, match=rf"code-review-expert\.md:{n_lines - 1}:"):
        gen.render_all(src)
    before = {p.name: p.read_bytes() for p in dest.iterdir()}
    assert gen.main(["--source-dir", str(src), "--dest-dir", str(dest)]) == 2
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == before, "a refused run must write nothing"


def test_check_mode_writes_nothing_and_exits_one_on_drift(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src, dest = _tree(tmp_path)
    (dest / "nexus-deep-analyst.md").write_text("changed", encoding="utf-8")
    assert gen.main(["--check", "--source-dir", str(src), "--dest-dir", str(dest)]) == 1
    assert "nexus-deep-analyst.md" in capsys.readouterr().err
    assert (dest / "nexus-deep-analyst.md").read_text(encoding="utf-8") == "changed"
    assert gen.main(["--source-dir", str(src), "--dest-dir", str(dest)]) == 0
    assert gen.main(["--check", "--source-dir", str(src), "--dest-dir", str(dest)]) == 0
