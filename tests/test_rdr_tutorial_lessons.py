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
    "Under `rdr`, any clause in this skill that names a nexus lesson number does not apply; "
    "the rest of that rule, and every sentence marked as under `rdr`, stands, "
    "and `rdr/TRACK.md` states the track's own."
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
_NUMBERED_LESSON_LINES = frozenset({
    "Under `rdr`, the ids, the lesson files and the p",  # the pick paragraph (cost yes in lesson 3 or 7, expected skips)
    "- Stay inside the sandbox (team lessons are the ",  # the two records of lesson 5, the mail rows of lessons 4 and 5
    "- Mail goes to `mailbox/<identity id>`, the id `",  # a session with no identity skips lessons 4 and 5
    "- The off-machine rule: in any mode other than l",  # lesson 2's search
    "The listing reads `.nexus/tutorial/*.md` in the ",  # after lesson 8
    "Lessons 3 and 7 start subagents with the Agent t",
    "- T1 scratch: entries tagged `tutorial` (lessons",
    "- T2 memory: the progress note in project `tutor",  # lesson 5's board entry and answer record
    "- T3 knowledge: one `store_put` to the learner's",  # lesson 2
})


def test_every_numbered_lesson_hit_is_pinned() -> None:
    """The audit pin: case-insensitive, and an exact set, so a new numbered-lesson rule fails here."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    pat = re.compile(r"\blessons? \d", re.I)
    hits = [ln for ln in lines if pat.search(ln) and _CHANGE_7 not in ln]
    assert hits, "no numbered-lesson line found: the scan is vacuous"
    assert len(hits) == len(_NUMBERED_LESSON_LINES), len(hits)
    assert {ln[:48] for ln in hits} == _NUMBERED_LESSON_LINES


def test_the_narrowed_sentence_leaves_the_off_machine_rule_and_the_rdr_additions_standing() -> None:
    text = _SKILL.read_text(encoding="utf-8")
    assert "any clause in this skill that names a nexus lesson number" in text
    # the off-machine rule survives whole; only its clause naming lesson 2 is switched off
    assert "- The off-machine rule: in any mode other than local default, step (e) asks one yes" in text
    assert "Each paid step also gets its own yes when it comes: every subagent run" in text
    # the three sentences marked as under `rdr` are present, and none names a lesson number
    additions = (
        "Under `rdr` the bounds in `rdr/TRACK.md` join this list of places a lesson may write.",
        "Under `rdr` the subagent runs are the RDR skills' own",
        "Under `rdr`, the ids, the lesson files and the pick rule come from `rdr/TRACK.md`",
    )
    pat = re.compile(r"\blessons? \d", re.I)
    for a in additions:
        assert a in text, a
        sentence = next(s for s in re.split(r"(?<=[.;])\s", text) if a in s)
        assert not pat.search(sentence), sentence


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
    assert "`lesson_done:` is withheld only after a skip, including a skip chosen after a failed Check" in text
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
