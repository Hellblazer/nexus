# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Typora viewer, the marked-up copy and `memory.py viewer` are gone (nexus-scmcs.2.11, T8).

After this change no code path writes a review copy or opens a viewer. `render` still sets the session up
(session.json: apply, answer and a stdin run need it), and `apply` still asks T2 one question before it writes the
file, through a verb that survives.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from tests.prose_edit.conftest import ROOT, Prose
from tests.prose_edit.test_brief import brief_ok, edit, fenced, proposal, run_brief
from tests.prose_edit.test_review import DOC, E1, E2, review_ok, run_review, start

SCRIPTS = ROOT / "prose-edit" / "skills" / "prose-edit" / "scripts"
MEMORY = SCRIPTS / "memory.py"
GONE_KEYS = {"copy", "viewer", "opened", "reason"}


def test_render_still_sets_the_session_up_and_apply_still_asks_t2_one_question(prose: Prose, repo: Path) -> None:
    """The session `render` sets up (counts, unplaced, dropped, warnings; no copy, viewer or opened) for a path run and for
    a stdin run, and the one T2 question `apply` asks before it writes: a down service stops an accept-only apply
    (nexus-h72g3: one tenant for the three)."""
    # --- render returns the session counts and no copy, viewer or opened
    work, out = start(prose, repo, [E1, E2])
    assert not GONE_KEYS & set(out), sorted(GONE_KEYS & set(out))
    assert out["genre"] == "reference-doc" and out["counts"] == {"edits": 2, "paragraphs": 0, "queries": 0, "dropped": 0}, out
    assert {"unplaced", "dropped", "dropped_queries", "dropped_paragraphs", "warnings"} <= set(out), sorted(out)
    assert not list(work.glob("*.review.md")), "render wrote a review copy"
    assert (work / "session.json").is_file(), "no session.json"  # apply, answer and decisions read it

    # --- apply asks T2 through a surviving verb, so a down service stops an accept-only apply
    fake = Path(__file__).parent / "acceptance" / "fake_nx_unavailable.py"
    proc = run_review(prose, "apply", "--work", str(work), "--accept", "1",
                      env={**prose.env, "PROSE_EDIT_NX": f"{sys.executable} {fake}"})
    assert proc.returncode == 3 and "unavailable" in proc.stderr and proc.stdout == "", (proc.returncode, proc.stderr, proc.stdout)
    assert (repo / "docs" / "s.md").read_text(encoding="utf-8") == DOC and work.is_dir(), "apply wrote the file or dropped WORK"  # nothing written, WORK kept

    # --- render for a stdin run still returns counts, unplaced, dropped and warnings
    head = dict(line.split("=", 1) for line in brief_ok(prose, "tmpdir", "--ready").strip().splitlines())
    work = Path(head["WORK"])
    Path(head["INPUT"]).write_text(DOC, encoding="utf-8")
    proc = run_brief(prose, "filter", "-", "--file", head["INPUT"], "--save", head["FILTERED"],
                     stdin=fenced(proposal([E1, edit(9, "not in the text", "x", "r")])))
    assert proc.returncode == 0, proc.stderr
    out = review_ok(prose, "render", "-", "--work", str(work), "--file", head["INPUT"], "--genre", "reference-doc")
    assert not GONE_KEYS & set(out), sorted(GONE_KEYS & set(out))
    assert set(out) >= {"genre", "counts", "unplaced", "dropped", "dropped_queries", "dropped_paragraphs", "warnings"}, sorted(out)
    assert out["counts"]["edits"] == 1 and out["dropped"] and not list(work.glob("*.review.md")), out


def test_the_memory_script_has_no_viewer_verb(bare: Prose) -> None:
    src = MEMORY.read_text(encoding="utf-8")
    assert not re.search(r"\bviewer\b", src, re.IGNORECASE), "memory.py still names a viewer"
    proc = bare.run("viewer")
    assert proc.returncode == 2 and "invalid choice" in proc.stderr
