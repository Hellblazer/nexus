# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl.8; scripts/stress_new_tests.py, scripts/push_check_gate.py
# class: A
"""The push gate's ``stress-new-tests`` leg (nexus-zzbtl.8): REPORT MODE only, it never refuses a push.

A push that adds or changes ``test_*.py`` files under ``tests/`` should carry a proof that ``scripts/stress_new_tests.py`` ran them 25
times under load with the signal fence in fail mode on a Linux host, and passed the CI-shaped pass, on the tip's tree. When it does not,
``PUSH_CHECK_REPORT stress-new-tests ...`` names the three commands that produce it. The leg is called from ``push_check_gate.py``'s
``run_stress_leg`` (a guarded import: a fault loading this module is a note) and is not in its ``ORDER``: it has no refusal token and no
``--skip-stress-new-tests`` flag, because nothing here refuses. Anything this leg cannot read (a bad ref, an unreadable proof) is a
``PUSH_CHECK_NOTE``, never an error and never a refusal. An accepted proof prints ``PUSH_PROOF_ACCEPTED`` like the other legs' proofs.

Promoting it to blocking is the owner's (release) decision, later; the proof format and the selection are already what a block needs.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

LEG = "stress-new-tests"
PROOF_NAME = "stress.json"
MAX_NAMED_FILES = 5
HOST = "chas!"
PLAN_COMMAND = "scripts/git-push-develop.sh --plan"   # push_check_gate.PLAN_COMMAND, which imports this module lazily


def produce_commands(base: str, tip: str) -> list[str]:
    """The three steps that make a proof on a fresh lab copy: warm the copy on a Linux host, build the engine jar in it, run the stress.
    ``lab-remote`` pins hosts only (``--host chas!`` is exact), and its own placement can pick hellmini (macOS), where the signal fence
    does not exist; so the recipe names the host, as ``push_check_gate.proof_commands`` does."""
    return [
        f"lab-remote --host {HOST} -c lab-s -- true      # from a clean worktree at the tip: it warms the copy and prints its path (`lab-remote: chas lab-s in <path>`)",
        "ssh nxtest@chas, cd into that copy (the path step 1 printed), then: scripts/build-gate-jar.sh --lab-run lab-m      # the engine jar the tests need",
        f"lab-remote --host {HOST} -c lab-4c8g --fetch {PROOF_NAME} -- uv run python scripts/stress_new_tests.py --base {base} --tip {tip[:12]} "
        f"--proof {PROOF_NAME}",
    ]


def _accepted_line(proof: dict, path: Path, tree_sha: str) -> str:
    started, elapsed = proof.get("started_at"), proof.get("elapsed_s")
    when = (datetime.fromtimestamp(float(started), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            if isinstance(started, (int, float)) else "unknown")
    seconds = str(round(float(elapsed))) if isinstance(elapsed, (int, float)) else "unknown"
    host = "_".join(str(proof.get("host") or "unknown").split()) or "unknown"
    return f"PUSH_PROOF_ACCEPTED {LEG} tree={tree_sha[:12]} started_at={when} elapsed_s={seconds} host={host} file={path.name}"


def report(repo: Path, base: str, tip: str, tree_sha: str, proofs: list[tuple[Path, object]], out, err, plan: bool = False, pointer: str = PLAN_COMMAND) -> bool:
    """Print the leg's report for the outbound range ``base..tip`` and return True when it reported (the push goes on either way).

    A range that adds or changes no test file prints nothing, except a note when test infrastructure (``tests/conftest.py``,
    ``tests/_*.py``) changed: it shapes every test and is not stressed. A proof among *proofs* (the gate's ``--proof`` files, already
    parsed) that ``stress_new_tests.proof_problem`` accepts for *tree_sha* is noted on *err*, recorded with ``PUSH_PROOF_ACCEPTED`` on *out*
    and silences the report; every other proof that reads as this leg's, or does not read at all, is named with its reason in the report.
    *plan* (``--plan``) prints it instead as an optional proof with its recipe, in the plan's words and without the report token; *pointer*
    is the ``--plan`` command the report ends by naming. Never raises."""
    try:
        import stress_new_tests as stress  # noqa: PLC0415 -- inside the guard: an import fault here is a note, not a gate failure

        files = stress.select_test_files(repo, base, tip)
        infra = stress.select_infra_files(repo, base, tip)
        if infra:
            print(f"PUSH_CHECK_NOTE {LEG} test infrastructure changed but is not stressed: {', '.join(infra[:MAX_NAMED_FILES])}"
                  f"{f' and {len(infra) - MAX_NAMED_FILES} more' if len(infra) > MAX_NAMED_FILES else ''}; every test depends on it, "
                  "so stress a few existing test files with it if the change touches shared fixtures", file=err)
        if not files:
            return False
        rejected: list[str] = []
        for path, proof in proofs:
            problem = stress.proof_problem(proof, tree_sha, files)
            if problem is None:
                proof = proof if isinstance(proof, dict) else {}
                per_file = proof.get("per_file") if isinstance(proof.get("per_file"), dict) else {}
                exempt = [f"{f} (marked {', '.join(per_file[f].get('marks') or []) or 'nothing: it collects no test'})" for f in files
                          if isinstance(per_file.get(f), dict) and per_file[f].get("mode") == "exempt"]
                print(f"PUSH_CHECK_NOTE {LEG} proof {path.name} accepted: {proof.get('runs_made')} run(s) under {proof.get('burners')} burner(s), "
                      f"fence {proof.get('fence')}, {len(files)} test file(s), tree {tree_sha[:12]}"
                      f"{'; exempt, not stressed: ' + '; '.join(exempt) if exempt else ''}", file=err)
                print(_accepted_line(proof, path, tree_sha), file=out)
                return False
            if isinstance(proof, str) or (isinstance(proof, dict) and proof.get("kind") == stress.PROOF_KIND):
                rejected.append(f"{path.name}: {problem}")
        named = ", ".join(files[:MAX_NAMED_FILES]) + (f" and {len(files) - MAX_NAMED_FILES} more" if len(files) > MAX_NAMED_FILES else "")
        if plan:        # `--plan` prints this as a proof it may make, in its own words: it is not a report and carries no report token
            print(f"PUSH_PLAN proof {LEG} (optional: report mode, it never refuses a push; the run takes up to 30 minutes, 60 with integration tests): "
                  f"{len(files)} added or changed test file(s) ({named}). A push without it goes on and reports. To make it, in this worktree, "
                  "in this order (it must run on Linux, so the host is pinned; a fresh lab copy has no engine jar, so step 2 builds it):", file=out)
            for number, command in enumerate(produce_commands(base, tip), 1):
                print(f"  {number}. {command}", file=out)
            print(f"  to have the push check it, add --proof {PROOF_NAME} to the push command; the tree must be clean and at the tip.", file=out)
            return True
        print(f"PUSH_CHECK_REPORT {LEG}: {len(files)} added or changed test file(s) ({named}) and no proof of a 25-run stress under load for "
              f"tree {tree_sha[:12]}. Reported, not refused: four release-PR CI restarts on the 8.9.0 cut were tests of this kind (owner: release).",
              file=out)
        for line in rejected:
            print(f"  rejected proof {line}", file=out)
        print("  produce it, in this worktree, in this order (it must run on Linux: the signal fence reads /proc, and lab-remote may place an "
              f"unpinned run on hellmini, so the host is pinned; a fresh lab copy has no engine jar, so step 2 builds it):", file=out)
        for number, command in enumerate(produce_commands(base, tip), 1):
            print(f"    {number}. {command}", file=out)
        print(f"  then re-push with --proof {PROOF_NAME}. The run stops as partial at 30 minutes, or 60 when a file has integration tests (it boots the "
              "engine each run, about 80 s under load), and after its first run when that run says it cannot finish: pass --max-minutes N to step 3 to "
              "change it. The tree must be clean and at the tip. The proof must have the engine substrate: the leg refuses one made with "
              "NX_TEST_T2_SUBSTRATE set to none." + f" Everything this push needs, in one list, without running anything: {pointer}.", file=out)
        return True
    except Exception as exc:  # noqa: BLE001 -- a report-mode leg must never stop a push, whatever it could not read
        print(f"PUSH_CHECK_NOTE {LEG} could not examine the range: {type(exc).__name__}: {exc}", file=err)
        return False
