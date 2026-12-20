# SPDX-License-Identifier: AGPL-3.0-or-later
"""The capture hook of tests/_codex_guard_lab.py: append the PreToolUse payload Codex sent to ``<dir>/PreToolUse.jsonl``. Standard library only."""
import pathlib
import sys

raw = sys.stdin.read()
with (pathlib.Path(sys.argv[1]) / "PreToolUse.jsonl").open("a", encoding="utf-8") as record:
    record.write(" ".join(raw.split("\n")) + "\n")
