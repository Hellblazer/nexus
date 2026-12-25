"""SPDX-License-Identifier: AGPL-3.0-or-later

Which command lines ``scripts/score_continuations.py`` counts as changing something (nexus-wxwk3). The answer dates the
first change of a restarted session and decides which lines of an over-long extract are kept.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "score_continuations.py"


def _load():
    loader = importlib.machinery.SourceFileLoader("score_continuations_change_under_test", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.modules[loader.name] = module  # dataclass looks its module up
    loader.exec_module(module)
    return module


sc = _load()

CHANGES = [
    "gh pr merge 805 --squash",
    "gh pr create --fill",
    "gh run rerun 123 --failed",
    "ssh chas 'uptime'",
    "cd /r && /usr/bin/ssh nxtest@chas true",
    "lab-remote -c lab-s -- uv run pytest",
    "/usr/local/bin/lab-run -c lab-m -- make",
    "bd dolt push",
    "bd close nexus-abc --reason done",
    "bd create --title x",
    "bd update nexus-abc --claim",
    "nx store put - --collection x",
    "nx dt index --uuid 1234",
    "nx index repo /r",
    "rm -rf build",
    "rm -v -fR build",
    "rm -r -f build",
    "git -C /r branch -D old",
    "git merge --ff-only origin/develop",
    "git rebase origin/develop",
    "git tag v1.2.3",
]
LOOKS = [
    "gh pr view 805",
    "gh run view 123",
    "cat ~/.ssh/config",
    "ssh-add -l",
    "bd show nexus-abc",
    "nx store get abc",
    "nx search 'nx index'",
    "rm notes.txt",
    "rm -f notes.txt",
    "git merge-base HEAD develop",
    "git branch -a",
    "git log --merges",
    "grep -rn 'git merge' docs",
]


@pytest.mark.parametrize(("command", "changes"), [(c, True) for c in CHANGES] + [(c, False) for c in LOOKS])
def test_whether_a_command_line_counts_as_a_change(command: str, changes: bool) -> None:
    assert sc._tool_action(0.0, "Bash", {"command": command}).change is changes
