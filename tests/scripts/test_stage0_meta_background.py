# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stage0_meta_bg.py and stage 0's meta-tests leg in the push (nexus-zzbtl.1, fix rounds).

The meta-tests leg took 390 s of a 409 s stage 0 and held every push. In the push it is deferred: stage 0 runs the selection on the TIP's tree and
reports the leg as deferred; the push script starts a detached job only after PUSH_OK. The job judges the TIP's tree (its own worktree) with
``-n 4``, holds a lock for its life, writes a verdict file, and removes its worktree on every exit path but a KILL. Only an empty outbound range
skips the leg. A hand run runs it inline with ``-n 4``. The processes here are real: a scratch repo whose ``scripts/meta_tests.py`` is a small stub,
the real job, the real launcher, real signals. (The push-script half is test_git_push_develop_sh_stage0.py.)
"""
from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

import stage0_checks as s0
import stage0_handover as ho
import stage0_meta_bg as mb
from tests._tmp_root import child_env_with_tmpdir

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]
OTHER_BASE = "1" * 40

STUB = textwrap.dedent('''\
    import json, os, pathlib, signal, stat, sys, time
    if sys.argv[1] == "staleness":      # stage 0 reads this advisory from the tip's tree after its legs
        print(json.dumps({"alarm": False}))
        sys.exit(0)
    if sys.argv[1] == "select":
        pathlib.Path(os.environ["STUB_REC"] + ".select").write_text(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd()}))
        print(json.dumps({"always": {}, "selected": {"t.py": "x"}, "known": 9, "changed": ["x"]}))
        sys.exit(0)
    import nexus
    extra = []
    for fd in range(3, 64):
        try:
            extra.append([fd, os.fstat(fd).st_ino])
        except OSError:
            pass
    zero = os.fstat(0)
    pathlib.Path(os.environ["STUB_REC"]).write_text(json.dumps({
        "argv": sys.argv[1:], "cwd": os.getcwd(), "marker": pathlib.Path("marker.txt").read_text(), "nexus_file": nexus.__file__,
        "stdin_is_dev_null": stat.S_ISCHR(zero.st_mode) and zero.st_rdev == os.stat("/dev/null").st_rdev, "extra_fds": extra,
        "pythonpath": os.environ.get("PYTHONPATH", ""), "pid": os.getpid(), "uv_env": os.environ.get("UV_PROJECT_ENVIRONMENT", ""),
        "uv_no_sync": os.environ.get("UV_NO_SYNC", ""),
        "blocked": sorted(int(s) for s in signal.pthread_sigmask(signal.SIG_BLOCK, []))}))
    hold, give_up = os.environ.get("STUB_WAIT"), time.monotonic() + 120    # a test that fails early must not leave this waiting for ever
    while hold and not os.path.exists(hold) and time.monotonic() < give_up:
        time.sleep(0.05)
    code = int(os.environ.get("STUB_EXIT", "0"))
    print("meta-tests ran in 1.0s (exit 0)" if code == 0 else "1 failed", flush=True)
    sys.exit(code)
    ''')


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@dataclasses.dataclass
class Scratch:
    work: Path
    base: str
    tip: str
    tree: str
    directory: Path
    rec: Path
    release: Path
    tmp: Path

    @property
    def files(self) -> mb.Files:
        return mb.files_for(self.directory, self.tree, self.base)

    def env(self, **extra: str) -> dict[str, str]:
        base = {**os.environ, "STUB_REC": str(self.rec), "NX_LOCAL_HEAVY": "1", **extra}   # these tests are about the local run; test_stage0_meta_remote.py has the route
        return child_env_with_tmpdir(base, self.tmp)

    def job_argv(self, log: Path | None = None, *, tip: str | None = None) -> list[str]:
        f = self.files
        return [sys.executable, str(SCRIPTS / "stage0_meta_bg.py"), "job", "--repo", str(self.work), "--base", self.base, "--tip", tip or self.tip,
                "--tree", self.tree, "--verdict", str(f.verdict), "--log", str(log or f.log), "--lock", str(f.lock)]

    def worktrees(self) -> list[str]:
        return [ln for ln in _git("worktree", "list", "--porcelain", cwd=self.work).splitlines() if ln.startswith("worktree ")]

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.tmp.iterdir() if p.name.startswith("stage0-meta."))


@pytest.fixture()
def scratch(tmp_path: Path) -> Iterator[Scratch]:
    """A repo with a base commit and a tip commit that changes marker.txt and has src/nexus; the live checkout is then made dirty, so judging it
    and judging the tip's tree give different answers."""
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-q", "--initial-branch=develop", cwd=work)
    (work / "scripts").mkdir()
    (work / "scripts" / "meta_tests.py").write_text(STUB)
    (work / "src" / "nexus").mkdir(parents=True)
    (work / "src" / "nexus" / "__init__.py").write_text("")
    (work / "marker.txt").write_text("base")
    _git("add", "scripts/meta_tests.py", "src/nexus/__init__.py", "marker.txt", cwd=work)
    _git("commit", "-q", "-m", "base", cwd=work)
    base = _git("rev-parse", "HEAD", cwd=work)
    (work / "marker.txt").write_text("tip")
    _git("add", "marker.txt", cwd=work)
    _git("commit", "-q", "-m", "tip", cwd=work)
    (work / "marker.txt").write_text("LIVE CHECKOUT, NOT THE TIP")
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    made = Scratch(work, base, _git("rev-parse", "HEAD", cwd=work), _git("rev-parse", "HEAD^{tree}", cwd=work), tmp_path / "nx-stage0-1",
                   tmp_path / "rec.json", tmp_path / "release", tmp)
    yield made
    made.release.write_text("go")      # whatever failed, any job a test left waiting is let go


_TICK = threading.Event()   # never set: a bounded pause between polls that sleep_ratchet.py does not count, as it documents


def _wait(predicate, what: str, seconds: float = 20.0) -> None:  # noqa: ANN001
    """Poll for an event that is certain to come (a job finishing, a stub starting); the bound only turns a hang into a failure."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        _TICK.wait(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _verdict(s: Scratch, files: mb.Files | None = None) -> dict:
    return json.loads((files or s.files).verdict.read_text())


def _launch_in_child(s: Scratch, env: dict[str, str], *, directory: Path | None = None, base: str | None = None,
                     extra_fd: bool = False) -> tuple[subprocess.CompletedProcess, str]:
    """mb.launch() from a separate process whose stdout and stderr are pipes the test reads to EOF: it returns only if the job holds neither.
    With *extra_fd* the caller holds an inheritable descriptor the job must not inherit."""
    code = ("import os, sys; from pathlib import Path; import stage0_meta_bg as mb; a = sys.argv\n"
            "if a[7] == '1': os.set_inheritable(os.open('/dev/null', os.O_RDONLY), True)\n"
            "print(mb.launch(Path(a[1]), sys.executable, a[6], a[3], a[4], Path(a[5])).line)")
    done = subprocess.run([sys.executable, "-c", code, str(s.work), "-", s.tip, s.tree, str(directory or s.directory), base or s.base, "1" if extra_fd else "0"],
                          env={**env, "PYTHONPATH": str(SCRIPTS)}, capture_output=True, text=True, timeout=60, check=False)
    return done, done.stdout.strip()


#: Run the job's argv with INT, TERM and HUP set to SIG_IGN, which survives the exec (a parent that leaves them ignored: nohup, a backgrounded
#: shell). An exec wrapper, not preexec_fn: the test process is multithreaded and a fork from it is what tests/_posix_spawn.py avoids.
_IGNORE_THEN_EXEC = ("import os, signal, sys\n"
                     "for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):\n    signal.signal(s, signal.SIG_IGN)\n"
                     "os.execv(sys.argv[1], sys.argv[1:])")


def _start_job(s: Scratch, env: dict[str, str], *, tip: str | None = None, inherit_ignored: bool = False) -> subprocess.Popen:
    s.directory.mkdir(mode=0o700, exist_ok=True)
    argv = s.job_argv(tip=tip)
    if inherit_ignored:
        argv = [sys.executable, "-c", _IGNORE_THEN_EXEC, *argv]
    with open(s.files.log, "wb") as fh:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=env)


def _run_job(s: Scratch, **extra_env: str) -> subprocess.CompletedProcess:
    s.directory.mkdir(mode=0o700, exist_ok=True)
    with open(s.files.log, "wb") as fh:
        return subprocess.run(s.job_argv(), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=s.env(**extra_env), timeout=120, check=False)


# ── only an empty range skips the leg ────────────────────────────────────────

def test_only_an_empty_range_skips_the_leg_a_docs_only_range_runs_it() -> None:
    """Ten lint and census meta-tests read docs/, web/ and the plugin changelog, and CI's docs-only lane runs neither them nor the lint bucket:
    a docs-only push is a push the job must judge."""
    assert "no path" in (mb.skip_reason(set()) or "")
    for paths in ({"docs/a.md"}, {"README.md", "docs/b.md"}, {"conexus/CHANGELOG.md"}, {"changelog/unreleased/nexus-1.md"}, {"src/nexus/a.py"}):
        assert mb.skip_reason(paths) is None, paths
    assert not hasattr(mb, "docs_only"), "the docs-only predicate is gone: nothing else uses it"


# ── the leg in stage 0 ───────────────────────────────────────────────────────

def _ctx(tmp_path: Path, **over: object) -> s0.Ctx:
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    fields = {"repo": tmp_path, "tree": tree, "base": "refs/remotes/origin/develop", "tip": "t" * 40, "base_sha": "b" * 40, "tree_sha": "e" * 40,
              "paths": {"src/nexus/cli.py"}, "python": "python3"}
    return s0.Ctx(**{**fields, **over})  # type: ignore[arg-type]


USABLE = (0, json.dumps({"always": {}, "selected": {"tests/a.py": "x"}, "known": 267, "changed": ["x"], "java": {}, "java_known": 0}))


def _run_meta_leg(ctx: s0.Ctx, monkeypatch: pytest.MonkeyPatch, run: tuple[int, str] = (0, "meta-tests ran in 5.0s (exit 0)\n"),
                  select: tuple[int, str] = USABLE) -> tuple[s0.LegResult, list[tuple[list[str], Path]]]:
    seen: list[tuple[list[str], Path]] = []

    def fake_exec(argv, cwd, cost):  # noqa: ANN001
        seen.append((list(argv), Path(cwd)))
        return select if argv[2] == "select" else run

    monkeypatch.setattr(s0, "_exec", fake_exec)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "meta-tests")
    return s0.run_leg(dataclasses.replace(leg, needs=()), ctx), seen


def test_a_hand_run_runs_the_meta_tests_inline_on_this_checkout_with_four_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, seen = _run_meta_leg(_ctx(tmp_path), monkeypatch)
    assert result.ok and not result.deferred
    argv, cwd = next((a, c) for a, c in seen if a[2] == "run")
    assert argv[-3:] == ["--", "-n", "4"], f"pytest's own arguments go after --, as meta_tests.py takes them: {argv}"
    assert argv[argv.index("--repo") + 1] == str(tmp_path) and cwd == tmp_path


def test_in_the_push_the_leg_selects_on_the_tips_tree_and_defers_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _ctx(tmp_path, meta_background=True)
    result, seen = _run_meta_leg(ctx, monkeypatch)
    assert [a[2] for a, _c in seen] == ["select"], "the run never happens in stage 0, and nothing is launched by it"
    (argv, cwd), = seen
    assert argv[argv.index("--repo") + 1] == str(ctx.tree) and cwd == ctx.tree, "the selection is read from the TIP's tree, not the live checkout"
    assert not result.ok and result.deferred, "neither green nor red: nothing was judged yet"


def test_a_tip_that_is_not_head_is_judged_in_the_push_not_unverified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """In the push the leg reads only the tip's tree, so it is a pure leg and HEAD does not matter; inline it reads this checkout and does."""
    result, seen = _run_meta_leg(_ctx(tmp_path, meta_background=True, head_is_tip=False), monkeypatch)
    assert result.deferred and not result.detail.startswith("UNVERIFIED") and len(seen) == 1
    inline, _seen = _run_meta_leg(_ctx(tmp_path, head_is_tip=False), monkeypatch)
    assert not inline.ok and inline.detail.startswith("UNVERIFIED") and "tip is not HEAD" in inline.detail


STALE = (0, json.dumps({"always": {f"tests/t{i}.py": "not in the manifest (new since the build): surface unknown" for i in range(5)},
                        "selected": {}, "known": 5, "changed": ["x"]}))


def test_a_stale_manifest_defers_the_job_to_run_all_meta_tests_instead_of_running_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every known meta-test listed as run-all used to make the leg a red UNVERIFIED with nothing run. The job is detached now (no push waits for
    it), and ``meta_tests.py run`` runs the run-all tests, so the leg defers like any other and names what the job will do."""
    result, seen = _run_meta_leg(_ctx(tmp_path, meta_background=True), monkeypatch, select=STALE)
    assert result.deferred and not result.ok and not result.detail.startswith("UNVERIFIED") and len(seen) == 1
    assert "all 5 meta-tests are run-all" in result.detail and "runs all of them" in result.detail
    text = s0.render_report(_ctx(tmp_path), {"meta-tests": result}, {}, 1.0, "enforce", [])
    assert "PUSH_STAGE0_DEFERRED meta-tests" in text and "all 5 meta-tests are run-all" in text and "PUSH_STAGE0_RED" not in text


def test_a_stale_manifest_is_still_unverified_inline_where_running_them_all_would_outlast_the_leg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, seen = _run_meta_leg(_ctx(tmp_path), monkeypatch, select=STALE)
    assert not result.ok and not result.deferred and result.detail.startswith("UNVERIFIED") and len(seen) == 1


@pytest.mark.parametrize("paths, skipped", [(set(), True), ({"docs/a.md"}, False), ({"README.md", "docs/b.md"}, False), ({"src/nexus/a.py"}, False)])
def test_build_legs_skips_the_meta_tests_only_for_an_empty_range(tmp_path: Path, paths: set[str], skipped: bool) -> None:
    legs, why = s0.build_legs(_ctx(tmp_path, paths=paths))
    assert ("meta-tests" in why) == skipped and (any(leg.name == "meta-tests" for leg in legs)) == (not skipped)
    if skipped:
        text = s0.render_report(_ctx(tmp_path, paths=paths), {}, why, 0.1, "report", advisories=[])
        assert re.search(r"^PUSH_STAGE0_SKIPPED meta-tests reason=\S", text, re.M), text


# ── the report counts a deferred leg as neither green nor red ───────────────

def _deferred_result() -> s0.LegResult:
    return s0.LegResult(False, "the detached job starts after the push lands", deferred=True)


def test_a_deferred_leg_is_not_red_not_green_and_not_a_refusal_in_enforce_mode(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    results = {"census": s0.LegResult(True), "meta-tests": _deferred_result()}
    text = s0.render_report(ctx, results, {}, 1.0, "enforce", advisories=[])
    assert "red=0" in text and "deferred=1" in text and "PUSH_STAGE0_RED" not in text
    assert "PUSH_STAGE0_DEFERRED meta-tests" in text and "PUSH_STAGE0_BACKGROUND" not in text, "no job has started: nothing is announced as running"
    assert "meta-tests(" not in text.split("PUSH_STAGE0_GREEN")[1].split("\n")[0], "and it is not listed green"
    assert s0.verdict(results, True) == s0.EXIT_OK, "--enforce does not refuse on it"
    assert s0.verdict({**results, "other": s0.LegResult(False, "x")}, True) == s0.EXIT_RED, "a real red still does"


def test_the_leg_progress_line_says_deferred_not_red() -> None:
    out = io.StringIO()
    s0.run_legs([s0.Leg("meta-tests", s0.MEDIUM, lambda _c: _deferred_result())], _ctx(Path("/tmp")), out=out)
    assert "PUSH_STAGE0_LEG meta-tests deferred" in out.getvalue() and "RED" not in out.getvalue()


def test_a_deferred_leg_is_never_handed_over_as_green(tmp_path: Path) -> None:
    entries = s0._handover_entries([s0.Leg("meta-tests", s0.MEDIUM, lambda _c: _deferred_result(), pure=True)], {"meta-tests": _deferred_result()})
    assert entries["meta-tests"]["ok"] is False


# ── main(): the flags and the launch note ────────────────────────────────────

def _stage0_main(s: Scratch, tmp_path: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, str]:
    (tmp_path / "wd").mkdir(exist_ok=True)
    code = s0.main(["--repo", str(s.work), "--tip", s.tip, "--base", s.base, "--only", "meta-tests", "--workdir", str(tmp_path / "wd"),
                    "--handover", str(s.directory / f"{s.tree}.json"), "--python", sys.executable, *extra])
    return code, capsys.readouterr().out


def test_stage_0_with_the_flag_defers_the_leg_writes_the_launch_note_and_starts_no_job(scratch: Scratch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("STUB_REC", str(scratch.rec))
    note = tmp_path / "launch.txt"
    code, out = _stage0_main(scratch, tmp_path, capsys, "--enforce", "--meta-background", "--launch-note", str(note))
    assert code == 0, out
    assert "PUSH_STAGE0_DEFERRED meta-tests" in out and "PUSH_STAGE0_RED" not in out and "PUSH_STAGE0_BACKGROUND" not in out
    assert note.read_text().splitlines() == [f"tip={scratch.tip}", f"tree={scratch.tree}", f"base={scratch.base}"]
    select = json.loads(Path(str(scratch.rec) + ".select").read_text())
    assert Path(select["cwd"]).resolve() != scratch.work.resolve(), "the selection ran in the tip's tree"
    assert not scratch.files.start.exists() and not scratch.files.lock.exists() and not scratch.files.log.exists(), "stage 0 started nothing"
    assert not scratch.rec.exists(), "and the meta-tests were not run"


def test_a_stage_0_with_a_stale_manifest_writes_the_note_so_the_job_runs_all(scratch: Scratch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                              capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(s0, "_exec", lambda argv, cwd, cost: STALE)
    note = tmp_path / "launch.txt"
    code, out = _stage0_main(scratch, tmp_path, capsys, "--meta-background", "--launch-note", str(note))
    assert code == 0 and "PUSH_STAGE0_DEFERRED meta-tests" in out and "PUSH_STAGE0_RED" not in out
    assert note.read_text().splitlines() == [f"tip={scratch.tip}", f"tree={scratch.tree}", f"base={scratch.base}"]


def test_a_stage_0_with_no_deferred_leg_writes_no_note(scratch: Scratch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(s0, "_exec", lambda argv, cwd, cost: (2, "boom"))
    note = tmp_path / "launch.txt"
    code, out = _stage0_main(scratch, tmp_path, capsys, "--meta-background", "--launch-note", str(note))
    assert code == 0 and "PUSH_STAGE0_RED meta-tests" in out and not note.exists(), "an UNVERIFIED selection is a red, and nothing is launched for it"


def test_the_flag_needs_the_note_it_writes_to(scratch: Scratch, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as stop:
        s0.main(["--repo", str(scratch.work), "--tip", scratch.tip, "--base", scratch.base, "--meta-background"])
    assert stop.value.code == 2, "a deferral nobody can launch is refused, not silently dropped"


def test_stage_0_without_the_flag_runs_inline_and_writes_no_note(scratch: Scratch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(s0, "_exec", lambda argv, cwd, cost: USABLE if argv[2] == "select" else (0, "meta-tests ran in 1s (exit 0)\n"))
    code, out = _stage0_main(scratch, tmp_path, capsys)
    assert code == 0 and "PUSH_STAGE0_GREEN meta-tests" in out and "DEFERRED" not in out


# ── the last-job advisory ────────────────────────────────────────────────────

def _note(directory: Path, tree: str, base: str, *, started: float, tip: str = "t") -> mb.Files:
    files = mb.files_for(directory, tree, base)
    assert ho.write_private_json(files.start, {"tip": tip, "tree": tree, "base": base, "pid": 1, "started": started})
    return files


def _verdict_file(files: mb.Files, tree: str, base: str, result: str, *, tip: str = "t") -> None:
    assert ho.write_private_json(files.verdict, {"tip": tip, "tree": tree, "base": base, "result": result})


def test_the_advisory_says_none_yet_when_no_job_ever_ran(tmp_path: Path) -> None:
    line = mb.last_background_line(tmp_path / "absent")
    assert line == "PUSH_STAGE0_LAST_BACKGROUND result=none tree=- age=- verdict=- (none yet)"
    d = tmp_path / "d"
    ho.private_dir(d)
    assert mb.last_background_line(d) == line


@pytest.mark.parametrize("result", ["green", "red", "aborted", "error"])
def test_the_advisory_names_a_finished_jobs_result_tree_age_and_verdict(tmp_path: Path, result: str) -> None:
    d = tmp_path / "d"
    files = _note(d, "a" * 40, "b" * 40, started=time.time() - 3600)
    _verdict_file(files, "a" * 40, "b" * 40, result)
    old = time.time() - 7 * 60
    os.utime(files.verdict, (old, old))
    assert mb.last_background_line(d) == f"PUSH_STAGE0_LAST_BACKGROUND result={result} tree={'a' * 12} age=7 verdict={files.verdict}"


def test_the_advisory_reports_the_newest_job_whatever_its_tree(tmp_path: Path) -> None:
    d = tmp_path / "d"
    older = _note(d, "a" * 40, "b" * 40, started=time.time() - 7200)
    _verdict_file(older, "a" * 40, "b" * 40, "red")
    newer = _note(d, "c" * 40, "d" * 40, started=time.time() - 600)
    _verdict_file(newer, "c" * 40, "d" * 40, "green")
    line = mb.last_background_line(d)
    assert "result=green" in line and f"tree={'c' * 12}" in line


def test_a_job_whose_lock_is_held_is_running_and_one_with_no_verdict_and_no_holder_is_dead(tmp_path: Path) -> None:
    d = tmp_path / "d"
    files = _note(d, "a" * 40, "b" * 40, started=time.time() - 120)
    assert "result=aborted" in mb.last_background_line(d), "a start note, no verdict and nobody holding the lock: it died without a verdict"
    fd = mb._open_lock(files.lock)
    try:
        assert mb._try_lock(fd)
        line = mb.last_background_line(d)
        assert "result=running" in line and "age=2" in line
    finally:
        os.close(fd)
    assert "result=aborted" in mb.last_background_line(d), "the kernel let go of the lock when its holder was gone"


def test_every_stage_0_report_carries_the_advisory_and_it_never_refuses(tmp_path: Path) -> None:
    d = tmp_path / "d"
    files = _note(d, "a" * 40, "b" * 40, started=time.time() - 60)
    _verdict_file(files, "a" * 40, "b" * 40, "red")
    ctx = _ctx(tmp_path, artifact_dir=d, enforce=True)
    text = s0.render_report(ctx, {"census": s0.LegResult(True)}, {}, 1.0, "enforce")
    line = next(ln for ln in text.splitlines() if ln.startswith("PUSH_STAGE0_LAST_BACKGROUND"))
    assert "result=red" in line, "a red verdict from the push is announced here, by the next stage 0"
    assert s0.verdict({"census": s0.LegResult(True)}, True) == s0.EXIT_OK, "report mode: the line informs and never refuses"


# ── the job ──────────────────────────────────────────────────────────────────

def test_the_job_judges_the_tips_tree_with_four_workers_and_writes_a_complete_verdict(scratch: Scratch) -> None:
    assert _run_job(scratch).returncode == 0
    rec = json.loads(scratch.rec.read_text())
    assert rec["marker"] == "tip", "the tip's marker.txt, not the dirty live checkout's"
    tree_dir = Path(rec["cwd"]).resolve()
    assert tree_dir != scratch.work.resolve() and not str(tree_dir).startswith(str(scratch.work.resolve()))
    assert rec["argv"] == ["run", "--base", scratch.base, "--repo", rec["cwd"], "--", "-n", "4"]
    assert Path(rec["nexus_file"]).resolve().is_relative_to(tree_dir), "`import nexus` resolved to the tip's src, which is what the meta-tests judge"
    v = _verdict(scratch)
    assert {"tip": v["tip"], "tree": v["tree"], "base": v["base"], "result": v["result"], "exit_code": v["exit_code"]} == {
        "tip": scratch.tip, "tree": scratch.tree, "base": scratch.base, "result": "green", "exit_code": 0}
    assert isinstance(v["seconds"], float) and v["finished_at"].endswith("+00:00") and v["log"] == str(scratch.files.log)
    assert "ran in 1.0s" in scratch.files.log.read_text(), "the stub's output is in the log"


def test_uv_is_pointed_at_the_jobs_own_environment_and_never_allowed_to_sync(scratch: Scratch) -> None:
    _run_job(scratch)
    rec = json.loads(scratch.rec.read_text())
    assert rec["uv_env"] == sys.prefix and rec["uv_no_sync"] == "1", "the tip's tree has no venv: uv must not build one there or sync the live one"
    assert rec["blocked"] == [], "the job blocks INT, TERM and HUP for itself; the meta-tests it starts must get them unblocked"
    assert rec["pythonpath"].startswith(str(Path(rec["cwd"]) / "src"))


def test_a_job_with_no_virtual_environment_ends_with_an_error_verdict_and_makes_no_tree(scratch: Scratch) -> None:
    """Run from a Python whose sys.prefix has no pyvenv.cfg: `uv run` would build a venv inside the throwaway tree."""
    scratch.directory.mkdir(mode=0o700)
    bare = scratch.tmp / "bare-prefix"
    bare.mkdir()
    code = "import sys; sys.prefix = sys.argv[1]; import stage0_meta_bg as mb; sys.exit(mb.main(sys.argv[2:]))"
    with open(scratch.files.log, "wb") as fh:
        done = subprocess.run([sys.executable, "-c", code, str(bare), *scratch.job_argv()[2:]], stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                              env={**scratch.env(), "PYTHONPATH": str(SCRIPTS)}, timeout=60, check=False)
    assert done.returncode != 0
    v = _verdict(scratch)
    assert v["result"] == "error" and "no virtual environment" in v["detail"] and "pyvenv.cfg" in v["detail"]
    assert not scratch.rec.exists(), "the meta-tests were not started"
    assert scratch.leftovers() == [] and len(scratch.worktrees()) == 1


def test_a_tip_whose_src_is_not_what_imports_is_an_error_verdict_not_a_judgement_of_another_tree(scratch: Scratch) -> None:
    _git("rm", "-q", "-r", "src", cwd=scratch.work)
    _git("commit", "-q", "-m", "no src", cwd=scratch.work)
    tip = _git("rev-parse", "HEAD", cwd=scratch.work)
    scratch.directory.mkdir(mode=0o700)
    with open(scratch.files.log, "wb") as fh:
        subprocess.run(scratch.job_argv(tip=tip), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=scratch.env(), timeout=60, check=False)
    v = _verdict(scratch)
    assert v["result"] == "error" and "import nexus" in v["detail"] and "not under" in v["detail"]
    assert not scratch.rec.exists()


def test_the_job_removes_its_worktree_and_its_temp_directory(scratch: Scratch) -> None:
    before = scratch.worktrees()
    _run_job(scratch)
    assert scratch.worktrees() == before and scratch.leftovers() == []


def test_a_red_run_is_a_red_verdict_with_its_exit_code_and_the_tail_of_the_output(scratch: Scratch) -> None:
    assert _run_job(scratch, STUB_EXIT="3").returncode == 3
    v = _verdict(scratch)
    assert v["result"] == "red" and v["exit_code"] == 3 and "exited 3" in v["detail"] and "1 failed" in v["detail"]


def test_an_exit_zero_with_no_verdict_line_is_red_in_the_job_as_it_is_inline(scratch: Scratch) -> None:
    (scratch.work / "scripts" / "meta_tests.py").write_text("print('nothing to say')\n")
    _git("add", "scripts/meta_tests.py", cwd=scratch.work)
    _git("commit", "-q", "-m", "silent", cwd=scratch.work)
    scratch.tip, scratch.tree = _git("rev-parse", "HEAD", cwd=scratch.work), _git("rev-parse", "HEAD^{tree}", cwd=scratch.work)
    _run_job(scratch)
    v = _verdict(scratch)
    assert v["result"] == "red" and "without a verdict line" in v["detail"]


def test_a_job_that_cannot_make_its_worktree_writes_an_error_verdict(scratch: Scratch) -> None:
    scratch.directory.mkdir(mode=0o700)
    with open(scratch.files.log, "wb") as fh:
        ran = subprocess.run(scratch.job_argv(tip="f" * 40), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=scratch.env(), timeout=60, check=False)
    assert ran.returncode != 0
    v = _verdict(scratch)
    assert v["result"] == "error" and v["exit_code"] is None and "could not run" in v["detail"] and scratch.leftovers() == []


def test_an_unexpected_exception_is_an_error_verdict_with_its_text_and_the_worktree_still_goes(scratch: Scratch) -> None:
    """Something inside the job raises after the worktree exists (the import probe, replaced in the job's own process)."""
    scratch.directory.mkdir(mode=0o700)
    before = scratch.worktrees()
    code = ("import sys; import stage0_meta_bg as mb\n"
            "def boom(_tree): raise RuntimeError('the probe blew up')\n"
            "mb._import_problem = boom\n"
            "sys.exit(mb.main(sys.argv[1:]))")
    with open(scratch.files.log, "wb") as fh:
        done = subprocess.run([sys.executable, "-c", code, *scratch.job_argv()[2:]], stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                              env={**scratch.env(), "PYTHONPATH": str(SCRIPTS)}, timeout=60, check=False)
    assert done.returncode == 1
    v = _verdict(scratch)
    assert v["result"] == "error" and "crashed" in v["detail"] and "RuntimeError: the probe blew up" in v["detail"]
    assert scratch.worktrees() == before and scratch.leftovers() == []


def test_a_run_past_its_time_bound_is_a_red_verdict_and_the_meta_tests_are_stopped(scratch: Scratch) -> None:
    done = _run_job(scratch, STUB_WAIT=str(scratch.release), NX_STAGE0_META_TIMEOUT_S="1")
    assert done.returncode == 1
    v = _verdict(scratch)
    assert v["result"] == "red" and "ran past 1s" in v["detail"] and v["exit_code"] is None
    stub_pid = json.loads(scratch.rec.read_text())["pid"]
    _wait(lambda: not _alive(stub_pid), "the stopped meta-tests process to be gone")
    assert len(scratch.worktrees()) == 1 and scratch.leftovers() == []


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_while_the_meta_tests_run_stops_them_removes_the_worktree_and_writes_an_aborted_verdict(scratch: Scratch, sig: signal.Signals) -> None:
    """The job starts with all three signals inherited as SIG_IGN (an exec wrapper), so the test does not depend on how pytest was started: an
    ignored signal is dropped on arrival and never pends, so without the job's own no-op handlers it could not be stopped."""
    before = scratch.worktrees()
    job = _start_job(scratch, scratch.env(STUB_WAIT=str(scratch.release)), inherit_ignored=True)
    try:
        _wait(scratch.rec.exists, "the stub to start under the job")
        stub_pid = json.loads(scratch.rec.read_text())["pid"]
        assert len(scratch.worktrees()) == len(before) + 1, "the job's worktree exists while it runs"
        job.send_signal(sig)
        assert job.wait(timeout=60) == 128 + sig
    finally:
        if job.poll() is None:
            job.kill()
            job.wait()
    _wait(lambda: not _alive(stub_pid), "the meta-tests process to be gone")
    assert scratch.worktrees() == before and scratch.leftovers() == []
    v = _verdict(scratch)
    assert v["result"] == "aborted" and v["exit_code"] is None and "signal" in v["detail"]


def test_a_term_during_the_checkout_leaves_no_worktree_behind(scratch: Scratch) -> None:
    """The checkout is held open by a smudge filter. The signal used to land inside `git worktree add` and unwind past the tree's own cleanup,
    leaving a locked, half-made worktree entry (and a temp directory) behind; now it waits for the checkout and the job cleans up after it."""
    hold = scratch.tmp / "hold"
    hold.mkdir()
    (scratch.work / "slow.sh").write_text(f'if [ -e {hold}/on ]; then touch {hold}/started; while [ ! -e {hold}/release ]; do sleep 0.05; done; fi\ncat\n')
    (scratch.work / ".gitattributes").write_text("slow.txt filter=slow\n")
    (scratch.work / "slow.txt").write_text("content\n")
    _git("config", "filter.slow.smudge", f"sh {scratch.work}/slow.sh", cwd=scratch.work)
    _git("config", "filter.slow.clean", "cat", cwd=scratch.work)
    _git("add", ".gitattributes", "slow.txt", cwd=scratch.work)
    _git("commit", "-q", "-m", "slow checkout", cwd=scratch.work)
    tip = _git("rev-parse", "HEAD", cwd=scratch.work)
    scratch.tree = _git("rev-parse", "HEAD^{tree}", cwd=scratch.work)
    before = scratch.worktrees()
    (hold / "on").write_text("")
    job = _start_job(scratch, scratch.env(), tip=tip)
    try:
        _wait((hold / "started").exists, "the checkout to reach the slow file")
        assert len(scratch.worktrees()) == len(before) + 1, "the worktree is half made"
        job.terminate()
        (hold / "release").write_text("")
        assert job.wait(timeout=60) == 128 + signal.SIGTERM
    finally:
        (hold / "release").write_text("")
        if job.poll() is None:
            job.kill()
            job.wait()
    assert scratch.worktrees() == before, "no worktree entry is left, locked or not"
    assert scratch.leftovers() == []
    v = _verdict(scratch)
    assert v["result"] == "aborted" and not scratch.rec.exists(), "and the meta-tests never started"


def test_the_verdict_is_written_private_and_whole(scratch: Scratch) -> None:
    _run_job(scratch)
    assert stat.S_IMODE(scratch.directory.stat().st_mode) == 0o700 and stat.S_IMODE(scratch.files.verdict.stat().st_mode) == 0o600
    assert [p.name for p in scratch.directory.iterdir() if p.name.endswith(".tmp")] == [], "written through a temp file that was renamed away"


def test_a_job_that_finds_its_lock_held_does_nothing(scratch: Scratch) -> None:
    scratch.directory.mkdir(mode=0o700)
    fd = mb._open_lock(scratch.files.lock)
    try:
        assert mb._try_lock(fd)
        done = _run_job(scratch)
        assert done.returncode == mb.EXIT_LOCKED and not scratch.files.verdict.exists() and not scratch.rec.exists()
    finally:
        os.close(fd)


# ── the launcher ─────────────────────────────────────────────────────────────

def test_launch_returns_while_the_job_runs_and_the_job_holds_nothing_of_the_callers(scratch: Scratch) -> None:
    done, line = _launch_in_child(scratch, scratch.env(STUB_WAIT=str(scratch.release)), extra_fd=True)
    assert done.returncode == 0, done.stderr
    assert line == f"{mb.LINE} log={scratch.files.log} verdict={scratch.files.verdict}"
    assert done.stderr == "", "the job wrote nothing to the caller's stderr, and the caller's pipes reached EOF while the job was still running"
    assert not scratch.files.verdict.exists(), "the verdict is not there yet: launch did not wait"
    _wait(scratch.rec.exists, "the stub to start under the job")
    note = json.loads(scratch.files.start.read_text())
    assert os.getsid(note["pid"]) == note["pid"], "the job is its own session leader: it outlives the caller and its terminal"
    rec = json.loads(scratch.rec.read_text())
    assert rec["stdin_is_dev_null"] is True, "fd 0 is /dev/null itself (a terminal or a pipe would fail this), so nothing can block on it"
    lock_inode = scratch.files.lock.stat().st_ino
    assert [ino for _fd, ino in rec["extra_fds"]] == [lock_inode], "the meta-tests hold the job's lock and no other descriptor: not the caller's extra one"
    header = scratch.files.log.read_text().splitlines()[0]
    assert re.search(r"open_fds=\[\d+\]$", header), f"the job itself holds one descriptor beyond 0-2 (the lock): {header}"
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the job's verdict")
    assert _verdict(scratch)["result"] == "green"


def test_a_second_launch_finds_the_lock_taken_and_starts_no_second_job(scratch: Scratch) -> None:
    env = scratch.env(STUB_WAIT=str(scratch.release))
    _launch_in_child(scratch, env)
    _wait(scratch.rec.exists, "the stub to start under the job")
    first = json.loads(scratch.files.start.read_text())
    done, line = _launch_in_child(scratch, env)
    assert f"already running, pid {first['pid']}" in line and line.startswith(mb.LINE + " log="), line
    assert json.loads(scratch.files.start.read_text()) == first, "no new job was started"
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the job's verdict")
    done, line = _launch_in_child(scratch, env)
    assert "already ended green" in line and json.loads(scratch.files.start.read_text()) == first, "a green verdict is not run again"


def test_a_launch_on_an_old_lock_file_makes_it_fresh_so_the_launchs_own_prune_keeps_the_lock(scratch: Scratch) -> None:
    env = scratch.env(STUB_WAIT=str(scratch.release))
    scratch.files.lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    scratch.files.lock.write_text("")
    old = time.time() - ho.KEEP_SECONDS - 60
    os.utime(scratch.files.lock, (old, old))
    inode = scratch.files.lock.stat().st_ino
    _launch_in_child(scratch, env)
    _wait(scratch.rec.exists, "the stub to start under the job")
    assert scratch.files.lock.exists() and scratch.files.lock.stat().st_ino == inode, "the held lock was pruned: a later launch would lock a new inode"
    done, line = _launch_in_child(scratch, env)
    assert "already running" in line, line
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the job's verdict")


def test_two_launches_at_once_start_exactly_one_job(scratch: Scratch) -> None:
    env = {**scratch.env(STUB_WAIT=str(scratch.release)), "PYTHONPATH": str(SCRIPTS)}
    code = ("import sys; from pathlib import Path; import stage0_meta_bg as mb; a = sys.argv\n"
            "print(mb.launch(Path(a[1]), sys.executable, a[2], a[3], a[4], Path(a[5])).line)")
    argv = [sys.executable, "-c", code, str(scratch.work), scratch.base, scratch.tip, scratch.tree, str(scratch.directory)]
    procs = [subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, text=True) for _ in range(4)]
    lines = [p.communicate(timeout=60)[0].strip() for p in procs]
    assert sum("already running" not in ln for ln in lines) == 1 and sum("already running" in ln for ln in lines) == 3, lines
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the job's verdict")


def test_the_lock_outlives_a_killed_job_while_its_meta_tests_run(scratch: Scratch) -> None:
    """A KILL of the job cannot clean up, but the lock is shared with the meta-tests process, so the kernel keeps it held for as long as any of
    them lives: a later launch still says running, and one after they are gone starts afresh."""
    env = scratch.env(STUB_WAIT=str(scratch.release))
    _launch_in_child(scratch, env)
    _wait(scratch.rec.exists, "the stub to start under the job")
    note = json.loads(scratch.files.start.read_text())
    stub_pid = json.loads(scratch.rec.read_text())["pid"]
    os.kill(note["pid"], signal.SIGKILL)
    _wait(lambda: not _alive(note["pid"]), "the killed job to be gone")
    _done, line = _launch_in_child(scratch, env)
    assert "already running" in line, "the meta-tests it started still hold the lock"
    scratch.release.write_text("go")
    _wait(lambda: not _alive(stub_pid), "the orphaned meta-tests to end")
    scratch.release.unlink()
    scratch.rec.unlink()
    _done, line = _launch_in_child(scratch, env)
    assert "already running" not in line and "already ended" not in line, "no holder is left: a launch starts a new job"
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the new job's verdict")


def test_a_start_note_is_no_evidence_of_a_running_job(scratch: Scratch) -> None:
    """The old guard believed a note naming a live pid. A note naming this very test process, or a non-number, with nobody holding the lock, is
    stale: the launch starts a job."""
    ho.write_private_json(scratch.files.start, {"tip": scratch.tip, "tree": scratch.tree, "base": scratch.base, "pid": os.getpid(), "started": time.time()})
    done, line = _launch_in_child(scratch, scratch.env())
    assert "already running" not in line, line
    _wait(scratch.files.verdict.exists, "the job's verdict")
    ho.write_private_json(scratch.files.start, {"tip": scratch.tip, "tree": scratch.tree, "base": scratch.base, "pid": "not-a-number", "started": "soon"})
    scratch.files.verdict.unlink()
    fd = mb._open_lock(scratch.files.lock)
    try:
        _wait(lambda: mb._try_lock(fd), "the first job to exit and release its lock (it writes the verdict before it exits)")
        _done, line = _launch_in_child(scratch, scratch.env())
        assert line.endswith("(already running)"), f"a non-numeric note neither crashes the launch nor invents a pid: {line}"
        assert "result=aborted" not in mb.last_background_line(scratch.directory), "and the advisory copes with it too"
    finally:
        os.close(fd)


def test_a_job_on_another_base_never_touches_a_running_jobs_files(scratch: Scratch) -> None:
    env = scratch.env(STUB_WAIT=str(scratch.release))
    _launch_in_child(scratch, env)
    _wait(scratch.rec.exists, "the first job's stub to start")
    first_log = scratch.files.log.read_text()
    other = mb.files_for(scratch.directory, scratch.tree, OTHER_BASE)
    assert other.log != scratch.files.log and other.lock != scratch.files.lock
    _done, line = _launch_in_child(scratch, env, base=OTHER_BASE)
    assert "already running" not in line and str(other.log) in line, "a different base is a different job"
    assert scratch.files.log.read_text().startswith(first_log), "the running job's log was not unlinked or truncated"
    scratch.release.write_text("go")
    _wait(lambda: scratch.files.verdict.exists() and other.verdict.exists(), "both verdicts")
    assert _verdict(scratch)["base"] == scratch.base and _verdict(scratch, other)["base"] == OTHER_BASE
    assert "ran in 1.0s" in scratch.files.log.read_text() and "ran in 1.0s" in other.log.read_text(), "each job read its own output"


def test_a_red_verdict_is_run_again_not_reused(scratch: Scratch) -> None:
    scratch.release.write_text("go")
    _launch_in_child(scratch, scratch.env(STUB_EXIT="1"))
    _wait(scratch.files.verdict.exists, "the first job's verdict")
    first = json.loads(scratch.files.start.read_text())
    assert _verdict(scratch)["result"] == "red"
    _launch_in_child(scratch, scratch.env())
    _wait(lambda: scratch.files.verdict.exists() and _verdict(scratch)["result"] == "green", "the second job's verdict")
    assert json.loads(scratch.files.start.read_text())["pid"] != first["pid"]


def test_the_log_name_is_never_followed_when_it_is_a_link(scratch: Scratch) -> None:
    scratch.directory.mkdir(mode=0o700)
    victim = scratch.tmp / "victim.txt"
    victim.write_text("keep me")
    os.symlink(victim, scratch.files.log)
    done, _line = _launch_in_child(scratch, scratch.env())
    assert done.returncode == 0, done.stderr
    _wait(scratch.files.verdict.exists, "the job's verdict")
    assert victim.read_text() == "keep me" and not scratch.files.log.is_symlink()
    assert stat.S_IMODE(scratch.files.log.stat().st_mode) == 0o600


def test_launch_refuses_a_directory_it_cannot_make_private(scratch: Scratch, tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    done, _line = _launch_in_child(scratch, scratch.env(), directory=shared)
    assert done.returncode != 0 and "private directory" in done.stderr
    assert not scratch.rec.exists(), "no job was started"


def test_the_launch_command_prints_the_line_and_a_failure_is_a_line_not_a_traceback(scratch: Scratch, tmp_path: Path) -> None:
    argv = [sys.executable, str(SCRIPTS / "stage0_meta_bg.py"), "launch", "--repo", str(scratch.work), "--tip", scratch.tip, "--tree", scratch.tree,
            "--base", scratch.base, "--dir", str(scratch.directory)]
    done = subprocess.run(argv, env=scratch.env(), capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0 and done.stdout.startswith(f"{mb.LINE} log={scratch.files.log} verdict="), done.stdout + done.stderr
    _wait(scratch.files.verdict.exists, "the job's verdict")
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    bad = subprocess.run([*argv[:-1], str(shared)], env=scratch.env(), capture_output=True, text=True, timeout=60, check=False)
    assert bad.returncode == 1 and bad.stdout.startswith("PUSH_STAGE0_BACKGROUND_FAILED meta-tests:") and "Traceback" not in bad.stderr
