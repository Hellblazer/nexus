# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: release
# guards: nexus-zzbtl; scripts/push_check_gate.py, scripts/git-push-develop.sh
# class: A
"""``scripts/git-push-develop.sh --plan`` (nexus-zzbtl): what the outbound diff needs, with the command to make it, and no check run.

A session used to learn at push time, one refusal at a time, that its docs proof had the wrong flags and that new test files want a stress
proof. The plan reads the same things the gate reads: ``push_check_gate.select_checks`` (the selection ``run_gate`` runs), the docs-reader
file list, the write-seam trigger and the stress leg's report for added or changed ``test_*.py``, and prints each proof's recipe from the
same ``proof_steps`` and ``produce_commands`` a refusal prints. It runs no check, takes no proof, pushes nothing and takes no lock; it runs
``git fetch`` and a temporary worktree of the tip, as a push does. It exits 0 once it prints a plan. It is a superset of one push: it
ignores ``--skip-*``, ``--ledger-report``, the contents of any ``--proof`` and the stage 0 hand-over, and predicts none of what happens
before or after the check gate (its ``limits`` lines say so).

Called from ``push_check_gate.main`` with the gate module itself (``gate``): this module holds no second copy of the selection or the
recipes, and the gate stays under its size cap. Imported there inside a guard, so a fault loading it is a gate error naming it.
"""
from __future__ import annotations

import shlex
from pathlib import Path

PLAN = "PUSH_PLAN"


def _given_proofs(prefix: str) -> set[str]:
    """The file names of the ``--proof`` flags already in the push command *prefix*, so the echoed push line does not repeat one."""
    try:
        words = shlex.split(prefix)
    except ValueError:
        return set()
    return {Path(word).name for flag, word in zip(words, words[1:]) if flag == "--proof"}


def _dirty(repo: Path) -> bool:
    """True when ``scripts/watched_pytest.py`` would stamp ``tree_dirty`` for *repo*: its own ``tree_state``, so the recipe's output files
    (``docs.json``, ``seam.json``, ``*.log`` at the root) do not make a clean checkout look dirty. A fault loading it is no warning."""
    try:
        import watched_pytest  # noqa: PLC0415 -- guarded: a plan without the warning beats no plan
    except Exception:  # noqa: BLE001
        return False
    return watched_pytest.tree_state(str(repo))[1] is True


def run_plan(gate, repo: Path, base: str, tip: str, workdir: Path, python: str, out, err, repush: tuple[str, str] = ("", "")) -> int:  # noqa: ANN001 -- the gate module
    """Print the plan for ``base..tip`` on *out* (notes on *err*) and return 0."""
    if not gate.has_in_tree(repo, base, gate.ARMING_SCRIPT):
        print(f"{PLAN} the remote branch has no {gate.ARMING_SCRIPT}, so the check gate is not armed here: a push runs no check", file=out)
        return gate.EXIT_OK
    tree_sha = gate._git(repo, "rev-parse", f"{tip}^{{tree}}").strip()
    base_sha = gate._git(repo, "rev-parse", f"{base}^{{commit}}").strip()
    dirty = _dirty(repo)
    proofs: list[str] = []
    with gate.Tree(repo, tip, workdir) as tree:
        paths, selected = gate.select_checks(repo, base, tip, tree)
        print(f"{PLAN} {base.rsplit('/', 1)[-1]} {base_sha[:12]}..{tip[:12]}, tree {tree_sha[:12]}, {len(paths)} changed path(s). Nothing below was run.", file=out)
        if dirty:
            print(f"{PLAN} WARNING: this worktree is not clean (a tracked file differs from HEAD, or an untracked file other than a run's own *.json or "
                  "*.log at the root or under output/ or lab-out/ exists, the rule a proof's `tree_dirty` uses); the plan reads the committed tip, "
                  "and a proof counts only from a clean checkout at the tip (`git status` names the paths)", file=out)
        print(f"{PLAN} checks the push runs against the tip's tree:", file=out)
        for name, why in selected.items():
            spec = gate.SPECS[name]
            if spec.kind != "run":
                continue
            missing = [n for n in spec.needs if not (tree / n).exists()]
            gone = f"   [the tip has no {', '.join(missing)}: the push refuses it]" if missing else ""
            print(f"  {name} (selected by {why}): {spec.reproduce}{gone}", file=out)
        for name in (n for n in selected if gate.SPECS[n].kind == "proof"):
            if name == "docs-readers" and not (tree / "scripts" / "select_docs_reader_tests.py").exists():
                print(f"{PLAN} {name} (selected by {selected[name]}): the tip has no scripts/select_docs_reader_tests.py, so the push refuses it", file=out)
                continue
            files = gate.docs_reader_files(tree, python) if name == "docs-readers" else list(gate.WRITE_SEAM_TESTS)
            proofs.append(name)
            _print_recipe(gate, name, selected[name], files, tip, out)
        gate.run_stress_leg(repo, base, tip, tree_sha, [], out, err, plan=True)      # optional, so never in `proofs`
        if gate.has_in_tree(repo, base, "scripts/class_a_report.py") and (Path(__file__).resolve().parent / "class_a_bg.py").is_file():   # the push's own arming
            print(f"{PLAN} class-a: detached after PUSH_OK, report only, results to your mailbox (scripts/class_a_bg.py: it judges the pushed tip's tree, "
                  "never refuses and is bounded at 600 s; nothing is selected or run here).", file=out)
    if not proofs:
        print(f"{PLAN} no proof is required.", file=out)
    given = _given_proofs(repush[0])
    needed = [leg for leg in proofs if gate._PROOF_FILES[leg] not in given]
    line = gate.repush_line(repush[0], repush[1], needed)
    print(f"{PLAN} push, step 1 of 2 (prints the files your commits touch and a digest, exits 7, pushes nothing): {line}", file=out)
    print(f"{PLAN} push, step 2 of 2: the same command with --allowed-paths-from-range=<the digest step 1 printed>; that one pushes.", file=out)
    print(f"{PLAN} limits:", file=out)
    print(f"  - This plan is for tip {tip[:12]} over base {base_sha[:12]}. A develop move forces a rebase, and only the docs-readers proof can "
          "carry across one (the rebase carry); the others are made again. Make every proof after your final commit: any later commit voids "
          "the exact-tree ones.", file=out)
    print("  - It is a superset of one push: it ignores --skip-*, --ledger-report, the contents of any --proof and the stage 0 hand-over.", file=out)
    print("  - It does not predict stage 0 (--stage0 enforce exits 16), the scope-audit step, the scrub gate, the develop-red hold, the lock, "
          "or a missing project interpreter (a GateError, exit 15).", file=out)
    return gate.EXIT_OK


def _print_recipe(gate, leg: str, why: str, files: list[str], tip: str, out) -> None:  # noqa: ANN001 -- the gate module
    print(f"{PLAN} proof {leg} (selected by {why}), {len(files)} test file(s); make it in this worktree, then pass --proof {gate._PROOF_FILES[leg]}:", file=out)
    for number, (where, command, note) in enumerate(gate.proof_steps(leg, files, tip), 1):
        print(f"  {number}. {where}:", file=out)
        print(f"       {command}", file=out)
        if note:
            print(f"       ({note})", file=out)
