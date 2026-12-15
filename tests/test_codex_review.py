# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: plugin
# guards: nexus-c6t9v.2.7; src/nexus/codex_review.py, nx codex review-brief, nx codex review-check
"""The two named Codex reviewers get scoped briefs and check their target (RDR-268 Step 10).

268-research-13 saw a critic pick up an unrelated mailbox request, and a sibling checkout with the same path prefix pass a
prefix comparison. The parent's brief therefore names the task, the physical worktree, the full revision and a SHA-256
digest of every uncommitted input, and the child compares the COMPLETE observation (path, revision, file name, digest)
before it reads code. The parent holds until both verdicts have arrived, each addressed by child id. Real git throughout;
no model and no Codex binary.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus import codex_review as review
from nexus.cli import main

ROLES = ("code-review-expert", "substantive-critic")


def git(cwd: Path, *argv: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(cwd), *argv], check=True, capture_output=True, text=True, env=env, timeout=30).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "work" / "nexus-wt"
    root.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("print('a')\n", encoding="utf-8")
    (root / "b.py").write_text("print('b')\n", encoding="utf-8")
    git(root, "add", "a.py", "b.py")
    git(root, "commit", "-q", "-m", "one")
    (root / "a.py").write_text("print('a, edited and uncommitted')\n", encoding="utf-8")
    return root.resolve()


def target(repo: Path, *pins: str) -> review.Target:
    return review.make_target(repo, list(pins))


def test_a_target_records_the_physical_path_the_full_head_and_each_pinned_digest(repo: Path, tmp_path: Path) -> None:
    link = tmp_path / "via-link"
    link.symlink_to(repo, target_is_directory=True)
    t = review.make_target(link, ["a.py"])
    assert t.worktree == str(repo), "the physical path, never the link"
    assert t.revision == git(repo, "rev-parse", "HEAD") and len(t.revision) == 40
    assert dict(t.pins) == {"a.py": hashlib.sha256((repo / "a.py").read_bytes()).hexdigest()}


def test_a_pin_outside_the_worktree_or_that_does_not_exist_is_refused(repo: Path) -> None:
    with pytest.raises(review.ReviewError, match="outside"):
        target(repo, "../elsewhere.py")
    with pytest.raises(review.ReviewError, match="no such file"):
        target(repo, "missing.py")


def test_the_check_passes_for_the_exact_target(repo: Path) -> None:
    t = target(repo, "a.py")
    assert review.check_target(t, review.observe(repo, [p for p, _ in t.pins])) == []


@pytest.mark.parametrize("what", ["sibling-path", "other-filename", "altered-head", "short-head", "altered-digest", "missing-pin"])
def test_the_check_fails_when_any_part_of_the_observation_differs(repo: Path, what: str) -> None:
    t = target(repo, "a.py")
    names = [p for p, _ in t.pins]
    seen = review.observe(repo, names)
    if what == "sibling-path":
        # a checkout whose path shares the worktree's whole text as a prefix
        sibling = repo.parent / (repo.name + "-other")
        subprocess.run(["cp", "-R", str(repo), str(sibling)], check=True, timeout=30)
        seen = review.observe(sibling, names)
    elif what == "other-filename":
        (repo / "a.py.other").write_bytes((repo / "a.py").read_bytes())
        seen = review.observe(repo, ["a.py.other"])
    elif what == "altered-head":
        git(repo, "commit", "-q", "--allow-empty", "-m", "two")
        seen = review.observe(repo, names)
    elif what == "short-head":
        seen = review.Observation(seen.worktree, seen.revision[:12], seen.digests)
    elif what == "altered-digest":
        (repo / "a.py").write_text("changed again\n", encoding="utf-8")
        seen = review.observe(repo, names)
    else:
        seen = review.Observation(seen.worktree, seen.revision, {})
    problems = review.check_target(t, seen)
    assert problems, what


def test_the_brief_names_its_own_role_and_the_target_and_nothing_of_the_sibling(repo: Path) -> None:
    t = target(repo, "a.py")
    briefs = {role: review.build_brief(role, task="Review the profile generator", target=t, ship_when="no Critical or High finding is open")
              for role in ROLES}
    for role, text in briefs.items():
        other = next(r for r in ROLES if r != role)
        assert f"nexus-{role}" in text and f"nexus-{other}" not in text
        assert t.worktree in text and t.revision in text and dict(t.pins)["a.py"] in text
        assert "Ship when: no Critical or High finding is open" in text
        assert "nx codex review-check" in text and "TARGET_OK" in text
        assert "Review only" in text and "mail" in text
        assert "read-only" in text and "make no Nexus write" in text and "your parent stores every record" in text
        assert "advisory" in text and "your own identity" in text
    assert briefs[ROLES[0]] != briefs[ROLES[1]]
    assert review.EXPECTED_VERDICT in briefs[ROLES[0]]


def test_a_brief_for_another_role_is_refused(repo: Path) -> None:
    with pytest.raises(review.ReviewError, match="developer"):
        review.build_brief("developer", task="x", target=target(repo), ship_when="y")


def test_a_brief_command_is_shell_safe_for_a_path_with_spaces_and_quotes(tmp_path: Path) -> None:
    odd = tmp_path / "it's a dir"
    odd.mkdir()
    git(odd, "init", "-q", "-b", "main")
    (odd / "f x.py").write_text("x\n", encoding="utf-8")
    git(odd, "add", "f x.py")
    git(odd, "commit", "-q", "-m", "one")
    t = review.make_target(odd, ["f x.py"])
    command = review.check_command(t)
    import shlex  # noqa: PLC0415
    argv = shlex.split(command)
    assert argv[:3] == ["nx", "codex", "review-check"] and str(odd.resolve()) in argv


# --- the commands, run from the child's own directory ----------------------------------------------------------------


def _check(cwd: Path, t: review.Target, monkeypatch: pytest.MonkeyPatch) -> tuple[int, str]:
    monkeypatch.chdir(cwd)
    argv = ["codex", "review-check", "--worktree", t.worktree, "--head", t.revision]
    for path, digest in t.pins:
        argv += ["--pin", f"{path}={digest}"]
    out = CliRunner().invoke(main, argv)
    return out.exit_code, out.output


def test_the_child_command_prints_target_ok_only_for_the_exact_target(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t = target(repo, "a.py")
    code, out = _check(repo, t, monkeypatch)
    assert code == 0 and out.splitlines()[0].startswith("TARGET_OK") and "TARGET_MISMATCH" not in out
    sibling = repo.parent / (repo.name + "-other")
    subprocess.run(["cp", "-R", str(repo), str(sibling)], check=True, timeout=30)
    code, out = _check(sibling, t, monkeypatch)
    assert code == 1 and out.splitlines()[0].startswith("TARGET_MISMATCH") and "worktree" in out and "TARGET_OK" not in out
    (repo / "a.py").write_text("changed\n", encoding="utf-8")
    code, out = _check(repo, t, monkeypatch)
    assert code == 1 and "a.py" in out and "digest" in out


def test_the_child_command_is_run_from_a_subdirectory_of_the_worktree_too(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "sub").mkdir()
    code, out = _check(repo / "sub", target(repo, "a.py"), monkeypatch)
    assert code == 0 and out.startswith("TARGET_OK"), out


def test_the_child_command_outside_any_repository_is_a_mismatch_not_a_crash(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    code, out = _check(bare, target(repo, "a.py"), monkeypatch)
    assert code == 1 and out.startswith("TARGET_MISMATCH") and "not inside a git work tree" in out


def test_the_parent_command_prints_a_brief_that_the_child_command_accepts(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(repo)
    out = CliRunner().invoke(main, ["codex", "review-brief", "--role", "substantive-critic", "--task", "Check the design",
                                     "--ship-when", "no open blocker", "--pin", "a.py"])
    assert out.exit_code == 0, out.output
    assert "nexus-substantive-critic" in out.output and git(repo, "rev-parse", "HEAD") in out.output
    command = next(line for line in out.output.splitlines() if line.strip().startswith("nx codex review-check")).strip()
    import shlex  # noqa: PLC0415
    ran = CliRunner().invoke(main, shlex.split(command)[1:])
    assert ran.exit_code == 0 and ran.output.startswith("TARGET_OK"), ran.output


# --- the parent collects both verdicts by child id ---------------------------------------------------------------------


def test_the_parent_holds_until_both_verdicts_have_arrived_by_child_id() -> None:
    c = review.Collector(["code_review_expert_r1", "substantive_critic_r1"])
    assert c.next_step() == ("wait", ["code_review_expert_r1", "substantive_critic_r1"])
    c.record("substantive_critic_r1", "## Verdict\n- **outcome**: justified")
    assert c.next_step() == ("wait", ["code_review_expert_r1"]), "one verdict in: wait for the child still outstanding"
    c.record("code_review_expert_r1", "## Verdict\n- **outcome**: partial")
    kind, verdicts = c.next_step()
    assert kind == "done" and set(verdicts) == {"code_review_expert_r1", "substantive_critic_r1"}
    assert verdicts["code_review_expert_r1"].endswith("partial")


def test_a_verdict_from_a_child_that_was_not_dispatched_is_refused_and_a_repeat_must_agree() -> None:
    c = review.Collector(["a_r1", "b_r1"])
    with pytest.raises(review.ReviewError, match="stranger_r1"):
        c.record("stranger_r1", "x")
    c.record("a_r1", "same")
    c.record("a_r1", "same")
    with pytest.raises(review.ReviewError, match="a_r1"):
        c.record("a_r1", "different")


def test_a_target_mismatch_verdict_holds_the_parent_even_with_both_verdicts_in() -> None:
    c = review.Collector(["a_r1", "b_r1"])
    c.record("a_r1", "TARGET_MISMATCH worktree: expected /x, found /y")
    c.record("b_r1", "## Verdict\n- **outcome**: justified")
    kind, why = c.next_step()
    assert kind == "hold" and why == ["a_r1"]
