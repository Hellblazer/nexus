# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read back what scripts/claude-restart-sessions types into a pane to launch a session (nexus-qu0om).

The pane is typed `. <file>`, never the launch command itself. These stand in for the pane's shell in a fake tmux:
they take the command out of the file and remove the file, as sourcing it would, so restart() sees its line run.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any


def launched_command(crs: Any, line: str) -> str:
    """The command the typed launch line runs. Strict: anything but `. <file under LAUNCH_DIR>` fails."""
    words = shlex.split(line) if line.startswith(". ") else []
    assert len(words) == 2, f"not a launch line: {line[:200]!r}"
    path = Path(words[1])
    assert path.parent == crs.LAUNCH_DIR, f"not under LAUNCH_DIR: {path}"
    removal, flush, cmd = path.read_text(encoding="utf-8", errors="surrogateescape").split("\n", 2)
    assert removal == f"command rm -f {shlex.quote(str(path))}", removal
    assert "tcflush" in flush, flush
    path.unlink()
    return cmd.removesuffix("\n")


def typed_command(crs: Any, line: str) -> str:
    """For a fake that sees every literal send: a launch line is read back as its command, other text (`/restart`)
    is returned as typed, and a launch command typed raw fails."""
    if line.startswith(". "):
        return launched_command(crs, line)
    assert not line.startswith("cd "), f"a launch command was typed raw ({len(line)} characters): {line[:200]!r}"
    return line


def read_call(crs: Any, args: tuple) -> tuple:
    """A fake's tmux argv with a literal send's text read back through typed_command."""
    return (*args[:-1], typed_command(crs, args[-1])) if "-l" in args else args
