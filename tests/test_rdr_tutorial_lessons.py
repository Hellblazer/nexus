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
    "Under `rdr`, every rule in this skill that names a nexus lesson number does not apply, "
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


def test_every_numbered_lesson_hit_is_one_the_sentence_switches_off() -> None:
    """Pins the audit: a new numbered-lesson rule in SKILL.md must be added here on purpose."""
    lines = _SKILL.read_text(encoding="utf-8").splitlines()
    pat = re.compile(r"\blessons? \d")
    hits = [i + 1 for i, ln in enumerate(lines) if pat.search(ln) and _CHANGE_7 not in ln]
    # Every hit lies in a section the sentence covers; none may sit in the rdr argument entry itself.
    assert hits, "no numbered-lesson rule found: the scan is vacuous"
    for n in hits:
        assert not lines[n - 1].startswith("- `rdr`"), n
    # The rules named in the audit, by their anchor text: each is a rule the sentence disables.
    text = "\n".join(lines)
    for anchor in (
        "a cost yes in lesson 3 or 7",
        "(no identity in lessons 4 and 5",
        "skips lessons 4 and 5",
        "Lessons 3 and 7 start subagents",
        "(lessons 2, 3)",
        "(lesson 2)",
        "the two records of lesson 5",
        "After lesson 8",
    ):
        assert anchor in text, anchor


def test_track_names_lessons_3_and_5_as_cost_yes() -> None:
    text = _track()
    m = re.search(r"^Cost-yes lessons: (.+)$", text, re.M)
    assert m, "TRACK.md has no 'Cost-yes lessons:' line"
    assert re.findall(r"\b(\d)\b", m.group(1)) == ["3", "5"], m.group(1)
    assert "gate critic" in m.group(1) and "fix check" in m.group(1)


def test_track_has_no_identity_expected_skip() -> None:
    assert "no expected skip based on identity" in _track()


def test_track_states_the_t2_bound_without_calling_it_exhaustive() -> None:
    text = _track()
    assert "listing of project `<sandbox>` after each paid run" in text
    assert "cleanup does not remove those writes" in text
    assert "T1 scratch" in text and "T3" in text
    assert "exhaustive" in text  # named only to say the bound is not
    assert re.search(r"not exhaustive|is not an exhaustive", text)


def test_lesson_7_links_to_the_rdr_track() -> None:
    assert "/conexus:tutorial rdr" in _LESSON_7.read_text(encoding="utf-8")
