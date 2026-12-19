# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared builders for the parallel 6e gate's tests (nexus-6e-parallel): a start's verdict, a part's
verdict file with its part record and the files the parallel script leaves beside it."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
REPO = SCRIPTS.parent


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


ur = _load("_ur_for_merge_tests", "upgrade_rehearsal.py")
mg = _load("_urm_for_merge_tests", "upgrade_rehearsal_merge.py")

#: A five-start fixture for the merge machinery (partition, weights, verdict merging). It is NOT the default set: a
#: start named explicitly still resolves, and 7.76.0 is here so the pre-pci weight and the merge's per-start rules stay
#: tested. The default set is ``DEFAULT_STARTS``.
STARTS = ["8.7.1", "7.99.0", "7.76.0", "8.2.0", "8.2.0+engine-first"]
#: What ``--from-version both`` resolves to for candidate 8.8.0 over the published list the parallel-script tests plan
#: from (``PLAN_PUBLISHED``), in serial order: the starts the parallel script makes one part each for.
PLAN_PUBLISHED = ["7.76.0", "7.99.0", "8.2.0", "8.7.1"]
DEFAULT_STARTS = ur.resolve_from_versions("both", PLAN_PUBLISHED, candidate="8.8.0")
SHA = "a" * 40
GATE = "UPGRADE REHEARSAL GATE:"


def _run(version: str, state: str = "PASSED", target: str = "wheel conexus-8.8.0-py3-none-any.whl") -> dict:
    ok = state in ("PASSED", "PENDING", "SKIPPED")
    steps = [
        ur.StepResult(name=n, status="ok", exit_code=0, wall_s=1.0)
        for n in ur.JUDGED_STEPS
    ]
    if not ok:
        steps[1] = ur.StepResult(
            name="upgrade", status="ceiling", exit_code=None, wall_s=700.0,
            reason="ran past its 600 s ceiling",
        )
    verdict = ur.build_verdict(
        from_version=version,
        target=target,
        steps=steps,
        findings=[],
        prepare={"verdict": "prepared", "collections": {"a": 60_000}},
        floor=1,
    )
    if state not in ("PASSED", "FAILED"):  # PENDING, or a state the merge has never heard of
        verdict.update(state=state, passed=False, pending=["upgrade"] if state == "PENDING" else [])
    return verdict


def _part(
    starts: list[str],
    *,
    states: dict[str, str] | None = None,
    tree: str | None = SHA,
    diff: str = "",
    candidate: str | None = "8.8.0",
    flags: tuple[str, ...] = ("--from-version",),
    expected: list[str] | None = None,
    engine: str | None = "0.1.211",
    host: str = "chas",
    kind: str = "wheel",
    run_id: str | None = "RUN1",
    wheel: str | None = "w" * 64,
) -> dict:
    states = states or {}
    return {
        "passed": False,
        "result": "NOT THE RELEASE GATE",
        "exit_code": 2,
        "non_default_flags": list(flags),
        "runs": [_run(v, states.get(v, "PASSED")) for v in starts],
        "part": {
            "run_id": run_id,
            "tree_sha": tree,
            "tree_diff": diff,
            "candidate": candidate,
            "target_kind": kind,
            "wheel_content_sha256": wheel,
            "engine_pin": engine,
            "expected_starts": STARTS if expected is None else expected,
            "starts": starts,
            "host": host,
        },
    }


CLEAN_LINE = f"{GATE} NOT THE RELEASE GATE (--from-version): starts x passed under non-default settings to y"


def _write(
    tmp_path: Path,
    name: str,
    data: dict,
    *,
    rc: int | None = 2,
    line: str | None = CLEAN_LINE,
) -> Path:
    """A part's verdict file, and beside it what the parallel script leaves: part-N.rc and part-N.out."""
    path = tmp_path / name
    path.write_text(json.dumps(data))
    if rc is not None:
        path.with_suffix(".rc").write_text(f"{rc}\n")
    path.with_suffix(".out").write_text("some output\n" + (line + "\n" if line else ""))
    return path


def _two(tmp_path: Path, a: dict, b: dict) -> list[Path]:
    return [_write(tmp_path, "part-1.json", a), _write(tmp_path, "part-2.json", b)]


def _split() -> tuple[dict, dict]:
    return _part(["7.76.0", "8.7.1"]), _part(["7.99.0", "8.2.0", "8.2.0+engine-first"], host="qwent")


#: What the parallel script needs from a tree: itself, the interpreter resolver, the merge and driver modules, the seed
#: store and the seeder files the seed key hashes. The tests run it from a throwaway git repository holding copies of
#: these, so the clean-tree and part-worktree rules apply to a tree the test controls and not to the checkout under test.
SANDBOX_GLOBS = (
    "tests/e2e/upgrade-rehearsal-parallel.sh",
    "tests/e2e/upgrade-rehearsal.sh",
    "tests/e2e/lib/python.sh",
    "tests/e2e/lib/engine_draft.sh",
    "scripts/upgrade_rehearsal*.py",
    "scripts/upgrade_boot_*.py",
    "pyproject.toml",
)
GIT_QUIET = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]


def make_sandbox(dest: Path) -> Path:
    """A one-commit git repository at ``dest`` holding the files the parallel script runs from."""
    for pattern in SANDBOX_GLOBS:
        for src in REPO.glob(pattern):
            target = dest / src.relative_to(REPO)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q", "-b", "main", str(dest)], check=True, env=env)
    subprocess.run(["git", "-C", str(dest), "add", "-A"], check=True, env=env)
    subprocess.run([*GIT_QUIET, "-C", str(dest), "commit", "-q", "-m", "sandbox"], check=True, env=env)
    return dest
