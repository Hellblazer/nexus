# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh with a carried docs-readers proof (Sam, 2026-12-16), end to end on the check gate's fixture repositories.

The rule itself is tests/scripts/test_push_check_gate_carry.py. Here: the real push script, after a rebase onto upstream commits,
takes the proof of the pre-rebase commit, prints ``PUSH_PROOF_CARRIED``, and writes the carry into the push record (a
``docs-readers-carried`` entry under ``skips``: ``--proof-info`` has no field for it); a changed own patch is still refused.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_NAME = "_git_push_develop_checks_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_checks.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_chk = sys.modules[_NAME]

repos = _chk.repos  # fixtures, re-exposed
fake_nx = _chk.fake_nx
armed = _chk.armed
_git, _commit_paths, _push, _proof_file, _tip_tree = _chk._git, _chk._commit_paths, _chk._push, _chk._proof_file, _chk._tip_tree
_records, _opt, DOCS_COMMAND = _chk._records, _chk._opt, _chk.DOCS_COMMAND


def _rebased(work: Path, own_text: str = "words\n") -> tuple[str, str]:
    """A doc commit made on ``own`` over develop; develop then moves on (pushed to origin); the commit is cherry-picked onto it.
    Returns (the commit the proof ran on, the rebased tip)."""
    _git("checkout", "-q", "-b", "own", cwd=work)
    head = _commit_paths(work, "a doc", {"docs/notes.md": "words\n"})
    _git("checkout", "-q", "develop", cwd=work)
    _commit_paths(work, "upstream moves", {"docs/upstream.md": "up\n"})
    _git("push", "-q", "origin", "develop", cwd=work)
    _git("cherry-pick", head, cwd=work)
    tip = _git("rev-parse", "HEAD", cwd=work)
    if own_text != "words\n":
        (work / "docs" / "notes.md").write_text(own_text)
        _git("commit", "-q", "-a", "--amend", "-m", "a doc", cwd=work)
        tip = _git("rev-parse", "HEAD", cwd=work)
    return head, tip


def test_a_carried_docs_proof_lands_the_push_and_the_record_names_the_carry(armed, fake_nx, tmp_path: Path) -> None:
    origin, work = armed
    head, tip = _rebased(work)
    assert _tip_tree(work, head) != _tip_tree(work, tip), "the premise: the rebased tree is not the proved tree"
    proof = _proof_file(tmp_path / "docs.json", tree=_tip_tree(work, head), command=DOCS_COMMAND, summary="1600 passed in 99s",
                        head=head, started_at=1795000000.0, elapsed_s=900.0, host="chas")
    proc = _push(work, fake_nx, "--proof", str(proof), tip)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    carried = [ln for ln in proc.stdout.splitlines() if ln.startswith("PUSH_PROOF_CARRIED docs-readers from tree ")]
    assert len(carried) == 1 and "1 upstream commit" in carried[0] and "not shown over upstream" in carried[0], proc.stdout
    assert "docs-readers(proof)" in proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == tip
    (record,) = _records(fake_nx[1])
    notes = [v for v in _opt(record, "--skip") if v.startswith("docs-readers-carried=")]
    assert len(notes) == 1 and f"from tree {_tip_tree(work, head)[:12]} to tree {_tip_tree(work, tip)[:12]}" in notes[0], _opt(record, "--skip")
    assert _opt(record, "--proof-info") == [f"docs-readers={_tip_tree(work, head)[:12]},2026-11-18T11:06:40Z,900,chas"]


def test_a_changed_own_patch_is_still_refused_by_the_push_script(armed, fake_nx, tmp_path: Path) -> None:
    origin, work = armed
    head, tip = _rebased(work, own_text="words, edited after the proof\n")
    proof = _proof_file(tmp_path / "docs.json", tree=_tip_tree(work, head), command=DOCS_COMMAND, summary="1600 passed in 99s", head=head)
    proc = _push(work, fake_nx, "--proof", str(proof), tip)
    assert proc.returncode == 14, proc.stdout + proc.stderr
    assert "PUSH_REFUSED_DOCS_READERS" in proc.stdout and "not carried across the rebase" in proc.stdout and "PUSH_PROOF_CARRIED" not in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) != tip
    assert _records(fake_nx[1]) == []
