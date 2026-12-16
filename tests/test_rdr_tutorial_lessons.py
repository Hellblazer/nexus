# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial/rdr
# class: U
"""RDR-263 drift test, step 3: the eight lesson files under ``rdr/``.

* the eight files exist, are the only lessons on disk, and their ids read from the names are 1a, 1b, 2 to 7 in pick-rule
  order; each has its ``# Lesson <id>:`` title and Do, Check, Why, Undo, Deeper in order, each with a body;
* no heredoc, no plugin-root variable and no bare RDR id; the line numbers the lessons state are the ones the critique
  sites hold (72 and 115);
* the content each lesson promises, the lines they print from shipped skills, and every fenced or inline ``grep`` /
  ``sed`` that reads a shipped file, run against the real files;
* the note-lookup fallback, the ``<sandbox>`` sentence, and the ``bd`` wording;
* the plugin root is three folders above the lesson directory; every lesson file is in the release ledger.

Shared helpers: tests/_rdr_tutorial_common.py.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._rdr_tutorial_common import (
    _IDS,
    _RDR_DIR,
    _SKILL,
    _TEMPLATE,
    _TUTORIAL,
    _frontmatter_of,
    _fx,
    _ledger_text,
    _lesson,
    _lesson_3_file,
    _lesson_names,
    _section,
    _track,
)
from tests.test_tutorial_lessons import HEADINGS, split_fences

#: Roots this file's subprocesses read, which scripts/meta_tests.py's trace cannot see: the sed commands the lessons
#: name, run against shipped skill files (today rdr-accept-checklist), and the lesson fixtures they build the sandbox
#: from.
META_SCANS = ("conexus/skills", "conexus/resources/rdr")

pytestmark = pytest.mark.lint

_README_TEMPLATE = Path(__file__).resolve().parent.parent / "conexus" / "resources" / "rdr" / "README-TEMPLATE.md"


def _template_readme() -> tuple[str, list[str]]:
    """The shipped README template, cut after its table's separator row, and the header's cells."""
    lines = _README_TEMPLATE.read_text(encoding="utf-8").splitlines()
    head = next(i for i, ln in enumerate(lines) if ln.startswith("| ID"))
    cells = [c.strip() for c in lines[head].strip().strip("|").split("|")]
    return "\n".join(lines[: head + 2]) + "\n", cells

_ID_TITLE = re.compile(r"^# Lesson (\d+[ab]?): \S", re.MULTILINE)


def _site_lines() -> tuple[int, int]:
    """The two lines of the RDR file as it stands at lesson 3 that state the greeting limit (72 and 115)."""
    hits = [i + 1 for i, ln in enumerate(_lesson_3_file()) if "cuts every greeting at" in ln]
    assert len(hits) == 2
    return hits[0], hits[1]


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


def _paragraph_with(text: str, marker: str) -> str:
    """The blank-line-delimited paragraph of ``text`` that holds ``marker``."""
    hits = [p for p in text.split("\n\n") if marker in p]
    assert len(hits) == 1, f"{marker!r} is in {len(hits)} paragraphs, expected 1"
    return hits[0]


def _assert_clauses_in_order(where: str, paragraph: str, clauses: tuple[str, ...]) -> None:
    """Each clause appears after the one before it; the message names the first clause that is missing or out of order."""
    pos = 0
    for clause in clauses:
        at = paragraph.find(clause, pos)
        assert at >= 0, f"{where}: the note-lookup fallback lost or reordered the clause {clause!r} (after offset {pos})"
        pos = at + len(clause)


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
    # the clauses stand in order, each in the paragraph that holds the fallback: a dropped list step (track), a match that
    # no longer compares the last `sandbox_dir:` with `pwd -P`, or a first start moved ahead of the match fails here
    _assert_clauses_in_order(
        "TRACK.md",
        _paragraph_with(track, "The fallback runs only when"),
        (
            "runs only when no note is found under this session's title",
            "the session's working directory is a directory whose name starts with `rdr-tutorial-`",
            "list project `rdr-tutorial`",
            "take only a progress note whose last `sandbox_dir:` line equals that directory's real path (`pwd -P`)",
            "it is a first start",
        ),
    )
    _assert_clauses_in_order(
        "lesson 1b",
        _paragraph_with(one_b, "use the fallback in `TRACK.md`"),
        (
            "if that finds nothing, use the fallback in `TRACK.md`",
            "only when the working directory is a directory whose name starts with `rdr-tutorial-`",
            "takes only a note in project `rdr-tutorial` whose last `sandbox_dir:` line equals that directory's real path (`pwd -P`)",
            "it is a first start",
        ),
    )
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


_BD_COMMAND = re.compile(r"\bbd\s+([\w-]+)")


def test_no_track_file_or_lesson_runs_a_bd_command_but_the_one_read_only_listing() -> None:
    """The track and all eight lessons: every ``bd <verb>`` is the track's one read-only ``bd list``, so a write verb
    (create, update, close, dep, sync) added to any of the nine files fails here."""
    files = {"TRACK.md": _track(), **{f"lesson {i}": _lesson(i) for i in _IDS}}
    assert len(files) == 9
    found = {where: _BD_COMMAND.findall(text) for where, text in files.items()}
    assert found["TRACK.md"] == ["list"], found["TRACK.md"]  # non-vacuity: the scan sees the one allowed listing
    drifted = {where: verbs for where, verbs in found.items() if verbs and where != "TRACK.md"}
    assert not drifted, f"a lesson runs a bd command, and the track says it writes nothing with `bd`: {drifted}"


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
    ledger = _ledger_text()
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


def test_lesson_6_gives_the_readme_row_form_that_set_status_matches() -> None:
    # `nx rdr set-status` finds a README row by the RDR's file name on the row; a row written without it is skipped,
    # and the learner had to hand-edit it before the Check could pass. Run the real matcher on the row the lesson gives,
    # against the shipped README template's header.
    from nexus.commands.rdr import _update_readme_status_row  # noqa: PLC0415 - the matcher under test

    text = _lesson("6")
    rows = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("| [002](")]
    assert len(rows) == 1, "lesson 6 must show the 002 row as one fenced line"
    row = rows[0]
    assert "(002-where-greet-reads-its-greeting-from.md)" in row and "| Draft |" in row
    assert "set-status" in text and "by the file name on the row" in text
    assert "updated README index row -> Accepted" in text and "README index row not found" in text
    import tempfile  # noqa: PLC0415

    template, header = _template_readme()
    status_col = header.index("Status")
    with tempfile.TemporaryDirectory() as d:
        readme = Path(d) / "README.md"
        readme.write_text(
            template + "| 001 | Where greet reads its greeting from | draft | Feature | Medium |\n" + row + "\n",
            encoding="utf-8",
        )
        assert _update_readme_status_row(
            readme, "002-where-greet-reads-its-greeting-from.md", "Accepted", frozenset({"draft", "accepted"})
        )
        last = readme.read_text(encoding="utf-8").splitlines()[-1]
        cells = [c.strip() for c in last.strip().strip("|").split("|")]
        assert len(cells) == len(header), last
        assert cells[status_col] == "Accepted" and "| Draft |" not in last, last


def _step(text: str, number: int) -> str:
    """One numbered step of a lesson's Do: from `<n>. ` at the line start to the next numbered step or heading."""
    m = re.search(rf"^{number}\. .*?(?=^\d+\. |^## |\Z)", text, re.MULTILINE | re.DOTALL)
    assert m, number
    return m.group(0)


def test_lesson_6_checks_the_row_before_accept_and_names_the_by_hand_recovery() -> None:
    # set-status writes the file before it looks for the row, so a second flip returns at the already-accepted check
    # and never touches the row: the step must catch a bad row BEFORE the flip, and recover by hand after it.
    step = _step(_lesson("6"), 5)
    check = step.index("README.md")  # the row check reads the index
    assert check < step.index("/conexus:rdr-accept 002"), "the row check comes before the flip"
    assert "run the flip again" not in step
    after = step[step.index("README index row not found") :]
    assert "by hand" in after and "Accepted" in after and "second flip changes nothing" in after
    assert "Status column" in after, "name the cell to write: the one under the header's Status column"


def test_lesson_4_identifies_the_planted_critical_by_content_and_never_fixes_another() -> None:
    text = _lesson("4")
    step = _step(text, 1)
    # by content: the 40 against the 80, the two sections, or the two lines, in any form the critic writes them
    for token in ("40", "80", "Technical Design", "Implementation Plan", "72", "115", "file:line", "range"):
        assert token in step, token
    assert "names lines 72 and 115" not in step  # the old literal match
    # a miss: the planted site is still fixed, labelled, and the critic's Criticals stay open
    assert "not a critic finding" in step and "steps 2 to 6" in step and "open" in step
    # every other Critical is reported, in either case, and this track never fixes it
    assert re.search(r"Report each other Critical[^.]*\.", step)
    assert "later round" not in text and "never fixes it" in step and "cleanup removes it" in step
    assert "fix-every-Critical" in step or "every Critical" in step  # the stated departure from rdr-fix's rule
    assert "the finding of lesson 3" not in text  # the intro line names one Critical, not "the finding"
    # the paid Check: the planted site, and nothing outside the Sites of a Critical that was fixed
    paid = text[text.index("Pass on the paid path") :].split("\n\n")[0]
    assert "planted site" in paid and "nothing outside" in paid and "fixed" in paid


def test_lesson_5_warns_before_the_second_opt_in_when_lesson_4_left_a_critical_open() -> None:
    text = _lesson("5")
    opt = text[text.index("opt-in first") : text.index("Both paths start the same way")]
    assert "lesson 4 reported" in opt and "Critical" in opt
    assert "will likely block" in opt and "recommend declining" in opt
    assert opt.index("will likely block") < opt.index("Second")  # said before the second opt-in is asked
    assert "does not clear that Critical" in text  # on the free path the fixture's PASSED clears nothing


def test_lesson_5_regate_shows_every_question_and_never_answers_one() -> None:
    text = _lesson("5")
    regate = text[text.index("**The re-gate, paid.**") : text.index("**Round 2 on the fixture")]
    assert "shown to the learner as the skill asked it" in regate and "learner's own answer" in regate
    assert "never answer one in the skill's arguments" in regate
    assert "assumption" in regate and "again in round 2" in regate and "free" in regate
    assert "Decline the optional T3 copy" not in text
    assert "writes no T3" in regate or "write no T3" in regate


def test_lesson_5_regate_assumption_no_falls_to_the_fixture_round_2_not_lesson_3s_round_1() -> None:
    text = _lesson("5")
    regate = text[text.index("**The re-gate, paid.**") : text.index("**Round 2 on the fixture, free.**")]
    no = regate[regate.index("A learner's no") :]
    assert "nothing written" in no and "no `created:` line" in no
    assert '"Round 2 on the fixture, free"' in no  # round 2 falls to the fixture, not to a second round 1
    assert "the lesson 3 rule applies" not in text

def test_lesson_3_t3_copy_is_a_skipped_step_and_the_assumption_no_and_yes_are_exact() -> None:
    three, track = _lesson("3"), _track()
    paid = _step(three, 3).split("Paid path.")[1] if "Paid path." in three else three
    assert "show that question too" not in three
    assert "not a question" in paid and "skips" in paid and "writes no T3" in paid
    assert "If the learner asks for it" in paid
    # the track says the same thing in the same terms
    assert "not a question" in track and "skip" in track[track.index("- T3:") : track.index("- Beads:")]
    assert "decline the gate skill's optional T3 copy" not in track
    # a learner no: the gate stopped at Layer 2, nothing was written, the free path from step 3
    assert "stops the gate at Layer 2" in paid and "write no `created:` line" in paid and "free path from step 3" in paid
    assert "only titles that exist" in three[three.index("retry") :]
    # a learner yes: the model never writes acknowledged: true; the skill's own step does, after the yes
    assert "never write `acknowledged: true`" in paid and "the skill's own step writes it" in paid
def test_lesson_3_shows_every_gate_question_to_the_learner_and_waits_for_the_answer() -> None:
    text = _lesson("3")
    assert "Every question the gate asks the learner is shown to the learner as the skill asked it" in text
    assert "you wait for the learner's own answer" in text
    assert "you never answer one in the skill's arguments" in text and "acknowledged: true" in text
    assert "When it asks whether to proceed with the unverified assumption, say yes" not in text  # the model said it for them


# nexus-c3y18.15.13: findings F4 to F9 of the clean-account and release runs.


def test_f4_the_note_keeps_one_session_line_and_a_restart_replaces_it() -> None:
    # the restart is a new session; the skill's "add session: only if absent" appended a second line each time.
    track, one_b = _track(), _lesson("1b")
    assert "holds one `session:` line" in track
    assert "replaces that line with this session's id" in track and "does not add a second one" in track
    assert "the track writes neither" in track  # why nothing reads an older id under rdr
    assert "replacing the line lesson 1a wrote" in one_b and "no second one" in one_b


def test_f5_created_line_comes_before_the_record_and_register_and_index_row_are_left_to_rdr_create() -> None:
    one_b = _lesson("1b")
    step = _step(one_b, 3)
    assert "before the skill's step that writes the T2 record `001`" in step and "not after it" in step
    assert "REGISTER.md" in step and "index row for 001" in step
    assert "do not copy `REGISTER.md` or add the row yourself" in step
    assert "committed in step 5" in step
    assert "REGISTER.md" in _section(one_b, "Check")  # the listing the Check expects holds the copied register
    # lesson 6 expects 001's row to carry no file link, which is what rdr-create writes
    assert "001's row does not carry one" in _lesson("6")


def test_f6_lesson_2_adds_the_findings_one_at_a_time() -> None:
    text = _lesson("2")
    assert "one at a time" in text
    assert "the second after the first is stored" in text
    assert "never both `research_add` calls in one message" in text
    assert "same title" in text  # the reason: a second build made first proposes the first one's title


def test_f7_lesson_7_says_which_cleanup_steps_ask_for_a_yes() -> None:
    step = _step(_lesson("7"), 4)
    assert "Cleanup needs no yes from the learner" in step
    assert "T2 deletes and the directory removal" in step and "only a `collection` delete asks one" in step
    assert "never makes" in step and "Do not ask before it runs" in step


@pytest.mark.parametrize("lesson_id", _IDS)
def test_f8_every_sandbox_commit_says_to_use_the_message_with_no_trailer(lesson_id: str) -> None:
    text = _lesson(lesson_id)
    if "commit -m" in text:
        assert "exactly as given, with no trailer" in text and "Co-Authored-By" in text, lesson_id


def test_f8_the_track_bounds_say_the_same() -> None:
    track = _track()
    assert "exactly as given, with no trailer" in track and "Co-Authored-By" in track


def test_f8_the_commit_lessons_are_the_four_the_pin_expects() -> None:
    # non-vacuity for the loop above: it must examine the lessons that commit
    assert [i for i in _IDS if "commit -m" in _lesson(i)] == ["1b", "3", "4", "6"]


def test_f9_lesson_1a_checks_the_storage_service_and_starts_it_before_the_first_write() -> None:
    text = _lesson("1a")
    step = _step(text, 1)
    assert "nx daemon service status" in step and "nx daemon service start" in step
    assert "no live lease" in step and "still down" in step
    assert text.index("nx daemon service start") < text.index("sandbox_dir:")  # before the note's first lines
    assert text.index("nx daemon service start") < text.index("secrets.token_hex")  # before anything is made
