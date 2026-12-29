# SPDX-License-Identifier: AGPL-3.0-or-later
"""``nx command-context continuation`` under a caller's time budget (nexus-od6ju.2).

The compaction checkpoint runs the command under a bound and kills it at the end of it. These tests pin what the command
does about that: each section is flushed as it is printed, ``NX_CONTINUATION_BUDGET_S`` keeps every child inside the
caller's bound and says which section ran out of time, ``NX_CONTINUATION_FOR=checkpoint`` computes only what the
checkpoint keeps, and the timings go to stderr. Without either variable the output is what it was.

git is real, and ``bd``, ``gh`` and ``nx`` are real programs on ``PATH``, so the subprocess boundary is the product's.
The command runs as a child process wherever time or buffering is what is under test.
"""
from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from nexus.commands import continuation_context
from tests._module_seam import setattr_in
from tests._platform import IS_WINDOWS, WINDOWS_SHEBANG, install_windows_exe_fake
from tests._settle import FakeClock, settle

SCRIPT = Path(__file__).resolve().parents[1] / "conexus" / "hooks" / "scripts" / "compact_checkpoint.py"
SKIPPED = "- (skipped: the time budget ran out)"
CONTEXT = [sys.executable, "-c", "from nexus.cli import main; main()", "command-context", "continuation"]


def _context(preamble_bound_s: float) -> list[str]:
    """The real command with the preambles' own 15 s bound replaced, so a test can outlast it or go under it."""
    shim = ("from nexus.commands import command_context as cc; "
            f"cc._PREAMBLE_TIMEOUT = {preamble_bound_s}; from nexus.cli import main; main()")
    return [sys.executable, "-c", shim, "command-context", "continuation"]



#: Each fake appends its argv to ``<name>.log`` beside itself and its pid to ``<name>.pids``.
_PROLOGUE = """
import os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, NAME + ".log"), "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
with open(os.path.join(here, NAME + ".pids"), "a", encoding="utf-8") as pids:
    pids.write(str(os.getpid()) + "\\n")
"""
_ANSWERS = {
    "bd": 'print("o nexus-r0001 ready one" if "ready" in sys.argv else "o nexus-p0001 in progress one")',
    "gh": 'print("gh version 9" if "--version" in sys.argv else "PR #7 -> develop: a title")',
    "nx": 'print("a memory title")',
}
#: Longer than any budget here, and short enough that a child the test could not kill goes by itself.
_HANG = "time.sleep(20)"


def _install(bindir: Path, name: str, body: str) -> None:
    script = f"NAME = {name!r}\n{_PROLOGUE}\n{body}\n"
    if IS_WINDOWS:
        install_windows_exe_fake(bindir, name, f"{WINDOWS_SHEBANG}\n{script}")
        return
    path = bindir / name
    path.write_text(f"#!{sys.executable}\n{script}", encoding="utf-8")
    path.chmod(0o755)


def _git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.invalid", "GIT_COMMITTER_NAME": "a",
           "GIT_COMMITTER_EMAIL": "a@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, encoding="utf-8",
                          check=True, timeout=30)
    return done.stdout.strip()


class World:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.repo, self.bin, self.config = tmp_path / "repo", tmp_path / "bin", tmp_path / "cfg"
        for directory in (self.repo, self.bin, self.config):
            directory.mkdir()
        _git(self.repo, "init", "-q", "-b", "feature/x")
        (self.repo / "tracked.txt").write_text("one\n", encoding="utf-8")
        _git(self.repo, "add", "tracked.txt")
        _git(self.repo, "commit", "-q", "-m", "first commit")
        (self.repo / "loose.txt").write_text("two\n", encoding="utf-8")
        for name, body in _ANSWERS.items():
            _install(self.bin, name, body)
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        monkeypatch.setenv("NEXUS_CONFIG_DIR", str(self.config))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
        monkeypatch.setenv("NX_IDENTITY_BIND", "0")
        monkeypatch.setenv("NX_IDENTITY_LEASE", "0")
        for name in ("NX_CONTINUATION_BUDGET_S", "NX_CONTINUATION_FOR", "PYTHONUNBUFFERED"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(self.repo)

    def hang(self, *names: str, body: str = _HANG) -> None:
        for name in names:
            _install(self.bin, name, body)

    def asked(self, name: str) -> list[str]:
        log = self.bin / f"{name}.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def run(self, argv: list[str] = CONTEXT, **env: str) -> tuple[subprocess.CompletedProcess[str], float]:
        started = time.monotonic()
        done = subprocess.run(argv, env={**os.environ, **env}, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60, cwd=str(self.repo))
        return done, time.monotonic() - started

    def startup(self) -> float:
        """What this box takes to start ``nx`` and reach the command, so a bound is judged on the command's own time."""
        started = time.monotonic()
        subprocess.run([*CONTEXT, "--help"], capture_output=True, timeout=60, check=True, cwd=str(self.repo))
        return time.monotonic() - started


def _own_total(done: subprocess.CompletedProcess[str]) -> float:
    """The command's own elapsed time, from its last stderr line. A bound judged on it leaves out the interpreter's start,
    which a startup timed in another run cannot stand in for on a loaded host (7.47 s against a 7.33 s bound on a CI
    shard)."""
    return json.loads(done.stderr.strip().splitlines()[-1].removeprefix("continuation-timings "))["total"]


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def _section(out: str, heading: str) -> str:
    """The lines under *heading*, up to the next heading."""
    assert heading in out, out
    return re.split(r"(?m)^##", out.split(heading, 1)[1])[0]


def _normalised(out: str) -> str:
    """The output with what differs between two runs replaced: the handoff's nonce, the expiry and the session."""
    out = re.sub(r"[0-9a-f]{32}", "N", out)
    out = re.sub(r"(?m)^(    expires-at:) \S+", r"\1 T", out)
    out = re.sub(r"(?m)^(    session:) \S+", r"\1 S", out)
    return out


# -- without either variable ----------------------------------------------------------------------------------------------


def test_without_the_variables_the_output_is_what_it_was(world: World) -> None:
    done, _ = world.run()
    assert done.returncode == 0, done.stderr
    head = _git(world.repo, "log", "--oneline", "-1")
    out = _normalised(done.stdout)
    target = re.search(r"^\*\*Target file:\*\* `(.+)`$", out, re.M)
    assert target
    body, _sep, handoff = out.partition("### Continuation file\n")
    assert body == (
        f"**Target file:** `{target.group(1)}`\n\n"
        "**Topic:** current branch feature/x\n\n"
        "## Working state\n\n"
        f"- **cwd:** `{os.getcwd()}`\n- **branch:** `feature/x`\n- **HEAD:** `{head}`\n"
        "- **upstream:** (no upstream)\n- **ahead/behind:** ? / ?\n\n"
        "### Uncommitted\n?? loose.txt\n\n"
        f"### Recent commits (last 10 on this branch)\n{head}\n\n"
        "### Open PRs from this branch\nPR #7 -> develop: a title\n\n"
        "### In-progress beads\no nexus-p0001 in progress one\n\n"
        "### Ready beads (top 10)\no nexus-r0001 ready one\n\n"
        "### nx memory (repo_active) titles\n" + ("a memory title\n\n" if not IS_WINDOWS else "(no active-project memory)\n\n")
        + "### Feedback memories (auto-memory dir, if present)\n(none; auto-memory not configured for this repo)\n\n"
    )
    assert "The handoff starts with these four lines exactly:" in handoff
    assert "continuation-timings" not in done.stderr and "continuation-child" not in done.stderr


def test_an_unreadable_budget_is_no_budget(world: World) -> None:
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="soon")
    assert done.returncode == 0 and SKIPPED not in done.stdout and "### Ready beads" in done.stdout
    assert "continuation-timings" not in done.stderr


# -- flushed as printed ---------------------------------------------------------------------------------------------------

#: A child that never answers inside a kill test's deadline, so output held back behind it never arrives.
_HANG_PAST_THE_TEST = "time.sleep(120)"


def _killed_once_it_printed(world: World, hung: str, wanted: tuple[str, ...], **env: str) -> str:
    """The output of the real command, killed as soon as it has printed *wanted* while *hung* is still running. The
    preambles' own bound is put out of reach, so *hung* cannot be timed out and let the rest through."""
    world.hang(hung, body=_HANG_PAST_THE_TEST)
    proc = subprocess.Popen(_context(600), cwd=str(world.repo), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            env={**os.environ, **env})
    received: list[bytes] = []

    def drain() -> None:
        while chunk := os.read(proc.stdout.fileno(), 4096):
            received.append(chunk)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        settle(lambda: [w for w in wanted if w.encode() not in b"".join(received)], deadline=60,
               what=f"the sections that do not wait for {hung}")
    finally:
        proc.kill()
        proc.wait(timeout=30)
        pids = world.bin / f"{hung}.pids"
        for line in pids.read_text(encoding="utf-8").split() if pids.exists() else []:
            try:  # the hung child runs in its own group, which nothing else is left to end
                os.kill(int(line), getattr(signal, "SIGKILL", signal.SIGTERM))
            except OSError:
                pass
        reader.join(timeout=30)
    return b"".join(received).decode("utf-8", "replace")


def test_sections_printed_before_a_kill_reach_the_pipe(world: World) -> None:
    """No budget and no ``PYTHONUNBUFFERED``: a child killed while ``bd`` hangs has already delivered what finished."""
    out = _killed_once_it_printed(world, "bd", ("?? loose.txt", "### Recent commits", "PR #7 -> develop"))
    assert "- **branch:** `feature/x`" in out
    assert "### In-progress beads" not in out, "the kill came while bd was still hanging"


@pytest.mark.parametrize(("hung", "kept"), [
    ("bd", ("?? loose.txt", "### Recent commits", "PR #7 -> develop")),
    ("gh", ("?? loose.txt", "### Recent commits", "o nexus-p0001 in progress one")),
], ids=["bd-hangs", "gh-hangs"])
def test_a_killed_checkpoint_run_has_delivered_every_section_that_finished(world: World, hung: str, kept: tuple[str, ...]) -> None:
    """A section waiting for another's child is a section the kill takes: checkpoint mode prints each as it finishes."""
    out = _killed_once_it_printed(world, hung, kept, NX_CONTINUATION_FOR="checkpoint", NX_CONTINUATION_BUDGET_S="300")
    assert "- **branch:** `feature/x`" in out


# -- a budget -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("hung", [("bd",), ("bd", "gh")], ids=["a-hung-bd", "a-hung-bd-and-gh"])
def test_a_budget_is_kept_and_the_finished_sections_are_whole(world: World, hung: tuple[str, ...]) -> None:
    """Two hung children used to be two 15 s waits in a row: more than the caller's whole bound."""
    world.hang(*hung)
    done, elapsed = world.run(NX_CONTINUATION_BUDGET_S="5")
    assert done.returncode == 0, done.stderr
    assert _own_total(done) <= 5 + 1, done.stderr
    assert elapsed < 15, elapsed  # under one of the old waits, whatever the host's start costs
    out = done.stdout
    assert "- **branch:** `feature/x`" in out and "?? loose.txt" in _section(out, "### Uncommitted")
    assert "first commit" in _section(out, "### Recent commits")
    assert re.search(r"- \(bd timed out after \d+(\.\d+)?s\)", _section(out, "### In-progress beads")), out
    assert SKIPPED in _section(out, "### Ready beads"), "the second bd call had no time left"
    prs = _section(out, "### Open PRs from this branch")
    assert ("timed out" in prs) if "gh" in hung else ("PR #7" in prs)
    assert "(gh not installed)" not in out


@pytest.mark.skipif(IS_WINDOWS, reason="Windows kills the child's job; there is no process table read")
def test_ending_a_child_does_not_wait_on_the_process_table(world: World) -> None:
    """A hard group kill normally reads the table first, to spare a ``multiprocessing`` resource tracker; on a loaded box
    that alone outlasts a budget. ``bd`` and ``gh`` start no such pool, so they are killed at once. Checkpoint mode, so that
    nothing else in the command asks ``ps``."""
    world.hang("bd", "gh")
    _install(world.bin, "ps", _HANG)
    done, elapsed = world.run(NX_CONTINUATION_BUDGET_S="5", NX_CONTINUATION_FOR="checkpoint")
    assert done.returncode == 0, done.stderr
    assert _own_total(done) <= 5 + 1, done.stderr
    assert elapsed < 15, elapsed
    assert "timed out" in _section(done.stdout, "### In-progress beads")
    assert world.asked("ps") == []


def test_the_time_spent_starting_up_comes_out_of_the_budget(world: World) -> None:
    """The caller counts from the spawn and names the moment it wants the output by. A command that began late has less
    than its budget, and still ends with its timings."""
    startup = world.startup()
    world.hang("bd")
    done, elapsed = world.run(NX_CONTINUATION_BUDGET_S="30", NX_CONTINUATION_DEADLINE=f"{time.time() + startup + 4:.3f}")
    assert done.returncode == 0, done.stderr
    assert elapsed <= startup + 9, (elapsed, startup)
    assert done.stderr.strip().splitlines()[-1].startswith("continuation-timings "), done.stderr
    assert "timed out" in _section(done.stdout, "### In-progress beads")


def test_an_unreadable_deadline_leaves_the_budget_as_it_is(world: World) -> None:
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="30", NX_CONTINUATION_DEADLINE="soon")
    assert done.returncode == 0 and SKIPPED not in done.stdout and "o nexus-r0001 ready one" in done.stdout


def test_a_child_is_given_less_than_what_is_left_so_that_there_is_time_to_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(100.0)
    setattr_in(monkeypatch, continuation_context, "time.monotonic", clock)
    short, long = continuation_context._Run(10.0), continuation_context._Run(40.0)
    clock.advance(3.0)
    assert short.timeout() == 6.0, "a second is kept back to end the child, print and exit"
    assert long.timeout() == 15.0 and long.timeout(cap=math.inf) == 36.0


def test_checkpoint_mode_gives_bd_the_rest_of_the_budget(world: World) -> None:
    """The one child that is still slow on a loaded box. In checkpoint mode nothing waits behind it."""
    world.hang("bd", body='time.sleep(5)\nprint("o nexus-p0001 in progress one")')
    kept, _ = world.run(_context(3), NX_CONTINUATION_BUDGET_S="60", NX_CONTINUATION_FOR="checkpoint")
    assert "o nexus-p0001 in progress one" in _section(kept.stdout, "### In-progress beads"), kept.stdout
    full, _ = world.run(_context(3), NX_CONTINUATION_BUDGET_S="60")
    assert "bd timed out after 3s" in _section(full.stdout, "### In-progress beads"), full.stdout


def test_the_reads_of_the_work_tree_take_no_optional_lock(world: World) -> None:
    """``git status`` rewrites a stale index under ``index.lock``. A child killed for time leaves that lock behind."""
    os.utime(world.repo / "tracked.txt", (1_000_000, 1_000_000))  # the index now holds a stale time for it
    index = world.repo / ".git" / "index"
    before = index.read_bytes()
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="30")
    assert "?? loose.txt" in done.stdout
    assert index.read_bytes() == before, "the command wrote the index"
    _git(world.repo, "status")
    assert index.read_bytes() != before, "a plain status does write it here, so the assertion above means something"


def test_a_failed_child_keeps_its_exit_code(world: World) -> None:
    world.hang("bd", body='print("Error: dolt server unreachable", file=sys.stderr)\nsys.exit(3)')
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="30")
    rows = [json.loads(ln.removeprefix("continuation-child ")) for ln in done.stderr.splitlines()
            if ln.startswith("continuation-child ")]
    assert {r["rc"] for r in rows if r["cmd"] == "bd list" and "rc" in r} == {3}, done.stderr


def test_a_spent_budget_says_so_and_claims_nothing_else(world: World) -> None:
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="0")
    assert done.returncode == 0, done.stderr
    for heading in ("### Open PRs", "### In-progress beads", "### Ready beads", "### nx memory"):
        assert SKIPPED in _section(done.stdout, heading), heading
    for false_claim in ("(not a git repo)", "(gh not installed)", "(none)", "(no beads found)", "(no active-project memory)"):
        assert false_claim not in done.stdout, false_claim
    assert world.asked("bd") == [] and world.asked("gh") == [] and world.asked("nx") == []


def test_a_start_that_ate_the_whole_budget_still_delivers_the_git_reads(world: World) -> None:
    """A command that began 23 s into a 23 s budget. The git reads take milliseconds and are the working state itself, so
    they have a small bound of their own that the deadline does not take away."""
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="23", NX_CONTINUATION_DEADLINE=f"{time.time():.3f}",
                        NX_CONTINUATION_FOR="checkpoint")
    assert done.returncode == 0, done.stderr
    assert "- **branch:** `feature/x`" in done.stdout, done.stdout
    assert "?? loose.txt" in _section(done.stdout, "### Uncommitted")
    assert "first commit" in _section(done.stdout, "### Recent commits")
    assert SKIPPED in _section(done.stdout, "### In-progress beads") and world.asked("bd") == []


def test_what_the_git_reads_may_take_past_the_budget_is_bounded(world: World) -> None:
    world.hang("git")
    done, elapsed = world.run(NX_CONTINUATION_BUDGET_S="0")
    assert done.returncode == 0, done.stderr
    assert 1 <= len(world.asked("git")) <= 2, world.asked("git")  # two hung reads spend the whole allowance
    assert _own_total(done) <= 3 + 3, done.stderr
    assert elapsed < 15, elapsed
    assert "timed out" in _section(done.stdout, "## Working state")


def test_a_bd_that_ran_out_of_time_is_recorded_as_a_timeout(world: World) -> None:
    world.hang("bd")
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="5")
    rows = [json.loads(ln.removeprefix("continuation-child ")) for ln in done.stderr.splitlines()
            if ln.startswith("continuation-child ")]
    assert [r["rc"] for r in rows if r["cmd"] == "bd list" and "rc" in r] == ["timeout"], done.stderr


def test_a_budgeted_run_first_says_when_its_body_began(world: World) -> None:
    """The caller knows when it spawned the command; this line tells it how much of the bound went to starting up."""
    before = time.time()
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="30")
    after = time.time()
    first = next(ln for ln in done.stderr.splitlines() if ln.startswith("continuation-"))
    assert first.startswith("continuation-started "), done.stderr
    assert before - 0.01 <= json.loads(first.removeprefix("continuation-started "))["at"] <= after + 0.01
    unbudgeted, _ = world.run()
    assert "continuation-started" not in unbudgeted.stderr


def test_a_budget_writes_the_timings_to_stderr_without_content(world: World) -> None:
    done, _ = world.run(NX_CONTINUATION_BUDGET_S="30")
    assert done.returncode == 0, done.stderr
    lines = done.stderr.strip().splitlines()
    assert lines[-1].startswith("continuation-timings "), done.stderr
    timings = json.loads(lines[-1].removeprefix("continuation-timings "))
    assert {"working-state", "uncommitted", "commits", "open-prs", "in-progress-beads", "ready-beads", "memory-titles",
            "total"} <= set(timings), timings
    assert all(isinstance(v, (int, float)) and v >= 0 for v in timings.values())
    children = [json.loads(ln.removeprefix("continuation-child ")) for ln in lines if ln.startswith("continuation-child ")]
    finished = [c for c in children if "rc" in c]
    assert {"git status", "git log", "gh pr list", "bd list", "bd ready", "nx memory list"} <= {c["cmd"] for c in finished}
    assert all({"cmd", "start", "finish", "remaining", "rc"} <= set(c) for c in finished), finished
    assert len(children) == 2 * len(finished), "each child is named before it is waited for, so a kill shows which one hung"
    telemetry = "\n".join(ln for ln in lines if ln.startswith("continuation-"))
    for secret in (str(world.repo), "loose.txt", "first commit", "nexus-p0001", "a title"):
        assert secret not in telemetry, secret


# -- checkpoint mode ------------------------------------------------------------------------------------------------------


def _checkpoint_script():
    spec = importlib.util.spec_from_file_location("compact_checkpoint_for_budget_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._load_siblings()
    return module


def test_checkpoint_mode_computes_only_what_the_checkpoint_keeps(world: World) -> None:
    old = world.config / "continuations" / "i1" / f"{'a' * 32}.md"
    old.parent.mkdir(parents=True)
    old.write_text("x", encoding="utf-8")
    os.utime(old, (1_000_000, 1_000_000))  # far past the week a prune keeps
    full, _ = world.run()
    assert not old.exists(), "a full run prunes; that is what makes the next assertion mean something"
    old.write_text("x", encoding="utf-8")
    os.utime(old, (1_000_000, 1_000_000))
    for leftover in world.bin.glob("*.log"):
        leftover.unlink()
    before = sorted(p for p in (world.config / "continuations").rglob("*"))

    done, _ = world.run(NX_CONTINUATION_FOR="checkpoint")

    assert done.returncode == 0, done.stderr
    assert sorted(p for p in (world.config / "continuations").rglob("*")) == before, "nothing created, nothing pruned"
    shaping = _checkpoint_script()._continuation_state
    headings = [ln for ln in done.stdout.splitlines() if ln.startswith("### ")]
    assert sorted(h.split(" (")[0] for h in headings) == ["### In-progress beads", "### Open PRs from this branch",
                                                         "### Recent commits", "### Uncommitted"]
    assert all(h.startswith(shaping.KEEP_ORDER) for h in headings)
    assert not [h for h in headings if h.startswith(shaping.OMIT_SECTIONS)], "nothing the checkpoint drops is computed"
    assert "**Target file:**" not in done.stdout
    assert world.asked("nx") == [] and all("ready" not in call for call in world.asked("bd"))
    assert shaping.shape_state(done.stdout) == shaping.shape_state(full.stdout), "the checkpoint keeps exactly what it kept"


def test_checkpoint_mode_skips_the_commit_scope_audit(world: World) -> None:
    (world.repo / ".nexus").mkdir()
    (world.repo / ".nexus" / "project.json").write_text(json.dumps({"commit_scope_audit": "run-the-audit"}), encoding="utf-8")
    full, _ = world.run()
    assert "### Commit-scope audit" in full.stdout and "run-the-audit" in full.stdout, full.stdout
    kept, _ = world.run(NX_CONTINUATION_FOR="checkpoint")
    assert "### Uncommitted" in kept.stdout and "### Commit-scope audit" not in kept.stdout
