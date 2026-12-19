# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--evidence-dir`` of the rehearsal wrapper (tests/e2e/upgrade-rehearsal.sh, nexus-zzbtl): the small evidence of each
start (its logs, the chunk log of ``nx upgrade``, the engine logs, ``pg.log``, the verdict and prepare JSON) is kept under a
relative directory of the run's copy on success as well as on failure, so the parallel script can fetch it.

The wrapper runs from a sandbox tree whose driver is a fake that lays out a work directory and prints a gate line, so no
wheel is built and nothing heavy runs. Pinned: the option is consumed by the wrapper (the driver never sees it, so it is
not a non-default setting), the evidence is there after a pass and after a failure, a path outside the copy is refused,
and a run without the option keeps today's behaviour (nothing on success).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests._tmp_root import child_env_with_tmpdir

from tests._rehearsal_parts import REPO

GATE = "UPGRADE REHEARSAL GATE:"
FAKE_DRIVER = r'''#!/usr/bin/env python3
import json, pathlib, sys
argv = sys.argv[1:]
work = pathlib.Path(argv[argv.index("--work") + 1])
pathlib.Path(__file__).with_name("driver.argv").write_text(json.dumps(argv))
run = work / "from-1.2.3"
(run / "logs").mkdir(parents=True)
(run / "logs" / "upgrade.chunks.jsonl").write_text('{"t": 1}\n')
(run / "logs" / "upgrade.log").write_text("nx upgrade\n")
if "--big" in argv:
    (run / "config" / "postgres").mkdir(parents=True)
    (run / "config" / "postgres" / "pg.log").write_bytes(b"HEAD" + b"x" * (21 * 1024 * 1024) + b"TAIL\n")
(run / "config" / "logs").mkdir(parents=True)
(run / "config" / "logs" / "engine.log").write_text("engine\n")
(run / "config" / "postgres").mkdir(parents=True, exist_ok=True)
if "--big" not in argv:
    (run / "config" / "postgres" / "pg.log").write_text("pg\n")
(run / "config" / "config.yml").write_text("secret: x\n")
(run / "verdict.json").write_text("{}")
(run / "prepare.json").write_text("{}")
(work / "verdict.json").write_text("{}")
if "--fail" in argv:
    print("UPGRADE REHEARSAL GATE: FAILED: a start failed")
    sys.exit(1)
print("UPGRADE REHEARSAL GATE: PASSED: from 1.2.3 ok")
'''


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "copy"
    (root / "tests" / "e2e" / "lib").mkdir(parents=True)
    (root / "scripts").mkdir()
    shutil.copy(REPO / "tests" / "e2e" / "upgrade-rehearsal.sh", root / "tests" / "e2e")
    shutil.copy(REPO / "tests" / "e2e" / "lib" / "python.sh", root / "tests" / "e2e" / "lib")
    shutil.copy(REPO / "tests" / "e2e" / "lib" / "engine_draft.sh", root / "tests" / "e2e" / "lib")
    (root / "scripts" / "upgrade_rehearsal.py").write_text(FAKE_DRIVER)
    return root


def _run(tree: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    tmp = tmp_path / "tmp"
    tmp.mkdir(exist_ok=True)
    env = {**child_env_with_tmpdir(os.environ, tmp), "NEXUS_TARGET_RELEASE": "9.9.9"}
    return subprocess.run(
        ["bash", str(tree / "tests" / "e2e" / "upgrade-rehearsal.sh"), *args],
        capture_output=True, text=True, check=False, env=env, cwd=tree, timeout=120,
    )


def _argv(tree: Path) -> list[str]:
    return json.loads((tree / "scripts" / "driver.argv").read_text())


def test_the_evidence_is_kept_after_a_pass(tree: Path, tmp_path: Path) -> None:
    cp = _run(tree, tmp_path, "--evidence-dir", "out/evidence")
    assert cp.returncode == 0 and cp.stdout.strip().splitlines()[-1].startswith(f"{GATE} PASSED"), cp.stdout + cp.stderr
    ev = tree / "out" / "evidence" / "from-1.2.3"
    assert (ev / "logs" / "upgrade.chunks.jsonl").read_text() == '{"t": 1}\n'
    assert (ev / "logs" / "upgrade.log").is_file() and (ev / "engine-logs" / "engine.log").is_file()
    assert (ev / "pg.log").is_file() and (ev / "verdict.json").is_file() and (ev / "prepare.json").is_file()
    assert (tree / "out" / "evidence" / "verdict.json").is_file(), "the run's combined verdict is kept too"
    assert not list((tree / "out" / "evidence").rglob("config.yml")), "config, credentials and tokens are never copied"
    assert "FAILURE EVIDENCE PRESERVED" not in cp.stderr, "a pass does not claim a failure's evidence"


def test_the_evidence_is_kept_after_a_failure_as_well(tree: Path, tmp_path: Path) -> None:
    cp = _run(tree, tmp_path, "--evidence-dir", "out/evidence", "--fail")
    assert cp.returncode == 1 and cp.stdout.strip().splitlines()[-1].startswith(f"{GATE} FAILED"), cp.stdout + cp.stderr
    assert (tree / "out" / "evidence" / "from-1.2.3" / "logs" / "upgrade.chunks.jsonl").is_file()
    assert "FAILURE EVIDENCE PRESERVED" in cp.stderr, "the existing failure copy under TMPDIR is unchanged"


def test_the_option_is_the_wrappers_own_and_the_driver_never_sees_it(tree: Path, tmp_path: Path) -> None:
    """It is not a non-default option: the driver's own flag list (which the merge reads) cannot name it."""
    _run(tree, tmp_path, "--evidence-dir", "out/evidence", "--from-version", "8.7.1")
    argv = _argv(tree)
    assert "--evidence-dir" not in argv and "out/evidence" not in argv and "--from-version" in argv
    _run(tree, tmp_path, "--evidence-dir=out/ev2")
    assert "--evidence-dir=out/ev2" not in _argv(tree) and (tree / "out" / "ev2" / "from-1.2.3").is_dir()


def test_without_the_option_a_pass_keeps_nothing(tree: Path, tmp_path: Path) -> None:
    cp = _run(tree, tmp_path)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert not (tree / "out").exists() and not list((tmp_path / "tmp").glob("*-logs"))


@pytest.mark.parametrize("bad", ["/tmp/evidence", "../evidence", "a/../../evidence", ""])
def test_a_path_outside_the_copy_is_refused_before_anything_runs(tree: Path, tmp_path: Path, bad: str) -> None:
    cp = _run(tree, tmp_path, "--evidence-dir", bad)
    assert cp.returncode == 2 and cp.stdout.strip().splitlines()[-1].startswith(f"{GATE} NOT RUN"), cp.stdout + cp.stderr
    assert "--evidence-dir" in cp.stdout and not (tree / "scripts" / "driver.argv").exists()


def test_the_option_needs_a_value(tree: Path, tmp_path: Path) -> None:
    cp = _run(tree, tmp_path, "--evidence-dir")
    assert cp.returncode == 2 and "needs a value" in cp.stdout


def test_a_file_over_20_mib_keeps_its_last_20_mib_and_is_named(tree: Path, tmp_path: Path) -> None:
    cp = _run(tree, tmp_path, "--evidence-dir", "out/evidence", "--big")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    ev = tree / "out" / "evidence"
    pg = (ev / "from-1.2.3" / "pg.log").read_bytes()
    assert len(pg) == 20 * 1024 * 1024 and pg.endswith(b"TAIL\n") and not pg.startswith(b"HEAD")
    note = (ev / "TRUNCATED.txt").read_text().splitlines()
    assert note == [f"from-1.2.3/pg.log: kept the last 20971520 of {4 + 21 * 1024 * 1024 + 5} bytes"]
    assert (ev / "from-1.2.3" / "logs" / "upgrade.log").read_text() == "nx upgrade\n", "a small file is untouched"


def test_nothing_is_truncated_when_every_file_is_small(tree: Path, tmp_path: Path) -> None:
    _run(tree, tmp_path, "--evidence-dir", "out/evidence")
    assert not (tree / "out" / "evidence" / "TRUNCATED.txt").exists()
