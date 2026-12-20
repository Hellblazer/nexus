# SPDX-License-Identifier: AGPL-3.0-or-later
"""scripts/git-push-develop.sh lets a Codex thread claim the push it made (nexus-o5x5r).

A push from a Codex shell has no pusher, so the script (when CODEX_THREAD_ID is set) generates a one-time code, writes its sha256 in
the push record (``--claim-sha256``) and prints the code once, as the last lines it emits, in the ``ci_push_claim`` call the thread
then makes. What the record command does with the option is ``tests/test_ci_record_push_claim.py``; the tool is
``tests/test_ci_push_claim.py``; what the engine makes of the claim is ``OwnerDecisionCodexClaimTest``. Driven like
``test_git_push_develop_sh_record.py``: a real bare origin and an ``nx`` stand-in on PATH, plus an ``od`` stand-in there that fixes the
code to the vector all three languages assert.
"""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

from tests._tmp_root import child_env_with_tmpdir

_NAME = "_git_push_develop_record_helpers"
if _NAME not in sys.modules:
    _spec = importlib.util.spec_from_file_location(_NAME, Path(__file__).with_name("test_git_push_develop_sh_record.py"))
    assert _spec and _spec.loader
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[_NAME] = _mod
    _spec.loader.exec_module(_mod)
_rec = sys.modules[_NAME]

repos, fake_nx = _rec.repos, _rec.fake_nx
_commit, _run, _records, _opt, _calls = _rec._commit, _rec._run, _rec._records, _rec._opt, _rec._calls

CODE = "0123456789abcdef0123456789abcdef"
CODE_SHA256 = "3eb1bd439947eb762998e566ccc2e099c791118b2f40579cc4f7da2b5061b7f9"
MARKER = {"CODEX_THREAD_ID": "019b0000-0000-7000-8000-000000000001"}
OK_UNKNOWN = "PUSH_RECORD_OK 0123456789ab from=unknown stamped"
UNSTAMPED = "PUSH_RECORD_UNSTAMPED the record for 0123456789ab was written with no session stamp (no session): the chain keeps its link, no pusher"
FALLBACK = "PUSH_RECORD_FALLBACK the stamped write failed (503); a minimal record (base, tip, from=unknown) was written"


def _od(nx_dir: Path, body: str) -> None:
    od = nx_dir / "od"
    od.write_text("#!/bin/sh\n" + body)
    od.chmod(0o755)


def _vector_od(nx_dir: Path) -> None:
    _od(nx_dir, "echo ' 01 23 45 67 89 ab cd ef 01 23 45 67 89 ab cd ef'\n")


def _push(repos, fake_nx, *, env: dict | None = None):
    _origin, work = repos
    nx_dir, log = fake_nx
    tip = _commit(work, "a")
    proc = _run(work, tip, nx_dir=nx_dir, log=log, env=env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc, _records(log), tip


def _claim_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("PUSH_CLAIM")]


def _calls_to_claim(text: str) -> list[str]:
    return [line for line in text.splitlines() if "ci_push_claim(base=" in line]


def _unavailable(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("PUSH_CLAIM_UNAVAILABLE")]


def test_the_shared_vector_is_the_published_digest() -> None:
    assert hashlib.sha256(CODE.encode()).hexdigest() == CODE_SHA256


def test_a_codex_push_commits_to_the_code_and_prints_the_call_last(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    proc, (record,), tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    assert _opt(record, "--claim-sha256") == [CODE_SHA256], "the vector's hash, as the Java and Python sides assert it"
    lines = proc.stderr.rstrip("\n").splitlines()
    assert all(l.startswith("PUSH_CLAIM") for l in lines[-4:]), lines[-5:]
    assert not _claim_lines("\n".join(lines[:-4])), "the claim lines are the last four lines the script prints"
    assert any(l.startswith("PUSH_WAIT") for l in lines[:-4]), "after the wait lines, so they are the final thing read"
    intro, delegated, call, wait = lines[-4:]
    assert call == f'PUSH_CLAIM Otherwise, to be named the owner if CI goes red, call it once, now: ci_push_claim(base="nexus-develop", sha="{tip}", code="{CODE}")'
    assert "delegated agent" in delegated and "do not call the tool" in delegated and "hand these lines back" in delegated
    assert "not in your tool list, skip" in delegated, "the delegated clause and the absent tool come before the call"
    assert "no pusher of record" in intro and "goes to the leader" in intro
    assert f"nx ci wait {tip} --branch develop" in wait and "shell tool" in wait and "write_stdin" in wait
    assert "stay in this turn" not in "\n".join(lines).lower(), "no instruction a Codex thread cannot follow"
    assert any(l.startswith("PUSH_WAIT no channel: run as a background command") for l in lines[:-4]), "the generic line is still there"
    assert "PUSH_OK" in proc.stdout.splitlines()[0]


def test_the_code_is_printed_once_and_is_in_no_stdout_no_argv_and_no_file(repos, fake_nx, tmp_path: Path) -> None:
    """TMPDIR is under tmp_path, where the script's own temp files (mktemp) land, and the scan walks all of tmp_path."""
    _vector_od(fake_nx[0])
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    proc, _records_, _tip = _push(repos, fake_nx, env=child_env_with_tmpdir({**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN}, scratch))
    assert proc.stdout.count(CODE) == 0 and proc.stderr.count(CODE) == 1
    assert CODE not in fake_nx[1].read_text(), "no nx call carries the code"
    scanned = [p for p in tmp_path.rglob("*") if p.is_file() and not p.is_symlink()]
    leaked = [str(p) for p in scanned if CODE.encode() in p.read_bytes()]
    assert leaked == [], f"the code reached a file: {leaked}"


@pytest.mark.parametrize("status", [UNSTAMPED, FALLBACK, OK_UNKNOWN])
def test_a_record_with_no_mapped_owner_gets_the_call(repos, fake_nx, status: str) -> None:
    _vector_od(fake_nx[0])
    proc, _r, _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": status})
    assert len(_claim_lines(proc.stderr)) == 4 and len(_calls_to_claim(proc.stderr)) == 1 and not _claim_lines(proc.stdout)
    assert not _unavailable(proc.stderr)


def test_a_record_that_names_its_pusher_prints_nothing(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    proc, _r, _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": "PUSH_RECORD_OK 0123456789ab from=i69 stamped"})
    assert not _claim_lines(proc.stderr + proc.stdout)


@pytest.mark.parametrize("status", ["PUSH_RECORD_FAILED the tuple store could not be opened (the push stands, no record was written)",
                                    "PUSH_RECORD_SKIPPED: nx is not installed"])
def test_a_record_that_was_not_written_says_the_push_cannot_be_claimed_and_prints_no_call(repos, fake_nx, status: str) -> None:
    _vector_od(fake_nx[0])
    proc, _r, _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": status})
    assert len(_unavailable(proc.stderr)) == 1 and not _calls_to_claim(proc.stderr + proc.stdout)
    assert "cannot be claimed" in _unavailable(proc.stderr)[0] and "goes to the leader" in _unavailable(proc.stderr)[0]
    assert proc.stderr.rstrip("\n").splitlines()[-1].startswith("PUSH_CLAIM_UNAVAILABLE"), "it is the last line, as the call is"
    assert CODE not in proc.stdout + proc.stderr


def test_a_failed_record_command_says_the_push_cannot_be_claimed(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    proc, _r, _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_EXIT": "1", "FAKE_NX_RECORD_OUT": "Error: MaxLiveRowsExceeded"})
    assert "PUSH_RECORD_FAILED" in proc.stderr and len(_unavailable(proc.stderr)) == 1 and not _calls_to_claim(proc.stderr)


def test_no_installed_nx_says_the_push_cannot_be_claimed(repos, tmp_path: Path) -> None:
    origin, work = repos
    log = tmp_path / "nx-calls.log"
    a = _commit(work, "a")
    proc = _run(work, "--skip-lock", "claim test", a, nx_dir=None, log=log, env=MARKER)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PUSH_RECORD_SKIPPED" in proc.stderr and len(_unavailable(proc.stderr)) == 1 and not _calls_to_claim(proc.stderr)


def test_no_marker_means_the_record_and_the_output_are_what_they_were(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    proc, (record,), _tip = _push(repos, fake_nx, env={"FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    assert "--claim-sha256" not in record and not _claim_lines(proc.stderr + proc.stdout)


def test_an_empty_marker_is_no_marker(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    proc, (record,), _tip = _push(repos, fake_nx, env={"CODEX_THREAD_ID": "", "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    assert "--claim-sha256" not in record and not _claim_lines(proc.stderr)


@pytest.mark.parametrize("od_body", ["exit 1\n", "echo ' 01 23'\n", "echo 'not hex at all'\n", "echo ' 01 23 45 67 89 ab cd ef 01 23 45 67 89 ab cd e'\n"])
def test_a_failed_or_short_code_generation_makes_no_commitment_and_prints_no_call(repos, fake_nx, od_body: str) -> None:
    _od(fake_nx[0], od_body)
    proc, (record,), _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    assert "--claim-sha256" not in record, "the record is the one an unmarked push writes"
    assert not _calls_to_claim(proc.stderr + proc.stdout) and len(_unavailable(proc.stderr)) == 1


def test_the_real_generator_makes_a_fresh_32_digit_code_each_push(repos, fake_nx) -> None:
    first, (r1,), tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    _origin, work = repos
    nx_dir, log = fake_nx
    log.unlink()
    tip2 = _commit(work, "b")
    second = _run(work, tip2, nx_dir=nx_dir, log=log, env={**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    assert second.returncode == 0, second.stdout + second.stderr
    codes = []
    for proc, record in ((first, r1), (second, _records(log)[0])):
        (line,) = _calls_to_claim(proc.stderr)
        code = line.split('code="')[1].rstrip('")')
        assert len(code) == 32 and set(code) <= set("0123456789abcdef")
        assert _opt(record, "--claim-sha256") == [hashlib.sha256(code.encode()).hexdigest()]
        codes.append(code)
    assert codes[0] != codes[1]


def _nx_lacking(nx_dir: Path, *flags: str) -> None:
    clauses = " or ".join(f'"{f}" in argv' for f in flags)
    (nx_dir / "nx").write_text(_rec.FAKE_NX.replace(
        'elif argv[:2] == ["ci", "record-push"]:',
        f'elif argv[:2] == ["ci", "record-push"] and ({clauses}):\n'
        '    flag = [f for f in argv if f.startswith("--") and f in (%s)][0]\n' % ", ".join(f'"{f}"' for f in flags) +
        '    print(f"Error: No such option: {flag}", file=sys.stderr)\n'
        '    sys.exit(2)\n'
        'elif argv[:2] == ["ci", "record-push"]:'))


def test_an_nx_without_the_option_keeps_the_record_drops_only_that_option_and_says_to_upgrade(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    _nx_lacking(fake_nx[0], "--claim-sha256")
    proc, records, _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    first, second = records
    assert _opt(first, "--claim-sha256") == [CODE_SHA256] and _opt(first, "--join-group") == ["push-train"]
    assert "--claim-sha256" not in second and _opt(second, "--join-group") == ["push-train"], "only the claim option is dropped"
    assert "PUSH_RECORD_NOTE the installed CLI lacks 'nx ci record-push --claim-sha256'" in proc.stderr
    assert "upgrade nx" in proc.stderr and not _calls_to_claim(proc.stderr), "an upgrade note, not the call"
    assert len(_unavailable(proc.stderr)) == 1
    assert "PUSH_RECORD_FAILED" not in proc.stdout + proc.stderr and CODE not in proc.stdout + proc.stderr


def test_an_nx_without_the_join_or_the_claim_writes_the_record_with_neither_in_two_retries(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    _nx_lacking(fake_nx[0], "--join-group", "--claim-sha256")
    proc, records, _tip = _push(repos, fake_nx, env={**MARKER, "FAKE_NX_RECORD_STATUS": OK_UNKNOWN})
    # click names the first unknown option in argv order, and the claim is ahead of the join: it goes first, then the join
    assert len(records) == 3 and [bool(_opt(r, "--claim-sha256")) for r in records] == [True, False, False]
    assert [bool(_opt(r, "--join-group")) for r in records] == [True, True, False]
    assert "lacks 'nx ci record-push --join-group'" in proc.stderr and "lacks 'nx ci record-push --claim-sha256'" in proc.stderr
    assert not _calls_to_claim(proc.stderr) and "PUSH_RECORD_FAILED" not in proc.stdout + proc.stderr


def test_an_nx_that_predates_the_whole_record_command_writes_a_legacy_record_with_no_commitment_and_no_call(repos, fake_nx) -> None:
    _vector_od(fake_nx[0])
    (fake_nx[0] / "nx").write_text(_rec.FAKE_NX.replace(
        'elif argv[:2] == ["ci", "record-push"]:',
        'elif argv[:2] == ["ci", "record-push"]:\n'
        '    print("Error: No such command \'record-push\'.", file=sys.stderr)\n'
        '    sys.exit(2)\n'
        'elif False:'))
    proc, _records_, _tip = _push(repos, fake_nx, env=MARKER)
    legacy = [c for c in _calls(fake_nx[1]) if c[:3] == ["tuple", "out", "board/ci/nexus-develop--push"]]
    assert len(legacy) == 1 and CODE_SHA256 not in " ".join(legacy[0]) and "claim" not in " ".join(legacy[0])
    assert not _calls_to_claim(proc.stderr + proc.stdout) and len(_unavailable(proc.stderr)) == 1 and "PUSH_RECORD_LEGACY" in proc.stdout
