# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""``--ledger-only`` reads ``## Unshipped`` only, on every tree, and reports a release tree's Shipped count (nexus-zzbtl.22).

Release-branch PR CI into main runs ``check_engine_release_floor.py --ledger-only``. It must never judge the release's own
``## Shipped`` entries: the release PR is the client half shipping, so a non-additive paired cut's PR has to merge. Whether
the engine may deploy before the client tag is decided at the deploy gate, Step 9's ``--client-precondition --release``
(``test_check_engine_release_floor_shipped_read.py``). On a release tree (the test ``check_wire_contract_pairing.py
--release-tree`` uses: pyproject's version newer than the newest ``v*`` tag) ``--ledger-only`` only reports the count it left
for Step 9. Every test runs the real parser on a temp ledger and the real tag test on a temp git repo.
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


# (a) a release tree reports its Shipped count and judges Unshipped only


def test_a_non_additive_shipped_entry_tagged_with_pyprojects_version_passes_the_release_pr_gate(tmp_path, capsys) -> None:
    """The pin against B1: the release PR is the client half shipping, so its own non-additive Shipped entry must not block
    the merge. Step 9's --client-precondition --release judges it."""
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    captured = capsys.readouterr()
    assert "0 Unshipped examined; 1 Shipped for v9.9.9, judged at Step 9" in captured.out
    assert "nexus-bad" not in captured.err and "BLOCKED" not in captured.err


def test_the_version_comes_from_pyproject_not_from_the_branch_name(tmp_path, capsys) -> None:
    """A branch named for another release (or for none) is the hand-named case the gate exists for."""
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9", branch="release/v1.2.3")
    ledger = _ledger(
        tmp_path,
        shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE) + _shipped(_SHA_B, "nexus-branchname", "v1.2.3", _NOT_ADDITIVE),
    )
    assert _ledger_only(repo, ledger) == 0
    out = capsys.readouterr().out
    assert "0 Unshipped examined; 1 Shipped for v9.9.9, judged at Step 9" in out and "v1.2.3" not in out


def test_a_release_tree_prints_the_unshipped_count_and_the_shipped_count_for_its_release(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(
        tmp_path,
        unshipped=_unshipped(_SHA_C, "nexus-waiting", _ADDITIVE),
        shipped=_shipped(_SHA_A, "nexus-one", "v9.9.9", _ADDITIVE) + _shipped(_SHA_B, "nexus-old", "v9.9.8", _NOT_ADDITIVE),
    )
    assert _ledger_only(repo, ledger) == 0
    out = capsys.readouterr().out
    assert "1 Unshipped examined; 1 Shipped for v9.9.9, judged at Step 9\n" in out
    assert "--client-precondition" in out and "--release v9.9.9" in out, "a separate line points at the Step 9 command"


def test_a_non_additive_unshipped_entry_still_refuses_on_a_release_tree(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(
        tmp_path,
        unshipped=_unshipped(_SHA_C, "nexus-unsh", _NOT_ADDITIVE),
        shipped=_shipped(_SHA_A, "nexus-ok", "v9.9.9", _ADDITIVE),
    )
    assert _ledger_only(repo, ledger) == 1
    assert "nexus-unsh" in capsys.readouterr().err


def test_a_malformed_tagged_shipped_line_does_not_refuse_ledger_only(tmp_path, capsys) -> None:
    """Step 9 refuses on a tagged line the parser did not read (pinned in the shipped_read tests); the PR gate does not."""
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped="- `not-a-sha` -- bead nexus-malformed -- shipped in `v9.9.9` -- [not-additive] x\n")
    assert _ledger_only(repo, ledger) == 0
    assert "LEDGER READ REFUSED" not in capsys.readouterr().err


def test_a_release_tree_with_nothing_unshipped_says_so_and_passes(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-old", "v9.9.8", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    assert "0 Unshipped examined; 0 Shipped for v9.9.9, judged at Step 9" in capsys.readouterr().out


def test_check_ledger_only_takes_the_tree_as_an_argument(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.8", version="9.9.9")
    ledger = _ledger(tmp_path, unshipped=_unshipped(_SHA_C, "nexus-unsh", _NOT_ADDITIVE))
    with patch.object(wire, "DEFAULT_LEDGER_PATH", ledger):
        assert gate.check_ledger_only(repo_root=repo) == 1


# (b) every other tree keeps the Unshipped-only reading


def test_a_non_release_tree_does_not_judge_shipped_entries(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag="v9.9.9", version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    out = capsys.readouterr().out
    assert "not a release tree" in out and "## Unshipped only" in out and "judged at Step 9" not in out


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


# (c) release status that cannot be established is no longer a refusal


def test_a_tree_with_no_tags_reads_unshipped_only_and_does_not_refuse(tmp_path, capsys) -> None:
    """--ledger-only no longer needs release status: with no `v*` tag it says so and judges Unshipped as before."""
    repo = _repo(tmp_path, tag=None, version="9.9.9")
    ledger = _ledger(tmp_path, shipped=_shipped(_SHA_A, "nexus-bad", "v9.9.9", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 0
    captured = capsys.readouterr()
    assert "## Unshipped only" in captured.out and "LEDGER READ REFUSED" not in captured.err


def test_a_tree_with_no_tags_still_refuses_a_non_additive_unshipped_entry(tmp_path, capsys) -> None:
    repo = _repo(tmp_path, tag=None, version="9.9.9")
    ledger = _ledger(tmp_path, unshipped=_unshipped(_SHA_C, "nexus-unsh", _NOT_ADDITIVE))
    assert _ledger_only(repo, ledger) == 1
    assert "nexus-unsh" in capsys.readouterr().err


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
    bullet = skill[skill.index("`wire-contract-ledger` is PR CI's `release-ledger-gate` job"):][:1600]
    assert "`## Unshipped` only" in bullet and "judged at Step 9" in bullet and "--release" in bullet
    assert "tagged `## Shipped` entries" in bullet and "pyproject's" in bullet
    doc = " ".join((gate.__doc__ or "").split())
    assert "``## Unshipped`` only" in doc and "judged at Step 9" in doc and "never from the branch name" in doc
    assert "ledger-only judges the Shipped" not in doc


def test_the_ci_job_checks_out_the_tags_the_release_tree_test_reads() -> None:
    """No workflow change was needed: the job's checkout is full-depth, so `v*` tags are there (a shallow one would
    answer 'cannot establish' and the run would refuse, never pass vacuously)."""
    ci = yaml.safe_load((pathlib.Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    checkout = next(s for s in ci["jobs"]["release-ledger-gate"]["steps"] if "checkout" in s.get("uses", ""))
    assert checkout["with"]["fetch-depth"] == 0


def test_the_script_messages_say_when_the_deploy_fires_at_the_client_tag_and_when_it_does_not() -> None:
    """Final walk follow-up 2: four messages said the deploy fires at client-tag push with no qualifier, wrong on the additive
    paired branch where the engine deploys first."""
    source = " ".join((pathlib.Path(gate.__file__).read_text(encoding="utf-8")).replace('"\n', " ").split())
    flat = source.replace('" "', "").replace('"        "', "").replace('"                "', "")
    qualified = "on a non-additive paired cut the deploy fires at the client-tag push, and on an additive one the engine may deploy before it"
    assert flat.count(qualified) == 4
    assert "the deploy fires at client-tag push" not in flat and "deploy fires at client-tag push," not in flat
