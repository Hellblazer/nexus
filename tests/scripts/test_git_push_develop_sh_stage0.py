# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh runs stage 0 first (nexus-zzbtl.1).

Stage 0 (scripts/stage0_checks.py) is the cheap pre-push checks run together. The push script calls it before the scope audit, the
develop-red hold and the lock, and in report mode (the default) the push goes on after the report. ``--stage0 enforce`` refuses a
red (exit 16), ``--skip-stage0 '<reason>'`` skips it on the record, and the remote branch arms it (it carries the script), as it
arms the check gate.

The fixtures copy the push script, its library and the scope audit into a kit directory so a STUB ``stage0_checks.py`` can sit
beside it and log when it ran, in the same argv log the ``nx`` stand-in writes. One test at the end runs the real stage 0 and the
real check gate together on an armed repository and pins that a light leg stage 0 ran green does not run again in the gate.
"""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests._child_process import kill_group, signal_group
from tests._tmp_root import child_env_with_tmpdir

_TICK = threading.Event()   # never set: a bounded pause between polls that sleep_ratchet.py does not count

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, file: str):  # noqa: ANN202 -- a module object
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_rec = _load("_git_push_develop_record_helpers", "test_git_push_develop_sh_record.py")
_chk = _load("_git_push_develop_checks_helpers", "test_git_push_develop_sh_checks.py")
repos, fake_nx, armed = _rec.repos, _rec.fake_nx, _chk.armed  # fixtures, re-exposed
_git, _commit, _log, _calls = _rec._git, _rec._commit, _rec._log, _rec._calls

STUB = '''\
import json, os, subprocess, sys
with open(os.environ["FAKE_NX_LOG"], "a") as fh:
    fh.write(json.dumps(["@stage0", sys.argv[1:]]) + "\\n")
if os.environ.get("STUB_STAGE0_LAUNCH") and "--launch-note" in sys.argv:    # what the real stage 0 writes for a deferred meta-tests leg
    arg = lambda name: sys.argv[sys.argv.index(name) + 1]
    rev = lambda ref: subprocess.run(["git", "rev-parse", ref], capture_output=True, text=True, check=True).stdout.strip()
    with open(arg("--launch-note"), "w") as note:
        note.write(f"tip={rev(arg('--tip'))}\\ntree={rev(arg('--tip') + '^{tree}')}\\nbase={rev(arg('--base'))}\\n")
if os.environ.get("STUB_STAGE0_WAIT"):    # a stage 0 that is still running: what the real one does on a Ctrl-C is exit 128 + the signal
    import signal, time
    signal.signal(signal.SIGINT, lambda *_: sys.exit(130))
    open(os.environ["STUB_STAGE0_WAIT"], "w").write("ready")
    time.sleep(60)
print("PUSH_STAGE0_REPORT stub red=" + os.environ.get("STUB_STAGE0_RED", "0"))
sys.exit(int(os.environ.get("STUB_STAGE0_EXIT", "0")))
'''


def _kit(root: Path, *, stub: bool) -> Path:
    """A copy of the push script and what it reads from beside it; the stub (or the real stage 0 and gate) goes in scripts/."""
    kit = root / "kit"
    (kit / "scripts").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "git-push-develop.sh", kit / "scripts")
    shutil.copytree(REPO_ROOT / "scripts" / "lib", kit / "scripts" / "lib")
    (kit / "tests" / "e2e" / "lib").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "tests" / "e2e" / "lib" / "commit_scope_audit.sh", kit / "tests" / "e2e" / "lib")
    for name in ("push_check_gate.py", "_push_proof_recipe.py", "stage0_handover.py", "stage0_meta_bg.py", "ledger_mode.py",
                 "_check_review_java.py"):      # the check gate runs after stage 0 and imports these; stage 0 reads a Java walker's class_a tag through the last
        shutil.copy(REPO_ROOT / "scripts" / name, kit / "scripts")
    if stub:
        (kit / "scripts" / "stage0_checks.py").write_text(STUB)
    else:
        shutil.copy(REPO_ROOT / "scripts" / "stage0_checks.py", kit / "scripts")
    return kit


def _arm_remote(work: Path) -> None:
    """The remote branch carries scripts/stage0_checks.py: that arms stage 0 (the content is irrelevant, the kit's copy runs)."""
    (work / "scripts").mkdir(exist_ok=True)
    (work / "scripts" / "stage0_checks.py").write_text("# armed\n")
    _git("add", "scripts/stage0_checks.py", cwd=work)
    _git("commit", "-q", "-m", "arm stage 0", cwd=work)
    _git("push", "-q", "origin", "develop", cwd=work)


def _run(kit: Path, work: Path, fake: tuple[Path, Path], *argv: str, env: dict | None = None, tmpdir: Path | None = None) -> subprocess.CompletedProcess:
    nx_dir, log = fake
    # NX_LOCAL_HEAVY: the detached job runs the stub meta-tests here; without it a laptop's job sends them through lab-remote (test_stage0_meta_remote.py)
    merged = {"NX_PUSH_CHECK_PYTHON": sys.executable, "NX_PUSH_SKIP_SCOPE_AUDIT": "stage 0 test, scope not under test", "NX_LOCAL_HEAVY": "1", **(env or {})}
    child_env = _rec._env(work, nx_dir, log, merged)
    if tmpdir is not None:  # the push script runs the real stage 0 and gate: its TMPDIR goes through the one helper
        child_env = child_env_with_tmpdir(child_env, tmpdir)
    return subprocess.run([str(kit / "scripts" / "git-push-develop.sh"), *argv], cwd=work, env=child_env, capture_output=True, text=True, timeout=120)


@pytest.fixture()
def stubbed(repos, fake_nx, tmp_path: Path) -> tuple[Path, Path, Path, tuple[Path, Path]]:
    """(kit, origin, work, fake nx) with stage 0 armed on the remote branch and a stub as the kit's runner."""
    origin, work = repos
    _arm_remote(work)
    return _kit(tmp_path, stub=True), origin, work, fake_nx


def _ran_stage0(log: Path) -> list[list[str]]:
    return [c for c in _log(log) if c[:1] == ["@stage0"]]


def _order(log: Path) -> list[str]:
    names = []
    for call in _calls(log):
        if call[:1] == ["@stage0"]:
            names.append("stage0")
        elif call[:2] == ["ci", "check-hold"]:
            names.append("hold")
        elif call[:2] == ["tuple", "in"]:
            names.append("lock")
    return names


# ── placement ────────────────────────────────────────────────────────────────

def test_stage_0_runs_before_the_scope_audit(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, sha, env={"NX_PUSH_SKIP_SCOPE_AUDIT": ""})          # no allowlist: the audit refuses
    assert proc.returncode == 7 and "PUSH_REFUSED_SCOPE" in proc.stdout, proc.stdout + proc.stderr
    assert len(_ran_stage0(fake[1])) == 1, "stage 0 ran although the scope audit then refused the push"


def test_stage_0_runs_before_the_develop_red_hold(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, sha, env={"FAKE_NX_GATE_EXIT": "13", "FAKE_NX_GATE_OUT": "PUSH_REFUSED_DEVELOP_RED a red is open"})
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert _order(fake[1]) == ["stage0", "hold"]


def test_stage_0_runs_before_the_lock_and_the_push_lands(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _order(fake[1]) == ["stage0", "hold", "lock"]
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_stage_0_does_not_run_for_a_push_refused_for_a_foreign_commit(stubbed) -> None:
    kit, origin, work, fake = stubbed
    _commit(work, "peers")
    mine = _commit(work, "mine")
    proc = _run(kit, work, fake, mine)
    assert proc.returncode == 2 and "PUSH_REFUSED_FOREIGN" in proc.stdout, proc.stdout + proc.stderr
    assert _ran_stage0(fake[1]) == []


def test_stage_0_is_handed_the_base_the_tip_and_the_checkout(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    ((_, args),) = _ran_stage0(fake[1])
    assert args[args.index("--tip") + 1] == sha and args[args.index("--base") + 1] == "refs/remotes/origin/develop"
    assert Path(args[args.index("--repo") + 1]).resolve() == work.resolve()
    assert "--handover" in args and "--reuse-green" in args and "--enforce" not in args
    assert "--meta-background" in args and "--launch-note" in args, "in the push the meta-tests are deferred (nexus-zzbtl.1)"
    assert "--background-note" not in args


META_STUB = ('import sys\nif sys.argv[1] == "select":\n    print(\'{"always": {}, "selected": {"t.py": "x"}, "known": 9, "changed": ["x"]}\')\n'
             'elif sys.argv[1] == "run":\n    print("meta-tests ran in 1.0s (exit 0)")\n')


def _commit_with_meta_tests(work: Path) -> str:
    """A commit whose tree holds what the launched job needs to judge it: a meta_tests.py that passes and a src/nexus package."""
    (work / "scripts").mkdir(exist_ok=True)
    (work / "scripts" / "meta_tests.py").write_text(META_STUB)
    (work / "src" / "nexus").mkdir(parents=True, exist_ok=True)
    (work / "src" / "nexus" / "__init__.py").write_text("")
    _git("add", "scripts/meta_tests.py", "src/nexus/__init__.py", cwd=work)
    _git("commit", "-q", "-m", "meta-tests stub", cwd=work)
    return _git("rev-parse", "HEAD", cwd=work)


def _meta_files(tmpdir: Path) -> list[Path]:
    return sorted(tmpdir.glob("nx-stage0-*/*.meta.*"))


def test_the_meta_tests_job_starts_after_push_ok_and_its_line_is_in_the_summary(stubbed, tmp_path: Path) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit_with_meta_tests(work)
    tmpd = tmp_path / "tmpd"
    tmpd.mkdir()
    proc = _run(kit, work, fake, sha, env={"STUB_STAGE0_LAUNCH": "1"}, tmpdir=tmpd)
    assert proc.returncode == 0 and f"PUSH_OK n=1 tip={sha}" in proc.stdout, proc.stdout + proc.stderr
    lines = proc.stderr.splitlines()
    line = next(ln for ln in lines if ln.startswith("PUSH_STAGE0_BACKGROUND meta-tests log="))
    assert " verdict=" in line and lines.count(line) == 1
    assert lines.index(line) < next(i for i, ln in enumerate(lines) if ln.startswith("PUSH_WAIT")), "it is in the summary beside the PUSH_WAIT lines"
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha, "and the push had landed"
    verdict = Path(line.split(" verdict=", 1)[1])
    end = time.monotonic() + 60
    while not verdict.exists() and time.monotonic() < end:
        _TICK.wait(0.1)
    assert verdict.exists(), f"the detached meta-tests job wrote no verdict in 60 s: {verdict}"
    body = json.loads(verdict.read_text())
    assert body["result"] == "green" and body["tip"] == sha, "the job judged the pushed tip, from the base the push replaced"
    assert body["base"] == _git("rev-parse", "HEAD~1", cwd=work), "stage 0's base, not the remote ref the push has since moved"


@pytest.mark.parametrize("how", ["enforce", "exit-7", "no-note"])
def test_a_refused_push_the_print_only_step_and_a_stage_0_with_nothing_deferred_start_no_job(stubbed, tmp_path: Path, how: str) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit_with_meta_tests(work)
    tmpd = tmp_path / "tmpd"
    tmpd.mkdir()
    env = {"STUB_STAGE0_LAUNCH": "1"} if how != "no-note" else {}
    if how == "enforce":
        proc = _run(kit, work, fake, "--stage0", "enforce", sha, env={**env, "STUB_STAGE0_EXIT": "1"}, tmpdir=tmpd)
        assert proc.returncode == 16 and "PUSH_REFUSED_STAGE0" in proc.stdout
    elif how == "exit-7":
        proc = _run(kit, work, fake, "--source", "HEAD", "--allowed-paths-from-range", sha, env={**env, "NX_PUSH_SKIP_SCOPE_AUDIT": ""}, tmpdir=tmpd)
        assert proc.returncode == 7, proc.stdout + proc.stderr
    else:
        proc = _run(kit, work, fake, sha, env=env, tmpdir=tmpd)
        assert proc.returncode == 0
    assert "PUSH_STAGE0_BACKGROUND" not in proc.stdout + proc.stderr
    assert [p for p in _meta_files(tmpd) if not p.name.endswith(".json") or ".meta." in p.name] == [], "no log, lock, start note or verdict was made"
    if how != "no-note":
        assert _ran_stage0(fake[1]), "stage 0 did run and wrote its note; it is the launch that waits for PUSH_OK"


# ── a Ctrl-C during stage 0 ──────────────────────────────────────────────────

@pytest.mark.parametrize("mode", [[], ["--stage0", "enforce"]])
def test_a_ctrl_c_during_stage_0_stops_the_push_in_report_mode_too(stubbed, tmp_path: Path, mode: list[str]) -> None:
    """The terminal sends the INT to the whole process group, as here. Stage 0 exits 128 + 2 (130); the script used to read any nonzero exit
    as "stage 0 did not run to a verdict, report mode, the push goes on", and went on to the lock and the push after the user had stopped it."""
    kit, origin, work, fake = stubbed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit(work, "a")
    ready = tmp_path / "stage0-ready"
    nx_dir, log = fake
    env = _rec._env(work, nx_dir, log, {"NX_PUSH_CHECK_PYTHON": sys.executable, "NX_PUSH_SKIP_SCOPE_AUDIT": "stage 0 test", "STUB_STAGE0_WAIT": str(ready)})
    proc = subprocess.Popen([str(kit / "scripts" / "git-push-develop.sh"), *mode, sha], cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True)
    try:
        end = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < end and proc.poll() is None:
            _TICK.wait(0.05)
        assert ready.exists(), "stage 0 never started"
        signal_group(proc, signal.SIGINT)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            kill_group(proc)
            proc.wait()
    assert proc.returncode == 130, out + err
    assert "PUSH_ABORTED_STAGE0" in err and "PUSH_OK" not in out and "PUSH_REFUSED" not in out
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before, "nothing was pushed"
    assert _order(log) == ["stage0"], "no hold check and no lock after the stop"


# ── report mode and enforce mode ─────────────────────────────────────────────

def test_a_report_with_reds_does_not_stop_the_push(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, sha, env={"STUB_STAGE0_RED": "3"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_STAGE0_REPORT stub red=3" in proc.stderr and "PUSH_OK" in proc.stdout
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_enforce_refuses_a_red_with_exit_16_and_pushes_nothing(stubbed) -> None:
    kit, origin, work, fake = stubbed
    before = _git("rev-parse", "refs/heads/develop", cwd=origin)
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, "--stage0", "enforce", sha, env={"STUB_STAGE0_RED": "1", "STUB_STAGE0_EXIT": "1"})
    assert proc.returncode == 16 and "PUSH_REFUSED_STAGE0" in proc.stdout, proc.stdout + proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == before
    assert _order(fake[1]) == ["stage0"], "no hold check and no lock after a refusal"
    assert "--enforce" in _ran_stage0(fake[1])[0][1]


def test_enforce_with_no_red_pushes(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, "--stage0", "enforce", sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _git("rev-parse", "refs/heads/develop", cwd=origin) == sha


def test_a_stage_0_that_crashes_is_a_note_in_report_mode_and_a_refusal_in_enforce_mode(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    report = _run(kit, work, fake, sha, env={"STUB_STAGE0_EXIT": "2"})
    assert report.returncode == 0 and "PUSH_STAGE0_UNCHECKED" in report.stderr, report.stdout + report.stderr
    sha2 = _commit(work, "b")
    enforce = _run(kit, work, fake, "--stage0", "enforce", sha2, env={"STUB_STAGE0_EXIT": "2"})
    assert enforce.returncode == 16 and "PUSH_REFUSED_STAGE0" in enforce.stdout, enforce.stdout + enforce.stderr


# ── arming, skipping, flags ──────────────────────────────────────────────────

def test_a_remote_branch_without_the_script_leaves_stage_0_unarmed(repos, fake_nx, tmp_path: Path) -> None:
    origin, work = repos
    kit = _kit(tmp_path, stub=True)
    sha = _commit(work, "a")
    proc = _run(kit, work, fake_nx, sha)
    assert proc.returncode == 0 and "PUSH_STAGE0_SKIPPED" in proc.stderr and "not armed" in proc.stderr, proc.stdout + proc.stderr
    assert _ran_stage0(fake_nx[1]) == []


def test_skip_stage0_skips_it_on_the_record(stubbed) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, "--skip-stage0", "the runner is being replaced", sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _ran_stage0(fake[1]) == [] and "PUSH_STAGE0_SKIPPED reason=the runner is being replaced" in proc.stderr
    (record,) = [c for c in _calls(fake[1]) if c[:2] == ["ci", "record-push"]]
    assert _rec._opt(record, "--skip") == ["stage0=the runner is being replaced"]


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_a_blank_skip_reason_is_a_usage_refusal_before_the_push_not_a_failed_record_after_it(stubbed, blank: str) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    before = _git("rev-parse", "develop", cwd=origin)
    proc = _run(kit, work, fake, "--skip-stage0", blank, sha)
    assert proc.returncode == 64 and "PUSH_REFUSED_USAGE" in proc.stdout and "--skip-stage0" in proc.stdout, proc.stdout + proc.stderr
    assert _git("rev-parse", "develop", cwd=origin) == before, "nothing was pushed"


@pytest.mark.parametrize("bad", ["loud", "Enforce", "1"])
def test_a_bad_stage0_mode_is_a_usage_refusal_before_anything_is_fetched(stubbed, bad: str) -> None:
    kit, origin, work, fake = stubbed
    sha = _commit(work, "a")
    proc = _run(kit, work, fake, "--stage0", bad, sha)
    assert proc.returncode == 64 and "PUSH_REFUSED_USAGE" in proc.stdout, proc.stdout + proc.stderr


def test_stage_0_leaves_no_worktree_or_temp_directory_behind(stubbed, tmp_path: Path) -> None:
    kit, origin, work, fake = stubbed
    tmp = tmp_path / "s0-tmp"
    tmp.mkdir()
    sha = _commit(work, "a")
    before = _git("worktree", "list", "--porcelain", cwd=work)
    proc = _run(kit, work, fake, sha, tmpdir=tmp)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _git("worktree", "list", "--porcelain", cwd=work) == before
    assert [p.name for p in tmp.iterdir() if p.name.startswith("push-check-gate")] == []


# ── the real stage 0 and the real gate, one push ─────────────────────────────

def test_one_push_runs_a_light_leg_once_not_in_stage_0_and_again_in_the_gate(armed, fake_nx, tmp_path: Path) -> None:
    origin, work = armed
    (work / "scripts" / "stage0_checks.py").write_text("# armed\n")
    _git("add", "scripts/stage0_checks.py", cwd=work)
    _git("commit", "-q", "-m", "arm stage 0", cwd=work)
    _git("push", "-q", "origin", "develop", cwd=work)
    sha = _commit(work, "note")
    kit = _kit(tmp_path, stub=False)
    nx_dir, log = fake_nx
    tmp = tmp_path / "e2e-tmp"
    tmp.mkdir()
    proc = _run(kit, work, fake_nx, sha, env={"PATH": _chk._path_with_uvx(work, nx_dir)}, tmpdir=tmp)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stderr.count("PUSH_STAGE0_REPORT ") == 1 and "PUSH_STAGE0_REPORT_END" in proc.stderr
    passed = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CHECKS_PASSED")]
    assert len(passed) == 1
    for leg in ("file-size", "changelog", "context-budget"):
        assert f"{leg}(stage0)" in passed[0], f"{leg} ran in stage 0 and the gate must not run it again: {passed[0]}"
    assert "changelog-coverage(" in passed[0] and "changelog-coverage(stage0)" not in passed[0], "coverage is the gate's own leg"
    tree = _git("rev-parse", f"{sha}^{{tree}}", cwd=work)
    handover_dir = tmp / f"nx-stage0-{os.getuid()}"
    assert json.loads((handover_dir / f"{tree}.json").read_text())["tree"] == tree, "stage 0 left its hand-over file"
    assert stat.S_IMODE(handover_dir.stat().st_mode) == 0o700, "the hand-over directory is private"
