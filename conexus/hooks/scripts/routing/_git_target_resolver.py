# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where a directory sits relative to the session repository's primary checkout (RDR-260 Decision 1).

A directory is **the primary** when git says its common dir is the session repository's common dir and its git dir
equals that common dir; **a linked worktree** when the common dir matches and the git dir is under
``<common>/worktrees/``; **elsewhere** otherwise. Path prefixes are never compared, except to put a path inside the
common ``.git`` directory itself in the primary (git exits 128 there). Every path goes through ``realpath`` first, so a
symlink to the primary is the primary.

Every spawn has a timeout of at most 1.5 seconds and draws on one budget for the whole rule; when the budget is spent,
or a spawn cannot be started, :class:`SpawnFailed` is raised and the rule fails closed. The environment of each spawn
has no ``GIT_*`` variable. Stdlib only.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

#: Each git spawn, at most.
SPAWN_TIMEOUT_S = 1.5
#: The whole rule's budget on POSIX. On Windows the guard derives it from the measured start-up (``windows_budget``).
TOTAL_BUDGET_S = 3.0
#: The hook's start-up p95 on native Windows (uv, the interpreter, the guard's imports, one ``ls`` command): MEASURED 269 ms on qwent,
#: 2026-11-29 (15 runs, ``tests/test_git_target_unit.py`` latency test with -s), rounded up to 0.3 s. The rule's total budget is
#: 4 s less this (3.7 s), floor 1.5 s, and the guard also never takes more than what is left of its own 4 s deadline.
WINDOWS_START_P95_S = 0.3
WINDOWS_BUDGET_FLOOR_S = 1.5


class SpawnFailed(Exception):
    """A git spawn failed, timed out, or the budget ran out. The step is named in the message."""


def windows_budget(startup_p95_s: float = WINDOWS_START_P95_S) -> float:
    """The rule's total budget on native Windows: 4 seconds less the hook's measured start-up, with a floor."""
    return max(WINDOWS_BUDGET_FLOOR_S, 4.0 - startup_p95_s)


class Budget:
    def __init__(self, total_s: float) -> None:
        self.deadline = time.monotonic() + total_s

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def spawn_timeout(self, step: str) -> float:
        left = self.remaining()
        if left < 0.05:
            raise SpawnFailed("the time budget ran out before " + step)
        return min(SPAWN_TIMEOUT_S, left)


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"  # git's messages are read below ("not a git repository"); a translation would not match
    env.pop("LANGUAGE", None)
    return env


def _real(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


class GitResolver:
    """Reads the session repository's layout. One instance per verdict; answers are cached for its lifetime."""

    def __init__(self, session_dirs: "list[str]", budget: Budget) -> None:
        self.budget = budget
        self._common: "str | None" = None
        self._primary: "str | None" = None
        self._session_dirs = session_dirs
        self._session_done = False
        self._classes: dict[str, str] = {}
        self._lists: dict[str, dict[str, list[str]]] = {}
        self._git: "str | None" = None

    def _ensure(self) -> None:
        """Find the session repository on first use, so a command that never reaches a row starts no process."""
        if self._session_done:
            return
        self._session_done = True
        for d in self._session_dirs:
            if d and os.path.isdir(d) and self._find_session(d):
                break

    @property
    def common(self) -> "str | None":
        self._ensure()
        return self._common

    @property
    def primary(self) -> "str | None":
        self._ensure()
        return self._primary

    # -- spawning ------------------------------------------------------------------------------------------------

    def run(self, cwd: str, *args: str, step: str = "git") -> "subprocess.CompletedProcess[str] | None":
        """Run git in *cwd*. None when git ran and exited non-zero (or *cwd* is not a directory, where no command can run);
        :class:`SpawnFailed` when it could not run."""
        done = self._run_raw(cwd, *args, step=step)
        return done if done is not None and done.returncode == 0 else None

    def rev_parse(self, cwd: str, *args: str, step: str) -> "subprocess.CompletedProcess[str] | None":
        """``git rev-parse <args>`` in the existing directory *cwd*: the process on success, None when *cwd* is in no
        repository ("not a git repository"). Any other failure (exit 128 for dubious ownership or a corrupt repository, any
        other exit code) is :class:`SpawnFailed`: a directory that exists and that git refuses is not "elsewhere"."""
        done = self._run_raw(cwd, "rev-parse", *args, step=step)
        if done is None:
            return None
        if done.returncode == 0:
            return done
        err = done.stderr or ""
        if done.returncode == 128 and "not a git repository" in err:
            return None
        first = (err.strip().splitlines() or [""])[0][:60]
        raise SpawnFailed(f"git refused the directory ({step}): exit {done.returncode} {first}".strip())

    def _run_raw(self, cwd: str, *args: str, step: str) -> "subprocess.CompletedProcess[str] | None":
        if not os.path.isdir(cwd):
            return None
        try:
            if self._git is None:
                import _exec_path  # noqa: PLC0415 -- the hooks directory is on sys.path

                self._git = _exec_path.which_off_cwd("git") or ""
            if not self._git:
                raise SpawnFailed("git was not found (" + step + ")")
            done = subprocess.run(
                [self._git, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args],
                cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=self.budget.spawn_timeout(step), env=_git_env(),
            )
        except SpawnFailed:
            raise
        except subprocess.TimeoutExpired as exc:
            raise SpawnFailed("git timed out (" + step + ")") from exc
        except Exception as exc:  # noqa: BLE001 -- any failure to run git is a failure path
            raise SpawnFailed("git could not be run (" + step + "): " + type(exc).__name__) from exc
        return done

    # -- the session repository -----------------------------------------------------------------------------------

    def _find_session(self, directory: str) -> bool:
        done = self.rev_parse(directory, "--path-format=absolute", "--git-dir", "--git-common-dir", step="session repository")
        if done is None:
            return False
        lines = done.stdout.splitlines()
        if len(lines) < 2:
            return False
        self._common = _real(lines[1].strip())
        self._primary = os.path.dirname(self._common)
        return True

    @property
    def has_session(self) -> bool:
        return self.common is not None

    # -- classification -------------------------------------------------------------------------------------------

    def _nearest(self, path: str) -> str:
        real = os.path.realpath(path)
        while real and not os.path.isdir(real):
            parent = os.path.dirname(real)
            if parent == real:
                break
            real = parent
        return real

    def classify(self, path: str) -> str:
        """``primary``, ``worktree``, ``elsewhere`` (a repository that is not the session's, or none), or ``repo`` when
        there is no session repository and *path* is in one. Raises :class:`SpawnFailed`."""
        anc = self._nearest(path)
        if anc in self._classes:
            return self._classes[anc]
        verdict = self._classify(anc)
        self._classes[anc] = verdict
        return verdict

    def _classify(self, anc: str) -> str:
        norm = os.path.normcase(anc)
        if self.common is not None and _inside(norm, self.common):
            return "primary"
        # No --show-toplevel: it exits 128 ("must be run in a work tree") in a bare repository and in a repository's own .git
        # directory, which are classified by their git dir all the same. Dubious ownership and the rest still fail closed.
        done = self.rev_parse(anc, "--path-format=absolute", "--git-dir", "--git-common-dir", step="classify " + anc)
        if done is None:
            return "elsewhere"
        lines = done.stdout.splitlines()
        if len(lines) < 2:
            return "elsewhere"
        git_dir, common = _real(lines[0].strip()), _real(lines[1].strip())
        if self.common is None:
            return "repo"
        if common != self.common:
            return "elsewhere"
        if git_dir == common:
            return "primary"
        if _inside(git_dir, common + os.sep + "worktrees"):
            return "worktree"
        return "elsewhere"

    def classify_gitdir(self, path: str) -> str:
        """A ``--git-dir`` / ``GIT_DIR`` value: the primary's common dir, a worktree's git dir, or neither."""
        real = _real(path)
        if self.common is None:
            return "repo" if os.path.isdir(real) else "elsewhere"
        if real == self.common:
            return "primary"
        if _inside(real, self.common + os.sep + "worktrees"):
            return "worktree"
        if _inside(real, self.common):
            return "primary"
        return "elsewhere"

    # -- reads for rows B -----------------------------------------------------------------------------------------

    def current_branch(self, directory: str) -> str:
        done = self.run(directory, "branch", "--show-current", step="current branch")
        return done.stdout.strip() if done else ""

    def checked_out(self, directory: str) -> dict[str, list[str]]:
        """``{branch name: [worktree paths]}`` from ``git worktree list --porcelain`` run in *directory*."""
        key = os.path.realpath(directory)
        if key in self._lists:
            return self._lists[key]
        done = self.run(directory, "worktree", "list", "--porcelain", step="worktree list")
        out: dict[str, list[str]] = {}
        path = ""
        for line in (done.stdout.splitlines() if done else []):
            if line.startswith("worktree "):
                path = line[len("worktree "):]
            elif line.startswith("branch "):
                ref = line[len("branch "):]
                out.setdefault(ref.removeprefix("refs/heads/"), []).append(path)
        self._lists[key] = out
        return out

    def worktree_config_on(self, directory: str) -> bool:
        done = self.run(directory, "config", "--get", "extensions.worktreeconfig", step="worktree config")
        return bool(done and done.stdout.strip().lower() in ("true", "1", "yes", "on"))

    def top_of(self, directory: str) -> str:
        done = self.run(directory, "rev-parse", "--path-format=absolute", "--show-toplevel", step="top level")
        return _real(done.stdout.strip()) if done and done.stdout.strip() else _real(directory)


def sys_platform_is_windows() -> bool:
    return sys.platform == "win32"
