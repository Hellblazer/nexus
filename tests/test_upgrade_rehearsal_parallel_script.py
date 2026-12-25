# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parallel 6e script (tests/e2e/upgrade-rehearsal-parallel.sh), run against a fake ``lab-remote`` on PATH
(nexus-6e-parallel, review round 1).

The script runs from a throwaway git repository holding copies of the files it needs (``make_sandbox``), so the
clean-tree and part-worktree rules apply to a tree the test controls; the part worktrees go under a temporary
``NEXUS_6E_PARTS_ROOT``. The fake answers per start (one part is one start) from files in a directory: the verdict
a part writes (its run id filled in from the ``--run-id`` the script gives it), the gate line it prints, the exit code
it ends with, or a sleep. It runs in the part's worktree, as the real one does, and writes the files in that tree.
What is under test is what the script does with those outcomes: the commands it builds, the files it leaves for the
merge, the gate line it ends on, and the argument and ``--out`` checks it makes before it starts anything. The layout
rules (a worktree per part, the lock, the clean-tree and HEAD checks) are in ``test_upgrade_rehearsal_parallel_layout.py``.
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

from tests._rehearsal_parts import DEFAULT_STARTS, GATE, PLAN_PUBLISHED, REPO, _part, make_sandbox, mg

SCRIPT = REPO / "tests" / "e2e" / "upgrade-rehearsal-parallel.sh"
PLAN_ARGS = ["--candidate", "8.8.0", "--published-versions", ",".join(PLAN_PUBLISHED)]
CLEAN = f"{GATE} NOT THE RELEASE GATE (--from-version): starts x passed under non-default settings to y"
FAKE = r"""#!/usr/bin/env bash
host=""; out=""; rid=""; cls=""; start=""; evd=""
printf '%s\n' "$@" >"$FAKE_LAB_DIR/args.$$"
while [ $# -gt 0 ]; do
    case "$1" in
        --host) host="$2"; shift 2 ;;
        -c) cls="$2"; shift 2 ;;
        --from-version) start="$2"; shift 2 ;;
        --json-out) out="$2"; shift 2 ;;
        --run-id) rid="$2"; shift 2 ;;
        --evidence-dir) evd="$2"; shift 2 ;;
        *) shift ;;
    esac
done
d="$FAKE_LAB_DIR"
echo "$host $cls $start $PWD" >>"$d/calls"
echo $$ >"$d/$start.pid"
[ -f "$d/$start.sleep" ] && exec sleep 60
if [ -f "$d/$start.ignoreterm" ]; then  # a run that does not end on TERM: the driver has to kill it (exec keeps the ignore)
    trap '' TERM
    : >"$d/$start.trapped"
    exec sleep 60
fi
if [ -f "$d/$start.slowterm" ]; then  # takes 2 s to end after a TERM, as lab-remote does tearing down a host run
    trap 'kill $c 2>/dev/null; sleep 2; exit 143' TERM
    sleep 60 & c=$!
    : >"$d/$start.trapped"
    wait
fi
if [ -f "$d/$start.json" ]; then
    mkdir -p "$(dirname "$out")"
    sed "s/__RUN_ID__/$rid/" "$d/$start.json" >"$out"
fi
if [ -n "$evd" ]; then
    mkdir -p "$evd/from-$start/logs"
    echo "evidence of $start" >"$evd/from-$start/logs/upgrade.chunks.jsonl"
fi
[ -f "$d/$start.unreadable" ] && chmod 000 "$evd"
[ -f "$d/$start.line" ] && cat "$d/$start.line"
exit "$(cat "$d/$start.rc")"
"""


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[dict]:
    fake_dir = tmp_path / "fake"
    bin_dir = tmp_path / "bin"
    fake_dir.mkdir()
    bin_dir.mkdir()
    (bin_dir / "lab-remote").write_text(FAKE)
    (bin_dir / "lab-remote").chmod(0o755)
    repo = make_sandbox(tmp_path / "release")
    out = f"output/upgrade-rehearsal-parallel/test-{uuid.uuid4().hex[:8]}"
    # the seed fetch ssh's to the pool hosts: off here, and pinned in tests/test_upgrade_rehearsal_parallel_seed_fetch.py
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_LAB_DIR": str(fake_dir),
           "NEXUS_UPGRADE_REHEARSAL_SEED_FETCH": "0", "NEXUS_6E_PARTS_ROOT": str(tmp_path / "parts")}
    yield {"dir": fake_dir, "out": out, "env": env, "repo": repo, "parts": tmp_path / "parts", "bin": bin_dir,
           "script": repo / "tests" / "e2e" / "upgrade-rehearsal-parallel.sh"}


HOSTS = ["chas", "qwent", "hellmini"]
SLOTS = [1, 1, 1]  # the default slots of chas, qwent and hellmini
#: the host each start is planned on with the default three hosts: chas 8.2.0, qwent 8.2.0+engine-first, hellmini the
#: newest-below start (one slot each)
PLANNED = {s: HOSTS[i] for s, i in zip(DEFAULT_STARTS, mg.assign(DEFAULT_STARTS, SLOTS), strict=True)}


def _script(lab: dict, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(lab["script"]), *PLAN_ARGS, "--out", lab["out"], *args],
        capture_output=True, text=True, check=False, env=lab["env"], timeout=120,
    )


def _start(lab: dict, start: str, *, rc: int, verdict: bool = True, line: str | None = CLEAN, **part) -> None:
    """What the fake lab-remote does for the part that runs ``start``."""
    d: Path = lab["dir"]
    (d / f"{start}.json").unlink(missing_ok=True)  # a part that writes no verdict replaces an earlier one
    (d / f"{start}.line").unlink(missing_ok=True)
    if verdict:
        sha, diff = mg.git_identity(lab["repo"])  # the tree the script runs from: the merge ties the parts to it
        part = {"tree": sha, "diff": diff, **part}
        data = _part([start], host=PLANNED[start], run_id="__RUN_ID__", **{"expected": DEFAULT_STARTS, **part})
        (d / f"{start}.json").write_text(json.dumps(data))
    if line:
        (d / f"{start}.line").write_text(line + "\n")
    (d / f"{start}.rc").write_text(f"{rc}\n")


def _all(lab: dict, *, rc: int = 2, **kw) -> None:
    for start in DEFAULT_STARTS:
        _start(lab, start, rc=rc, **kw)


def _calls(lab: dict) -> list[list[str]]:
    path: Path = lab["dir"] / "calls"
    return [ln.split(" ", 3) for ln in path.read_text().splitlines()] if path.exists() else []


def _last(cp: subprocess.CompletedProcess[str]) -> str:
    return cp.stdout.strip().splitlines()[-1]


def test_clean_parts_merge_to_the_gate_passed(lab: dict) -> None:
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert _last(cp).startswith(f"{GATE} PASSED: from ")
    out = lab["repo"] / lab["out"]
    assert (out / "part-1.rc").read_text().strip() == "2" and (out / "merged.json").is_file()
    assert sorted((c[0], c[1], c[2]) for c in _calls(lab)) == sorted(
        (PLANNED[s], "lab-mac-m" if PLANNED[s] == "hellmini" else "lab-m", s) for s in DEFAULT_STARTS)
    assert "part-1.json" in (out / "commands.txt").read_text()


def test_a_part_that_dies_with_exit_1_and_no_verdict_is_failed(lab: dict) -> None:
    _all(lab)
    _start(lab, "8.2.0", rc=1, verdict=False, line=f"{GATE} FAILED: wheel build failed (see x)")
    cp = _script(lab)
    assert cp.returncode == 1 and _last(cp).startswith(f"{GATE} FAILED"), cp.stdout
    assert "wheel build failed" in _last(cp)
    assert "left no verdict file" in cp.stdout


def test_a_surviving_postmaster_fails_the_gate_though_the_verdict_says_passed(lab: dict) -> None:
    _all(lab)
    _start(lab, "8.2.0", rc=1, line=f"{GATE} FAILED: postmaster 9 from y survived the run (was: {CLEAN})")
    cp = _script(lab)
    assert cp.returncode == 1 and "postmaster 9" in _last(cp)


def test_an_ssh_drop_is_not_run(lab: dict) -> None:
    _all(lab)
    _start(lab, "8.2.0", rc=255, verdict=False, line=None)
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN"), cp.stdout
    assert "exit 255" in _last(cp)


def test_a_failed_fetch_is_not_run(lab: dict) -> None:
    _all(lab)
    _start(lab, "8.2.0", rc=2, verdict=False)  # the run ended well and its file never came back
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN")
    assert "fetch failed" in _last(cp)


def test_a_part_of_another_run_cannot_reach_the_merge(lab: dict) -> None:
    _all(lab)
    data = json.loads((lab["dir"] / "8.2.0.json").read_text())
    data["part"]["run_id"] = "an-older-run"  # the fake writes it back as-is: a stale verdict
    (lab["dir"] / "8.2.0.json").write_text(json.dumps(data))
    cp = _script(lab)
    assert cp.returncode == 2 and "stale file" in _last(cp)


def test_an_out_directory_that_exists_is_refused_and_nothing_starts(lab: dict) -> None:
    stale = lab["repo"] / lab["out"]
    stale.mkdir(parents=True)
    (stale / "part-1.json").write_text("{}")
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN") and "already exists" in _last(cp)
    assert not (lab["dir"] / "calls").exists(), "no lab-remote run was started"
    assert (stale / "part-1.json").read_text() == "{}"


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["--hosts", "chas!,qwent"], "a host name only"),
        (["--hosts", "chas,chas"], "twice"),
        (["--hosts", "chas,,qwent"], "empty host name"),
        (["--hosts", "chas,"], "empty host name"),
        (["--hosts", ""], "empty host name"),
        (["--hosts", "chas qwent"], "not a host name"),
        (["--hosts"], "needs a value"),
        (["--class"], "needs a value"),
        (["--out"], "needs a value"),
        (["--class", "chas="], "empty class"),
        (["--slots"], "needs a value"),
        (["--slots", "chas"], "needs host=N"),
        (["--slots", "chas="], "needs host=N"),
        (["--slots", "chas=0"], "needs host=N"),
        (["--slots", "chas=x"], "needs host=N"),
        (["--slots", "chas=2,,qwent=1"], "empty entry"),
        (["--slots", "dgx=2"], "not in --hosts"),
        (["--hosts", "chas,dgx"], "HOST_OS"),
        (["--hosts", "dgx", "--dry-run"], "not in the host table HOST_OS (chas=linux,qwent=linux,hellmini=darwin)"),
        (["--no-such-option"], "unknown option"),
    ],
)
def test_bad_arguments_are_a_not_run_gate_line_before_anything_starts(lab: dict, args: list[str], why: str) -> None:
    cp = subprocess.run(
        ["bash", str(lab["script"]), *PLAN_ARGS, *args], capture_output=True, text=True, check=False,
        env=lab["env"], timeout=60,
    )
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN"), cp.stdout + cp.stderr
    assert why in _last(cp)
    assert not (lab["dir"] / "calls").exists()


def test_one_host_runs_every_part(lab: dict) -> None:
    cp = _script(lab, "--hosts", "chas", "--dry-run")
    runs = [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]
    assert cp.returncode == 0 and len(runs) == len(DEFAULT_STARTS)
    assert all("--host chas " in ln for ln in runs)
    assert sorted(ln.split("--from-version ")[1].split()[0] for ln in runs) == sorted(DEFAULT_STARTS)


def test_the_default_plan_gives_chas_qwent_and_hellmini_one_start_each(lab: dict) -> None:
    cp = _script(lab, "--dry-run")
    got = {ln.split("--from-version ")[1].split()[0]: ln.split("--host ")[1].split()[0] for ln in _runs(cp)}
    assert got == {"8.2.0": "chas", "8.2.0+engine-first": "qwent", "8.7.1": "hellmini"}, "the default set has neither 7.76.0 nor a 7.x"
    assert "DRY RUN: slots chas=1,qwent=1,hellmini=1" in cp.stdout
    assert "second round" not in cp.stdout, "three starts fit the three slots"


def test_slots_override_the_defaults_per_host_and_a_second_round_is_said_once(lab: dict) -> None:
    cp = _script(lab, "--slots", "chas=1", "--hosts", "chas,qwent", "--dry-run")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert "DRY RUN: slots chas=1,qwent=1" in cp.stdout
    got = {ln.split("--from-version ")[1].split()[0]: ln.split("--host ")[1].split()[0] for ln in _runs(cp)}
    want = mg.assign(DEFAULT_STARTS, [1, 1])
    assert got == {s: HOSTS[i] for s, i in zip(DEFAULT_STARTS, want, strict=True)}
    assert mg.rounds(len(DEFAULT_STARTS), [1, 1]) == 2
    notes = [ln for ln in cp.stdout.splitlines() if "second round" in ln]
    assert len(notes) == 1 and "3 starts over 2 slots" in notes[0]
    assert not any(w in cp.stdout for w in ("one after another", "would wait", "longer than")), "slots are placement only"


def test_a_real_run_with_a_second_round_says_so_in_its_output_once(lab: dict) -> None:
    _all(lab)
    cp = _script(lab, "--hosts", "chas", "--slots", "chas=1")
    assert cp.returncode == 0, cp.stdout
    assert sum("second round" in ln for ln in cp.stdout.splitlines()) == 1
    assert {c[0] for c in _calls(lab)} == {"chas"}


def _runs(cp: subprocess.CompletedProcess[str]) -> list[str]:
    return [ln for ln in cp.stdout.splitlines() if ln.startswith("DRY RUN: lab-remote")]


def test_the_class_is_per_host_when_asked(lab: dict) -> None:
    runs = _runs(_script(lab, "--class", "chas=lab-m,qwent=lab-4c8g", "--dry-run"))
    assert {PLANNED[ln.split("--from-version ")[1].split()[0]] for ln in runs} == {"chas", "qwent", "hellmini"}, "a part on each host"
    for ln in runs:
        start = ln.split("--from-version ")[1].split()[0]
        assert f"--host {PLANNED[start]} -c {dict(chas='lab-m', qwent='lab-4c8g', hellmini='lab-mac-m')[PLANNED[start]]} " in ln, ln
    cp = _script(lab, "--class", "lab-4c8g", "--dry-run")
    assert cp.stdout.count("-c lab-4c8g ") == len(DEFAULT_STARTS) - 1, "hellmini's part takes the mac class"
    cp = _script(lab, "--class", "qwent=lab-4c8g", "--dry-run")
    assert "--host chas -c lab-m " in cp.stdout and "--host hellmini -c lab-mac-m " in cp.stdout
    assert "--host qwent -c lab-4c8g " in cp.stdout and cp.stdout.count("-c lab-4c8g ") == 1, "only the qwent part takes the qwent class"


def _classes(cp: subprocess.CompletedProcess[str]) -> dict[str, str]:
    """host -> the class of its part's lab-remote command."""
    assert cp.returncode == 0, cp.stdout + cp.stderr
    return {ln.split("--host ")[1].split()[0]: ln.split(" -c ")[1].split()[0] for ln in _runs(cp)}


@pytest.mark.parametrize(
    ("spec", "chas", "qwent", "hellmini"),
    [
        (None, "lab-m", "lab-m", "lab-mac-m"),
        ("lab-s", "lab-s", "lab-s", "lab-mac-s"),
        ("lab-4c8g", "lab-4c8g", "lab-4c8g", "lab-mac-m"),
        ("lab-l", "lab-l", "lab-l", "lab-mac-m"),
        ("lab-xl", "lab-xl", "lab-xl", "lab-mac-m"),
        ("lab-6c18g", "lab-6c18g", "lab-6c18g", "lab-mac-m"),
        ("lab-16c16g", "lab-16c16g", "lab-16c16g", "lab-mac-m"),  # a linux class the script does not list
        ("chas=lab-s,qwent=lab-4c8g", "lab-s", "lab-4c8g", "lab-mac-m"),
        ("lab-m,hellmini=lab-mac-s", "lab-m", "lab-m", "lab-mac-s"),
        ("lab-s,hellmini=lab-m", "lab-s", "lab-s", "lab-m"),  # a named host's class is passed as given
        ("lab-mac-m,chas=lab-m,qwent=lab-m", "lab-m", "lab-m", "lab-mac-m"),
    ],
)
def test_a_macos_host_gets_the_mac_class_of_a_linux_class(lab: dict, spec: str | None, chas: str, qwent: str, hellmini: str) -> None:
    """nexus-wdst1: `lab-remote --host hellmini -c lab-m` is refused (linux class, macos host), so that part died at once."""
    args = ["--class", spec] if spec else []
    assert _classes(_script(lab, *args, "--dry-run")) == {"chas": chas, "qwent": qwent, "hellmini": hellmini}


@pytest.mark.parametrize(
    ("spec", "said"),
    [
        (None, "lab-m as lab-mac-m"),
        ("lab-l", "lab-l as lab-mac-m"),
        ("lab-16c16g", "lab-16c16g as lab-mac-m"),
        ("lab-s", None),
        ("lab-4c8g", None),
        ("lab-m,hellmini=lab-mac-s", None),
    ],
)
def test_a_class_reduced_for_a_macos_host_is_said_in_one_line(lab: dict, spec: str | None, said: str | None) -> None:
    cp = _script(lab, *(["--class", spec] if spec else []), "--dry-run")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    lines = [ln for ln in cp.stdout.splitlines() if "is a macOS host" in ln]
    if said is None:
        assert lines == []
    else:
        assert len(lines) == 1 and "hellmini" in lines[0] and said in lines[0], lines


def test_a_real_run_says_the_reduced_class_once(lab: dict) -> None:
    _all(lab)
    cp = _script(lab, "--class", "lab-l")
    assert [ln for ln in cp.stdout.splitlines() if "is a macOS host" in ln] == [
        "hellmini is a macOS host: its part runs lab-l as lab-mac-m, a smaller grant (6c/10G)"], cp.stdout


def test_every_part_gets_the_run_id_and_the_merge_is_given_the_plan(lab: dict) -> None:
    cp = _script(lab, "--dry-run")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    runs = _runs(cp)
    ids = {ln.split("--run-id ")[1].split()[0] for ln in runs}
    assert len(runs) == len(DEFAULT_STARTS) and len(ids) == 1
    merge = next(ln for ln in cp.stdout.splitlines() if "upgrade_rehearsal_merge.py merge" in ln)
    assert f"--run-id {ids.pop()}" in merge
    planned = merge.split("--expect-starts ")[1].split()[0].split(",")
    assert sorted(planned) == sorted(DEFAULT_STARTS)


def test_the_dispatch_names_the_host_plainly_and_pins_nothing(lab: dict) -> None:
    """A part may move when its host is full: no `!` anywhere in a lab-remote command."""
    cp = _script(lab, "--dry-run")
    runs = _runs(cp)
    assert "!" not in "".join(runs), "no ! pin: lab-remote may move a part when the host is full"
    assert [ln.split("--host ")[1].split()[0] for ln in runs] == [PLANNED[s] for s in DEFAULT_STARTS]
    assert all("tests/e2e/upgrade-rehearsal.sh" in ln for ln in runs)
    outs = [ln.split("--json-out ")[1].split()[0] for ln in runs]
    assert all(o.startswith(".6e-run/") and o.endswith("/part.json") for o in outs), "inside the part's own worktree"
    assert [ln.split("--fetch ")[1].split()[0] for ln in runs] == outs
    assert [ln.split("--from-version ")[1].split()[0] for ln in runs] == DEFAULT_STARTS, "one start per part, in the serial order"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_prints_not_run_interrupted_and_stops_the_parts(lab: dict, sig: signal.Signals) -> None:
    for start in DEFAULT_STARTS:
        (lab["dir"] / f"{start}.sleep").write_text("")
    proc = subprocess.Popen(
        ["bash", str(lab["script"]), *PLAN_ARGS, "--out", lab["out"]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=lab["env"],
    )
    pids: list[int] = []
    try:
        pid_files = [lab["dir"] / f"{start}.pid" for start in DEFAULT_STARTS]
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
    _all(lab, tree="b" * 40)
    cp = _script(lab)
    last = _last(cp)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN"), cp.stdout
    assert "voids it" in last and "bbbbbbbbbbbb" in last


def test_the_merge_prints_the_tree_on_its_summary_and_part_lines(lab: dict) -> None:
    _all(lab)
    cp = _script(lab)
    sha, _ = mg.git_identity(lab["repo"])
    assert cp.returncode == 0, cp.stdout
    assert sum(1 for ln in cp.stdout.splitlines() if ln.startswith("part part-") and f"tree {sha[:12]}" in ln) == len(DEFAULT_STARTS)
    assert any(ln.startswith(f"tree {sha[:12]} (") for ln in cp.stdout.splitlines())
