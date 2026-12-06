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


def test_a_frontmatter_key_going_from_empty_to_a_value_is_documented_behaviour(repo: Path) -> None:
    """The filter drops a changed ``key: value`` line, with a space after the colon. A blank ``accepted_date:`` rewritten to
    a value is a ``-accepted_date:`` line (no space, no value) plus a ``+accepted_date: <date>`` line: the second is
    dropped and the first is not, so the check prints it and the close reindexes. This is the shape the tutorial's copy
    avoids by shipping no blank date key (a set-status flip then only inserts a ``key: value`` line). The filter is left
    as it is here; the test pins what it does so a change to it is a decision."""
    _edit(repo, "accepted_date:\n", "accepted_date: 2026-12-06\n")
    assert run_close_pipeline(repo).splitlines() == ["-accepted_date:"]


def test_a_hyphenated_key_is_not_dropped_by_the_key_filter(repo: Path) -> None:
    """The key class is ``[a-z_]``, so ``reviewed-by: x`` counts as a body change. The copy ships ``reviewed-by: self`` so
    that accept never rewrites it. Pinned, like the case above."""
    _edit(repo, "reviewed-by: self", "reviewed-by: someone")
    assert run_close_pipeline(repo).splitlines() == ["-reviewed-by: self"]  # head -1: the first changed line
