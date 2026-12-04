# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial
# class: U
"""RDR-262 drift test: the tutorial skill names only commands and tools that exist, and each lesson has its shape.

Product checks only, each guarding something a learner hits:

* shape: SKILL.md and the eight lesson files exist; each lesson has ``# Lesson <n>: <title>`` and then ``## Do``,
  ``## Check``, ``## Why``, ``## Undo``, ``## Deeper`` in that order. The eight names are hardcoded: a glob would pass
  when a file is missing;
* commands: every ``nx <group> <command>`` in a code span or fenced block (indented or not) of SKILL.md or a lesson
  resolves in the Click tree of ``nexus.cli.main``, walked the way tests/test_cli_reference_coverage.py walks it;
* tools: every ``mcp__plugin_conexus_nexus__<tool>`` and ``mcp__plugin_conexus_nexus-catalog__<tool>`` resolves, whole and
  case-exact, in that server's ``list_tools()``, read the way tests/test_conexus_readme_counts.py reads it;
* planted failures: a bad command and a bad tool each fail ``scan`` with an exact ``(kind, message)`` that names the file
  and the name, in a span and in each fence shape;
* team lessons: the shape rule SKILL.md tells the model to apply to a ``.nexus/tutorial/`` lesson.

Each scan has a non-vacuity floor. The paste prompt has one copy, on the getting-started page, and the README links to
it, so nothing here pins its text. No link scan and no size check (the context budget reports size); no class-A wiring.

Until Step 4c writes lessons 2 to 8, their shape checks are ``xfail(strict=True)`` through ``_NOT_YET``: a lesson that
lands while still listed turns its check into an XPASS failure, which says to remove it from the set. Step 4c empties it.
"""
from __future__ import annotations

import asyncio
import importlib
import re
from functools import lru_cache
from pathlib import Path

import pytest

from nexus.cli import main
from tests.test_cli_reference_coverage import walk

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

#: Lessons not written yet; their shape check is a strict xfail. Step 4c empties this set.
_NOT_YET = {
    "02-memory-in-practice.md",
    "03-agents-and-a-shared-brief.md",
}

HEADINGS = ("Do", "Check", "Why", "Undo", "Deeper")
_TOOL_PREFIX = "mcp__plugin_conexus_nexus__"
_CATALOG_PREFIX = "mcp__plugin_conexus_nexus-catalog__"

_OPEN = re.compile(r"^([ \t]*)(`{3,}|~{3,})(.*)$")
_SPAN = re.compile(r"`([^`\n]+)`")
_NX = re.compile(r"(?<![\w/.\-])nx((?: [a-z][a-z0-9-]*)*)(?![\w\-])")
#: The whole token after a server prefix, compared exactly: `Scratch`, `scratch-delete` and `scratch.delete` are not `scratch`.
_TOOL = re.compile(r"(mcp__plugin_conexus_nexus(?:-catalog)?__)([A-Za-z0-9_.\-]+)", re.IGNORECASE)


# -- the two trees ---------------------------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _command_paths() -> frozenset[str]:
    return frozenset(walk(main)[0])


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
    another backtick is an inline span, not a fence."""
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
    """One ``(kind, message)`` per command or tool *text* names that does not exist; kind is ``command`` or ``tool``
    and the message names *path* and the bad name."""
    problems = [("command", f"{path}: unknown command `{c}`") for c in extract_commands(text) if not resolves(c)]
    tools = _tool_names()
    problems += [("tool", f"{path}: unknown tool `{t}`") for t in extract_tools(text) if t not in tools]
    return problems


# -- shape -----------------------------------------------------------------------------------------------------------


def shape_problem(text: str, number: int | None = None) -> str | None:
    """None when the lesson has its title and the five headings in order; else the first problem, as ``missing Check``."""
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
    return None


def team_lesson_status(path: Path) -> str:
    """The rule SKILL.md tells the model to apply to a ``.nexus/tutorial/`` lesson: run it, or skip it with the reason."""
    problem = shape_problem(path.read_text(encoding="utf-8"))
    return "ok" if problem is None else f"skipped: {problem}"


def _lesson(name: str) -> object:
    marks = [pytest.mark.xfail(strict=True, reason="lesson not written yet (RDR-262 Step 4c)")] if name in _NOT_YET else []
    return pytest.param(name, marks=marks, id=name)


# -- tests -----------------------------------------------------------------------------------------------------------


def test_the_skill_and_eight_lessons_are_named() -> None:
    assert len(LESSONS) == 8 and len(set(LESSONS)) == 8
    assert _SKILL.is_file(), f"missing {_SKILL.relative_to(_REPO)}"
    assert _NOT_YET <= set(LESSONS)


@pytest.mark.parametrize("name", [_lesson(n) for n in LESSONS])
def test_lesson_shape(name: str) -> None:
    path = _LESSON_DIR / name
    assert path.is_file(), f"missing {path.relative_to(_REPO)}"
    problem = shape_problem(path.read_text(encoding="utf-8"), int(name[:2]))
    assert problem is None, f"{path.relative_to(_REPO)}: {problem}"


def _scanned() -> list[Path]:
    return [_SKILL, *sorted(_LESSON_DIR.glob("*.md"))]


def test_every_command_a_lesson_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    commands = [c for t in texts.values() for c in extract_commands(t)]
    assert len(_command_paths()) >= 200, "the Click walk found too little of the tree"
    assert len(commands) >= 1, "no `nx` command found in the tutorial files: the scan is vacuous"
    print(f"commands: {len(files)} files scanned, {len(commands)} command mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(commands))} distinct, {len(_command_paths())} walked paths")
    bad = [m for p, t in texts.items() for kind, m in scan(str(p.relative_to(_REPO)), t) if kind == "command"]
    assert not bad, "\n".join(bad)


def test_every_tool_a_lesson_names_exists() -> None:
    files = _scanned()
    texts = {p: p.read_text(encoding="utf-8") for p in files}
    tools = [t for x in texts.values() for t in extract_tools(x)]
    assert len(_tool_names()) >= 10, "list_tools() found too little of the server"
    assert len(tools) >= 1, f"no `{_TOOL_PREFIX}<tool>` found in the tutorial files: the scan is vacuous"
    print(f"tools: {len(files)} files scanned, {len(tools)} tool mentions examined, "  # noqa: T201 (shown by -s)
          f"{len(set(tools))} distinct, {len(_tool_names())} registered tools")
    bad = [m for p, t in texts.items() for kind, m in scan(str(p.relative_to(_REPO)), t) if kind == "tool"]
    assert not bad, "\n".join(bad)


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


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("1. Do:\n\n   ```text\n   nx memory remove --project p\n   ```\n", id="indented-under-list-item"),
        pytest.param("- step\n\n    ~~~\n    nx memory remove --project p\n    ~~~\n", id="indented-tilde"),
        pytest.param("````text\n```\nnx memory remove --project p\n````\n", id="longer-opener-holds-a-shorter-fence-line"),
        pytest.param("```\n~~~\nnx memory remove --project p\n```\n", id="other-fence-character-does-not-close"),
        pytest.param("```text\nnx memory remove --project p\n", id="unclosed-fence-runs-to-the-end"),
    ],
)
def test_planted_bad_command_in_a_fence_fails_the_scan(text: str) -> None:
    assert scan("x.md", text) == [("command", "x.md: unknown command `nx memory remove`")]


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


@pytest.mark.parametrize(
    ("text", "status"),
    [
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
    ],
)
def test_team_lesson_fixture(tmp_path: Path, text: str, status: str) -> None:
    team = tmp_path / ".nexus" / "tutorial"
    team.mkdir(parents=True)
    (team / "01-ours.md").write_text(text, encoding="utf-8")
    assert team_lesson_status(team / "01-ours.md") == status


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
