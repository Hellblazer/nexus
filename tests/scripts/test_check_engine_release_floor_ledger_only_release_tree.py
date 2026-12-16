# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``--ledger-only`` on a release tree judges the ``## Shipped`` entries tagged with pyproject's version (nexus-zzbtl.22).

Release-branch PR CI into main runs ``check_engine_release_floor.py --ledger-only``. In the release's own tree the client's
Step 4b has already moved that release's entries from ``## Unshipped`` to ``## Shipped`` tagged ``shipped in `vX.Y.Z```, so
the Unshipped-only reading judged nothing and exited 0. A release tree is the one ``check_wire_contract_pairing.py
--release-tree`` (the ``wire-ledger-shipped`` leg) tests for: pyproject's version is newer than the newest ``v*`` tag. Every
test runs the real parser on a temp ledger and the real tag test on a temp git repo.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
from unittest.mock import patch

import pytest
import yaml

import check_engine_release_floor as gate
import check_wire_contract_pairing as wire

_SHA_A = "a" * 40
_SHA_B = "b" * 40
_SHA_C = "c" * 40
_NOT_ADDITIVE = "[not-additive]"
_ADDITIVE = "[additive]"


def _git(repo: pathlib.Path, *args: str) -> None:
    env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
        "PATH": os.environ["PATH"],
    }
    subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True, env=env)


def _repo(tmp_path: pathlib.Path, *, tag: str | None, version: str, branch: str = "hand-named-release-branch") -> pathlib.Path:
    """A repo on a hand-named branch whose pyproject says ``version`` and whose only tag (if any) is ``tag``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", branch)
    (repo / "pyproject.toml").write_text(f'[project]\nname = "fixture"\nversion = "{version}"\n')
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-q", "-m", "first")
    if tag is not None:
        _git(repo, "tag", tag)
    return repo


def _shipped(sha: str, bead: str, release: str, token: str) -> str:
    return (
        f"- `{sha}` -- bead {bead} -- shipped in `{release}` -- engine half engine-service-v9.9.9 "
        f"(tagged 2026-12-16 on abc123) -- {token} the wire note\n"
    )


def _unshipped(sha: str, bead: str, token: str) -> str:
    return f"- `{sha}` -- bead {bead} -- engine tag `engine-service-v9.9.9` -- {token} still waiting\n"


def _ledger(tmp_path: pathlib.Path, *, unshipped: str = "(none)\n", shipped: str = "") -> pathlib.Path:
    path = tmp_path / "wire-contract-pending.md"
    path.write_text(f"## Unshipped\n\n{unshipped}\n## Shipped\n\n{shipped}", encoding="utf-8")
    return path


def _ledger_only(repo: pathlib.Path, ledger: pathlib.Path) -> int:
    """The real ``--ledger-only`` entry, with the tree under test standing in for this checkout."""
    with patch.object(wire, "DEFAULT_LEDGER_PATH", ledger), patch.object(wire, "_REPO_ROOT", repo), \
         patch.object(gate, "check_feature_floors_vs_pin", return_value=0):
        return gate.main(["--ledger-only"])


# (a) a release tree judges the Shipped entry tagged with pyproject's version


def test_a_non_additive_shipped_entry_tagged_with_pyprojects_version_refuses(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(
        tmp_path,
        unshipped=_unshipped(_SHA_C, "nexus-waiting", _ADDITIVE),
        shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE),
    )
    assert _ledger_only(repo, ledger) == 1
    err = capsys.readouterr().err
    assert "nexus-bad" in err and "v9.9.9" in err and "BLOCKED" in err


def test_the_version_comes_from_pyproject_not_from_the_branch_name(tmp_path, capsys) -> None:
    """A branch named for another release (or for none) is the hand-named case the gate exists for."""
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9", branch="release/v1.2.3")
    ledger = _ledger(
        tmp_path,
        shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE) + _shipped(_SHA_B, "nexus-branchname", "v1.2.3", _NOT_ADDITIVE),
    )
    assert _ledger_only(repo, ledger) == 1
    err = capsys.readouterr().err
    assert "nexus-bad" in err and "nexus-branchname" not in err


def test_a_release_tree_names_itself_and_the_count_examined_in_the_log(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(
        tmp_path,
        unshipped=_unshipped(_SHA_C, "nexus-waiting", _ADDITIVE),
        shipped=_shipped(_SHA_A, "nexus-one", "v9.9.9", _ADDITIVE) + _shipped(_SHA_B, "nexus-old", "v9.9.8", _NOT_ADDITIVE),
    )
    assert _ledger_only(repo, ledger) == 0
    out = capsys.readouterr().out
    assert "release tree" in out and "v9.9.9" in out
    assert "2 entries examined (1 in ## Unshipped, 1 in ## Shipped tagged shipped in `v9.9.9`)" in out


def test_tagged_lines_the_parser_cannot_read_refuse_on_a_release_tree(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped="- `not-a-sha` -- bead nexus-malformed -- shipped in `v9.9.9` -- [not-additive] x\n")
    assert _ledger_only(repo, ledger) == 1
    assert "LEDGER READ REFUSED" in capsys.readouterr().err


# (b) every other tree keeps the Unshipped-only reading


def test_a_non_release_tree_does_not_judge_shipped_entries(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.9", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    out = capsys.readouterr().out
    assert "not a release tree" in out and "## Unshipped only" in out


def test_a_non_release_tree_still_judges_unshipped(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.9", version="9.9.9")
    ledger = _ledger(tmp_path, unshipped=_unshipped(_SHA_C, "nexus-unsh", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 1
    assert "nexus-unsh" in capsys.readouterr().err


def test_a_non_release_tree_passes_an_additive_unshipped_entry_as_before(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.9", version="9.9.9")
    ledger = _ledger(tmp_path, unshipped=_unshipped(_SHA_C, "nexus-unsh", _ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    assert "1 unshipped both-halves commit(s), all marked [additive]" in capsys.readouterr().out


def test_a_tree_older_than_the_newest_tag_is_not_a_release_tree(tmp_path) -> None:
    repo = _repo(tmp_path, tag="v9.9.9", version="9.9.8")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.8", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0


def test_a_tree_whose_release_status_cannot_be_established_refuses(tmp_path, capsys) -> None:
    """No `v*` tag at all (a shallow checkout without tags): the check must not fall back to the vacuous reading."""
    repo = _repo(tmp_path, tag=None, version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 2
    assert "release tree" in capsys.readouterr().err


# (c) the vacuous case


def test_empty_unshipped_and_a_non_additive_shipped_entry_refuses_where_the_old_reading_passed(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    with patch.object(wire, "DEFAULT_LEDGER_PATH", ledger):
        assert gate.check_client_lag_ledger() == 0, "the Unshipped-only reading judged nothing: the defect"
        capsys.readouterr()
    assert _ledger_only(repo, ledger) == 1
    assert "nexus-bad" in capsys.readouterr().err


def test_a_release_tree_with_nothing_to_judge_says_so_and_passes(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-old", "v9.9.8", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    out = capsys.readouterr().out
    assert "0 entries examined" in out and "legitimate" in out


def test_check_ledger_only_takes_the_tree_as_an_argument(tmp_path) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    with patch.object(wire, "DEFAULT_LEDGER_PATH", ledger):
        assert gate.check_ledger_only(repo_root=repo) == 1


@pytest.mark.parametrize("mode", [["--paired-deploy-auto"], ["--client-precondition", "engine-service-v9.9.9"]])
def test_other_modes_do_not_read_the_release_tree_scope(mode) -> None:
    """Only ``--ledger-only`` takes the new reading; ``--client-precondition`` keeps its own ``--release`` flag."""
    with patch.object(gate, "check_ledger_only") as scoped, patch.object(gate, "check_client_lag_ledger", return_value=0), \
         patch.object(gate, "check_data_effect_relay", return_value=0), patch.object(gate, "check_floor", return_value=0), \
         patch.object(gate, "check_source_ancestry", return_value=0), patch.object(gate, "check_feature_floors_vs_pin", return_value=0):
        gate.main(mode)
    scoped.assert_not_called()


def test_the_release_skill_and_the_script_docstring_say_what_ledger_only_judges() -> None:
    root = pathlib.Path(__file__).resolve().parents[2]
    skill = " ".join((root / ".claude" / "skills" / "release" / "SKILL.md").read_text(encoding="utf-8").split())
    bullet = skill[skill.index("`wire-contract-ledger` is PR CI's `release-ledger-gate` job"):][:1400]
    assert "release tree" in bullet and "`## Shipped` entries tagged `shipped in` pyproject's version" in bullet
    assert "not the branch name" in bullet and "N entries examined" in bullet and "`## Unshipped` only" in bullet
    doc = " ".join((gate.__doc__ or "").split())
    assert "release tree" in doc and "never from the branch name" in doc and "check_ledger_only" in doc


def test_the_ci_job_checks_out_the_tags_the_release_tree_test_reads() -> None:
    """No workflow change was needed: the job's checkout is full-depth, so `v*` tags are there (a shallow one would
    answer 'cannot establish' and the run would refuse, never pass vacuously)."""
    ci = yaml.safe_load((pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    checkout = next(s for s in ci["jobs"]["release-ledger-gate"]["steps"] if "checkout" in s.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0
