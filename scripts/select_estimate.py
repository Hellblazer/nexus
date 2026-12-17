# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: ci
# guards: scripts/select_affected_tests.py
"""The cost estimate of ``scripts/select_affected_tests.py``: recorded seconds, tests with no recorded time at the suite mean, and
CI's wall time for the selection. Split from the selector (the 1,500-line source cap); the selector re-exports ``estimate``,
``CI_WALL_FIT``, ``LAB_RUN_MULTIPLE`` and ``LAB_RUNS``."""
from __future__ import annotations

import ast
import json
from pathlib import Path

#: The recorded per-test seconds, for the time estimate.
DURATIONS = ".test_durations.json"
#: CI's wall minutes for a selection of ``m`` recorded minutes: ``a + b * m`` (2.65 + 0.277 * m, so a run goes about 3.6 times
#: faster than its serial time, not 8 times). A fit of develop CI's pytest shards, which run ``-n 4`` on 6 CPUs with the times of
#: .test_durations.json (refreshed dd3161f332, 2026-11-19, from those shards). The fit was handed over as the two constants; the
#: number of runs behind it was not recorded, so treat the second digit as unearned. It is CI's figure, and a lower bound for
#: anything else: a test with no recorded time counts at the suite mean, and the engine substrate, a ``-m`` override or a lab host
#: make a run longer (``LAB_RUN_MULTIPLE``).
CI_WALL_FIT = (2.65, 0.277)
#: What three measured lab-remote runs took against this estimate's wall time, all on chas lab-m with the engine substrate on
#: and ``-n 8`` clamped to 4 workers (2026-12-16): pyrrho's two, with ``-o addopts= -m "not class_a"`` (estimates 10.3 and 13.1 min,
#: actual 42.8 and 28.1 min: 4.15x and 2.14x), and baton's 520 files (base 5591670541, tip f02cd9639b; 23,238 tests; estimate
#: 21.1 min, actual 2645 s = 44.1 min: 2.09x). Three points, one host: a range to be read as a lower bound, not a model. It is
#: not the 124-push replay, which ran the selector and no tests.
LAB_RUN_MULTIPLE = (2.09, 4.15)
LAB_RUNS = 3


#: The marks pytest's default ``-m`` deselects (pyproject.toml ``addopts``): their tests have no recorded time and a default run
#: does not collect them.
_DESELECTED_MARKS = tuple(f"mark.{m}" for m in ("integration", "slow", "lint", "quarantine"))


def _deselected(nodes: list[ast.AST]) -> bool:
    return any(m in ast.unparse(n) for n in nodes for m in _DESELECTED_MARKS)


def _test_ids(path: Path) -> set[str]:
    """The test functions a file defines that a default run collects (``test_x``, ``TestC::test_y``), without parametrization."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError, RecursionError):
        return set()
    fns = (ast.FunctionDef, ast.AsyncFunctionDef)
    module_marks: list[ast.AST] = [
        n.value for n in tree.body if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in n.targets)
    ]
    if _deselected(module_marks):
        return set()
    ids: set[str] = set()
    for node in tree.body:
        if isinstance(node, fns) and node.name.startswith("test") and not _deselected(list(node.decorator_list)):
            ids.add(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test") and not _deselected(list(node.decorator_list)):
            ids.update(
                f"{node.name}::{m.name}" for m in node.body
                if isinstance(m, fns) and m.name.startswith("test") and not _deselected(list(m.decorator_list))
            )
    return ids


def estimate(repo: Path, files: list[str], everything: bool) -> dict[str, float]:
    """Recorded seconds of the selected files, the tests with no recorded time at the suite mean, and CI's wall time for it.

    ``missing`` counts the test functions a default run collects that the durations file has no entry for (a new file's
    functions, or a function added since the file was last recorded), each once whatever its parametrization: a lower bound
    for a parametrized test; it can count a test that a ``conftest`` hook or a ``-k`` deselects."""
    per_file: dict[str, list[float]] = {}
    known: dict[str, set[str]] = {}
    try:
        data = json.loads((repo / DURATIONS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    for node, secs in data.items():
        f, _, rest = node.partition("::")
        e = per_file.setdefault(f, [0.0, 0])
        e[0] += float(secs)
        e[1] += 1
        known.setdefault(f, set()).add(rest.split("[", 1)[0])
    total_n = sum(v[1] for v in per_file.values())
    mean = sum(v[0] for v in per_file.values()) / total_n if total_n else 0.0
    pick = per_file if everything else {f: per_file[f] for f in files if f in per_file}
    missing = 0 if everything else sum(len(_test_ids(repo / f) - known.get(f, set())) for f in files)
    serial = sum(v[0] for v in pick.values())
    total_s = serial + missing * mean
    return {
        "files": float(len(files)),
        "tests": float(sum(v[1] for v in pick.values())),
        "serial_s": serial,
        "missing": float(missing),
        "mean_s": mean,
        "total_s": total_s,
        "wall_min": CI_WALL_FIT[0] + CI_WALL_FIT[1] * total_s / 60,
    }


def describe(n_files: int, est: dict[str, float]) -> str:
    """The one stderr line the selector prints after its list."""
    return (
        f"select_affected_tests: {n_files} file(s), ~{int(est['tests'])} recorded test(s) + {int(est['missing'])} with no "
        f"recorded time (counted at the suite mean {est['mean_s']:.2f}s each; a new parametrized test counts once); "
        f"{est['total_s']:.0f}s serial, at least {est['wall_min']:.0f} min on CI's runners (lower bound: CI's fit {CI_WALL_FIT[0]} + "
        f"{CI_WALL_FIT[1]} x serial minutes at -n 4; {LAB_RUNS} measured lab runs (n={LAB_RUNS}) took "
        f"{LAB_RUN_MULTIPLE[0]:.1f}-{LAB_RUN_MULTIPLE[1]:.1f}x this with the engine substrate on, pyrrho and baton 2026-12-16, not the replay)\n"
    )

