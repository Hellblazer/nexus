# SPDX-License-Identifier: AGPL-3.0-or-later
"""The detached class-A report job (nexus-zzbtl): ``scripts/class_a_bg.py`` after PUSH_OK, with ``stage0_meta_bg``'s lifetime handling.

Real git repositories, the real reporter, pytest and job process (launched detached, as the push script launches it); only ``nx`` is a stand-in
that logs its argv, answers ``identity show`` and takes ``tuple out`` (the mailbox send), and ``git`` and ``lab-remote`` are wrapped where a test
needs a phase to hang or a route to be taken. Through ``scripts/git-push-develop.sh``: a refused push and the print-only step start no job, PUSH_OK
starts one with the tip's sha, and a launch that fails or hangs leaves the push's exit 0, one note and the lock released.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import class_a_bg as cb
import push_check_gate as gate
import stage0_handover as handover
import stage0_meta_bg as meta
from tests._settle import settle
from tests._tmp_root import child_env_with_tmpdir

REPO_ROOT = Path(__file__).resolve().parents[2]
_GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]
REAL_GIT = shutil.which("git") or "/usr/bin/git"


def _load(name: str, file: str):  # noqa: ANN202 -- a module object
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(file))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_h = _load("_git_push_develop_checks_helpers", "test_git_push_develop_sh_checks.py")
_s0 = _load("_git_push_develop_stage0_helpers", "test_git_push_develop_sh_stage0.py")
repos, fake_nx, armed = _h.repos, _h.fake_nx, _h.armed
_commit_paths, _push = _h._commit_paths, _h._push

REPRODUCE = "reproduce: NX_TEST_T2_SUBSTRATE=none uv run python scripts/class_a_report.py"
ONE_ITEM = 'raise AssertionError("1 offender\\nCLASS_A_ITEM mod_a.py:1\\tpatches os")'
TWO_ITEMS = 'raise AssertionError("2 offenders\\nCLASS_A_ITEM mod_a.py:1\\tpatches os\\nCLASS_A_ITEM tests/test_probe_a.py:2\\tpatches os")'
THREE_ITEMS = 'raise AssertionError("2 offenders\\nCLASS_A_ITEM mod_a.py:1\\tpatches os\\nCLASS_A_ITEM mod_c.py:5\\tpatches os")'


def _probe(body: str, note: str = "") -> str:
    return textwrap.dedent(f'''\
        import pytest
        {note}
        pytestmark = [pytest.mark.lint, pytest.mark.class_a]


        def test_offenders():
            {body}
        ''')


PROBE_FAILS = _probe(TWO_ITEMS)
PROBE_CLEAN = _probe("assert True")
SLEEPS = _probe("import time; time.sleep(60)")
CI = ("jobs:\n  test-class-a-report:\n    steps:\n      - run: |\n          uv run python scripts/class_a_report.py \\\n"
      "            --require tests/test_probe_a=1 \\\n            --min-tests 1 \\\n            -- uv run pytest -m class_a -q -p no:cacheprovider\n")
PYPROJECT = '[project]\nname = "x"\nversion = "0"\ndependencies = ["pytest"]\n'
#: A nx stand-in: logs its argv; `identity show` answers like the real command; `tuple out` succeeds.
STUB_NX = '#!/usr/bin/env python3\nimport json, os, sys\nos.getcwd()\nopen(os.environ["STUB_NX_LOG"], "a").write(json.dumps(sys.argv[1:]) + "\\n")\n' \
          'if sys.argv[1:3] == ["identity", "show"]:\n    print("i7 tamsin (seat)")\nsys.exit(int(os.environ.get("STUB_NX_TUPLE_EXIT", "0")) if sys.argv[1:3] == ["tuple", "out"] else 0)\n'


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *_GIT_ID, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _commit_all(repo: Path, message: str) -> tuple[str, str]:
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", message, cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo), _git("rev-parse", "HEAD^{tree}", cwd=repo)


def _job_repo(tmp_path: Path, tip_files: dict[str, str], *, pyproject: str = PYPROJECT, reporter: bool = True) -> tuple[Path, str, str, str]:
    """(repo, base sha, tip sha, tip tree): a base commit that holds the reporter, ci.yml and a pyproject, and a tip that adds *tip_files*."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", "--initial-branch=develop", cwd=repo)
    base_files = {"README.md": "base\n", "pyproject.toml": pyproject, ".github/workflows/ci.yml": CI, ".gitignore": ".pytest_cache/\n"}
    if reporter:
        base_files["scripts/class_a_report.py"] = (REPO_ROOT / "scripts" / "class_a_report.py").read_text(encoding="utf-8")
    _write(repo, base_files)
    base, _ = _commit_all(repo, "base")
    _write(repo, tip_files)
    tip, tree = _commit_all(repo, "tip")
    return repo, base, tip, tree


@pytest.fixture()
def nx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path]:
    """The nx stand-in, a TMPDIR of the test's own (so a job's temp directory is this test's and no concurrent real job can touch it), and the
    opt-out of the lab-remote route, which a laptop would take."""
    log = tmp_path / "nx.log"
    stub = tmp_path / "bin" / "nx"
    stub.parent.mkdir()
    stub.write_text(STUB_NX)
    stub.chmod(0o755)
    job_tmp = tmp_path / "tmp"
    job_tmp.mkdir()
    real_env = gate._env
    monkeypatch.setattr(gate, "_env", lambda: child_env_with_tmpdir(real_env(), job_tmp))      # every child the launcher starts gets this TMPDIR, through the helper
    monkeypatch.setattr(cb, "tmp_root", lambda: job_tmp)                                          # and the launcher's own reap looks there
    monkeypatch.setenv("STUB_NX_LOG", str(log))
    monkeypatch.setenv("NX_LOCAL_HEAVY", "1")
    return str(stub), log


def _private(tmp_path: Path) -> Path:
    directory = tmp_path / "nx-stage0"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    return directory


def _mail(log: Path) -> list[list[str]]:
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [c for c in calls if c[:2] == ["tuple", "out"]]


def _body(call: list[str]) -> str:
    return call[call.index("--body") + 1]


def _log_tail(files: meta.Files) -> str:
    return files.log.read_text()[-3000:] if files.log.exists() else "(no log)"


def _wait(files: meta.Files, limit: float = 240) -> dict:
    """The job's verdict, as soon as it is written; a hang fails with the log's tail. The deadline only bounds a hang, so it is generous under load."""
    settle(lambda: "" if files.verdict.exists() else f"no verdict yet; the log ends:\n{_log_tail(files)}", limit, interval=0.25, what="the class-A job")
    return json.loads(files.verdict.read_text())


def _wait_path(path: Path, what: str, limit: float = 120) -> None:
    settle(lambda: "" if path.exists() else f"{path} is not there", limit, interval=0.05, what=what)


def _wait_gone(pid: int, what: str, limit: float = 30) -> None:
    settle(lambda: f"pid {pid} is still alive" if _alive(pid) else "", limit, interval=0.1, what=what)


def _launch(repo: Path, base: str, tip: str, tree: str, directory: Path, nx_path: str, to: str = "i7") -> meta.Started:
    started = cb.launch(repo, sys.executable, base, tip, tree, directory, nx_path, to)
    assert started.line.startswith(cb.LINE), started.line
    return started


def _run_job(tmp_path: Path, nx_path: str, tip_files: dict[str, str], to: str = "i7", *, stub: Path | None = None,
             **kw) -> tuple[dict, meta.Files, Path, str]:
    """One detached job over a fresh repository; *stub* is the ``lab-remote`` stub its route must name, when the test put one on PATH."""
    repo, base, tip, tree = _job_repo(tmp_path, tip_files, **kw)
    started = _launch(repo, base, tip, tree, _private(tmp_path), nx_path, to)
    assert started.pid, started.line
    verdict = _wait(started.files)
    _stays_on_this_box(started.files.log.read_text(), tmp_path, stub=stub)
    return verdict, started.files, repo, tip


_ROUTE = re.compile(r"^# route: (\w+)(?: \((.*?)\))?;", re.M)


def _stays_on_this_box(log: str, root: Path, *, stub: Path | None = None) -> None:
    """No job of these tests reaches a lab host: each route the job log names is local, missing, or remote through a stub under the test's own
    *root*. A ``lab-remote`` found anywhere else on PATH is the real one, which would copy the tree to chas, qwent or hellmini. With *stub*, the log
    must name that stub's route, so a route line this check cannot read fails here rather than passing unread."""
    routes = _ROUTE.findall(log)
    assert routes or "# route:" not in log, f"a route line this check cannot read:\n{log[-3000:]}"
    for route, found in routes:
        assert route != "remote" or Path(found).resolve().is_relative_to(root.resolve()), f"a job took a lab-remote outside {root}: {found}"
    if stub is not None:
        assert ("remote", str(stub)) in routes, f"the job did not name its route through {stub}: {routes}\n{log[-3000:]}"


def _worktrees(repo: Path) -> list[str]:
    return [ln for ln in _git("worktree", "list", "--porcelain", cwd=repo).splitlines() if ln.startswith("worktree ")]


def _clean(repo: Path) -> None:
    assert _worktrees(repo) == [f"worktree {repo.resolve()}"], "the job's worktree entry was left"
    assert not list(cb.tmp_root().glob("class-a-job.*")), "the job's temp directory was left"


def _wrap_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rules: str) -> Path:
    """A `git` ahead of the real one on the job's PATH: *rules* is shell run first with the arguments in "$@" (it may sleep); then the real git."""
    wrapper = tmp_path / "gitbin" / "git"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/sh\n{rules}\nexec {REAL_GIT} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("PATH", f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}")
    return wrapper


def _alive(pid: int) -> bool:
    """Whether *pid* still runs. A job this test process launched is its child: a killed one is a zombie until it is waited for, so reap it first."""
    try:
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ── the outcomes ────────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_findings_are_mailed_marked_by_the_path_in_the_agreed_kind_and_the_worktree_is_removed(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    verdict, _files, repo, tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS})
    assert verdict["result"] == "findings" and verdict["items"] == 2 and verdict["tip"] == tip and verdict["mail"] == "mailed", verdict
    (mail,) = _mail(log)
    assert mail[2] == "mailbox/i7" and mail[mail.index("--key") + 1] == "to=i7" and "from=i7" in mail and "address_kind=identity" in mail
    assert "kind=class-a-report" in mail and "kind=reply" not in mail
    body = _body(mail)
    assert body.splitlines()[0] == "This is the push job's machine-generated class-A report (scripts/class_a_bg.py); nothing was refused."
    assert f"class-a report for {tip[:12]}: 2 class-A item(s), 1 in a file you changed" in body and "The mark is path-based" in body
    assert "CLASS_A_ITEM test_probe_a tests/test_probe_a.py:2\tpatches os  [in a file you changed]" in body
    assert "CLASS_A_ITEM test_probe_a mod_a.py:1\tpatches os  [in a file you did not change]" in body
    assert "PUSH_CHECK_CLASS_A items=2 changed=1 files=1" in body and "reproduce: NX_TEST_T2_SUBSTRATE=none" in body
    _clean(repo)


PROBE_NAMES_THE_FILE = textwrap.dedent('''\
    import pathlib

    import pytest

    pytestmark = [pytest.mark.lint, pytest.mark.class_a]


    def test_offenders():
        text = (pathlib.Path("docs") / "notes.md").read_text()
        assert "BAD" not in text, "offenders:\\n  docs/notes.md:1 (a bad line)"
    ''')


def test_an_item_that_is_a_test_s_own_node_id_is_marked_by_the_changed_path_its_failure_text_names(tmp_path: Path, nx) -> None:
    """The scanner test is a file the push did not change; the offender it lists is one the push did."""
    nx_path, log = nx
    repo, _base, _tip, _tree = _job_repo(tmp_path, {"README2.md": "x\n"})
    _write(repo, {"tests/test_probe_a.py": PROBE_NAMES_THE_FILE, "docs/notes.md": "fine\n"})
    base2, _ = _commit_all(repo, "the scanner and a clean notes file")
    _write(repo, {"docs/notes.md": "BAD\n"})
    tip2, tree2 = _commit_all(repo, "the offence")
    started = _launch(repo, base2, tip2, tree2, _private(tmp_path), nx_path)
    verdict = _wait(started.files)
    assert verdict["result"] == "findings" and verdict["items"] == 1, verdict
    body = _body(_mail(log)[0])
    assert "CLASS_A_ITEM test_probe_a tests/test_probe_a.py::test_offenders  [in a file you changed]" in body, body
    assert "[in a file you did not change]" not in body
    assert "changed=1" in body


def test_items_in_files_you_did_not_change_are_repeated_only_when_that_set_changed(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    directory = _private(tmp_path)
    repo, base, tip1, tree1 = _job_repo(tmp_path, {"tests/test_probe_a.py": _probe(ONE_ITEM)})
    first = _launch(repo, base, tip1, tree1, directory, nx_path)
    assert _wait(first.files)["mail"] == "mailed"
    assert "CLASS_A_ITEM test_probe_a mod_a.py:1\tpatches os  [in a file you did not change]" in _body(_mail(log)[0]), "the first report has them in full"
    # The same offender, a changed test file that reaches the same item: nothing is new, so nothing is mailed.
    _write(repo, {"tests/test_probe_a.py": _probe(ONE_ITEM, "# touched")})
    tip2, tree2 = _commit_all(repo, "touch the probe")
    second = _launch(repo, tip1, tip2, tree2, directory, nx_path)
    verdict2 = _wait(second.files)
    assert verdict2["result"] == "findings" and verdict2["mail"].startswith("nothing to mail (1 item(s) in files you did not change, the same as the last report")
    assert len(_mail(log)) == 1
    # A new offender elsewhere: the set changed, so the others are in full again.
    _write(repo, {"tests/test_probe_a.py": _probe(THREE_ITEMS)})
    tip3, tree3 = _commit_all(repo, "a new offender")
    third = _launch(repo, tip2, tip3, tree3, directory, nx_path)
    assert _wait(third.files)["mail"] == "mailed"
    body = _body(_mail(log)[1])
    assert "2 item(s) in files you did not change (new since the last report to you)" in body and "mod_c.py:5" in body


def test_a_clean_result_and_a_range_that_reaches_nothing_mail_nothing(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    verdict, _files, repo, _tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_CLEAN})
    assert verdict["result"] == "clean" and verdict["items"] == 0 and _mail(log) == [], verdict
    _clean(repo)
    other = tmp_path / "second"
    other.mkdir()
    verdict, *_ = _run_job(other, nx_path, {"docs/notes.md": "words\n"})
    assert verdict["result"] == "clean" and verdict["detail"] == "class-a: nothing reached" and _mail(log) == [], verdict


def _held_start_lab_remote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ready: Path) -> Path:
    """A ``lab-remote`` stub on PATH that runs the real reporter here, in its own process group, and holds its start line back until *ready* exists (or
    the reporter ends), so the job counts the time before that as queued. Takes the remote route: no NX_LOCAL_HEAVY, no lab-run."""
    stub = tmp_path / "labbin" / "lab-remote"
    stub.parent.mkdir()
    stub.write_text(textwrap.dedent(f'''\
        #!{sys.executable}
        import os, subprocess, sys, time
        argv = sys.argv[1:]
        cmd, run, j = argv[argv.index("--") + 1:], [], 0
        while j < len(cmd):
            if cmd[j:j + 3] == ["uv", "run", "python"]:
                run.append(sys.executable)
                j += 3
            else:
                run.append(cmd[j])
                j += 1
        print(f"lab-remote: stub lab-s in {{os.getcwd()}}: {{' '.join(run)}}", flush=True)
        reporter = subprocess.Popen(run, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        first = reporter.stdout.readline()
        while not os.path.exists({str(ready)!r}) and reporter.poll() is None:
            time.sleep(0.1)
        sys.stdout.buffer.write(first)
        print(HELD_MARK, flush=True)
        for line in reporter.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.flush()
        sys.exit(reporter.wait())
        ''').replace("HELD_MARK", repr(HELD_START_MARK)))
    stub.chmod(0o755)
    clean_path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if d and not (Path(d) / "lab-run").exists() and not (Path(d) / "lab-remote").exists())
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{clean_path}")
    monkeypatch.delenv("NX_LOCAL_HEAVY")
    return stub


#: What the held-start stub prints when it lets the start line through: the run's output from then on, so a timeout mail's output tail holds it.
HELD_START_MARK = "lab-remote stub: test_slow is running"


def test_a_job_past_its_bound_kills_its_process_group_and_mails_a_note_with_the_output_tail(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    pidfile = tmp_path / "grandchild.pid"
    slow = textwrap.dedent(f'''\
        import os, subprocess, sys, time
        import pytest

        pytestmark = [pytest.mark.lint, pytest.mark.class_a]


        def test_slow():
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
            open({str(pidfile)!r}, "w").write(str(child.pid))
            print("waiting in a stuck call", flush=True)
            time.sleep(600)
        ''')
    # On a loaded CI shard the reporter and the inner pytest took longer to reach test_slow than a fixed bound allowed (20 s on develop 5afd8d4cba,
    # shard 4/6; 60 s was next). The remote route does not count the time before the start line, so the stub holds that line back until test_slow has
    # started its grandchild: the bound then covers the checkout and the selection only, whatever the time the reporter takes to get there.
    stub = _held_start_lab_remote(tmp_path, monkeypatch, pidfile)
    monkeypatch.setenv("NX_CLASS_A_TIMEOUT_S", "30")
    monkeypatch.setenv("NX_CLASS_A_QUEUE_WAIT_S", "150")
    started = time.monotonic()
    verdict, _files, repo, tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": slow}, stub=stub)
    assert verdict["result"] == "timeout" and verdict["mail"] == "mailed", verdict
    assert time.monotonic() - started < 230, "the bound did not hold"
    (mail,) = _mail(log)
    assert f"class-a report for {tip[:12]} did not finish (timeout)" in _body(mail) and "30s bound" in _body(mail)
    assert "Its last output:" in _body(mail) and HELD_START_MARK in _body(mail), f"the mail has no output tail:\n{_body(mail)}"
    assert pidfile.exists(), f"the bound fired before the inner test started, so there is no grandchild to check:\n{_body(mail)}"
    pid = int(pidfile.read_text())
    _wait_gone(pid, "the test's own grandchild, which went with the process group")
    _clean(repo)


def test_a_local_reporter_past_its_bound_is_killed_with_its_group_without_being_asked_to_stop(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    """The local route's reporter timeout: a reporter that hangs on purpose (no race with the runner) is killed with its process group, at once,
    with no TERM first (that is lab-remote's, which closes its ssh)."""
    nx_path, log = nx
    pidfile, termed = tmp_path / "grandchild.pid", tmp_path / "termed"
    hang = textwrap.dedent(f'''\
        import pathlib, signal, subprocess, sys, time
        signal.signal(signal.SIGTERM, lambda *_: pathlib.Path({str(termed)!r}).write_text("asked"))
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        pathlib.Path({str(pidfile)!r}).write_text(str(child.pid))
        print("waiting in a stuck call", flush=True)
        time.sleep(600)
        ''')
    monkeypatch.setenv("NX_CLASS_A_TIMEOUT_S", "60")
    monkeypatch.setenv("NX_STAGE0_META_STOP_S", "1")
    started = time.monotonic()
    verdict, _files, repo, tip = _run_job(tmp_path, nx_path, {"scripts/class_a_report.py": hang, "tests/test_probe_a.py": PROBE_CLEAN})
    assert verdict["result"] == "timeout" and verdict["mail"] == "mailed", verdict
    assert time.monotonic() - started < 150, "the bound did not hold"
    (mail,) = _mail(log)
    body = _body(mail)
    assert f"class-a report for {tip[:12]} did not finish (timeout)" in body, body
    assert "the reporter ran past the job's 60s bound" in body and "waiting in a stuck call" in body, body
    _wait_gone(int(pidfile.read_text()), "the reporter's child, which goes with the process group")
    assert not termed.exists(), "the local route asked the reporter to stop before it killed it"
    _clean(repo)


def test_a_selection_past_the_bound_is_a_mailed_timeout_and_the_worktree_goes(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    _wrap_git(tmp_path, monkeypatch, 'case " $* " in *" check-ignore "*) sleep 20;; esac')       # `reached` asks git whether .pytest_cache is ignored
    monkeypatch.setenv("NX_CLASS_A_TIMEOUT_S", "4")
    verdict, _files, repo, tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS})
    assert verdict["result"] == "timeout" and "the selection ran past 4s" in verdict["detail"] and verdict["mail"] == "mailed", verdict
    body = _body(_mail(log)[0])
    assert f"class-a report for {tip[:12]} did not finish (timeout)" in body
    assert "is not owed" in body and REPRODUCE in body and "select_affected_tests.py --full-closure --base" in body, body
    _clean(repo)


def test_a_hang_before_the_selection_still_ends_within_the_bound_plus_the_margin(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    pidfile = tmp_path / "hung-git.pid"
    _wrap_git(tmp_path, monkeypatch, f'case " $* " in *" diff "*) echo $$ > {pidfile}; exec sleep 300;; esac')    # outbound_paths never returns
    for name, value in (("NX_CLASS_A_TIMEOUT_S", "3"), ("NX_CLASS_A_MARGIN_S", "2"), ("NX_CLASS_A_QUEUE_S", "1"), ("NX_CLASS_A_QUEUE_WAIT_S", "1")):
        monkeypatch.setenv(name, value)
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": PROBE_FAILS})
    started_at = time.monotonic()
    started = _launch(repo, base, tip, tree, _private(tmp_path), nx_path)
    verdict = _wait(started.files, 60)
    assert time.monotonic() - started_at < 40, "the watchdog did not end the job"
    assert verdict["result"] == "timeout" and "'outbound paths'" in verdict["detail"] and "killed its own process group" in verdict["detail"], verdict
    (mail,) = _mail(log)
    assert "did not finish (timeout)" in _body(mail) and verdict["mail"] == "mailed"
    assert "is not owed" in _body(mail) and REPRODUCE in _body(mail), _body(mail)
    _wait_gone(started.pid, "the job")
    _wait_gone(int(pidfile.read_text()), "the hung git")
    assert not meta._held(started.files.lock)


def test_a_crash_is_a_mailed_note_and_the_worktree_goes(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    verdict, _files, repo, tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS},
                                          pyproject=PYPROJECT.replace('"pytest"', '"no-such-package-nexus-zzbtl"'))
    assert verdict["result"] == "error" and "could not run" in verdict["detail"], verdict
    (mail,) = _mail(log)
    assert f"class-a report for {tip[:12]} did not finish (error)" in _body(mail)
    assert "owed to the next class-A job" in _body(mail) and REPRODUCE in _body(mail), _body(mail)
    assert [e["tip"] for e in cb.read_owed(_private(tmp_path), repo)] == [tip]
    _clean(repo)


def test_a_tip_without_the_reporter_is_a_mailed_note(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    verdict, _files, repo, tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS}, reporter=False)
    assert verdict["result"] == "error" and "scripts/class_a_report.py" in verdict["detail"] and len(_mail(log)) == 1
    assert "owed to the next class-A job" in _body(_mail(log)[0]) and REPRODUCE in _body(_mail(log)[0])
    assert [e["tip"] for e in cb.read_owed(_private(tmp_path), repo)] == [tip]


def test_a_pusher_with_no_identity_gets_no_mail_and_the_verdict_says_why_and_the_next_stage_0_announces_it(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    verdict, files, _repo, _tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS}, to="")
    assert verdict["result"] == "findings" and verdict["mail"].startswith("not mailed: no identity") and _mail(log) == [], verdict
    line = meta.last_class_a_unmailed_line(files.verdict.parent)
    assert line and line.startswith("PUSH_CLASS_A_UNMAILED result=findings") and "not mailed: no identity" in line and str(files.log) in line, line


def test_a_mail_that_fails_is_in_the_verdict_and_never_in_the_exit(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    monkeypatch.setenv("STUB_NX_TUPLE_EXIT", "3")
    verdict, files, *_ = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS})
    assert verdict["result"] == "findings" and verdict["mail"].startswith("not mailed: nx tuple out exited 3")
    assert "PUSH_CLASS_A_UNMAILED" in (meta.last_class_a_unmailed_line(files.verdict.parent) or "")


def test_the_stage_0_advisory_names_the_newest_unmailed_class_a_verdict_only(tmp_path: Path) -> None:
    directory = _private(tmp_path)
    assert meta.last_class_a_unmailed_line(directory) is None
    old, new = directory / ("a" * 40 + "." + "b" * 12 + ".class-a.verdict.json"), directory / ("c" * 40 + "." + "d" * 12 + ".class-a.verdict.json")
    handover.write_private_json(old, {"result": "findings", "tree": "a" * 40, "mail": "not mailed: no identity", "log": "/x/old.log"})
    os.utime(old, (time.time() - 600, time.time() - 600))
    assert "tree=aaaaaaaaaaaa" in meta.last_class_a_unmailed_line(directory)
    handover.write_private_json(new, {"result": "clean", "tree": "c" * 40, "mail": "nothing to mail"})
    assert meta.last_class_a_unmailed_line(directory) is None, "a newer verdict that needed no mail supersedes the older unmailed one"
    handover.write_private_json(new, {"result": "findings", "tree": "c" * 40, "mail": "mailed"})
    assert meta.last_class_a_unmailed_line(directory) is None


# ── single flight, the route and the lifetime handling ────────────────────────────────────────────────────────────────────

def test_one_job_runs_at_a_time_and_a_superseded_push_is_not_dropped_its_range_and_its_identity_go_to_the_job_that_runs(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    directory = _private(tmp_path)
    gate = tmp_path / "release-a"                                        # A's reporter waits here until the test has launched B and C: no sleeps decide the order
    slow = _probe(f"import pathlib, time; g = pathlib.Path({str(gate)!r}); [time.sleep(0.1) for _ in range(5400) if not g.exists()]")
    repo, base, tip_a, tree_a = _job_repo(tmp_path, {"tests/test_probe_a.py": slow})
    a = _launch(repo, base, tip_a, tree_a, directory, nx_path, "i7")
    _wait_log(a.files, "$ ", 240)                                         # A's reporter is running
    _write(repo, {"tests/test_probe_b.py": _probe(ONE_ITEM.replace("mod_a.py:1", "tests/test_probe_b.py:1"))})   # B changes a file with an offender
    tip_b, tree_b = _commit_all(repo, "b")
    b = _launch(repo, tip_a, tip_b, tree_b, directory, nx_path, "i8")
    _write(repo, {"docs/notes.md": "words\n"})                      # C changes a file that reaches no class_a test of its own
    tip_c, tree_c = _commit_all(repo, "c")
    c = _launch(repo, tip_b, tip_c, tree_c, directory, nx_path, "i9")
    vb = _wait(b.files, 420)                                             # B leaves the queue as superseded while A still holds the flight lock (A waits up to 540 s)
    assert not a.files.verdict.exists() and not c.files.verdict.exists()
    gate.write_text("go")
    va, vc = _wait(a.files, 420), _wait(c.files, 420)
    assert vb["result"] == "superseded" and "newer tip" in vb["detail"] and "NOT recorded" not in vb["detail"], vb
    assert va["result"] == "clean" and vc["result"] == "findings", (va, vc)
    assert vb["finished_at"] <= va["finished_at"] <= vc["finished_at"], "C waited for A; B never ran"
    (note, *to_b) = [m for m in _mail(log) if m[2] == "mailbox/i8"]
    assert "did not finish (superseded)" in _body(note) and "owed to the next class-A job" in _body(note) and REPRODUCE in _body(note)
    assert len(to_b) == 1, "B's offender, in a file B changed, reaches B's identity although B never ran"
    assert f"your push {tip_b[:12]}" in _body(to_b[0]) and f"superseded by the newer push {tip_c[:12]}" in _body(to_b[0])
    assert "CLASS_A_ITEM test_probe_b tests/test_probe_b.py:1\tpatches os  [in a file you changed]" in _body(to_b[0])
    assert any(m[2] == "mailbox/i9" for m in _mail(log)) and not any(m[2] == "mailbox/i7" for m in _mail(log))
    assert any(row.startswith("i8: mailed") for row in vc.get("owed_mail", [])), vc
    assert cb.read_owed(directory, repo) == [], "the owed range was dropped once a scan completed"
    _clean(repo)


def test_a_newer_launch_supersedes_by_the_launch_time_not_by_when_the_job_process_started(tmp_path: Path) -> None:
    """A job that gets going late on a loaded host (nice, a busy lab box) must still see a launch that came after its own."""
    directory = _private(tmp_path)
    repo, older, newer, _tree = _job_repo(tmp_path, {"tests/test_probe_a.py": PROBE_CLEAN})
    handover.write_private_json(cb.latest_path(directory, repo), {"tip": newer, "at": 1000.0})
    assert cb._superseded(directory, repo, older, 999.0), "launched before the newest note: superseded, however late its process started"
    assert not cb._superseded(directory, repo, older, 1001.0), "launched after the newest note was written: an older note never supersedes it"
    assert not cb._superseded(directory, repo, newer, 0.0), "the newest launch is never superseded by itself"
    handover.write_private_json(cb.latest_path(directory, repo), {"tip": older, "at": 1000.0})
    assert not cb._superseded(directory, repo, newer, 999.0), "a note naming an older tip supersedes nothing"


def test_a_launch_that_started_no_job_supersedes_nothing(tmp_path: Path, nx) -> None:
    nx_path, _log = nx
    directory = _private(tmp_path)
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": PROBE_CLEAN})
    first = _launch(repo, base, tip, tree, directory, nx_path)
    assert _wait(first.files)["result"] == "clean"
    before = cb.latest_path(directory, repo).read_text()
    again = _launch(repo, base, tip, tree, directory, nx_path)          # ended clean: nothing is started
    assert again.pid is None and cb.latest_path(directory, repo).read_text() == before, "latest.json is written only when a job started"


def test_on_a_laptop_the_reporter_goes_through_lab_remote_like_the_meta_tests_job_and_without_one_nothing_is_run(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    monkeypatch.delenv("NX_LOCAL_HEAVY")
    stub = tmp_path / "labbin" / "lab-remote"
    stub.parent.mkdir()
    stub.write_text(textwrap.dedent(f'''\
        #!{sys.executable}
        import json, os, sys
        argv = sys.argv[1:]
        open({str(tmp_path / "lab.log")!r}, "a").write(json.dumps(argv) + "\\n")
        cmd, out, j = argv[argv.index("--") + 1:], [], 0
        while j < len(cmd):
            if cmd[j:j + 3] == ["uv", "run", "python"]:
                out.append(sys.executable)
                j += 3
            else:
                out.append(cmd[j])
                j += 1
        print(f"lab-remote: stub lab-s in {{os.getcwd()}}: {{' '.join(out)}}", flush=True)
        os.execvp(out[0], out)
        '''))
    stub.chmod(0o755)
    clean_path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep) if d and not (Path(d) / "lab-run").exists() and not (Path(d) / "lab-remote").exists())
    monkeypatch.setenv("PATH", f"{stub.parent}{os.pathsep}{clean_path}")
    verdict, files, repo, _tip = _run_job(tmp_path, nx_path, {"tests/test_probe_a.py": PROBE_FAILS}, stub=stub)
    assert verdict["result"] == "findings" and verdict["items"] == 2 and verdict["mail"] == "mailed", verdict
    (call,) = [json.loads(line) for line in (tmp_path / "lab.log").read_text().splitlines()]
    assert call[:2] == ["-c", "lab-s"] and "--wait" in call and call[call.index("--") + 1:call.index("--") + 4] == ["env", "NX_TEST_T2_SUBSTRATE=none", "PYTHONUNBUFFERED=1"]
    assert "class-a-remote" in files.log.read_text(), "from the class-a slot of the tip's worktree, as the meta-tests job uses its own"
    _clean(repo)
    monkeypatch.setenv("PATH", clean_path)                       # no lab-remote, no lab-run, no NX_LOCAL_HEAVY: a laptop runs nothing
    other = tmp_path / "second"
    other.mkdir()
    log.write_text("")
    verdict, _files, repo, tip = _run_job(other, nx_path, {"tests/test_probe_a.py": PROBE_FAILS})
    assert verdict["result"] == "unverified" and verdict["mail"] == "mailed", verdict
    (note,) = [_body(m) for m in _mail(log)]
    assert "was not run" in note and "owed to the next class-A job" in note and REPRODUCE in note, note
    assert tip in [e["tip"] for e in cb.read_owed(_private(other), repo)]


def _wait_log(files: meta.Files, text: str, limit: float = 240) -> None:
    settle(lambda: "" if text in (files.log.read_text() if files.log.exists() else "") else f"{text!r} is not in the log, which ends:\n{_log_tail(files)}",
           limit, interval=0.1, what="the job's log")


def _wait_unlocked(files: meta.Files, limit: float = 120) -> None:
    """The verdict is written a moment before the process exits and the kernel frees the lock."""
    settle(lambda: "the lock is still held" if meta._held(files.lock) else "", limit, interval=0.1, what="the kernel to release the job's lock")


def test_the_job_is_detached_in_its_own_session_holds_the_lock_and_a_second_launch_says_already_running(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, _log = nx
    monkeypatch.setenv("NX_CLASS_A_TIMEOUT_S", "300")            # the job lives until it is signalled: no loaded selection can end it first
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": SLEEPS})
    directory = _private(tmp_path)
    first = _launch(repo, base, tip, tree, directory, nx_path)
    try:
        assert first.pid and os.getsid(first.pid) == first.pid and os.getpgid(first.pid) != os.getpgid(0), "its own session and process group"
        assert meta._held(first.files.lock), "the lock is held while the job lives"
        note = json.loads(first.files.start.read_text())
        assert note["pid"] == first.pid and note["tip"] == tip
        second = _launch(repo, base, tip, tree, directory, nx_path)
        assert second.pid is None and "already running" in second.line
        assert ".class-a." in first.files.log.name and ".meta." not in first.files.log.name
    finally:
        _wait_log(first.files, "# route:")                        # the job has its signals blocked and reads them from here on
        os.kill(first.pid, signal.SIGTERM)
        assert _wait(first.files, 120)["result"] == "aborted"
    _wait_unlocked(first.files)
    again = _launch(repo, base, tip, tree, directory, nx_path)
    assert again.pid is not None, "an aborted job is run again; only a clean, findings or superseded verdict stops a relaunch"
    _wait_log(again.files, "# route:")
    os.kill(again.pid, signal.SIGTERM)
    _wait(again.files, 120)
    _wait_unlocked(again.files)


def test_the_next_launch_removes_only_the_dead_jobs_own_worktree_entries_and_prunes_nothing_else(tmp_path: Path, nx) -> None:
    nx_path, _log = nx
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": PROBE_CLEAN})
    dead = cb.tmp_root() / "class-a-job.dead"
    (dead / "pc-x").mkdir(parents=True)
    _git("worktree", "add", "-q", "--detach", str(dead / "pc-x" / "tree"), tip, cwd=repo)
    old = time.time() - 3 * cb.life_s()
    os.utime(dead, (old, old))
    young = cb.tmp_root() / "class-a-job.young"
    young.mkdir()
    foreign = tmp_path / "somebody-elses" / "tree"
    _git("worktree", "add", "-q", "--detach", str(foreign), tip, cwd=repo)
    shutil.rmtree(foreign.parent)                                       # a worktree entry whose directory is gone: prunable, and not this job's
    _launch(repo, base, tip, tree, _private(tmp_path), nx_path)
    assert not dead.exists() and young.exists(), "the old temp directory goes, a young one (a running job's) stays"
    listed = _worktrees(repo)
    assert all("pc-x" not in ln for ln in listed), "the dead job's worktree entry is removed"
    assert any(ln.endswith(str(foreign)) or ln.endswith(str(foreign.resolve())) for ln in listed), "another worktree's entry is not pruned"


def test_a_signal_during_the_selection_stops_the_job_mails_a_note_and_removes_the_worktree(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    pidfile = tmp_path / "git.pid"
    _wrap_git(tmp_path, monkeypatch, f'case " $* " in *" check-ignore "*) echo $$ > {pidfile}; sleep 30;; esac')
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": PROBE_FAILS})
    started = _launch(repo, base, tip, tree, _private(tmp_path), nx_path)
    _wait_path(pidfile, "the selection's hung git call")
    os.kill(started.pid, signal.SIGTERM)
    verdict = _wait(started.files, 60)
    assert verdict["result"] == "aborted" and "signal" in verdict["detail"]
    assert "did not finish (aborted)" in _body(_mail(log)[0])
    _clean(repo)


def test_a_signal_during_the_checkout_waits_for_it_then_stops_the_job_and_removes_the_worktree(tmp_path: Path, nx, monkeypatch: pytest.MonkeyPatch) -> None:
    nx_path, log = nx
    pidfile = tmp_path / "git.pid"
    _wrap_git(tmp_path, monkeypatch, f'case " $* " in *" worktree add "*) echo $$ > {pidfile}; sleep 3;; esac')
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": PROBE_FAILS})
    started = _launch(repo, base, tip, tree, _private(tmp_path), nx_path)
    _wait_path(pidfile, "the checkout")
    os.kill(started.pid, signal.SIGTERM)
    verdict = _wait(started.files, 60)
    assert verdict["result"] == "aborted" and "signal" in verdict["detail"], verdict
    assert len(_mail(log)) == 1 and "did not finish (aborted)" in _body(_mail(log)[0])
    _clean(repo)


def test_a_signal_while_the_reporter_runs_stops_it_mails_a_note_and_removes_the_worktree(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    repo, base, tip, tree = _job_repo(tmp_path, {"tests/test_probe_a.py": SLEEPS})
    started = _launch(repo, base, tip, tree, _private(tmp_path), nx_path)
    _wait_log(started.files, "$ ")                                  # the reporter is running
    os.kill(started.pid, signal.SIGTERM)
    verdict = _wait(started.files, 60)
    assert verdict["result"] == "aborted" and "did not finish (aborted)" in _body(_mail(log)[0])
    _clean(repo)


def test_the_items_at_base_are_mailed_in_full_again_after_a_day_and_a_clean_scan_clears_them(tmp_path: Path, nx) -> None:
    nx_path, log = nx
    directory = _private(tmp_path)
    repo, base, tip1, tree1 = _job_repo(tmp_path, {"tests/test_probe_a.py": _probe(ONE_ITEM)})
    first = _launch(repo, base, tip1, tree1, directory, nx_path)
    assert _wait(first.files)["mail"] == "mailed"
    seen = cb.seen_path(directory, repo, "i7")
    assert json.loads(seen.read_text())["others"] == ["mod_a.py:1"]
    line = meta.class_a_at_base_line(directory, repo)
    assert line == "1 class-A items at base, last mailed 0m ago", line
    # Unchanged and young: not repeated.
    _write(repo, {"tests/test_probe_a.py": _probe(ONE_ITEM, "# touched")})
    tip2, tree2 = _commit_all(repo, "touch")
    second = _launch(repo, tip1, tip2, tree2, directory, nx_path)
    assert _wait(second.files)["mail"].startswith("nothing to mail") and len(_mail(log)) == 1
    _wait_unlocked(second.files)
    # A day and an hour old: the same set is mailed in full again, and the age restarts.
    body = json.loads(seen.read_text())
    body["at"] = time.time() - 25 * 3600
    handover.write_private_json(seen, body)
    assert meta.class_a_at_base_line(directory, repo).endswith("last mailed 25h ago")
    _write(repo, {"tests/test_probe_a.py": _probe(ONE_ITEM, "# touched again")})
    tip3, tree3 = _commit_all(repo, "touch again")
    third = _launch(repo, tip2, tip3, tree3, directory, nx_path)
    assert _wait(third.files)["mail"] == "mailed" and len(_mail(log)) == 2
    assert "CLASS_A_ITEM test_probe_a mod_a.py:1\tpatches os  [in a file you did not change]" in _body(_mail(log)[1])
    assert meta.class_a_at_base_line(directory, repo) == "1 class-A items at base, last mailed 0m ago"
    _wait_unlocked(third.files)
    # A clean scan clears the set, and the stage 0 line with it.
    _write(repo, {"tests/test_probe_a.py": PROBE_CLEAN})
    tip4, tree4 = _commit_all(repo, "fixed")
    fourth = _launch(repo, tip3, tip4, tree4, directory, nx_path)
    assert _wait(fourth.files)["result"] == "clean"
    assert not seen.exists() and meta.class_a_at_base_line(directory, repo) is None


def test_the_watchdog_kills_the_reporter_child_that_has_a_session_of_its_own(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    script = textwrap.dedent(f'''\
        import subprocess, sys, time
        sys.path.insert(0, {str(REPO_ROOT / "scripts")!r})
        import class_a_bg as cb, stage0_meta_bg as meta
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
        meta._CHILD.append(child)
        open({str(pidfile)!r}, "w").write(str(child.pid))
        cb.Watchdog(1.0, lambda phase: None).start()
        time.sleep(60)
        ''')
    proc = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
    assert proc.wait(timeout=60) == -signal.SIGKILL, "the watchdog killed its own process group"
    _wait_gone(int(pidfile.read_text()), "the reporter child, whose session the group kill does not reach")


def test_the_prune_covers_the_flight_latest_seen_and_owed_files(tmp_path: Path) -> None:
    directory = _private(tmp_path)
    names = ["0123abcd.class-a.flight.lock", "0123abcd.class-a.latest.json", "0123abcd.class-a.seen-i7.json", "0123abcd.class-a.owed.json",
             "0123abcd.class-a.owed.lock", "0123abcd.class-a.seen-i7.json".replace("seen-i7", "seen-i123")]
    for name in names:
        (directory / name).write_text("{}")
    (directory / "keep-me.json").write_text("{}")
    old = time.time() - 4 * 24 * 3600
    for name in names[:-1]:
        os.utime(directory / name, (old, old))
    os.utime(directory / "keep-me.json", (old, old))
    handover._prune(directory, directory / "none")
    left = sorted(p.name for p in directory.iterdir())
    assert left == sorted(["0123abcd.class-a.owed.json", "0123abcd.class-a.seen-i123.json", "keep-me.json"]), left
    older = time.time() - 31 * 24 * 3600
    os.utime(directory / "0123abcd.class-a.owed.json", (older, older))
    handover._prune(directory, directory / "none")
    assert not (directory / "0123abcd.class-a.owed.json").exists()


def test_the_stage_0_advisory_prints_the_at_base_line_for_this_checkout_only(tmp_path: Path) -> None:
    directory = _private(tmp_path)
    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    handover.write_private_json(cb.seen_path(directory, other, "i7"), {"others": ["x:1", "y:2"], "at": time.time() - 3 * 3600})
    assert meta.class_a_at_base_line(directory, mine) is None
    handover.write_private_json(cb.seen_path(directory, mine, "i7"), {"others": ["x:1", "y:2", "z:3"], "at": time.time() - 90 * 60})
    assert meta.class_a_at_base_line(directory, mine) == "3 class-A items at base, last mailed 90m ago"
    handover.write_private_json(cb.seen_path(directory, mine, "i7"), {"others": [], "at": time.time()})
    assert meta.class_a_at_base_line(directory, mine) is None


# ── through the push script ─────────────────────────────────────────────────────────────────────────────────────────────────

def _arm(work: Path) -> None:
    """The remote branch carries the reporter and ci.yml's report job (arming the job; a ci.yml change would select the write-seam proof)."""
    _commit_paths(work, "the class-A report", {"scripts/class_a_report.py": (REPO_ROOT / "scripts" / "class_a_report.py").read_text(encoding="utf-8"),
                                               ".github/workflows/ci.yml": _h.RUFF_CI_STUB + CI.replace("jobs:\n", "")})
    _h._git("push", "-q", "origin", "develop", cwd=work)


def _stage_dir(work: Path) -> Path:
    return work.parent / "gate-tmp" / f"nx-stage0-{os.getuid()}"


def _wait_for(directory: Path, pattern: str, limit: float = 240) -> list[Path]:
    settle(lambda: "" if list(directory.glob(pattern)) else f"nothing matches {pattern} in {directory}", limit, interval=0.25, what="the job's file")
    return list(directory.glob(pattern))


def test_a_pushed_tip_starts_one_detached_job_with_its_sha_after_PUSH_OK(armed, fake_nx, monkeypatch: pytest.MonkeyPatch) -> None:
    _origin, work = armed
    monkeypatch.setenv("NX_LOCAL_HEAVY", "1")
    _arm(work)
    sha = _commit_paths(work, "a class-A probe", {"tests/test_probe_a.py": PROBE_FAILS})
    proc = _push(work, fake_nx, sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    err = proc.stderr.splitlines()
    assert err.count("PUSH_CLASS_A_DEFERRED class-a: the detached job starts after PUSH_OK") == 1
    started = [ln for ln in err if ln.startswith(cb.LINE)]
    assert len(started) == 1 and err.index("PUSH_CLASS_A_DEFERRED class-a: the detached job starts after PUSH_OK") < err.index(started[0])
    assert any(ln.startswith("PUSH_OK") for ln in proc.stdout.splitlines()), "the job line follows PUSH_OK: the push had landed"
    (note,) = [ln for ln in err if ln.startswith("PUSH_CLASS_A_NOTE")]
    assert note.startswith("PUSH_CLASS_A_NOTE no mailbox: class-A results go to ") and ".class-a.log" in note, "the fake nx has no identity"
    (verdict_file,) = _wait_for(_stage_dir(work), "*.class-a.verdict.json")
    verdict = json.loads(verdict_file.read_text())
    assert verdict["tip"] == sha and verdict["result"] == "findings" and verdict["mail"].startswith("not mailed: no identity")


def test_a_refused_push_and_the_print_only_step_start_no_job(armed, fake_nx) -> None:
    _origin, work = armed
    _arm(work)
    big = _commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001, "tests/test_probe_a.py": PROBE_FAILS})
    refused = _push(work, fake_nx, big)
    assert refused.returncode == 14 and "PUSH_REFUSED_FILE_SIZE" in refused.stdout, refused.stdout + refused.stderr
    assert "PUSH_CLASS_A" not in refused.stdout + refused.stderr
    print_only = _push(work, fake_nx, "--allowed-paths-from-range", big)
    assert "PUSH_CLASS_A" not in print_only.stdout + print_only.stderr and print_only.returncode != 0
    # No wait: a job is started by the push script itself, before it exits, so a push that returned without one left no file.
    assert not list(_stage_dir(work).glob("*.class-a.*")) if _stage_dir(work).exists() else True, "no job file was made"


# The launcher is a stub in a kit directory, so a launch can fail or hang; the push script, its library and the real stage 0 and gate are the kit's.
STUB_LAUNCHER = '''\
import json, os, sys, time
with open(os.environ["FAKE_NX_LOG"], "a") as fh:
    fh.write(json.dumps(["@class-a", sys.argv[1:]]) + "\\n")
if sys.argv[1] == "identity":
    print("i7")
    sys.exit(0)
how = os.environ.get("STUB_CLASS_A", "ok")
if how in ("hang", "hang-started"):
    if how == "hang-started":    # the launcher got as far as writing the job's start note before it hung
        arg = lambda name: sys.argv[sys.argv.index(name) + 1]
        directory = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"nx-stage0-{os.getuid()}")
        os.makedirs(directory, mode=0o700, exist_ok=True)
        open(os.path.join(directory, f"{arg('--tree')}.{arg('--base')[:12]}.class-a.start.json"), "w").write("{}")
    time.sleep(120)
if how == "fail":
    print("PUSH_CLASS_A_BACKGROUND_FAILED class-a: boom")
    sys.exit(1)
print("PUSH_CLASS_A_DEFERRED class-a: the detached job starts after PUSH_OK")
print("PUSH_CLASS_A_BACKGROUND class-a log=x verdict=y")
'''


@pytest.fixture()
def kit_push(repos, fake_nx, tmp_path: Path):
    """(a function that pushes one commit through the kit's push script, the argv log): the remote branch carries the reporter, which arms the job."""
    origin, work = repos
    (work / "scripts").mkdir(exist_ok=True)
    (work / "scripts" / "class_a_report.py").write_text("# armed\n")
    _s0._git("add", "scripts/class_a_report.py", cwd=work)
    _s0._git("commit", "-q", "-m", "arm the class-A report", cwd=work)
    _s0._git("push", "-q", "origin", "develop", cwd=work)
    kit = _s0._kit(tmp_path, stub=True)
    (kit / "scripts" / "class_a_bg.py").write_text(STUB_LAUNCHER)

    def push(env: dict | None = None) -> tuple[subprocess.CompletedProcess, float]:
        sha = _s0._commit(work, f"c{time.monotonic_ns()}")
        began = time.monotonic()
        return _s0._run(kit, work, fake_nx, sha, env=env), time.monotonic() - began

    return push, fake_nx[1]


def _order(log: Path) -> list[str]:
    names = []
    for call in _s0._log(log):
        if call[:1] == ["@class-a"]:
            names.append(f"class-a-{call[1][0]}")
        elif call[:2] == ["tuple", "in"]:
            names.append("lock-taken")
        elif call[:2] == ["tuple", "release"]:
            names.append("lock-released")
        elif call[:2] == ["ci", "record-push"]:
            names.append("record")
    return names


def test_the_identity_is_read_before_the_lock_and_the_launch_comes_after_it_is_released_with_the_deferred_line_only_when_a_job_starts(kit_push) -> None:
    push, log = kit_push
    proc, _took = push()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    order = _order(log)
    assert order.index("class-a-identity") < order.index("lock-taken") < order.index("lock-released") < order.index("record") < order.index("class-a-launch"), order
    launch = next(c for c in _s0._log(log) if c[:1] == ["@class-a"] and c[1][0] == "launch")[1]
    assert launch[launch.index("--to") + 1] == "i7", "the identity read before the lock goes to the launch"
    assert proc.stderr.splitlines().count("PUSH_CLASS_A_DEFERRED class-a: the detached job starts after PUSH_OK") == 1


def test_a_launch_that_fails_keeps_the_exit_0_prints_one_note_and_holds_no_lock(kit_push) -> None:
    push, log = kit_push
    proc, _took = push({"STUB_CLASS_A": "fail"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    notes = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CLASS_A_BACKGROUND_FAILED")]
    assert len(notes) == 1 and "exit 1" in notes[0] and "boom" in notes[0] and "the push landed" in notes[0], proc.stderr
    assert "PUSH_CLASS_A_DEFERRED" not in proc.stderr, "the deferred line is for a job that really starts"
    order = _order(log)
    assert order.index("lock-released") < order.index("class-a-launch"), "the launch is not under the push lock"


def test_a_launch_that_hangs_is_stopped_at_its_bound_with_one_note_and_the_exit_stays_0(kit_push) -> None:
    push, log = kit_push
    proc, took = push({"STUB_CLASS_A": "hang", "NX_PUSH_CLASS_A_LAUNCH_TIMEOUT_S": "2"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    notes = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CLASS_A_BACKGROUND_FAILED")]
    assert len(notes) == 1 and "ran past 2s" in notes[0] and "was not started" in notes[0], proc.stderr
    assert took < 60 and "PUSH_CLASS_A_DEFERRED" not in proc.stderr
    order = _order(log)
    assert order.index("lock-released") < order.index("class-a-launch"), "the hang is after the lock was released"
    assert order.index("record") < order.index("class-a-launch"), "and after the push record, which a hang cannot delay"


def test_a_launch_killed_after_it_started_the_job_does_not_say_not_started(kit_push) -> None:
    push, _log = kit_push
    proc, _took = push({"STUB_CLASS_A": "hang-started", "NX_PUSH_CLASS_A_LAUNCH_TIMEOUT_S": "2"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not [ln for ln in proc.stderr.splitlines() if "was not started" in ln], proc.stderr
    (note,) = [ln for ln in proc.stderr.splitlines() if ln.startswith("PUSH_CLASS_A_BACKGROUND_NOTE")]
    assert "the job was started" in note and ".class-a.start.json" in note
