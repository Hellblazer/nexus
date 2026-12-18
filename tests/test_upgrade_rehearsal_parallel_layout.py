# SPDX-License-Identifier: AGPL-3.0-or-later
"""The layout of the parallel 6e script (tests/e2e/upgrade-rehearsal-parallel.sh, nexus-zzbtl): one part per start, each
run from its own stable detached worktree, with the clean-tree, lock and HEAD checks before any ``lab-remote`` run, the
verdict and evidence copied out of the part worktree into ``$OUT``, and the seed fetch to every host.

The fake ``lab-remote`` and the sandbox repository are those of ``tests/test_upgrade_rehearsal_parallel_script.py``; the
parts root is a temporary directory (``NEXUS_6E_PARTS_ROOT``). The fake runs in the part's worktree, so the directory a
part ran from is what it records.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

from tests._settle import settle

from tests._rehearsal_parts import DEFAULT_STARTS, GIT_QUIET, make_sandbox, mg
from tests.test_upgrade_rehearsal_parallel_script import (  # noqa: F401  (lab is a fixture)
    GATE,
    PLAN_ARGS,
    PLANNED,
    _all,
    _alive,
    _calls,
    _last,
    _runs,
    _script,
    _start,
    lab,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


def _head(lab: dict) -> str:
    return _git(lab["repo"], "rev-parse", "HEAD").strip()


def _worktrees(lab: dict) -> list[str]:
    return [ln.split()[1] for ln in _git(lab["repo"], "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ")]


def test_every_start_is_a_part_run_from_its_own_worktree_at_the_release_head(lab: dict) -> None:
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout + cp.stderr
    parts: Path = lab["parts"]
    ran = {c[2]: Path(c[3]) for c in _calls(lab)}
    assert ran == {s: parts / f"part-{i + 1}" for i, s in enumerate(DEFAULT_STARTS)}, "part N is start N of the serial order"
    head = _head(lab)
    for i in range(len(DEFAULT_STARTS)):
        assert _git(parts / f"part-{i + 1}", "rev-parse", "HEAD").strip() == head
    detached = [ln for ln in _git(lab["repo"], "worktree", "list", "--porcelain").splitlines() if ln == "detached"]
    assert len(detached) == len(DEFAULT_STARTS)
    assert sorted(w for w in _worktrees(lab) if w != str(lab["repo"].resolve())) == sorted(
        str(parts / f"part-{i + 1}") for i in range(len(DEFAULT_STARTS))
    )


def test_the_driver_prints_the_release_sha_and_every_parts_head_before_any_dispatch(lab: dict) -> None:
    _all(lab)
    cp = _script(lab)
    head = _head(lab)
    lines = cp.stdout.splitlines()
    assert f"RELEASE_SHA {head}" in lines
    for n in range(1, len(DEFAULT_STARTS) + 1):
        assert f"part {n} HEAD {head}" in lines
    last_head = max(i for i, ln in enumerate(lines) if " HEAD " in ln)
    first_dispatch = next(i for i, ln in enumerate(lines) if ln.startswith("part 1 on "))
    assert lines.index(f"RELEASE_SHA {head}") < first_dispatch and last_head < first_dispatch


def test_a_part_whose_head_is_not_the_release_head_is_not_run_before_any_dispatch(lab: dict) -> None:
    real = shutil.which("git")
    git = lab["bin"] / "git"
    git.write_text(f'#!/bin/sh\ncase "$*" in "-C "*"/part-2 rev-parse HEAD") echo {"b" * 40}; exit 0 ;; esac\nexec {real} "$@"\n')
    git.chmod(0o755)
    _all(lab)
    cp = _script(lab)
    last = _last(cp)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN"), cp.stdout
    assert "part 2" in last and "b" * 40 in last and f"RELEASE_SHA {_head(lab)}" in last
    assert _calls(lab) == [], "no lab-remote run was started"
    assert not (lab["parts"] / ".lock").exists(), "the lock is released when the run ends NOT RUN"
    assert not (lab["repo"] / lab["out"]).exists()


def test_a_release_worktree_with_a_tracked_change_is_not_run(lab: dict) -> None:
    with (lab["repo"] / "pyproject.toml").open("a") as f:
        f.write("# an uncommitted edit\n")
    _all(lab)
    cp = _script(lab)
    last = _last(cp)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN") and "uncommitted changes to tracked files" in last, cp.stdout
    assert "pyproject.toml" in last, "the file is named"
    assert _calls(lab) == [] and not lab["parts"].exists(), "nothing was made or started"
    assert not (lab["repo"] / lab["out"]).exists()


def test_an_untracked_file_in_the_release_worktree_does_not_stop_the_run(lab: dict) -> None:
    """The merge's tree identity is HEAD and tracked changes: an untracked file (a profile, a scratch note) is in no part."""
    (lab["repo"] / "default.profraw").write_text("x")
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout
    assert not any((lab["parts"] / f"part-{i + 1}" / "default.profraw").exists() for i in range(len(DEFAULT_STARTS)))


def test_the_part_worktrees_are_reused_and_put_back_at_head(lab: dict, tmp_path: Path) -> None:
    _all(lab)
    first = _script(lab)
    assert first.returncode == 0 and first.stdout.count("(created)") == len(DEFAULT_STARTS) and "(reused)" not in first.stdout
    before = sorted(_worktrees(lab))
    part1: Path = lab["parts"] / "part-1"
    (part1 / "pyproject.toml").write_text("tampered\n")  # a tracked edit
    (part1 / "stale-verdict.json").write_text("{}")  # an untracked file
    (part1 / "output").mkdir()
    (part1 / "output" / "ignored").write_text("x")
    (lab["repo"] / ".gitignore").write_text("output/\n")  # ignored files go too
    _git(lab["repo"], "add", ".gitignore")
    subprocess.run([*GIT_QUIET, "-C", str(lab["repo"]), "commit", "-q", "-m", "ignore"], check=True)
    lab["out"] = lab["out"] + "-again"
    (lab["dir"] / "calls").unlink()
    _all(lab)  # the verdicts name the tree of the new commit
    second = _script(lab)
    assert second.returncode == 0, second.stdout
    assert second.stdout.count("(reused)") == len(DEFAULT_STARTS) and "(created)" not in second.stdout
    assert sorted(_worktrees(lab)) == before, "no worktree was added"
    assert not (part1 / "stale-verdict.json").exists() and not (part1 / "output").exists()
    assert (part1 / "pyproject.toml").read_text() != "tampered\n"
    assert _git(part1, "rev-parse", "HEAD").strip() == _head(lab), "moved to the new release HEAD"


def test_a_part_path_that_is_not_a_worktree_is_not_run(lab: dict) -> None:
    (lab["parts"] / "part-3").mkdir(parents=True)
    (lab["parts"] / "part-3" / "x").write_text("x")
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 2 and "is not a git worktree" in _last(cp) and _calls(lab) == []


def test_a_lock_held_by_a_live_driver_is_not_run_and_is_left_alone(lab: dict) -> None:
    lab["parts"].mkdir()
    holder = subprocess.Popen(["sleep", "60"])
    try:
        os.symlink(str(holder.pid), lab["parts"] / ".lock")
        _all(lab)
        cp = _script(lab)
        last = _last(cp)
        assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN") and f"pid {holder.pid}" in last, cp.stdout
        assert _calls(lab) == [] and os.readlink(lab["parts"] / ".lock") == str(holder.pid), "the holder's lock is untouched"
        assert not (lab["parts"] / "part-1").exists()
    finally:
        holder.kill()
        holder.wait()


def test_a_lock_of_a_dead_pid_is_taken_over_and_released_at_the_end(lab: dict) -> None:
    dead = subprocess.Popen(["true"])
    dead.wait()
    lab["parts"].mkdir()
    os.symlink(str(dead.pid), lab["parts"] / ".lock")
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout
    assert not (lab["parts"] / ".lock").is_symlink(), "released"


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_releases_the_lock(lab: dict, sig: signal.Signals) -> None:
    for start in DEFAULT_STARTS:
        (lab["dir"] / f"{start}.sleep").write_text("")
    proc = subprocess.Popen(
        ["bash", str(lab["script"]), *PLAN_ARGS, "--out", lab["out"]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=lab["env"],
    )
    pids: list[int] = []
    try:
        pid_files = [lab["dir"] / f"{s}.pid" for s in DEFAULT_STARTS]
        settle(lambda: [f.name for f in pid_files if not (f.is_file() and f.read_text().strip())], 60, interval=0.2,
               what="every part's pid file")
        pids = [int(f.read_text()) for f in pid_files]
        assert os.readlink(lab["parts"] / ".lock") == str(proc.pid), "the running driver holds it"
        proc.send_signal(sig)
        proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
    assert proc.returncode == 2 and not (lab["parts"] / ".lock").is_symlink()


def test_each_parts_verdict_and_evidence_are_copied_out_of_its_worktree(lab: dict) -> None:
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout
    out = lab["repo"] / lab["out"]
    for i, start in enumerate(DEFAULT_STARTS, start=1):
        assert (out / f"part-{i}.json").is_file(), "the file the merge reads"
        ev = out / f"part-{i}" / "evidence" / f"from-{start}" / "logs" / "upgrade.chunks.jsonl"
        assert ev.read_text() == f"evidence of {start}\n"
    commands = (out / "commands.txt").read_text()
    assert "--evidence-dir .6e-run/" in commands and commands.count("--fetch .6e-run/") == 2 * len(DEFAULT_STARTS)
    assert commands.count("collect ") == len(DEFAULT_STARTS) and "(cd " + str(lab["parts"] / "part-1") in commands


def test_evidence_of_a_failed_part_is_copied_too(lab: dict) -> None:
    _all(lab)
    _start(lab, "8.2.0", rc=1, verdict=False, line=f"{GATE} FAILED: wheel build failed (see x)")
    cp = _script(lab)
    assert cp.returncode == 1
    n = DEFAULT_STARTS.index("8.2.0") + 1
    out = lab["repo"] / lab["out"]
    assert (out / f"part-{n}" / "evidence" / "from-8.2.0" / "logs" / "upgrade.chunks.jsonl").is_file()
    assert not (out / f"part-{n}.json").exists()


def test_the_dispatch_passes_the_evidence_dir_and_the_driver_flags_follow(lab: dict) -> None:
    runs = _runs(_script(lab, "--dry-run", "--", "--rows-floor", "5"))
    assert len(runs) == len(DEFAULT_STARTS)
    for ln in runs:
        assert "--evidence-dir .6e-run/" in ln and ln.endswith("--rows-floor 5")
        assert ln.index("--evidence-dir") < ln.index("--rows-floor")


def test_a_dry_run_makes_no_worktree_no_lock_and_no_output(lab: dict) -> None:
    cp = _script(lab, "--dry-run")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    assert not lab["parts"].exists() and not (lab["repo"] / lab["out"]).exists()
    assert f"part 1 in {lab['parts'] / 'part-1'}" in cp.stdout.replace("DRY RUN: ", "")
    assert f"RELEASE_SHA {_head(lab)}" in cp.stdout


def test_the_parts_root_defaults_to_nexus_wt_beside_the_main_checkout(lab: dict) -> None:
    env = {k: v for k, v in lab["env"].items() if k != "NEXUS_6E_PARTS_ROOT"}
    lab["env"] = env
    cp = _script(lab, "--dry-run")
    want = Path(os.path.realpath(lab["repo"])).parent / "nexus-wt" / ".6e-parts" / "part-1"
    assert any(str(want) in ln for ln in cp.stdout.splitlines() if "part 1 in" in ln), cp.stdout


def test_a_linked_release_worktree_puts_the_parts_beside_the_main_checkout_not_beside_itself(lab: dict, tmp_path: Path) -> None:
    linked = tmp_path / "elsewhere" / "rel"
    _git(lab["repo"], "worktree", "add", "-q", "--detach", str(linked))
    lab["env"] = {k: v for k, v in lab["env"].items() if k != "NEXUS_6E_PARTS_ROOT"}
    lab["script"] = linked / "tests" / "e2e" / "upgrade-rehearsal-parallel.sh"
    cp = _script(lab, "--dry-run")
    assert cp.returncode == 0, cp.stdout + cp.stderr
    want = Path(os.path.realpath(lab["repo"])).parent / "nexus-wt" / ".6e-parts" / "part-1"
    assert any(str(want) in ln for ln in cp.stdout.splitlines() if "part 1 in" in ln), cp.stdout


def test_the_dry_run_fetches_each_start_to_its_host_and_to_the_other_linux_hosts_only(lab: dict) -> None:
    lab["env"] = {**lab["env"], "NEXUS_UPGRADE_REHEARSAL_SEED_FETCH": "1"}
    cp = _script(lab, "--dry-run")
    fetches = [ln for ln in cp.stdout.splitlines() if "upgrade_rehearsal_seed_store.py fetch" in ln]
    assert len(fetches) == 2, "one fetch per Linux host a part can run on (chas plans them all, qwent takes a relay), not per part"
    got = {ln.split("--to ")[1].split()[0]: ln.split("--from-version ")[1].split()[0].split(",") for ln in fetches}
    linux = ["8.7.1", "8.2.0"]  # 8.2.0+engine-first folds into its base; every Linux host gets every start planned on one
    assert got == {"nxtest@chas": linux, "nxtest@qwent-test": linux}
    assert cp.stdout.index("seed_store.py fetch") < cp.stdout.index("DRY RUN: lab-remote")


def test_a_host_no_part_is_planned_on_and_that_cannot_receive_one_is_not_fetched_to(lab: dict) -> None:
    lab["env"] = {**lab["env"], "NEXUS_UPGRADE_REHEARSAL_SEED_FETCH": "1"}
    cp = _script(lab, "--hosts", "chas,hellmini", "--slots", "chas=5", "--dry-run")
    fetches = [ln for ln in cp.stdout.splitlines() if "upgrade_rehearsal_seed_store.py fetch" in ln]
    assert [ln.split("--to ")[1].split()[0] for ln in fetches] == ["nxtest@chas"], "everything is planned on chas; hellmini gets nothing"


def test_the_parts_are_dispatched_longest_first_and_keep_their_serial_numbers(lab: dict) -> None:
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout
    dispatched = [int(ln.split()[1]) for ln in cp.stdout.splitlines() if " on " in ln and ln.startswith("part ")]
    by_seconds = sorted(range(len(DEFAULT_STARTS)), key=lambda i: (-mg.plan_weight(DEFAULT_STARTS[i]), i))
    assert dispatched == [i + 1 for i in by_seconds] == [2, 3, 1]
    ran = {c[2]: Path(c[3]) for c in _calls(lab)}
    assert ran == {s: lab["parts"] / f"part-{i}" for i, s in enumerate(DEFAULT_STARTS, start=1)}, "part N ran start N whatever its place in the dispatch"
    out = lab["repo"] / lab["out"]
    commands = (out / "commands.txt").read_text().splitlines()
    assert [ln.split(":")[0] for ln in commands if ln.startswith("part ")] == [f"part {i}" for i in range(1, 4)]


def test_hosts_name_the_hosts_in_order_of_preference(lab: dict) -> None:
    cp = _script(lab, "--hosts", "hellmini,chas", "--dry-run")
    got = {ln.split("--from-version ")[1].split()[0]: ln.split("--host ")[1].split()[0] for ln in _runs(cp)}
    names = ["hellmini", "chas"]
    want = mg.assign(DEFAULT_STARTS, [1, 3])  # hellmini has one slot, chas three; three starts over four slots is one round
    assert got == {s: names[i] for s, i in zip(DEFAULT_STARTS, want, strict=True)}
    assert got["8.2.0"] == "hellmini", "the longest start goes to the first host named"
    assert PLANNED["8.2.0"] == "chas"


def test_another_registered_worktree_whose_directory_is_away_is_still_registered_after_the_parts_are_made(lab: dict, tmp_path: Path) -> None:
    """`git worktree prune` would have unregistered it (the review's blocker): a worktree on a detached disk, or one moved by hand."""
    away = tmp_path / "other-wt"
    _git(lab["repo"], "worktree", "add", "-q", "--detach", str(away))
    moved = tmp_path / "other-wt.moved"
    away.rename(moved)
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 0, cp.stdout
    listed = [ln for ln in _git(lab["repo"], "worktree", "list", "--porcelain").splitlines() if ln.startswith("worktree ") and ln.endswith("/other-wt")]
    assert len(listed) == 1, "still registered"
    assert "prunable" in _git(lab["repo"], "worktree", "list", "--porcelain")


def test_the_release_worktrees_untracked_and_ignored_files_survive_a_run(lab: dict) -> None:
    (lab["repo"] / ".gitignore").write_text("scratch/\n")
    _git(lab["repo"], "add", ".gitignore")
    subprocess.run([*GIT_QUIET, "-C", str(lab["repo"]), "commit", "-q", "-m", "ignore"], check=True)
    (lab["repo"] / "scratch").mkdir()
    (lab["repo"] / "scratch" / "keep").write_text("k")
    (lab["repo"] / "notes.txt").write_text("n")
    _all(lab)
    assert _script(lab).returncode == 0
    assert (lab["repo"] / "scratch" / "keep").read_text() == "k" and (lab["repo"] / "notes.txt").read_text() == "n"


def test_a_part_path_that_links_to_the_release_worktree_is_refused_and_nothing_is_reset(lab: dict) -> None:
    (lab["repo"] / "notes.txt").write_text("n")  # untracked: a `clean -fdx` through the link would remove it
    lab["parts"].mkdir()
    os.symlink(str(lab["repo"]), lab["parts"] / "part-1")
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 2 and _last(cp).startswith(f"{GATE} NOT RUN") and "part-1" in _last(cp) and "link" in _last(cp), cp.stdout
    assert (lab["repo"] / "notes.txt").read_text() == "n" and _calls(lab) == []


def test_a_part_worktree_of_another_repository_is_refused(lab: dict, tmp_path: Path) -> None:
    other = make_sandbox(tmp_path / "other")
    lab["parts"].mkdir()
    _git(other, "worktree", "add", "-q", "--detach", str(lab["parts"] / "part-2"))
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 2 and "another repository" in _last(cp) and _calls(lab) == [], cp.stdout


def test_an_interrupt_waits_for_the_parts_to_end_before_it_releases_the_lock(lab: dict) -> None:
    for start in DEFAULT_STARTS:
        (lab["dir"] / f"{start}.slowterm").write_text("")
    proc = subprocess.Popen(
        ["bash", str(lab["script"]), *PLAN_ARGS, "--out", lab["out"]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=lab["env"],
    )
    pids: list[int] = []
    try:
        pid_files = [lab["dir"] / f"{s}.pid" for s in DEFAULT_STARTS]
        settle(lambda: [s for s in DEFAULT_STARTS if not (lab["dir"] / f"{s}.trapped").is_file()
                        or not lab["dir"].joinpath(f"{s}.pid").read_text().strip()], 60, interval=0.2,
               what="every part's TERM trap")
        pids = [int(f.read_text()) for f in pid_files]
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        text, _ = proc.communicate(timeout=60)
        took = time.monotonic() - started
        assert took >= 1.5, f"the driver ended in {took:.1f} s, before the parts' own 2 s teardown"
        assert not any(_alive(pid) for pid in pids), "every part is gone by the time the driver ends"
        assert not (lab["parts"] / ".lock").is_symlink()
    finally:
        if proc.poll() is None:
            proc.kill()
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
    assert proc.returncode == 2 and text.strip().splitlines()[-1] == f"{GATE} NOT RUN: interrupted"


def test_a_release_worktree_that_is_a_part_worktree_is_not_run_and_nothing_is_reset(lab: dict) -> None:
    """Run from inside the parts root, the driver would reset and `clean -fdx` the tree it runs from."""
    part = lab["parts"] / "part-1"
    lab["parts"].mkdir()
    _git(lab["repo"], "worktree", "add", "-q", "--detach", str(part))
    (part / "notes.txt").write_text("n")  # untracked: the reset of part-1 would remove it
    lab["script"] = part / "tests" / "e2e" / "upgrade-rehearsal-parallel.sh"
    _all(lab)
    cp = _script(lab)
    last = _last(cp)
    assert cp.returncode == 2 and last.startswith(f"{GATE} NOT RUN") and "under the parts root" in last and "part-1" in last, cp.stdout
    assert (part / "notes.txt").read_text() == "n", "nothing was reset"
    assert _calls(lab) == [] and not (lab["parts"] / ".lock").exists() and not (part / lab["out"]).exists()
    assert not (lab["parts"] / "part-2").exists(), "no other part worktree was made"


def test_a_release_worktree_reached_through_a_link_into_the_parts_root_is_refused_too(lab: dict, tmp_path: Path) -> None:
    part = lab["parts"] / "part-3"
    lab["parts"].mkdir()
    _git(lab["repo"], "worktree", "add", "-q", "--detach", str(part))
    link = tmp_path / "via-link"
    os.symlink(str(part), link)
    lab["script"] = link / "tests" / "e2e" / "upgrade-rehearsal-parallel.sh"
    _all(lab)
    cp = _script(lab)
    assert cp.returncode == 2 and "under the parts root" in _last(cp) and _calls(lab) == [], cp.stdout


def test_a_part_that_ignores_the_term_is_killed_after_the_wait_and_the_lock_is_released(lab: dict) -> None:
    for start in DEFAULT_STARTS:
        (lab["dir"] / f"{start}.ignoreterm").write_text("")
    lab["env"] = {**lab["env"], "NEXUS_6E_INTERRUPT_WAIT": "2"}
    proc = subprocess.Popen(
        ["bash", str(lab["script"]), *PLAN_ARGS, "--out", lab["out"]],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=lab["env"],
    )
    pids: list[int] = []
    try:
        pid_files = [lab["dir"] / f"{s}.pid" for s in DEFAULT_STARTS]
        settle(lambda: [s for s in DEFAULT_STARTS if not (lab["dir"] / f"{s}.trapped").is_file()
                        or not lab["dir"].joinpath(f"{s}.pid").read_text().strip()], 60, interval=0.2,
               what="every part's ignored TERM")
        pids = [int(f.read_text()) for f in pid_files]
        proc.send_signal(signal.SIGTERM)
        text, _ = proc.communicate(timeout=60)
        settle(lambda: [pid for pid in pids if _alive(pid)], 15.0, interval=0.1, what="parts the driver left alive:")
        assert not (lab["parts"] / ".lock").is_symlink()
    finally:
        if proc.poll() is None:
            proc.kill()
        for pid in pids:
            if _alive(pid):
                os.kill(pid, signal.SIGKILL)
    assert "still running after 2 s" in text and text.count("(SIGKILL)") == len(DEFAULT_STARTS), text
    assert proc.returncode == 2 and text.strip().splitlines()[-1] == f"{GATE} NOT RUN: interrupted"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 directory")
def test_a_copy_that_fails_is_said_and_the_run_still_ends_with_the_merge(lab: dict) -> None:
    _all(lab)
    (lab["dir"] / "8.2.0.unreadable").write_text("")
    try:
        cp = _script(lab)
    finally:
        for d in (lab["parts"]).glob("part-*/.6e-run/*/evidence"):
            d.chmod(0o755)
    assert cp.returncode == 0 and _last(cp).startswith(f"{GATE} PASSED"), cp.stdout
    assert f"part {DEFAULT_STARTS.index('8.2.0') + 1}: could not copy all of its evidence" in cp.stdout


def test_the_collect_line_of_commands_txt_can_be_run_twice_without_nesting_the_evidence(lab: dict) -> None:
    _all(lab)
    assert _script(lab).returncode == 0
    out = lab["repo"] / lab["out"]
    line = next(ln for ln in (out / "commands.txt").read_text().splitlines() if ln.startswith("collect 2: "))[len("collect 2: "):]
    for _ in range(2):
        subprocess.run(["bash", "-c", line], check=True, cwd=lab["repo"])
    ev = out / "part-2" / "evidence"
    assert (ev / "from-8.2.0" / "logs" / "upgrade.chunks.jsonl").is_file() and not (ev / "evidence").exists()
