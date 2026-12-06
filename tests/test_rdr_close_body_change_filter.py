# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-8qmom; conexus/skills/rdr-close
# class: U
"""The rdr-close body-change check prints nothing for a frontmatter-only change and the changed line for a body change.

Step 4 of the skill (the Abandoned and Superseded flows point at it) resolves the RDR file, diffs it against HEAD and
filters the diff; "prints nothing" means skip the reindex. The tests run the skill's own bash block (read from SKILL.md by
``tests/_rdr_close_pipeline.py``) in a throwaway git repository with the change staged and not committed, which is how
``nx rdr set-status`` and the tutorial's lessons 6 and 7 leave it. The skill's text is read, never copied, so the tests fail
if the shipped check stops doing this.

Known limit, pinned: a diff has no frontmatter boundary, so a changed body line written ``word: text`` or ``word:`` at
column 0 is read as a frontmatter key and dropped.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests._rdr_close_pipeline import SKIP, check_block, check_blocks, run_close_check, run_close_pipeline, shells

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

---

After the rule.
"""

#: the three file-name styles ``nx rdr preamble`` detects, and a directory other than docs/rdr
_STYLES = ["001-a-decision.md", "RDR-001-a-decision.md", "rdr-001-a-decision.md"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                   check=True, capture_output=True)


def _make(root: Path, name: str, rdr_dir: str = "docs/rdr", text: str = _RDR, commit: bool = True) -> Path:
    if not (root / ".git").exists():
        _git(root, "init", "-q")
    d = root / rdr_dir
    d.mkdir(parents=True, exist_ok=True)
    path = d / name
    path.write_bytes(text.encode("utf-8"))
    if commit:
        _git(root, "add", str(path.relative_to(root)))
        _git(root, "commit", "-q", "-m", f"add {name}")
    return path


def _edit(path: Path, old: str, new: str, stage: bool = True) -> None:
    text = path.read_bytes().decode("utf-8")
    assert old in text, old
    path.write_bytes(text.replace(old, new, 1).encode("utf-8"))
    if stage:
        _git(path.parent, "add", str(path))


@pytest.fixture(params=_STYLES)
def one(request, tmp_path: Path) -> Path:
    return _make(tmp_path, request.param)


def test_the_skill_ships_exactly_one_check_and_no_hardcoded_directory_or_style() -> None:
    assert len(check_blocks()) == 1
    block = check_block()
    assert '"$RDR_DIR"' in block
    assert block.splitlines()[0].lstrip().startswith("RDR_DIR="), "the block carries its own RDR_DIR on its first line"
    assert "[Rr]" not in block, "a bracket glob is a shell error under zsh's default nomatch when it matches nothing"
    skill = (Path(__file__).resolve().parent.parent / "conexus" / "skills" / "rdr-close" / "SKILL.md").read_text(encoding="utf-8")
    assert "docs/rdr/rdr-NNN" not in skill, "a reindex or diff path still names one directory and one file-name style"


@pytest.mark.parametrize("style", _STYLES)
@pytest.mark.parametrize("rdr_dir", ["docs/rdr", "design/rdrs"])
def test_a_frontmatter_only_status_flip_prints_nothing(tmp_path: Path, style: str, rdr_dir: str) -> None:
    path = _make(tmp_path, style, rdr_dir)
    _edit(path, "status: draft", "status: closed\nclosed_date: 2026-12-06\nclose_reason: shipped")
    assert run_close_pipeline(tmp_path, rdr_dir=rdr_dir) == SKIP


@pytest.mark.parametrize("style", _STYLES)
def test_a_body_line_change_prints_that_line(tmp_path: Path, style: str) -> None:
    path = _make(tmp_path, style)
    _edit(path, "Old body line.", "New body line.")
    out = run_close_pipeline(tmp_path)
    assert out == "BODY CHANGED: -Old body line.\n", out
    assert "+++" not in out and "--- a/" not in out


def test_a_body_change_alongside_a_status_flip_still_prints(one: Path) -> None:
    _edit(one, "status: draft", "status: closed")
    _edit(one, "## Problem", "## The problem")
    assert run_close_pipeline(one.parent.parent.parent) == "BODY CHANGED: -## Problem\n"


def test_a_blank_date_key_filled_and_a_hyphenated_key_set_print_nothing(one: Path) -> None:
    root = one.parent.parent.parent
    _edit(one, "accepted_date:\n", "accepted_date: 2026-12-06\n")
    assert run_close_pipeline(root) == SKIP
    _edit(one, "reviewed-by: self", "reviewed-by:")
    assert run_close_pipeline(root) == SKIP


def test_a_crlf_file_flip_prints_nothing(tmp_path: Path) -> None:
    path = _make(tmp_path, "rdr-001-a-decision.md", text=_RDR.replace("\n", "\r\n"))
    _edit(path, "accepted_date:\r\n", "accepted_date: 2026-12-06\r\n")
    _edit(path, "reviewed-by: self", "reviewed-by:")
    assert run_close_pipeline(tmp_path) == SKIP


def test_a_changed_horizontal_rule_in_the_body_prints(tmp_path: Path) -> None:
    """A body ``---`` rule is a body change. An earlier stage of the filter dropped any ``---`` diff line."""
    path = _make(tmp_path, "rdr-001-a-decision.md")
    _edit(path, "\n---\n\nAfter", "\n***\n\nAfter")
    assert run_close_pipeline(tmp_path) == "BODY CHANGED: ----\n"


def test_a_body_line_that_looks_like_a_key_is_not_told_apart_from_frontmatter(tmp_path: Path) -> None:
    """Known limit, pinned so a change to it is a decision. A diff carries no frontmatter boundary, so the filter reads a
    changed body line that begins ``word: text`` or ``word:`` at column 0 (a YAML example, a ``note:`` line) as a key and
    drops it. Telling the two apart needs the hunk's line number against the closing ``---`` of the file, which is a script
    and not a filter. The removed line of a replaced body line still prints; a key-shaped line changed to another
    key-shaped line, alone, does not."""
    path = _make(tmp_path, "rdr-001-a-decision.md")
    _edit(path, "Old body line.", "note: a line that looks like a key")
    assert run_close_pipeline(tmp_path) == "BODY CHANGED: -Old body line.\n"
    _git(tmp_path, "commit", "-q", "-m", "keylike")
    _edit(path, "note: a line that looks like a key", "note:")
    assert run_close_pipeline(tmp_path) == SKIP, "a key-shaped body line, changed alone, is dropped"


def test_no_change_at_all_stops_instead_of_skipping(tmp_path: Path) -> None:
    _make(tmp_path, "rdr-001-a-decision.md")
    out = run_close_pipeline(tmp_path)
    assert out.startswith("STOP"), out


def test_an_untracked_file_stops_instead_of_skipping(tmp_path: Path) -> None:
    _make(tmp_path, "rdr-001-a-decision.md", commit=False)
    # `git diff HEAD` needs a HEAD; give the repository one with an unrelated commit
    (tmp_path / "x").write_text("x")
    _git(tmp_path, "add", "x")
    _git(tmp_path, "commit", "-q", "-m", "x")
    assert run_close_pipeline(tmp_path).startswith("STOP")


def test_a_flip_already_committed_stops_instead_of_skipping(tmp_path: Path) -> None:
    path = _make(tmp_path, "rdr-001-a-decision.md")
    _edit(path, "status: draft", "status: closed")
    _git(tmp_path, "commit", "-q", "-m", "flip")
    assert run_close_pipeline(tmp_path).startswith("STOP")


def test_zero_matches_stop(tmp_path: Path) -> None:
    _make(tmp_path, "rdr-002-another.md")
    assert run_close_pipeline(tmp_path).startswith("STOP")


def test_a_longer_number_is_not_a_match(tmp_path: Path) -> None:
    """``*001-*`` would match ``0012-x.md`` and ``rdr-1001-x.md``; the pattern anchors the number at the start of the name."""
    _make(tmp_path, "rdr-0012-longer.md")
    _make(tmp_path, "1001-longer.md")
    assert run_close_pipeline(tmp_path).startswith("STOP")


def test_more_than_one_match_stops(tmp_path: Path) -> None:
    _make(tmp_path, "rdr-001-a-decision.md")
    _make(tmp_path, "001-a-companion.md")
    out = run_close_pipeline(tmp_path)
    assert out.startswith("STOP") and "001-a-companion.md" in out and "rdr-001-a-decision.md" in out, out


@pytest.mark.parametrize("style", _STYLES)
@pytest.mark.parametrize("rdr_dir", ["docs/rdr", "design/rdrs"])
def test_the_check_prints_the_resolved_path_on_its_own_line_first(tmp_path: Path, style: str, rdr_dir: str) -> None:
    """Each fenced block of the skill is its own shell call, so a variable set in the check is gone by the reindex block:
    the model must read the path from the output and type it."""
    path = _make(tmp_path, style, rdr_dir)
    _edit(path, "Old body line.", "New body line.")
    out = run_close_check(tmp_path, rdr_dir=rdr_dir)
    assert out.splitlines()[0] == f"FILE: {rdr_dir}/{style}", out
    _edit(path, "New body line.", "Old body line.")
    _edit(path, "status: draft", "status: closed")
    assert run_close_check(tmp_path, rdr_dir=rdr_dir) == f"FILE: {rdr_dir}/{style}\n" + SKIP


def test_no_file_prints_no_file_line(tmp_path: Path) -> None:
    _make(tmp_path, "rdr-002-another.md")
    assert "FILE:" not in run_close_check(tmp_path)


def test_no_reindex_instruction_in_the_skill_names_a_shell_variable() -> None:
    """The reindex runs in a later shell call than the check, where ``$f`` is empty. Every ``nx index rdr`` the skill tells
    the model to run takes the literal path from the check's ``FILE:`` line."""
    import re

    skill = (Path(__file__).resolve().parent.parent / "conexus" / "skills" / "rdr-close" / "SKILL.md").read_text(encoding="utf-8")
    uses = re.findall(r"nx index rdr[^`\n]*", skill)
    assert len(uses) >= 5, uses  # the Step 4 command, its directory-form warning, the flows' references: not a vacuous scan
    assert [u for u in uses if "$" in u] == [], uses
    assert "`FILE:`" in skill and "literal path" in skill


def test_an_empty_path_argument_is_refused_by_the_index_command_before_it_runs() -> None:
    """If the model ever types ``nx index rdr ""`` the command's own path check refuses it (click: Path '' does not exist,
    exit 2), so it cannot fall back to the whole-corpus form, which only the bare ``nx index rdr`` selects."""
    from click.testing import CliRunner

    from nexus.commands.index import index

    result = CliRunner().invoke(index, ["rdr", ""])
    assert result.exit_code == 2, result.output
    assert "does not exist" in result.output


def test_the_check_is_self_contained_and_shell_independent(tmp_path: Path) -> None:
    """The model runs the block as its own shell call, so it carries its own ``RDR_DIR`` and uses no glob a shell can
    refuse. A decoy in the environment must not be read."""
    import os
    import platform
    import subprocess

    path = _make(tmp_path, "rdr-001-a-decision.md", "design/rdrs")
    _edit(path, "Old body line.", "New body line.")
    (tmp_path / "decoy").mkdir()
    env = {**os.environ, "RDR_DIR": "decoy"}
    for shell in shells():
        out = subprocess.run([shell, "-c", check_block("001", "design/rdrs")], cwd=tmp_path, env=env, capture_output=True, text=True).stdout
        assert out.startswith("FILE: design/rdrs/rdr-001-a-decision.md\n"), (shell, out)
    if platform.system() == "Darwin":
        assert "zsh" in shells(), "macOS ships zsh and the model's Bash tool runs it: the shell matrix must include it"
    assert "sh" in shells()
