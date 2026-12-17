# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/push_check_gate.py
# class: A
"""The text of the push gate's two heavy proofs: how to make one, the re-push line that carries it, the line an accepted one prints.

Moved out of ``scripts/push_check_gate.py`` (nexus-zzbtl) when that file reached its 1,500-line cap, with no change of behaviour: the
gate imports the names below and keeps them as its own attributes (``gate.proof_steps``, ``gate.repush_line``, ``gate.WRITE_SEAM_TESTS``
and the rest), so the refusals, ``--plan`` and the tests read them where they always did. A proof of a leg is the status file
``scripts/watched_pytest.py --status`` writes; judging one stays in the gate.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

#: The tests the write-seam proof runs (ci.yml's write-seam-gate job).
WRITE_SEAM_TESTS = (
    "tests/db/test_write_seam_gate_integration.py",
    "tests/db/test_http_combined_query_integration.py",
)
FAST_MARKERS = "not integration and not slow"
#: The docs-readers marker CI runs: a selected file's class-A tests (RDR-258 report mode) run in test-class-a-report instead.
DOCS_READERS_MARKERS = f"{FAST_MARKERS} and not class_a"

#: The file name each proof leg's status file takes in the recipes and the re-push line.
PROOF_FILES = {"docs-readers": "docs.json", "write-seam": "seam.json", "stress-new-tests": "stress.json"}


def proof_steps(leg: str, files: list[str], tip: str) -> list[tuple[str, str, str]]:
    """How to produce the proof of *leg*, as ``(where, command, note)`` for each of three steps: (a) warms lab-remote's copy of the
    clean worktree on chas, (b) builds the jar in that very copy over ssh, (c) runs pytest through lab-remote against the same copy,
    which keeps the jar. Both legs need the jar: the write-seam boots it, the docs readers use the engine substrate. AGENTS.md rule 13:
    only the engine build runs unwrapped, as ``scripts/build-gate-jar.sh --lab-run <class>``; the Python run goes through lab-remote,
    under lab-run. The docs readers run in parallel (``-n auto``, which a lab-run grant caps; the proof accepts it); the write-seam
    boots one engine and stays serial."""
    if leg == "docs-readers":
        status, env, pytest = "docs.json", "", f"-n auto -o addopts= -m \"{DOCS_READERS_MARKERS}\" {' '.join(files)}"
    else:
        status, env, pytest = "seam.json", "env NX_REQUIRE_SERVICE_JAR=1 ", f"-o addopts= -m integration {' '.join(WRITE_SEAM_TESTS)}"
    return [
        (f"from a clean worktree at {tip[:12]}", "lab-remote --host chas! -c lab-s -- true",
         "it warms the copy; it prints the copy's path as `lab-remote: chas lab-s in <path>`, under nxtest's home"),
        ("ssh nxtest@chas, cd into that copy (the path the first step printed), then", "scripts/build-gate-jar.sh --lab-run lab-m", ""),
        ("from the laptop, in the same worktree",
         f"lab-remote --host chas! -c lab-m --fetch {status} -- {env}python3 scripts/watched_pytest.py --status {status} -- uv run pytest {pytest}", ""),
    ]


def proof_commands(leg: str, files: list[str], tip: str) -> str:
    """The three steps of :func:`proof_steps` as the one paragraph a refusal prints."""
    steps = "   ".join(f"({letter}) {where}: {command}{f'   ({note})' if note else ''}"
                      for letter, (where, command, note) in zip("abc", proof_steps(leg, files, tip)))
    return ("three steps on chas (AGENTS.md rule 13: only the engine build runs unwrapped; the pytest run goes through lab-remote). "
            + steps)


def repush_line(prefix: str, suffix: str, legs: list[str]) -> str:
    """The push command again with a ``--proof`` for each leg in *legs*, between the flags (*prefix*) and the shas (*suffix*)."""
    proofs = " ".join(f"--proof {PROOF_FILES[leg]}" for leg in legs)
    return " ".join(part for part in (prefix, proofs, suffix) if part)


def proof_line(leg: str, proof: dict, path: Path) -> str:
    """The summary line of an accepted proof: its tree, when it started, how long it ran and where, which the push record
    carries too. A field the status file does not have is ``unknown``, never invented."""
    started, elapsed = proof.get("started_at"), proof.get("elapsed_s")
    when = (datetime.fromtimestamp(float(started), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if isinstance(started, (int, float)) else "unknown")
    seconds = str(round(float(elapsed))) if isinstance(elapsed, (int, float)) else "unknown"
    host = re.sub(r"\s+", "_", str(proof.get("host") or "unknown").strip()) or "unknown"
    return (f"PUSH_PROOF_ACCEPTED {leg} tree={str(proof.get('tree', ''))[:12]} started_at={when} elapsed_s={seconds} "
            f"host={host} file={path.name}")
