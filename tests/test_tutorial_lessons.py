# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial
# class: U
"""RDR-262 drift test: the tutorial skill names only commands, options and tools that exist, and each lesson has its shape.

Product checks only, each guarding something a learner hits:

* shape: SKILL.md and the eight lesson files exist, and the ``.md`` files on disk in the lessons directory are exactly
  those eight; each lesson has ``# Lesson <n>: <title>`` and then ``## Do``, ``## Check``, ``## Why``, ``## Undo``,
  ``## Deeper`` in that order, each with a body. The eight names are hardcoded: a glob would pass when a file is missing;
* commands: every ``nx <group> <command>`` in a code span or fenced block (indented or not) of SKILL.md or a lesson
  resolves in the Click tree of ``nexus.cli.main``, walked the way tests/test_cli_reference_coverage.py walks it;
* options: every ``--option`` written on the same fenced line or code span as an ``nx`` command, or in a later code span
  of the same paragraph that starts with ``--``, is an option of that command in the walked tree. A flag in prose outside
  a code span is not read;
* tools: every ``mcp__plugin_conexus_nexus__<tool>`` and ``mcp__plugin_conexus_nexus-catalog__<tool>`` resolves, whole and
  case-exact, in that server's ``list_tools()``, read the way tests/test_conexus_readme_counts.py reads it. Tool parameter
  names (``lease_s``, ``keys_pattern`` and the like) are not checked: a lesson that renames one still passes;
* planted failures: a bad command and a bad tool each fail ``scan`` with an exact ``(kind, message)`` that names the file
  and the name, in a span and in each fence shape;
* team lessons: the shape rule SKILL.md tells the model to apply to a ``.nexus/tutorial/`` lesson, run over a directory.

Each scan asserts the file set it read and a non-vacuity floor (the measured minimum less a margin), and prints its counts
(shown by ``-s``) and puts them in its assertion message. The paste prompt has one copy, on the getting-started page, and
the README links to it, so nothing here pins its text. No link scan and no size check (the context budget reports size);
no class-A wiring.
"""
from __future__ import annotations

import asyncio
import importlib
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from nexus.cli import main
from tests.test_cli_reference_coverage import walk

#: Roots this file reads that scripts/meta_tests.py's trace cannot see: a python -c taken from lesson 8, run on a
#: temporary directory (the lesson files are its subject), and the MCP tool and CLI modules it loads by import
#: (importlib.import_module of nexus.mcp.*, the click tree), which the trace leaves out.
META_SCANS = ("conexus/skills/tutorial/lessons", "src/nexus")

pytestmark = pytest.mark.lint

_REPO = Path(__file__).resolve().parents[1]
_SKILL_DIR = _REPO / "conexus" / "skills" / "tutorial"
_SKILL = _SKILL_DIR / "SKILL.md"
_LESSON_DIR = _SKILL_DIR / "lessons"

LESSONS = (
    "01-setup-and-tiers.md",
    "02-memory-in-practice.md",
    "03-agents-and-a-shared-brief.md",
    "04-a-second-session-and-mail.md",
    "05-the-board-and-asks.md",
    "06-guardrails.md",
    "07-review-discipline.md",
    "08-team-lessons.md",
)

HEADINGS = ("Do", "Check", "Why", "Undo", "Deeper")
_TOOL_PREFIX = "mcp__plugin_conexus_nexus__"
_CATALOG_PREFIX = "mcp__plugin_conexus_nexus-catalog__"

#: Non-vacuity floors: the measured minimum of each count, less a margin (measured at the commit that set them).
_MIN_WALKED_PATHS = 200  # measured 322
_MIN_COMMAND_MENTIONS = 50  # measured 64 across SKILL.md and the eight lessons
_MIN_OPTION_MENTIONS = 25  # measured 36
_MIN_REGISTERED_TOOLS = 10  # measured 62
_MIN_TOOL_MENTIONS = 25  # measured 29

_OPEN = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_SPAN = re.compile(r"`([^`\n]+)`")
_NX = re.compile(r"(?<![\w/.\-])nx((?: [a-z][a-z0-9-]*)*)(?![\w\-])")
_OPTION = re.compile(r"(?<![\w\-])(--[a-z][a-z0-9-]*)")
#: The whole token after a server prefix, compared exactly: `Scratch`, `scratch-delete` and `scratch.delete` are not `scratch`.
_TOOL = re.compile(r"(mcp__plugin_conexus_nexus(?:-catalog)?__)([A-Za-z0-9_.\-]+)", re.IGNORECASE)
_FENCE_MARK = "<code block>"


# -- the two trees ---------------------------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _command_paths() -> frozenset[str]:
    return frozenset(walk(main)[0])


@lru_cache(maxsize=1)
def _option_pairs() -> frozenset[tuple[str, str]]:
    return frozenset(walk(main)[1])


@lru_cache(maxsize=1)
def _server_tools(module: str, prefix: str) -> frozenset[str]:
    server = importlib.import_module(module)
    return frozenset(prefix + t.name for t in asyncio.run(server.mcp.list_tools()))


def _tool_names() -> frozenset[str]:
    """Fully qualified names of the nexus server's tools and the nexus-catalog server's tools."""
    return _server_tools("nexus.mcp.core", _TOOL_PREFIX) | _server_tools("nexus.mcp.catalog", _CATALOG_PREFIX)


# -- extraction and resolution ---------------------------------------------------------------------------------------


def split_fences(text: str) -> tuple[list[str], str]:
    """The fenced blocks of *text* (indent stripped), and the text outside them.

    A fence may be indented (under a list item). It closes on a line of the same character, at least as long as the
    opener, with nothing after it; an unclosed fence runs to the end of the text. A backtick opener whose line holds
    another backtick is an inline span, not a fence. Each fenced block leaves one ``<code block>`` line in the outside
    text, so a section holding only a block is not empty."""
    lines, chunks, outside, i = text.split("\n"), [], [], 0
    while i < len(lines):
        m = _OPEN.match(lines[i])
        if not m or (m.group(2)[0] == "`" and "`" in m.group(3)):
            outside.append(lines[i])
            i += 1
            continue
        indent, fence = m.group(1), m.group(2)
        close = re.compile(rf"^[ \t]*{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        body, i = [], i + 1
        while i < len(lines) and not close.match(lines[i]):
            body.append(lines[i][len(indent):] if lines[i].startswith(indent) else lines[i].lstrip())
            i += 1
        i += 1
        chunks.append("\n".join(body))
        outside.append(_FENCE_MARK)
    return chunks, "\n".join(outside)


def extract_commands(text: str) -> list[str]:
    """The ``nx <words>`` runs in code spans and fenced blocks, as space-joined text (``"nx memory delete"``).

    A run stops at the first token that is not a plain lowercase word, so options and ``<placeholders>`` are not part of it.
    A bare ``nx`` (the program, as in "if `nx` is missing") names no command and is not a run."""
    fenced, outside = split_fences(text)
    spans = _SPAN.findall(outside)
    return [f"nx{m.group(1)}" for chunk in fenced + spans for m in _NX.finditer(chunk) if m.group(1)]


def extract_tools(text: str) -> list[str]:
    """Each ``mcp__plugin_conexus_nexus[-catalog]__<token>`` as written, the token taken whole (a trailing ``.`` or ``-`` dropped; a trailing ``_`` is part of the name and fails)."""
    return [m.group(1) + m.group(2).rstrip(".-") for m in _TOOL.finditer(text)]


def _leaf(command: str) -> str | None:
    """The deepest walked path the words of *command* reach, or None when it reaches a group or nothing."""
    paths = _command_paths()
    path = "nx"
    for w in command.split()[1:]:
        if f"{path} {w}" not in paths:
            break
        path = f"{path} {w}"
    if path == "nx" or any(p.startswith(path + " ") for p in paths):
        return None
    return path


def extract_options(text: str) -> list[tuple[str, str]]:
    """Each ``(leaf command path, --option)`` the text writes: on the same fenced line or code span as an ``nx`` run, or in a
    later code span of the same paragraph that starts with ``--`` (as in "run `nx ask answer` with `--expect <v>`").
    A command that does not resolve to a leaf has no options to check here; the command scan flags it."""
    fenced, outside = split_fences(text)
    pairs: list[tuple[str, str]] = []
    for chunk in fenced:
        for line in chunk.split("\n"):
            run = _NX.search(line)
            leaf = _leaf(f"nx{run.group(1)}") if run and run.group(1) else None
            if leaf:
                pairs += [(leaf, o) for o in _OPTION.findall(line)]
    for paragraph in outside.split("\n\n"):
        leaf = None
        for span in _SPAN.findall(paragraph):
            run = _NX.search(span)
            if run and run.group(1):
                leaf = _leaf(f"nx{run.group(1)}")
            elif not span.lstrip().startswith("--"):
                continue
            if leaf:
                pairs += [(leaf, o) for o in _OPTION.findall(span)]
    return pairs


def resolves(command: str) -> bool:
    """True when the words descend the walked tree to a path and then either run out or stop at a leaf command.

    ``nx doctor followed by prose`` passes (``nx doctor`` is a leaf, the rest is prose); ``nx memory remove`` fails
    (``nx memory`` is a group, and ``remove`` is not one of its commands)."""
    paths = _command_paths()
    words = command.split()[1:]
    path, used = "nx", 0
    for w in words:
        if f"{path} {w}" not in paths:
            break
        path, used = f"{path} {w}", used + 1
    if used == len(words):
        return used > 0
    return not any(p.startswith(path + " ") for p in paths)


def scan(path: str, text: str) -> list[tuple[str, str]]:
    """One ``(kind, message)`` per command, option or tool *text* names that does not exist; kind is ``command``,
    ``option`` or ``tool`` and the message names *path* and the bad name."""
    problems = [("command", f"{path}: unknown command `{c}`") for c in extract_commands(text) if not resolves(c)]
    problems += [
        ("option", f"{path}: unknown option `{o}` for `{leaf}`") for leaf, o in extract_options(text) if (leaf, o) not in _option_pairs()
    ]
    tools = _tool_names()
    problems += [("tool", f"{path}: unknown tool `{t}`") for t in extract_tools(text) if t not in tools]
    return problems


# -- shape -----------------------------------------------------------------------------------------------------------


def shape_problem(text: str, number: int | None = None, require_body: bool = False) -> str | None:
    """None when the lesson has its title and the five headings in order; else the first problem, as ``missing Check``.

    With *require_body*, a heading with nothing under it before the next heading is a problem (``empty Check``)."""
    body = split_fences(text)[1]
    title = re.search(r"^# Lesson (\d+): \S", body, re.MULTILINE)
    if not title:
        return "missing title"
    if number is not None and int(title.group(1)) != number:
        return f"title says lesson {title.group(1)}, file is lesson {number}"
    found = re.findall(r"^## (\S+)\s*$", body, re.MULTILINE)
    for h in HEADINGS:
        if h not in found:
            return f"missing {h}"
    order = [h for h in found if h in HEADINGS]
    if order != list(HEADINGS):
        return f"out of order: {' '.join(order)}"
    if require_body:
        for h in HEADINGS:
            section = re.search(rf"^## {h}\s*$(.*?)(?=^#{{1,2}} |\Z)", body, re.MULTILINE | re.DOTALL)
            if section is None or not section.group(1).strip():
                return f"empty {h}"
    return None


def team_lessons(directory: Path) -> dict[str, str]:
    """The rule SKILL.md tells the model to apply to a ``.nexus/tutorial/`` directory: each ``.md`` file in file-name
    order, mapped to ``ok`` (offered) or ``skipped: <reason>``."""
    statuses: dict[str, str] = {}
    for path in sorted(directory.glob("*.md")):
        problem = shape_problem(path.read_text(encoding="utf-8"))
        statuses[path.name] = "ok" if problem is None else f"skipped: {problem}"
    return statuses


# -- tests -----------------------------------------------------------------------------------------------------------


def _scanned() -> list[Path]:
    return [_SKILL, *sorted(_LESSON_DIR.glob("*.md"))]


def _expected_scanned() -> set[Path]:
    return {_SKILL, *(_LESSON_DIR / n for n in LESSONS)}


def test_the_skill_and_eight_lessons_are_named() -> None:
    assert len(LESSONS) == 8 and len(set(LESSONS)) == 8
    assert _SKILL.is_file(), f"missing {_SKILL.relative_to(_REPO)}"


def test_the_lessons_on_disk_are_exactly_the_eight_named() -> None:
    on_disk = sorted(p.name for p in _LESSON_DIR.glob("*.md"))
    assert on_disk == sorted(LESSONS), f"lessons dir holds {len(on_disk)} .md files, LESSONS names {len(LESSONS)}: {on_disk}"


@pytest.mark.parametrize("name", LESSONS)
def test_lesson_shape(name: str) -> None:
    path = _LESSON_DIR / name
    assert path.is_file(), f"missing {path.relative_to(_REPO)}"
    problem = shape_problem(path.read_text(encoding="utf-8"), int(name[:2]), require_body=True)
    assert problem is None, f"{path.relative_to(_REPO)}: {problem} (checked {len(HEADINGS)} headings)"


def test_the_scan_reads_the_skill_and_the_eight_lessons() -> None:
    scanned = _scanned()
    assert set(scanned) == _expected_scanned() and len(scanned) == 9, (
        f"the scan read {len(scanned)} files: {sorted(p.name for p in scanned)}; expected SKILL.md and the {len(LESSONS)} LESSONS"
    )


@pytest.mark.parametrize("name", [n for n in LESSONS if not n.startswith("08")])
def test_each_lesson_but_the_last_contributes_a_command_or_a_tool(name: str) -> None:
    """Lesson 8 teaches git and file work, so it names no ``nx`` command and no tool; the other seven each name at least one."""
    text = (_LESSON_DIR / name).read_text(encoding="utf-8")
    commands, tools = extract_commands(text), extract_tools(text)
    assert commands or tools, f"{name} names no `nx` command and no `{_TOOL_PREFIX}` tool: the scans read nothing from it"


def test_every_command_a_lesson_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    commands = [c for t in texts.values() for c in extract_commands(t)]
    walked = len(_command_paths())
    print(f"commands: {len(files)} files scanned, {len(commands)} command mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(commands))} distinct, {walked} walked paths")
    assert walked >= _MIN_WALKED_PATHS, f"the Click walk found {walked} paths, floor {_MIN_WALKED_PATHS}"
    assert len(commands) >= _MIN_COMMAND_MENTIONS, (
        f"{len(commands)} `nx` command mentions in {len(files)} files, floor {_MIN_COMMAND_MENTIONS}: the scan is vacuous"
    )
    bad = [m for p, t in texts.items() for kind, m in scan(str(p.relative_to(_REPO)), t) if kind == "command"]
    assert not bad, f"{len(commands)} mentions examined, {len(bad)} unknown:\n" + "\n".join(bad)


def test_every_option_a_lesson_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    options = [pair for t in texts.values() for pair in extract_options(t)]
    pairs = len(_option_pairs())
    print(f"options: {len(files)} files scanned, {len(options)} option mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(options))} distinct, {pairs} walked options")
    assert pairs >= _MIN_WALKED_PATHS, f"the Click walk found {pairs} options, floor {_MIN_WALKED_PATHS}"
    assert len(options) >= _MIN_OPTION_MENTIONS, (
        f"{len(options)} option mentions in {len(files)} files, floor {_MIN_OPTION_MENTIONS}: the scan is vacuous"
    )
    bad = [m for p, t in texts.items() for kind, m in scan(str(p.relative_to(_REPO)), t) if kind == "option"]
    assert not bad, f"{len(options)} mentions examined, {len(bad)} unknown:\n" + "\n".join(bad)


def test_every_tool_a_lesson_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    tools = [t for x in texts.values() for t in extract_tools(x)]
    registered = len(_tool_names())
    print(f"tools: {len(files)} files scanned, {len(tools)} tool mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(tools))} distinct, {registered} registered tools")
    assert registered >= _MIN_REGISTERED_TOOLS, f"list_tools() found {registered} tools, floor {_MIN_REGISTERED_TOOLS}"
    assert len(tools) >= _MIN_TOOL_MENTIONS, (
        f"{len(tools)} `{_TOOL_PREFIX}<tool>` mentions in {len(files)} files, floor {_MIN_TOOL_MENTIONS}: the scan is vacuous"
    )
    bad = [m for p, t in texts.items() for kind, m in scan(str(p.relative_to(_REPO)), t) if kind == "tool"]
    assert not bad, f"{len(tools)} mentions examined, {len(bad)} unknown:\n" + "\n".join(bad)


def test_planted_bad_command_and_tool_fail_the_scan() -> None:
    planted = (
        "# Lesson 9: planted\n\n"
        "Run `nx memory remove --project p` to clean up, then call "
        f"`{_TOOL_PREFIX}no_such_tool`. `nx memory delete --project p` and `{_TOOL_PREFIX}scratch` are real.\n"
    )
    assert scan("lessons/09-planted.md", planted) == [
        ("command", "lessons/09-planted.md: unknown command `nx memory remove`"),
        ("tool", f"lessons/09-planted.md: unknown tool `{_TOOL_PREFIX}no_such_tool`"),
    ]
    assert scan("x.md", "`nx memory delete --project p` then `nx doctor` passes; `nx identity show`") == []
    assert scan("x.md", "```\nnx memry get\n```") == [("command", "x.md: unknown command `nx memry get`")]


def test_a_planted_bad_option_fails_the_scan() -> None:
    bad = [("option", "x.md: unknown option `--projet` for `nx memory delete`")]
    assert scan("x.md", "`nx memory delete --projet p --yes`") == bad
    assert scan("x.md", "```text\nnx memory delete --projet p --yes\n```") == bad
    # An option in a later span of the same paragraph belongs to the last command named before it.
    assert scan("x.md", "Run `nx memory delete` with `--projet p`.") == bad
    assert scan("x.md", "Run `nx memory delete` with `--project p` and `--yes`.") == []
    # A new paragraph ends that attachment, and a span that is not an option does not carry one.
    assert scan("x.md", "Run `nx memory delete`.\n\nThen `--projet p`.") == []
    assert scan("x.md", "Run `git commit --allow-empty`.") == []


def test_a_real_option_of_another_command_fails_the_scan() -> None:
    """``--expect`` is a real option, of ``nx ask answer``; on ``nx memory get`` it is unknown. Checking an option against
    any command in the tree (``o in {x for _, x in _option_pairs()}``) passes both of these, so this fails under that change."""
    bad = [("option", "x.md: unknown option `--expect` for `nx memory get`")]
    assert ("nx ask answer", "--expect") in _option_pairs()
    assert scan("x.md", "`nx memory get --expect v`") == bad
    assert scan("x.md", "```text\nnx memory get --expect v\n```") == bad


#: The five fence shapes; ``{body}`` is the line the fence holds.
_FENCE_SHAPES = [
    pytest.param("1. Do:\n\n   ```text\n   {body}\n   ```\n", id="indented-under-list-item"),
    pytest.param("- step\n\n    ~~~\n    {body}\n    ~~~\n", id="indented-tilde"),
    pytest.param("````text\n```\n{body}\n````\n", id="longer-opener-holds-a-shorter-fence-line"),
    pytest.param("```\n~~~\n{body}\n```\n", id="other-fence-character-does-not-close"),
    pytest.param("```text\n{body}\n", id="unclosed-fence-runs-to-the-end"),
]


@pytest.mark.parametrize("shape", _FENCE_SHAPES)
def test_planted_bad_command_in_a_fence_fails_the_scan(shape: str) -> None:
    assert scan("x.md", shape.format(body="nx memory remove --project p")) == [("command", "x.md: unknown command `nx memory remove`")]


@pytest.mark.parametrize("shape", _FENCE_SHAPES)
def test_planted_bad_tool_in_a_fence_fails_the_scan(shape: str) -> None:
    bad_tool = f"{_TOOL_PREFIX}no_such_tool"
    assert scan("x.md", shape.format(body=bad_tool)) == [("tool", f"x.md: unknown tool `{bad_tool}`")]


@pytest.mark.parametrize("shape", _FENCE_SHAPES)
def test_planted_bad_option_in_a_fence_fails_the_scan(shape: str) -> None:
    assert scan("x.md", shape.format(body="nx memory delete --projet p")) == [
        ("option", "x.md: unknown option `--projet` for `nx memory delete`")
    ]


def test_a_fence_closes_and_text_after_it_is_scanned_again() -> None:
    text = "   ```text\n   nx doctor\n   ```\n\nThen `nx memory remove` fails.\n"
    assert scan("x.md", text) == [("command", "x.md: unknown command `nx memory remove`")]
    # Prose after a closed fence is outside it: a bare command there is prose, not a command to resolve. A fence that
    # never closed would swallow the prose and scan it as fenced text, which flags the bad command.
    assert scan("x.md", "```text\nnx doctor\n```\nrun nx memory remove in prose") == []
    assert extract_commands("```text\nnx doctor\n```\nrun nx memory remove in prose") == ["nx doctor"]
    # Three backticks and more text on one line are an inline span, not a fence: its command is scanned. Read as an unclosed
    # fence it would run to the end and hide the bad command.
    assert scan("x.md", "```nx memory remove``` and `nx doctor`") == [("command", "x.md: unknown command `nx memory remove`")]


@pytest.mark.parametrize("name", ["Scratch", "scratch-delete", "scratch.delete", "SCRATCH", "scratchx", "scratch_"])
def test_a_tool_name_is_taken_whole_and_compared_exactly(name: str) -> None:
    assert scan("x.md", f"`{_TOOL_PREFIX}{name}`") == [("tool", f"x.md: unknown tool `{_TOOL_PREFIX}{name}`")]
    assert scan("x.md", f"call {_TOOL_PREFIX}scratch.") == []


def test_the_catalog_server_prefix_is_checked_against_its_own_tool_list() -> None:
    assert scan("x.md", f"`{_CATALOG_PREFIX}link`") == []
    assert scan("x.md", f"`{_CATALOG_PREFIX}nonexist`") == [("tool", f"x.md: unknown tool `{_CATALOG_PREFIX}nonexist`")]
    assert scan("x.md", f"`{_TOOL_PREFIX}link`") == [("tool", f"x.md: unknown tool `{_TOOL_PREFIX}link`")]


_TEAM_GOOD = "# Lesson 1: Ours\n\n## Do\n\nx\n\n## Check\n\nx\n\n## Why\n\nx\n\n## Undo\n\nx\n\n## Deeper\n\nx\n"


_TEAM_CASES = [
        pytest.param(_TEAM_GOOD, "ok", id="good"),
        pytest.param(_TEAM_GOOD.replace("## Check\n\nx\n\n", ""), "skipped: missing Check", id="missing-check"),
        pytest.param(_TEAM_GOOD.replace("## Undo\n\nx\n\n", ""), "skipped: missing Undo", id="missing-undo-not-check"),
        pytest.param(_TEAM_GOOD.replace("# Lesson 1: Ours\n\n", ""), "skipped: missing title", id="missing-title"),
        pytest.param(
            _TEAM_GOOD.replace("## Check\n\nx\n\n## Why\n\nx\n\n", "## Why\n\nx\n\n## Check\n\nx\n\n"),
            "skipped: out of order: Do Why Check Undo Deeper",
            id="out-of-order",
        ),
        pytest.param(
            _TEAM_GOOD.replace("## Check\n\nx\n\n", "## Do\n\nx\n\n## Check\n\nx\n\n"),
            "skipped: out of order: Do Do Check Why Undo Deeper",
            id="duplicate-heading",
        ),
        pytest.param(_TEAM_GOOD.replace("## Undo\n\nx\n\n", "```\n## Undo\n```\n\n"), "skipped: missing Undo", id="heading-only-in-a-fence"),
]


@pytest.mark.parametrize(("text", "status"), _TEAM_CASES)
def test_team_lesson_fixture(tmp_path: Path, text: str, status: str) -> None:
    team = tmp_path / ".nexus" / "tutorial"
    team.mkdir(parents=True)
    (team / "01-ours.md").write_text(text, encoding="utf-8")
    assert team_lessons(team) == {"01-ours.md": status}


def test_a_team_lesson_directory_lists_the_good_file_and_skips_the_one_missing_a_check(tmp_path: Path) -> None:
    team = tmp_path / ".nexus" / "tutorial"
    team.mkdir(parents=True)
    (team / "02-no-check.md").write_text(_TEAM_GOOD.replace("## Check\n\nx\n\n", ""), encoding="utf-8")
    (team / "01-good.md").write_text(_TEAM_GOOD, encoding="utf-8")
    (team / "notes.txt").write_text("not a lesson", encoding="utf-8")
    statuses = team_lessons(team)
    assert list(statuses.items()) == [("01-good.md", "ok"), ("02-no-check.md", "skipped: missing Check")], f"read {len(statuses)} files"


def test_a_lesson_whose_title_number_is_not_its_file_number_fails_its_shape() -> None:
    assert shape_problem(_TEAM_GOOD, 1) is None
    assert shape_problem(_TEAM_GOOD.replace("Lesson 1", "Lesson 2"), 1) == "title says lesson 2, file is lesson 1"


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        pytest.param(_TEAM_GOOD, None, id="good"),
        pytest.param(_TEAM_GOOD.replace("## Check\n\nx\n\n", "## Check\n\n"), "empty Check", id="empty-section"),
        pytest.param(_TEAM_GOOD.replace("## Deeper\n\nx\n", "## Deeper\n"), "empty Deeper", id="empty-last-section"),
        pytest.param(_TEAM_GOOD.replace("## Undo\n\nx\n\n", "## Undo\n\n```text\nx\n```\n\n"), None, id="a-section-of-only-a-fence-is-not-empty"),
    ],
)
def test_a_bundled_lesson_with_an_empty_section_fails_its_shape(text: str, problem: str | None) -> None:
    assert shape_problem(text, 1, require_body=True) == problem
    # The team-lesson rule in SKILL.md names no empty-section skip, so it does not apply one.
    assert shape_problem(text) is None


def test_the_skill_states_the_team_lesson_rule_the_helper_applies() -> None:
    """The skill's Team Lessons section names each skip the helper makes, the directory it reads, and the Undo rule."""
    text = _SKILL.read_text(encoding="utf-8")
    section = text.split("## Team Lessons", 1)[1].split("\n## ", 1)[0]
    for phrase in (
        "unless a lesson names another directory",
        "which directory was read",
        "# Lesson <n>: <title>",
        "skipped: missing title",
        "skipped: missing, naming the heading",
        "skipped: out of order",
        "appears twice",
        "inside a code fence",
        "Undo and run it only after the learner says yes",
    ):
        assert phrase in section, f"SKILL.md Team Lessons does not say: {phrase!r}"


def _step_b(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("(b) "))


#: The guards on the one start step (b) may make, in the order the text must give them, then the start itself and what follows it.
_STEP_B_GUARDS: tuple[str, ...] = (
    "`T3 mode: local`",  # the local discriminator doctor prints (health.py; cloud prints `T3 mode: cloud`)
    "counts as managed cloud, as in (c), so no start",  # an unreadable mode means no start, as step (c) reads it
    "so no start), there is at least one ✗ row, and every ✗ row is a service-down row",  # both conditions, joined by and; a ⚠ row, or any other failing row, is not enough
    "Vector service not reachable",
    "Storage service health unreachable",
    "only because of that",  # Schema migrations / RLS count only when the service is down
    "⚠ rows do not count",
)
_STEP_B_AFTER: tuple[str, ...] = (
    "keeps running",  # the learner is told the tutorial started their service
    "`nx daemon service start` once",
    "`cleanup` and `reset` start it too",
    "`nx doctor` again",
    "the second result is final",
    "show its error output",
    "`/conexus:setup` when the box was never set up",
    "On exit 1 or 2 in any other case, or if ✗ rows remain after the second run, show those rows and stop",
    "`cleanup` and `reset`, warn and go on",
)


def _step_b_problems(step_b: str) -> list[str]:
    """What the pinned wording of step (b) lacks; the guards must all come before the start command."""
    problems = [f"missing {p!r}" for p in (*_STEP_B_GUARDS, *_STEP_B_AFTER) if p not in step_b]
    start = step_b.find("`nx daemon service start`")
    if start == -1:
        return problems
    problems += [f"{g!r} does not come before the start" for g in _STEP_B_GUARDS if g in step_b and step_b.index(g) > start]
    return problems


def test_loop_step_b_starts_a_stopped_service_and_reruns_doctor_before_stopping() -> None:
    """A local install whose service is merely stopped makes `nx doctor` exit 2; step (b) starts it once and re-checks
    instead of dead-ending before lesson 1 (or the RDR track's 1a) can teach the start (nexus-c3y18, finding F9)."""
    step_b = _step_b(_SKILL.read_text(encoding="utf-8"))
    assert _step_b_problems(step_b) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("every ✗ row", "any ✗ row", id="any-row"),
        pytest.param("and every ✗ row", "or every ✗ row", id="and-becomes-or"),
        pytest.param("there is at least one ✗ row, ", "", id="vacuous-every"),
        pytest.param("Vector service not reachable, ", "", id="vector-row-dropped"),
        pytest.param("Storage service health unreachable, ", "", id="storage-row-dropped"),
        pytest.param("On exit 1 or 2 in any other case", "In any other case", id="stop-unscoped"),
        pytest.param("`T3 mode: local`", "a local install", id="no-local-discriminator"),
        pytest.param(", so no start", "", id="unreadable-mode-silent"),
        pytest.param("counts as managed cloud", "is left to chance", id="unreadable-mode-rule-dropped"),
        pytest.param("only because of that", "because of that", id="only-dropped"),
        pytest.param(" (⚠ rows do not count)", "", id="warn-rows-counted"),
        pytest.param("On exit 1 or 2, ", "On exit 1 or 2, run `nx daemon service start` once; ", id="start-before-condition"),
        pytest.param("service start` once", "service start`", id="once-dropped"),
        pytest.param("keeps running", "stays", id="no-notice"),
        pytest.param("show its error output", "show doctor's rows", id="start-error-hidden"),
        pytest.param("`/conexus:setup` when the box was never set up", "the docs", id="no-setup-offer"),
        pytest.param("or if ✗ rows remain after the second run, ", "", id="second-run-stop-dropped"),
        pytest.param("`cleanup` and `reset` start it too", "`cleanup` does not", id="cleanup-start-unsaid"),
    ],
)
def test_loop_step_b_pins_fail_on_a_weakened_copy(old: str, new: str) -> None:
    """Each guard in step (b) is pinned: a copy of the text with it weakened must fail the pin, not pass it."""
    step_b = _step_b(_SKILL.read_text(encoding="utf-8"))
    assert old in step_b, f"the weakening targets text step (b) no longer has: {old!r}"
    assert _step_b_problems(step_b.replace(old, new, 1)) != []


def _lesson_eight_listing_code() -> str:
    """The python source of the one command lesson 8 tells the learner to run, taken from the lesson's fenced blocks."""
    text = (_LESSON_DIR / "08-team-lessons.md").read_text(encoding="utf-8")
    blocks = [b for b in split_fences(text)[0] if b.startswith("python3 -c '") and "glob.glob" in b]
    assert len(blocks) == 1, f"{len(blocks)} listing commands in lesson 8, want 1"
    code = blocks[0][len("python3 -c '"): blocks[0].rindex("' ")]
    assert "'" not in code, "the listing code holds a single quote, which would end the shell string"
    return code


def _run_listing(directory: Path) -> list[str]:
    done = subprocess.run([sys.executable, "-c", _lesson_eight_listing_code(), str(directory)], capture_output=True, text=True, check=True)
    return done.stdout.splitlines()


@pytest.mark.parametrize(("text", "status"), _TEAM_CASES)
def test_lesson_eight_listing_command_matches_the_helper_on_each_fixture(tmp_path: Path, text: str, status: str) -> None:
    team = tmp_path / ".nexus" / "tutorial"
    team.mkdir(parents=True)
    (team / "01-ours.md").write_text(text, encoding="utf-8")
    assert team_lessons(team) == {"01-ours.md": status}
    assert _run_listing(team) == [f"from {team}:", f"01-ours.md: {status}"]


def test_lesson_eight_listing_command_lists_every_file_in_name_order_like_the_helper(tmp_path: Path) -> None:
    team = tmp_path / ".nexus" / "tutorial"
    team.mkdir(parents=True)
    for i, case in enumerate(_TEAM_CASES):
        (team / f"{i:02d}-case.md").write_text(case.values[0], encoding="utf-8")
    (team / "notes.txt").write_text("not a lesson", encoding="utf-8")
    want = [f"{name}: {status}" for name, status in team_lessons(team).items()]
    assert len(want) == len(_TEAM_CASES), f"listed {len(want)} files"
    assert _run_listing(team) == [f"from {team}:", *want]


def test_lesson_eight_listing_command_gives_the_lessons_own_two_verdicts(tmp_path: Path) -> None:
    """The example lesson in lesson 8 is listed ok, and the same text without its Check is skipped, as the Check says."""
    text = (_LESSON_DIR / "08-team-lessons.md").read_text(encoding="utf-8")
    examples = [c for c in split_fences(text)[0] if c.startswith("# Lesson 1: Where am I")]
    assert len(examples) == 1, f"{len(examples)} example lessons in lesson 8, want 1"
    half = examples[0].replace("# Lesson 1: Where am I", "# Lesson 2: Half written").replace("## Check\n\nOne branch name is printed, such as `main`.\n\n", "")
    assert half != examples[0].replace("# Lesson 1: Where am I", "# Lesson 2: Half written"), "the Check part was not cut"
    team = tmp_path / "repo" / ".nexus" / "tutorial"
    team.mkdir(parents=True)
    (team / "01-example.md").write_text(examples[0] + "\n", encoding="utf-8")
    (team / "02-half-written.md").write_text(half + "\n", encoding="utf-8")
    assert _run_listing(team) == [f"from {team}:", "01-example.md: ok", "02-half-written.md: skipped: missing Check"]
