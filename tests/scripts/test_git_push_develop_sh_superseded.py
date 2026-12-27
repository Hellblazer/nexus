# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh lets a push through a develop red that ``nexus.ci_red_superseded`` finds superseded.

Directive: T2 ``nexus/sam-directive-release-time-low-hanging-fruit-2026-12-16``. The installed ``nx ci check-hold`` keeps the
identity checks and refuses (``PUSH_REFUSED_DEVELOP_RED``, exit 13); only then the script runs this checkout's own
``python -m nexus.ci_red_superseded``. The module itself is tested in ``tests/test_ci_red_superseded.py``; here a stand-in for
the interpreter (``NX_PUSH_CHECK_PYTHON``) prints what the module prints, so the wiring is what is under test: when the module is
asked, with which source on the path, which output lifts the hold, and that nothing else does. Driven like
``test_git_push_develop_sh_hold.py``: a real bare origin, an ``nx`` stand-in on PATH.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

_NAME = "_git_push_develop_hold_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_hold.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_hold = sys.modules[_NAME]

repos = _hold.repos  # fixtures, re-exposed
fake_nx = _hold.fake_nx
_commit, _run, _origin_develop, _gate_calls = _hold._commit, _hold._run, _hold._origin_develop, _hold._gate_calls
_records, _opt = _hold._records, _hold._opt
REFUSAL, RED = _hold.REFUSAL, _hold.RED

REPO_ROOT = Path(__file__).resolve().parents[2]
TIP, LATER = _hold.RED_TIP, "b" * 40
MARKER_LINE = f"PUSH_RED_SUPERSEDED {TIP} by {LATER} jobs=CI: pytest (lint markers, group 1/2); CI: pytest-gate"
REFUSED = {"FAKE_NX_GATE_OUT": REFUSAL, "FAKE_NX_GATE_EXIT": "13"}

# The interpreter stand-in: the module's own invocation is logged and answered from $FAKE_NX_SUP_*; with $FAKE_NX_SUP_IMPORT it
# instead imports the module and prints the file it came from; every other call (the version probe, the check gate) is the real one.
STUB = r"""#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "nexus.ci_red_superseded" ]; then
  printf '%s\n' "$*" >> "$FAKE_NX_SUP_LOG"
  printf 'PYTHONPATH=%s\n' "$PYTHONPATH" >> "$FAKE_NX_SUP_LOG"
  [ -z "$FAKE_NX_SUP_SLEEP" ] || sleep "$FAKE_NX_SUP_SLEEP"
  if [ -n "$FAKE_NX_SUP_IMPORT" ]; then
    "$FAKE_NX_REAL_PY" -c 'import nexus.ci_red_superseded as m; print("MODULE_FILE=" + m.__file__)'
  else
    printf '%s\n' "$FAKE_NX_SUP_OUT"
  fi
  exit "${FAKE_NX_SUP_EXIT:-0}"
fi
exec "$FAKE_NX_REAL_PY" "$@"
"""


@pytest.fixture()
def stub_python(tmp_path: Path) -> tuple[Path, Path]:
    path = tmp_path / "py-stub" / "python"
    path.parent.mkdir()
    path.write_text(STUB)
    path.chmod(0o755)
    return path, tmp_path / "sup.log"


def _push(repos, fake_nx, stub_python, **env: str):
    _origin, work = repos
    nx_dir, log = fake_nx
    py, sup_log = stub_python
    a = _commit(work, "a")
    proc = _run(work, a, nx_dir=nx_dir, log=log,
                env={**REFUSED, "NX_PUSH_SUPERSEDED_CHECK": "1", "NX_PUSH_CHECK_PYTHON": str(py), "FAKE_NX_SUP_LOG": str(sup_log), "FAKE_NX_REAL_PY": sys.executable, **env})
    return a, proc, sup_log


def test_a_red_found_superseded_lets_the_push_land_and_prints_the_ack_line(repos, fake_nx, stub_python) -> None:
    origin, _work = repos
    a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=MARKER_LINE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _origin_develop(origin) == a
    out = proc.stdout.splitlines()
    assert MARKER_LINE in out and f"PUSH_OK n=1 tip={a}" in out, proc.stdout
    lifted = [ln for ln in out if ln.startswith("  the hold is lifted")]
    assert len(lifted) == 1 and lifted[0].endswith(f"nx ci ack {TIP}"), proc.stdout
    assert "The board stays red until the engine posts its clear" in lifted[0] and "owner can acknowledge" in lifted[0]
    assert "To clear it on the board" not in proc.stdout, "an ack never clears a red, and only the owner can post one"
    assert "push record" not in lifted[0], "whether the record carries the lift is said after the record is written, by its own line"
    assert RED not in proc.stdout, "the refusal block was the lifted hold: it is on stderr, not in the summary"
    assert RED in proc.stderr
    assert "PUSH_RED_FIX_APPLIED" not in proc.stdout, "no override was used, so none is on the record"


def test_a_lifted_hold_is_in_the_push_record_as_a_skip(repos, fake_nx, stub_python) -> None:
    """A lift leaves what --red-fix leaves: a line in the push record body (the board's rows expire after a day)."""
    a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=MARKER_LINE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (record,) = _records(fake_nx[1])
    assert _opt(record, "--skip") == [f"red-superseded={TIP[:12]} by {LATER[:12]} jobs=CI: pytest (lint markers, group 1/2); CI: pytest-gate"]
    assert "--red-fix" not in record and _opt(record, "--to-sha") == [a]


IN_RECORD = "  the lift of the develop-red hold is in the push record (skips: red-superseded)"
NOT_IN_RECORD = "  the lift of the develop-red hold is NOT in the push record (no record was written with its skips)"


def test_the_summary_says_the_record_carries_the_lift_when_it_does(repos, fake_nx, stub_python) -> None:
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=MARKER_LINE)
    assert IN_RECORD in proc.stdout.splitlines() and NOT_IN_RECORD not in proc.stdout, proc.stdout


def test_the_summary_does_not_claim_the_lift_when_the_installed_nx_cannot_take_skips(repos, fake_nx, stub_python) -> None:
    """An nx older than `record-push --skip` answers "No such option": the script writes the record without skips and says so."""
    nx_dir, log = fake_nx
    (nx_dir / "nx").write_text(_hold._rec.FAKE_NX.replace(
        'elif argv[:2] == ["ci", "record-push"]:',
        'elif argv[:2] == ["ci", "record-push"] and "--skip" in argv:\n'
        '    print("Error: No such option: --skip", file=sys.stderr)\n'
        '    sys.exit(2)\n'
        'elif argv[:2] == ["ci", "record-push"]:'))
    a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=MARKER_LINE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_RECORD_NOTE the installed CLI lacks" in proc.stderr
    assert NOT_IN_RECORD in proc.stdout.splitlines() and IN_RECORD not in proc.stdout, proc.stdout
    assert [bool(_opt(r, "--skip")) for r in _records(log)] == [True, False], "asked with the skip, then again without it"


def test_the_summary_does_not_claim_the_lift_when_the_record_write_fails(repos, fake_nx, stub_python) -> None:
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=MARKER_LINE, FAKE_NX_RECORD_EXIT="1", FAKE_NX_RECORD_OUT="boom")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert NOT_IN_RECORD in proc.stdout.splitlines() and IN_RECORD not in proc.stdout, proc.stdout


def test_a_push_the_hold_did_not_lift_writes_no_superseded_record(repos, fake_nx, stub_python) -> None:
    """Refused: nothing lands, no record. Not refused at all: no red-superseded skip either."""
    _origin, work = repos
    nx_dir, log = fake_nx
    py, sup_log = stub_python
    proc = _run(work, _commit(work, "a"), nx_dir=nx_dir, log=log,
                env={"NX_PUSH_SUPERSEDED_CHECK": "1", "NX_PUSH_CHECK_PYTHON": str(py), "FAKE_NX_SUP_LOG": str(sup_log), "FAKE_NX_REAL_PY": sys.executable})
    assert proc.returncode == 0 and not sup_log.exists()
    (record,) = _records(log)
    assert not any(v.startswith("red-superseded") for v in _opt(record, "--skip"))
    assert "develop-red hold" not in proc.stdout, "no lift, so the summary says nothing about the record and a lift"


def test_the_skip_name_is_one_record_push_accepts() -> None:
    from nexus.commands import ci_cmd  # noqa: PLC0415

    assert ci_cmd._parse_skips((f"red-superseded={TIP[:12]} by {LATER[:12]} jobs=CI: pytest (lint markers, group 1/2); CI: pytest-gate",)) == {
        "red-superseded": f"{TIP[:12]} by {LATER[:12]} jobs=CI: pytest (lint markers, group 1/2); CI: pytest-gate"}


def test_the_module_runs_from_this_checkouts_source_with_the_board_base_and_a_budget_inside_the_bound(repos, fake_nx, stub_python) -> None:
    onto = _origin_develop(repos[0])
    _a, proc, sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=MARKER_LINE)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    called, pythonpath = sup_log.read_text().splitlines()
    assert called == f"-m nexus.ci_red_superseded --base nexus-develop --onto {onto} --budget-s 14"
    assert pythonpath.split("=", 1)[1].split(os.pathsep)[0] == str(REPO_ROOT / "scripts" / ".." / "src"), pythonpath


def _decoy(root: Path) -> Path:
    """A ``nexus`` package that is not the checkout's: whichever import finds it first is the wrong one."""
    pkg = root / "nexus"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "ci_red_superseded.py").write_text("")
    return pkg / "ci_red_superseded.py"


def _loaded(proc: subprocess.CompletedProcess) -> Path:
    lines = [ln for ln in proc.stderr.splitlines() if ln.startswith("MODULE_FILE=")]
    assert lines, proc.stderr
    return Path(lines[0].split("=", 1)[1]).resolve()


SRC_MODULE = (REPO_ROOT / "src" / "nexus" / "ci_red_superseded.py").resolve()


def test_the_source_on_the_path_is_the_one_beside_the_script(repos, fake_nx, stub_python) -> None:
    """Real import through the stand-in: the checkout's own nexus.ci_red_superseded is the module that loads."""
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_IMPORT="1", FAKE_NX_SUP_EXIT="1")
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert _loaded(proc) == SRC_MODULE


def test_a_decoy_nexus_on_the_callers_pythonpath_does_not_shadow_the_checkouts_source(repos, fake_nx, stub_python, tmp_path: Path) -> None:
    """The script puts its src first and the caller's PYTHONPATH after it; the interpreter's own site-packages would not
    tell the two apart (an editable install of this checkout), so the decoy is what makes the test able to fail."""
    decoy = _decoy(tmp_path / "decoy-path")
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_IMPORT="1", FAKE_NX_SUP_EXIT="1", PYTHONPATH=str(tmp_path / "decoy-path"))
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert _loaded(proc) == SRC_MODULE != decoy.resolve()


def test_a_decoy_nexus_in_the_working_directory_does_not_shadow_the_checkouts_source(repos, fake_nx, stub_python) -> None:
    """``python -m`` and ``python -c`` put the working directory on sys.path first; PYTHONSAFEPATH=1 keeps it off."""
    _origin, work = repos
    decoy = _decoy(work)
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_IMPORT="1", FAKE_NX_SUP_EXIT="1")
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert _loaded(proc) == SRC_MODULE != decoy.resolve()


def test_no_harness_reads_a_live_board_by_default(repos, fake_nx, stub_python) -> None:
    """tests/scripts/conftest.py turns the step off for every test; a refused hold in a test that says nothing about it asks nobody.
    Delete the fixture and this goes red: the module is asked, and it would read whatever board the environment names."""
    assert os.environ.get("NX_PUSH_SUPERSEDED_CHECK") == "0"
    _origin, work = repos
    nx_dir, log = fake_nx
    py, sup_log = stub_python
    proc = _run(work, _commit(work, "a"), nx_dir=nx_dir, log=log,
                env={**REFUSED, "NX_PUSH_CHECK_PYTHON": str(py), "FAKE_NX_SUP_LOG": str(sup_log), "FAKE_NX_REAL_PY": sys.executable,
                     "FAKE_NX_SUP_OUT": MARKER_LINE})
    assert proc.returncode == 13 and not sup_log.exists(), proc.stdout + proc.stderr


def test_a_red_that_stands_keeps_the_refusal_exactly_and_the_reason_goes_to_stderr(repos, fake_nx, stub_python) -> None:
    origin, _work = repos
    before = _origin_develop(origin)
    why = f"PUSH_RED_NOT_SUPERSEDED {TIP[:12]} no push after {TIP[:7]} has every failed job green: on bbbbbbb, CI: pytest-gate is skipped"
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_OUT=why, FAKE_NX_SUP_EXIT="1")
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert proc.stdout.splitlines()[0] == REFUSAL.splitlines()[0] and "PUSH_OK" not in proc.stdout
    assert why in proc.stderr.splitlines()
    assert _origin_develop(origin) == before


@pytest.mark.parametrize("answer", [
    {"FAKE_NX_SUP_OUT": MARKER_LINE, "FAKE_NX_SUP_EXIT": "1"},
    {"FAKE_NX_SUP_OUT": MARKER_LINE, "FAKE_NX_SUP_EXIT": "2"},
    {"FAKE_NX_SUP_OUT": f"PUSH_RED_SUPERSEDED {TIP[:7]} by {LATER[:7]} jobs=x"},
    {"FAKE_NX_SUP_OUT": f"PUSH_RED_SUPERSEDED {TIP}"},
    {"FAKE_NX_SUP_OUT": f"note: PUSH_RED_SUPERSEDED {TIP} by {LATER} jobs=x"},
    {"FAKE_NX_SUP_OUT": ""},
], ids=["marker-but-exit-1", "marker-but-crashed", "short-shas", "no-by-clause", "marker-not-at-line-start", "silence"])
def test_only_a_well_formed_marker_with_exit_0_lifts_the_hold(repos, fake_nx, stub_python, answer: dict[str, str]) -> None:
    origin, _work = repos
    before = _origin_develop(origin)
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, **answer)
    assert proc.returncode == 13 and "PUSH_OK" not in proc.stdout, proc.stdout + proc.stderr
    assert _origin_develop(origin) == before


def test_a_check_that_runs_past_the_bound_is_stopped_and_the_refusal_stands(repos, fake_nx, stub_python) -> None:
    started = time.monotonic()
    _a, proc, _sup_log = _push(repos, fake_nx, stub_python, FAKE_NX_SUP_SLEEP="30", FAKE_NX_SUP_OUT=MARKER_LINE, NX_PUSH_GATE_TIMEOUT_S="1")
    assert proc.returncode == 13 and time.monotonic() - started < 20
    assert any(ln.startswith("PUSH_GATE_UNCHECKED the superseded-red check ran past 1s") for ln in proc.stderr.splitlines()), proc.stderr


def test_the_module_is_not_asked_when_the_hold_does_not_refuse(repos, fake_nx, stub_python) -> None:
    origin, work = repos
    nx_dir, log = fake_nx
    py, sup_log = stub_python
    a = _commit(work, "a")
    proc = _run(work, a, nx_dir=nx_dir, log=log, env={"NX_PUSH_CHECK_PYTHON": str(py), "FAKE_NX_SUP_LOG": str(sup_log), "FAKE_NX_REAL_PY": sys.executable})
    assert proc.returncode == 0 and _origin_develop(origin) == a, proc.stdout + proc.stderr
    assert not sup_log.exists(), "an open red was not refused, so nothing asked whether it was superseded"
    assert len(_gate_calls(log)) == 1


def test_a_checkout_without_the_module_keeps_the_refusal_and_says_so(repos, fake_nx, tmp_path: Path) -> None:
    """The script run from a copy that has no src beside it (scripts/lib and the script only): the refusal stands, with a warning."""
    _origin, work = repos
    nx_dir, log = fake_nx
    lone = tmp_path / "lone" / "scripts"
    shutil.copytree(REPO_ROOT / "scripts" / "lib", lone / "lib")
    shutil.copy2(REPO_ROOT / "scripts" / "git-push-develop.sh", lone)
    a = _commit(work, "a")
    proc = subprocess.run([str(lone / "git-push-develop.sh"), "--skip-lock", "no src beside the script", a], cwd=work,
                          env=_hold._rec._env(work, nx_dir, log, {**REFUSED, "NX_PUSH_SUPERSEDED_CHECK": "1"}), capture_output=True, text=True, timeout=60)
    assert proc.returncode == 13, proc.stdout + proc.stderr
    assert any(ln.startswith("PUSH_GATE_UNCHECKED") and "ci_red_superseded.py is missing" in ln for ln in proc.stderr.splitlines()), proc.stderr


def test_a_switch_off_never_asks_the_module_and_the_refusal_stands(repos, fake_nx, stub_python) -> None:
    """NX_PUSH_SUPERSEDED_CHECK=0 (what the rest of the suite runs with, so no test reads a live board)."""
    _a, proc, sup_log = _push(repos, fake_nx, stub_python, NX_PUSH_SUPERSEDED_CHECK="0", FAKE_NX_SUP_OUT=MARKER_LINE)
    assert proc.returncode == 13 and not sup_log.exists(), proc.stdout + proc.stderr
