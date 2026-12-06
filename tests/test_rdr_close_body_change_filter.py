# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-8qmom; conexus/skills/rdr-close
# class: U
"""The rdr-close body-change check prints nothing for a frontmatter-only change and the changed line for a body change.

Step 4 of the skill (the Abandoned flow's step 5 points at it) pipes ``git diff HEAD`` through filters and reads "prints
nothing: skip the reindex". The filters dropped the frontmatter ``key: value`` lines but not the ``--- a/<path>`` and
``+++ b/<path>`` file headers of the diff, so the output was never empty and every close reindexed. The tests run the
skill's own command line (read from SKILL.md by ``tests/_rdr_close_pipeline.py``) in a throwaway git repository, with the
change staged and not committed, which is how the tutorial's lessons 6 and 7 leave it.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests._rdr_close_pipeline import close_pipeline, pipeline_lines, run_close_pipeline

pytestmark = pytest.mark.lint

_RDR = """---
title: "A decision"
id: "001"
status: draft
reviewed-by: self
created: 2026-12-06
accepted_date:
related_issues: []
---

# A decision

## Problem

Old body line.
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "docs" / "rdr").mkdir(parents=True)
    _git(tmp_path, "init", "-q")
    (tmp_path / "docs" / "rdr" / "rdr-001-a-decision.md").write_text(_RDR, encoding="utf-8")
    _git(tmp_path, "add", "docs/rdr/rdr-001-a-decision.md")
    _git(tmp_path, "commit", "-q", "-m", "the decision")
    return tmp_path


def _edit(repo: Path, old: str, new: str) -> None:
    path = repo / "docs" / "rdr" / "rdr-001-a-decision.md"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    _git(repo, "add", str(path.relative_to(repo)))


def test_the_skill_ships_exactly_one_copy_of_the_pipeline() -> None:
    assert len(pipeline_lines()) == 1
    assert "grep" in close_pipeline() and "docs/rdr/rdr-001-*.md" in close_pipeline()


def test_a_frontmatter_only_status_flip_prints_nothing(repo: Path) -> None:
    _edit(repo, "status: draft", "status: closed\nclosed_date: 2026-12-06\nclose_reason: shipped")
    assert run_close_pipeline(repo) == ""


def test_an_unchanged_file_prints_nothing(repo: Path) -> None:
    assert run_close_pipeline(repo) == ""


def test_a_body_line_change_prints_that_line(repo: Path) -> None:
    _edit(repo, "Old body line.", "New body line.")
    out = run_close_pipeline(repo)
    assert out.splitlines() == ["-Old body line."], out
    assert "+++" not in out and "--- a/" not in out


def test_a_body_change_alongside_a_status_flip_still_prints(repo: Path) -> None:
    _edit(repo, "status: draft", "status: closed")
    _edit(repo, "## Problem", "## The problem")
    assert run_close_pipeline(repo).splitlines() == ["-## Problem"]


def test_a_frontmatter_key_going_from_empty_to_a_value_prints_nothing(repo: Path) -> None:
    """The template ships a blank ``accepted_date:``, and accept fills it. The diff is ``-accepted_date:`` (no space, no
    value) and ``+accepted_date: <date>``; the filter drops both, so the flip is a frontmatter-only change."""
    _edit(repo, "accepted_date:\n", "accepted_date: 2026-12-06\n")
    assert run_close_pipeline(repo) == ""


def test_a_hyphenated_frontmatter_key_prints_nothing(repo: Path) -> None:
    """The template's ``reviewed-by:`` key has a hyphen, and accept sets an empty one to ``self``."""
    _edit(repo, "reviewed-by: self", "reviewed-by: someone")
    assert run_close_pipeline(repo) == ""
    _edit(repo, "reviewed-by: someone", "reviewed-by:")
    assert run_close_pipeline(repo) == ""


def test_a_body_line_that_looks_like_a_key_is_not_told_apart_from_frontmatter(repo: Path) -> None:
    """Known limit, pinned so a change to it is a decision. A diff carries no frontmatter boundary, so the filter reads a
    changed body line that begins ``word: text`` at column 0 (a YAML example, a ``note: ...`` line) as a frontmatter key and
    drops it. A body change of that exact shape alone would skip the reindex. Telling the two apart needs the hunk's line
    number against the closing ``---`` of the file, which is a script and not a filter, so it is not built here; a body
    change of any other shape, and every body change in the same diff that is not of this shape, still prints."""
    _edit(repo, "Old body line.", "note: a line that looks like a key")
    assert run_close_pipeline(repo) == "-Old body line.\n"  # the removed line still prints: only the new one is dropped
    path = repo / "docs" / "rdr" / "rdr-001-a-decision.md"
    path.write_text(path.read_text(encoding="utf-8").replace("note: a line that looks like a key", "note: another key-like line"))
    _git(repo, "add", "docs/rdr/rdr-001-a-decision.md")
    _git(repo, "commit", "-q", "-m", "keylike body line")
    _edit(repo, "note: another key-like line", "note: a third key-like line")
    assert run_close_pipeline(repo) == "", "a body line that is itself key-shaped, changed alone, is dropped"
