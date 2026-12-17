# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parallel 6e script (tests/e2e/upgrade-rehearsal-parallel.sh), run against a fake ``lab-remote`` on PATH
(nexus-6e-parallel, review round 1).

The fake answers per host from files in a directory: the verdict a part writes (its run id filled in from the
``--run-id`` the script gives it), the gate line it prints, the exit code it ends with, or a sleep. What is
under test is what the script does with those outcomes: the commands it builds, the files it leaves for the
merge, the gate line it ends on, and the argument and ``--out`` checks it makes before it starts anything.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests._rehearsal_parts import GATE, REPO, STARTS, _part, mg

SCRIPT = REPO / "tests" / "e2e" / "upgrade-rehearsal-parallel.sh"
PLAN_ARGS = ["--candidate", "8.8.0", "--published-versions", "7.76.0,7.99.0,8.2.0,8.7.1"]
CLEAN = f"{GATE} NOT THE RELEASE GATE (--from-version): starts x passed under non-default settings to y"
FAKE = r"""#!/usr/bin/env bash
host=""; out=""; rid=""; cls=""
printf '%s\n' "$@" >"$FAKE_LAB_DIR/args.$$"
while [ $# -gt 0 ]; do
    case "$1" in
        --host) host="${2%!}"; shift 2 ;;
        -c) cls="$2"; shift 2 ;;
        --json-out) out="$2"; shift 2 ;;
        --run-id) rid="$2"; shift 2 ;;
        *) shift ;;
    esac
done
echo "$host $cls" >>"$FAKE_LAB_DIR/calls"
d="$FAKE_LAB_DIR"
echo $$ >"$d/$host.pid"
[ -f "$d/$host.sleep" ] && exec sleep 60
if [ -f "$d/$host.json" ]; then
    mkdir -p "$(dirname "$out")"
    sed "s/__RUN_ID__/$rid/" "$d/$host.json" >"$out"
fi
[ -f "$d/$host.line" ] && cat "$d/$host.line"
exit "$(cat "$d/$host.rc")"
"""


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[dict]:
    fake_dir = tmp_path / "fake"
    bin_dir = tmp_path / "bin"
    fake_dir.mkdir()
    bin_dir.mkdir()
    (bin_dir / "lab-remote").write_text(FAKE)
    (bin_dir / "lab-remote").chmod(0o755)
    out = f"output/upgrade-rehearsal-parallel/test-{uuid.uuid4().hex[:8]}"
    # the seed fetch ssh's to the pool hosts: off here, and pinned in tests/test_upgrade_rehearsal_parallel_seed_fetch.py
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_LAB_DIR": str(fake_dir),
           "NEXUS_UPGRADE_REHEARSAL_SEED_FETCH": "0"}
    yield {"dir": fake_dir, "out": out, "env": env}
    shutil.rmtree(REPO / out, ignore_errors=True)


def _hosts_parts() -> dict[str, list[str]]:
    first, second = mg.partition(STARTS, 2)
    return {"chas": first, "qwent": second}


def _script(lab: dict, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *PLAN_ARGS, "--out", lab["out"], *args],
        capture_output=True, text=True, check=False, env=lab["env"], timeout=120,
    )


def _host(lab: dict, host: str, *, rc: int, verdict: bool = True, line: str | None = CLEAN, **part) -> None:
    d: Path = lab["dir"]
    if verdict:
        sha, diff = mg.git_identity(REPO)  # the tree the script runs from: the merge ties the parts to it
        part = {"tree": sha, "diff": diff, **part}
        data = _part(_hosts_parts()[host], host=host, run_id="__RUN_ID__", **part)
        (d / f"{host}.json").write_text(json.dumps(data))
    if line:
        (d / f"{host}.line").write_text(line + "\n")
    (d / f"{host}.rc").write_text(f"{rc}\n")


def _last(cp: subprocess.CompletedProcess[str]) -> str:
    return cp.stdout.strip().splitlines()[-1]


def test_two_clean_parts_merge_to_the_gate_passed(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=2)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert _last(cp).startswith(f"{GATE} PASSED: from ")
    out = REPO / lab["out"]
    assert (out / "part-1.rc").read_text().strip() == "2" and (out / "merged.json").is_file()
    calls = (lab["dir"] / "calls").read_text().split("\n")
    assert sorted(c for c in calls if c) == ["chas lab-m", "qwent lab-m"]
    assert "part-1.json" in (out / "commands.txt").read_text()


def test_a_part_that_dies_with_exit_1_and_no_verdict_is_failed(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=1, verdict=False, line=f"{GATE} FAILED: wheel build failed (see x)")
    cp = _script(lab)
    assert cp.returncode == 1 and _last(cp).startswith(f"{GATE} FAILED"), cp.stdout
    assert "wheel build failed" in _last(cp)
    assert "left no verdict file" in cp.stdout


def test_a_surviving_postmaster_fails_the_gate_though_the_verdict_says_passed(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=1, line=f"{GATE} FAILED: postmaster 9 from y survived the run (was: {CLEAN})")
    cp = _script(lab)
    assert cp.returncode == 1 and "postmaster 9" in _last(cp)


def test_an_ssh_drop_is_not_run(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=255, verdict=False, line=None)
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN"), cp.stdout
    assert "exit 255" in _last(cp)


def test_a_failed_fetch_is_not_run(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=2, verdict=False)  # the run ended well and its file never came back
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN")
    assert "fetch failed" in _last(cp)


def test_a_part_of_another_run_cannot_reach_the_merge(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=2)
    data = json.loads((lab["dir"] / "qwent.json").read_text())
    data["part"]["run_id"] = "an-older-run"  # the fake writes it back as-is: a stale verdict
    (lab["dir"] / "qwent.json").write_text(json.dumps(data))
    cp = _script(lab)
    assert cp.returncode == 2 and "stale file" in _last(cp)


def test_an_out_directory_that_exists_is_refused_and_nothing_starts(lab: dict) -> None:
    stale = REPO / lab["out"]
    stale.mkdir(parents=True)
    (stale / "part-1.json").write_text("{}")
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=2)
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN") and "already exists" in _last(cp)
    assert not (lab["dir"] / "calls").exists(), "no lab-remote run was started"
    assert (stale / "part-1.json").read_text() == "{}"


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["--hosts", "chas!,qwent"], "the script adds the ! pin itself"),
        (["--hosts", "chas,chas"], "twice"),
        (["--hosts", "chas,,qwent"], "empty host name"),
        (["--hosts", "chas,"], "empty host name"),
        (["--hosts", ""], "empty host name"),
        (["--hosts", "chas qwent"], "not a host name"),
        (["--hosts"], "needs a value"),
        (["--class"], "needs a value"),
        (["--out"], "needs a value"),
        (["--class", "chas="], "empty class"),
        (["--no-such-option"], "unknown option"),
    ],
)
def test_bad_arguments_are_a_not_run_gate_line_before_anything_starts(lab: dict, args: list[str], why: str) -> None:
    cp = subprocess.run(
        ["bash", str(SCRIPT), *PLAN_ARGS, *args], capture_output=True, text=True, check=False,
        env=lab["env"], timeout=60,
    )
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN"), cp.stdout + cp.stderr
    assert why in _last(cp)
    assert not (lab["dir"] / "calls").exists()


def test_one_host_is_one_part_with_every_start(lab: dict) -> None:
    cp = _script(lab, "--hosts", "chas", "--dry-run")
    runs = [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]
    assert cp.returncode == 0 and len(runs) == 1
    assert sorted(runs[0].split("--from-version ")[1].split()[0].split(",")) == sorted(STARTS)


def test_the_class_is_per_host_when_asked(lab: dict) -> None:
    cp = _script(lab, "--class", "chas=lab-m,qwent=lab-4c8g", "--dry-run")
    runs = [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]
    assert cp.returncode == 0
    assert "--host chas! -c lab-m " in runs[0] and "--host qwent! -c lab-4c8g " in runs[1]
    cp = _script(lab, "--class", "lab-4c8g", "--dry-run")
    assert cp.stdout.count("-c lab-4c8g ") == 2
    cp = _script(lab, "--class", "qwent=lab-4c8g", "--dry-run")
    assert "--host chas! -c lab-m " in cp.stdout


def test_every_part_gets_the_run_id_and_the_merge_is_given_the_plan(lab: dict) -> None:
    cp = _script(lab, "--dry-run")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    runs = [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]
    ids = {ln.split("--run-id ")[1].split()[0] for ln in runs}
    assert len(runs) == 2 and len(ids) == 1
    merge = next(ln for ln in cp.stdout.splitlines() if "upgrade_rehearsal_merge.py merge" in ln)
    assert f"--run-id {ids.pop()}" in merge
    planned = merge.split("--expect-starts ")[1].split()[0].split(",")
    assert sorted(planned) == sorted(STARTS)


def test_the_script_starts_one_lab_remote_run_per_host_pinned_with_the_bang(lab: dict) -> None:
    cp = _script(lab, "--dry-run")
    runs = [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]
    hosts = [ln.split("--host ")[1].split()[0] for ln in runs]
    assert hosts == ["chas!", "qwent!"], "one part per host, pinned with the ! form: a copy takes one run at a time"
    assert all("-c lab-m" in ln and "tests/e2e/upgrade-rehearsal.sh" in ln for ln in runs)
    outs = [ln.split("--json-out ")[1].split()[0] for ln in runs]
    assert len(set(outs)) == 2
    assert [ln.split("--fetch ")[1].split()[0] for ln in runs] == outs
    starts = [ln.split("--from-version ")[1].split()[0] for ln in runs]
    assert sorted(",".join(starts).split(",")) == sorted(STARTS)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_prints_not_run_interrupted_and_stops_the_parts(lab: dict, sig: signal.Signals) -> None:
    for host in ("chas", "qwent"):
        (lab["dir"] / f"{host}.sleep").write_text("")
    proc = subprocess.Popen(
        ["bash", str(SCRIPT), *PLAN_ARGS, "--out", lab["out"]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=lab["env"],
    )
    pids: list[int] = []
    try:
        pid_files = [lab["dir"] / "chas.pid", lab["dir"] / "qwent.pid"]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not all(f.is_file() and f.read_text().strip() for f in pid_files):
            time.sleep(0.2)
        pids = [int(f.read_text()) for f in pid_files]
        assert all(_alive(pid) for pid in pids), "both parts are running before the signal"
        proc.send_signal(sig)
        text, _ = proc.communicate(timeout=60)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and any(_alive(pid) for pid in pids):
            time.sleep(0.2)
        survivors = [pid for pid in pids if _alive(pid)]
        assert not survivors, f"the parts outlived the script: {survivors}"
    finally:
        if proc.poll() is None:
            proc.kill()
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
    assert proc.returncode == 2, text
    assert text.strip().splitlines()[-1] == f"{GATE} NOT RUN: interrupted"


def test_the_help_text_is_the_header_without_lint_directives() -> None:
    cp = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True, check=False)
    assert cp.returncode == 0 and "Usage:" in cp.stdout and "shellcheck" not in cp.stdout


def test_parts_that_ran_another_tree_than_this_worktree_are_not_run(lab: dict) -> None:
    """Both parts agree with each other, and not with the worktree the script ran from: a code change
    after the run (or a run of another checkout) voids it."""
    _host(lab, "chas", rc=2, tree="b" * 40)
    _host(lab, "qwent", rc=2, tree="b" * 40)
    cp = _script(lab)
    last = _last(cp)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN"), cp.stdout
    assert "voids it" in last and "bbbbbbbbbbbb" in last


def test_the_merge_prints_the_tree_on_its_summary_and_part_lines(lab: dict) -> None:
    _host(lab, "chas", rc=2)
    _host(lab, "qwent", rc=2)
    cp = _script(lab)
    sha, _ = mg.git_identity(REPO)
    assert cp.returncode == 0, cp.stdout
    assert sum(1 for ln in cp.stdout.splitlines() if ln.startswith("part part-") and f"tree {sha[:12]}" in ln) == 2
    assert any(ln.startswith(f"tree {sha[:12]} (") for ln in cp.stdout.splitlines())
