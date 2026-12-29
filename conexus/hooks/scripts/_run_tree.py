# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Hal Hildebrand. All rights reserved.
"""A hook's child run under a bound, and ended with everything it started (nexus-od6ju.3).

On Windows ``subprocess.run(timeout=)`` ends the direct child only, then reads its pipes without a limit. An installed
``nx`` there is a launcher ``.exe`` whose ``python.exe`` holds those pipes, so the call returns when the grandchild does,
not at the bound. Here the whole tree is ended and the read that follows is bounded, both inside the caller's bound. POSIX
is as ``subprocess.run`` does it: end the child and do not wait for anyone else.

The pipes are read here, on threads, so what had arrived is kept when a pipe is still held after the kill. The
``TimeoutExpired`` of ``communicate`` carries no output on Windows.

Standard library only: a plugin hook script runs where the ``nexus`` package may not import.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time

import _exec_path

#: Most seconds ``taskkill`` may take, and then the pipes to close once the tree is gone.
KILL_S = 5.0
DRAIN_S = 2.0
#: On Windows the end of the caller's bound is kept for ending the tree: this much, or a quarter of a short bound.
RESERVE_S = 1.5
#: What ``taskkill`` and the read get when the bound is already spent.
MIN_KILL_S = 1.0
MIN_DRAIN_S = 0.2


class _Pipe:
    """One of the child's pipes, read on a daemon thread into a buffer. The thread closes the pipe at its end: closing it
    from outside while a read is blocked on it would block too."""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._chunks: list[bytes] = []
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        try:
            while chunk := self._stream.read(65536):
                self._chunks.append(chunk)
            self._stream.close()
        except (OSError, ValueError):
            pass

    def ended(self, deadline: float) -> bool:
        """True when everything that will ever be written has been read; waits until *deadline* at most."""
        self._thread.join(max(0.0, deadline - time.monotonic()))
        return not self._thread.is_alive()

    def text(self) -> str:
        """What has arrived, as ``text=True`` would give it."""
        return b"".join(list(self._chunks)).decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")


def _kill_tree(pid: int, timeout: float) -> None:
    """End *pid* and its descendants (Windows). ``taskkill`` is resolved off the working directory: a bare name is taken
    from it first. Its own output is not read, so nothing it starts can hold this call."""
    taskkill = _exec_path.which_off_cwd("taskkill")
    if taskkill is None:
        return  # the direct child is still ended below
    try:
        subprocess.run([taskkill, "/T", "/F", "/PID", str(pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except (subprocess.SubprocessError, OSError):
        pass  # as above


def run(argv: list[str], *, timeout: float, cwd: str | None = None, env: dict[str, str] | None = None,
        stdin: int = subprocess.DEVNULL, creationflags: int = 0) -> "subprocess.CompletedProcess[str]":
    """``subprocess.run`` with UTF-8 text capture and a bound that holds: the call is over within *timeout*, on Windows
    including the end of the child's tree. Raises ``subprocess.TimeoutExpired`` carrying what had arrived, and ``OSError``
    when *argv* cannot start."""
    end = time.monotonic() + timeout
    windows = os.name == "nt"
    child_s = timeout - min(RESERVE_S, timeout / 4) if windows else timeout
    proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, cwd=cwd, env=env,
                            creationflags=creationflags)
    pipes = (_Pipe(proc.stdout), _Pipe(proc.stderr))
    try:
        child_end = time.monotonic() + child_s
        proc.wait(timeout=child_s)
        if not all(pipe.ended(child_end) for pipe in pipes):
            raise subprocess.TimeoutExpired(argv, timeout)
    except subprocess.TimeoutExpired:
        if windows:
            _kill_tree(proc.pid, min(KILL_S, max(MIN_KILL_S, end - time.monotonic())))
        proc.kill()
        proc.wait()
        drained = time.monotonic() + (min(DRAIN_S, max(MIN_DRAIN_S, end - time.monotonic())) if windows else MIN_DRAIN_S)
        for pipe in pipes:
            pipe.ended(drained)
        raise subprocess.TimeoutExpired(argv, timeout, output=pipes[0].text(), stderr=pipes[1].text()) from None
    except BaseException:
        proc.kill()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, pipes[0].text(), pipes[1].text())
