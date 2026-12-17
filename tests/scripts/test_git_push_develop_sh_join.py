# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh asks ``nx ci record-push`` to join the pusher to the group that serves the base.

The owner of a develop red is the earliest suspect's pusher only when it is on the roster of the live group serving the base
(``push-train`` for nexus-develop), and pushing joined no one, so a seat that never ran ``nx group join`` had its own reds go
to the leader. The script passes ``--join-group push-train`` (``NX_PUSH_GROUP`` names another group, empty turns it off), relays
the command's ``PUSH_GROUP_*`` line, and falls back to a record with no join for an installed nx that predates the option.
What the command does with the option is in ``tests/test_ci_record_push_join.py``; the engine's side is in
``tests/identity/test_owner_path_journeys.py``. Driven like ``test_git_push_develop_sh_record.py``: a real bare origin and an
``nx`` stand-in on PATH.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_NAME = "_git_push_develop_record_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_record.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_rec = sys.modules[_NAME]

repos, fake_nx = _rec.repos, _rec.fake_nx
_commit, _run, _records, _opt = _rec._commit, _rec._run, _rec._records, _rec._opt

JOINED = "PUSH_GROUP_JOINED push-train i69 (the next red on a suspect of yours is yours; the group's aura loads after /mcp reconnect)"
FAILED = "PUSH_GROUP_JOIN_FAILED push-train: GroupsError: 503: the engine is not answering (the push stands)"


def _push(repos, fake_nx, *, env: dict | None = None):
    _origin, work = repos
    nx_dir, log = fake_nx
    tip = _commit(work, "a")
    proc = _run(work, tip, nx_dir=nx_dir, log=log, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc, _records(log)


def test_the_record_asks_for_the_join_of_the_group_that_serves_develop(repos, fake_nx) -> None:
    _proc, records = _push(repos, fake_nx)
    (record,) = records
    assert _opt(record, "--join-group") == ["push-train"] and _opt(record, "--base") == ["nexus-develop"]


def test_nx_push_group_names_another_group(repos, fake_nx) -> None:
    _proc, (record,) = _push(repos, fake_nx, env={"NX_PUSH_GROUP": "release-train"})
    assert _opt(record, "--join-group") == ["release-train"]


def test_an_empty_nx_push_group_asks_for_no_join(repos, fake_nx) -> None:
    _proc, (record,) = _push(repos, fake_nx, env={"NX_PUSH_GROUP": ""})
    assert "--join-group" not in record


def test_the_joined_line_reaches_the_summary_on_stdout_and_stderr(repos, fake_nx) -> None:
    proc, _records_ = _push(repos, fake_nx, env={"FAKE_NX_RECORD_STATUS": f"PUSH_RECORD_OK 0123456789ab from=i69 stamped\n{JOINED}"})
    assert JOINED in proc.stdout.splitlines() and JOINED in proc.stderr.splitlines(), proc.stdout + proc.stderr
    assert "PUSH_RECORD_OK" not in proc.stdout, "a good record adds nothing to the summary"


def test_the_failed_line_is_shown_and_does_not_fail_the_push(repos, fake_nx) -> None:
    proc, _records_ = _push(repos, fake_nx, env={"FAKE_NX_RECORD_STATUS": f"PUSH_RECORD_OK 0123456789ab from=i69 stamped\n{FAILED}"})
    assert FAILED in proc.stdout.splitlines() and proc.stdout.splitlines()[0].startswith("PUSH_OK ")


def test_a_nx_that_predates_the_option_writes_the_record_without_the_join_and_says_so(repos, fake_nx) -> None:
    nx_dir, log = fake_nx
    (nx_dir / "nx").write_text(_rec.FAKE_NX.replace(
        'elif argv[:2] == ["ci", "record-push"]:',
        'elif argv[:2] == ["ci", "record-push"] and "--join-group" in argv:\n'
        '    print("Error: No such option: --join-group", file=sys.stderr)\n'
        '    sys.exit(2)\n'
        'elif argv[:2] == ["ci", "record-push"]:'))
    proc, records = _push(repos, fake_nx)
    assert [bool(_opt(r, "--join-group")) for r in records] == [True, False], "asked with the join, then again without it"
    assert "PUSH_RECORD_NOTE the installed CLI lacks 'nx ci record-push --join-group'" in proc.stderr
    assert "PUSH_RECORD_FAILED" not in proc.stdout + proc.stderr
