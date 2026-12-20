# SPDX-License-Identifier: AGPL-3.0-or-later
# owner: client
# guards: nexus-o5x5r; src/nexus/mcp/ci_push_claim.py
# class: U
"""``ci_push_claim`` (nexus-o5x5r): the Codex-only tool that writes a thread's claim of the push it made.

The engine's side (what a claim row makes of the owner) is ``OwnerDecisionCodexClaimTest``; the script's side (the commitment it
writes and the call it prints) is ``tests/scripts/test_git_push_develop_sh_claim.py``. This file holds the tool's own refusals, its
report and the one cross-language fact: the shared vector, whose sha256 the Java test and the script test assert too.
"""
from __future__ import annotations

import hashlib
import json
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from nexus.mcp import ci_push_claim as tool
from nexus import ci_reds

#: The vector all three languages assert (OwnerDecisionCodexClaimTest, test_git_push_develop_sh_claim.py, this file).
CODE = "0123456789abcdef0123456789abcdef"
CODE_SHA256 = "3eb1bd439947eb762998e566ccc2e099c791118b2f40579cc4f7da2b5061b7f9"
BASE = "nexus-develop"
TIP = "c" * 40
FROM = "a" * 40
ME, OTHER = "i7", "i9"
S_ME, S_OTHER, S_NONE = ("11111111-1111-4111-8111-11111111111%d" % n for n in (1, 2, 3))
SESSIONS = {S_ME: ME, S_OTHER: OTHER}


def _row(n: int, sha: str, body: dict[str, Any], stamp: str | None = None, **dims: str) -> Any:
    return SimpleNamespace(id=f"{n:02d}".ljust(64, "0"), created_at=f"2026-12-20T10:00:{n:02d}Z",
                           dims={"kind": "push", "from": "unknown", "sha": sha, **dims}, body=json.dumps(body), sender_session=stamp)


def _record(commitment: str | None = CODE_SHA256, **extra: Any) -> Any:
    body: dict[str, Any] = {"base": FROM, "n": 1, **extra}
    if commitment is not None:
        body["claim_sha256"] = commitment
    return _row(1, TIP, body)


class Store:
    """A tuple space in memory. ``stamp`` is what a write lands with (a session id, or None when the stamp is lost)."""

    def __init__(self, pushes: list[Any], owners: list[Any] | None = None, *, stamp: str | None = S_ME, reds_after_write: list[Any] | None = None) -> None:
        self.pushes, self.owners, self.stamp = list(pushes), list(owners or []), stamp
        self.reds_after_write = reds_after_write
        self.written: list[dict[str, Any]] = []

    def rd(self, subspace: str, keys: dict[str, str], *, n: int, order: str) -> list[Any]:
        assert n == tool.READ_ROWS and order == "desc" and keys == {"topic": subspace.removeprefix("board/ci/")}
        return list(self.pushes if subspace.endswith("--push") else self.owners)

    def out(self, subspace: str, keys: dict[str, str], dims: dict[str, str], body: str, *, nonce: str) -> str:
        assert subspace == f"board/ci/{BASE}--push" and keys == {"topic": f"{BASE}--push"}
        self.written.append({"dims": dims, "body": json.loads(body), "nonce": nonce})
        row = _row(len(self.pushes) + 1, dims["sha"], json.loads(body), self.stamp, **{k: v for k, v in dims.items() if k != "sha"})
        self.pushes.append(row)
        if self.reds_after_write is not None:
            self.owners = list(self.reds_after_write)
        return row.id


def _red(owner: str, *suspects: str, tip: str | None = None) -> list[Any]:
    sha = tip or TIP
    return [SimpleNamespace(
        id="ff".ljust(64, "0"), created_at="2026-12-20T10:30:00Z", dims={"kind": "owner", "from": "engine", "sha": sha},
        body=json.dumps({"owner": owner, "episode_at": "2026-12-20T10:30:00Z", "suspects": list(suspects) or [sha]}), sender_session=None)]


def _deps(store: Store, *, thread: str | None = "thread-1", identity: str = ME, held: str = "", child: bool = False) -> tool.Deps:
    return tool.Deps(thread=lambda: thread, identity=lambda: identity, held_by=lambda: held, store=lambda: store, is_child=lambda: child,
                     resolver=lambda: ci_reds.AckResolver(lambda sid: {"identity": SESSIONS[sid], "kind": "seat"} if sid in SESSIONS else {}),
                     nonce=lambda: "nonce-fixed")


def _claim(store: Store, code: str = CODE, *, sha: str = TIP, base: str = BASE, **deps: Any) -> str:
    return tool.claim(base, sha, code, _deps(store, **deps))


def test_the_shared_vector_hashes_to_the_published_digest() -> None:
    assert hashlib.sha256(CODE.encode()).hexdigest() == CODE_SHA256
    assert tool._hash(CODE) == CODE_SHA256  # noqa: SLF001


def test_a_valid_claim_writes_one_row_with_the_records_base_and_the_code_and_says_it_landed() -> None:
    store = Store([_record()])
    answer = _claim(store)
    assert answer.startswith("CLAIM RECORDED cccccccccccc on nexus-develop") and "stamped by i7" in answer, answer
    assert "pusher of record" not in answer and "yours" not in answer, "the tool does not decide the owner"
    assert "the engine names the owner" in answer and "if CI goes red" in answer, answer
    (written,) = store.written
    assert written["body"] == {"base": FROM, "claim": CODE} and written["nonce"] == "nonce-fixed"
    assert written["dims"] == {"from": ME, "kind": "push", "sha": TIP}
    assert CODE not in answer


def test_sha_and_code_are_lower_cased_and_the_sha_is_taken_from_the_record() -> None:
    store = Store([_record()])
    answer = _claim(store, CODE.upper(), sha=TIP.upper())
    assert answer.startswith("CLAIM RECORDED"), answer
    assert store.written[0]["body"]["claim"] == CODE and store.written[0]["dims"]["sha"] == TIP


@pytest.mark.parametrize("kwargs, text", [
    ({"thread": None}, "not a Codex thread"),
    ({"identity": ""}, "holds no identity"),
    ({"identity": "", "held": "pid 4101"}, "held by pid 4101"),
])
def test_a_call_with_no_thread_or_no_identity_is_refused_and_writes_nothing(kwargs: dict[str, Any], text: str) -> None:
    store = Store([_record()])
    answer = _claim(store, **kwargs)
    assert answer.startswith("ci_push_claim refused") and text in answer and store.written == []


@pytest.mark.parametrize("base, sha, code, text", [
    ("nexus--develop", TIP, CODE, "base is the CI board's topic"),
    ("", TIP, CODE, "base is the CI board's topic"),
    (BASE, "xyz", CODE, "40 hex digits"),
    (BASE, TIP[:39], CODE, "40 hex digits"),
    (BASE, TIP, "abc", "32 hex digits"),
    (BASE, TIP, CODE + "0", "32 hex digits"),
    (BASE, TIP, "g" * 32, "32 hex digits"),
])
def test_a_malformed_argument_is_refused_before_anything_is_read(base: str, sha: str, code: str, text: str) -> None:
    store = Store([_record()])
    answer = tool.claim(base, sha, code, _deps(store))
    assert text in answer and store.written == []


def test_no_record_for_the_tip_is_refused() -> None:
    answer = _claim(Store([_row(1, "d" * 40, {"base": FROM, "claim_sha256": CODE_SHA256})]))
    assert "no push record" in answer


def test_a_record_with_no_commitment_is_refused() -> None:
    store = Store([_record(commitment=None)])
    answer = _claim(store)
    assert "carries no claim commitment" in answer and store.written == []


def test_a_wrong_code_is_refused_without_the_code_in_the_answer() -> None:
    store = Store([_record()])
    wrong = "f" * 32
    answer = _claim(store, wrong)
    assert "does not match" in answer and wrong not in answer and store.written == []


def test_a_record_with_no_base_is_refused() -> None:
    store = Store([_row(1, TIP, {"claim_sha256": CODE_SHA256})])
    assert "names no base" in _claim(store) and store.written == []








def test_an_open_red_on_another_tip_does_not_refuse() -> None:
    store = Store([_record()], owners=_red("i3", "d" * 40, tip="d" * 40))
    assert _claim(store).startswith("CLAIM RECORDED")



def test_an_engine_failure_is_an_answer_that_never_carries_the_code(caplog: pytest.LogCaptureFixture) -> None:
    class Boom(Store):
        def out(self, *a: Any, **kw: Any) -> str:
            raise RuntimeError(f"503 while writing {CODE}")

    store = Boom([_record()])
    with caplog.at_level(logging.DEBUG):
        answer = _claim(store)
    assert answer.startswith("ci_push_claim failed") and "<code>" in answer and CODE not in answer
    assert CODE not in caplog.text


def test_a_refusal_is_logged_without_the_code(caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]) -> None:
    _claim(Store([_record(commitment=None)]))
    seen = capsys.readouterr()
    assert CODE not in seen.out + seen.err + caplog.text


def test_the_tool_is_registered_only_under_the_codex_host(monkeypatch: pytest.MonkeyPatch) -> None:
    class Server:
        def __init__(self) -> None:
            self.added: list[Any] = []

        def tool(self, **kwargs: Any):
            def register(fn: Any) -> Any:
                self.added.append((fn.__name__, kwargs["annotations"]))
                return fn
            return register

    for value, expected in (("", False), ("claude", False), ("codex", True)):
        monkeypatch.setenv("NX_MCP_HOST", value)
        server = Server()
        assert tool.register_if_codex(server) is expected
        assert bool(server.added) is expected
    assert server.added == [("ci_push_claim", {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False})]


# -- nexus-o5x5r fix round 1: the tool checks, writes and reports; it does not replay the engine's rule ---------------------------

def test_an_open_red_that_covers_the_tip_refuses_the_claim_and_names_the_owner() -> None:
    store = Store([_record()], owners=_red("i3", TIP))
    answer = _claim(store)
    assert "too late, i3 has it" in answer and store.written == []


def test_a_red_that_opens_between_the_read_and_the_write_is_reported_too_late_to_another_owner() -> None:
    store = Store([_record()], reds_after_write=_red("i3", TIP))
    answer = _claim(store)
    assert answer.startswith("TOO LATE, i3 has it") and len(store.written) == 1


def test_a_red_whose_owner_is_the_caller_is_never_answered_too_late_before_the_write() -> None:
    store = Store([_record()], owners=_red(ME, TIP))
    answer = _claim(store)
    assert "too late" not in answer.lower() and "yours already" in answer and store.written == []


def test_a_red_whose_owner_is_the_caller_is_never_answered_too_late_after_the_write() -> None:
    """The engine evaluated in the milliseconds between the write and the read-back and named the caller."""
    store = Store([_record()], reds_after_write=_red(ME, TIP))
    answer = _claim(store)
    assert "too late" not in answer.lower() and f"named you ({ME}) the owner" in answer, answer


def test_a_stamp_that_maps_to_nobody_is_reported_with_the_retry_that_is_fine() -> None:
    for stamp in (None, S_NONE):
        store = Store([_record()], stamp=stamp)
        answer = _claim(store)
        assert "maps to no identity" in answer and "will not count" in answer, answer
        assert "retrying from this session is fine" in answer.lower() or "call again from this session" in answer.lower(), answer
        assert "do not call the tool again" not in answer.lower()


def test_a_stamp_that_cannot_be_looked_up_says_so_and_does_not_guess() -> None:
    def broken(_sid: str) -> dict[str, Any]:
        raise RuntimeError("identity service down")

    store = Store([_record()])
    deps = _deps(store)
    deps.resolver = lambda: ci_reds.AckResolver(broken)
    answer = tool.claim(BASE, TIP, CODE, deps)
    assert answer.startswith("CLAIM RECORDED") and "could not be looked up" in answer, answer
    assert len(store.written) == 1, "the row is written either way; the lookup only decides what the answer says"


def test_the_tool_does_not_refuse_a_tip_whose_record_is_stamped_or_already_claimed() -> None:
    """The engine decides who the pusher is (earliest row with a mapped stamp, then the earliest valid claim); the tool writes its row."""
    stamped = Store([_row(1, TIP, {"base": FROM, "claim_sha256": CODE_SHA256}, stamp=S_OTHER)])
    assert _claim(stamped).startswith("CLAIM RECORDED") and len(stamped.written) == 1
    claimed = Store([_record(), _row(2, TIP, {"base": FROM, "claim": CODE}, stamp=S_OTHER)])
    assert _claim(claimed).startswith("CLAIM RECORDED") and len(claimed.written) == 1


def test_an_earlier_claim_from_a_mapped_identity_is_reported_as_standing() -> None:
    store = Store([_record(), _row(2, TIP, {"base": FROM, "claim": CODE}, stamp=S_OTHER)])
    answer = _claim(store)
    assert "earlier claim by i9 stands" in answer and "earliest" in answer, answer


def test_an_earlier_claim_whose_stamp_maps_to_nobody_does_not_count_against_the_caller() -> None:
    """The engine skips a claim whose stamp maps to nobody and counts the next valid one; the answer must not say the caller lost."""
    for stamp in (None, S_NONE):
        store = Store([_record(), _row(2, TIP, {"base": FROM, "claim": CODE}, stamp=stamp)])
        answer = _claim(store)
        assert answer.startswith("CLAIM RECORDED") and "stands" not in answer and "earlier claim" not in answer.lower(), answer
        assert "stamped by i7" in answer


def test_an_earlier_claim_with_the_wrong_code_or_another_base_is_not_an_earlier_claim() -> None:
    store = Store([_record(), _row(2, TIP, {"base": FROM, "claim": "f" * 32}, stamp=S_OTHER),
                   _row(3, TIP, {"base": "e" * 40, "claim": CODE}, stamp=S_OTHER)])
    assert "stands" not in _claim(store)


def test_the_caller_s_own_earlier_claim_is_named_as_hers() -> None:
    store = Store([_record(), _row(2, TIP, {"base": FROM, "claim": CODE}, stamp=S_ME)])
    answer = _claim(store)
    assert "earlier claim of yours stands" in answer, answer


def test_a_delegated_child_is_refused_before_anything_is_read() -> None:
    class Untouchable(Store):
        def rd(self, *a: Any, **kw: Any) -> list[Any]:
            raise AssertionError("a refused call reads nothing")

    store = Untouchable([_record()])
    answer = _claim(store, child=True)
    assert answer.startswith("ci_push_claim refused") and "delegated" in answer and "hand" in answer and store.written == []
    assert CODE not in answer


@pytest.mark.parametrize("own, tree, expected", [("s-a", "s-a", False), ("s-b", "s-a", True), (None, None, False), ("s-a", None, False)])
def test_the_default_child_test_compares_the_threads_session_with_the_trees(monkeypatch: pytest.MonkeyPatch, own: Any, tree: Any,
                                                                           expected: bool) -> None:
    from nexus.mcp import thread_identity  # noqa: PLC0415

    monkeypatch.setattr(thread_identity, "call_session_id", lambda: own)
    monkeypatch.setattr(thread_identity, "call_tree_session_id", lambda: tree)
    assert tool._is_child() is expected  # noqa: SLF001
