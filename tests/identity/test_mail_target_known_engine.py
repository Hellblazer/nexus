# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-6n1kh; nexus-7zu1h; src/nexus/tuple_directory.py; src/nexus/mcp/core.py; service/src/main/java/dev/nexus/service/http/IdentityFence.java; service/src/main/java/dev/nexus/service/http/TupleHandler.java
"""A reply or a send to an identity the engine has no record of is refused, against a real engine (nexus-6n1kh).

``tuple_ack`` with ``reply`` to ``mailbox/i999`` used to consume the request and write a row nobody could read; the
sender's ``mailbox_send`` to the same id wrote one too. The refusal comes before the write, names the target and says
what to do next; for ``tuple_ack`` it comes before the ack, so the request stays claimed and ackable. An identity the
engine knows but nobody holds (a seat) and an agent id (which has no record) are still reachable. The engine makes the
same refusal for every writer (nexus-7zu1h), so a client check that cannot run (the lookup fails, or an engine without
the route) no longer lets mail to an unknown identity through, and raw ``tuple_out`` is refused too; a known identity
still gets its mail.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest

from nexus.identity.bind_client import IdentityApiError, IdentityClient, IdentityUnavailableError
from nexus.mcp import core
from nexus.mcp.core import mailbox_send, tuple_ack, tuple_in, tuple_out, tuple_rd, tuple_stats

UNKNOWN = "i987654321"


def _uniq(label: str) -> str:
    return f"{label}-{uuid.uuid4().hex[:10]}"


#: A client check that cannot run, in the four ways it can.
_CHECK_FAILURES = [
    IdentityUnavailableError("ConnectError: refused"),
    IdentityApiError(404, None, "Not Found"),  # an engine without the identity routes answers a bare 404
    IdentityApiError(503, "unavailable", "engine busy"),
    TimeoutError("lookup took too long"),
]
_CHECK_FAILURE_IDS = ["unreachable", "route-missing", "engine-error", "timeout"]


def _fails_with(failure: Exception):
    def _fails(_identity: str):
        raise failure

    return _fails


@pytest.fixture
def seat(t2_service_env) -> Iterator[str]:
    """An identity the engine knows and nobody holds: a seat, never bound."""
    client = IdentityClient.from_config()
    try:
        yield client.create_seat(_uniq("mailtarget"))["id"]
    finally:
        client.close()


@pytest.fixture
def sender(t2_service_env, monkeypatch) -> str:
    session = str(uuid.uuid4())
    monkeypatch.setenv("NX_T1_SESSION_ID", session)
    return session


def _claimed_request() -> tuple[str, str]:
    """A request in a mailbox of its own, claimed: ``(claim_id, claimant)``."""
    addr = _uniq("asker")
    tuple_out(f"mailbox/{addr}", {"to": addr}, {"from": "requester"}, "please answer", nonce=_uniq("nonce"))
    claimant = _uniq("claimant")
    claim = tuple_in(f"mailbox/{addr}", {"to": addr}, claimant=claimant, lease_s=600)
    assert claim is not None
    return claim["claim_id"], claimant


def _reply_to(address: str) -> dict:
    return {"subspace": f"mailbox/{address}", "keys": {"to": address}, "dims": {"kind": "ack"}, "body": "the answer"}


class TestSend:
    def test_a_send_to_an_identity_the_engine_does_not_know_is_refused_and_writes_nothing(self, sender) -> None:
        result = mailbox_send(UNKNOWN, body="hello")
        assert "tuple_id" not in result
        assert UNKNOWN in result["error"] and "no record" in result["error"] and "nothing was sent" in result["error"]
        assert tuple_stats(f"mailbox/{UNKNOWN}")["total"] == 0

    def test_a_send_to_a_known_identity_nobody_holds_is_delivered(self, sender, seat) -> None:
        result = mailbox_send(seat, body="hello")
        assert "error" not in result and result["to"] == seat
        assert [r["body"] for r in tuple_rd(f"mailbox/{seat}", {"to": seat})] == ["hello"]

    def test_a_send_to_an_agent_id_is_delivered(self, sender) -> None:
        agent = "a" + uuid.uuid4().hex[:16]
        result = mailbox_send(agent, body="hello")
        assert "error" not in result and result["address_kind"] == "agent"
        assert tuple_stats(f"mailbox/{agent}")["total"] == 1

    @pytest.mark.parametrize("failure", _CHECK_FAILURES, ids=_CHECK_FAILURE_IDS)
    def test_a_check_that_cannot_run_meets_the_engines_refusal_of_an_unknown_identity(
        self, sender, monkeypatch, failure,
    ) -> None:
        monkeypatch.setattr(core, "identity_record_lookup", lambda **_kw: _fails_with(failure))
        result = mailbox_send(UNKNOWN, body="hello")
        assert "tuple_id" not in result and "unknown_identity" in result["error"], result
        assert tuple_stats(f"mailbox/{UNKNOWN}")["total"] == 0

    @pytest.mark.parametrize("failure", _CHECK_FAILURES, ids=_CHECK_FAILURE_IDS)
    def test_a_check_that_cannot_run_lets_a_send_to_a_known_identity_through(
        self, sender, seat, monkeypatch, failure,
    ) -> None:
        monkeypatch.setattr(core, "identity_record_lookup", lambda **_kw: _fails_with(failure))
        result = mailbox_send(seat, body="hello")
        assert "error" not in result and result["to"] == seat
        assert tuple_stats(f"mailbox/{seat}")["total"] == 1


class TestReply:
    def test_a_reply_to_an_unknown_identity_is_refused_before_the_ack_and_the_request_stays_claimed(self, sender) -> None:
        claim_id, claimant = _claimed_request()
        msg = tuple_ack(claim_id, claimant, reply=_reply_to(UNKNOWN))
        assert msg.startswith("Error"), msg
        assert UNKNOWN in msg and "no record" in msg
        assert "did not ack" in msg and "corrected reply, or with none" in msg
        assert "still claimed" not in msg  # the engine has not been asked about the claim: the message says only what this call did
        assert tuple_stats(f"mailbox/{UNKNOWN}")["total"] == 0  # nothing was written
        # The claim is still ours and ackable: nothing was consumed by the refusal.
        assert tuple_ack(claim_id, claimant).startswith("Acked claim")

    def test_the_claim_takes_a_corrected_reply_after_a_refusal(self, sender, seat) -> None:
        claim_id, claimant = _claimed_request()
        assert tuple_ack(claim_id, claimant, reply=_reply_to(UNKNOWN)).startswith("Error")
        msg = tuple_ack(claim_id, claimant, reply=_reply_to(seat))
        assert msg.startswith("Acked claim") and "with reply" in msg
        assert [r["body"] for r in tuple_rd(f"mailbox/{seat}", {"to": seat})] == ["the answer"]

    def test_a_reply_to_a_known_identity_nobody_holds_is_written(self, sender, seat) -> None:
        claim_id, claimant = _claimed_request()
        msg = tuple_ack(claim_id, claimant, reply=_reply_to(seat))
        assert msg.startswith("Acked claim") and "with reply" in msg
        assert tuple_stats(f"mailbox/{seat}")["total"] == 1

    def test_a_reply_to_an_agent_id_is_written(self, sender) -> None:
        agent = "a" + uuid.uuid4().hex[:16]
        claim_id, claimant = _claimed_request()
        assert "with reply" in tuple_ack(claim_id, claimant, reply=_reply_to(agent))
        assert tuple_stats(f"mailbox/{agent}")["total"] == 1

    def test_a_reply_to_a_session_id_is_refused_before_the_ack_and_the_claim_is_still_ackable(self, sender) -> None:
        """Nothing reads ``mailbox/<session id>`` (the drain hook, the channel waiter, ``nx tuple wait`` and the Codex wake
        read the identity mailbox only), so a reply there is always lost. The index does not know this session, so the
        refusal is the plain text."""
        session = str(uuid.uuid4())
        claim_id, claimant = _claimed_request()
        msg = tuple_ack(claim_id, claimant, reply=_reply_to(session))
        assert msg.startswith("Error"), msg
        assert session in msg and "is a session id" in msg and "identity id" in msg
        assert "did not ack" in msg and "corrected reply, or with none" in msg
        assert tuple_stats(f"mailbox/{session}")["total"] == 0
        assert tuple_ack(claim_id, claimant).startswith("Acked claim")

    def test_a_reply_to_a_plain_name_is_still_written(self, sender) -> None:
        name = _uniq("seat-name")
        claim_id, claimant = _claimed_request()
        assert "with reply" in tuple_ack(claim_id, claimant, reply=_reply_to(name))
        assert tuple_stats(f"mailbox/{name}")["total"] == 1

    @pytest.mark.parametrize("keys", ["to=i5", ["to", "i5"], 7], ids=["string", "list", "number"])
    def test_keys_that_are_not_an_object_come_back_as_the_ordinary_error_and_the_claim_stays_ackable(
        self, sender, keys,
    ) -> None:
        # a plain name: the unknown-identity check does not answer first, so the keys themselves are what is refused
        claim_id, claimant = _claimed_request()
        msg = tuple_ack(claim_id, claimant, reply={"subspace": f"mailbox/{_uniq('seat-name')}", "keys": keys, "body": "x"})
        assert msg.startswith("Error") and "reply.keys must be an object" in msg, msg
        assert tuple_ack(claim_id, claimant).startswith("Acked claim")

    def test_dims_that_are_not_an_object_are_refused_and_the_claim_stays_ackable(self, sender) -> None:
        claim_id, claimant = _claimed_request()
        name = _uniq("seat-name")
        msg = tuple_ack(claim_id, claimant, reply={"subspace": f"mailbox/{name}", "keys": {"to": name}, "dims": "kind=ack", "body": "x"})
        assert msg.startswith("Error") and "has no attribute" not in msg and "object" in msg, msg
        assert tuple_ack(claim_id, claimant).startswith("Acked claim")

    def test_a_reply_to_a_plain_address_asks_the_engine_nothing(self, sender, monkeypatch) -> None:
        asked: list[str] = []
        monkeypatch.setattr(core, "identity_record_lookup", lambda **_kw: lambda identity: asked.append(identity))
        claim_id, claimant = _claimed_request()
        assert "with reply" in tuple_ack(claim_id, claimant, reply=_reply_to(_uniq("plain")))
        assert asked == []

    def test_a_plain_ack_asks_the_engine_nothing(self, sender, monkeypatch) -> None:
        asked: list[str] = []
        monkeypatch.setattr(core, "identity_record_lookup", lambda **_kw: lambda identity: asked.append(identity))
        claim_id, claimant = _claimed_request()
        assert tuple_ack(claim_id, claimant).startswith("Acked claim")
        assert asked == []

    @pytest.mark.parametrize("failure", _CHECK_FAILURES, ids=_CHECK_FAILURE_IDS)
    def test_a_check_that_cannot_run_meets_the_engines_refusal_and_the_claim_stays_ackable(
        self, sender, monkeypatch, failure,
    ) -> None:
        monkeypatch.setattr(core, "identity_record_lookup", lambda **_kw: _fails_with(failure))
        claim_id, claimant = _claimed_request()
        msg = tuple_ack(claim_id, claimant, reply=_reply_to(UNKNOWN))
        assert msg.startswith("Error") and "unknown_identity" in msg, msg
        assert tuple_stats(f"mailbox/{UNKNOWN}")["total"] == 0
        assert tuple_ack(claim_id, claimant).startswith("Acked claim")  # the engine refused before the ack

    @pytest.mark.parametrize("failure", _CHECK_FAILURES, ids=_CHECK_FAILURE_IDS)
    def test_a_check_that_cannot_run_lets_a_reply_to_a_known_identity_through(
        self, sender, seat, monkeypatch, failure,
    ) -> None:
        monkeypatch.setattr(core, "identity_record_lookup", lambda **_kw: _fails_with(failure))
        claim_id, claimant = _claimed_request()
        assert "with reply" in tuple_ack(claim_id, claimant, reply=_reply_to(seat))
        assert tuple_stats(f"mailbox/{seat}")["total"] == 1


class TestEngineRefusesEveryWriter:
    """The engine's refusal (nexus-7zu1h) covers the writers the client check does not: raw ``tuple_out`` in both
    modes. Nothing is stored."""

    def test_a_raw_out_to_an_unknown_identity_is_refused_and_writes_nothing(self, sender) -> None:
        msg = tuple_out(f"mailbox/{UNKNOWN}", {"to": UNKNOWN}, {"from": "raw"}, "lost", nonce=_uniq("nonce"))
        assert msg.startswith("Error") and "unknown_identity" in msg, msg
        assert tuple_stats(f"mailbox/{UNKNOWN}")["total"] == 0

    def test_a_raw_out_replace_to_an_unknown_identity_is_refused_and_writes_nothing(self, sender) -> None:
        msg = tuple_out(
            f"mailbox/{UNKNOWN}", {"to": UNKNOWN}, {"from": "raw"}, "lost", nonce=_uniq("nonce"), mode="replace",
        )
        assert msg.startswith("Error") and "unknown_identity" in msg, msg
        assert tuple_stats(f"mailbox/{UNKNOWN}")["total"] == 0

    def test_a_raw_out_to_a_known_identity_nobody_holds_is_written(self, sender, seat) -> None:
        assert not tuple_out(f"mailbox/{seat}", {"to": seat}, {"from": "raw"}, "kept", nonce=_uniq("nonce")).startswith("Error")
        assert tuple_stats(f"mailbox/{seat}")["total"] == 1
