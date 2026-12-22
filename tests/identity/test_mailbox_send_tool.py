# SPDX-License-Identifier: AGPL-3.0-or-later
"""RDR-253 Step 5: the ``mailbox_send`` TOOL consults the alias route and reports what it found.

``tests/identity/test_mail_addressing.py`` pins ``resolve_send``; this pins the wiring in ``nexus.mcp.core``:
the alias and session-index lookups are built and passed through, a retired alias's notice reaches the result under
``notice``, a 410 becomes the tool's refusal with nothing written, an unnoticed send has no ``notice`` key, and a send
to a session id is refused naming the identity (RDR-253 Phase 2). Engine-free: the tuple store is a recorder and the
alias route a stand-in.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from nexus.identity.bind_client import IdentityApiError
from nexus.mcp import core

OLD_SESSION = "11111111-2222-4333-8444-555555555555"
SENDER = "22222222-2222-4333-8444-555555555555"


@dataclass
class _Tuples:
    written: list[tuple[str, dict[str, str], dict[str, str], str]] = field(default_factory=list)

    def out(self, subspace: str, keys: dict[str, str], dims: dict[str, str], body: str, nonce: str) -> str:
        self.written.append((subspace, keys, dims, body))
        return f"tuple-{len(self.written)}"


@dataclass
class _Records:
    """The engine's identity records as ``IdentityClient.show`` answers them: every id is known except those in
    ``unknown``; ``failure`` makes the read itself fail."""

    unknown: set[str] = field(default_factory=set)
    asked: list[str] = field(default_factory=list)
    failure: Exception | None = None
    built: list[dict[str, Any]] = field(default_factory=list)  # the keyword arguments each lookup was built with

    def show(self, identity: str) -> dict[str, Any]:
        self.asked.append(identity)
        if self.failure is not None:
            raise self.failure
        if identity in self.unknown:
            raise IdentityApiError(404, "unknown_identity", f"no identity {identity}")
        return {"id": identity, "state": "unheld"}


@pytest.fixture
def records() -> _Records:
    return _Records()


@pytest.fixture
def wired(monkeypatch: pytest.MonkeyPatch, records: _Records):
    tuples = _Tuples()
    asked: list[str] = []
    answers: dict[str, Any] = {}
    sessions: dict[str, str] = {}

    def alias(name: str) -> dict[str, Any]:
        asked.append(name)
        answer = answers[name]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def session(sid: str) -> dict[str, Any]:
        if sid not in sessions:
            raise IdentityApiError(404, "unknown_session", "no such session")
        return {"identity": sessions[sid]}

    monkeypatch.setattr(core, "identity_alias_lookup", lambda: alias)
    monkeypatch.setattr(core, "identity_session_lookup", lambda: session)
    monkeypatch.setattr(core, "identity_record_lookup", lambda **kw: (records.built.append(kw), records.show)[1])
    monkeypatch.setattr(core, "resolve_default_sender", lambda: SENDER)
    monkeypatch.setattr(core, "_t2_index_write", lambda fn, op="": fn(type("Db", (), {"tuples": tuples})()))
    return tuples, asked, answers, sessions


def test_a_name_goes_through_the_alias_route_and_a_plain_send_has_no_notice_key(wired) -> None:
    tuples, asked, answers, _sessions = wired
    answers["marginalia"] = {"identity": "i12", "identity_state": "live", "state": "live"}
    result = core.mailbox_send("marginalia", body="hi")
    assert asked == ["marginalia"], "the tool consulted alias/<name>"
    assert result == {"tuple_id": "tuple-1", "to": "i12", "address_kind": "identity", "from": SENDER}
    assert tuples.written[0][0] == "mailbox/i12"


def test_a_retired_alias_in_its_grace_delivers_and_the_notice_reaches_the_result(wired) -> None:
    tuples, _asked, answers, _sessions = wired
    notice = "renamed to lindy; this name resolves until 2026-11-22"
    answers["linda"] = {"identity": "i9", "identity_state": "live", "state": "retired", "notice": notice}
    result = core.mailbox_send("linda", body="hi")
    assert result["notice"] == notice and result["to"] == "i9" and "error" not in result
    assert tuples.written and tuples.written[0][0] == "mailbox/i9"


def test_a_gone_alias_is_the_tools_refusal_and_writes_nothing(wired) -> None:
    tuples, _asked, answers, _sessions = wired
    answers["linda"] = IdentityApiError(410, "renamed", "renamed to lindy on 2026-11-15")
    result = core.mailbox_send("linda", body="hi")
    assert "renamed to lindy on 2026-11-15" in result["error"]
    assert tuples.written == []


def test_a_session_id_is_refused_naming_the_identity_and_writes_nothing(wired) -> None:
    tuples, _asked, _answers, sessions = wired
    sessions[OLD_SESSION] = "i12"
    result = core.mailbox_send(OLD_SESSION, body="hi")
    assert "is a session id" in result["error"] and "send to i12" in result["error"] and "mailbox/i12" in result["error"]
    assert tuples.written == []


def test_a_session_id_the_index_cannot_place_is_refused_and_writes_nothing(wired) -> None:
    tuples, *_ = wired
    result = core.mailbox_send(OLD_SESSION, body="hi")
    assert "is a session id" in result["error"] and "identity id" in result["error"]
    assert tuples.written == []


def test_a_name_no_seat_holds_is_refused_and_writes_nothing(wired) -> None:
    """The directory is gone: a display name only an ephemeral holds reaches nobody, by id alone."""
    tuples, _asked, answers, _sessions = wired
    answers["scratch42"] = IdentityApiError(404, "unknown_name", "no seat has been named scratch42")
    result = core.mailbox_send("scratch42", body="hi")
    assert "no seat is named 'scratch42'" in result["error"] and "ephemeral identity by its id only" in result["error"]
    assert tuples.written == []
    assert core.mailbox_send("i31", body="hi")["to"] == "i31"


def test_an_agent_id_is_mailed_in_its_own_mailbox(wired) -> None:
    tuples, *_ = wired
    result = core.mailbox_send("a0123456789abcdef", body="hi")
    assert (result["to"], result["address_kind"]) == ("a0123456789abcdef", "agent")
    assert tuples.written[0][0] == "mailbox/a0123456789abcdef"


def test_a_reply_to_a_default_from_message_from_a_bound_sender_reaches_the_senders_identity_mailbox(
    wired, monkeypatch, tmp_path,
) -> None:
    """RDR-253 Phase 2: the default ``from`` of a bound sender is its identity, so the recipient's reply (``to`` =
    that ``from``) lands in ``mailbox/<sender identity>``. With a session-id ``from`` the same reply is refused."""
    import nexus.tuple_directory as td  # noqa: PLC0415

    tuples, _asked, answers, sessions = wired
    answers["bob"] = {"identity": "i7", "identity_state": "live", "state": "live"}
    sessions[SENDER] = "i12"
    # the real default-from chain; only the sender's token-file identity is stubbed
    monkeypatch.setattr(td, "_own_identity", lambda _sd, _pid: "i12")
    monkeypatch.setattr(core, "resolve_default_sender", lambda: td.resolve_default_sender(state_dir=tmp_path, claude_pid=4242))

    sent = core.mailbox_send("bob", body="question")
    assert sent["from"] == "i12", sent
    assert tuples.written[-1][0] == "mailbox/i7"

    reply_to = tuples.written[-1][2]["from"]  # what the recipient reads in the row, and answers to
    reply = core.mailbox_send(reply_to, body="answer", from_address="a0123456789abcdef")
    assert reply["to"] == "i12" and reply["address_kind"] == "identity", reply
    assert tuples.written[-1][0] == "mailbox/i12"

    # and the unbound sender's session-id `from` is what that reply could not have reached
    refused = core.mailbox_send(SENDER, body="answer", from_address="a0123456789abcdef")
    assert "is a session id" in refused["error"] and "i12" in refused["error"]


def test_an_identity_the_engine_has_no_record_of_is_refused_and_writes_nothing(wired, records: _Records) -> None:
    """nexus-6n1kh: the refusal names the target; an identity the engine knows is delivered, held or not."""
    tuples, *_ = wired
    records.unknown.add("i999")
    result = core.mailbox_send("i999", body="hi")
    assert "tuple_id" not in result
    assert "i999" in result["error"] and "no record" in result["error"] and "nothing was sent" in result["error"]
    assert tuples.written == []
    assert core.mailbox_send("i12", body="hi")["to"] == "i12"
    assert records.asked == ["i999", "i12"]


def test_only_an_identity_id_is_looked_up(wired, records: _Records) -> None:
    """A name resolves through its alias (known by construction) and an agent id has no record: neither asks."""
    _tuples, _asked, answers, _sessions = wired
    answers["marginalia"] = {"identity": "i12", "identity_state": "live", "state": "live"}
    assert core.mailbox_send("marginalia", body="hi")["to"] == "i12"
    assert core.mailbox_send("a0123456789abcdef", body="hi")["address_kind"] == "agent"
    assert records.asked == []


def test_a_lookup_that_fails_lets_the_send_through(wired, records: _Records) -> None:
    tuples, *_ = wired
    records.failure = IdentityApiError(404, None, "Not Found")  # an engine without the route
    assert core.mailbox_send("i999", body="hi")["to"] == "i999"
    records.failure = TimeoutError("slow")
    assert core.mailbox_send("i998", body="hi")["to"] == "i998"
    assert [w[0] for w in tuples.written] == ["mailbox/i999", "mailbox/i998"]


def test_the_send_builds_its_record_lookup_with_the_short_bound(wired, records: _Records) -> None:
    """nexus-6n1kh: a check must not wait the client's default 10 s. Dropping ``timeout=`` at the call site fails here."""
    from nexus.identity.bind_client import DEFAULT_TIMEOUT_S  # noqa: PLC0415
    from nexus.tuple_directory import RECORD_LOOKUP_TIMEOUT_S  # noqa: PLC0415

    assert RECORD_LOOKUP_TIMEOUT_S < DEFAULT_TIMEOUT_S
    core.mailbox_send("i12", body="hi")
    assert records.built == [{"timeout": RECORD_LOOKUP_TIMEOUT_S}]


def test_the_reply_builds_its_record_and_session_lookups_with_the_short_bound(monkeypatch, records: _Records) -> None:
    """The same for ``tuple_ack``'s reply check: the record lookup for an identity target, the session lookup for a session
    id. Each refuses before the ack, so no engine is needed."""
    from nexus.tuple_directory import RECORD_LOOKUP_TIMEOUT_S  # noqa: PLC0415

    sessions: list[dict[str, Any]] = []
    records.unknown.add("i5")
    monkeypatch.setenv("NX_T1_SESSION_ID", SENDER)
    monkeypatch.setattr(core, "identity_record_lookup", lambda **kw: (records.built.append(kw), records.show)[1])
    monkeypatch.setattr(core, "identity_session_lookup", lambda **kw: (sessions.append(kw), lambda _sid: {})[1])

    def reply(address: str) -> dict[str, Any]:
        return {"subspace": f"mailbox/{address}", "keys": {"to": address}, "body": "x"}

    bound = {"timeout": RECORD_LOOKUP_TIMEOUT_S}
    assert "no record" in core.tuple_ack("claim-1", "me", reply=reply("i5"))
    assert records.built == [bound] and sessions == [bound]
    assert "is a session id" in core.tuple_ack("claim-1", "me", reply=reply(OLD_SESSION))
    assert records.built == [bound, bound] and sessions == [bound, bound]
