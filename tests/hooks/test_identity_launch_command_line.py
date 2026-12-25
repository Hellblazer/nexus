# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SessionStart hook's read of how Claude was launched, against real processes: the only source of a ``-n`` seat
claim, so the reader itself is run here (nexus-fban1). In ``tests/hooks/`` so the Windows job runs it too."""
from __future__ import annotations

import contextlib
import subprocess
import sys
from collections.abc import Iterator

import pytest

from nexus.hooks.identity_bind import launch_name_of
from nexus.identity.holder import Processes

_CHILD = "import time; print('up', flush=True); time.sleep(120)"


@contextlib.contextmanager
def _launched(*args: str) -> Iterator[int]:
    """A real child whose argv ends with *args*, up by the time its pid is handed out."""
    child = subprocess.Popen([sys.executable, "-c", _CHILD, *args], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "up"
        yield child.pid
    finally:
        child.kill()
        child.communicate(timeout=30)


@pytest.mark.parametrize(("args", "name"), [
    (("-n", "board keeper"), "board keeper"),                  # one argument holding a space: read whole
    (("--name=halcyon",), "halcyon"),
    (("-p", "kubectl -n board-keeper get pods"), None),        # a prompt is one argument, whatever words it holds
    (("--resume", "abc"), None),
])
def test_the_name_a_real_process_was_launched_with(args: tuple[str, ...], name: str | None) -> None:
    with _launched(*args) as pid:
        assert launch_name_of(Processes(), pid) == (name, True)


def test_a_process_that_is_gone_has_unreadable_arguments() -> None:
    with _launched("-n", "seat") as pid:
        pass
    assert launch_name_of(Processes(), pid) == (None, False)
