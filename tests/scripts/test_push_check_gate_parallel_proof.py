# SPDX-License-Identifier: AGPL-3.0-or-later
"""A docs-readers push proof may run its tests in parallel (``-n auto`` / ``-n N``): xdist changes how long the run takes, not
what it selects, and the gate's refusals of narrowing and of configuration swaps still hold beside it.

The recipe the gate prints does not carry ``-n auto`` yet; a proof command may. Serial, the proof took 871 s on chas lab-m
(2026-12-16) before two slow tests were sped up; with ``-n auto`` (4 workers on lab-m, capped by tests/_xdist_cap.py) it took
170-259 s, varying with host load.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("push_check_gate", REPO_ROOT / "scripts" / "push_check_gate.py")
assert _spec and _spec.loader
gate = importlib.util.module_from_spec(_spec)
sys.modules["push_check_gate"] = gate
_spec.loader.exec_module(gate)

TREE = "t" * 40
FILES = ["tests/test_a.py", "tests/test_b.py"]
BASE = ["uv", "run", "pytest", "-o", "addopts=", "-m", gate.DOCS_READERS_MARKERS, *FILES]


def _problem(*extra: str) -> str | None:
    proof = {"state": "passed", "exit_code": 0, "command": [*BASE, *extra], "tree": TREE, "tree_dirty": False,
             "summary": "2836 passed, 12 skipped in 140.0s"}
    return gate.proof_problem(proof, "docs-readers", TREE, FILES)


@pytest.mark.parametrize("extra", [["-n", "auto"], ["-n", "8"], ["-nauto"], ["-n4"], ["--numprocesses", "auto"], ["--numprocesses=auto"],
                                   ["-n", "auto", "--dist", "loadfile"], ["-n", "auto", "-o", "faulthandler_timeout=180"]])
def test_a_parallel_run_of_the_leg_is_accepted(extra: list[str]) -> None:
    assert _problem(*extra) is None


@pytest.mark.parametrize(("extra", "fragment"), [
    (["-n", "auto", "-k", "docs"], "narrow"), (["-n", "auto", "--deselect", "tests/test_a.py::t"], "narrow"),
    (["-n", "auto", "-x"], "narrow"), (["-n", "auto", "--maxfail=1"], "narrow"),
    (["-n", "auto", "-o", "cache_dir=/x"], "cache_dir"), (["-n", "auto", "-p", "no:cacheprovider"], "passes '-p'")])
def test_a_parallel_run_still_may_not_narrow_or_swap_the_configuration(extra: list[str], fragment: str) -> None:
    problem = _problem(*extra)
    assert problem is not None and fragment in problem, problem
