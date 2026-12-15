# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.8; scripts/stress_new_tests.py, scripts/push_check_gate.py
# class: A
"""The push gate's ``stress-new-tests`` leg (nexus-zzbtl.8): REPORT MODE only, it never refuses a push.

A push that adds or changes ``test_*.py`` files should carry a proof that ``scripts/stress_new_tests.py`` ran them 25 times under
load with the signal fence in fail mode and passed the CI-shaped pass, on the tip's tree. When it does not,
``PUSH_CHECK_REPORT stress-new-tests ...`` names the command that produces it. The leg is in ``push_check_gate.py``'s ``run_gate``
(one call) and not in its ``ORDER``: it has no refusal token and no ``--skip-stress-new-tests`` flag, because nothing here refuses.
Anything this leg cannot read (a bad ref, an unreadable proof) is a ``PUSH_CHECK_NOTE``, never an error and never a refusal.

Promoting it to blocking is the owner's (release) decision, later; the proof format and the selection are already what a block needs.
"""
from __future__ import annotations

from pathlib import Path

import stress_new_tests as stress

LEG = "stress-new-tests"
PROOF_NAME = "stress.json"
MAX_NAMED_FILES = 5


def produce_command(base: str, tip: str) -> str:
    return (f"lab-remote -c lab-4c8g --fetch {PROOF_NAME} -- uv run python scripts/stress_new_tests.py --base {base} --tip {tip[:12]} "
            f"--proof {PROOF_NAME}")


def report(repo: Path, base: str, tip: str, tree_sha: str, proofs: list[tuple[Path, object]], out, err) -> bool:
    """Print the leg's report line for the outbound range ``base..tip`` and return True when it reported (the push goes on either way).

    Nothing is printed for a range that adds or changes no test file. A proof among *proofs* (the gate's ``--proof`` files, already
    parsed) that :func:`stress_new_tests.proof_problem` accepts for *tree_sha* is noted on *err* and silences the report; every proof
    that was rejected is named with its reason in the report. Never raises."""
    try:
        files = stress.select_test_files(repo, base, tip)
        if not files:
            return False
        rejected: list[str] = []
        for path, proof in proofs:
            problem = stress.proof_problem(proof, tree_sha, files)
            if problem is None:
                proof = proof if isinstance(proof, dict) else {}
                print(f"PUSH_CHECK_NOTE {LEG} proof {path.name} accepted: {proof.get('runs')} run(s) under {proof.get('burners')} burner(s), "
                      f"fence {proof.get('fence')}, {len(files)} test file(s), tree {tree_sha[:12]}", file=err)
                return False
            if isinstance(proof, dict) and proof.get("kind") == stress.PROOF_KIND:
                rejected.append(f"{path.name}: {problem}")
        named = ", ".join(files[:MAX_NAMED_FILES]) + (f" and {len(files) - MAX_NAMED_FILES} more" if len(files) > MAX_NAMED_FILES else "")
        print(f"PUSH_CHECK_REPORT {LEG}: {len(files)} added or changed test file(s) ({named}) and no proof of a 25-run stress under load for "
              f"tree {tree_sha[:12]}. Reported, not refused: four release-PR CI restarts on the 8.9.0 cut were tests of this kind (owner: release).",
              file=out)
        for line in rejected:
            print(f"  rejected proof {line}", file=out)
        print(f"  produce it: {produce_command(base, tip)}", file=out)
        print("  (it must run on Linux: if lab-remote places it on hellmini, add --host qwent or --host chas) then re-push with --proof stress.json", file=out)
        return True
    except Exception as exc:  # noqa: BLE001 -- a report-mode leg must never stop a push, whatever it could not read
        print(f"PUSH_CHECK_NOTE {LEG} could not examine the range: {type(exc).__name__}: {exc}", file=err)
        return False
