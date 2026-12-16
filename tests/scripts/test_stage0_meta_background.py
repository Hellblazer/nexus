# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/stage0_meta_bg.py and stage 0's meta-tests leg in the push (nexus-zzbtl.1, fix round).

The meta-tests leg took 390 s of a 409 s stage 0 and held every push. In the push it is now a detached job: the push never waits on it,
the job judges the TIP's tree (not the live checkout) with ``-n 4``, writes a verdict file, and removes its worktree on every exit path.
An empty or docs-only outbound range skips the leg. A hand run still runs it inline, now with ``-n 4``. The processes here are real: a
scratch repo whose ``scripts/meta_tests.py`` is a small stub, the real job, the real launcher, a real signal.
"""
from __future__ import annotations

import dataclasses
import io
import json
import os
import re
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml

import stage0_checks as s0
import stage0_meta_bg as mb
from tests._tmp_root import child_env_with_tmpdir

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
CI_YML = REPO / ".github" / "workflows" / "ci.yml"
_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]

STUB = textwrap.dedent('''\
    import json, os, pathlib, sys, time
    if sys.argv[1] == "staleness":      # stage 0 reads this advisory from the tip's tree after its legs
        print(json.dumps({"alarm": False}))
        sys.exit(0)
    pathlib.Path(os.environ["STUB_REC"]).write_text(json.dumps({
        "argv": sys.argv[1:], "cwd": os.getcwd(), "marker": pathlib.Path("marker.txt").read_text(), "stdin_bytes": len(sys.stdin.read()),
        "pythonpath": os.environ.get("PYTHONPATH", ""), "pid": os.getpid(), "uv_env": os.environ.get("UV_PROJECT_ENVIRONMENT", ""),
        "uv_no_sync": os.environ.get("UV_NO_SYNC", "")}))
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
        return mb.files_for(self.directory, self.tree)

    def env(self, **extra: str) -> dict[str, str]:
        base = {**os.environ, "STUB_REC": str(self.rec), **extra}
        return child_env_with_tmpdir(base, self.tmp)

    def job_argv(self, log: Path) -> list[str]:
        return [sys.executable, str(SCRIPTS / "stage0_meta_bg.py"), "job", "--repo", str(self.work), "--base", self.base, "--tip", self.tip,
                "--tree", self.tree, "--verdict", str(self.files.verdict), "--log", str(log)]

    def worktrees(self) -> list[str]:
        return [ln for ln in _git("worktree", "list", "--porcelain", cwd=self.work).splitlines() if ln.startswith("worktree ")]

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.tmp.iterdir() if p.name.startswith("stage0-meta."))


@pytest.fixture()
def scratch(tmp_path: Path) -> Iterator[Scratch]:
    """A repo with a base commit and a tip commit that changes marker.txt; the live checkout is then made dirty, so judging it and judging
    the tip's tree give different answers."""
    work = tmp_path / "work"
    work.mkdir()
    _git("init", "-q", "--initial-branch=develop", cwd=work)
    (work / "scripts").mkdir()
    (work / "scripts" / "meta_tests.py").write_text(STUB)
    (work / "marker.txt").write_text("base")
    _git("add", "scripts/meta_tests.py", "marker.txt", cwd=work)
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


def _wait(predicate, what: str, seconds: float = 15.0) -> None:  # noqa: ANN001
    """Poll for an event that is certain to come (a job finishing, a stub starting); the bound only turns a hang into a failure."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        _TICK.wait(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def _verdict(s: Scratch) -> dict:
    return json.loads(s.files.verdict.read_text())


def _launch_in_child(s: Scratch, env: dict[str, str], *, directory: Path | None = None) -> tuple[subprocess.CompletedProcess, str]:
    """mb.launch() from a separate process whose stdout and stderr are pipes the test reads to EOF: it returns only if the job holds neither."""
    code = ("import sys; from pathlib import Path; import stage0_meta_bg as mb; a = sys.argv; "
            "print(mb.launch(Path(a[1]), sys.executable, a[2], a[3], a[4], Path(a[5])).line)")
    done = subprocess.run([sys.executable, "-c", code, str(s.work), s.base, s.tip, s.tree, str(directory or s.directory)], env={**env, "PYTHONPATH": str(SCRIPTS)},
                          capture_output=True, text=True, timeout=60, check=False)
    return done, done.stdout.strip()


# ── the docs-only skip ───────────────────────────────────────────────────────

def _ci_docs_only_script() -> str:
    """The ``case`` loop of ci.yml's doc-only predicate, as the text a runner would execute."""
    text = CI_YML.read_text()
    start = text.index("          docs_only=true\n")
    end = text.index('done <<< "$CHANGED_FILES"', start) + len('done <<< "$CHANGED_FILES"')
    return "\n".join(ln.strip() for ln in text[start:end].splitlines())


PATH_SETS = [
    {"docs/a.md"}, {"docs/rdr/x/y.md", "README.md"}, {"web/index.html"}, {"web/install.sh"}, {"web/install.ps1", "docs/a.md"},
    {"conexus/CHANGELOG.md"}, {"conexus/other.md"}, {"changelog/unreleased/nexus-1.md"}, {"changelog/unreleased/sub/x.md"},
    {"changelog/unreleased/x.txt"}, {"README.md"}, {"CHANGELOG.md"}, {"CHANGELOG.d/evil.py"}, {"LICENSE"}, {"LICENSE-vendor/code.py"},
    {"src/nexus/a.py"}, {"scripts/x.py"}, {"Makefile"}, {"docs/a.md", "src/nexus/a.py"}, {"pyproject.toml"}, {"tests/test_x.py", "docs/a.md"},
]


@pytest.mark.parametrize("paths", PATH_SETS, ids=lambda p: ",".join(sorted(p)))
def test_the_docs_only_test_agrees_with_ci_yml_on_every_path_set(paths: set[str]) -> None:
    """ci.yml's shell ``case`` is the one definition of docs-only; the Python function must say what it says. Both run over the same paths."""
    script = _ci_docs_only_script() + '\necho "$docs_only"'
    # the script reads CHANGED_FILES from a here-string: feed the paths through the variable it names
    ran = subprocess.run(["bash", "-c", script], env={**os.environ, "CHANGED_FILES": "\n".join(sorted(paths))}, capture_output=True, text=True, check=True)
    assert (ran.stdout.strip() == "true") == mb.docs_only(paths), paths


def test_the_ci_script_the_parity_test_reads_is_the_real_case_block() -> None:
    script = _ci_docs_only_script()
    assert "case" in script and "docs/*) ;;" in script and "esac" in script, "if ci.yml moves the predicate this test must follow it, not pass vacuously"
    assert yaml.safe_load(CI_YML.read_text())["jobs"]["changes"], "the changes job still exists"


def test_an_empty_range_and_a_docs_only_range_skip_the_leg_a_code_range_does_not() -> None:
    assert "no path" in (mb.skip_reason(set()) or "")
    assert "only docs" in (mb.skip_reason({"docs/a.md", "README.md"}) or "")
    assert mb.skip_reason({"docs/a.md", "src/nexus/a.py"}) is None, "one code path in a docs push is a code push"
    assert mb.skip_reason({"changelog/unreleased/nexus-1.md"}) is not None


# ── the leg in stage 0 ───────────────────────────────────────────────────────

def _ctx(tmp_path: Path, **over: object) -> s0.Ctx:
    tree = tmp_path / "tree"
    tree.mkdir(exist_ok=True)
    fields = {"repo": tmp_path, "tree": tree, "base": "refs/remotes/origin/develop", "tip": "t" * 40, "base_sha": "b" * 40, "tree_sha": "e" * 40,
              "paths": {"src/nexus/cli.py"}, "python": "python3"}
    return s0.Ctx(**{**fields, **over})  # type: ignore[arg-type]


USABLE = (0, json.dumps({"always": {}, "selected": {"tests/a.py": "x"}, "known": 267, "changed": ["x"], "java": {}, "java_known": 0}))


def _run_meta_leg(ctx: s0.Ctx, monkeypatch: pytest.MonkeyPatch, run: tuple[int, str] = (0, "meta-tests ran in 5.0s (exit 0)\n")) -> tuple[s0.LegResult, list[list[str]]]:
    seen: list[list[str]] = []

    def fake_exec(argv, cwd, cost):  # noqa: ANN001
        seen.append(list(argv))
        return USABLE if argv[2] == "select" else run

    monkeypatch.setattr(s0, "_exec", fake_exec)
    leg = next(leg for leg in s0.build_legs(ctx)[0] if leg.name == "meta-tests")
    return s0.run_leg(dataclasses.replace(leg, needs=()), ctx), seen


def test_a_hand_run_runs_the_meta_tests_inline_with_four_workers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, seen = _run_meta_leg(_ctx(tmp_path), monkeypatch)
    assert result.ok and not result.background
    run = next(argv for argv in seen if argv[2] == "run")
    assert run[-3:] == ["--", "-n", "4"], f"pytest's own arguments go after --, as meta_tests.py takes them: {run}"
    assert "--repo" in run and run[run.index("--repo") + 1] == str(tmp_path), "a hand run judges this checkout, as it always did"


def test_in_the_push_the_leg_starts_a_detached_job_and_does_not_run_the_meta_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple] = []
    line = f"{mb.LINE} log=/x/t.meta.log verdict=/x/t.meta.verdict.json"
    monkeypatch.setattr(mb, "launch", lambda *a: started.append(a) or mb.Started(line, mb.files_for(Path("/x"), "e" * 40), 4242))
    ctx = _ctx(tmp_path, meta_background=True, artifact_dir=tmp_path / "ho")
    result, seen = _run_meta_leg(ctx, monkeypatch)
    assert [argv[2] for argv in seen] == ["select"], "the run never happens in stage 0; only the cheap selection read does"
    assert not result.ok and result.background == line, "not green: nothing was judged"
    assert started == [(tmp_path, "python3", "b" * 40, "t" * 40, "e" * 40, tmp_path / "ho")], "the job is told the base commit, the tip and the tip's tree"


def test_a_stale_manifest_is_still_unverified_in_the_push_and_starts_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[tuple] = []
    monkeypatch.setattr(mb, "launch", lambda *a: started.append(a))
    always = {f"tests/t{i}.py": "not in the manifest (new since the build): surface unknown" for i in range(5)}
    monkeypatch.setattr(s0, "_exec", lambda argv, cwd, cost: (0, json.dumps({"always": always, "selected": {}, "known": 5, "changed": ["x"]})))
    leg = next(leg for leg in s0.build_legs(_ctx(tmp_path, meta_background=True))[0] if leg.name == "meta-tests")
    result = s0.run_leg(dataclasses.replace(leg, needs=()), _ctx(tmp_path, meta_background=True))
    assert not result.ok and not result.background and result.detail.startswith("UNVERIFIED") and started == []


def test_a_job_that_cannot_be_started_is_a_red_not_a_silent_skip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object) -> None:
        raise OSError("no private directory")

    monkeypatch.setattr(mb, "launch", boom)
    result, _seen = _run_meta_leg(_ctx(tmp_path, meta_background=True), monkeypatch)
    assert not result.ok and not result.background and "could not start" in result.detail and "no private directory" in result.detail


@pytest.mark.parametrize("paths, skipped", [(set(), True), ({"docs/a.md"}, True), ({"README.md", "docs/b.md"}, True), ({"src/nexus/a.py"}, False),
                                            ({"docs/a.md", "scripts/x.py"}, False)])
def test_build_legs_skips_the_meta_tests_for_an_empty_or_docs_only_range(tmp_path: Path, paths: set[str], skipped: bool) -> None:
    legs, why = s0.build_legs(_ctx(tmp_path, paths=paths))
    assert ("meta-tests" in why) == skipped and (any(leg.name == "meta-tests" for leg in legs)) == (not skipped)
    if skipped:
        text = s0.render_report(_ctx(tmp_path, paths=paths), {}, why, 0.1, "report")
        assert re.search(r"^PUSH_STAGE0_SKIPPED meta-tests reason=\S", text, re.M), text


# ── the report counts a background leg as neither green nor red ─────────────

def _bg_result() -> s0.LegResult:
    line = f"{mb.LINE} log=/x/t.meta.log verdict=/x/t.meta.verdict.json"
    return s0.LegResult(False, line, background=line)


def test_a_background_leg_is_not_red_not_green_and_not_a_refusal_in_enforce_mode(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    results = {"census": s0.LegResult(True), "meta-tests": _bg_result()}
    text = s0.render_report(ctx, results, {}, 1.0, "enforce")
    assert "red=0" in text and "background=1" in text and "PUSH_STAGE0_RED" not in text
    assert f"\n{_bg_result().background}\n" in text, "the one PUSH_STAGE0_BACKGROUND line is in the report"
    assert text.count("PUSH_STAGE0_BACKGROUND") == 1
    assert "meta-tests(" not in text.split("PUSH_STAGE0_GREEN")[1].split("\n")[0], "and it is not listed green"
    assert s0.verdict(results, True) == s0.EXIT_OK, "--enforce does not refuse on it"
    assert s0.verdict({**results, "other": s0.LegResult(False, "x")}, True) == s0.EXIT_RED, "a real red still does"


def test_the_leg_progress_line_says_background_not_red() -> None:
    out = io.StringIO()
    s0.run_legs([s0.Leg("meta-tests", s0.MEDIUM, lambda _c: _bg_result())], _ctx(Path("/tmp")), out=out)
    assert "PUSH_STAGE0_LEG meta-tests background" in out.getvalue() and "RED" not in out.getvalue()


def test_a_background_leg_is_never_handed_over_as_green_or_reused(tmp_path: Path) -> None:
    entries = s0._handover_entries([s0.Leg("meta-tests", s0.MEDIUM, lambda _c: _bg_result(), pure=False)], {"meta-tests": _bg_result()})
    assert entries["meta-tests"]["ok"] is False and not entries["meta-tests"].get("background_green")


# ── main(): the flags, the note file ─────────────────────────────────────────

def _stage0_main(s: Scratch, tmp_path: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> tuple[int, str]:
    (tmp_path / "wd").mkdir(exist_ok=True)
    code = s0.main(["--repo", str(s.work), "--tip", s.tip, "--base", s.base, "--only", "meta-tests", "--workdir", str(tmp_path / "wd"),
                    "--handover", str(s.directory / f"{s.tree}.json"), "--python", sys.executable, *extra])
    return code, capsys.readouterr().out


def test_stage_0_with_the_background_flag_starts_the_job_and_returns_with_its_line(scratch: Scratch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("STUB_REC", str(scratch.rec))
    monkeypatch.setenv("STUB_WAIT", str(scratch.release))
    # `select --json` is read from the live checkout's script (uncommitted here); the job runs the tip's committed one
    (scratch.work / "scripts" / "meta_tests.py").write_text(
        "import json, sys\nprint(json.dumps({'always': {}, 'selected': {'t.py': 'x'}, 'known': 9, 'changed': ['x']}) if sys.argv[1] == 'select' else '')\n")
    note = tmp_path / "note.txt"
    code, out = _stage0_main(scratch, tmp_path, capsys, "--enforce", "--meta-background", "--background-note", str(note))
    assert code == 0, out
    line = next(ln for ln in out.splitlines() if ln.startswith("PUSH_STAGE0_BACKGROUND meta-tests "))
    assert f"log={scratch.files.log} verdict={scratch.files.verdict}" in line
    assert note.read_text().strip() == line, "the push script reads the one line from the note file and repeats it in its summary"
    assert "PUSH_STAGE0_RED" not in out and "PUSH_STAGE0_GREEN meta-tests" not in out
    _wait(scratch.rec.exists, "the stub to start under the job")
    assert not scratch.files.verdict.exists(), "stage 0 had returned before the meta-tests finished"
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the job's verdict")
    assert _verdict(scratch)["result"] == "green"
    assert json.loads(scratch.rec.read_text())["marker"] == "tip", "the job read the tip's tree, not the dirty live checkout"


def test_stage_0_without_the_flag_writes_no_note_and_starts_no_job(scratch: Scratch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                  capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(s0, "_exec", lambda argv, cwd, cost: USABLE if argv[2] == "select" else (0, "meta-tests ran in 1s (exit 0)\n"))
    note = tmp_path / "note.txt"
    code, out = _stage0_main(scratch, tmp_path, capsys, "--background-note", str(note))
    assert code == 0 and "PUSH_STAGE0_BACKGROUND" not in out and not note.exists() and "PUSH_STAGE0_GREEN meta-tests" in out


# ── the job ──────────────────────────────────────────────────────────────────

def _run_job(s: Scratch, **extra_env: str) -> subprocess.CompletedProcess:
    s.directory.mkdir(mode=0o700, exist_ok=True)
    log = s.files.log
    with open(log, "wb") as fh:
        return subprocess.run(s.job_argv(log), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, env=s.env(**extra_env), timeout=120, check=False)


def test_the_job_judges_the_tips_tree_with_four_workers_and_writes_a_complete_verdict(scratch: Scratch) -> None:
    done = _run_job(scratch)
    assert done.returncode == 0
    rec = json.loads(scratch.rec.read_text())
    assert rec["marker"] == "tip", "the tip's marker.txt, not the dirty live checkout's"
    assert Path(rec["cwd"]).resolve() != scratch.work.resolve() and not str(Path(rec["cwd"]).resolve()).startswith(str(scratch.work.resolve()))
    assert rec["argv"] == ["run", "--base", scratch.base, "--repo", rec["cwd"], "--", "-n", "4"]
    assert rec["pythonpath"].startswith(str(Path(rec["cwd"]) / "src")), "the tip's src is imported first"
    assert rec["stdin_bytes"] == 0
    v = _verdict(scratch)
    assert {"tip": v["tip"], "tree": v["tree"], "base": v["base"], "result": v["result"], "exit_code": v["exit_code"]} == {
        "tip": scratch.tip, "tree": scratch.tree, "base": scratch.base, "result": "green", "exit_code": 0}
    assert isinstance(v["seconds"], float) and v["finished_at"].endswith("+00:00") and v["log"] == str(scratch.files.log)
    assert "marker" not in scratch.files.log.read_text() and "ran in 1.0s" in scratch.files.log.read_text(), "the stub's output is in the log"


def test_the_job_removes_its_worktree_and_its_temp_directory(scratch: Scratch) -> None:
    before = scratch.worktrees()
    _run_job(scratch)
    assert scratch.worktrees() == before, "no worktree entry is left"
    assert scratch.leftovers() == [], "and no stage0-meta temp directory"


def test_a_red_run_is_a_red_verdict_with_its_exit_code_and_the_tail_of_the_output(scratch: Scratch) -> None:
    done = _run_job(scratch, STUB_EXIT="3")
    assert done.returncode == 3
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
    scratch.tip = "f" * 40
    done = _run_job(scratch)
    assert done.returncode != 0
    v = _verdict(scratch)
    assert v["result"] == "error" and v["exit_code"] is None and "could not run" in v["detail"]
    assert scratch.leftovers() == []


def test_a_term_stops_the_meta_tests_removes_the_worktree_and_writes_an_aborted_verdict(scratch: Scratch) -> None:
    scratch.directory.mkdir(mode=0o700, exist_ok=True)
    before = scratch.worktrees()
    with open(scratch.files.log, "wb") as fh:
        job = subprocess.Popen(scratch.job_argv(scratch.files.log), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                               env=scratch.env(STUB_WAIT=str(scratch.release)))
    try:
        _wait(scratch.rec.exists, "the stub to start under the job")
        stub_pid = json.loads(scratch.rec.read_text())["pid"]
        assert len(scratch.worktrees()) == len(before) + 1, "the job's worktree exists while it runs"
        job.terminate()
        assert job.wait(timeout=60) == 128 + signal.SIGTERM
    finally:
        if job.poll() is None:
            job.kill()
            job.wait()

    def gone() -> bool:
        try:
            os.kill(stub_pid, 0)
        except ProcessLookupError:
            return True
        return False

    _wait(gone, "the meta-tests process to be gone")
    assert scratch.worktrees() == before and scratch.leftovers() == []
    v = _verdict(scratch)
    assert v["result"] == "aborted" and v["exit_code"] is None and "signal" in v["detail"]


def test_the_verdict_is_written_private_and_whole(scratch: Scratch) -> None:
    _run_job(scratch)
    assert oct(scratch.directory.stat().st_mode & 0o777) == "0o700"
    assert oct(scratch.files.verdict.stat().st_mode & 0o777) == "0o600"
    assert [p.name for p in scratch.directory.iterdir() if p.name.endswith(".tmp")] == [], "written through a temp file that was renamed away"


# ── the launcher ─────────────────────────────────────────────────────────────

def test_launch_returns_while_the_job_runs_and_the_job_holds_none_of_the_callers_pipes(scratch: Scratch) -> None:
    done, line = _launch_in_child(scratch, scratch.env(STUB_WAIT=str(scratch.release)))
    assert done.returncode == 0, done.stderr
    assert line == f"{mb.LINE} log={scratch.files.log} verdict={scratch.files.verdict}"
    assert done.stderr == "", "the job wrote nothing to the caller's stderr, and the caller's pipes reached EOF while the job was still running"
    assert not scratch.files.verdict.exists(), "the verdict is not there yet: launch did not wait"
    _wait(scratch.rec.exists, "the stub to start under the job")
    note = json.loads(scratch.files.start.read_text())
    assert os.getsid(note["pid"]) == note["pid"], "the job is its own session leader: it outlives the caller and its terminal"
    scratch.release.write_text("go")
    _wait(scratch.files.verdict.exists, "the job's verdict")
    assert _verdict(scratch)["result"] == "green"
    assert json.loads(scratch.rec.read_text())["stdin_bytes"] == 0, "stdin is /dev/null, so nothing can block on a terminal"


def test_a_second_launch_for_the_same_tree_does_not_start_a_second_job(scratch: Scratch) -> None:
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
    assert oct(scratch.files.log.stat().st_mode & 0o777) == "0o600"


def test_launch_refuses_a_directory_it_cannot_make_private(scratch: Scratch, tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    done, _line = _launch_in_child(scratch, scratch.env(), directory=shared)
    assert done.returncode != 0 and "private directory" in done.stderr
    assert not scratch.rec.exists(), "no job was started"


def test_launch_uses_the_callers_environment_without_a_sync(scratch: Scratch) -> None:
    """The tip's tree has no venv: `uv run` inside it would build one. The job points it at its own interpreter's environment and forbids a sync."""
    _launch_in_child(scratch, scratch.env())
    _wait(scratch.files.verdict.exists, "the job's verdict")
    rec = json.loads(scratch.rec.read_text())
    if (Path(sys.prefix) / "pyvenv.cfg").is_file():
        assert rec["uv_env"] == sys.prefix and rec["uv_no_sync"] == "1"

