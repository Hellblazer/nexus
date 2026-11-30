#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run pytest on native Windows (qwent's Windows side) for a commit, by hand.

CI's Windows set runs only on the ``win-release`` runner, after a push, so a
Windows-only red used to be found a CI run late. This runs the same thing
before the push, in the slot ``lab-run-win`` shares with that runner (the
labrun README, "Windows native builds"):

    uv run scripts/windows_hand_test.py --check                       # does this branch need it?
    uv run scripts/windows_hand_test.py --session wren -- tests/hooks/test_x.py
    uv run scripts/windows_hand_test.py --session wren --set          # CI's Windows set; NOT the engine-backed label-windows job
    uv run scripts/windows_hand_test.py --session wren --with-engine -- tests/test_chunk_seed.py   # needs the real engine

It tests a COMMIT (default ``HEAD``); ``--uncommitted`` adds the working
tree's uncommitted changes as a patch applied after checkout, for an agent
that cannot commit. Without it a dirty tree is warned about. It works under ``C:\\build\\hand\\<session>\\nexus``
(a partial clone made on first use and kept), checks out the commit, applies
CI's own checkout fixup step, and runs
``lab-run-win.cmd uv run --python 3.13 --frozen pytest ... -p no:cacheprovider``
with ``NX_TEST_T2_SUBSTRATE=none``, as the CI job does. A commit that is not
in ``origin/develop`` travels as an incremental git bundle over scp. ``--set``
reads the pytest arguments of the set's step and then the git-guard-windows job's
(those tests under xdist), and runs both CI floor steps after them; it excludes the
engine-backed ``label-windows`` job (``--with-engine``);
``--check`` reads the workflow's ``on.push.paths`` and says
whether this branch's diff touches them, marking the hits only the label-windows job covers
"needs --with-engine". Everything CI-specific is read from
the workflow file, never copied, so a hand run cannot drift from CI.

``--with-engine`` runs a test that needs the real engine (the service jar and its Postgres bundle: tests/test_chunk_seed.py,
the label test CI's ``label-windows`` job runs). A pool host builds the gate jar through ``lab-remote`` (it picks chas,
qwent or hellmini; ``scripts/build-gate-jar.sh``), the tool sends it to the hand checkout after the checkout and
clean, and runs pytest with ``NX_TEST_T2_SUBSTRATE`` unset. ``--jar <path>`` sends a jar already built and skips the
build. Building it in the Windows slot would hold the shared slot for minutes. Where it differs from CI's job: the
hand jar is stamped (release_version, build_ref), where CI's ``-Pprebuilt-jooq`` jar is not, so a null-version path
is not exercised; the Java runtime may differ from CI's GraalVM 25.0.3; and the jar is built from this worktree, so
``--with-engine`` takes HEAD (not ``--ref``) unless ``--jar`` names the jar. With no pytest arguments it runs the
``label-windows`` job's own Label test step and floor, read from the workflow, and says so on stderr; explicit pytest
arguments run no floor.

The jar is proved to come from the same service/ tree as the Windows checkout before it goes in: it is copied in with a
fresh mtime (the stale-jar check holds the jar's mtime against the service sources the checkout just rewrote), so
without the proof an older jar would pass that check. The build host records ``git rev-parse HEAD:service`` and
``git status --porcelain`` of the copy it builds, beside the jar; the tool refuses a dirty copy or a tree that differs
from this worktree's HEAD, and writes a sidecar ``<jar>.service-tree`` with that tree and the jar's sha256 and size.
``--jar`` requires the sidecar and checks it against the jar's bytes, so a jar refreshed by hand beside an old
sidecar is refused. The remote script compares the tree with ``git rev-parse HEAD:service`` of what Windows checked
out, after the checkout and any patch, so it holds for a bundle, an ``--uncommitted`` run and a ``--ref`` alike, and
checks the copied jar's sha256 and size. The proof covers the tree, not Maven's incremental build. A dirty service/
refuses, so ``--uncommitted`` with edits under service/ refuses. build_ref in the jar's release.properties is
<HEAD short sha>+<nonce>, not a tree, so it cannot serve.

Exit codes: pytest's own code, when its output held a pytest summary line ("N passed in Ns"); 97 when a setup step
failed (clone, fetch, checkout, the fixup step, a commit mismatch, the jar build or its copy, a missing jar), so a
setup failure is never read as a test result; 95 when the gate jar is not proved to come from the checkout's service/
tree (a mismatched, missing or unreadable sidecar, a jar whose bytes differ from the sidecar's, a dirty service/ at
build time), so a stale jar is never read as a test result either; 98 when pytest passed and the floor step failed;
96 when the run ended with exit 0 but a pytest run (each of ``--set``'s two judged on its own) printed no summary
line: a test that replaced pytest's own process (a hook script's ``execv`` at import time) ends the run silently with 0
on Windows, and 0 with no summary is not a pass (nexus-sby49.1). Any other nonzero exit is 97 when the run never
reached pytest (no ``windows_hand_test: testing <sha>`` line: a remote script that failed to parse exits 1, which would
read as "a test failed"); once pytest started, its own code stands even with no summary line (``-qq``), with a note.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
WORKFLOW: Path = REPO_ROOT / ".github" / "workflows" / "windows-pg-bundle-rehearsal.yml"
SET_STEP: str = "Windows test set"
#: CI re-checks out with LF and copies each tracked symlink's target over its
#: stub (Git for Windows has core.symlinks=false); a hand run does the same.
FIXUP_STEP: str = "Checkout fixups (LF, symlinks materialised)"
FLOOR_STEP: str = "Non-vacuity floor"
#: The git-guard tests' job (they run under xdist there) and its pytest and floor steps; --set runs them after
#: the set, since the set alone is not the whole Windows suite.
GIT_GUARD_JOB: str = "git-guard-windows"
GIT_GUARD_STEP: str = "Windows git-guard tests (xdist)"
GIT_GUARD_FLOOR_STEP: str = "Git-guard non-vacuity floor"
DEFAULT_HOST: str = "qwentescence"
LAB_RUN_WIN: str = r"C:\build\lab\lab-run-win.cmd"
CLONE_URL: str = "https://github.com/Hellblazer/nexus.git"
SETUP_FAILED: int = 97
#: --with-engine: the gate jar is not proved to come from the checkout's service/ tree (see :class:`StaleJar`).
STALE_JAR: int = 95
FLOOR_FAILED: int = 98
#: Exit 0 with no pytest summary line in the output: the run proved nothing.
NO_SUMMARY: int = 96
_ANSI_RE = re.compile(rb"\x1b\[[0-9;]*m")
_SUMMARY_RE = re.compile(
    rb"(?:(?<!\d)\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|deselected)\b.* in \d+(?:\.\d+)?s\b"
    rb"|\bno tests ran in \d)"
)
#: The label-windows job (CI's engine-backed Windows leg) and its steps; --with-engine with no pytest arguments runs them.
ENGINE_JOB: str = "label-windows"
ENGINE_TEST_STEP: str = "Label test"
ENGINE_FLOOR_STEP: str = "Non-vacuity floor"
ENGINE_JAR_NAME: str = "nexus-service-1.0-SNAPSHOT.jar"
#: The sidecar beside a jar: the service/ tree sha it was built from and the jar's sha256 and size.
STAMP_SUFFIX: str = ".service-tree"
#: Written by the build host beside the jar: the tree and the porcelain status of the copy it built.
BUILD_TREE_SUFFIX: str = ".build-tree"
BUILD_STATUS_SUFFIX: str = ".build-status"
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_TREE_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
#: The Linux class the jar build asks lab-remote for; the build is 2 cores of Maven, not a suite.
ENGINE_BUILD_CLASS: str = "lab-s"
#: lab-remote --fetch brings this directory (git-ignored) back into the worktree root.
ENGINE_OUT_DIR: str = "lab-out"
#: The remote shell command of the jar build. build-gate-jar.sh changes into service/ before it copies the jar, so a
#: relative --copy-to resolves there and the copy fails (live run 2026-11-29); $PWD is the copy's root, expanded by the
#: remote sh, so the destination is absolute. The tree and status of the copy are recorded BEFORE the build, from the
#: copy it is about to build (the build restores release.properties on exit, but a status read first is the copy's own).
_ENGINE_OUT = f'"$PWD/{ENGINE_OUT_DIR}/{ENGINE_JAR_NAME}'
ENGINE_BUILD_SCRIPT: str = (
    f'mkdir -p "$PWD/{ENGINE_OUT_DIR}" && '
    f'git rev-parse HEAD:service > {_ENGINE_OUT}{BUILD_TREE_SUFFIX}" && '
    f'git status --porcelain --untracked-files=all -- service > {_ENGINE_OUT}{BUILD_STATUS_SUFFIX}" && '
    f'scripts/build-gate-jar.sh --copy-to {_ENGINE_OUT}"'
)
#: An --uncommitted patch above this is refused: an untracked dump, not work.
MAX_PATCH_BYTES: int = 20 * 1024 * 1024

#: Every character PowerShell takes as a single-quote delimiter.
_PS_SINGLE_QUOTES: str = "'\u2018\u2019\u201a\u201b"
#: lab-run-win.cmd hands the command to cmd.exe, which re-parses these.
_CMD_METACHARS: frozenset[str] = frozenset('|&<>^%"')
_SESSION_RE = re.compile(r"[A-Za-z0-9_-]{1,40}")
_WINDOWS_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}
)

Runner = Callable[..., subprocess.CompletedProcess]


class StaleJar(Exception):
    """The gate jar is not proved to come from the checkout's service/ tree; the run ends with STALE_JAR."""


_RUN_MARK_RE = re.compile(rb"^windows_hand_test: pytest run (\d+) of (\d+)\s*$")
_TESTING_PREFIX: bytes = b"windows_hand_test: testing "


class SummaryWatch:
    """Remembers whether each pytest run's output held a pytest summary line.

    Fed the raw bytes of the remote output as they arrive (lines split across chunks are
    rejoined); :meth:`close` judges a last line with no newline. ``started`` says some
    output was seen at all, so a run that never started is not blamed for having no summary.
    ``testing`` says the script's ``windows_hand_test: testing <sha>`` line printed, so the
    checkout, fixups and jar proof were passed and pytest is next. The script prints a
    ``pytest run N of M`` line before each pytest invocation (``--set`` runs two), and a summary
    line is credited to the run whose line came last, so each run is judged on its own
    (:meth:`unsummarised`); ``seen`` is any summary line at all."""

    def __init__(self) -> None:
        self.seen = False
        self.started = False
        self.testing = False
        self.runs: list[bool] = []
        self._tail = b""

    def _judge(self, line: bytes) -> None:
        plain = _ANSI_RE.sub(b"", line)
        if plain.startswith(_TESTING_PREFIX):
            self.testing = True
        elif _RUN_MARK_RE.match(plain):
            self.runs.append(False)
        elif _SUMMARY_RE.search(plain):
            self.seen = True
            if self.runs:
                self.runs[-1] = True

    def unsummarised(self) -> list[int]:
        """The 1-based numbers of the pytest runs that began and printed no summary line."""
        return [n for n, got in enumerate(self.runs, 1) if not got]

    def feed(self, chunk: bytes) -> None:
        self.started = True
        *lines, self._tail = (self._tail + chunk).replace(b"\r\n", b"\n").split(b"\n")
        for line in lines:
            self._judge(line)

    def close(self) -> None:
        self._judge(self._tail)
        self._tail = b""


def _workflow(workflow: Path) -> dict:
    import yaml  # noqa: PLC0415 — the workflow paths need it; run through uv

    return yaml.safe_load(workflow.read_text(encoding="utf-8"))


#: The job that runs CI's Windows set. Its steps are the ones a hand run copies; another job may carry a step of
#: the same name (the label-windows job repeats the fixup and floor steps, nexus-21kr3).
SET_JOB: str = "conformance"


def ci_step_run(name: str, workflow: Path = WORKFLOW, job: str = SET_JOB) -> str:
    """The ``run`` text of the step called *name* in *job* of the workflow (exactly one)."""
    runs = [
        str(step["run"])
        for step in ((_workflow(workflow).get("jobs") or {}).get(job) or {}).get("steps") or []
        if step.get("name") == name
    ]
    if len(runs) != 1:
        raise SystemExit(f"windows_hand_test: {len(runs)} steps named {name!r} in job {job!r} of {workflow}, expected one")
    return runs[0]


def ci_step_args(name: str, workflow: Path = WORKFLOW, job: str = SET_JOB) -> list[str]:
    """The pytest arguments of the workflow step called *name*, as CI passes
    them (its ``--junitxml`` included: a floor step reads that file)."""
    words = shlex.split(ci_step_run(name, workflow, job))
    if words.count("pytest") != 1:
        raise SystemExit(f"windows_hand_test: the {name!r} step must run pytest exactly once; its shape changed")
    return words[words.index("pytest") + 1:]


def ci_set_args(workflow: Path = WORKFLOW) -> list[str]:
    """The pytest arguments of the workflow's "Windows test set" step."""
    return ci_step_args(SET_STEP, workflow)


def push_paths(workflow: Path = WORKFLOW) -> list[str]:
    """The workflow's ``on.push.paths`` filter: the files whose change makes
    CI run the Windows set, so the files a hand run should cover first."""
    doc = _workflow(workflow)
    on = doc.get("on", doc.get(True)) or {}  # YAML 1.1 reads a bare `on:` key as True
    paths = ((on.get("push") or {}).get("paths")) or []
    if not paths:
        raise SystemExit(f"windows_hand_test: no on.push.paths in {workflow}")
    return [str(p) for p in paths]


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """GitHub path-filter glob: ``**`` crosses directories, ``*`` does not."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile(rf"\A{out}\Z")


def files_needing_windows(changed: Sequence[str], workflow: Path = WORKFLOW) -> list[str]:
    pats = [_glob_to_regex(p) for p in push_paths(workflow)]
    return [f for f in changed if any(p.match(f) for p in pats)]


def engine_only_patterns(workflow: Path = WORKFLOW) -> list[str]:
    """The ``on.push.paths`` entries only the label-windows job covers, read from the workflow's own comments.

    The workflow has no per-job path filter, so the one place it says which job a path serves is the comment block
    above it. An entry belongs to the engine-backed job when the comment block directly above it names the job
    (``label-windows``) or its ``label test``. YAML drops comments, so this reads the file's lines."""
    lines = workflow.read_text(encoding="utf-8").splitlines()
    in_push = in_paths = False
    block: list[str] = []
    after_entry = True
    found: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not in_paths:
            in_push = in_push or line.startswith("  push:")
            in_paths = in_push and stripped == "paths:"
            continue
        if stripped.startswith("#"):
            if after_entry:
                block, after_entry = [], False
            block.append(stripped.lower())
        elif stripped.startswith("- "):
            after_entry = True
            text = " ".join(block)
            if ENGINE_JOB in text or "label test" in text:
                found.append(stripped[2:].strip().strip("'\""))
        elif stripped:
            break
    return found


def engine_only_hits(hits: Sequence[str], workflow: Path = WORKFLOW) -> list[str]:
    """The *hits* that match an entry only the label-windows job covers."""
    pats = [_glob_to_regex(p) for p in engine_only_patterns(workflow)]
    return [f for f in hits if any(p.match(f) for p in pats)]


def _ps_quote(word: str) -> str:
    """One argument as a PowerShell single-quoted string; every character
    PowerShell reads as a single quote is doubled."""
    return "'" + "".join(c * 2 if c in _PS_SINGLE_QUOTES else c for c in word) + "'"


def _check_pytest_arg(arg: str) -> str:
    bad = sorted(set(arg) & _CMD_METACHARS)
    if bad:
        raise SystemExit(
            f"windows_hand_test: argument {arg!r} carries {''.join(bad)!r}, which cmd.exe "
            "(lab-run-win.cmd) would re-parse; select the test another way"
        )
    return arg


#: Seconds between the client's heartbeat bytes on the run's ssh stdin.
HEARTBEAT_S: float = 5.0
#: Seconds of heartbeat silence after which the remote run ends. Above ssh's own tolerance for a dead link (the
#: qwentescence config's ServerAliveInterval 30 x ServerAliveCountMax 3 = 90 s), so a link stall that ssh survives
#: never ends a run; a false kill loses a whole run, while a late kill only holds the slot a little longer.
WATCHDOG_SILENCE_S: int = 150
#: Set in the run's ssh command; the watchdog arms only when it is set, so a hand rerun of the script over plain
#: ssh (or ssh -n, whose stdin is empty) is never ended for a heartbeat nobody sends.
HEARTBEAT_ENV: str = "NX_WIN_HAND_HEARTBEAT"

#: Ends this script's process tree when its client is gone (nexus-bj8e7). Windows OpenSSH does not end a session's
#: processes when the client goes away: measured 2026-11-03 on qwent, a killed client left pwsh, its powershell
#: parent and both sshd session processes alive, so a client killed while queued for lab-run-win left the wrapper to
#: take the build slot later and run with nobody reading it. The TCP table was no answer: a hidden process polling
#: it on qwent missed a live session's connection for whole runs, twice. The client's stdin is: the client sends a
#: byte every HEARTBEAT_S on the run's ssh stdin (:func:`run_with_heartbeat`), and a watchdog thread in this script
#: reads it. End of file (the client python died, whatever killed it, or its ssh did) or WATCHDOG_SILENCE_S without
#: a byte (a half-open link, a sleeping laptop) runs taskkill /T on this script and everything under it: setup's git
#: calls, lab-run-win's wait for the slot, pytest. It runs first, before setup, and arms only under HEARTBEAT_ENV.
#: Once the thread holds the heartbeat stream, the script's own stdin becomes NUL, so no child (git, uv, cmd,
#: pytest, a hook a test spawns) reads the beats or blocks on the pipe. A kill, or a watchdog that fails, writes a
#: line to stderr and to watchdog.log beside the run; a failure never kills. Limit: the beats prove the client
#: python is alive, not that anything reads its output (a client orphaned by a SIGKILLed `uv run` parent keeps
#: beating).


def watchdog_lines(session: str) -> list[str]:
    """The first lines of the remote script: the heartbeat watchdog (see the comment above)."""
    log = rf"C:\build\hand\{session}\watchdog.log"
    return [
        "# End this run when its client is gone (nexus-bj8e7). A watchdog failure never ends the run.",
        "try {",
        f"  if ($env:{HEARTBEAT_ENV} -eq '1') {{",
        "    $wdIn = [Console]::OpenStandardInput()",
        "    Add-Type -Namespace WinHand -Name Std -MemberDefinition @'",
        "[StructLayout(LayoutKind.Sequential)] public struct SA { public int n; public IntPtr d; public bool inherit; }",
        "[DllImport(\"kernel32.dll\", SetLastError=true)] public static extern bool SetStdHandle(int which, IntPtr h);",
        "[DllImport(\"kernel32.dll\", SetLastError=true, CharSet=CharSet.Unicode)] public static extern IntPtr "
        "CreateFileW(string name, uint access, uint share, ref SA sa, uint disposition, uint flags, IntPtr template);",
        "'@",
        "    $sa = New-Object WinHand.Std+SA; $sa.n = [Runtime.InteropServices.Marshal]::SizeOf($sa); $sa.inherit = $true",
        "    $nul = [WinHand.Std]::CreateFileW('NUL', [uint32]3221225472, 3, [ref]$sa, 3, 0, [IntPtr]::Zero)",
        "    if ($nul -eq [IntPtr]::new(-1) -or -not [WinHand.Std]::SetStdHandle(-10, $nul)) {",
        f"      \"$(Get-Date -Format o) children keep the heartbeat pipe as stdin: NUL redirect failed\" | Add-Content -LiteralPath {_ps_quote(log)} -ErrorAction SilentlyContinue",
        "      Write-Host 'windows_hand_test: NUL redirect failed; a child reading stdin can take the heartbeat'",
        "    }",
        "    $wdRunspace = [runspacefactory]::CreateRunspace(); $wdRunspace.Open()",
        "    $wdShell = [powershell]::Create(); $wdShell.Runspace = $wdRunspace",
        "    [void]$wdShell.AddScript({",
        "      param($target, $silence, $in, $log)",
        "      try {",
        "        $buf = New-Object byte[] 256",
        "        while ($true) {",
        "          $read = $in.ReadAsync($buf, 0, $buf.Length)",
        "          if (-not $read.Wait($silence * 1000)) { $why = \"no client heartbeat for $silence s\"; break }",
        "          if ($read.Result -le 0) { $why = 'the client closed its heartbeat'; break }",
        "        }",
        "      } catch {",
        "        \"$(Get-Date -Format o) watchdog failed, run continues unwatched: $_\" | Add-Content -LiteralPath $log -ErrorAction SilentlyContinue",
        "        [Console]::Error.WriteLine(\"windows_hand_test: watchdog failed, run continues unwatched: $_\")",
        "        return",
        "      }",
        "      \"$(Get-Date -Format o) $why; ending the run\" | Add-Content -LiteralPath $log -ErrorAction SilentlyContinue",
        "      [Console]::Error.WriteLine(\"windows_hand_test: $why; ending the run\")",
        "      & taskkill.exe /T /F /PID $target | Out-Null",
        f"    }}).AddArgument($PID).AddArgument({WATCHDOG_SILENCE_S}).AddArgument($wdIn).AddArgument({_ps_quote(log)})",
        "    $null = $wdShell.BeginInvoke()",
        "    Write-Host 'windows_hand_test: watchdog on the client heartbeat'",
        "  }",
        "} catch {",
        f"  \"$(Get-Date -Format o) no watchdog: $_\" | Add-Content -LiteralPath {_ps_quote(log)} -ErrorAction SilentlyContinue",
        "  Write-Host \"windows_hand_test: no watchdog ($_)\"",
        "}",
    ]


def run_with_heartbeat(argv: Sequence[str], *, interval: float = HEARTBEAT_S,
                       popen: Callable[..., subprocess.Popen] = subprocess.Popen,
                       tee: Callable[[bytes], None] | None = None) -> int:
    """Run *argv* (the run's ssh call) with a byte written to its stdin every *interval* seconds, and return its
    exit code. The remote watchdog (:func:`watchdog_lines`) ends the run on end of file or on silence. The pipe's write end
    lives only in this process, so any death of the client closes it; an exception here (SystemExit from
    :func:`end_on_signal` included) kills the child first. With *tee*, the child's stdout is read here, written
    through to this process's stdout as it arrives, and handed to *tee* (the summary watch); without it the child
    inherits stdout as before."""
    proc = popen(list(argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE if tee is not None else None)
    stop = threading.Event()
    reader: threading.Thread | None = None

    def copy_output() -> None:
        out = getattr(sys.stdout, "buffer", None)
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                return
            if out is not None:
                out.write(chunk)
                out.flush()
            else:  # a replaced stdout with no buffer (a test's capture)
                sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                sys.stdout.flush()
            tee(chunk)

    def beat() -> None:
        while not stop.wait(interval):
            try:
                proc.stdin.write(b".")
                proc.stdin.flush()
            except (OSError, ValueError):
                return

    try:
        threading.Thread(target=beat, name="windows-hand-heartbeat", daemon=True).start()
        if tee is not None:
            reader = threading.Thread(target=copy_output, name="windows-hand-output", daemon=True)
            reader.start()
        code = proc.wait()
        if reader is not None:
            reader.join()
        return code
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    finally:
        stop.set()
        try:
            proc.stdin.close()
        except OSError:
            pass


def remote_script(session: str, sha: str, pytest_args: Sequence[str], *, bundle: str | None,
                  fixup: str, floor: str | None, patch: str | None = None,
                  more_runs: Sequence[Sequence[str]] = (), more_floors: Sequence[str] = (),
                  jar: str | None = None, service_tree: str | None = None,
                  jar_sha256: str | None = None, jar_size: int | None = None) -> str:
    """The PowerShell (pwsh) script the remote side runs. Any setup failure
    (a git call's nonzero exit, a terminating error, the commit not checked
    out) exits SETUP_FAILED before pytest can run on the wrong tree.

    *more_runs* are further pytest runs after the first (the git-guard
    step), each run whatever the one before it did, as CI's ``!cancelled()``
    steps are; the first nonzero pytest code is the run's code. *more_floors*
    follow *floor*, and a red floor turns a green run into FLOOR_FAILED. *jar* is the remote path of a gate jar
    already sent: it is copied into service/target after the checkout, clean and fixup, stamped with the time of the
    copy (the stale-jar check holds the jar's mtime against the service sources, which the checkout just rewrote),
    and the run leaves NX_TEST_T2_SUBSTRATE unset so the engine tests run; a missing or empty jar exits SETUP_FAILED.
    A jar needs *service_tree*, the service/ tree sha it was built from, and its *jar_sha256* and *jar_size*: the script
    compares the tree with the checkout's ``HEAD:service`` before the copy and the copied jar's hash and size after it,
    and exits STALE_JAR on a difference. A run prints ``pytest run N of M`` before each pytest invocation."""
    if jar is not None and (service_tree is None or not _TREE_RE.fullmatch(service_tree)):
        raise ValueError("a gate jar needs the service/ tree sha it was built from")
    if jar is not None and (jar_sha256 is None or not _SHA256_RE.fullmatch(jar_sha256) or not jar_size or jar_size < 1):
        raise ValueError("a gate jar needs its sha256 and size")
    base = rf"C:\build\hand\{session}"
    repo = base + "\\nexus"
    fail = SETUP_FAILED

    def must(what: str) -> str:
        return f"if ($LASTEXITCODE -ne 0) {{ Write-Host {_ps_quote(f'windows_hand_test: {what} failed')}; exit {fail} }}"

    lines = [
        *watchdog_lines(session),
        f"trap {{ Write-Host \"windows_hand_test: setup error: $_\"; exit {fail} }}",
        "$ErrorActionPreference = 'Stop'",
        # $LASTEXITCODE is $null until a native command runs, so the clone's
        # check sits inside the branch that clones (a kept clone runs no git here).
        # A clone killed midway leaves a directory that is not a repo: remove it and clone again.
        f"if ((Test-Path {_ps_quote(repo)}) -and -not (Test-Path {_ps_quote(repo + chr(92) + '.git' + chr(92) + 'HEAD')})) "
        f"{{ Remove-Item -LiteralPath {_ps_quote(repo)} -Recurse -Force }}",
        f"if (-not (Test-Path {_ps_quote(repo)})) {{ git clone -q -c core.autocrlf=false --filter=blob:none {CLONE_URL} {_ps_quote(repo)}; "
        + must("clone") + " }",
        f"Set-Location {_ps_quote(repo)}",
        # A kept clone may come from another tool or an older session of the same name whose origin is a local
        # bundle file; such a clone never sees develop's tip, and the bundle fetch below then fails on a missing
        # prerequisite. The script owns this directory, so origin is always the repo it clones from.
        f"git remote set-url origin {CLONE_URL}",
        must("pointing origin at the repo"),
        "git fetch -q origin",
        must("git fetch origin"),
    ]
    if bundle is not None:
        lines += [
            f"git fetch -q {_ps_quote(bundle)} '+refs/win-hand/{session}:refs/win-hand/{session}'",
            must("bundle fetch"),
        ]
    lines += [
        "git config core.autocrlf false",
        "# The previous run replaced each tracked symlink stub with a copy; drop the copies.",
        "foreach ($rel in @(git ls-files -s | Where-Object { $_ -match '^120000 ' } | ForEach-Object { ($_ -split \"`t\", 2)[1] })) {",
        "  if (Test-Path -LiteralPath $rel -PathType Container) { Remove-Item -LiteralPath $rel -Recurse -Force }",
        "}",
        "# Untracked files a previous --uncommitted run added (ignored ones such as .venv stay).",
        "git clean -fdq",
        must("git clean"),
        f"git checkout -q -f --detach {sha}",
        must("checkout"),
    ]
    expected_head = "HEAD"
    if patch is not None:
        # Applied BEFORE CI's fixup and kept as a throwaway local commit: the
        # fixup's hard reset then keeps it, and the copies it makes of each
        # tracked symlink's target (src/nexus/_resources/daemon <- conexus/daemon)
        # are made from the patched targets. Applied after the fixup, an edit to
        # conexus/daemon reached the target but not its copy (review r1).
        lines += [
            # The patch is LF; a clone made with Windows git's default autocrlf=true
            # (or one a previous run left CRLF) has CRLF working files, and
            # checkout -f does not rewrite a file whose stat matches the index.
            # Normalise the tree to LF the way CI's fixup does, before applying
            # (confirmation r2: every fresh session exited 97 here).
            "git rm -r -q --cached .",
            must("normalising line endings (rm --cached)"),
            "git reset -q --hard HEAD",
            must("normalising line endings (reset --hard)"),
            f"git apply --binary --whitespace=nowarn {_ps_quote(patch)}",
            must("applying the uncommitted changes"),
            "git add -A",
            must("staging the uncommitted changes"),
            "git -c user.name=windows_hand_test -c user.email=windows_hand_test@localhost -c commit.gpgsign=false "
            "commit -q --no-verify -m 'windows_hand_test: uncommitted changes'",
            must("committing the uncommitted changes"),
        ]
        expected_head = "HEAD~1"
    lines += [
        "# CI's own checkout fixup step, verbatim from the workflow:",
        fixup.rstrip(),
        must("checkout fixup"),
        f"$head = (git rev-parse {expected_head}).Trim()",
        f"if ($head -ne '{sha}') {{ Write-Host \"windows_hand_test: {expected_head} is $head, not {sha}\"; exit {fail} }}",
        f"Write-Host 'windows_hand_test: testing {sha}" + (" plus uncommitted changes'" if patch is not None else "'"),
    ]
    if jar is not None:
        target = repo + "\\service\\target"
        dest = target + "\\" + ENGINE_JAR_NAME
        lines += [
            "# --with-engine: the jar must come from this checkout's service/ tree; its fresh mtime below would hide an old one.",
            # A failed rev-parse prints nothing, and .Trim() on $null throws: the trap above exits SETUP_FAILED.
            "$serviceTree = (git rev-parse HEAD:service).Trim()",
            f"if ($serviceTree -ne '{service_tree}') {{ Write-Host \"windows_hand_test: the gate jar was built from service/ tree "
            f"{service_tree}, this checkout's is $serviceTree; rebuild it (--with-engine)\"; exit {STALE_JAR} }}",
            "# The jar goes in AFTER the checkout, so it is newer than every service source.",
            f"New-Item -ItemType Directory -Force -Path {_ps_quote(target)} | Out-Null",
            f"Copy-Item -LiteralPath {_ps_quote(jar)} -Destination {_ps_quote(dest)} -Force",
            f"if (-not (Test-Path -LiteralPath {_ps_quote(dest)}) -or (Get-Item -LiteralPath {_ps_quote(dest)}).Length -eq 0) "
            f"{{ Write-Host 'windows_hand_test: the gate jar is missing after the copy'; exit {fail} }}",
            f"$jarHash = (Get-FileHash -LiteralPath {_ps_quote(dest)} -Algorithm SHA256).Hash.ToLower()",
            f"if ($jarHash -ne '{jar_sha256}' -or (Get-Item -LiteralPath {_ps_quote(dest)}).Length -ne {jar_size}) "
            f"{{ Write-Host \"windows_hand_test: the copied gate jar (sha256 $jarHash) is not the one the sidecar names "
            f"({jar_sha256}); rebuild it (--with-engine)\"; exit {STALE_JAR} }}",
            f"(Get-Item -LiteralPath {_ps_quote(dest)}).LastWriteTime = Get-Date",
            f"Write-Host 'windows_hand_test: gate jar in place ({ENGINE_JAR_NAME})'",
        ]
    lines += [
        "$ErrorActionPreference = 'Continue'",
        "Remove-Item Env:NX_TEST_T2_SUBSTRATE -ErrorAction SilentlyContinue"
        if jar is not None else "$env:NX_TEST_T2_SUBSTRATE = 'none'",
    ]
    runs = [pytest_args, *more_runs]
    for i, args in enumerate(runs):
        lines += [
            f"Write-Host 'windows_hand_test: pytest run {i + 1} of {len(runs)}'",
            f"& {_ps_quote(LAB_RUN_WIN)} uv run --python 3.13 --frozen pytest "
            + " ".join(_ps_quote(a) for a in args)
            + " -p no:cacheprovider",
            "$code = $LASTEXITCODE" if i == 0 else "if ($code -eq 0) { $code = $LASTEXITCODE }",
        ]
    for step in [*([floor] if floor is not None else []), *more_floors]:
        lines += [
            "# CI's non-vacuity floor step, verbatim from the workflow:",
            step.rstrip(),
            f"if ($code -eq 0 -and $LASTEXITCODE -ne 0) {{ $code = {FLOOR_FAILED} }}",
        ]
    lines.append("exit $code")
    return "\n".join(lines) + "\n"


def _say(text: str, *, err: bool = False) -> None:
    (sys.stderr if err else sys.stdout).write(text + "\n")


def _git(run: Runner, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True, encoding="utf-8", check=check)


def uncommitted_patch(run: Runner, repo: Path = REPO_ROOT) -> bytes:
    """The working tree's changes against HEAD as one binary patch: tracked
    edits (staged or not) and untracked files that are not ignored. Empty
    when the tree is clean."""
    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return run(["git", "-C", str(repo), *args], capture_output=True, check=check)

    # Fixed diff options: a caller's diff.noprefix, diff.external or a textconv
    # driver would otherwise change the patch's shape (review r1).
    opts = ("--binary", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/")
    parts = [git("diff", *opts, "HEAD").stdout]
    for raw in git("ls-files", "--others", "--exclude-standard", "-z").stdout.split(b"\0"):
        if raw:
            # --no-index exits 1 when the files differ, which they always do here.
            parts.append(git("diff", *opts, "--no-index", "--", "/dev/null", os.fsdecode(raw), check=False).stdout)
    return b"".join(parts)


def _in_origin_develop(sha: str, run: Runner) -> bool:
    """True only when *sha* is in origin/develop, the one ref the remote is
    sure to have after ``git fetch origin``: a feature branch's tracking ref
    can be stale or name another remote."""
    return _git(run, "merge-base", "--is-ancestor", sha, "origin/develop", check=False).returncode == 0


def _service_tree(run: Runner, repo: Path) -> str:
    """The sha of ``HEAD:service`` in *repo*, or StaleJar when service/ has uncommitted or untracked changes: a jar
    built from them matches no commit the Windows side can check out."""
    def git(*args: str) -> str:
        return run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout

    if git("status", "--porcelain", "--untracked-files=all", "--", "service").strip():
        raise StaleJar("service/ has uncommitted changes, so a jar built now matches no commit; commit them first")
    tree = git("rev-parse", "HEAD:service").strip()
    if not _TREE_RE.fullmatch(tree):
        raise StaleJar(f"git named no service/ tree for HEAD ({tree!r})")
    return tree


class JarStamp(NamedTuple):
    """What the sidecar beside a jar says: the service/ tree it was built from and its bytes."""

    tree: str
    sha256: str
    size: int


def _jar_digest(jar: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    with jar.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest(), jar.stat().st_size


def write_jar_stamp(jar: Path, tree: str) -> JarStamp:
    sha, size = _jar_digest(jar)
    jar.with_name(jar.name + STAMP_SUFFIX).write_text(f"service-tree={tree}\nsha256={sha}\nsize={size}\n", encoding="utf-8")
    return JarStamp(tree, sha, size)


def read_jar_stamp(jar: Path) -> JarStamp:
    """The sidecar beside *jar*, checked against the jar's own bytes; StaleJar when the sidecar is missing,
    unreadable or malformed, or the jar is not the file it was written for."""
    stamp = jar.with_name(jar.name + STAMP_SUFFIX)
    try:
        fields = dict(line.split("=", 1) for line in stamp.read_text(encoding="utf-8").split("\n") if "=" in line)
    except (OSError, UnicodeDecodeError) as exc:
        raise StaleJar(f"{stamp} is missing or unreadable ({exc}): the jar cannot be proved to match the checkout; "
                       "build it with --with-engine") from exc
    tree, sha, size = fields.get("service-tree", ""), fields.get("sha256", ""), fields.get("size", "")
    if not (_TREE_RE.fullmatch(tree) and _SHA256_RE.fullmatch(sha) and size.isdecimal()):
        raise StaleJar(f"{stamp} does not hold a service/ tree sha, a sha256 and a size")
    actual_sha, actual_size = _jar_digest(jar)
    if (actual_sha, actual_size) != (sha, int(size)):
        raise StaleJar(f"{jar} is not the jar {stamp.name} was written for (sha256 {actual_sha}, {actual_size} bytes, "
                       f"not {sha}, {size}); rebuild it with --with-engine")
    return JarStamp(tree, sha, int(size))


def _build_host_record(jar: Path, suffix: str) -> str:
    path = jar.with_name(jar.name + suffix)
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise StaleJar(f"the build host left no {path.name} ({exc}); the build cannot be tied to a service/ tree") from exc


def build_engine_jar(run: Runner, repo: Path | None = None) -> Path:
    """Build the stamped gate jar from *repo* on a pool host and return its local path.

    ``lab-remote`` copies this worktree to the host, records ``git rev-parse HEAD:service`` and the porcelain status of
    that copy, runs ``scripts/build-gate-jar.sh`` there under a lab-run grant, and fetches ``lab-out/`` back. Files from
    an earlier build are removed first, so a build that fetched nothing cannot be mistaken for one that did. A failed
    build raises CalledProcessError and a missing jar FileNotFoundError; both end the run as a setup failure. StaleJar
    (exit 95) when this worktree's service/ is dirty before or after the build, when the host's copy was dirty, or when
    its tree differs from this worktree's HEAD:service: that closes the race of a commit or edit landing while the
    host builds. The sidecar written last holds the tree and the jar's sha256 and size."""
    repo = repo or REPO_ROOT
    jar = repo / ENGINE_OUT_DIR / ENGINE_JAR_NAME
    tree = _service_tree(run, repo)
    for suffix in ("", STAMP_SUFFIX, BUILD_TREE_SUFFIX, BUILD_STATUS_SUFFIX):
        jar.with_name(jar.name + suffix).unlink(missing_ok=True)
    _say(f"windows_hand_test: building the gate jar on a pool host ({ENGINE_BUILD_CLASS}); this takes minutes")
    run(["lab-remote", "-c", ENGINE_BUILD_CLASS, "--fetch", ENGINE_OUT_DIR, "--", "sh", "-c", ENGINE_BUILD_SCRIPT],
        check=True, cwd=repo)
    require_jar(jar)
    if _service_tree(run, repo) != tree:
        raise StaleJar("service/ changed while the jar was building")
    host_status = _build_host_record(jar, BUILD_STATUS_SUFFIX).strip()
    if host_status:
        raise StaleJar(f"the build host's copy of service/ was dirty ({host_status.splitlines()[0]}); commit it first")
    host_tree = _build_host_record(jar, BUILD_TREE_SUFFIX).strip()
    if host_tree != tree:
        raise StaleJar(f"the build host's service/ tree is {host_tree!r}, this worktree's HEAD is {tree}")
    write_jar_stamp(jar, tree)
    return jar


def require_jar(jar: Path) -> Path:
    """*jar* when it is a non-empty file, else FileNotFoundError (a setup failure, never a test result)."""
    if not jar.is_file() or jar.stat().st_size == 0:
        raise FileNotFoundError(f"the gate jar {jar} is missing or empty")
    return jar


def _check(run: Runner) -> int:
    changed = _git(run, "diff", "--name-only", "origin/develop...HEAD").stdout.split()
    hits = files_needing_windows(changed)
    if hits:
        _say("windows_hand_test: this branch touches the Windows set's push filter; run it on Windows first:")
        engine = set(engine_only_hits(hits))
        for f in hits:
            _say(f"  {f}" + (f"   needs --with-engine ({ENGINE_JOB} covers it)" if f in engine else ""))
        return 1
    _say(f"windows_hand_test: none of {len(changed)} changed files is in the Windows set's push filter")
    return 0


def main(argv: Sequence[str] | None = None, *, run: Runner = subprocess.run,
         beat: Callable[[Sequence[str]], int] | None = None) -> int:
    """Exit with pytest's code, or SETUP_FAILED when any local or remote setup
    step fails, so a setup failure is never read as a test result. The run's
    ssh call goes through *beat* (default :func:`run_with_heartbeat`); with an
    injected *run* and no *beat* it goes through *run*, as tests want."""
    watch: SummaryWatch | None = None
    ran: list[bool] = []  # set once the remote run is invoked: --check and local refusals are never judged by a summary
    if beat is None and run is subprocess.run:
        watch = SummaryWatch()

        def beat(ssh_argv: Sequence[str]) -> int:
            ran.append(True)
            return run_with_heartbeat(ssh_argv, tee=watch.feed)
    try:
        code = _main(argv, run=run, beat=beat)
    except StaleJar as exc:
        _say(f"windows_hand_test: the gate jar is not proved to match this checkout: {exc}", err=True)
        return STALE_JAR
    except (subprocess.CalledProcessError, OSError) as exc:
        _say(f"windows_hand_test: setup failed: {exc}", err=True)
        return SETUP_FAILED
    if watch is not None and ran:
        watch.close()
        gaps = watch.unsummarised()
        if code == 0 and watch.started and not watch.seen:
            _say("windows_hand_test: the run exited 0 but printed no pytest summary line; "
                 "that is not a pass (something ended pytest early)", err=True)
            return NO_SUMMARY
        if code == 0 and gaps:
            _say(f"windows_hand_test: the run exited 0 but pytest run {', '.join(map(str, gaps))} printed no summary line; "
                 "that is not a pass (something ended pytest early)", err=True)
            return NO_SUMMARY
        if code not in (0, STALE_JAR, NO_SUMMARY, SETUP_FAILED, FLOOR_FAILED):
            if not watch.testing:
                _say(f"windows_hand_test: the run exited {code} before pytest started (no 'testing' line): a setup "
                     "failure, such as a remote script that failed to parse", err=True)
                return SETUP_FAILED
            if gaps:
                _say(f"windows_hand_test: note: pytest run {', '.join(map(str, gaps))} printed no summary line "
                     f"(-qq, or it died early); keeping its exit code {code}", err=True)
    return code


def _main(argv: Sequence[str] | None, *, run: Runner, beat: Callable[[Sequence[str]], int] | None) -> int:
    ap = argparse.ArgumentParser(description="Run pytest on native Windows (qwent) for a commit.")
    ap.add_argument("--session", help="your session name: work goes under C:\\build\\hand\\<session>")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--ref", default="HEAD", help="the commit to test (default HEAD of this checkout)")
    ap.add_argument("--set", action="store_true",
                    help="run CI's Windows suite (the set, then the git-guard job) and both floors; it excludes the "
                         "engine-backed label-windows job, which needs --with-engine")
    ap.add_argument("--check", action="store_true", help="say whether this branch needs a Windows run; exit 1 if so")
    ap.add_argument("--uncommitted", action="store_true",
                    help="also test the working tree's uncommitted changes (for an agent that cannot commit)")
    ap.add_argument("--with-engine", action="store_true",
                    help="run engine-backed tests: build the gate jar on a Linux pool host and put it in the checkout "
                         "(no pytest arguments: CI's label-windows step and floor)")
    ap.add_argument("--jar", help="a gate jar already built, with its <jar>.service-tree sidecar (implies --with-engine; "
                                  "skips the build)")
    ap.add_argument("pytest_args", nargs="*", help="pytest arguments, after --")
    ns = ap.parse_args(argv)
    if ns.check:
        return _check(run)
    if not ns.session or not _SESSION_RE.fullmatch(ns.session) or ns.session.lower() in _WINDOWS_DEVICE_NAMES:
        raise SystemExit("windows_hand_test: --session must be 1-40 ASCII letters, digits, - or _, and not a device name")
    engine = ns.with_engine or ns.jar is not None
    if engine and ns.set:
        raise SystemExit("windows_hand_test: --set runs with NX_TEST_T2_SUBSTRATE=none; it cannot take --with-engine or --jar")
    if engine and ns.jar is None and ns.ref != "HEAD":
        raise SystemExit("windows_hand_test: --with-engine builds the jar from this worktree (HEAD); "
                         "for another --ref pass the jar you built as --jar")
    extra = [_check_pytest_arg(a) for a in ns.pytest_args]
    args = (ci_set_args() if ns.set else []) + extra
    engine_floor: str | None = None
    if engine and not extra:
        args = ci_step_args(ENGINE_TEST_STEP, job=ENGINE_JOB)
        engine_floor = ci_step_run(ENGINE_FLOOR_STEP, job=ENGINE_JOB)
        _say(f"windows_hand_test: no pytest arguments: running the {ENGINE_JOB} job's {ENGINE_TEST_STEP!r} step and its "
             f"{ENGINE_FLOOR_STEP!r} (explicit pytest arguments run no floor)", err=True)
    # The whole suite: the set, then the git-guard xdist step, each with the caller's extra arguments.
    more_runs = [ci_step_args(GIT_GUARD_STEP, job=GIT_GUARD_JOB) + extra] if ns.set else []
    if not args:
        raise SystemExit("windows_hand_test: give pytest arguments after --, or --set")

    sha = _git(run, "rev-parse", "--verify", f"{ns.ref}^{{commit}}").stdout.strip()
    if ns.uncommitted and ns.ref != "HEAD":
        raise SystemExit("windows_hand_test: --uncommitted applies to HEAD's working tree; drop --ref")
    patch_bytes = uncommitted_patch(run) if ns.uncommitted else b""
    if ns.uncommitted and not patch_bytes:
        raise SystemExit("windows_hand_test: --uncommitted given but the tree has no uncommitted changes")
    if len(patch_bytes) > MAX_PATCH_BYTES:
        raise SystemExit(
            f"windows_hand_test: the uncommitted changes come to {len(patch_bytes)} bytes, over the "
            f"{MAX_PATCH_BYTES} cap; an untracked dump is likely (git status shows it), commit or ignore it"
        )
    if patch_bytes:
        files = patch_bytes.count(b"\ndiff --git ") + patch_bytes.startswith(b"diff --git ")
        _say(f"windows_hand_test: sending {files} changed file(s), {len(patch_bytes)} bytes of uncommitted changes")
    if not ns.uncommitted and ns.ref == "HEAD" and _git(run, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        _say("windows_hand_test: the tree has uncommitted changes; they are NOT tested "
             "(commit them, or pass --uncommitted to include them)", err=True)
    jar_local: Path | None = None
    if ns.jar is not None:
        jar_local = require_jar(Path(ns.jar))
    elif engine:
        jar_local = build_engine_jar(run)
    jar_stamp = read_jar_stamp(jar_local) if jar_local is not None else None
    run(["ssh", ns.host, f"New-Item -ItemType Directory -Force 'C:\\build\\hand\\{ns.session}' | Out-Null"], check=True)
    bundle_remote: str | None = None
    with tempfile.TemporaryDirectory() as tmp:
        if not _in_origin_develop(sha, run):
            local = Path(tmp) / "win-hand.bundle"
            # A bundle carries refs, not bare shas: name the commit under a
            # per-session ref for the bundle's life, then always drop the ref.
            tmp_ref = f"refs/win-hand/{ns.session}"
            _git(run, "update-ref", tmp_ref, sha)
            try:
                _git(run, "bundle", "create", "-q", str(local), tmp_ref, "^origin/develop")
            finally:
                _git(run, "update-ref", "-d", tmp_ref, check=False)
            bundle_remote = rf"C:\build\hand\{ns.session}\win-hand.bundle"
            run(["scp", "-q", str(local), f"{ns.host}:C:/build/hand/{ns.session}/win-hand.bundle"], check=True)
        patch_remote: str | None = None
        if patch_bytes:
            local_patch = Path(tmp) / "win-hand.patch"
            local_patch.write_bytes(patch_bytes)
            patch_remote = rf"C:\build\hand\{ns.session}\win-hand.patch"
            run(["scp", "-q", str(local_patch), f"{ns.host}:C:/build/hand/{ns.session}/win-hand.patch"], check=True)
        jar_remote: str | None = None
        if jar_local is not None:
            jar_remote = rf"C:\build\hand\{ns.session}\nexus-service.jar"
            run(["scp", "-q", str(jar_local), f"{ns.host}:C:/build/hand/{ns.session}/nexus-service.jar"], check=True)
        script = remote_script(
            ns.session, sha, args, bundle=bundle_remote,
            fixup=ci_step_run(FIXUP_STEP), floor=ci_step_run(FLOOR_STEP) if ns.set else engine_floor,
            patch=patch_remote, more_runs=more_runs, jar=jar_remote,
            service_tree=jar_stamp.tree if jar_stamp else None, jar_sha256=jar_stamp.sha256 if jar_stamp else None,
            jar_size=jar_stamp.size if jar_stamp else None,
            more_floors=[ci_step_run(GIT_GUARD_FLOOR_STEP, job=GIT_GUARD_JOB)] if ns.set else [],
        )
        local_ps1 = Path(tmp) / "win-hand.ps1"
        local_ps1.write_text(script, encoding="utf-8")
        run(["scp", "-q", str(local_ps1), f"{ns.host}:C:/build/hand/{ns.session}/win-hand.ps1"], check=True)
    # qwent's ssh shell is Windows PowerShell 5.1, which turns a child's exit
    # code other than 0 or 1 into 1 unless it is passed on explicitly.
    remote_ps1 = rf"C:\build\hand\{ns.session}\win-hand.ps1"
    # An unset $LASTEXITCODE (pwsh never started) would exit 0: count it as setup.
    opt_in = f"$env:{HEARTBEAT_ENV} = '1'; " if beat is not None else ""
    ssh_argv = ["ssh", ns.host,
                f"{opt_in}pwsh -NoProfile -File '{remote_ps1}'; "
                f"if ($LASTEXITCODE -eq $null) {{ exit {SETUP_FAILED} }} else {{ exit $LASTEXITCODE }}"]
    if beat is not None:
        return beat(ssh_argv)
    return run(ssh_argv, check=False).returncode


def end_on_signal() -> None:
    """SIGTERM and SIGHUP end the client through SystemExit (nexus-bj8e7): :func:`run_with_heartbeat` then kills its
    ssh child on the way out, and the remote run ends at once on end of file. Without it the default action ends
    Python at once; the ssh child's stdin still closes and the remote still ends, but the ssh process lingers."""
    def _exit(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    for name in ("SIGTERM", "SIGHUP"):  # no SIGHUP on Windows
        if (sig := getattr(signal, name, None)) is not None:
            signal.signal(sig, _exit)


if __name__ == "__main__":
    end_on_signal()
    sys.exit(main())
