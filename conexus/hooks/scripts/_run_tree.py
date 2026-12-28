# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A hook's child run under a bound, and ended with everything it started (nexus-od6ju.3).

On Windows ``subprocess.run(timeout=)`` ends the direct child only, then reads its pipes without a limit. An installed
``nx`` there is a launcher ``.exe`` whose ``python.exe`` holds those pipes, so the call returns when the grandchild does,
not at the bound. Here the whole tree is ended first and the read that follows is bounded. POSIX is as
``subprocess.run`` does it: end the child, keep what had arrived, do not wait for anyone else.

Standard library only: a plugin hook script runs where the ``nexus`` package may not import.
"""
from __future__ import annotations

import os
import subprocess

import _exec_path

#: Seconds allowed for ``taskkill``, and then for the pipes to close once the tree is gone.
KILL_S = 5.0
DRAIN_S = 2.0


def _kill_tree(pid: int) -> None:
    """End *pid* and its descendants (Windows). ``taskkill`` is resolved off the working directory: a bare name is taken
    from it first."""
    taskkill = _exec_path.which_off_cwd("taskkill")
    if taskkill is None:
        return  # the direct child is still ended below
    try:
        subprocess.run([taskkill, "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=KILL_S, check=False)
    except (subprocess.SubprocessError, OSError):
        pass  # as above


def run(argv: list[str], *, timeout: float, cwd: str | None = None,
        env: dict[str, str] | None = None) -> "subprocess.CompletedProcess[str]":
    """``subprocess.run`` with text capture and a bound that holds. Raises ``subprocess.TimeoutExpired`` carrying what had
    arrived, and ``OSError`` when *argv* cannot start."""
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                            errors="replace", cwd=cwd, env=env)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as cut:
        if os.name != "nt":
            proc.kill()
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()
            raise
        _kill_tree(proc.pid)
        proc.kill()
        try:
            out, err = proc.communicate(timeout=DRAIN_S)
        except subprocess.TimeoutExpired:
            # Something outside the tree still holds a pipe. The reader threads are daemons and are left to it: closing a
            # pipe under a blocked read would block here instead.
            out, err = cut.stdout, cut.stderr
        raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err) from None
    except BaseException:
        proc.kill()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)
