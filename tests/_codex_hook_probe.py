# SPDX-License-Identifier: AGPL-3.0-or-later
"""The command hook of the Codex hook lab (tests/_codex_hook_harness.py): record the payload, print a canned response.

Usage: ``_codex_hook_probe.py <Event> <dir>``. It appends the one-line stdin JSON to ``<dir>/<Event>.in.jsonl`` and writes
the text of ``<dir>/<Event>.out`` to stdout when that file exists. Standard library only.
"""
import pathlib
import sys

event, directory = sys.argv[1], pathlib.Path(sys.argv[2])
raw = sys.stdin.read()
with (directory / f"{event}.in.jsonl").open("a", encoding="utf-8") as record:
    record.write(" ".join(raw.split("\n")) + "\n")
canned = directory / f"{event}.out"
if canned.exists():
    once = directory / f"{event}.once"
    sys.stdout.write(canned.read_text(encoding="utf-8"))
    if once.exists():
        canned.unlink()
        once.unlink()
