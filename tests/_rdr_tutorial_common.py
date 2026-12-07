# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c3y18; conexus/skills/tutorial/rdr
# class: U
"""Shared helpers of the RDR-263 drift tests (test_rdr_tutorial_track.py, _fixtures.py, _lessons.py, _scan.py): the paths of the
track, its lessons and fixtures, the readers over them, and the release ledger as a test may read it.
"""
from __future__ import annotations

import re
from pathlib import Path

_TUTORIAL = Path(__file__).resolve().parent.parent / "conexus" / "skills" / "tutorial"

_SKILL = _TUTORIAL / "SKILL.md"

_TRACK = _TUTORIAL / "rdr" / "TRACK.md"

_IDS = ["1a", "1b", "2", "3", "4", "5", "6", "7"]


def _track() -> str:
    assert _TRACK.is_file(), f"{_TRACK} does not exist"
    return _TRACK.read_text(encoding="utf-8")

_FIX = _TUTORIAL / "rdr" / "fixtures"

_TEMPLATE = Path(__file__).resolve().parent.parent / "conexus" / "resources" / "rdr" / "TEMPLATE.md"

_PENDING = Path(__file__).resolve().parent.parent / "conexus" / "PENDING_RELEASE.md"
_CHANGELOG = Path(__file__).resolve().parent.parent / "conexus" / "CHANGELOG.md"


def _ledger_text() -> str:
    """The pending-release ledger and the plugin changelog, as one text.

    A release empties conexus/PENDING_RELEASE.md and folds its lines into conexus/CHANGELOG.md as ``- `path` -- text``, so a
    pin on a ledger line reads both (tests/test_pending_release_reads_lint.py). The ledger lines of the track's files start
    ``- `path` `` in either file.
    """
    return "\n".join(p.read_text(encoding="utf-8") for p in (_PENDING, _CHANGELOG))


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

_RDR_DIR = _TUTORIAL / "rdr"


def _lesson_names() -> dict[str, str]:
    """Id -> file name, as TRACK.md lists them."""
    m = re.search(r"^## Lesson ids\n(.*?)(?=^## |\Z)", _track(), re.M | re.S)
    assert m, "TRACK.md has no '## Lesson ids' section"
    return dict(re.findall(r"^- `(\w+)`: `([^`]+\.md)`\s*$", m.group(1), re.M))


def _lesson(lesson_id: str) -> str:
    path = _RDR_DIR / _lesson_names()[lesson_id]
    assert path.is_file(), f"{path} does not exist"
    return path.read_text(encoding="utf-8")
