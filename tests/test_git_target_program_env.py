# SPDX-License-Identifier: AGPL-3.0-or-later
"""The variables the subagent git guard refuses on the main checkout really make git run a program (RDR-260, nexus-h0krx.21).

``_git_target_tables.PROGRAM_ENV`` lists the environment variables whose assignment sends a read verb to a program the agent
named. Each name here is run against the real git in a scratch repository (never a nexus checkout): a marker file is the proof
that git ran the program, so a name that does nothing is a name the table should not carry, and a name the table carries with no
run here must say why it has none. The deny rows themselves are in ``tests/_git_target_cases_progenv.py``.
"""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

import pytest

_SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "conexus" / "hooks" / "scripts" / "routing"
sys.path.insert(0, str(_SCRIPTS))
import _git_target_tables as T  # noqa: E402

# Names with no run below, and why. Each is in the git documentation as running a program or reading config.
NOT_RUN: dict[str, str] = {
    "GIT_CONFIG": "read by `git config` only, which is off the allowlist; the guard lists it with the family",
    "GIT_ASKPASS": "needs a server that answers 401 to ask for a password; git(1) documents that it calls the program",
    "PAGER": "needs a terminal: git starts no pager when its output is not one (-p forces it, which the guard denies on its own)",
    "EDITOR": "git reads it only after GIT_EDITOR, core.editor and VISUAL, in an interactive commit; the guard has denied it since RDR-260",
}


pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in programs are sh scripts and the pager needs a pseudo-terminal")


@pytest.fixture()
def repo(tmp_path: pathlib.Path) -> pathlib.Path:
    r = tmp_path / "scratch-repo"
    r.mkdir()
    _git(r, {}, "init", "-q", "-b", "main")
    (r / "f.txt").write_text("one\n", encoding="utf-8")
    _git(r, {}, "add", "f.txt")
    _git(r, {}, "commit", "-q", "-m", "first")
    (r / "f.txt").write_text("two\n", encoding="utf-8")  # a change for diff to show
    return r


def _git(repo: pathlib.Path, extra: dict[str, str], *args: str, tty: bool = False) -> subprocess.CompletedProcess[str]:
    """Run git; with *tty* its standard output is a pseudo-terminal, the one case in which git starts a pager."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_TERMINAL_PROMPT": "0"})
    env.update(extra)
    if tty:
        import pty  # noqa: PLC0415 -- POSIX only; the tests that ask for a terminal skip on Windows

        master, slave = pty.openpty()
        try:
            return subprocess.run(["git", "-C", str(repo), *args], stdout=slave, stderr=subprocess.PIPE, text=True, env=env, timeout=30)
        finally:
            os.close(slave)
            os.close(master)
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, timeout=30)


def _script(tmp_path: pathlib.Path, name: str, marker: pathlib.Path) -> str:
    """An executable that writes *marker* and fails, so git stops at once."""
    p = tmp_path / name
    p.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _cases(tmp_path: pathlib.Path, marker: pathlib.Path) -> "dict[str, tuple[dict[str, str], tuple[str, ...]]]":
    prog = _script(tmp_path, "prog", marker)
    cfg = tmp_path / "gitconfig"
    cfg.write_text(f"[core]\n\tfsmonitor = {prog}\n", encoding="utf-8")
    exec_dir = tmp_path / "exec"
    exec_dir.mkdir()
    helper = exec_dir / "git-remote-foo"
    helper.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n", encoding="utf-8")
    helper.chmod(0o755)
    return {
        "GIT_CONFIG_COUNT": ({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": prog}, ("status",)),
        "GIT_CONFIG_KEY_0": ({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": prog}, ("status",)),
        "GIT_CONFIG_VALUE_0": ({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.fsmonitor", "GIT_CONFIG_VALUE_0": prog}, ("status",)),
        "GIT_CONFIG_PARAMETERS": ({"GIT_CONFIG_PARAMETERS": f"'core.fsmonitor'='{prog}'"}, ("status",)),
        "GIT_CONFIG_GLOBAL": ({"GIT_CONFIG_GLOBAL": str(cfg)}, ("status",)),
        "GIT_CONFIG_SYSTEM": ({"GIT_CONFIG_SYSTEM": str(cfg)}, ("status",)),
        "GIT_EXTERNAL_DIFF": ({"GIT_EXTERNAL_DIFF": prog}, ("diff",)),
        "GIT_PAGER": ({"GIT_PAGER": prog}, ("log",)),
        "GIT_EDITOR": ({"GIT_EDITOR": prog}, ("commit", "-q", "--allow-empty")),
        "GIT_SEQUENCE_EDITOR": ({"GIT_SEQUENCE_EDITOR": prog}, ("rebase", "-i", "--root", "--autostash")),
        "GIT_SSH": ({"GIT_SSH": prog}, ("ls-remote", "ssh://host.invalid/x")),
        "GIT_SSH_COMMAND": ({"GIT_SSH_COMMAND": prog}, ("ls-remote", "ssh://host.invalid/x")),
        "GIT_PROXY_COMMAND": ({"GIT_PROXY_COMMAND": prog}, ("ls-remote", "git://host.invalid/x")),
        "GIT_EXEC_PATH": ({"GIT_EXEC_PATH": str(exec_dir)}, ("ls-remote", "foo://host.invalid/x")),
    }


RUN_NAMES = (
    "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_EXTERNAL_DIFF", "GIT_PAGER", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_PROXY_COMMAND", "GIT_EXEC_PATH",
)


def test_every_table_name_has_a_run_or_a_reason(tmp_path: pathlib.Path) -> None:
    names = set(T.PROGRAM_ENV)
    runs = set(_cases(tmp_path, tmp_path / "m"))
    assert runs == set(RUN_NAMES)
    uncovered = sorted(names - runs - set(NOT_RUN))
    assert not uncovered, f"names in the table with neither a real-git run nor a reason: {uncovered}"
    assert not sorted(set(NOT_RUN) - names), "a reason for a name the table does not carry"
    assert all(any(n.startswith(p) for n in runs) for p in T.PROGRAM_ENV_PREFIXES), "each prefix has a run"


@pytest.mark.parametrize("name", RUN_NAMES)
def test_the_variable_makes_real_git_run_the_program(name: str, repo: pathlib.Path, tmp_path: pathlib.Path) -> None:
    marker = tmp_path / "ran"
    extra, argv = _cases(tmp_path, marker)[name]
    done = _git(repo, extra, *argv, tty=name == "GIT_PAGER")
    assert marker.exists(), f"{name}: git did not run the program (exit {done.returncode}): {done.stderr[:300]}"
    # and the table names it (or its family), so the guard denies it on the main checkout
    assert T.is_program_env(name), f"{name} makes git run a program and the table does not carry it"


def test_without_the_variable_git_runs_no_program(repo: pathlib.Path, tmp_path: pathlib.Path) -> None:
    """The control: the same commands with nothing set leave no marker, so the marker above is the variable's doing."""
    marker = tmp_path / "ran"
    _cases(tmp_path, marker)
    for argv in (("status",), ("diff",), ("ls-remote", "foo://host.invalid/x")):
        _git(repo, {}, *argv)
    assert not marker.exists()


def test_the_unrelated_variables_are_not_in_the_table() -> None:
    for name in ("LC_ALL", "GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS", "GIT_AUTHOR_NAME", "HOME", "TZ", "GIT_CONFIG_NOSYSTEM"):
        assert not T.is_program_env(name), name
