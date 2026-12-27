# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every refusal a lapsed identity token brings names ``nx identity renew`` (nexus-m1e8q).

Two shapes. The client finds no token it may send and would say the process holds no identity: then it names the
identity whose token ran out. Or the engine answers ``403 identity_token_required``. Tenant-free: a real token file, the
real CLI and a fake engine.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from nexus import ci_ack, ci_push_gate, groups
from nexus.cli import main
from nexus.commands import ci_cmd, group_cmd
from nexus.identity import scratch_scope, token_header, work
from nexus.identity.bind_client import NO_TOKEN_ADVICE, IdentityApiError, seat_refusal_message
from nexus.identity.refusal import lapsed_reason
from nexus.identity.token_file import TokenFile, write_token_file
from tests.test_identity_cmd import Box

RENEW = "`! nx identity renew`"
EXPIRED = "the identity token of i5 has expired"


@pytest.fixture()
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


@pytest.fixture()
def holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """``holds(expires_at, token)``: this process, under a Claude one, has a token file naming i5 with that token."""
    path = tmp_path / "i5.token"
    monkeypatch.delenv("NX_IDENTITY_TOKEN", raising=False)
    monkeypatch.delenv("NX_MCP_HOST", raising=False)
    monkeypatch.setattr(token_header, "_PROCESS_RECORD", None)
    monkeypatch.setattr(token_header, "token_file_path", lambda: path)
    monkeypatch.setattr(token_header, "_ancestor", lambda: (5, tmp_path))   # has_claude_ancestor runs for real over it

    def write(expires_at: float, token: str = "tok") -> None:
        write_token_file(path, TokenFile(identity="i5", generation=1, token=token, expires_at=expires_at,
                                         session_id="sid-5", pid=5, started_at=5000, proc_start=None))

    return write


@pytest.mark.parametrize("verb", ["register", "forget", "done"])
def test_work_verbs_say_the_token_ran_out_and_still_exit_zero(box: Box, holds, verb: str) -> None:
    holds(1.0)
    result = box.run("work", verb, "--kind", "tmux", "--ref", "s1")
    assert result.exit_code == 0, result.output
    # lab-remote shows the last line, cut at 200 characters: the command has to be inside it
    line = result.output.strip().splitlines()[-1]
    assert EXPIRED in line[:200] and RENEW in line[:200] and "nothing " in line, result.output
    assert box.engine.ids_called("put_work") == []


def test_work_done_for_a_named_identity_the_engine_refuses_names_renew(box: Box, holds, monkeypatch) -> None:
    holds(1.0)

    def refused(*_a, **_k):
        raise IdentityApiError(403, "identity_token_required", "a write to the state of i5 needs an identity token")

    monkeypatch.setattr(work, "of", lambda *_a: [work.Work("i5", "tmux", "s1", work.RUNNING)])
    monkeypatch.setattr(work, "register", refused)
    result = box.run("work", "done", "--kind", "tmux", "--ref", "s1", "--identity", "i5")
    assert result.exit_code != 0 and RENEW in result.output, result.output


def test_a_group_write_and_an_ack_say_the_token_ran_out(holds) -> None:
    holds(1.0)
    with pytest.raises(groups.NoIdentityError) as group:
        groups.own_identity_id()
    assert EXPIRED in str(group.value) and RENEW in str(group.value)
    with pytest.raises(ValueError) as ack:
        ci_ack.stamp_ack_from("board/ci/abc--owner", {"kind": "ack"})
    assert EXPIRED in str(ack.value) and RENEW in str(ack.value)


def test_identity_scratch_and_identity_notes_say_the_token_ran_out(holds) -> None:
    holds(1.0)
    with pytest.raises(scratch_scope.IdentityScopeError) as scratch:
        scratch_scope.scope_owner(client=None)
    assert EXPIRED in str(scratch.value) and RENEW in str(scratch.value)
    notes = CliRunner().invoke(main, ["memory", "list", "--mine"])
    assert notes.exit_code != 0 and EXPIRED in notes.output and RENEW in notes.output, notes.output


def test_a_seat_call_that_sent_no_token_names_renew(holds) -> None:
    holds(1.0)
    said = seat_refusal_message(IdentityApiError(403, "identity_token_required", "no token"))
    assert said.startswith(NO_TOKEN_ADVICE) and RENEW in said


@pytest.mark.parametrize("extra", [(), ("--not-mine", "--note", "not my push")], ids=["ack", "not-mine"])
def test_nx_ci_ack_says_the_token_ran_out(holds, extra: tuple[str, ...]) -> None:
    holds(1.0)
    result = CliRunner().invoke(main, ["ci", "ack", "a" * 40, "--base", "nexus-develop", *extra])
    assert result.exit_code == 1, result.output
    assert EXPIRED in result.output and RENEW in result.output, result.output


def test_the_push_gate_says_the_token_ran_out_when_it_holds_the_push(holds, monkeypatch: pytest.MonkeyPatch) -> None:
    holds(1.0)
    monkeypatch.setattr(ci_cmd, "_store", lambda: None)
    monkeypatch.setattr(ci_push_gate, "check",
                        lambda _store, _base, _identity: ci_push_gate.Verdict(refuse=True, owner="i9", sha="abc1234"))
    result = CliRunner().invoke(main, ["ci", "check-hold", "--base", "nexus-develop"])
    assert result.exit_code == 13 and "PUSH_REFUSED_DEVELOP_RED" in result.output, result.output
    assert EXPIRED in result.output and RENEW in result.output, result.output


def test_a_group_write_the_engine_refuses_for_want_of_a_token_names_renew(holds) -> None:
    holds(time.time() + 3600.0)                          # the client has a token to send; the engine will not take it

    class Refusing:
        def disband(self, _name: str):
            raise groups.GroupsError(403, "identity_token_required", "a group write needs an identity token")

    env = group_cmd.GroupEnv(client=Refusing(), caller=lambda: "i5", tuples=lambda: None)
    result = CliRunner().invoke(group_cmd.group_group, ["disband", "train"], obj={"group_env": env})
    assert result.exit_code == 1 and "needs an identity token" in result.output and RENEW in result.output, result.output


def test_a_seat_verb_the_engine_refuses_for_want_of_a_token_names_renew(box: Box, holds, monkeypatch) -> None:
    holds(time.time() + 3600.0)

    def refused(*_a, **_k):
        raise IdentityApiError(403, "identity_token_required", "a rename needs an identity token")

    monkeypatch.setattr(box.engine, "rename", refused)
    result = box.run("rename", "alpha", "beta")
    assert result.exit_code == 1 and "a rename needs an identity token" in result.output, result.output
    assert RENEW in result.output, result.output


def test_a_live_token_no_token_and_no_file_are_not_called_expired(holds) -> None:
    assert lapsed_reason() is None                       # no file
    holds(time.time() + 3600.0)
    assert lapsed_reason() is None                       # live
    holds(1.0, token="")
    assert lapsed_reason() is None                       # an engine that issues no tokens
    holds(1.0)
    assert lapsed_reason() is not None


@pytest.mark.parametrize("variable", ["NX_IDENTITY_TOKEN", "NX_MCP_HOST"])
def test_renew_is_not_named_where_it_cannot_help(holds, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, variable: str) -> None:
    """A delegated child (renew refuses it) and a Codex server (no Claude process for renew to act for)."""
    holds(1.0)
    monkeypatch.setenv(variable, str(tmp_path / "i5.token") if variable == "NX_IDENTITY_TOKEN" else "codex")
    assert lapsed_reason() is None
    assert RENEW not in seat_refusal_message(IdentityApiError(403, "identity_token_required", "no token"))
