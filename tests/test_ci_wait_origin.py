# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx ci wait`` has no default repo (Sam, T2 nexus/sam-ruling-generalize-252-2026-11-22): without ``--repo`` it reads
the repo from the ``origin`` remote, and refuses, naming the flag, when it cannot. It used to default to ``nexus`` and
``Hellblazer/<repo>``, so a wait run in another repo read nexus's board.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from nexus import ci_wait
from nexus.commands import ci_cmd
from nexus.commands.ci_cmd import ci_group
from tests.test_ci_wait import SHA, _row


class _Store:
    """A board that records the subspaces read and answers one pre-11.1 done row for SHA (conclusions unread, so the
    wait asks GitHub for them: the repo it asks about is observable)."""

    def __init__(self) -> None:
        self.reads: list[str] = []

    def rd(self, subspace: str, keys_pattern: Any = None, *, n: int = 1, since: Any = None, timeout_s: int = 0) -> list[Any]:
        self.reads.append(subspace)
        row = _row({"state": "concluded", "sha": SHA, "runs": [[30, 1]], "url": "https://example/run"}, "a" * 64)
        return [row] if since is None else []


@pytest.fixture(autouse=True)
def _sha_in_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """SHA is a fixture, not a commit of this checkout; the tests of the commit check put the real lookup back."""
    monkeypatch.setattr(ci_cmd, "_has_commit", lambda sha: True)
    monkeypatch.setattr(ci_cmd, "_gh_commit_absent", lambda gh, sha: False)  # no GitHub lookup from a unit test


@pytest.fixture
def board(monkeypatch: pytest.MonkeyPatch) -> _Store:
    store = _Store()
    monkeypatch.setattr(ci_cmd, "_store", lambda: store)
    return store


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    asked: list[str] = []

    def fake(gh_repo: str, run_id: int, attempt: int) -> tuple[str | None, str | None]:
        asked.append(gh_repo)
        return "CI", "success"

    monkeypatch.setattr(ci_wait, "gh_run_conclusion", fake)
    return asked


def _wait(*args: str) -> Any:
    return CliRunner().invoke(ci_group, ["wait", SHA, "--timeout", "1", *args])


def test_with_no_repo_flag_the_board_and_the_github_repo_come_from_the_origin_remote(
    monkeypatch: pytest.MonkeyPatch, board: _Store, github: list[str],
) -> None:
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: "git@github.com:acme/halcyon.git")
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")  # no --branch: the default is the repo's, not this checkout's refs
    result = _wait()
    assert result.exit_code == 0, result.output
    assert set(board.reads) == {"board/ci/halcyon-develop--done"}, "the repo is the origin's, never nexus"
    assert set(github) == {"acme/halcyon"}, "and so is the GitHub owner: nothing is Hellblazer by default"


def test_with_no_origin_the_wait_refuses_naming_repo_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, board: _Store, github: list[str],
) -> None:
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: "")
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")  # no --branch: the default is the repo's, not this checkout's refs
    result = _wait()
    assert result.exit_code == ci_wait.EXIT_UNUSABLE, result.output
    assert "--repo" in result.output and "origin" in result.output
    assert board.reads == [] and github == []


def test_a_repo_flag_that_is_not_the_origins_needs_gh_repo_for_the_github_owner(
    monkeypatch: pytest.MonkeyPatch, board: _Store, github: list[str],
) -> None:
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: "git@github.com:acme/halcyon.git")
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")  # no --branch: the default is the repo's, not this checkout's refs
    refused = _wait("--repo", "other")
    assert refused.exit_code == ci_wait.EXIT_UNUSABLE and "--gh-repo" in refused.output
    assert board.reads == []
    ok = _wait("--repo", "other", "--gh-repo", "acme/other")
    assert ok.exit_code == 0, ok.output
    assert set(board.reads) == {"board/ci/other-develop--done"} and set(github) == {"acme/other"}


def test_a_repo_flag_with_no_origin_still_needs_gh_repo(monkeypatch: pytest.MonkeyPatch, board: _Store, github: list[str]) -> None:
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: "")
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")  # no --branch: the default is the repo's, not this checkout's refs
    assert _wait("--repo", "x").exit_code == ci_wait.EXIT_UNUSABLE
    assert _wait("--repo", "x", "--gh-repo", "o/x").exit_code == 0
    assert set(github) == {"o/x"}


def test_no_wait_default_names_a_repo_or_an_owner() -> None:
    from pathlib import Path  # noqa: PLC0415

    src = (Path(__file__).resolve().parent.parent / "src" / "nexus" / "commands" / "ci_cmd.py").read_text(encoding="utf-8")
    assert "Hellblazer" not in src and 'default="nexus"' not in src


def _checkout(path: Path, origin: str) -> str:
    """A real checkout with one commit and *origin*; returns the commit's sha."""
    def vcs(*args: str) -> str:
        return subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=path, check=True,
                              capture_output=True, text=True).stdout.strip()
    path.mkdir()
    vcs("init", "-q")
    vcs("remote", "add", "origin", origin)
    vcs("commit", "-q", "--allow-empty", "-m", "c")
    return vcs("rev-parse", "HEAD")


def test_a_sha_this_checkout_does_not_hold_is_refused_at_once_naming_the_flags(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: _Store, github: list[str],
) -> None:
    """The baton incident (halcyon, 2026-12-17): a wait on a nexus sha run from another repository ("ah") took ah's
    origin, parked an hour on board/ci/ah-develop--done and asked GitHub's ah for the sha. A checkout that does not
    hold the sha cannot say which repository it is in, so the wait refuses before reading anything."""
    _checkout(tmp_path / "ah", "git@github.com:acme/ah.git")
    monkeypatch.chdir(tmp_path / "ah")
    monkeypatch.setattr(ci_cmd, "_has_commit", ci_cmd.ci_base.has_commit)
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: ci_cmd.ci_base.remote_url("origin"))
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")
    result = _wait()
    assert result.exit_code == ci_wait.EXIT_UNUSABLE, result.output
    assert "not a commit in this checkout" in result.output
    assert "--repo" in result.output and "--gh-repo" in result.output
    assert board.reads == [] and github == [], "nothing is read on a board or a repository the sha is not in"


def test_with_repo_and_gh_repo_given_the_checkout_need_not_hold_the_sha(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: _Store, github: list[str],
) -> None:
    _checkout(tmp_path / "ah", "git@github.com:acme/ah.git")
    monkeypatch.chdir(tmp_path / "ah")
    monkeypatch.setattr(ci_cmd, "_has_commit", ci_cmd.ci_base.has_commit)
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: ci_cmd.ci_base.remote_url("origin"))
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")
    result = _wait("--repo", "nexus", "--gh-repo", "acme/nexus")
    assert result.exit_code == 0, result.output
    assert set(board.reads) == {"board/ci/nexus-develop--done"} and set(github) == {"acme/nexus"}


def test_a_sha_this_checkout_holds_waits_on_its_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, github: list[str],
) -> None:
    sha = _checkout(tmp_path / "ah", "git@github.com:acme/ah.git")
    monkeypatch.chdir(tmp_path / "ah")
    monkeypatch.setattr(ci_cmd, "_has_commit", ci_cmd.ci_base.has_commit)
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: ci_cmd.ci_base.remote_url("origin"))
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")
    store = _Store()
    store_sha_row = _row({"state": "concluded", "sha": sha, "runs": [[30, 1]], "url": "https://example/run"}, "a" * 64)
    store.rd = lambda subspace, keys_pattern=None, *, n=1, since=None, timeout_s=0: (  # type: ignore[method-assign]
        store.reads.append(subspace) or ([store_sha_row] if since is None else []))
    monkeypatch.setattr(ci_cmd, "_store", lambda: store)
    result = CliRunner().invoke(ci_group, ["wait", sha, "--timeout", "1"])
    assert result.exit_code == 0, result.output
    assert set(store.reads) == {"board/ci/ah-develop--done"} and set(github) == {"acme/ah"}


def _foreign(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run from a real checkout of acme/nexus that does not hold SHA (a peer's push not yet fetched)."""
    _checkout(tmp_path / "nexus", "git@github.com:acme/nexus.git")
    monkeypatch.chdir(tmp_path / "nexus")
    monkeypatch.setattr(ci_cmd, "_has_commit", ci_cmd.ci_base.has_commit)
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: ci_cmd.ci_base.remote_url("origin"))
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")


def test_a_named_repo_is_taken_as_named_for_a_sha_not_yet_fetched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: _Store, github: list[str],
) -> None:
    _foreign(monkeypatch, tmp_path)
    result = _wait("--repo", "nexus")
    assert result.exit_code == 0, result.output
    assert set(board.reads) == {"board/ci/nexus-develop--done"} and set(github) == {"acme/nexus"}


def test_gh_repo_alone_on_a_board_branch_is_refused_since_the_board_repo_would_come_from_the_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: _Store, github: list[str],
) -> None:
    _foreign(monkeypatch, tmp_path)
    result = _wait("--gh-repo", "acme/nexus")
    assert result.exit_code == ci_wait.EXIT_UNUSABLE, result.output
    assert board.reads == [] and github == []


def test_gh_repo_alone_on_a_github_only_branch_reads_no_board_and_needs_no_commit_here(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: _Store,
) -> None:
    _foreign(monkeypatch, tmp_path)
    asked: list[str] = []

    def github_only(sha: str, gh_repo: str, branch: str, timeout_s: float) -> None:
        asked.append(gh_repo)
        raise SystemExit(0)

    monkeypatch.setattr(ci_cmd, "_github_only", github_only)
    result = _wait("--gh-repo", "acme/nexus", "--branch", "release/v1.2.3")
    assert result.exit_code == 0, result.output
    assert asked == ["acme/nexus"] and board.reads == []


def test_a_sha_github_does_not_have_is_refused_before_the_board_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, board: _Store, github: list[str],
) -> None:
    """The precise check: this checkout holds the sha (a local commit never pushed), but GitHub's repository has no
    such commit, so no CI row can come; the wait refuses at once instead of parking to the deadline."""
    sha = _checkout(tmp_path / "ah", "git@github.com:acme/ah.git")
    monkeypatch.chdir(tmp_path / "ah")
    monkeypatch.setattr(ci_cmd, "_has_commit", ci_cmd.ci_base.has_commit)
    monkeypatch.setattr(ci_cmd, "_origin_url", lambda: ci_cmd.ci_base.remote_url("origin"))
    monkeypatch.setattr(ci_cmd, "_default_branch", lambda: "develop")
    looked: list[tuple[str, str]] = []
    monkeypatch.setattr(ci_cmd, "_gh_commit_absent", lambda gh, s: looked.append((gh, s)) or True)
    result = CliRunner().invoke(ci_group, ["wait", sha, "--timeout", "1"])
    assert result.exit_code == ci_wait.EXIT_UNUSABLE, result.output
    assert looked == [("acme/ah", sha)] and "has no commit" in result.output and "--gh-repo" in result.output
    assert board.reads == [], "the board is never read for a sha GitHub does not have"


@pytest.mark.parametrize(("stderr", "absent"), [
    ("gh: Not Found (HTTP 404)", True),
    ("gh: No commit found for SHA: x (HTTP 422)", True),
    ("gh: Bad credentials (HTTP 401)", False),
    ("error connecting to api.github.com", False),
])
def test_only_a_404_or_422_counts_as_absent(monkeypatch: pytest.MonkeyPatch, stderr: str, absent: bool) -> None:
    def fake(cmd: list[str], **kw: Any) -> Any:
        raise subprocess.CalledProcessError(1, cmd, output="", stderr=stderr)

    monkeypatch.setattr(ci_wait, "run_bounded", fake)
    assert ci_wait.gh_commit_absent("acme/ah", SHA, sleep=lambda s: None) is absent


def test_a_sha_github_finds_on_the_re_ask_is_not_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """Right after a push GitHub may answer 404 for a moment; the second ask, after a pause, decides."""
    answers = iter([subprocess.CalledProcessError(1, ["gh"], output="", stderr="gh: Not Found (HTTP 404)"), None])
    slept: list[float] = []

    def fake(cmd: list[str], **kw: Any) -> Any:
        exc = next(answers)
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(cmd, 0, stdout=SHA, stderr="")

    monkeypatch.setattr(ci_wait, "run_bounded", fake)
    assert ci_wait.gh_commit_absent("acme/ah", SHA, sleep=slept.append) is False
    assert slept == [ci_wait.GH_COMMIT_RECHECK_S]


def test_a_lookup_that_cannot_run_never_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(cmd: list[str], **kw: Any) -> Any:
        raise FileNotFoundError("gh")

    monkeypatch.setattr(ci_wait, "run_bounded", missing)
    assert ci_wait.gh_commit_absent("acme/ah", SHA) is False
