# SPDX-License-Identifier: AGPL-3.0-or-later
"""A linux serving step run again supersedes the first one (nexus-qouqu.1.24, RDR-272).

The first 1.0.5 linux runs recorded no source for the engine memory. The reruns are under
``<arch>/evidence/http-rerun/``, one run directory a pair (amd64, a serve log each) or one for the three
(arm64, one log), and their ``http.log`` is the one the record has to name.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

import engine_qualification_evidence as contents
from tests.scripts._q4_tree import ARCH, Tree, fixture

PAIRS = {"17/0.8.7": "17.12/0.8.7", "17/1.0.0": "17.12/1.0.0", "19/1.0.0": "19.0/1.0.0"}
BASE = f"{ARCH}/evidence/http-rerun"


def served(run: str, *pairs: str) -> str:
    """What one invocation of ``extra.sh`` with ``CHECKS=serve`` printed."""
    lines = [f"OUT=/home/nxtest/eq-105/{ARCH}-http/{run}"]
    for pair in pairs:
        lines += [PAIRS[pair], "server stopped", "serving PASS", f"extra PASS {PAIRS[pair]}"]
    return "".join(f"{line}\n" for line in lines)


def add_rerun(tree: Tree, *, one_run: bool = False, pin: bool = True) -> None:
    for number, pair in enumerate(PAIRS):
        run = "run.aRm0Al" if one_run else f"run.rEr{number}nS"
        under = f"{BASE}/http/{run}" if one_run else f"{BASE}/{run}"
        directory = f"{under}/{tree.pair_dir(pair)}"
        for name in ("http.log", "loaded.json", "engine.loaded", "version.json"):
            source = tree.root / tree.rel(pair, "main", name)
            tree.write(f"{directory}/{name}", source.read_text())
        tree.rerun[ARCH, pair] = directory
        if not one_run:
            tree.write(f"{BASE}/serve-{PAIRS[pair].replace('/', '-')}.log", served(run, pair))
    if one_run:
        tree.write(f"{BASE}/run.log", served("run.aRm0Al", *PAIRS))
    tree.write(f"{BASE}/harness.commit", fixture("stage.status"))
    if pin:
        tree.pin()


def refused(tree: Tree, message: str) -> None:
    with pytest.raises(SystemExit, match=re.escape(message)):
        contents.verify(tree.manifest, tree.root)


def change(tree: Tree, relative: str, old: str, new: str) -> None:
    tree.edit(relative, old, new)


def first_log(tree: Tree, pair: str) -> str:
    kept = tree.rerun.pop((ARCH, pair))
    first = tree.rel(pair, "main", "http.log")
    tree.rerun[ARCH, pair] = kept
    return first


@pytest.mark.parametrize("one_run", [False, True], ids=["a-run-a-pair", "one-run"])
def test_the_rerun_is_read_and_the_superseded_log_is_not(tmp_path: Path, one_run: bool) -> None:
    tree = Tree(tmp_path)
    add_rerun(tree, one_run=one_run)
    for pair in PAIRS:
        change(tree, first_log(tree, pair), '"recall": 1.0', '"recall": 0.5')

    summary = contents.verify(tree.manifest, tree.root)

    assert summary["pairs"] == 3
    change(tree, f"{tree.rerun[ARCH, '17/1.0.0']}/http.log", '"recall": 1.0', '"recall": 0.5')
    refused(tree, "lost recall")


def test_a_record_that_names_the_superseded_log_is_refused(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    add_rerun(tree)
    del tree.rerun[ARCH, "19/1.0.0"]  # the reference goes back to the first run's log, the rerun stays listed
    tree.pin()

    refused(tree, "is not search evidence for this pair")


def test_a_rerun_of_one_pair_and_not_another_is_refused(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    add_rerun(tree)
    (tree.root / tree.rerun.pop((ARCH, "17/0.8.7")) / "http.log").unlink()
    tree.pin()

    refused(tree, "17.12/0.8.7 has 0 rerun http.log files, not one")


def test_two_reruns_of_one_pair_are_refused(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    add_rerun(tree)
    directory = tree.rerun[ARCH, "17/0.8.7"]
    tree.write(f"{BASE}/run.sEcOnD/17-0.8.7/http.log", (tree.root / directory / "http.log").read_text())
    tree.pin()

    refused(tree, "17.12/0.8.7 has 2 rerun http.log files, not one")


@pytest.mark.parametrize(("old", "new", "said"), [
    ("serving PASS\n", "", "lacks serving PASS"),
    ("extra PASS 17.12/0.8.7", "extra PASS 17.12/1.0.0", "lacks extra PASS 17.12/0.8.7"),
    ("server stopped", "FAIL: drill", "reports a failure"),
    ("run.rEr0nS", "run.0th3r", "no log of the rerun names run.rEr0nS, or several do"),
])
def test_a_rerun_needs_the_serve_step_that_passed(tmp_path: Path, old: str, new: str, said: str) -> None:
    tree = Tree(tmp_path)
    add_rerun(tree)

    change(tree, f"{BASE}/serve-17.12-0.8.7.log", old, new)

    refused(tree, said)


def test_a_pass_line_of_another_invocation_does_not_count(tmp_path: Path) -> None:
    """One log of two invocations: the lines after the next ``OUT=`` are that run's."""
    tree = Tree(tmp_path)
    add_rerun(tree)
    log = f"{BASE}/serve-17.12-0.8.7.log"
    (tree.root / log).write_text(served("run.rEr0nS") + served("run.0th3r", "17/0.8.7"))
    tree.pin()

    refused(tree, "lacks serving PASS")


def test_the_rerun_runs_the_rows_engine(tmp_path: Path) -> None:
    tree = Tree(tmp_path)
    add_rerun(tree)

    engine = f"{tree.rerun[ARCH, '19/1.0.0']}/engine.loaded"
    digest = (tree.root / engine).read_text().split()[0]
    change(tree, engine, digest, "0" * 64)

    refused(tree, "19-1.0.0/engine.loaded")


def test_a_rerun_on_disk_that_the_evidence_list_leaves_out_is_refused(tmp_path: Path) -> None:
    """An assembly that skips the rerun directory would judge the superseded runs."""
    tree = Tree(tmp_path)
    add_rerun(tree, pin=False)
    tree.rerun.clear()

    refused(tree, "evidence/http-rerun is on disk and not in the evidence list")


def test_only_a_log_outside_the_run_directories_speaks_for_a_run(tmp_path: Path) -> None:
    """A run directory holds the run's own logs, which name run directories too; so may a file that is no log."""
    tree = Tree(tmp_path)
    add_rerun(tree)
    tree.write(f"{tree.rerun[ARCH, '17/0.8.7']}/serve.log", served("run.rEr0nS", "17/0.8.7"))
    tree.write(f"{BASE}/rc", served("run.rEr1nS", "17/1.0.0"))
    tree.pin()

    assert contents.verify(tree.manifest, tree.root)["pairs"] == 3
