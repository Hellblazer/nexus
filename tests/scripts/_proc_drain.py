# SPDX-License-Identifier: AGPL-3.0-or-later
"""Drain a spawned process's text stdout on a thread, so a test can wait for one line and still get all of it."""
from __future__ import annotations

import subprocess
import threading


class Drain(threading.Thread):
    """Reads ``proc.stdout`` to EOF from the moment it is constructed.

    Not readline on the pipe followed by ``communicate(timeout=...)``: with a timeout, communicate reads
    the raw fd and loses whatever the readline had buffered past the line it returned."""

    def __init__(self, proc: subprocess.Popen[str]) -> None:
        super().__init__(daemon=True)
        self.proc = proc
        self._lines: list[str] = []
        self._done = False
        self._cond = threading.Condition()
        self.start()

    def run(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            with self._cond:
                self._lines.append(line)
                self._cond.notify_all()
        with self._cond:
            self._done = True
            self._cond.notify_all()

    def text(self) -> str:
        with self._cond:
            return "".join(self._lines)

    def wait_for(self, needle: str, timeout: float) -> bool:
        """True once a line holding *needle* was printed; False at EOF, or after *timeout* without one."""

        def seen() -> bool:
            return any(needle in line for line in self._lines)

        with self._cond:
            self._cond.wait_for(lambda: seen() or self._done, timeout)
            return seen()

    def output(self, timeout: float) -> str:
        """Everything the process printed, once it has exited (``timeout`` bounds the exit and the drain)."""
        self.proc.wait(timeout=timeout)
        self.join(timeout)
        return self.text()
