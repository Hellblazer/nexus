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

import pytest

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

JOINED = "PUSH_GROUP_JOINED push-train i69 (on the roster: a red whose earliest suspect is yours comes to you; reconnect /mcp to load the group's aura)"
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


_REAL_COMMAND = """\
import sys
sys.path.insert(0, {src!r})
from click.testing import CliRunner
from nexus import ci_ack
from nexus.commands import ci_cmd


class Store:
    def out(self, subspace, keys, dims, body=None, *, nonce=None):
        return "t" * 64


def no_engine():
    raise AssertionError("the engine must not be asked about a bad group name")


ci_ack.own_identity = lambda: "i69"
ci_cmd._store = lambda: Store()
ci_cmd._groups_client = no_engine
result = CliRunner().invoke(ci_cmd.ci_group, ["record-push", *sys.argv[1:]])
sys.stdout.write(result.stdout)
sys.stderr.write(result.stderr)
sys.exit(result.exit_code)
"""


def test_a_bad_group_name_in_the_environment_still_gets_the_record_written(repos, fake_nx, tmp_path) -> None:
    """The script hands NX_PUSH_GROUP on as it is and the REAL ``ci record-push`` (in-process, over a fake store and no engine)
    judges it after the record: the record is not lost to a typo, and the join is one warning line."""
    nx_dir, log = fake_nx
    helper = tmp_path / "real_record_push.py"
    helper.write_text(_REAL_COMMAND.format(src=str(_rec.REPO_ROOT / "src")))
    (nx_dir / "nx").write_text(_rec.FAKE_NX.replace(
        'elif argv[:2] == ["ci", "record-push"]:',
        'elif argv[:2] == ["ci", "record-push"] and "--join-group" in argv:\n'
        f'    os.execv({sys.executable!r}, [{sys.executable!r}, {str(helper)!r}] + argv[2:])\n'
        'elif argv[:2] == ["ci", "record-push"]:'))
    proc, records = _push(repos, fake_nx, env={"NX_PUSH_GROUP": "not a group"})
    (record,) = records
    assert _opt(record, "--join-group") == ["not a group"], "the script does not rewrite or drop the value"
    assert "PUSH_RECORD_FAILED" not in proc.stdout + proc.stderr, proc.stdout + proc.stderr
    assert any(line.startswith("PUSH_GROUP_JOIN_FAILED not_a_group: not a group name") for line in proc.stdout.splitlines()), proc.stdout
    assert proc.stdout.splitlines()[0].startswith("PUSH_OK ")


def test_a_not_joined_note_goes_to_stderr_only(repos, fake_nx) -> None:
    note = "PUSH_GROUP_NOT_JOINED push-train: there is no such group (no group joins this push)"
    proc, _records_ = _push(repos, fake_nx, env={"FAKE_NX_RECORD_STATUS": f"PUSH_RECORD_OK 0123456789ab from=i69 stamped\n{note}"})
    assert note in proc.stderr.splitlines() and "PUSH_GROUP_NOT_JOINED" not in proc.stdout


def test_a_skipped_join_line_is_shown_like_the_other_status_lines(repos, fake_nx) -> None:
    line = "PUSH_GROUP_JOIN_SKIPPED push-train: the record took 9s, and the join starts only inside 5s (the push stands)"
    proc, _records_ = _push(repos, fake_nx, env={"FAKE_NX_RECORD_STATUS": f"PUSH_RECORD_OK 0123456789ab from=i69 stamped\n{line}"})
    assert line in proc.stdout.splitlines() and line in proc.stderr.splitlines()


# ── an installed nx without --join-group, on a push that carries overrides ─────────────────────────────────────────────────

def _checks_module():
    name = "_git_push_develop_checks_helpers"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("test_git_push_develop_sh_checks.py"))
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return sys.modules[name]


_checks = _checks_module()
armed = _checks.armed


@pytest.mark.parametrize("refusal", ["Error: No such option: --join-group", "Error: No such option '--join-group'."])
def test_the_fallback_without_the_join_keeps_the_skips_of_the_push(armed, fake_nx, refusal: str) -> None:
    """A push that overrides a check carries ``--skip``; an installed nx that has it but not ``--join-group`` (worded either way by
    click) must write the record again WITH the skip and without the join, not drop the override the way the older fallback does."""
    origin, work = armed
    nx_dir, log = fake_nx
    (nx_dir / "nx").write_text(_rec.FAKE_NX.replace(
        'elif argv[:2] == ["ci", "record-push"]:',
        'elif argv[:2] == ["ci", "record-push"] and "--join-group" in argv:\n'
        f'    print({refusal!r}, file=sys.stderr)\n'
        '    sys.exit(2)\n'
        'elif argv[:2] == ["ci", "record-push"]:'))
    sha = _checks._commit_paths(work, "big", {"tests/test_big.py": "x = 1\n" * 1001})
    proc = _checks._push(work, fake_nx, "--skip-file-size", "split lands in the next push, nexus-xyz", sha)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    first, second = _records(log)
    assert _opt(first, "--join-group") == ["push-train"] and _opt(first, "--skip") == ["file-size=split lands in the next push, nexus-xyz"]
    assert "--join-group" not in second, "the retry drops the join"
    assert _opt(second, "--skip") == ["file-size=split lands in the next push, nexus-xyz"], "and keeps the override"
    assert "PUSH_RECORD_NOTE the installed CLI lacks 'nx ci record-push --join-group'" in proc.stderr
    assert "lacks 'nx ci record-push --skip'" not in proc.stderr, "the older fallback did not fire"
    assert "PUSH_RECORD_FAILED" not in proc.stdout + proc.stderr
