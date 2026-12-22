# SPDX-License-Identifier: AGPL-3.0-or-later
"""nexus-qo7ie.36: ``destructive_action_advice``, the table-driven advise-mode PreToolUse hook.

``conexus/hooks/scripts/routing/destructive_action_advice.py`` carries the machine-checkable
bright lines of the destructive-action guard rules as rows of one table. These tests pin, per
row, a command that must match, a near-miss that must not, and the advice text naming the rule;
that the hook only advises (no permission decision) while ``MODE`` is ``"advise"``; that the deny
path exists and works when the constant is flipped; and that a call matching no row never
imports the ``_lib`` framework.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.hooks.audience_harness import plain_repo, strict_repo, write_user_settings

REPO_ROOT = Path(__file__).parent.parent
HARNESS = REPO_ROOT / "tests" / "hooks" / "audience_harness.py"
SCRIPT = REPO_ROOT / "conexus" / "hooks" / "scripts" / "routing" / "destructive_action_advice.py"

_spec = importlib.util.spec_from_file_location("destructive_action_advice", SCRIPT)
assert _spec and _spec.loader
daa = importlib.util.module_from_spec(_spec)
sys.modules["destructive_action_advice"] = daa
_spec.loader.exec_module(daa)


def _payload(command: str, tool: str = "Bash", cwd: str | None = None, **tool_input) -> dict:
    return {
        "tool_name": tool,
        "tool_input": {"command": command, **tool_input},
        "cwd": cwd or str(REPO_ROOT),
        "session_id": "daa-test",
    }


def _ids(command: str, **kw) -> list[str]:
    extra = kw.pop("tool_input", {})
    return [h.row.id for h in daa.decide(_payload(command, **kw, **extra))]


# (row id, label, command, extra tool_input). One match and one near-miss per row at least.
MATCHES: list[tuple[str, str, str, dict]] = [
    ("pattern_kill", "pkill", "pkill -f pytest", {}),
    ("pattern_kill", "killall", "killall -9 python", {}),
    ("pattern_kill", "kill-pgrep-subst", "kill -9 $(pgrep -f lab-remote)", {}),
    ("pattern_kill", "kill-backticks", "kill `pgrep -f lab-remote`", {}),
    ("pattern_kill", "kill-ps-subst", "kill $(ps aux | grep x | awk '{print $2}')", {}),
    ("pattern_kill", "xargs-kill-after-ps", "ps aux | grep lab-remote | awk '{print $2}' | xargs kill", {}),
    ("pattern_kill", "wrapped-ssh", "ssh qwent 'pkill -f pytest'", {}),
    ("pattern_kill", "wrapped-lab-remote", "lab-remote --host qwent -- killall python", {}),
    ("pattern_kill", "env-assign-prefix", "FOO=1 sudo pkill -f x", {}),
    ("branch_bulk_delete", "census-example", "git branch --list 'worktree-agent-*' | xargs git branch -D | wc -l", {}),
    ("branch_bulk_delete", "glob-target", "git branch -D 'worktree-agent-*'", {}),
    ("branch_bulk_delete", "xargs-no-pipe-to-counter", "git branch --list 'x-*' | xargs git branch -d", {}),
    ("branch_bulk_delete", "names-from-substitution", "git branch -D $(git branch --list 'x-*')", {}),
    ("branch_bulk_delete", "unnamed-set-to-counter", "git branch -D $STALE | wc -l", {}),
    ("branch_bulk_delete", "unnamed-set-to-devnull", "git branch -D $STALE > /dev/null", {}),
    ("branch_bulk_delete", "long-delete-flag", "git -C /tmp/r branch --delete 'old-*'", {}),
    ("stash_with_worktrees", "census-example", "git stash -- scripts/ci_status.py && pytest -x && git stash pop", {}),
    ("stash_with_worktrees", "bare", "git stash", {}),
    ("stash_with_worktrees", "push", "git stash push -m wip", {}),
    ("stash_with_worktrees", "apply", "git stash apply", {}),
    ("bg_pipe_masks_exit", "census-example", "bash run.sh --guided 2>&1 | tail -15", {"run_in_background": True}),
    ("bg_pipe_masks_exit", "trailing-amp", "bash run.sh 2>&1 | tail -5 &", {}),
    ("bg_pipe_masks_exit", "nohup", "nohup bash run.sh 2>&1 | grep -v noise", {}),
    ("bg_pipe_masks_exit", "tee-last", "uv run pytest tests 2>&1 | tee out.log", {"run_in_background": True}),
    ("whole_disk_scan", "grep-home", 'grep -rn "sk-ant" ~', {}),
    ("whole_disk_scan", "ssh-find-windows-profile", """ssh qwent 'find /mnt/c/Users/sam -name "*.log"'""", {}),
    ("whole_disk_scan", "find-root", "find / -name '*.pyc'", {}),
    ("whole_disk_scan", "find-home-deep", "find $HOME -maxdepth 3 -name x", {}),
    ("whole_disk_scan", "rg-users", "rg token /Users/sam", {}),
    ("whole_disk_scan", "grep-volumes", "grep -R foo /Volumes/SanHell", {}),
    ("whole_disk_scan", "mdfind", "mdfind kMDItemFSName=foo", {}),
    ("whole_disk_scan", "volume-tmp", "grep -rn foo /Volumes/SanHell/tmp", {}),
    ("whole_disk_scan", "nx-noindex-2026-09-25", "grep -r token /Volumes/SanHell/tmp/nx.noindex", {}),
    ("whole_disk_scan", "under-nx-noindex", "rg token /Volumes/SanHell/tmp/nx.noindex/run7/out", {}),
    ("whole_disk_scan", "find-under-nx-noindex", "find /Volumes/SanHell/tmp/nx.noindex -name '*.log'", {}),
    ("shared_glob_delete", "tmp-prefix-glob", "rm -rf /tmp/nexus_t2_substrate_pg_*", {}),
    ("shared_glob_delete", "find-mtime-pytest-of", "find $TMPDIR/pytest-of-sam -newer stamp -exec rm -rf {} +", {}),
    ("shared_glob_delete", "tmp-star", "rm -rf /tmp/*", {}),
    ("shared_glob_delete", "pytest-basetemp-glob", "rm -rf $TMPDIR/pytest-of-sam/pytest-*", {}),
    ("shared_glob_delete", "macos-user-tmpdir", "rm -rf /var/folders/57/abc/T/nexus_*", {}),
    ("shared_glob_delete", "find-delete-mtime", "find /tmp -mtime +1 -delete", {}),
    ("shared_glob_delete", "home-tmp-2026-10-18", "rm -rf ~/tmp/nx129-*", {}),
    ("shared_glob_delete", "home-var-tmp", "rm -rf $HOME/tmp/nx129-*", {}),
    ("shared_glob_delete", "braced-home-tmp", "rm -rf ${HOME}/tmp/nx129-*", {}),
    ("shared_glob_delete", "absolute-home-tmp", "rm -rf /Users/sam/tmp/nx129-*", {}),
    ("shared_glob_delete", "linux-home-tmp", "rm -rf /home/nxtest/tmp/*", {}),
    ("shared_glob_delete", "find-mtime-in-home-tmp", "find ~/tmp -mtime +1 -delete", {}),
    ("hook_verb_by_hand", "session_start-call", """uv run python -c "from nexus.hooks import session_start; session_start('trace')" """, {}),
    ("hook_verb_by_hand", "nx-hook", "uv run nx-hook session-start", {}),
    ("hook_verb_by_hand", "entry-main", "python -m nexus._hook_runtime.entry session-start", {}),
    ("hook_verb_by_hand", "home-only-is-not-enough", "HOME=$S uv run nx-hook session-start", {}),
    ("hook_verb_by_hand", "module-import-and-call-2026-09-13",
     """uv run python -c "from nexus.hooks.session_start import main; main()" """, {}),
    ("hook_verb_by_hand", "plain-import-and-call", "python3 -c 'import nexus.hooks.session_start as s; s.main()'", {}),
    ("hook_verb_by_hand", "entry-import-and-call",
     """python3 -c "from nexus._hook_runtime.entry import main; main()" """, {}),
    ("hook_verb_by_hand", "heredoc-python-body",
     "uv run python - <<'EOF'\nfrom nexus.hooks import session_start\nsession_start('trace')\nEOF", {}),
    ("hook_verb_by_hand", "after-and-and", "cd /tmp && uv run nx-hook session-start", {}),
    # Reserved words are not commands: the word after one is (H4; the 2026-10-14 trace was a loop).
    ("hook_verb_by_hand", "for-do-loop", "for v in a b; do uv run nx-hook session-start; done", {}),
    ("hook_verb_by_hand", "for-do-loop-entry-main",
     """for v in a b; do uv run python -c "from nexus._hook_runtime import entry; entry.main()"; done""", {}),
    ("pattern_kill", "for-do", "for p in 1 2; do pkill -f x; done", {}),
    ("pattern_kill", "if-then", "if true; then pkill -f x; fi", {}),
    ("pattern_kill", "if-condition", "if pkill -f x; then echo gone; fi", {}),
    ("pattern_kill", "bang", "! pkill -f x", {}),
    ("pattern_kill", "else-branch", "if false; then true; else killall python; fi", {}),
    ("shared_glob_delete", "while-do", "while true; do rm -rf /tmp/nx-*; done", {}),
    # A heredoc fed to a shell is a script: its lines are commands (N1).
    ("pattern_kill", "bash-heredoc", "bash <<'EOF'\npkill -f pytest\nEOF", {}),
    ("pattern_kill", "bash-s-heredoc", "bash -s <<EOF\npkill -f pytest\nEOF", {}),
    ("pattern_kill", "sh-heredoc", "sh <<EOF\nkillall python\nEOF", {}),
    ("pattern_kill", "zsh-heredoc", "zsh <<EOF\npkill -f x\nEOF", {}),
    ("pattern_kill", "cat-pipe-bash", "cat <<'EOF' | bash\npkill -f x\nEOF", {}),
    ("pattern_kill", "ssh-bash-heredoc", "ssh chas bash <<'EOF'\npkill -f pytest\nEOF", {}),
    ("pattern_kill", "wsl-bash-heredoc", "wsl -d Ubuntu bash <<'EOF'\npkill -f pytest\nEOF", {}),
    ("pattern_kill", "sudo-bash-heredoc", "sudo bash <<EOF\npkill -f pytest\nEOF", {}),
    ("pattern_kill", "lab-run-heredoc", "lab-run -c lab-m -- bash <<EOF\npkill -f pytest\nEOF", {}),
    ("shared_glob_delete", "ssh-host-heredoc", "ssh chas <<'EOF'\nrm -rf ~/tmp/nx129-*\nEOF", {}),
    ("shared_glob_delete", "bash-s-heredoc", "bash -s <<EOF\nrm -rf /tmp/nexus_*\nEOF", {}),
    ("whole_disk_scan", "sh-heredoc", "sh <<EOF\nfind / -name x\nEOF", {}),
    ("shared_glob_delete", "wsl-heredoc", "wsl -d Ubuntu bash <<'EOF'\nrm -rf /tmp/*\nEOF", {}),
    # A quoted << opens no heredoc, so the later line is still a command (N2).
    ("pattern_kill", "quoted-shift-then-command", 'echo "fix << handling"\npkill -f y', {}),
    ("pattern_kill", "quoted-heredoc-word", "echo 'use << EOF'\npkill -f y", {}),
]

NEAR_MISSES: list[tuple[str, str, str, dict]] = [
    ("pattern_kill", "literal-pid", "kill 48213", {}),
    ("pattern_kill", "own-bg-pid", "sleep 30 & kill $!", {}),
    ("pattern_kill", "pgrep-read", "pgrep -fl pytest", {}),
    ("pattern_kill", "grep-for-the-word", "grep -n pkill CLAUDE.md", {}),
    ("pattern_kill", "man-page", "man pkill", {}),
    ("pattern_kill", "xargs-kill-without-reader", "cat pids.txt | xargs kill", {}),
    ("branch_bulk_delete", "one-named-branch", "git branch -D worktree-agent-a1b2c3", {}),
    ("branch_bulk_delete", "list-read", "git branch --list 'worktree-agent-*'", {}),
    ("branch_bulk_delete", "merged-delete", "git branch -d feature/x", {}),
    ("branch_bulk_delete", "stderr-only-devnull", "git branch -D a1 2>/dev/null", {}),
    ("branch_bulk_delete", "several-named", "git branch -D a1 b2 c3", {}),
    ("branch_bulk_delete", "named-then-tail", "git branch -D a1 2>&1 | tail -1", {}),
    ("branch_bulk_delete", "named-then-devnull", "git branch -D a1 b2 > /dev/null", {}),
    ("stash_with_worktrees", "list", "git stash list", {}),
    ("stash_with_worktrees", "show", "git stash show -p", {}),
    ("stash_with_worktrees", "show-file-copy", "git show HEAD:scripts/ci_status.py > scripts/ci_status.py", {}),
    ("bg_pipe_masks_exit", "census-allowed-redirect", "bash run.sh --guided > $OUT/run.log 2>&1; ec=$?; exit $ec", {"run_in_background": True}),
    ("bg_pipe_masks_exit", "foreground-pipe", "git log | head", {}),
    ("bg_pipe_masks_exit", "bg-without-pipe", "bash run.sh --guided", {"run_in_background": True}),
    ("bg_pipe_masks_exit", "bg-redirect-then-pipe", "bash run.sh > run.log 2>&1 | tail -3", {"run_in_background": True}),
    ("bg_pipe_masks_exit", "foreground-2>&1-pipe", "uv run pytest tests/hooks 2>&1 | tail -20", {}),
    ("bg_pipe_masks_exit", "foreground-lab-remote-pipe-judged-quiet", "lab-remote -c lab-m -- uv run pytest tests 2>&1 | tail -20", {}),
    ("bg_pipe_masks_exit", "foreground-nx-pipe-judged-quiet", "nx catalog reconcile 2>&1 | tail -5", {}),
    ("whole_disk_scan", "scoped-find", "find ~/git/nexus/src -name '*.py'", {}),
    ("whole_disk_scan", "depth-bounded-tmp", "find /tmp/x-123 -maxdepth 2 -name '*.log'", {}),
    ("whole_disk_scan", "depth-bounded-home", "find ~ -maxdepth 1 -name x", {}),
    ("whole_disk_scan", "grep-not-recursive", "grep foo ~/notes.txt", {}),
    ("whole_disk_scan", "grep-r-scoped", "grep -rn foo src/", {}),
    ("whole_disk_scan", "rg-scoped", "rg token ~/git/nexus/src", {}),
    ("whole_disk_scan", "mdfind-onlyin", "mdfind -onlyin ~/git/nexus foo", {}),
    ("whole_disk_scan", "nx-noindex-depth-bounded", "find /Volumes/SanHell/tmp/nx.noindex -maxdepth 1 -name x", {}),
    ("whole_disk_scan", "other-dir-on-a-volume", "grep -rn foo /Volumes/SanHell/tmp/other/out", {}),
    ("shared_glob_delete", "private-dir-glob", "rm -rf /tmp/claude-501/s1/scratchpad/out/*", {}),
    ("shared_glob_delete", "named-private-tree", "rm -rf ~/tmp/dev-a/run42", {}),
    ("shared_glob_delete", "not-recursive", "rm /tmp/x_*", {}),
    ("shared_glob_delete", "glob-inside-own-dir-under-home-tmp", "rm -rf ~/tmp/dev-a/*", {}),
    ("shared_glob_delete", "exact-dir-under-home-tmp", "rm -rf $HOME/tmp/nx129-run42", {}),
    ("shared_glob_delete", "find-private-dir", "find /tmp/claude-501/s1 -mtime +1 -delete", {}),
    ("shared_glob_delete", "find-without-time-test", "find /tmp -name x -delete", {}),
    ("hook_verb_by_hand", "pytest-fence", "uv run pytest tests/hooks", {}),
    ("hook_verb_by_hand", "side-effect-free-renderer", """uv run python -c "from nexus.hooks import render_session_start as r; print(len(r('x')))" """, {}),
    ("hook_verb_by_hand", "scratch-home-and-config", "HOME=$S NEXUS_CONFIG_DIR=$S/cfg uv run nx-hook session-start", {}),
    ("hook_verb_by_hand", "grep-for-the-word", "grep -rn nx-hook src", {}),
    ("hook_verb_by_hand", "word-in-another-segments-commit-message",
     "uv run ruff check . && git commit -m 'fix nx-hook session-start'", {}),
    ("hook_verb_by_hand", "pytest-selects-by-name", "uv run pytest -k nx-hook", {}),
    ("hook_verb_by_hand", "wrapper-script-selects-by-name", "python3 scripts/watched_pytest.py -k nx-hook", {}),
    ("hook_verb_by_hand", "import-with-no-call", "python3 -c 'import nexus._hook_runtime'", {}),
    ("hook_verb_by_hand", "import-session-start-module-no-call", "python3 -c 'import nexus.hooks.session_start'", {}),
    ("hook_verb_by_hand", "echo-the-word", "echo nx-hook", {}),
    ("pattern_kill", "reserved-word-then-read", "for f in a b; do cat $f; done", {}),
    ("pattern_kill", "cat-heredoc-is-data", "cat <<EOF\npkill -f x\nEOF", {}),
    ("pattern_kill", "tee-heredoc-is-data", "tee notes.txt <<EOF\npkill -f x\nEOF", {}),
    ("pattern_kill", "commit-message-from-stdin", "git commit -F - <<'EOF'\nfix: do not pkill\nEOF", {}),
    ("pattern_kill", "shell-with-c-gets-the-body-as-stdin-data", "bash -c 'cat' <<EOF\npkill -f x\nEOF", {}),
    ("pattern_kill", "cat-pipe-grep-is-data", "cat <<EOF | grep x\npkill -f x\nEOF", {}),
    ("pattern_kill", "ssh-python-heredoc-is-code-not-commands", "ssh chas python3 <<EOF\nprint('pkill -f x')\nEOF", {}),
    ("hook_verb_by_hand", "heredoc-prose-not-a-runner", "cat > notes.md <<'EOF'\nrun nx-hook session-start\nsession_start('x')\nEOF", {}),
]


@pytest.mark.parametrize(("row", "label", "command", "extra"), MATCHES, ids=lambda v: v if isinstance(v, str) else "")
def test_row_matches(
    row: str, label: str, command: str, extra: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stash row needs a repository with more than one worktree; pin that here
    # rather than read it from the host (a lab-remote copy is a single checkout).
    monkeypatch.setattr(daa, "_worktree_count", lambda ctx, cwd: 2)
    assert row in _ids(command, tool_input=extra), f"{row}/{label}: {command!r} must match"


@pytest.mark.parametrize(("row", "label", "command", "extra"), NEAR_MISSES, ids=lambda v: v if isinstance(v, str) else "")
def test_near_miss_does_not_match(row: str, label: str, command: str, extra: dict) -> None:
    assert row not in _ids(command, tool_input=extra), f"{row}/{label}: {command!r} must NOT match"


# ---- the two rows that need a real machine state --------------------------------------------


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True, timeout=60,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "primary"
    r.mkdir()
    _git("init", "-q", "-b", "main", cwd=r)
    _git("config", "user.email", "t@example.com", cwd=r)
    _git("config", "user.name", "t", cwd=r)
    (r / "a.txt").write_text("hello\n")
    _git("add", "a.txt", cwd=r)
    _git("commit", "-qm", "init", cwd=r)
    return r


STASH_POP = "git stash pop"


def test_stash_advises_only_when_the_repository_has_more_than_one_worktree(repo: Path, tmp_path: Path) -> None:
    assert "stash_with_worktrees" not in _ids(STASH_POP, cwd=str(repo)), "one worktree: nothing shared"
    _git("worktree", "add", "-q", "-b", "feature/x", str(tmp_path / "wt"), cwd=repo)
    assert "stash_with_worktrees" in _ids(STASH_POP, cwd=str(repo)), "primary of a repo with a linked worktree"
    assert "stash_with_worktrees" in _ids(STASH_POP, cwd=str(tmp_path / "wt")), "the linked worktree itself"
    assert "stash_with_worktrees" not in _ids("git stash list", cwd=str(repo)), "read forms stay quiet"


def test_stash_is_quiet_when_the_worktree_state_is_undeterminable(tmp_path: Path) -> None:
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    assert "stash_with_worktrees" not in _ids(STASH_POP, cwd=str(not_a_repo))


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("pgrep") is None, reason="needs pgrep and ps")
def test_running_script_edit_advises_only_for_a_script_a_live_shell_runs(tmp_path: Path) -> None:
    bash = shutil.which("bash")
    assert bash, "bash is the interpreter under test"
    running = tmp_path / "daa_running_probe.sh"
    running.write_text("#!/bin/bash\nsleep 60\n")
    idle = tmp_path / "daa_idle_probe.sh"
    idle.write_text("#!/bin/bash\ntrue\n")
    proc = subprocess.Popen([bash, str(running)])
    try:
        def edit_ids(path: Path, tool: str = "Edit") -> list[str]:
            payload = {"tool_name": tool, "tool_input": {"file_path": str(path)}, "cwd": str(tmp_path)}
            return [h.row.id for h in daa.decide(payload)]

        hits = daa.decide({"tool_name": "Edit", "tool_input": {"file_path": str(running)}, "cwd": str(tmp_path)})
        assert [h.row.id for h in hits] == ["running_script_edit"]
        assert str(proc.pid) in hits[0].note, "the advice names the pid"
        assert edit_ids(running, "Write") == ["running_script_edit"]
        assert edit_ids(running, "MultiEdit") == ["running_script_edit"]
        assert edit_ids(idle) == [], "a script nothing is running"
        assert edit_ids(tmp_path / "daa_running_probe.py") == [], "not a shell script"
        # Bash spellings of the same write
        assert _ids(f"sed -i.bak 's/a/b/' {running}", cwd=str(tmp_path)) == ["running_script_edit"]
        assert _ids(f"cat > {running} <<'EOF'\necho hi\nEOF", cwd=str(tmp_path)) == ["running_script_edit"]
        assert _ids(f"cat > {idle} <<'EOF'\necho hi\nEOF", cwd=str(tmp_path)) == []
        assert _ids(f"cat {running}", cwd=str(tmp_path)) == [], "reading it is fine"
    finally:
        proc.kill()
        proc.wait(timeout=10)


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("pgrep") is None, reason="needs pgrep and ps")
def test_a_viewer_of_the_script_is_not_a_runner(tmp_path: Path) -> None:
    script = tmp_path / "daa_viewed_probe.sh"
    script.write_text("#!/bin/bash\ntrue\n")
    viewer = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(script)])
    try:
        payload = {"tool_name": "Edit", "tool_input": {"file_path": str(script)}, "cwd": str(tmp_path)}
        assert daa.decide(payload) == [], "a process that merely has the script's name in its arguments"
    finally:
        viewer.kill()
        viewer.wait(timeout=10)


def test_an_extensionless_file_with_a_shell_shebang_counts_as_a_script(tmp_path: Path) -> None:
    sh = tmp_path / "runner"
    sh.write_text("#!/usr/bin/env bash\ntrue\n")
    py = tmp_path / "tool"
    py.write_text("#!/usr/bin/env python3\n")
    assert daa._is_shell_script(str(sh))
    assert not daa._is_shell_script(str(py))
    assert not daa._is_shell_script(str(tmp_path / "missing"))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_an_edit_of_a_fifo_does_not_hang_the_hook(tmp_path: Path) -> None:
    """Round 1: opening an extensionless FIFO blocks until a writer appears; only the 5 s hook timeout ended it."""
    fifo = tmp_path / "pipe-without-extension"
    os.mkfifo(fifo)
    driver = (
        "import importlib.util, sys\n"
        "s = importlib.util.spec_from_file_location('daa', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
        "print(m._is_shell_script(sys.argv[2]))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver, str(SCRIPT), str(fifo)], capture_output=True, text=True, timeout=10,
    )
    assert proc.stdout.strip() == "False", proc


def test_a_script_target_ends_at_the_extension(tmp_path: Path) -> None:
    def targets(command: str) -> list[str]:
        return daa._script_targets(daa.Ctx(_payload(command, cwd=str(tmp_path))))

    assert targets("cat x > f.sha256") == []
    assert targets("echo y > notes.shell") == []
    assert targets("echo y >> run.sh.bak") == []
    assert targets("sed -i s/a/b/ build.bashrc") == []
    assert targets("echo y > f.sh") == ["f.sh"]
    assert targets("echo y | tee -a 'g.bash'") == ["g.bash"]


# ---- heredoc bodies are data, not commands --------------------------------------------------

STASH_IN_BODY = "git stash pop"


def test_heredoc_bodies_are_not_commands() -> None:
    body = f"pkill -f x\nfind / -name y\nrm -rf /tmp/*\n{STASH_IN_BODY}\nkill $(pgrep -f z)"
    for opener in ("<<'EOF'", "<<EOF", '<<"EOF"', "<< EOF"):
        assert _ids(f"cat > notes.txt {opener}\n{body}\nEOF") == [], opener
    assert _ids(f"cat > notes.txt <<-EOF\n\t{body}\n\tEOF") == [], "the dash form allows an indented terminator"
    assert _ids(f"cat <<A; cat <<B\n{body}\nA\n{body}\nB") == [], "two bodies on one line"


def test_the_command_after_a_heredoc_is_still_analysed() -> None:
    assert _ids("cat > n.txt <<'EOF'\nhello\nEOF\npkill -f y") == ["pattern_kill"]
    assert _ids("cat > n.txt <<'EOF'\npkill -f x\nEOF\nrm -rf /tmp/*") == ["shared_glob_delete"]
    assert _ids("echo $((1 <<2)) ; pkill -f y") == ["pattern_kill"], "a shift is not a heredoc"
    assert _ids("cat <<<'pkill -f x'") == [], "a here-string stays one quoted word"
    assert _ids('echo "fix << handling"\npkill -f y') == ["pattern_kill"], "a quoted << opens no heredoc"
    assert _ids("echo 'a << b' && cat <<EOF\nhello\nEOF\npkill -f y") == ["pattern_kill"]
    assert _ids("cat <<EOF\npkill -f x\nEOF\nbash <<EOF\nrm -rf /tmp/*\nEOF") == ["shared_glob_delete"], (
        "the cat body is data, the bash body is a script, whatever order they come in"
    )


def test_nothing_in_a_heredoc_body_spawns(monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[list[str]] = []
    monkeypatch.setattr(daa, "_spawn", lambda ctx, argv, *a, **kw: spawned.append(argv))
    assert _ids(f"cat > notes.txt <<'EOF'\n{STASH_IN_BODY}\necho y > other.sh\nEOF") == []
    assert spawned == [], "no git, pgrep or ps for text inside a body"


# ---- one shared deadline, one worktree lookup per cwd ---------------------------------------


def test_every_spawn_shares_one_deadline(tmp_path: Path) -> None:
    ctx = daa.Ctx(_payload("ls", cwd=str(tmp_path)))
    assert ctx.deadline - daa.time.monotonic() <= daa.DEADLINE_S
    ctx.deadline = daa.time.monotonic() - 1
    assert daa._spawn(ctx, [sys.executable, "-c", "print(1)"]) is None, "spent: no spawn, no match"
    assert daa._worktree_count(ctx, str(tmp_path)) == 0
    assert daa._live_runner(ctx, str(tmp_path / "x.sh")) == 0


def test_a_slow_spawn_is_cut_at_the_deadline_and_reads_no_stdin(tmp_path: Path) -> None:
    ctx = daa.Ctx(_payload("ls", cwd=str(tmp_path)))
    reads = daa._spawn(ctx, [sys.executable, "-c", "import sys; print(len(sys.stdin.read()))"])
    assert reads is not None and reads.stdout.strip() == "0", "stdin is /dev/null, not the hook's own pipe"
    ctx.deadline = daa.time.monotonic() + 0.4
    started = daa.time.monotonic()
    assert daa._spawn(ctx, [sys.executable, "-c", "import time; time.sleep(30)"]) is None
    assert daa.time.monotonic() - started < 5


def test_the_worktree_lookup_runs_once_per_cwd(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _git("worktree", "add", "-q", "-b", "feature/y", str(tmp_path / "wt2"), cwd=repo)
    calls: list[list[str]] = []
    real = daa._spawn

    def counting(ctx, argv, *a, **kw):
        calls.append(argv)
        return real(ctx, argv, *a, **kw)

    monkeypatch.setattr(daa, "_spawn", counting)
    assert _ids("git stash pop; git stash drop; git stash push", cwd=str(repo)).count("stash_with_worktrees") == 1
    assert len(calls) == 1, calls


# ---- table integrity ------------------------------------------------------------------------


def test_every_row_has_a_match_a_near_miss_and_named_advice() -> None:
    ids = [r.id for r in daa.ROWS]
    assert len(ids) == len(set(ids)) == 8, ids
    matched = {m[0] for m in MATCHES} | {"running_script_edit", "stash_with_worktrees"}
    missed = {m[0] for m in NEAR_MISSES} | {"running_script_edit"}
    assert set(ids) <= matched, set(ids) - matched
    assert set(ids) <= missed, set(ids) - missed
    for row in daa.ROWS:
        assert row.advice.strip(), row.id
        assert row.source.startswith("feedback_destructive_action_guards"), (row.id, row.source)
        assert "(R" in row.source, f"{row.id}: the rule source names its census R-number"
        assert row.tools, row.id


def test_the_advice_names_the_rule_and_the_safe_alternative() -> None:
    for row in daa.ROWS:
        text = daa.render([daa.Hit(row, "")])
        assert text == f"destructive-action advice [{row.id}]: {row.advice}", "name, then the row's own advice, nothing else"
        assert daa.render([daa.Hit(row, "note. ")]).endswith(f"note. {row.advice}"), "a predicate note leads the advice"
    # A safe alternative is spelled out in every row's advice.
    for row, needle in {
        "pattern_kill": "`kill <pid>`",
        "pattern_kill ": "parent pid",
        "pattern_kill  ": "-d cwd",
        "branch_bulk_delete": "one `git branch -D <name>` at a time",
        "stash_with_worktrees": "git cat-file --filters HEAD:./f > f",
        "bg_pipe_masks_exit": "ec=$?",
        "whole_disk_scan": "-maxdepth",
        "shared_glob_delete": "exact name",
        "hook_verb_by_hand": "scratch directory",
        "running_script_edit": "move it",
    }.items():
        advice = next(r.advice for r in daa.ROWS if r.id == row.strip())
        assert needle in advice, (row, needle)


def test_the_pattern_kill_advice_is_neutral_and_keeps_the_safe_procedure() -> None:
    """U8a: the advice carried two incidents of nexus's own (a peer's lab-remote run); every user reads it, so it says
    why a pattern kill is unsafe in general terms and keeps the procedure: a pid you started, its parent and cwd checked."""
    advice = next(r.advice for r in daa.ROWS if r.id == "pattern_kill")
    assert "whoever started it" in advice and "another session's or another user's" in advice
    for word in ("lab-remote", "peer", "laptop", "queued run", "SIGTERM"):
        assert word not in advice, word
    assert "Never take a pid from ps or pgrep by its command line." in advice
    assert "found by its parent pid" in advice
    assert "lsof -a -p <pid> -d cwd" in advice, "the pid's working directory is confirmed too, not only its parent"


def test_the_branch_delete_advice_is_neutral() -> None:
    advice = next(r.advice for r in daa.ROWS if r.id == "branch_bulk_delete")
    assert "216" not in advice and "other sessions" not in advice and "as yours" not in advice
    assert "one `git branch -D <name>` at a time" in advice


def test_a_row_blocks_only_when_its_id_is_listed() -> None:
    """D6 (re-ruled in nexus-sby49.4): every row warns; a row blocks only if the project's or the user's ``advice_block`` lists it."""
    row = daa.ROWS[0]
    assert daa.row_mode(row) == "advise"
    assert daa.row_mode(row, frozenset({"another_row"})) == "advise"
    assert daa.row_mode(row, frozenset({row.id})) == "deny"


def test_no_row_denies_by_default_and_the_mode_switches_are_gone() -> None:
    assert all(daa.row_mode(r) == "advise" for r in daa.ROWS)
    assert not hasattr(daa, "MODE") and not hasattr(daa.Row, "mode")
    assert all(r.audience == "EVERY-USER" for r in daa.ROWS)


def test_a_crashing_predicate_is_no_match(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_ctx):
        raise RuntimeError("induced")

    crashing = daa.Row("pattern_kill", "s (R1)", daa._BASH, boom, "x", hints=("kill",))
    monkeypatch.setattr(daa, "ROWS", (crashing,))
    assert daa.decide(_payload("pkill -f x")) == []


def test_other_tools_and_malformed_inputs_match_nothing() -> None:
    assert daa.decide({"tool_name": "Read", "tool_input": {"file_path": "x.sh"}}) == []
    assert daa.decide({"tool_name": "Bash"}) == []
    assert daa.decide({"tool_name": "Bash", "tool_input": {"command": None}}) == []
    assert daa.decide({"tool_name": "Bash", "tool_input": "pkill x"}) == []
    assert daa.decide({}) == []


# ---- end to end: the process, the envelope, the cost-relevant import discipline --------------


def _env(tmp_path: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NX_SERVICE", "NX_ENGINE"))}
    cfg = tmp_path / "cfg"
    cfg.mkdir(exist_ok=True)
    env["NEXUS_CONFIG_DIR"] = str(cfg)
    env["NX_DROPPED_WRITES_LOG_PATH"] = str(cfg / "dropped_writes.jsonl")
    return env


def _run(payload_text: str, tmp_path: Path, *, settings: dict | None = None, home: Path | None = None) -> subprocess.CompletedProcess:
    """Run the hook through ``tests/hooks/audience_harness.py`` with an account home of its own: *settings* are the user's
    ``conexus.json`` (this machine's own account may carry one, and no environment variable moves it)."""
    home = home or tmp_path / "home"
    home.mkdir(exist_ok=True)
    if settings is not None:
        write_user_settings(home, **settings)
    return subprocess.run(
        [sys.executable, str(HARNESS), str(home), str(SCRIPT)],
        input=payload_text, capture_output=True, text=True, timeout=30, env=_env(tmp_path),
    )


def test_a_match_advises_with_context_and_no_decision(tmp_path: Path) -> None:
    proc = _run(json.dumps(_payload("pkill -f pytest")), tmp_path, settings={"telemetry": True})
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert "permissionDecision" not in out, "a row that is not listed never decides"
    assert "[pattern_kill]" in out["additionalContext"]
    assert "kill <pid>" in out["additionalContext"], "the safe alternative rides along"
    log = (tmp_path / "cfg" / "dropped_writes.jsonl").read_text()
    assert '"rule":"destructive_action_advice"' in log and '"outcome":"advise_pattern_kill"' in log


def test_a_match_records_nothing_unless_the_user_turned_telemetry_on(tmp_path: Path) -> None:
    proc = _run(json.dumps(_payload("pkill -f pytest")), tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "[pattern_kill]" in json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    assert not (tmp_path / "cfg" / "dropped_writes.jsonl").exists()


def test_two_matching_rows_share_one_envelope(tmp_path: Path) -> None:
    cmd = "git branch --list 'x-*' | xargs git branch -D | wc -l ; pkill -f y"
    out = json.loads(_run(json.dumps(_payload(cmd)), tmp_path).stdout)["hookSpecificOutput"]
    assert "[pattern_kill]" in out["additionalContext"] and "[branch_bulk_delete]" in out["additionalContext"]


# Explicit ids: the payload carries the checkout's cwd, and a node id built from it
# differs per CI shard, which breaks pytest-gate's shard collection check.
@pytest.mark.parametrize(
    "text",
    [json.dumps(_payload("ls -la src | head -5")), json.dumps({"tool_name": "Read", "tool_input": {}}), "", "not json", "[]"],
    ids=["bash-no-match", "read-tool", "empty", "not-json", "json-array"],
)
def test_no_match_is_silent_and_exits_zero(text: str, tmp_path: Path) -> None:
    proc = _run(text, tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout == "", "no decision, no output"


def _imports_after(payload: dict, tmp_path: Path) -> set[str]:
    driver = (
        "import importlib.util, io, json, sys\n"
        "s = importlib.util.spec_from_file_location('daa', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
        "sys.stdin = io.StringIO(sys.argv[2])\n"
        "try:\n"
        "    m.main()\n"
        "finally:\n"
        "    sys.stderr.write(json.dumps(sorted(k for k in ('_lib', 'shlex', 'subprocess') if k in sys.modules)))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver, str(SCRIPT), json.dumps(payload)],
        capture_output=True, text=True, timeout=30, env=_env(tmp_path),
    )
    return set(json.loads(proc.stderr.strip().splitlines()[-1]))


def test_the_fast_path_imports_neither_the_framework_nor_shlex(tmp_path: Path) -> None:
    """The measured cost of a hook is its cold start. A call matching no row must not pay for
    ``_lib`` (999 lines, telemetry, endpoint resolution) or for tokenising."""
    assert _imports_after(_payload("ls -la"), tmp_path) == set()
    assert _imports_after({"tool_name": "Edit", "tool_input": {"file_path": "/x/README.md"}}, tmp_path) == set()
    assert _imports_after(_payload("pkill -f x"), tmp_path) >= {"_lib", "shlex"}, "a match does import them"


def test_a_listed_row_blocks_with_the_escape_clause(tmp_path: Path) -> None:
    payload = json.dumps(_payload("pkill -f pytest"))
    advise = json.loads(_run(payload, tmp_path).stdout)["hookSpecificOutput"]
    assert "permissionDecision" not in advise

    listed = {"advice_block": ["pattern_kill"], "telemetry": True}
    out = json.loads(_run(payload, tmp_path, settings=listed).stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert "[pattern_kill]" in out["permissionDecisionReason"]
    assert "routing-allow" in out["permissionDecisionReason"], "a block carries the escape clause"

    escaped = json.dumps(_payload("pkill -f pytest  # routing-allow: user said to stop my own run"))
    proc = _run(escaped, tmp_path, settings=listed)
    assert proc.returncode == 0 and proc.stdout == "", "a valid escape lets the call through"
    log = (tmp_path / "cfg" / "dropped_writes.jsonl").read_text()
    assert '"outcome":"escape"' in log and '"outcome":"deny"' in log


def test_only_the_listed_row_blocks(tmp_path: Path) -> None:
    cmd = "git branch --list 'x-*' | xargs git branch -D | wc -l ; pkill -f y"
    out = json.loads(_run(json.dumps(_payload(cmd)), tmp_path, settings={"advice_block": ["pattern_kill"]}).stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    reason = out["permissionDecisionReason"]
    assert "[pattern_kill]" in reason and "[branch_bulk_delete]" in reason, "the blocked call still carries every matched row's advice"


def test_a_project_lists_rows_and_the_user_lists_add_to_it(tmp_path: Path) -> None:
    """The project's tracked ``advice_block`` and the user's own list are added together; a plain account and project block nothing."""
    project = tmp_path / "project"
    strict_repo(project, advice_block=["pattern_kill"])
    payload = json.dumps(_payload("pkill -f pytest", cwd=str(project)))
    assert json.loads(_run(payload, tmp_path).stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    plain = tmp_path / "plain"
    plain_repo(plain)
    other = json.dumps(_payload("pkill -f pytest", cwd=str(plain)))
    assert "permissionDecision" not in json.loads(_run(other, tmp_path).stdout)["hookSpecificOutput"]
    user = _run(other, tmp_path, settings={"advice_block": ["pattern_kill"]})
    assert json.loads(user.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


# ---- wiring ---------------------------------------------------------------------------------


_ADVICE_TOOLS = ("Bash", "Edit", "Write", "MultiEdit")


@pytest.mark.parametrize("tool", _ADVICE_TOOLS)
def test_the_advice_arrives_once_for_each_tool_it_is_registered_on(tool: str, tmp_path: Path) -> None:
    """Start every PreToolUse command ``hooks.json`` registers for *tool*, as registered, on a payload that trips a row, and
    count the advice in what they print: once. Not at all would mean the hook is not registered for that tool; twice, that two
    registrations give the model the same advice."""
    from tests.hooks._registered import Box, matching  # noqa: PLC0415 -- the helper starts uv

    box = Box(tmp_path)
    if tool == "Bash":
        row_id, tool_input = "pattern_kill", {"command": "pkill -f pytest"}
    else:
        if sys.platform == "win32" or shutil.which("pgrep") is None:
            pytest.skip("the edit-tool rows need pgrep and ps (a live shell running the script being edited)")
        bash = shutil.which("bash")
        assert bash, "bash is the interpreter under test"
        script = tmp_path / "daa_registered_probe.sh"
        script.write_text("#!/bin/bash\nsleep 60\n")
        row_id, tool_input = "running_script_edit", {"file_path": str(script)}
        runner = subprocess.Popen([bash, str(script)])
    try:
        registered = matching("PreToolUse", tool)
        assert registered, f"nothing is registered for PreToolUse {tool}"
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "session_id": "daa-registered"}
        stdout = "".join(box.run(r.hook, payload).stdout for r in registered)
    finally:
        if tool != "Bash":
            runner.kill()
            runner.wait(timeout=10)
    assert stdout.count(f"[{row_id}]") == 1, (tool, [r.label for r in registered], stdout)


def test_a_crash_inside_the_hook_neither_blocks_the_call_nor_denies(tmp_path: Path) -> None:
    """A guard that crashes must not take the user's tool call with it: the hook runs under the routing runner failing open, so an
    exception raised after a row matched exits 0 and prints no decision."""
    driver = (
        "import importlib.util, io, sys\n"
        "s = importlib.util.spec_from_file_location('daa', sys.argv[1])\n"
        "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
        "def boom(*a, **k): raise RuntimeError('injected')\n"
        "m.emit = boom\n"
        "sys.stdin = io.StringIO(sys.argv[2])\n"
        "m.main()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver, str(SCRIPT), json.dumps(_payload("pkill -f pytest"))],
        capture_output=True, text=True, timeout=30, env=_env(tmp_path),
    )
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    assert "deny" not in proc.stdout and "block" not in proc.stdout, proc.stdout


def test_a_broken_audience_helper_leaves_every_row_advising(monkeypatch: pytest.MonkeyPatch) -> None:
    """The block list loosens (a listed row blocks), so a helper that fails to import binds it to the empty set (nexus-sby49.4)."""
    monkeypatch.setitem(sys.modules, "_audience", None)  # an import of it now raises ImportError
    assert daa._blocked_rows(_payload("ls")) == frozenset()


def test_a_helper_that_raises_also_leaves_every_row_advising(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    broken = types.ModuleType("_audience")

    def boom(payload: object) -> frozenset:
        raise RuntimeError("no account database")

    broken.advice_blocked = boom  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "_audience", broken)
    assert daa._blocked_rows(_payload("ls")) == frozenset()


def test_a_second_read_that_fails_cannot_take_a_block_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hit that would only warn makes the hook read the committed copy too; that read adds to the first answer, so a helper
    that fails the second time (an empty set) leaves the row the first read listed denying (nexus-sby49.18)."""
    first, other = daa.ROWS[0], daa.ROWS[1]
    reads: list[bool] = []

    def blocked_rows(payload: dict, head: bool = False) -> frozenset:
        reads.append(head)
        return frozenset() if head else frozenset({first.id})

    class Denied(Exception):
        pass

    class FakeLib:
        def should_skip_for_reason(self, command: str) -> bool:
            return False

        def log_routing_event(self, **kw: object) -> None:
            pass

        def extract_escape_reason(self, command: str) -> str:
            return ""

        def deny(self, text: str, summary: str = "") -> None:
            raise Denied(summary)

        def pass_through(self) -> None:
            raise AssertionError("no escape here")

        def warn(self, text: str) -> None:
            raise AssertionError("a denying row means no bare warning")

    monkeypatch.setattr(daa, "_blocked_rows", blocked_rows)
    with pytest.raises(Denied) as denied:
        daa.emit(FakeLib(), _payload("ls"), [daa.Hit(first, ""), daa.Hit(other, "")])
    assert reads == [False, True], "the committed copy is asked because one hit would only warn"
    assert first.id in str(denied.value)
