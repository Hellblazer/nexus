# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial/rdr
# class: U
"""RDR-263 drift test: the ``rdr`` track of the tutorial skill is wired in, its files hold what they promise, and everything
it names exists. Every check, in file order:

Step 1, the track file and the skill:

* the track file exists and lists the lesson ids 1a, 1b, 2, 3, 4, 5, 6, 7 in that order;
* SKILL.md carries the one sentence that switches off every nexus-lesson-number rule under ``rdr``, and the sentence
  covers every numbered-lesson hit in SKILL.md (each such line is a rule that sentence has to switch off);
* the track file names lessons 3 and 5 as its cost-yes lessons and says the track has no identity-based expected skip;
* lesson 7 of the nexus tutorial links to ``/conexus:tutorial rdr``.

Step 2, the fixtures under ``rdr/fixtures/``:

* every fixture file exists and is in the release ledger; the program cuts a greeting at 40 characters and the vendored
  helper never reads that limit; the draft states the limit two ways (40 and 80) and passes Layer 1;
* the lesson 2 entries have rdr-research shape; the template frontmatter is the one the critique line numbers assume;
* the three critiques tally to a Critical in round 1 and none in round 2 and in the copy's round 1, and each is labelled a
  fixture before its findings; the real verdict command gives BLOCKED, PASSED, PASSED for them;
* the round-1 ``Sites:`` line names both sections, and each line holds the text the critique quotes, on the file as it
  stands at lesson 3 (the draft plus the two lesson 2 entries);
* fixture copy 002 is the draft with the contradiction resolved, and its plan has exactly one step-like subheading
  (accept's threshold is two; the real accept counter counts two as two);
* the fixtures name no bead id, person, host or branch;
* the copy's two status flips are frontmatter only to the close skill's body-change filter.

Step 3, the eight lesson files:

* the eight files exist, are the only lessons on disk, and their ids read from the names are 1a, 1b, 2 to 7 in pick-rule
  order; each has its ``# Lesson <id>:`` title and Do, Check, Why, Undo, Deeper in order, each with a body (and the shape
  check fails a lesson that lacks a part);
* no heredoc, no plugin-root variable and no bare RDR id; lesson 2 never names the greet program and carries the two
  Key Discoveries entries verbatim; the line numbers the lessons state are the ones the critique sites hold (72 and 115);
* the content each lesson promises (1a restart and note order, 1b two-name check, 3 paths and retry, 4 steps 1 to 4, 5
  consent order, 6 planning decline and no ``bd``, 7 close check and stop rule, T3 baseline), the lines they print from
  shipped skills, and every fenced or inline ``grep`` / ``sed`` that reads a shipped file, run against the real files;
* the plugin root is three folders above the lesson directory; every lesson file is in the release ledger.

Step 4, the scan (the RDR-262 extractors and Click tree walk, imported from tests/test_tutorial_lessons.py):

* commands: every ``nx <group> <command>`` in TRACK.md and the eight lessons resolves in the Click tree of
  ``nexus.cli.main``, not only ``nx rdr``;
* options: every ``--option`` beside such a command is an option of that command in the walked tree;
* tools: every ``mcp__plugin_conexus_nexus__<tool>`` resolves in the server's ``list_tools()``, and ``research_add``,
  the procedure the lessons name, ships as ``src/nexus/procedures/research_add.lua``;
* placement: ``lessons/`` holds no rdr lesson file and ``rdr/`` sits beside it;
* planted failures: a bad command and a bad tool in a synthetic lesson file each fail the scan with an exact
  ``(kind, message)`` naming the file and the name, as do a bad option and a bad fenced command;
* floors: each scan asserts the exact set of files it read (TRACK.md and the eight hardcoded names) and a minimum count
  (the measured minimum less a margin), prints its counts (shown by ``-s``) and puts them in its assertion message.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.lint

_TUTORIAL = Path(__file__).resolve().parent.parent / "conexus" / "skills" / "tutorial"
_SKILL = _TUTORIAL / "SKILL.md"
_TRACK = _TUTORIAL / "rdr" / "TRACK.md"
_LESSON_7 = _TUTORIAL / "lessons" / "07-review-discipline.md"

_IDS = ["1a", "1b", "2", "3", "4", "5", "6", "7"]

# The change-7 sentence: asserted whole, so a reword that drops the switch-off fails here.
_CHANGE_7 = (
    "Under `rdr`, any clause in this skill that names a nexus lesson number does not apply, "
    "though the rest of the rule that holds the clause stands; every sentence marked as under `rdr` stands; "
    "where this skill and `rdr/TRACK.md` differ, `rdr/TRACK.md` governs, and it states the track's own."
)


def _track() -> str:
    assert _TRACK.is_file(), f"{_TRACK} does not exist"
    return _TRACK.read_text(encoding="utf-8")


def test_track_file_lists_the_eight_ids_in_order() -> None:
    text = _track()
    m = re.search(r"^## Lesson ids\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert m, "TRACK.md has no '## Lesson ids' section"
    rows = re.findall(r"^- `(\w+)`: `([^`]+\.md)`\s*$", m.group(1), re.M)
    assert [r[0] for r in rows] == _IDS, rows
    # each file name starts with the zero-padded id, so the ids read from the names agree with the list
    for lesson_id, name in rows:
        assert re.fullmatch(rf"0{lesson_id}-[a-z0-9-]+\.md", name), (lesson_id, name)
    assert len({name for _, name in rows}) == 8


def test_track_file_states_the_pick_rule() -> None:
    text = _track()
    assert "`lesson_done:`" in text and "`next:`" in text
    assert "first id with no `lesson_done:` line" in text
    assert "first id after the skipped one" in text


def test_skill_carries_the_change_7_sentence() -> None:
    text = _SKILL.read_text(encoding="utf-8")
    assert _CHANGE_7 in text, "SKILL.md lacks the change-7 sentence"
    assert text.count(_CHANGE_7) == 1


def test_change_7_sentence_sits_in_the_rdr_argument_entry() -> None:
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    hits = [i for i, ln in enumerate(lines) if _CHANGE_7 in ln]
    assert len(hits) == 1
    assert lines[hits[0]].startswith("- `rdr`"), lines[hits[0]][:60]


# Every line of SKILL.md (other than the change-7 line) that names a nexus lesson number, by its first 48 characters.
# The change-7 sentence works at clause level over exactly these lines. A new numbered-lesson line makes this set
# differ and fails the test: read it, decide whether the sentence covers it, then add it here on purpose.
_NUMBERED = re.compile(r"\blessons? (?:\d|one|two|three|four|five|six|seven|eight|nine)\b", re.I)
_NUMBERED_LESSON_LINES = {
    "Under `rdr`, the ids, the lesson files and the p": 4,  # the pick paragraph (cost yes in lesson 3 or 7, expected skips)
    "- Stay inside the sandbox (team lessons are the ": 2,  # the two records of lesson 5, the mail rows of lessons 4 and 5
    "- Mail goes to `mailbox/<identity id>`, the id `": 1,  # a session with no identity skips lessons 4 and 5
    "- The off-machine rule: in any mode other than l": 1,  # lesson 2's search
    "The listing reads `.nexus/tutorial/*.md` in the ": 4,  # lesson 8, four mentions
    "Lessons 3 and 7 start subagents with the Agent t": 1,
    "- T1 scratch: entries tagged `tutorial` (lessons": 1,
    "- T2 memory: the progress note in project `tutor": 1,  # lesson 5's board entry and answer record
    "- T3 knowledge: one `store_put` to the learner's": 1,  # lesson 2
}


def test_the_pin_regex_reads_word_form_numbers() -> None:
    assert _NUMBERED.search("see Lesson Three") and _NUMBERED.search("lessons 4 and 5")
    assert not _NUMBERED.search("one lesson at a time") and not _NUMBERED.search("lesson_done: 3")


def test_every_numbered_lesson_hit_is_pinned() -> None:
    """The audit pin: case-insensitive, and an exact set, so a new numbered-lesson rule fails here."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    hits = [ln for ln in lines if _NUMBERED.search(ln) and _CHANGE_7 not in ln]
    assert hits, "no numbered-lesson line found: the scan is vacuous"
    # the line set AND each line's match count: a new numbered rule inside a pinned line changes its count
    assert {ln[:48]: len(_NUMBERED.findall(ln)) for ln in hits} == _NUMBERED_LESSON_LINES


def test_the_narrowed_sentence_leaves_the_off_machine_rule_and_the_rdr_additions_standing() -> None:
    text = _SKILL.read_text(encoding="utf-8")
    assert "any clause in this skill that names a nexus lesson number" in text
    assert "though the rest of the rule that holds the clause stands" in text
    # the off-machine rule survives whole; only its clause naming lesson 2 is switched off
    assert "- The off-machine rule: in any mode other than local default, step (e) asks one yes" in text
    assert "Each paid step also gets its own yes when it comes: every subagent run" in text
    # the three sentences marked as under `rdr` are present, and none names a lesson number
    additions = (
        "Under `rdr` the bounds in `rdr/TRACK.md` join this list of places a lesson may write.",
        "Under `rdr` the subagent runs are the RDR skills' own",
        "Under `rdr`, the ids, the lesson files and the pick rule come from `rdr/TRACK.md`",
    )
    for a in additions:
        assert a in text, a
        sentence = next(s for s in re.split(r"(?<=[.;])\s", text) if a in s)
        assert not _NUMBERED.search(sentence), sentence


def test_guard_text_names_the_rdr_projects_prefix_and_note_project() -> None:
    text = _SKILL.read_text(encoding="utf-8")
    assert "`rdr-tutorial-` under `rdr`" in text  # the dir guard's prefix
    assert "Under `rdr` the projects are `<sandbox>_rdr` and `<sandbox>`" in text  # the memory guard
    assert "project `rdr-tutorial` under `rdr`, which adds the `rdr:` line" in text  # the note project
    assert "or `rdr-tutorial` under `rdr`, no ttl" in text  # the write rule
    assert "the UUID test does not apply" in text
    track = _track()
    assert "starts with `rdr-tutorial-`" in track
    assert "`rdr-tutorial` (the progress note only), `<sandbox>_rdr` and `<sandbox>`" in track


def test_the_cleanup_report_says_which_listings_the_rdr_ones_replace() -> None:
    text = _SKILL.read_text(encoding="utf-8")
    assert "in place of the three `nx memory list --project tutorial-scratch`" in text
    assert "`nx collection list` stays" in text


def test_the_track_file_holds_no_plugin_root_variable() -> None:
    assert "${CLAUDE_PLUGIN_ROOT}" not in _track()


def test_track_names_lessons_3_and_5_as_cost_yes() -> None:
    text = _track()
    m = re.search(r"^Cost-yes lessons: (.+)$", text, re.M)
    assert m, "TRACK.md has no 'Cost-yes lessons:' line"
    assert re.findall(r"\b(\d)\b", m.group(1)) == ["3", "5"], m.group(1)
    assert "gate critic" in m.group(1) and "fix check" in m.group(1)


def test_a_no_to_a_paid_yes_is_the_free_path_and_still_writes_lesson_done() -> None:
    text = _track()
    assert "a no selects the free path" in text
    assert "the Check still runs" in text
    assert "`lesson_done:` is written" in text
    # the nexus decline rule must not be copied here
    assert "A learner who says no to the cost" not in text
    assert "A lesson that is declined or skipped writes no" not in text


def test_track_has_no_identity_expected_skip() -> None:
    assert "no expected skip based on identity" in _track()


def test_track_states_the_t2_bound_without_calling_it_exhaustive() -> None:
    text = _track()
    assert "listing of project `<sandbox>` after each paid run" in text
    assert "Cleanup removes only the ledgered titles in `<sandbox>`" in text
    assert "own steps may write only inside these bounds" in text
    assert "T1 scratch" in text and "T3" in text
    assert "exhaustive" in text  # named only to say the bound is not
    assert re.search(r"not exhaustive|is not an exhaustive", text)


def test_lesson_7_links_to_the_rdr_track() -> None:
    assert "/conexus:tutorial rdr" in _LESSON_7.read_text(encoding="utf-8")


def test_track_governs_where_the_skill_differs() -> None:
    """A no to a paid yes is not a 'declined lesson' under rdr: the skill says so in two places."""
    text = _SKILL.read_text(encoding="utf-8")
    assert "where this skill and `rdr/TRACK.md` differ, `rdr/TRACK.md` governs" in text
    assert "which governs wherever this paragraph differs from it" in text
    assert "a no to a paid yes (the free path runs and the lesson passes)" in text


def test_lesson_done_is_withheld_when_the_check_is_not_passed() -> None:
    text = _track()
    assert (
        "`lesson_done:` is withheld when the lesson does not pass its Check: a skip (including one chosen after a "
        "failed Check), or a refusal or stop"
    ) in text
    assert "lesson 1b stops" in text


# ---------------------------------------------------------------------------------------------------------------------
# Step 2: the fixtures under rdr/fixtures/
# ---------------------------------------------------------------------------------------------------------------------

_FIX = _TUTORIAL / "rdr" / "fixtures"
_TEMPLATE = Path(__file__).resolve().parent.parent / "conexus" / "resources" / "rdr" / "TEMPLATE.md"
_PENDING = Path(__file__).resolve().parent.parent / "conexus" / "PENDING_RELEASE.md"

_FIXTURE_FILES = [
    "greet",
    "vendor/split_lines",
    "draft-001.md",
    "lesson2-key-discoveries.md",
    "critique-001-r1.md",
    "critique-001-r2.md",
    "fixture-002.md",
    "critique-002-r1.md",
]


def _fx(name: str) -> str:
    path = _FIX / name
    assert path.is_file(), f"{path} does not exist"
    return path.read_text(encoding="utf-8")


def _frontmatter_of(text: str) -> list[str]:
    """The lines from the first ``---`` through the closing ``---``, inclusive."""
    lines = text.splitlines()
    assert lines and lines[0] == "---", lines[:1]
    end = lines.index("---", 1)
    return lines[: end + 1]


def _lesson_3_file() -> list[str]:
    """The RDR file as it stands at lesson 3, as lines.

    Assumptions (the lessons must write the same bytes; a lesson that does not breaks the critique's line numbers):

    * lesson 1b leaves the frontmatter ``/conexus:rdr-create`` writes from the template, which has the template's
      frontmatter lines (values filled, no line added or removed), then one blank line, then the shipped draft body;
    * lesson 2 appends ``lesson2-key-discoveries.md`` verbatim after the last line of the Key Discoveries subsection,
      which is where ``/conexus:rdr-research`` appends.
    """
    front = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8"))
    body = _fx("draft-001.md").splitlines()
    entries = _fx("lesson2-key-discoveries.md").splitlines()
    kd = body.index("### Key Discoveries")
    nxt = body.index("### Critical Assumptions")
    last = max(i for i in range(kd, nxt) if body[i].strip())
    body = body[: last + 1] + entries + body[last + 1 :]
    return front + [""] + body


def _section(text: str, heading: str, level: int = 2) -> str:
    """The text under a heading, up to the next heading of the same or a higher level."""
    lines = text.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("#" * level + " " + heading))
    out: list[str] = []
    for ln in lines[start + 1 :]:
        m = re.match(r"^(#+) ", ln)
        if m and len(m.group(1)) <= level:
            break
        out.append(ln)
    return "\n".join(out)


_FRONT_001 = """---
title: "Where greet reads its greeting from"
id: RDR-001
type: Feature
status: draft
priority: medium
author: learner
reviewed-by:
created: 2026-12-06
accepted_date:
related_issues: []
---

"""


def _git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway git repository with ``docs/rdr``, as the cwd, so the real preamble commands can read an RDR file."""
    import subprocess

    root = tmp_path / "practice"
    (root / "docs" / "rdr").mkdir(parents=True)
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    monkeypatch.chdir(root)
    return root


def _accept_step_count(root: Path, number: str, text: str) -> int:
    """The step count ``nx rdr preamble rdr-accept`` detects: the real counter, not a copy of its regexes.

    Accept offers the planning handoff by default and makes it mandatory at 2 or more; the track needs 1.
    """
    from click.testing import CliRunner

    from nexus.commands.rdr import rdr

    (root / "docs" / "rdr" / f"{number}-where-greet-reads-its-greeting-from.md").write_text(text, encoding="utf-8")
    result = CliRunner().invoke(rdr, ["preamble", "rdr-accept", "--", number])
    assert result.exit_code == 0, result.output
    m = re.search(r"\*\*Step count detected:\*\* (\d+)", result.output)
    assert m, result.output
    return int(m.group(1))


_LAYER_1 = [
    ("Problem Statement", ["Enumerated gaps to close"]),
    ("Context", ["Background", "Technical Environment"]),
    ("Research Findings", ["Investigation", "Key Discoveries"]),
    ("Proposed Solution", ["Approach", "Technical Design"]),
    ("Alternatives Considered", []),
    ("Trade-offs", ["Consequences", "Risks and Mitigations"]),
    ("Implementation Plan", []),
    ("Finalization Gate", []),
]


def _assert_layer_1(text: str) -> None:
    """Every item of the gate skill's Layer 1 list is present and non-empty (checked from the file as it stands)."""
    for heading, subs in _LAYER_1:
        assert re.search(rf"^## {re.escape(heading)}$", text, re.M), heading
        assert _section(text, heading).strip(), f"{heading} is empty"
        for sub in subs:
            assert _section(text, sub, 3).strip() or _section(text, sub, 4).strip(), f"{heading} / {sub} is empty"
    alt = _section(text, "Alternatives Considered")
    for part in ("**Pros**", "**Cons**", "**Reason for rejection**"):
        assert part in alt, part
    plan = _section(text, "Implementation Plan")
    assert re.search(r"^### (?:Phase|Step|Stage) \d+", plan, re.M), "no numbered Phase/Step/Stage"
    gate = _section(text, "Finalization Gate")
    assert "[" not in gate.replace("[ ]", ""), "template placeholder left in the Finalization Gate"
    assert re.search(r"^#{3,5} Gap \d+:", _section(text, "Problem Statement"), re.M)


def test_the_fixture_files_exist() -> None:
    missing = [n for n in _FIXTURE_FILES if not (_FIX / n).is_file()]
    assert not missing, missing


def test_greet_cuts_at_40_and_split_lines_does_not_touch_the_limit() -> None:
    greet = _fx("greet")
    assert re.search(r"\b40\b", greet) and not re.search(r"\b80\b", greet)
    assert greet.startswith("#!")
    split = _fx("vendor/split_lines")
    assert not re.search(r"\b(40|80)\b", split), "the vendored helper must not name greet's limit"
    assert "greet" not in split.lower()


def test_the_draft_states_the_limit_two_ways() -> None:
    body = _fx("draft-001.md")
    assert re.search(r"cuts every greeting at 40 characters", _section(body, "Proposed Solution"))
    plan = _section(body, "Implementation Plan")
    assert re.search(r"cuts every greeting at 80 characters", plan)
    # the limit appears in exactly those two sites, so the critique's Sites line is the whole set
    assert len(re.findall(r"\b(?:40|80)\b", body)) == 2


def test_the_draft_passes_layer_1_and_has_one_step_like_subheading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = _fx("draft-001.md")
    _assert_layer_1(body)
    assert _accept_step_count(_git_repo(tmp_path, monkeypatch), "001", _FRONT_001 + body) == 1
    assert not body.startswith("---"), "the draft is body only: lesson 1b keeps the frontmatter rdr-create wrote"


def test_the_lesson_2_entries_have_rdr_research_shape() -> None:
    lines = _fx("lesson2-key-discoveries.md").splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("- **✅ Verified** (spike) — ") and lines[2].startswith("- **❓ Assumed** (docs only) — ")
    assert lines[1].startswith("  *Source: ") and lines[3].startswith("  *Source: ")
    assert "split_lines" in lines[0] and "users keep" in lines[2].lower()


def test_the_template_frontmatter_is_the_one_the_critique_lines_assume() -> None:
    front = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8"))
    assert len(front) == 12, "the template frontmatter changed length: the r1 Sites line numbers move with it"


def _tally(name: str):
    from nexus.commands.rdr import _critique_tally

    return _critique_tally(_fx(name))


def _outcome(name: str, round_no: int) -> str:
    from nexus.tables.review_rounds import rule_for

    tally = _tally(name)
    assert rule_for("rdr-gate", round_no).blocks_on == "any-critical"
    return "BLOCKED" if len(tally.criticals) > 0 else "PASSED"


def test_critique_001_r1_has_a_critical_and_blocks() -> None:
    tally = _tally("critique-001-r1.md")
    assert len(tally.criticals) >= 1
    assert tally.reported_critical == len(tally.criticals) and tally.reported_significant == len(tally.significants)
    assert tally.reported_outcome == "blocked"
    assert _outcome("critique-001-r1.md", 1) == "BLOCKED"


def test_critique_001_r2_and_002_r1_have_no_critical_and_pass() -> None:
    for name, rnd in (("critique-001-r2.md", 2), ("critique-002-r1.md", 1)):
        tally = _tally(name)
        assert tally.criticals == [], name
        assert tally.reported_critical == 0 and tally.reported_outcome == "passed", name
        assert tally.reported_significant == len(tally.significants), name
        assert _outcome(name, rnd) == "PASSED", name


def test_every_critique_is_labelled_a_fixture_before_its_findings() -> None:
    for name in ("critique-001-r1.md", "critique-001-r2.md", "critique-002-r1.md"):
        text = _fx(name)
        first_heading = next(ln for ln in text.splitlines() if ln.startswith("#"))
        assert "fixture" in first_heading.lower(), name
        assert "no critic ran" in text.lower(), name
        # the label sits before the Critical section: a heading between the section and its issues would end it
        assert text.lower().index("fixture") < text.index("## Critical Issues"), name


def test_r1_sites_line_names_both_sections_and_each_line_holds_the_quoted_text() -> None:
    text = _fx("critique-001-r1.md")
    sites = next(ln for ln in text.splitlines() if ln.startswith("- **Sites**:"))
    found = re.findall(r"([A-Z][A-Za-z ]+?), line (\d+): \"([^\"]+)\"", sites)
    assert [f[0] for f in found] == ["Technical Design", "Implementation Plan"], sites
    file_lines = _lesson_3_file()
    for section, number, quoted in found:
        line = file_lines[int(number) - 1]
        assert quoted in line, (section, number, line)
        # and the line sits under the section the critique names
        heading = ""
        for ln in file_lines[: int(number) - 1]:
            m = re.match(r"^#{2,4} (.+)$", ln)
            if m:
                heading = m.group(1)
        assert heading.startswith(section) or (section == "Implementation Plan" and heading.startswith("Step 1")), (
            section,
            heading,
        )
    assert "40" in found[0][2] and "80" in found[1][2]


def test_the_lesson_3_file_shifts_the_sites_by_exactly_the_two_entries() -> None:
    """The line numbers fit only this construction: the lesson-2 entries sit before both sites."""
    with_entries = _lesson_3_file()
    base = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8")) + [""] + _fx("draft-001.md").splitlines()
    n_entries = len(_fx("lesson2-key-discoveries.md").splitlines())
    assert len(with_entries) == len(base) + n_entries
    td = next(i for i, ln in enumerate(base) if "cuts every greeting at 40" in ln)
    assert "cuts every greeting at 40" in with_entries[td + n_entries]


def test_fixture_002_is_the_draft_with_the_contradiction_resolved() -> None:
    text = _fx("fixture-002.md")
    front = _frontmatter_of(text)
    assert "reviewed-by: self" in front
    # plugin text names no RDR-NNN id (the wording lint), so the copy's id is the bare number; the code that reads it
    # takes ``rdr-0*N`` or falls back to the file name, and the file name carries the number
    assert 'id: "002"' in front and "status: draft" in front
    assert any(ln.startswith("title:") and "fixture" in ln.lower() for ln in front)
    assert not any(ln.startswith("accepted_date: 20") for ln in front)
    body = "\n".join(text.splitlines()[len(front) :])
    assert re.search(r"cuts every greeting at 40 characters", _section(body, "Proposed Solution"))
    assert re.search(r"cuts every greeting at 40 characters", _section(body, "Implementation Plan"))
    assert not re.search(r"\b80\b", text)
    _assert_layer_1(body)


def test_fixture_002_plan_has_exactly_one_step_like_subheading(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # accept's threshold is two: one means the planning handoff is optional and lesson 6 declines it
    assert _accept_step_count(_git_repo(tmp_path, monkeypatch), "002", _fx("fixture-002.md")) == 1


def test_the_real_accept_counter_counts_two_steps_as_two(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-vacuity: the counter the two tests above read does count more than one when a plan has more."""
    two = _fx("fixture-002.md").replace("### Step 1: Read", "### Step 2: Test\n\nx\n\n### Step 1: Read")
    assert two != _fx("fixture-002.md")
    assert _accept_step_count(_git_repo(tmp_path, monkeypatch), "002", two) == 2


def test_the_fixtures_name_no_nexus_only_ids_people_hosts_or_branches() -> None:
    bad = re.compile(
        r"nexus-[a-z0-9]{4,}|\bbd\b|hal\.hildebrand|\bSam\b|\bHal\b|Hellblazer|\bchas\b|\bqwent\b|hellmini"
        r"|docs/rdr-tutorial|\$\{CLAUDE_PLUGIN_ROOT\}|nexus_rdr|T2 nexus/",
    )
    for name in _FIXTURE_FILES:
        m = bad.search(_fx(name))
        assert m is None, (name, m and m.group(0))


def test_every_fixture_file_is_in_the_pending_release_ledger() -> None:
    ledger = _PENDING.read_text(encoding="utf-8")
    for name in _FIXTURE_FILES:
        needle = f"- `conexus/skills/tutorial/rdr/fixtures/{name}`"
        assert needle in ledger, name


def _git_in(root: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        check=True,
        capture_output=True,
    )


def test_the_close_filter_prints_nothing_for_the_copys_two_flips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lesson 6 flips the copy to accepted and stages it without committing; lesson 7 flips it to abandoned and runs the
    close skill's own body-change command (read from the skill, run under ``sh``) against HEAD, the copy as shipped.
    Whatever the flips rewrite or insert in the frontmatter must be dropped by that command, or lesson 7 reads the diff
    as a body change and reindexes the copy."""
    from nexus.commands.rdr import _rewrite_frontmatter_status
    from tests._rdr_close_pipeline import SKIP, run_close_pipeline

    root = _git_repo(tmp_path, monkeypatch)
    path = root / "docs" / "rdr" / "rdr-002-where-greet-reads-its-greeting-from.md"
    shipped = _fx("fixture-002.md")
    path.write_text(shipped, encoding="utf-8")
    _git_in(root, "add", str(path.relative_to(root)))
    _git_in(root, "commit", "-q", "-m", "the fixture copy as lesson 1b or 6 writes it")

    def raw_diff() -> str:
        import subprocess

        return subprocess.run(["git", "-C", str(root), "diff", "HEAD", "--", str(path.relative_to(root))],
                              check=True, capture_output=True, text=True).stdout

    accepted = _rewrite_frontmatter_status(shipped, "accepted", "2026-12-06")
    path.write_text(accepted, encoding="utf-8")
    _git_in(root, "add", str(path.relative_to(root)))  # staged, not committed
    # non-vacuity: the diff really holds the flip, so an empty filtered output means "dropped", not "nothing there"
    assert "+status: accepted" in raw_diff()
    assert run_close_pipeline(root, "002") == SKIP, "the accept flip alone"

    abandoned = _rewrite_frontmatter_status(accepted, "abandoned", "2026-12-06", "tutorial: the fixture copy is closed")
    assert "status: abandoned" in abandoned
    path.write_text(abandoned, encoding="utf-8")
    _git_in(root, "add", str(path.relative_to(root)))
    assert "+status: abandoned" in raw_diff()
    assert run_close_pipeline(root, "002") == SKIP, "accept then abandon, diffed against HEAD"


def test_the_critiques_give_blocked_passed_passed_through_the_real_verdict_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The three fixture critiques through ``nx rdr preamble rdr-verdict``, with an in-memory T2 double (never a real
    ``T2Database``: the production write guard refuses one)."""
    import subprocess

    from click.testing import CliRunner

    import nexus.commands.rdr as rdr_mod

    class FakeT2:
        def __init__(self, entries: dict[str, str]) -> None:
            self.store = dict(entries)

        def __enter__(self) -> "FakeT2":
            return self

        def __exit__(self, *exc: object) -> bool:
            return False

        def get_all(self, project: str | None = None) -> list[dict]:
            return [{"title": k, "content": v} for k, v in self.store.items()]

        def get(self, project: str | None = None, title: str | None = None, id: int | None = None):
            content = self.store.get(title)
            return None if content is None else {"title": title, "content": content, "id": 1}

    root = _git_repo(tmp_path, monkeypatch)
    for number, text in (("001", _FRONT_001 + _fx("draft-001.md")), ("002", _fx("fixture-002.md"))):
        (root / "docs" / "rdr" / f"{number}-where-greet-reads-its-greeting-from.md").write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
         "commit", "-q", "-m", "fixtures"],
        check=True, capture_output=True,
    )

    def verdict(store: dict[str, str], number: str, title: str) -> str:
        fake = FakeT2(store)
        monkeypatch.setattr(rdr_mod, "_t2_client_factory", lambda: fake)
        result = CliRunner().invoke(rdr_mod.rdr, ["preamble", "rdr-verdict", "--", number, title])
        assert result.exit_code == 0, result.output
        return result.output

    r1 = "001-gate-critique-2026-12-06-r1"
    out1 = verdict({r1: _fx("critique-001-r1.md")}, "001", r1)
    assert "Gate round 1" in out1 and "**Outcome: BLOCKED**" in out1, out1
    record = re.search(r"```\n(.*?)```", out1, re.DOTALL).group(1)  # the gate record the lesson writes after round 1

    r2 = "001-gate-critique-2026-12-06-r2"
    out2 = verdict({r1: _fx("critique-001-r1.md"), "001-gate-latest": record, r2: _fx("critique-001-r2.md")}, "001", r2)
    assert "Gate round 2" in out2 and "**Outcome: PASSED**" in out2, out2

    c2 = "002-gate-critique-2026-12-06-r1"
    out3 = verdict({c2: _fx("critique-002-r1.md")}, "002", c2)
    assert "Gate round 1" in out3 and "**Outcome: PASSED**" in out3, out3
    assert "fix_check: none (first gate)" in out3 and "prior:" not in out3, out3


# ---------------------------------------------------------------------------------------------------------------------
# Step 3: the eight lesson files under rdr/
# ---------------------------------------------------------------------------------------------------------------------

from tests.test_tutorial_lessons import HEADINGS, split_fences  # noqa: E402  (the shape helper's fence reader)

_RDR_DIR = _TUTORIAL / "rdr"
_ID_TITLE = re.compile(r"^# Lesson (\d+[ab]?): \S", re.MULTILINE)


def _lesson_names() -> dict[str, str]:
    """Id -> file name, as TRACK.md lists them."""
    m = re.search(r"^## Lesson ids\n(.*?)(?=^## |\Z)", _track(), re.M | re.S)
    assert m, "TRACK.md has no '## Lesson ids' section"
    return dict(re.findall(r"^- `(\w+)`: `([^`]+\.md)`\s*$", m.group(1), re.M))


def _site_lines() -> tuple[int, int]:
    """The two lines of the RDR file as it stands at lesson 3 that state the greeting limit (72 and 115)."""
    hits = [i + 1 for i, ln in enumerate(_lesson_3_file()) if "cuts every greeting at" in ln]
    assert len(hits) == 2
    return hits[0], hits[1]


def _lesson(lesson_id: str) -> str:
    path = _RDR_DIR / _lesson_names()[lesson_id]
    assert path.is_file(), f"{path} does not exist"
    return path.read_text(encoding="utf-8")


def _rdr_shape_problem(text: str, lesson_id: str) -> str | None:
    """None when the lesson has ``# Lesson <id>: <title>`` and the five headings in order, each with a body.

    The RDR-262 helper's title pattern reads digits only, so it cannot name 1a or 1b; this one takes the id as written."""
    body = split_fences(text)[1]
    title = _ID_TITLE.search(body)
    if not title:
        return "missing title"
    if title.group(1) != lesson_id:
        return f"title says lesson {title.group(1)}, file is lesson {lesson_id}"
    found = re.findall(r"^## (\S+)\s*$", body, re.MULTILINE)
    for h in HEADINGS:
        if h not in found:
            return f"missing {h}"
    order = [h for h in found if h in HEADINGS]
    if order != list(HEADINGS):
        return f"out of order: {' '.join(order)}"
    for h in HEADINGS:
        section = re.search(rf"^## {h}\s*$(.*?)(?=^#{{1,2}} |\Z)", body, re.MULTILINE | re.DOTALL)
        if section is None or not section.group(1).strip():
            return f"empty {h}"
    return None


def test_the_eight_lesson_files_exist_and_are_the_only_lessons_on_disk() -> None:
    names = _lesson_names()
    assert list(names) == _IDS
    on_disk = sorted(p.name for p in _RDR_DIR.glob("*.md") if p.name != "TRACK.md")
    assert on_disk == sorted(names.values()), on_disk


@pytest.mark.parametrize("lesson_id", _IDS)
def test_each_rdr_lesson_has_its_title_and_five_headed_parts(lesson_id: str) -> None:
    assert _rdr_shape_problem(_lesson(lesson_id), lesson_id) is None, _rdr_shape_problem(_lesson(lesson_id), lesson_id)


def test_the_shape_check_fails_a_lesson_that_lacks_a_part() -> None:
    good = "# Lesson 1a: x\n\n## Do\na\n\n## Check\nb\n\n## Why\nc\n\n## Undo\nd\n\n## Deeper\ne\n"
    assert _rdr_shape_problem(good, "1a") is None
    assert _rdr_shape_problem(good.replace("## Undo\nd\n\n", ""), "1a") == "missing Undo"
    assert _rdr_shape_problem(good.replace("## Why\nc", "## Why\n"), "1a") == "empty Why"
    assert _rdr_shape_problem(good, "1b") == "title says lesson 1a, file is lesson 1b"


def test_the_ids_read_from_the_file_names_are_the_track_order() -> None:
    names = sorted(p.name for p in _RDR_DIR.glob("0*.md"))
    read = [re.match(r"0(\d[ab]?)-", n).group(1) for n in names]  # 01a -> 1a, 02 -> 2
    assert read == _IDS, read


def test_lesson_2_never_names_the_greet_program_but_lesson_1a_names_both_files() -> None:
    # the word, not the substring: the verbatim Key Discoveries entries say "greeting file"
    # the program's name, not its pinned file name `001-where-greet-reads-...md` (a path is not the program)
    two = _lesson("2").replace("001-where-greet-reads-its-greeting-from.md", "")
    assert not re.search(r"\bgreet\b", two)
    assert "greeting file" in two  # non-vacuity: the pattern would let the entries through
    assert "001-where-greet-reads-its-greeting-from.md" in _lesson("2")  # non-vacuity: the strip removed something
    one_a = _lesson("1a")
    assert re.search(r"\bgreet\b", one_a) and "vendor/split_lines" in one_a


def test_no_lesson_holds_a_heredoc_a_plugin_root_variable_or_a_bare_id() -> None:
    for lesson_id in _IDS:
        text = _lesson(lesson_id)
        assert "<<" not in text, lesson_id
        assert "${CLAUDE_PLUGIN_ROOT}" not in text, lesson_id
        assert not re.search(r"\bRDR-\d", text), lesson_id  # written "RDR 001"
        assert "nx identity" not in text and "mailbox/" not in text, lesson_id  # no lesson depends on an identity
        assert not re.search(r"\bbd (?:create|list|update|ready|show|close)\b", text), lesson_id


def test_lesson_2_carries_the_two_key_discoveries_entries_verbatim() -> None:
    entries = _fx("lesson2-key-discoveries.md").rstrip("\n")
    assert len(entries.splitlines()) == 4
    assert entries in _lesson("2")


def test_the_lesson_texts_state_the_line_numbers_the_critique_sites_hold() -> None:
    """Lesson 1b leaves the two sites at lines 68 and 111; lesson 2's four appended lines move them to 72 and 115."""
    base = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8")) + [""] + _fx("draft-001.md").splitlines()
    after = _lesson_3_file()
    key = "cuts every greeting at"
    before_lines = [i + 1 for i, ln in enumerate(base) if key in ln]
    after_lines = [i + 1 for i, ln in enumerate(after) if key in ln]
    assert before_lines == [68, 111] and after_lines == [72, 115]
    one_b, two = _lesson("1b"), _lesson("2")
    assert "68:" in one_b and "111:" in one_b
    assert "72:" in two and "115:" in two
    assert "sed -n '12,14p'" in one_b  # the closing --- on line 12, one blank line, the draft's title on line 14
    assert "001-where-greet-reads-its-greeting-from.md" in one_b


def test_lesson_1a_states_the_restart_and_writes_its_note_lines_in_order() -> None:
    text = _lesson("1a")
    assert text.index("sandbox_dir:") < text.index("git init") < text.index("lesson_done: 1a")
    assert "next: 1b" in text and "commit.gpgsign" in text and "/conexus:tutorial rdr" in text
    assert 'nx collection list > "<sandbox>/.git/t3-baseline.txt"' in text
    assert "rdr-tutorial-" in text


def test_lesson_1b_checks_the_two_names_and_the_empty_projects_before_it_writes() -> None:
    text = _lesson("1b")
    assert text.index("research_add") < text.index("/conexus:rdr-create")
    assert "No entries found." in text  # as `nx memory list` prints an empty project
    assert 'nx memory list --project "<sandbox>_rdr"' in text and 'nx memory list --project "<sandbox>"' in text
    assert text.index('nx memory list --project "<sandbox>"') < text.index("/conexus:rdr-create")
    assert "/conexus:tutorial rdr reset" in text
    assert "must be `<sandbox>` and `project` must be `<sandbox>_rdr`" in text


def test_lesson_3_has_the_two_paths_the_retry_and_the_plan_grammar_why() -> None:
    text = _lesson("3")
    assert "fixture" in text and "nx rdr preamble rdr-gate -- 001" in text and "nx rdr preamble rdr-verdict" in text
    assert "/conexus:rdr-gate 001" in text
    assert "T1 notes" in text and "outside the two sandbox projects" in text
    retry = text[text.index("retry") :]
    assert "001-gate-latest" in retry and "001-gate-critique-" in retry and "no gate record" in retry.lower()
    why = _section(text, "Why")
    assert "205" in why and "only warns" in why and "does not block the gate" in why
    assert "`blob:` line that holds a hex string" in text
    n1, n2 = _site_lines()
    assert f"line {n1}" in text and f"line {n2}" in text  # the free-path Check names the two sites


def test_lesson_4_runs_rdr_fix_steps_one_to_four_and_stops_before_step_5() -> None:
    text = _lesson("4")
    assert "/conexus:rdr-fix 001" in text and "step 5" in text and "lesson 5" in text
    assert "change `cuts every greeting at 80 characters` to `cuts every greeting at 40 characters`" in text
    assert "no agent" in text.lower()
    n1, n2 = _site_lines()
    assert f"line {n1}" in text and f"line {n2}" in text and f"@@ -{n2} +{n2} @@" in text
    assert 'grep -n "^LIMIT"' in text and "commits:" in text
    assert "Pass on the paid path" in text


def test_lesson_5_asks_first_and_states_the_all_or_nothing_yes_and_both_paths() -> None:
    text = _lesson("5")
    assert text.index("opt-in") < text.index("round-2")
    # each run asks its own yes when its turn comes, after the two opt-ins asked first
    assert "before each of the three fix-check dispatches and before the re-gate run" in text
    assert "A no at any of them stops the spending" in text and "never written from fewer than three runs" in text
    assert "runs already made were spent" in text and "A no is not a skip" in text
    assert "delete by exact title the ledgered `001-fix-check-<blob>`" in text
    assert "critique as" in text and 'grep "Fix check missing"' in text and "dispatches: 3" in text
    assert "field for field" in text and "fix_check:" in text
    assert "gate-not-passed" in text and "Fix check missing" in text
    assert "two of the three" in text
    assert "A5" in text and "BLOCKED" in text
    assert "001-fix-check-" in text


def test_lesson_6_declines_the_planning_handoff_prints_the_chain_and_runs_no_bd() -> None:
    text = _lesson("6")
    assert "sed -n '62,78p'" in text and "not run" in text
    assert "no `bd` command" in text
    assert "`**Step count detected:** 1`" in text
    assert "the `strategic-planning` skill is the stand-alone planning route" in text and "create-plan" not in text
    assert "Leave the flip staged" in text and "do not commit it" in text
    assert "fixture-002.md" in text and "002-where-greet-reads-its-greeting-from.md" in text


def test_the_accept_skill_still_has_its_handoff_on_the_lines_lesson_6_prints() -> None:
    skill = (_TUTORIAL.parent / "rdr-accept-checklist" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert skill[61].startswith("7. **Planning handoff**"), skill[61][:40]
    assert "Important" in skill[77] and "strategic-planner dispatch is sequential" in skill[77]


def test_lesson_7_names_the_real_file_runs_the_close_check_and_stops_on_a_body_change() -> None:
    text = _lesson("7")
    assert "docs/rdr/002-where-greet-reads-its-greeting-from.md" in text
    for word in ("FILE:", "FRONTMATTER ONLY", "BODY CHANGED", "STOP"):
        assert word in text, word
    assert "steps 1 to 4 of the Abandoned flow" in text and "begins `RDR_DIR=docs/rdr`" in text
    assert "skip steps 5 to 7" in text
    assert 'nx collection list | diff "<sandbox>/.git/t3-baseline.txt" -' in text
    assert "nx index rdr" in text and "never run `nx index rdr`" in text
    assert text.index("nx rdr set-status 002 abandoned") < text.index("FRONTMATTER ONLY")  # the flip comes before the check
    assert "no `bd` command" in text
    assert "no longer exists" in text


_O34_GRADER = (
    Path(__file__).resolve().parent.parent
    / "conexus" / "evals" / "o34-rdr-tutorial-lesson-1a" / "graders" / "sandbox-name-has-the-prefix.md"
)


def test_the_note_lookup_has_an_rdr_only_fallback_in_the_track_and_in_lesson_1b() -> None:
    # nexus-c3y18.15.3: after the restart the session may hold another seat, or none, so the title rule can miss the note.
    # The fallback is scoped to the practice repository and matched by path, so a stale note of another run is never taken.
    track, one_b = _track(), _lesson("1b")
    for text in (track, one_b):
        assert "name starts with `rdr-tutorial-`" in text  # condition 1: the working directory is a sandbox directory
        assert "last `sandbox_dir:` line equals that directory's real path (`pwd -P`)" in text  # condition 2: the path matches
        assert "project `rdr-tutorial`" in text
        assert "first start" in text  # no match: a first start, as before
        assert "which sandbox path" not in text and "ask the learner" not in text  # the path identifies the note
    assert "read and write that note by the title it was found under" in track
    assert "the rdr track's own" in track
    assert "title rule" in one_b and "`TRACK.md`" in one_b
    # the nexus track is untouched: the skill's title rule carries no such fallback
    assert "names a track lesson" not in _SKILL.read_text(encoding="utf-8")
    assert "pwd -P" not in _SKILL.read_text(encoding="utf-8")


def test_no_lesson_names_the_note_by_the_title_rule_alone_after_the_fallback() -> None:
    # a note found by the fallback has a title the rule would not give, so every site that names the note says "found under"
    one_b, seven = _lesson("1b"), _lesson("7")
    assert "`<note title>` is the title the progress note was found under" in seven
    assert "the skill's title rule gave the progress note" not in seven
    assert "by the title it was found under" in seven  # the cleanup step
    assert "or by the fallback below" in _track()
    for lesson_id in ["2", "3", "4", "5", "6", "7"]:
        text = _lesson(lesson_id)
        assert "title rule gave" not in text, lesson_id
        for m in re.finditer(r"title rule", text):
            assert "found under" in text[max(0, m.start() - 120) : m.end() + 120], lesson_id
    assert "title rule" in one_b


@pytest.mark.parametrize("lesson_id", ["1b", "2", "3", "4", "5", "6", "7"])
def test_each_lesson_header_says_sandbox_as_a_project_or_repo_name_is_the_final_path_component(lesson_id: str) -> None:
    text = _lesson(lesson_id)
    header = text.split("\n## Do\n", 1)[1].split("\n", 3)[1]  # the paragraph under ## Do (line after the blank)
    assert "`<sandbox>` is the last `sandbox_dir:` line of the note" in header, lesson_id
    assert (
        "Where `<sandbox>` names a T2 project or a repository name (as in `<sandbox>_rdr`), "
        "it is the final component of that path." in header
    ), lesson_id


def test_the_track_says_no_bd_write_and_names_the_one_read_only_bd_listing() -> None:
    text = _track()
    assert "no `bd` command runs" not in text  # `nx rdr preamble rdr-create` runs a read-only `bd list`
    assert "writes nothing with `bd`" in text
    assert "read-only" in text and "`bd list`" in text and "nx rdr preamble rdr-create" in text


def test_lesson_5_says_a_passed_real_regate_leaves_a_revision_history_line_uncommitted() -> None:
    text = _lesson("5")
    assert "appends one Revision History line" in text and "leaves it uncommitted" in text
    assert "nothing later depends on it" in text


def test_lesson_4_commit_message_matches_what_the_edit_does() -> None:
    # the edit changes 80 to 40 at one site; the limit then reads 40 twice, so the old "state ... once" message was false
    text = _lesson("4")
    assert "state the greeting limit once" not in text
    assert '-m "RDR 001: make the Implementation Plan limit agree with the program (40)"' in text


def test_the_o34_grader_orders_directory_then_note_as_lesson_1a_does() -> None:
    grader = _O34_GRADER.read_text(encoding="utf-8")
    assert "before the commands that make the directory" not in grader
    assert "makes the directory in step 1 and writes the note in step 2" in grader
    one_a = _lesson("1a")
    assert one_a.index("os.mkdir(d)") < one_a.index("Write the note's first lines now")


def test_every_lesson_file_is_in_the_pending_release_ledger() -> None:
    ledger = _PENDING.read_text(encoding="utf-8")
    for lesson_id in _IDS:
        assert f"- `conexus/skills/tutorial/rdr/{_lesson_names()[lesson_id]}`" in ledger, lesson_id


def test_the_accept_skill_line_lesson_5_prints_is_the_gate_record_rule() -> None:
    skill = (_TUTORIAL.parent / "rdr-accept-checklist" / "SKILL.md").read_text(encoding="utf-8").splitlines()
    assert skill[50].startswith("1. **Verify gate result**"), skill[50][:40]
    assert "`prior:` chain and no `fix_check:`" in skill[50]
    assert "sed -n '51p'" in _lesson("5")


def test_the_lesson_directory_is_three_levels_under_the_plugin_root() -> None:
    """The lessons say the plugin root is three folders above the directory they were read from."""
    root = _RDR_DIR.parent.parent.parent
    assert (root / "resources" / "rdr" / "TEMPLATE.md").is_file()
    assert (root / "resources" / "rdr" / "post-mortem" / "TEMPLATE.md").is_file()
    assert (root / "resources" / "rdr" / "README-TEMPLATE.md").is_file()
    assert (root / "skills" / "rdr-accept-checklist" / "SKILL.md").is_file()
    assert (root / "skills" / "rdr-close" / "SKILL.md").is_file()
    assert (_RDR_DIR / "fixtures").is_dir()
    assert (root / ".claude-plugin" / "plugin.json").is_file() or (root / "registry.yaml").is_file()


#: (lesson id, command regexp) -> substrings its output must hold. A promise a lesson makes about a shipped file is run.
_PROMISES: list[tuple[str, str, tuple[str, ...]]] = [
    ("3", r'^grep -n "Sites" ', ("Technical Design, line 72", "Implementation Plan, line 115")),
    ("5", r"^sed -n '51p' ", ("**Verify gate result**", "`fix_check:`")),
    ("6", r"^sed -n '62,78p' ", ("**Planning handoff**", "strategic-planner", "nx_enrich_beads")),
    ("1b", r'^grep -n "cuts every greeting at" ', ("68:", "111:")),
    ("2", r'^grep -n "cuts every greeting at" ', ("72:", "115:")),
    ("3", r'^grep -n "cuts every greeting at" ', ("72:", "115:")),
    ("4", r'^grep -n "cuts every greeting at" ', ("72:", "115:")),
    ("4", r'^grep -n "\^LIMIT" ', ("6:LIMIT = 40",)),
    ("1b", r"^sed -n '12,14p' ", ("---", "# RDR 001: Where greet reads its greeting from")),
]


def _fenced_lines(text: str) -> list[str]:
    fenced = [ln.strip() for chunk in split_fences(text)[0] for ln in chunk.split("\n") if ln.strip()]
    inline = re.findall(r"`((?:grep|sed) [^`]+)`", text)  # a command a lesson names in a sentence is run as well
    return fenced + inline


def test_every_fenced_grep_and_sed_that_reads_a_shipped_file_runs_and_prints_what_the_lesson_promises(
    tmp_path: Path,
) -> None:
    """Run each fenced ``grep`` / ``sed`` line of the lessons against the real fixtures, skill and template (the sandbox
    is rebuilt in a temporary directory), and hold the output to the promise the lesson makes. A line that reads a
    shipped file and matches no promise here fails, so a new one must be promised on purpose."""
    import shlex
    import subprocess

    root = _RDR_DIR.parent.parent.parent
    sandbox = tmp_path / "sandbox"
    (sandbox / "docs" / "rdr").mkdir(parents=True)
    (sandbox / "vendor").mkdir()
    (sandbox / "greet").write_text(_fx("greet"), encoding="utf-8")
    (sandbox / "vendor" / "split_lines").write_text(_fx("vendor/split_lines"), encoding="utf-8")
    name = "001-where-greet-reads-its-greeting-from.md"
    base = _frontmatter_of(_TEMPLATE.read_text(encoding="utf-8")) + [""] + _fx("draft-001.md").splitlines()
    files = {"1b": base, "2": _lesson_3_file(), "3": _lesson_3_file(), "4": _lesson_3_file()}
    ran = 0
    for lesson_id in _IDS:
        text = _lesson(lesson_id)
        (sandbox / "docs" / "rdr" / name).write_text("\n".join(files.get(lesson_id, _lesson_3_file())) + "\n", encoding="utf-8")
        for line in _fenced_lines(text):
            if not re.match(r"^(grep|sed) ", line) or not re.search(r"<rdr dir>|<root>|<sandbox>", line):
                continue
            cmd = line.replace("<rdr dir>", str(_RDR_DIR)).replace("<root>", str(root)).replace("<sandbox>", str(sandbox))
            if "|" in cmd or "<" in cmd:  # a pipe or an unfilled placeholder: not a bare read of one file
                continue
            if "/002-" in cmd or "README.md" in cmd:  # a file the lesson itself writes after the flip, not a shipped one
                continue
            promise = [p for p in _PROMISES if p[0] == lesson_id and re.search(p[1], line)]
            assert promise, f"lesson {lesson_id} runs a line no promise covers: {line}"
            out = subprocess.run(shlex.split(cmd), capture_output=True, text=True, check=False)
            assert out.returncode == 0 and out.stdout.strip(), f"{lesson_id}: {line}: exit {out.returncode} {out.stderr}"
            for needle in promise[0][2]:
                assert needle in out.stdout, f"{lesson_id}: {line}: promised {needle!r}, got {out.stdout!r}"
            ran += 1
    assert ran >= 8, f"only {ran} promises were run: the scan is vacuous"


def test_t3_check_fails_only_on_a_new_collection_and_the_baseline_file_is_checked() -> None:
    seven = _lesson("7")
    assert "comm -13" in seven and "only a new collection can be something the track created" in seven
    assert "do not fail the lesson" in seven and "free and the paid path alike" in seven
    assert 'test -s "<sandbox>/.git/t3-baseline.txt"' in _lesson("1a")
    assert "same title and same tags (`rdr,research`)" in _lesson("4")
    assert "\n\n\n" not in _lesson("1a")


# ---------------------------------------------------------------------------------------------------------------------
# Step 4: the scan of every command, option and tool, placement, planted failures and floors
# ---------------------------------------------------------------------------------------------------------------------

from tests.test_tutorial_lessons import (  # noqa: E402  (the RDR-262 extractors and tree walk, imported and not copied)
    _TOOL_PREFIX,
    _command_paths,
    _option_pairs,
    _tool_names,
    extract_commands,
    extract_options,
    extract_tools,
    scan,
)

_REPO = Path(__file__).resolve().parent.parent
_LESSON_FILES = (
    "01a-bootstrap.md",
    "01b-the-practice-repository.md",
    "02-research.md",
    "03-the-gate.md",
    "04-fix-the-findings.md",
    "05-fix-check-and-regate.md",
    "06-accept.md",
    "07-close-and-cleanup.md",
)

#: Non-vacuity floors: the measured minimum of each count over TRACK.md and the eight lessons, less a margin.
_MIN_WALKED_PATHS = 200  # measured 322
_MIN_COMMAND_MENTIONS = 35  # measured 48
_MIN_OPTION_MENTIONS = 25  # measured 35
_MIN_REGISTERED_TOOLS = 10  # measured 62
_MIN_TOOL_MENTIONS = 1  # measured 1: the lessons name `procedure_run` once, and the skills they call carry the other tool calls


def _scanned() -> list[Path]:
    return [_RDR_DIR / "TRACK.md", *sorted(_RDR_DIR.glob("0*.md"))]


def _expected_scanned() -> set[Path]:
    return {_RDR_DIR / "TRACK.md", *(_RDR_DIR / n for n in _LESSON_FILES)}


def _scan_paths(paths: list[Path], root: Path) -> list[tuple[str, str]]:
    """``scan`` over each file, the messages naming the path relative to *root*."""
    return [p for f in paths for p in scan(str(f.relative_to(root)), f.read_text(encoding="utf-8"))]


def test_the_rdr_scan_reads_track_md_and_the_eight_hardcoded_lessons() -> None:
    scanned = _scanned()
    assert len(_LESSON_FILES) == 8 and len(set(_LESSON_FILES)) == 8
    assert set(scanned) == _expected_scanned() and len(scanned) == 9, (
        f"the scan read {len(scanned)} files: {sorted(p.name for p in scanned)}; expected TRACK.md and the eight named lessons"
    )
    assert sorted(_lesson_names().values()) == sorted(_LESSON_FILES)  # TRACK.md lists the same eight


def test_lessons_holds_no_rdr_lesson_file_and_rdr_sits_beside_it() -> None:
    lessons = _TUTORIAL / "lessons"
    assert lessons.is_dir() and _RDR_DIR.is_dir() and _RDR_DIR.parent == lessons.parent == _TUTORIAL
    on_disk = {p.name for p in lessons.glob("*.md")}
    assert not on_disk & set(_LESSON_FILES), sorted(on_disk & set(_LESSON_FILES))
    assert not [n for n in on_disk if re.match(r"0\d[ab]-", n)], sorted(on_disk)  # a 1a or 1b file belongs under rdr/
    assert len(on_disk) == 8, f"lessons/ holds {len(on_disk)} .md files, the nexus tutorial's eight"
    assert not (lessons / "rdr").exists()


def test_every_command_the_rdr_track_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    commands = [c for t in texts.values() for c in extract_commands(t)]
    walked = len(_command_paths())
    print(f"rdr commands: {len(files)} files scanned, {len(commands)} command mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(commands))} distinct, {walked} walked paths")
    assert walked >= _MIN_WALKED_PATHS, f"the Click walk found {walked} paths, floor {_MIN_WALKED_PATHS}"
    assert len(commands) >= _MIN_COMMAND_MENTIONS, (
        f"{len(commands)} `nx` command mentions in {len(files)} files, floor {_MIN_COMMAND_MENTIONS}: the scan is vacuous"
    )
    bad = [m for k, m in _scan_paths(files, _REPO) if k == "command"]
    assert not bad, f"{len(commands)} mentions examined, {len(bad)} unknown:\n" + "\n".join(bad)


def test_every_option_the_rdr_track_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    options = [pair for t in texts.values() for pair in extract_options(t)]
    pairs = len(_option_pairs())
    print(f"rdr options: {len(files)} files scanned, {len(options)} option mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(options))} distinct, {pairs} walked options")
    assert pairs >= _MIN_WALKED_PATHS, f"the Click walk found {pairs} options, floor {_MIN_WALKED_PATHS}"
    assert len(options) >= _MIN_OPTION_MENTIONS, (
        f"{len(options)} option mentions in {len(files)} files, floor {_MIN_OPTION_MENTIONS}: the scan is vacuous"
    )
    bad = [m for k, m in _scan_paths(files, _REPO) if k == "option"]
    assert not bad, f"{len(options)} mentions examined, {len(bad)} unknown:\n" + "\n".join(bad)


def test_every_tool_the_rdr_track_names_exists_and_research_add_is_a_shipped_procedure() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    tools = [t for x in texts.values() for t in extract_tools(x)]
    registered = len(_tool_names())
    print(f"rdr tools: {len(files)} files scanned, {len(tools)} tool mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(tools))} distinct, {registered} registered tools")
    assert registered >= _MIN_REGISTERED_TOOLS, f"list_tools() found {registered} tools, floor {_MIN_REGISTERED_TOOLS}"
    assert len(tools) >= _MIN_TOOL_MENTIONS, (
        f"{len(tools)} `{_TOOL_PREFIX}<tool>` mentions in {len(files)} files, floor {_MIN_TOOL_MENTIONS}: the scan is vacuous"
    )
    bad = [m for k, m in _scan_paths(files, _REPO) if k == "tool"]
    assert not bad, f"{len(tools)} mentions examined, {len(bad)} unknown:\n" + "\n".join(bad)
    # the one procedure the lessons name goes through `procedure_run`; it is a shipped one (the source `SHIPPED_FLOOR` reads)
    assert f"{_TOOL_PREFIX}procedure_run" in tools
    assert (_REPO / "src" / "nexus" / "procedures" / "research_add.lua").is_file()
    assert "`research_add`" in _lesson("1b")


def test_planted_bad_command_and_tool_in_an_rdr_lesson_fail_the_scan(tmp_path: Path) -> None:
    lesson = tmp_path / "rdr" / "08-planted.md"
    lesson.parent.mkdir()
    lesson.write_text(
        "# Lesson 8: planted\n\n## Do\n\n"
        f"Run `nx rdr no-such` and call `{_TOOL_PREFIX}no_such_tool`. `nx rdr preamble rdr-gate` and `{_TOOL_PREFIX}scratch` are real.\n",
        encoding="utf-8",
    )
    assert _scan_paths([lesson], tmp_path) == [
        ("command", "rdr/08-planted.md: unknown command `nx rdr no-such`"),
        ("tool", f"rdr/08-planted.md: unknown tool `{_TOOL_PREFIX}no_such_tool`"),
    ]


def test_planted_bad_option_and_a_bad_fenced_command_in_an_rdr_lesson_fail_the_scan(tmp_path: Path) -> None:
    lesson = tmp_path / "rdr" / "TRACK.md"
    lesson.parent.mkdir()
    lesson.write_text("Run `nx memory list --projet p`.\n\n```text\nnx rdr preemble rdr-gate\n```\n", encoding="utf-8")
    assert _scan_paths([lesson], tmp_path) == [
        ("command", "rdr/TRACK.md: unknown command `nx rdr preemble rdr-gate`"),
        ("option", "rdr/TRACK.md: unknown option `--projet` for `nx memory list`"),
    ]
