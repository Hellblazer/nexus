# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh and the release-PR CI report of ``nx ci check-hold --release-pr-ci`` (nexus-zzbtl.10, .11).

Three things the script owes the report, none of them the report itself (tests/test_ci_push_gate_release_pr.py has that):

* the old-client retry (an installed nx older than the flag exits 2 "No such option") keeps the retry's own verdict: a refusal
  (exit 13) from the retry refuses the push, an override line from it is honoured;
* the command is told its bound (NX_PUSH_GATE_BUDGET_S), so a slow red read plus a gh that never answers still prints the refusal
  and exits 13, not 124 with the refusal lost;
* the count line of the report goes into the push record (``--release-ci``).

Driven like test_git_push_develop_sh_hold.py: a real bare origin and clone, an ``nx`` stand-in on PATH.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

_REC_NAME = "_git_push_develop_record_helpers"
if _REC_NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_REC_NAME, Path(__file__).with_name("test_git_push_develop_sh_record.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_REC_NAME] = _mod
    _spec.loader.exec_module(_mod)
_rec = sys.modules[_REC_NAME]

repos = _rec.repos  # fixtures, re-exposed
fake_nx = _rec.fake_nx
_git, _commit, _env, _run, _calls, _records, _opt = (
    _rec._git, _rec._commit, _rec._env, _rec._run, _rec._calls, _rec._records, _rec._opt)

REPO_ROOT = Path(__file__).resolve().parents[2]
RED_TIP = "a" * 40
REFUSAL = (f"PUSH_REFUSED_DEVELOP_RED nexus-develop is red at {RED_TIP} and owned by i9 (linda); this push (cccccccccccc) is from "
           "neither the owner nor the pusher of one of its suspects.\nHold your pushes until the red clears, or hand the fix to "
           "the owner. A push that is the fix: --red-fix '<reason>', on the record.")
OVERRIDE = f"PUSH_RED_FIX_APPLIED owner away (nexus-develop is red at {RED_TIP}, owned by i9 (linda); the hold was overridden)"
COUNT = "PUSH_HOLD_REPORT release-pr-ci-count release-PR CI: 1 release PRs, 4 runs examined, 0 in flight"

# An installed nx older than --release-pr-ci: its first `ci check-hold` (the one with the flag) is refused by click, and the retry
# answers as $FAKE_RETRY_EXIT / $FAKE_RETRY_OUT say. Every other call goes to the stand-in beside it.
OLD_NX = r"""#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
if argv[:2] == ["ci", "check-hold"]:
    with open(os.environ["FAKE_NX_LOG"], "a") as fh:
        fh.write(json.dumps(argv) + "\n")
    if "--release-pr-ci" in argv:
        print("Usage: nx ci check-hold [OPTIONS]\n\nError: No such option: --release-pr-ci")
        sys.exit(2)
    out = os.environ.get("FAKE_RETRY_OUT", "")
    if out:
        print(out)
    sys.exit(int(os.environ.get("FAKE_RETRY_EXIT", "0")))
os.execv(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nx-real"), [sys.argv[0], *argv])
"""


@pytest.fixture()
def old_nx(fake_nx: tuple[Path, Path]) -> tuple[Path, Path]:
    nx_dir, log = fake_nx
    (nx_dir / "nx-real").write_text((nx_dir / "nx").read_text())
    (nx_dir / "nx-real").chmod(0o755)
    (nx_dir / "nx").write_text(OLD_NX)
    return nx_dir, log


def _develop(origin: Path) -> str:
    return _git("rev-parse", "refs/heads/develop", cwd=origin)


# ── B6: the old-client retry keeps its own verdict ───────────────────────────────────────────────

def test_a_refusal_from_the_old_client_retry_refuses_the_push(repos, old_nx) -> None:
    """The retry's exit is the hold's answer: discarding it would let a red push through on any client older than the flag."""
    origin, work = repos
    nx_dir, log = old_nx
    before = _develop(origin)
    proc = _run(work, _commit(work, "a"), nx_dir=nx_dir, log=log, env={"FAKE_RETRY_OUT": REFUSAL, "FAKE_RETRY_EXIT": "13"})
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert any(ln.startswith("PUSH_REFUSED_DEVELOP_RED") for ln in proc.stdout.splitlines()) and "PUSH_OK" not in proc.stdout
    assert _develop(origin) == before, "the refused push must not land"
    assert _records(log) == []
    first, second = [c for c in _calls(log) if c[:2] == ["ci", "check-hold"]]
    assert "--release-pr-ci" in first and "--release-pr-ci" not in second


def test_an_override_line_from_the_old_client_retry_is_honoured_and_recorded(repos, old_nx) -> None:
    origin, work = repos
    nx_dir, log = old_nx
    a = _commit(work, "a")
    proc = _run(work, "--red-fix", "owner away", a, nx_dir=nx_dir, log=log, env={"FAKE_RETRY_OUT": OVERRIDE})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _develop(origin) == a and OVERRIDE in proc.stdout.splitlines()
    (record,) = _records(log)
    assert _opt(record, "--red-fix") == ["owner away"]


def test_a_retry_that_fails_outright_is_a_warning_and_the_push_goes_on(repos, old_nx) -> None:
    origin, work = repos
    nx_dir, log = old_nx
    a = _commit(work, "a")
    proc = _run(work, a, nx_dir=nx_dir, log=log, env={"FAKE_RETRY_OUT": "Error: boom", "FAKE_RETRY_EXIT": "1"})
    assert proc.returncode == 0 and _develop(origin) == a, proc.stdout + proc.stderr
    assert any(ln.startswith("PUSH_GATE_UNCHECKED the develop-red check failed (exit 1") for ln in proc.stderr.splitlines()), proc.stderr


# ── B4: the count line goes into the push record ─────────────────────────────────────────────────

def test_the_count_line_is_handed_to_the_push_record(repos, fake_nx) -> None:
    _origin, work = repos
    nx_dir, log = fake_nx
    proc = _run(work, _commit(work, "a"), nx_dir=nx_dir, log=log, env={"FAKE_NX_GATE_OUT": COUNT})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert COUNT in proc.stdout.splitlines()
    (record,) = _records(log)
    assert _opt(record, "--release-ci") == [COUNT.removeprefix("PUSH_HOLD_REPORT release-pr-ci-count ")]


def test_no_count_line_means_no_release_ci_option(repos, fake_nx) -> None:
    _origin, work = repos
    nx_dir, log = fake_nx
    assert _run(work, _commit(work, "a"), nx_dir=nx_dir, log=log).returncode == 0
    (record,) = _records(log)
    assert "--release-ci" not in record


# ── B1: the command is told its bound, and a refusal survives a slow probe ───────────────────────

def test_the_command_is_told_its_bound(repos, fake_nx) -> None:
    """The stand-in logs the budget it was given (the real command reads NX_PUSH_GATE_BUDGET_S)."""
    _origin, work = repos
    nx_dir, log = fake_nx
    (nx_dir / "nx-real").write_text((nx_dir / "nx").read_text())
    (nx_dir / "nx-real").chmod(0o755)
    (nx_dir / "nx").write_text("#!/usr/bin/env python3\nimport os, sys\nif sys.argv[1:3] == ['ci', 'check-hold']:\n"
                               "    open(os.environ['FAKE_NX_LOG'] + '.budget', 'a').write(os.environ.get('NX_PUSH_GATE_BUDGET_S', 'unset') + '\\n')\n"
                               "os.execv(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nx-real'), [sys.argv[0], *sys.argv[1:]])\n")
    proc = _run(work, _commit(work, "a"), nx_dir=nx_dir, log=log, env={"NX_PUSH_GATE_TIMEOUT_S": "17"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert Path(str(log) + ".budget").read_text().split() == ["17"]


HARNESS = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from nexus import ci_push_gate
from nexus.commands import ci_cmd

class Store:
    def rd(self, *a, **k):
        return []

def slow_red(*a, **k):
    time.sleep(float(sys.argv[2]))
    return ci_push_gate.Verdict(refuse=True, detail="open red", owner="i9", sha="a" * 40)

ci_cmd._store = lambda: Store()
ci_push_gate.check = slow_red
import nexus.ci_ack
nexus.ci_ack.counted_identity = lambda strict=False: "i1"
ci_cmd.ci_group.main(args=sys.argv[3:], prog_name="nx ci")
"""

NX_WITH_REAL_HOLD = """#!/bin/sh
if [ "$1" = ci ] && [ "$2" = check-hold ]; then
  shift 2
  echo '["ci", "check-hold"]' >> "$FAKE_NX_LOG"
  exec "{python}" "{harness}" "{src}" "{slow}" check-hold "$@"
fi
exec "$(dirname "$0")/nx-real" "$@"
"""


def test_a_slow_red_read_and_a_gh_that_never_answers_still_print_the_refusal_and_exit_13(repos, fake_nx, tmp_path) -> None:
    """The real ``nx ci check-hold`` code, a red read that takes 6 s, a ``gh`` that sleeps, and a 10 s bound: before the command
    knew its bound the probe took its 5 s after the read, the script killed it (exit 124) and the refusal was lost."""
    origin, work = repos
    nx_dir, log = fake_nx
    (nx_dir / "nx-real").write_text((nx_dir / "nx").read_text())
    (nx_dir / "nx-real").chmod(0o755)
    harness = tmp_path / "harness.py"
    harness.write_text(HARNESS)
    (nx_dir / "nx").write_text(NX_WITH_REAL_HOLD.format(python=sys.executable, harness=harness, src=REPO_ROOT / "src", slow="6"))
    (nx_dir / "nx").chmod(0o755)
    gh_dir = tmp_path / "gh-bin"
    gh_dir.mkdir()
    (gh_dir / "gh").write_text("#!/bin/sh\nexec sleep 60\n")
    (gh_dir / "gh").chmod(0o755)
    env = _env(work, nx_dir, log, {"NX_PUSH_GATE_TIMEOUT_S": "10"})
    env["PATH"] = f"{gh_dir}{os.pathsep}{env['PATH']}"
    before = _develop(origin)
    started = time.monotonic()
    proc = subprocess.run([str(_rec.SCRIPT), _commit(work, "a")], cwd=work, env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert any(ln.startswith("PUSH_REFUSED_DEVELOP_RED") for ln in proc.stdout.splitlines()), proc.stdout
    assert "ran past" not in proc.stderr, proc.stderr
    assert _develop(origin) == before
    assert time.monotonic() - started < 30
