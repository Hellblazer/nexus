# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial/rdr
# class: U
"""RDR-263 drift test: the ``rdr`` track of the tutorial skill is wired in and ``rdr/TRACK.md`` holds what the skill defers to it.

Step 1 checks only (the lessons and the fixtures come in later steps, with their own checks):

* the track file exists and lists the lesson ids 1a, 1b, 2, 3, 4, 5, 6, 7 in that order;
* SKILL.md carries the one sentence that switches off every nexus-lesson-number rule under ``rdr``, and the sentence
  covers every numbered-lesson hit in SKILL.md (each such line is a rule that sentence has to switch off);
* the track file names lessons 3 and 5 as its cost-yes lessons and says the track has no identity-based expected skip;
* lesson 7 of the nexus tutorial links to ``/conexus:tutorial rdr``.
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
