# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial/rdr
# class: U
"""RDR-263 drift test, step 4: the scan of every command, option and tool the track names (the RDR-262 extractors and
Click tree walk, imported from tests/test_tutorial_lessons.py).

* commands, options and tools named in TRACK.md and the eight lessons resolve in the walked tree and the server's tool list;
* placement: ``lessons/`` holds no rdr lesson file and ``rdr/`` sits beside it;
* planted failures fail the scan with an exact ``(kind, message)``; floors: each scan asserts the exact set of files it
  read and a minimum count.

Shared helpers: tests/_rdr_tutorial_common.py.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._rdr_tutorial_common import _RDR_DIR, _TUTORIAL, _lesson, _lesson_names
from tests.test_tutorial_lessons import (
    _TOOL_PREFIX,
    _command_paths,
    _option_pairs,
    _tool_names,
    extract_commands,
    extract_options,
    extract_tools,
    scan,
)

pytestmark = pytest.mark.lint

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
